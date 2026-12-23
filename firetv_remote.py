#!/usr/bin/env python3
"""
Fire TV Pi Remote -- turn a Raspberry Pi into a Bluetooth remote for an
Amazon Fire TV Stick.

For recovering a Fire TV Stick you own when the remote is lost or broken:
no phone app, no account sign-in, nothing to buy. The Pi advertises itself
as a genuine Fire TV remote, pairs with the stick, and sends button presses.

Quick start:
    sudo apt install -y python3-pip python3-cryptography
    sudo python3 firetv_remote.py

Keys once it is running:
    arrows      move
    Enter       OK / select
    Backspace   back
    h           Home
    m           Menu (the 3-lines button)
    p           Play / Pause
    + / -       Volume up / down        (full remote only)
    0           Mute                    (full remote only)
    n           try the next remote identity
    q           quit

Common options:
    --basic     pair as a remote with NO TV controls. Use this if first-time
                setup gets stuck on the "we'll be playing music" / TV volume
                screen -- that step then disappears entirely.
    --new       forget the saved pairing and pair fresh.
    --list      list the remote identities and exit.
    --identity N  pair only as identity N (see --list).

See the README for the full guide and troubleshooting.
"""
import argparse, asyncio, json, os, shutil, struct, subprocess, sys, time

HOME = "/opt/fake-firetv-remote"
LIB, KEYS_FILE, STATE_FILE = HOME + "/lib", HOME + "/keys.json", HOME + "/state.json"
LOG_FILE, RAW_FILE = "/tmp/firetv_remote2.log", "/tmp/firetv_remote2.btsnoop"

AMAZON = 0x0171

# Button maps copied from genuine remotes (0x0414 = 3rd gen, 0x0413 = 2nd gen).
MAP_0414 = bytes.fromhex(
    "05010906a1010507850195037508150025ff190029ff8100c0050c0901a1018502950275101500"
    "269c0219002a9c028100c006ff000900a10185f095507508150025ff810085f195037508090081"
    "0285f2950175080900910285f3950a75080900910285ef95037508150025ff190029ff09018100"
    "c0050c0901a101850305010906a102050609201500266400750895018102c0c0")
BASIC_MAP = bytes.fromhex(   # D-pad, OK, Back only -- no volume, power or Home
    "05010906a1010507850195037508150025ff190029ff8100c0")
MAP_0413 = bytes.fromhex(
    "05010906a1010507850195037508150025ff190029ff8100c0050c0901a1018502950275101500"
    "269c0219002a9c028100c00600ff0900a10185f095507508150025ff810085f195037508090081"
    "0285f2950175080900910285f3950a750809009102c0050c0901a101850305010906a102050609"
    "201500266400750895018102c0c0")

# flags: 0x06 = "visible", 0x05 = "visible for a short time" (pairing style)
IDENTITIES = [
    dict(label="3rd-gen Alexa remote", pid=0x0414, ver=0x0058, maker="0414027d000008",
         map=MAP_0414, look=0x0180, flags=0x06),
    dict(label="2nd-gen Alexa remote", pid=0x0413, ver=0x0000, maker="0413",
         map=MAP_0413, look=0x03C0, flags=0x06),
    dict(label="3rd-gen, pairing-style flag", pid=0x0414, ver=0x0058, maker="0414027d000008",
         map=MAP_0414, look=0x0180, flags=0x05),
    dict(label="2nd-gen, pairing-style flag", pid=0x0413, ver=0x0000, maker="0413",
         map=MAP_0413, look=0x03C0, flags=0x05),
    # No TV controls at all -- the setup step for TV volume should not appear.
    dict(label="basic remote, no TV controls", pid=0x0412, ver=0x0000, maker="0412",
         map=BASIC_MAP, look=0x0180, flags=0x06),
    # The next two IDs are real remotes, but their maker data is my best guess.
    dict(label="newer remote 0421 (guess)", pid=0x0421, ver=0x0058, maker="0421027d000008",
         map=MAP_0414, look=0x0180, flags=0x06),
    dict(label="newer remote 041C (guess)", pid=0x041C, ver=0x0027, maker="041c027d000008",
         map=MAP_0414, look=0x0180, flags=0x06),
]

