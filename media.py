"""Loads photos and videos ready for the player. Nothing here touches the screen."""
import json
import queue
import random
import threading
from pathlib import Path

import av
import qrcode
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from album_sync import album_folder

FILL_LIMIT = 1.08   # crop up to this much to fill the screen instead of showing thin side bars


class Slide:
    """bg: small blurred backdrop, or None if the picture fills the screen."""

    def __init__(self, picture=None, bg=None, video=None, size=None, path=None):
        self.picture, self.bg, self.video, self.path = picture, bg, video, path
        self.size = size or picture.size
        self.soft = False       # True once the picture has a see-through border

    def close(self):
        if self.video:
            self.video.close()


def fit_scale(size, screen):
    """Scale that shows the whole picture, or fills the screen if that crops very little."""
    contain = min(screen[0] / size[0], screen[1] / size[1])
    cover = max(screen[0] / size[0], screen[1] / size[1])
    return (cover, True) if cover / contain <= FILL_LIMIT else (contain, False)


def backdrop(image, screen):
    small = ImageOps.fit(image, (max(screen[0] // 8, 16), max(screen[1] // 8, 16)),
                         Image.Resampling.BILINEAR)
    small = small.filter(ImageFilter.GaussianBlur(small.height / 14))
    return ImageEnhance.Brightness(small).enhance(0.55)


def soften(im):
    """Add a see-through border one pixel wide.

    Graphics chips cut a picture off at whole screen pixels, so during the slow zoom its
    edges would visibly jump. Fading out across the last pixel lets them glide instead.
    """
    w, h = im.size
    out = Image.new("RGB", (w + 2, h + 2))
    for at in ((0, 1), (2, 1), (1, 0), (1, 2), (1, 1)):    # border takes the edge's colour
        out.paste(im, at)
    alpha = Image.new("L", out.size, 0)
    alpha.paste(255, (1, 1, w + 1, h + 1))
    out.putalpha(alpha)
    return out


def load_photo(path, screen):
    with Image.open(path) as im:
        im.draft("RGB", screen)          # lets the JPEG decoder skip detail we'd throw away
        im = ImageOps.exif_transpose(im).convert("RGB")
    scale, fills = fit_scale(im.size, screen)
    if scale < 1:
        im = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))),
                       Image.Resampling.LANCZOS)
    if fills:                               # its edges are never on show
        return Slide(picture=im, path=path)
    slide = Slide(picture=soften(im), bg=backdrop(im, screen), size=im.size, path=path)
    slide.soft = True
    return slide


class Video:
    """Decodes on its own thread and hands over whichever frame is due."""

    def __init__(self, path):
        self.queue = queue.Queue(maxsize=5)
        self.stop = threading.Event()
        self.ended = False
        self.started_at = None
        self.pending = None
        self.first_pts = None
        self.error = None
        self.thread = threading.Thread(target=self._decode, args=(path,), daemon=True)
        self.thread.start()
        first = self.queue.get()
        if first is None:
            raise OSError(f"video won't play: {self.error or 'no pictures in it'}")
        self.first = first[1]

    def _put(self, item):
        while not self.stop.is_set():
            try:
                self.queue.put(item, timeout=0.2)
                return
            except queue.Full:
                pass

    def _decode(self, path):
        try:
            with av.open(str(path)) as box:
                stream = box.streams.video[0]
                stream.thread_type = "AUTO"
                for frame in box.decode(stream):
                    if self.stop.is_set():
                        return
                    if frame.format.name != "yuv420p":
                        frame = frame.reformat(format="yuv420p")
                    t = frame.time or 0.0
                    if self.first_pts is None:
                        self.first_pts = t
                    self._put((t - self.first_pts, frame))
        except Exception as e:           # a damaged file must never stop the frame
            self.error = e
        finally:
            self._put(None)

    def start(self, now):
        self.started_at = now

    def due(self, now):
        """Newest frame due by now, or None if the picture shouldn't change."""
        if self.started_at is None or self.ended:
            return None
        newest = None
        while True:
            if self.pending is None:
                try:
                    self.pending = self.queue.get_nowait()
                except queue.Empty:
                    return newest
                if self.pending is None:
                    self.ended = True
                    return newest
            if self.pending[0] > now - self.started_at:
                return newest
            newest, self.pending = self.pending[1], None

    def close(self):
        self.stop.set()


