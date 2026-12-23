# Google Display

A landscape photo and video frame for a Raspberry Pi Zero 2 W (or similar) that
shows Google Photos shared albums. It also runs in a window on a PC.

## Status

- [x] Read shared albums and keep a local copy
- [x] Player with transitions and blurred sides
- [x] Settings page: albums, transitions, timing, order
- [x] Screen on and off times for each day of the week
- [x] Thumbnails on the settings page, to pick what to show
- [x] WiFi setup through the frame's own access point
- [x] Start automatically when the Pi is switched on
- [ ] WiFi setup and playback tested on a real Raspberry Pi
- [ ] Albums too long for Google's first page

## Run it on a PC

    python -m pip install -r requirements.txt
    python frame.py

Then open http://localhost:8080 and paste an album link.

| Option | What it does |
|---|---|
| `--lan` | Lets phones on your network open the settings page |
| `--fullscreen` | Fills the screen |
| `--port 8081` | Uses another port |
| `--wifi-demo` | Shows the WiFi setup screens with pretend networks. The password `wrongpass` fails; any other works |

Keys: right arrow or space for next, F for full screen, Esc or Q to quit.

## Put it on a Raspberry Pi

Made for the current Raspberry Pi OS (Debian 13 "trixie"). Lite is best, as it leaves
the most memory free. On the desktop version, the installer turns the desktop off. With the Pi online for the first install, copy this folder to it, then:

    cd google-display
    sudo bash install.sh

The slideshow starts straight away and whenever the Pi is switched on. Settings
are at `http://<the Pi's name>.local`. To undo it: `sudo bash install.sh --remove`

Photos, settings and the hotspot's details are kept in `/var/lib/google-display`.

### How WiFi setup works

1. If the frame can't find a network it knows, it opens its own WiFi and shows a
   code to scan.
2. The phone joins and a setup page opens, where you pick your WiFi.
3. The frame closes its own WiFi and connects. If that fails, it says why and
   opens its WiFi again.

If the router goes off, saved photos keep playing. The setup WiFi opens after
3 minutes, and every 5 minutes the frame checks whether your network is back.
Use "Change WiFi" on the settings page to move it to another network.

### Updates

The frame checks GitHub every 6 hours, and when the settings page is opened. If
there is a newer version on `main`, the page lists the changes with an "Update now"
button. The frame:

1. loads the new version in a separate folder first, and refuses it if that fails
2. installs it and restarts the slideshow, without needing a password
3. goes back to the previous version if the new one keeps stopping in its first minute

Updates that change `install.sh` can't be installed from the page, because they need
the Pi's password. The page says so and shows the commands. Anyone who can push to
the GitHub repo can change what runs on the frame.

## Files

| File | Job |
|---|---|
| `frame.py` | Starts everything and syncs albums in the background |
| `player.py` | Draws the slideshow and transitions |
| `media.py` | Loads photos and videos, and picks what's next |
| `web.py`, `settings.html` | Settings page |
| `wifi.py`, `wifi.html` | WiFi setup hotspot and its page |
| `updater.py` | Updates from GitHub |
| `install.sh` | Sets up a Raspberry Pi |
| `test_wifi.py`, `test_updater.py` | Automatic checks: `python -m unittest` |
| `screen.py` | Screen times, and putting the monitor to sleep |
| `store.py` | Saves settings to `config.json` |
| `album_sync.py` | Copies shared albums into `frame_media/`; also runs on its own |

## Limits

- It reads the public shared-album page, not an official Google API, so a change
  by Google could break it. The frame keeps showing its saved copy if that happens.
- Anyone with an album link can view that album. Links are kept in `config.json`,
  which is not committed.
- The settings page has no password. With `--lan`, anyone on your network can
  open it and see the thumbnails.
- Videos play without sound.
- The screen times need the right time zone on the Pi. The settings page shows the
  time the frame thinks it is.