# (report number, code)
BUTTONS = {
    "home": (2, 0x223), "menu": (2, 0x040), "play/pause": (2, 0x0CD),
    "up": (1, 0x52), "down": (1, 0x51), "left": (1, 0x50), "right": (1, 0x4F),
    "ok": (1, 0x58), "back": (1, 0xF1),
    "volume up": (2, 0x0E9), "volume down": (2, 0x0EA), "mute": (2, 0x0E2),
}
KEYS = {
    b"\x1b[A": "up", b"\x1b[B": "down", b"\x1b[C": "right", b"\x1b[D": "left",
    b"\x1bOA": "up", b"\x1bOB": "down", b"\x1bOC": "right", b"\x1bOD": "left",
    b"\r": "ok", b"\n": "ok", b"\x7f": "back", b"\x08": "back",
    b"h": "home", b"p": "play/pause", b"m": "menu",
    b"+": "volume up", b"=": "volume up", b"-": "volume down", b"0": "mute",
}

_log = None


def say(text):
    line = "%s  %s" % (time.strftime("%H:%M:%S"), text)
    sys.stdout.write("\r" + line + "\r\n")
    sys.stdout.flush()
    if _log:
        _log.write(line + "\n")
        _log.flush()


def broadcast_bytes(ident):
    """The exact message a remote shouts while it is in pairing mode."""
    def part(kind, data):
        return bytes([len(data) + 1, kind]) + data
    return (part(0x01, bytes([ident["flags"]]))
            + part(0x19, struct.pack("<H", 0x0180))                       # "I'm a remote"
            + part(0x03, struct.pack("<H", 0x1812))                       # "I have buttons"
            + part(0xFF, struct.pack("<H", AMAZON) + bytes.fromhex(ident["maker"]))
            + part(0x09, b"AR"))                                          # name


