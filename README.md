# Google Display

A landscape photo and video frame for a Raspberry Pi Zero 2 W (or similar) that
shows Google Photos shared albums. It also runs in a window on a PC.

## Status

- [x] Read shared albums and keep a local copy
- [x] Player with transitions and blurred sides
- [x] Settings page: albums, transitions, timing, order
- [ ] Tested on a real Raspberry Pi
- [ ] WiFi setup through the frame's own access point
- [ ] Start automatically when the Pi is switched on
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

Keys: right arrow or space for next, F for full screen, Esc or Q to quit.

## Files

| File | Job |
|---|---|
| `frame.py` | Starts everything and syncs albums in the background |
| `player.py` | Draws the slideshow and transitions |
| `media.py` | Loads photos and videos, and picks what's next |
| `web.py`, `settings.html` | Settings page |
| `store.py` | Saves settings to `config.json` |
| `album_sync.py` | Copies shared albums into `frame_media/`; also runs on its own |

## Limits

- It reads the public shared-album page, not an official Google API, so a change
  by Google could break it. The frame keeps showing its saved copy if that happens.
- Anyone with an album link can view that album. Links are kept in `config.json`,
  which is not committed.
- The settings page has no password. With `--lan`, anyone on your network can
  open it.
- Videos play without sound.
