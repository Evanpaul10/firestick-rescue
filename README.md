# 🔥 FireStick Rescue

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)
![Platform: Raspberry Pi](https://img.shields.io/badge/platform-Raspberry%20Pi-c51a4a.svg)


Turn a **Raspberry Pi into a Bluetooth remote for an Amazon Fire TV Stick** — for
when you've lost the remote and need to get back into a Fire Stick you own.

No phone app, no account sign-in, nothing to buy. The Pi advertises itself as a
genuine Fire TV remote, the stick pairs with it, and you drive the menus from
your keyboard over SSH.

> **Use it on your own device.** This is a recovery tool for a Fire TV Stick you
> own. Don't use it to connect to hardware that isn't yours.

---

## ⚡ Fastest start

On the Pi (over SSH or a terminal), paste these three lines:

```bash
curl -fsSLO https://raw.githubusercontent.com/Evanpaul10/firestick-rescue/main/firetv_remote.py
curl -fsSLO https://raw.githubusercontent.com/Evanpaul10/firestick-rescue/main/run.sh
chmod +x run.sh && ./run.sh
```

That downloads the tool, installs what it needs, and starts it — no cloning, and
it asks for your password itself. Then unplug the Fire TV Stick for 10 seconds,
plug it back in, and wait for **`*** PAIRED ***`**.

**If first-time setup gets stuck on a "we'll be playing music" / TV-volume
screen,** press `q` and run:

```bash
./run.sh --basic --new
```

---

## Why this exists

Lose a Fire TV remote and you hit a wall:

- The **Fire TV phone app can't help** until the stick is already on your Wi-Fi —
  and after a factory reset it isn't.
- A **factory reset** drops you on a *"Press the Home button on your remote"*
  screen that you can't get past without a remote.
- Universal/infrared remotes **don't work** — the Fire TV remote is Bluetooth,
  and the stick has no IR receiver.

A replacement Bluetooth remote is the usual fix. This project does the same job
with a Raspberry Pi you probably already have.

---

## What you need

- A **Raspberry Pi with Bluetooth** — Pi 3, 4, 5, or Zero 2 W — running Raspberry
  Pi OS (or any Debian-based Linux).
- **Python 3.11 or newer** (`python3 --version`).
- The **Fire TV Stick within a few feet** of the Pi, powered on.
- SSH or a terminal on the Pi.

The first run downloads one Python library
([Bumble](https://github.com/google/bumble)) into `/opt/fake-firetv-remote/`.
It needs internet **once**, for that download.

---

## Quick start

```bash
./run.sh
```

`run.sh` installs what it needs and starts the tool for you. (Prefer to do it by
hand? `sudo apt install -y python3-pip python3-cryptography` then
`sudo python3 firetv_remote.py`.)

Then:

1. Unplug the Fire TV Stick's power for 10 seconds and plug it back in.
2. Wait for the *"searching for your remote"* / *"press Home"* screen.
3. Keep the Pi within a few feet. The tool tries a few remote identities in turn;
   when the stick accepts one it prints **`*** PAIRED ***`** and presses Home for
   you.
4. Drive the menus with your keyboard (see **Controls** below).

Give it up to ~7 minutes to cycle through every identity twice.

---

## Controls

| Key           | Action            |
| ------------- | ----------------- |
| Arrow keys    | Move              |
| `Enter`       | OK / select       |
| `Backspace`   | Back              |
| `h`           | Home              |
| `m`           | Menu (☰ button)   |
| `p`           | Play / Pause      |
| `+` / `-`     | Volume up / down  |
| `0`           | Mute              |
| `n`           | Try the next identity |
| `q`           | Quit              |

*(Volume, mute and Home are unavailable in `--basic` mode — see below.)*

---

## Options

| Option         | What it does                                                            |
| -------------- | ----------------------------------------------------------------------- |
| *(none)*       | Tries each remote identity in turn until the stick pairs. The usual way to start. |
| `--basic`      | Pairs as a remote with **no TV controls**. Use this if first-time setup gets stuck on the *"we'll be playing music"* / TV-volume screen. |
| `--new`        | Forgets the saved pairing and pairs fresh.                              |
| `--identity N` | Pairs only as identity `N` (see `--list`).                              |
| `--list`       | Lists the remote identities and exits.                                  |
| `--seconds N`  | Seconds to spend on each identity before trying the next (default 30).  |

Once paired, the pairing is remembered, so later runs reconnect instantly:

```bash
sudo python3 firetv_remote.py
```

---

## Troubleshooting

### Stuck on *"Press the Home button on your remote"*

That screen just means the stick is listening for a remote to pair. Leave the
tool running and wait — it cycles through identities and pairs on its own. Keep
the Pi close (within a few feet) and don't run another factory reset.

### Stuck on *"We'll be playing music during the next step"* (TV volume setup)

This appears when the stick thinks your remote has **TV volume/power buttons** and
tries to program them — which a Pi can't do, since it has no infrared blaster, so
the screen hangs.

Fix: re-pair as a remote with no TV controls, and the step disappears:

```bash
sudo python3 firetv_remote.py --basic --new
```

Then finish setup with the arrows, `Enter`, and `Backspace`.

### Nothing pairs after several minutes

- Make sure the stick is on the *"searching"* / *"press Home"* screen.
- Move the Pi right next to the stick.
- Check the printed log at `/tmp/firetv_remote.log`.
- **Very old sticks** (1st-gen Fire TV Stick) use a different kind of Bluetooth
  that this tool doesn't emulate. Check the model number printed on the stick.

### Finish on the phone app

Once the stick is on your Wi-Fi, the official **Fire TV app** can take over as a
full remote (same Wi-Fi → add device → type the on-screen code). Handy if you
want Home and volume while in `--basic` mode. Keep this tool as a backup.

---

## How it works

A Fire TV remote is a **Bluetooth Low Energy HID** device. During pairing it
advertises a few specific things that the stick looks for, and after pairing it
sends button presses as HID reports.

This tool reproduces that:

1. **Advertising.** It broadcasts the name `AR`, a "remote control" appearance,
   the HID service, and Amazon's manufacturer-specific data — the same shape a
   real remote sends in pairing mode. (Leaving out the Amazon manufacturer data
   is why a naïve HID keyboard won't pair.)
2. **Pairing.** It pairs with a "no input, no output" agent, like a remote that
   has no screen to show a code on.
3. **Services.** It exposes the HID service with the real remote's report map and
   PnP IDs, plus battery and device-info services.
4. **Buttons.** Each key press is sent as the exact HID report a real button
   sends (e.g. Home is `23 02 00 00`, then zeros on release).

It talks to the Pi's Bluetooth controller directly over an HCI socket (via
[Bumble](https://github.com/google/bumble)), which sidesteps a BlueZ advertising
limitation on the Pi's built-in controller.

**`--basic`** advertises a stripped-down remote whose report map has only the
D-pad, OK and Back — no volume/power — so the stick never offers TV-control setup.

---

## Prior work & credits

This wouldn't exist without people who documented the Fire TV remote's Bluetooth
behaviour. Thanks to:

- [google/bumble](https://github.com/google/bumble) — the Python Bluetooth stack
  that does the real work here.
- [hkfuertes/ha-bluetooth-tv-remotes](https://github.com/hkfuertes/ha-bluetooth-tv-remotes)
  and [hackyday/firetv-remote-mapper](https://github.com/hackyday/firetv-remote-mapper)
  — button codes and report maps.
- [amazon-oss/android_kernel_amazon_mt8695](https://github.com/amazon-oss/android_kernel_amazon_mt8695)
  — Amazon's own Fire TV remote HID driver, for the report IDs and product IDs.
- Various OSMC / Volumio / LibreELEC forum captures of the `AR` remote's
  advertising data.

---

## License

MIT — see [LICENSE](LICENSE).

This project is not affiliated with, authorized by, or endorsed by Amazon.
"Fire TV", "Alexa" and related marks belong to Amazon. "Raspberry Pi" belongs to
the Raspberry Pi Foundation.