class Remote:
    def __init__(self, source, sink, seconds, only=None, keys_file=KEYS_FILE, state_file=STATE_FILE):
        from bumble import gatt, hci
        from bumble.device import Device, DeviceConfiguration
        from bumble.keys import JsonKeyStore
        from bumble.pairing import PairingConfig, PairingDelegate
        self.gatt, self.hci = gatt, hci
        self.seconds, self.only, self.state_file = seconds, only, state_file
        self.index, self.conn, self.seen, self.home_sent = only or 0, None, set(), False
        self.last_touch, self.ready, self.done = 0.0, False, asyncio.Event()
        self.skip, self.bonded, self.stop_code = asyncio.Event(), False, 0
        self.reports = {}

        cfg = DeviceConfiguration(name="AR", gap_service_enabled=False,
                                  advertising_interval_min=30, advertising_interval_max=40)
        self.dev = Device.from_config_with_hci(cfg, source, sink)
        self.dev.keystore = JsonKeyStore("fake-remote", keys_file)
        # "No screen, no keyboard" pairing: nobody has to confirm anything.
        self.dev.pairing_config_factory = lambda c: PairingConfig(
            sc=True, mitm=False, bonding=True,
            identity_address_type=PairingConfig.AddressType.PUBLIC,
            delegate=PairingDelegate(PairingDelegate.NO_OUTPUT_NO_INPUT))
        self.dev.host.long_term_key_provider = self.find_key
        self.build_services()
        self.dev.on("connection", self.on_connection)

    @property
    def ident(self):
        return IDENTITIES[self.index]

    async def find_key(self, handle, rand, ediv):
        """Pick the saved pairing key. (The library picks the wrong one for older pairing.)"""
        conn = self.dev.lookup_connection(handle)
        if conn is None:
            return None
        key = self.dev.smp_manager.get_long_term_key(conn, rand, ediv)
        keys = None if key else await self.dev.keystore.get(str(conn.peer_address))
        if keys:
            if keys.ltk:
                return keys.ltk.value
            for k in (keys.ltk_central, keys.ltk_peripheral):
                if k and k.ediv == ediv and k.rand == rand:
                    return k.value
        return key

    # ---- what the stick can read from us -----------------------------------
    def build_services(self):
        g = self.gatt
        from bumble.core import UUID
        C, D, S, V = g.Characteristic, g.Descriptor, g.Service, g.CharacteristicValue
        R, W, WN, N = (C.Properties.READ, C.Properties.WRITE,
                       C.Properties.WRITE_WITHOUT_RESPONSE, C.Properties.NOTIFY)
        OPEN, SECURE = C.READABLE, C.READABLE | C.READ_REQUIRES_ENCRYPTION
        WR = C.WRITEABLE

        def reads(name, get):
            def fn(conn):
                self.note("Stick read: " + name)
                return get()
            return fn

        def ch(short, props, perms, name, get=lambda: b"", descriptors=()):
            def wrote(conn, value):
                self.note("Stick wrote %s to: %s" % (bytes(value).hex(), name))
            return C(UUID.from_16_bits(short), props, perms,
                     V(read=reads(name, get), write=wrote), list(descriptors))

        hid = [ch(0x2A4A, R, OPEN, "remote info", lambda: b"\x11\x01\x00\x03"),
               ch(0x2A4B, R, SECURE, "button map", lambda: self.ident["map"]),
               ch(0x2A4C, WN, WR, "sleep control"),
               ch(0x2A4E, R | WN, OPEN | WR, "button mode", lambda: b"\x01")]
        # (report number, 1=from us / 2=to us, size)
        for rid, kind, size in ((0x01, 1, 3), (0x02, 1, 4), (0xF0, 1, 80), (0xF1, 1, 3),
                                (0xEF, 1, 3), (0x03, 1, 1), (0xF2, 2, 1), (0xF3, 2, 10)):
            ref = D(UUID.from_16_bits(0x2908), OPEN, bytes([rid, kind]))
            name = "report %02X" % rid
            zero = bytes(size) if rid != 0x03 else b"\x64"
            if kind == 1:
                c = ch(0x2A4D, R | N, SECURE, name, lambda z=zero: z, [ref])
                self.reports[rid] = c
            else:
                c = ch(0x2A4D, R | W | WN, SECURE | WR | C.WRITE_REQUIRES_ENCRYPTION,
                       name, lambda z=zero: z, [ref])
            c.on("subscription", lambda conn, notify, ind, n=name, r=rid: self.on_subscribe(r, n, notify))
            hid.append(c)

        self.dev.add_services([
            S(UUID.from_16_bits(0x1800), [
                ch(0x2A00, R, OPEN, "name", lambda: b"AR"),
                ch(0x2A01, R, OPEN, "device type", lambda: struct.pack("<H", self.ident["look"]))]),
            S(UUID.from_16_bits(0x180A), [
                ch(0x2A50, R, OPEN, "Amazon ID number",
                   lambda: struct.pack("<BHHH", 2, AMAZON, self.ident["pid"], self.ident["ver"]))]),
            S(UUID.from_16_bits(0x180F), [ch(0x2A19, R | N, OPEN, "battery", lambda: b"\x64")]),
            S(UUID.from_16_bits(0x1812), hid),
            S(UUID.from_16_bits(0x1813), [ch(0x2A4F, WN, WR, "scan timing")]),
        ])

    def note(self, text):
        self.last_touch = time.time()
        if text not in self.seen:                 # say each thing once per connection
            self.seen.add(text)
            say("   " + text)

    # ---- connection events --------------------------------------------------
    def on_connection(self, conn):
        self.conn, self.seen, self.ready, self.home_sent = conn, set(), False, False
        self.last_touch = time.time()
        say("*** Something connected: %s ***" % conn.peer_address)
        conn.on("disconnection", lambda reason: self.on_disconnection(conn, reason))
        conn.on("pairing_start", lambda: say("   Pairing started..."))
        conn.on("pairing", self.on_paired)
        conn.on("pairing_failure", lambda r: say("   Pairing FAILED, reason: %s" % r))
        conn.on("connection_encryption_change", self.on_encrypted)
        asyncio.ensure_future(self.nudge(conn))

    async def nudge(self, conn):
        """If the stick connects but doesn't start pairing, ask it to."""
        await asyncio.sleep(3)
        if self.conn is conn and not conn.is_encrypted:
            say("   Asking the stick to pair...")
            try:
                conn.request_pairing()
            except Exception as e:
                say("   (couldn't ask: %s)" % e)

    def on_disconnection(self, conn, reason):
        if self.conn is conn:
            self.conn, self.ready = None, False
        say("   Disconnected (code 0x%02X)." % reason)
        self.last_touch = time.time()

    def on_paired(self, keys):
        self.bonded = True
        say("*** PAIRED as %s! ***" % self.ident["label"])
        try:
            with open(self.state_file, "w") as fh:
                json.dump({"index": self.index}, fh)
        except OSError:
            pass

    def on_encrypted(self):
        if self.conn and self.conn.is_encrypted:
            say("   Secure link is on.")
            if self.bonded:
                asyncio.ensure_future(self.auto_home(self.conn, 6))

    def on_subscribe(self, rid, name, notify):
        if notify:
            self.note("Stick is now listening to " + name)
            if rid == 0x02:
                asyncio.ensure_future(self.auto_home(self.conn, 1.5))

    async def auto_home(self, conn, delay):
        await asyncio.sleep(delay)
        if self.home_sent or self.conn is not conn or not conn.is_encrypted:
            return
        self.home_sent = self.ready = True
        say("*** Pressing Home for you. ***")
        await self.press("home")
        say("Now use: arrows, Enter=OK, Backspace=back, h=home, p=play/pause, m=menu, +/-=volume, q=quit")

    async def press(self, name):
        conn = self.conn
        if not conn:
            return say("Not connected yet, so '%s' wasn't sent." % name)
        rid, code = BUTTONS[name]
        down = bytes([code, 0, 0]) if rid == 1 else struct.pack("<HH", code, 0)
        for value in (down, bytes(len(down))):    # press, then release
            await self.dev.gatt_server.notify_subscriber(conn, self.reports[rid], value, force=True)
            await asyncio.sleep(0.08)
        say("sent: " + name)

    # ---- main loop ----------------------------------------------------------
    async def look_around(self, seconds):
        """Listen for Amazon gadgets nearby (the stick may broadcast during setup)."""
        found = {}

        def heard(adv):
            data = bytes(adv.data_bytes) if hasattr(adv, "data_bytes") else bytes(adv.data)
            i, amazon, name = 0, False, ""
            while i + 1 < len(data) and data[i]:
                kind, body = data[i + 1], data[i + 2:i + 1 + data[i]]
                if kind == 0xFF and body[:2] == b"\x71\x01":
                    amazon = True
                if kind in (0x02, 0x03) and any(body[j:j + 2] in (b"\x00\xfe", b"\x03\xfe", b"\x15\xfe")
                                                for j in range(0, len(body), 2)):
                    amazon = True
                if kind == 0x16 and body[:2] in (b"\x00\xfe", b"\x03\xfe", b"\x15\xfe"):
                    amazon = True
                if kind in (0x08, 0x09):
                    name = body.decode("utf-8", "replace")
                i += data[i] + 1
            if amazon or name == "AR":
                found[str(adv.address)] = (adv.rssi, name, data.hex())
        self.dev.on("advertisement", heard)
        say("Listening %d seconds for Amazon devices nearby..." % seconds)
        await self.dev.start_scanning(active=True, own_address_type=self.hci.OwnAddressType.PUBLIC,
                                      filter_duplicates=False)
        await asyncio.sleep(seconds)
        await self.dev.stop_scanning()
        self.dev.remove_listener("advertisement", heard)
        for addr, (rssi, name, raw) in sorted(found.items(), key=lambda x: -x[1][0]):
            say("   heard %s  signal %s  %s  %s" % (addr, rssi, name or "(no name)", raw))
        if not found:
            say("   None heard. That's normal: the stick mostly listens and stays quiet.")

    async def run(self, listen=8):
        print(
            "\n=====================================================\n"
            "  FireStick Rescue  --  Raspberry Pi as a Fire TV remote\n"
            "-----------------------------------------------------\n"
            "  Keys:  arrows move | Enter = OK | Backspace = back\n"
            "         h Home | m Menu | p Play/Pause | +/- volume\n"
            "         n = next identity | q = quit\n"
            "  Stuck on a 'playing music' TV-volume screen during\n"
            "  first-time setup?  Press q, then run again with:\n"
            "         sudo python3 firetv_remote.py --basic --new\n"
            "=====================================================\n",
            flush=True)
        await self.dev.power_on()
        say("Bluetooth chip ready, address %s" % self.dev.public_address)
        if listen and self.only is None:
            try:
                await self.look_around(listen)
            except Exception as e:
                say("   (couldn't listen: %s)" % e)
        rotate = self.only is None
        tries = 0
        while not self.done.is_set():
            data = broadcast_bytes(self.ident)
            self.skip.clear()
            await self.dev.start_advertising(
                own_address_type=self.hci.OwnAddressType.PUBLIC, auto_restart=True,
                advertising_data=data, scan_response_data=b"\x03\x09AR")
            say("On air as: %s  [%s]" % (self.ident["label"], data.hex()))
            started = time.time()
            while not self.done.is_set() and not self.skip.is_set():
                await asyncio.sleep(0.2)
                quiet = time.time() - max(started, self.last_touch + (25 if self.last_touch else 0))
                if rotate and not self.conn and not self.bonded and quiet > self.seconds:
                    break
            if self.done.is_set():
                break
            if self.conn:                         # 'n' pressed while connected
                await self.conn.disconnect()
            await self.dev.stop_advertising()
            tries += 1
            self.last_touch = 0.0
            self.index = (self.index + 1) % len(IDENTITIES)
            if tries % len(IDENTITIES) == 0:
                say("Went through all %d. Starting over (q to quit)." % len(IDENTITIES))
        try:
            await self.dev.stop_advertising()
            if self.conn:
                await self.conn.disconnect()
        except Exception:
            pass

    def on_key(self):
        data = os.read(0, 16)
        if data in (b"q", b"\x03", b""):
            self.done.set()
        elif data == b"n":
            self.skip.set()
        elif data in KEYS:
            asyncio.ensure_future(self.press(KEYS[data]))