def load_video(path, screen):
    video = Video(path)
    try:
        still = video.first.to_image()
        _, fills = fit_scale(still.size, screen)
        return Slide(bg=None if fills else backdrop(still, screen), video=video,
                     size=still.size, path=path)
    except Exception:
        video.close()
        raise


def text_block(draw, lines, x, y, width, height):
    """First line large, the rest smaller, each shrunk if it would be too wide."""
    for n, line in enumerate(lines):
        size = height * (0.075 if n == 0 else 0.042)
        font = ImageFont.load_default(size)
        while size > 10 and draw.textlength(line, font=font) > width:
            size *= 0.94
            font = ImageFont.load_default(size)
        draw.text((x, y), line, font=font, anchor="lt",
                  fill=(245, 245, 245) if n == 0 else (190, 197, 206))
        y += size * 1.9
    return y


def qr_image(text, size):
    code = qrcode.QRCode(border=2)
    code.add_data(text)
    code.make()
    rows = code.get_matrix()
    im = Image.new("1", (len(rows), len(rows)), 1)
    im.putdata([0 if dark else 1 for row in rows for dark in row])
    step = max(1, round(size / len(rows)))      # whole pixels, so it stays easy to scan
    return im.resize((len(rows) * step,) * 2, Image.Resampling.NEAREST).convert("RGB")


def message(lines, screen, qr=None):
    """A full-screen notice, with an optional QR code on the left."""
    im = Image.new("RGB", screen, (24, 27, 32))
    draw = ImageDraw.Draw(im)
    W, H = screen
    x, width = W * 0.12, W * 0.76
    if qr:
        code = qr_image(qr, H * 0.42)
        im.paste(code, (round(W * 0.07), (H - code.height) // 2))
        x = W * 0.07 + code.width + W * 0.05
        width = W * 0.95 - x
    text_block(draw, lines, x, H * 0.32, width, H)
    return Slide(picture=im)


def card(lines, screen, qr=None):
    """A small notice that sits over the slideshow."""
    W, H = screen
    im = Image.new("RGB", (round(W * 0.62), round(H * 0.26)), (24, 27, 32))
    x = H * 0.035
    if qr:
        code = qr_image(qr, H * 0.21)
        im.paste(code, (round(x), (im.height - code.height) // 2))
        x += code.width + H * 0.035
    bottom = text_block(ImageDraw.Draw(im), lines, x, H * 0.04, im.width - x - H * 0.03, H * 0.6)
    return im if qr else im.crop((0, 0, im.width, min(im.height, round(bottom))))


class Playlist:
    def __init__(self, store, root):
        self.store, self.root = store, Path(root)
        self.items, self.queue, self.last = [], [], None

    def reload(self):
        config, items = self.store.get(), []
        for album in config["albums"]:
            if not album["enabled"]:
                continue
            folder = album_folder(album["link"], self.root)
            try:
                listed = json.loads((folder / "playlist.json").read_text())
            except (OSError, ValueError):
                continue
            for entry in listed:
                if config["videos"] or not entry["video"]:
                    items.append((entry["taken_ms"] or 0, folder / entry["file"], entry["video"]))
        if config["order"] != "shuffle":
            items.sort(key=lambda i: i[0], reverse=config["order"] == "newest")
        self.items, self.shuffle, self.queue = items, config["order"] == "shuffle", []
        if not self.shuffle:             # carry on from where we were, not from the top
            paths = [i[1] for i in items]
            if self.last in paths:
                self.queue = items[paths.index(self.last) + 1:]

    def next(self):
        """(path, is_video), or None when there is nothing to show."""
        if not self.items:
            return None
        if not self.queue:
            self.queue = list(self.items)
            if self.shuffle:
                random.shuffle(self.queue)
                if len(self.queue) > 1 and self.queue[0][1] == self.last:
                    self.queue.append(self.queue.pop(0))
        _, path, video = self.queue.pop(0)
        self.last = path
        return path, video

    def load_next(self, screen):
        """Load the next item that works, or None if none do."""
        for _ in range(len(self.items)):
            path, video = self.next()
            try:
                return (load_video if video else load_photo)(path, screen)
            except Exception as e:
                print(f"skipping {path.name}: {e}")
        return None
