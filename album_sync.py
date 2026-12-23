#!/usr/bin/env python3
"""Mirror Google Photos shared albums into a local folder for a photo frame.

    python3 album_sync.py LINK [LINK ...] [--out frame_media] [--size 1920]

Needs Python 3.8+ and nothing else. Run it again at any time: it downloads only
new items and removes ones that have left the album. If Google cannot be read,
the existing local copy is left alone.

This reads the public shared-album page, not an official Google API, so a change
to that page can break it.
"""
import argparse
import hashlib
import html as htmllib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")
VIDEO_KEY = "76647426"               # present only on video items
# Google's ready-made H.264 MP4 versions. 720p comes first: on a 1080p landscape
# screen a portrait video is shown about 608 pixels wide, so 720p loses nothing,
# downloads far faster and is much lighter for a small Pi to play.
VIDEO_SIZES = ("=m22", "=m37", "=m18")
TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.S)
BLOCK = re.compile(r"AF_initDataCallback\((\{.*?\})\);</script>", re.S)


class AlbumError(Exception):
    pass


def open_url(url, timeout=60):
    return urllib.request.urlopen(
        urllib.request.Request(url, headers={"User-Agent": UA}), timeout=timeout)


def looks_like_items(data):
    try:
        return isinstance(data[1][0][0], str) and isinstance(data[1][0][1][0], str)
    except (IndexError, TypeError, KeyError):
        return False


def read_album(link):
    """Return (items, complete, title). Raises AlbumError if the page can't be understood."""
    with open_url(link) as r:
        html = r.read().decode("utf-8", "replace")
    found = TITLE.search(html)
    title = htmllib.unescape(found.group(1)).strip() if found else ""
    title = re.sub(r"\s+-\s+Google Photos$", "", title) or "Album"
    for block in BLOCK.findall(html):
        start, end = block.find("data:"), block.rfind(", sideChannel")
        if start < 0 or end < 0:
            continue
        try:
            data = json.loads(block[start + 5:end])
        except ValueError:
            continue
        if not looks_like_items(data):
            continue
        items = []
        for raw in data[1]:
            extra = raw[-1] if isinstance(raw[-1], dict) else {}
            items.append({
                "id": raw[0], "base": raw[1][0],
                "width": raw[1][1], "height": raw[1][2],
                "taken_ms": raw[2], "video": VIDEO_KEY in extra,
            })
        more = data[2] if len(data) > 2 else None
        return items, not more, title
    raise AlbumError("no photos found: the album is empty, link sharing is off, "
                     "or Google changed the page")


def download(url, dest, want):
    """Download to a temporary file, then rename, so a power cut can't leave half a file."""
    tmp = dest.with_name(dest.name + ".part")
    try:
        with open_url(url) as r:
            kind = r.headers.get("Content-Type", "")
            if not kind.startswith(want):
                raise AlbumError(f"expected {want}, got {kind or 'nothing'}")
            expected, got = r.headers.get("Content-Length"), 0
            with open(tmp, "wb") as f:
                while True:
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
            if not got or (expected and got != int(expected)):
                raise AlbumError("download was cut short")
        os.replace(tmp, dest)
        return got
    finally:
        if tmp.exists():
            tmp.unlink()


def fetch_item(item, dest, size):
    if not item["video"]:
        return download(f"{item['base']}=w{size}-h{size}", dest, "image/")
    last = None
    for suffix in VIDEO_SIZES:
        try:
            return download(item["base"] + suffix, dest, "video/")
        except (AlbumError, urllib.error.HTTPError) as e:
            last = e
    raise AlbumError(f"no playable version ({last})")


def album_folder(link, root):
    return Path(root) / hashlib.sha1(link.encode()).hexdigest()[:10]


def sync(link, root, size=1920):
    """Sync one album. Returns a summary dict; raises if the album can't be read."""
    folder = album_folder(link, root)
    items, complete, title = read_album(link)
    folder.mkdir(parents=True, exist_ok=True)

    added = failed = size_total = 0
    playlist, keep = [], set()
    for item in items:
        ext = ".mp4" if item["video"] else ".jpg"
        name = hashlib.sha1(item["id"].encode()).hexdigest()[:16] + ext
        dest = folder / name
        keep.add(name)
        if not dest.exists():
            try:
                n = fetch_item(item, dest, size)
                added += 1
                size_total += n
                print(f"  + {'video' if item['video'] else 'photo'} {name} {n / 1e6:.1f} MB")
            except (AlbumError, OSError) as e:
                failed += 1
                print(f"  ! {name}: {e} (will retry next run)")
                continue
        playlist.append({"file": name, "video": item["video"], "width": item["width"],
                         "height": item["height"], "taken_ms": item["taken_ms"]})

    removed = 0
    if complete:  # never delete on the strength of a partial listing
        for f in folder.iterdir():
            if f.suffix in (".jpg", ".mp4") and f.name not in keep:
                f.unlink()
                preview = folder / "thumbs" / (f.name + ".jpg")
                if preview.exists():
                    preview.unlink()
                removed += 1
    else:
        print("  ! Large album: only the first page was read, so some items are missing "
              "and nothing was removed.")

    tmp = folder / "playlist.json.part"
    tmp.write_text(json.dumps(playlist, indent=1))
    os.replace(tmp, folder / "playlist.json")
    videos = sum(p["video"] for p in playlist)
    print(f"  {len(playlist) - videos} photos, {videos} videos | {added} new "
          f"({size_total / 1e6:.1f} MB), {removed} removed, {failed} failed")
    print(f"  saved in {folder}")
    return {"title": title, "photos": len(playlist) - videos, "videos": videos,
            "added": added, "removed": removed, "failed": failed, "complete": complete}


def main():
    ap = argparse.ArgumentParser(description="Mirror Google Photos shared albums locally.")
    ap.add_argument("links", nargs="+", help="shared album link(s)")
    ap.add_argument("--out", default="frame_media", type=Path)
    ap.add_argument("--size", default=1920, type=int, help="longest photo side, pixels")
    a = ap.parse_args()
    ok = True
    for n, link in enumerate(a.links, 1):
        print(f"Album {n}")
        try:
            result = sync(link, a.out, a.size)
            ok = ok and result["complete"] and not result["failed"]
        except (AlbumError, OSError) as e:
            ok = False
            print(f"  ! Could not sync: {e}. Existing local copy kept.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