def get_library():
    """Fetch the Bluetooth library (Google's 'bumble') into its own folder, once."""
    sys.path.insert(0, LIB)
    try:
        import bumble.device, bumble.transport.hci_socket  # noqa: F401
        return
    except ImportError:
        pass
    if sys.version_info < (3, 11):
        sys.exit("This needs Python 3.11 or newer and the Pi has %s. Send me a screenshot of this."
                 % sys.version.split()[0])
    print("First run: downloading the Bluetooth library (about a minute)...")
    r = subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--target", LIB, "--no-deps",
                        "--root-user-action=ignore", "bumble==0.0.236", "pyee==13.0.0", "typing_extensions"])
    if r.returncode:
        sys.exit("That didn't work. Run this, then try again:\n"
                 "  sudo apt install -y python3-pip python3-cryptography")
    import importlib
    importlib.invalidate_caches()
    import bumble.device, bumble.transport.hci_socket  # noqa: F401


def chip_down(index):
    """Let go of the Bluetooth chip so we can use it directly."""
    import fcntl, socket
    s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI)
    try:
        fcntl.ioctl(s.fileno(), 0x400448CA, index)        # HCIDEVDOWN
    finally:
        s.close()


async def go(args):
    from bumble.snoop import BtSnooper
    from bumble.transport.hci_socket import open_hci_socket_transport
    only = args.only - 1 if args.only else None
    if only is None and os.path.exists(KEYS_FILE) and os.path.exists(STATE_FILE):
        only = json.load(open(STATE_FILE)).get("index", 0)
        say("Using the pairing from last time. (To start fresh: add --new)")
    transport = await open_hci_socket_transport(str(args.adapter))
    raw = open(RAW_FILE, "wb")
    old = None
    try:
        remote = Remote(transport.source, transport.sink, args.seconds, only)
        remote.dev.host.snooper = BtSnooper(raw)
        remote.bonded = only is not None and os.path.exists(KEYS_FILE) and not args.only
        if sys.stdin.isatty():
            import termios, tty
            old = termios.tcgetattr(0)
            tty.setcbreak(0)
            asyncio.get_running_loop().add_reader(0, remote.on_key)
        import signal
        asyncio.get_running_loop().add_signal_handler(signal.SIGINT, remote.done.set)
        await remote.run()
    finally:
        if old:
            import termios
            termios.tcsetattr(0, termios.TCSADRAIN, old)
        raw.close()
        await transport.close()


def main():
    global _log
    p = argparse.ArgumentParser(
        description="Turn a Raspberry Pi into a Bluetooth remote for an Amazon Fire TV Stick.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Keys while running: arrows move, Enter=OK, Backspace=back, h=Home,\n"
               "m=Menu, p=Play/Pause, +/-=volume, 0=mute, n=next identity, q=quit.")
    p.add_argument("--basic", action="store_true",
                   help="pair as a remote with NO TV controls -- use this if setup gets "
                        "stuck on the 'playing music' / TV volume screen")
    p.add_argument("--new", action="store_true", help="forget the saved pairing and pair fresh")
    p.add_argument("--identity", "--only", type=int, dest="only",
                   choices=range(1, len(IDENTITIES) + 1), metavar="N",
                   help="pair only as identity N (see --list)")
    p.add_argument("--list", action="store_true", help="list the remote identities and exit")
    p.add_argument("--seconds", type=int, default=30,
                   help="seconds to spend on each identity before trying the next (default 30)")
    p.add_argument("--adapter", type=int, default=0, help=argparse.SUPPRESS)
    args = p.parse_args()

    if args.list:
        print("Remote identities (use with --identity N):\n")
        for i, ident in enumerate(IDENTITIES, 1):
            tag = "  <- default with --basic" if ident["map"] is BASIC_MAP else ""
            print("  %d. %s%s" % (i, ident["label"], tag))
        print("\nWith no --identity, the tool tries them all in turn until one pairs.")
        return
    if args.basic:
        if args.only:
            sys.exit("Use either --basic or --identity, not both.")
        args.only = next(i for i, d in enumerate(IDENTITIES, 1) if d["map"] is BASIC_MAP)

    if os.geteuid() != 0:
        sys.exit("Run it with sudo:  sudo python3 " + sys.argv[0] +
                 (" " + " ".join(sys.argv[1:]) if len(sys.argv) > 1 else ""))
    os.makedirs(HOME, exist_ok=True)
    get_library()
    if args.new:
        for f in (KEYS_FILE, STATE_FILE):
            if os.path.exists(f):
                os.remove(f)
    _log = open(LOG_FILE, "w")
    if not os.path.exists("/sys/class/bluetooth/hci%d" % args.adapter):
        sys.exit("No Bluetooth chip found. Is Bluetooth disabled on this Pi?")

    quiet = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    was_on = subprocess.run(["systemctl", "is-active", "--quiet", "bluetooth"]).returncode == 0
    if shutil.which("rfkill"):
        subprocess.run(["rfkill", "unblock", "bluetooth"], **quiet)
    try:
        subprocess.run(["systemctl", "stop", "bluetooth"], **quiet)
        time.sleep(0.5)
        chip_down(args.adapter)
        asyncio.run(go(args))
    except Exception as e:
        say("Stopped by an error: %s: %s" % (type(e).__name__, e))
        import traceback
        traceback.print_exc(file=_log)
    finally:
        if was_on:
            subprocess.run(["systemctl", "start", "bluetooth"], **quiet)
        say("Bluetooth put back to normal. Log saved to " + LOG_FILE)


if __name__ == "__main__":
    main()
