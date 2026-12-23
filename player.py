"""Draws the slideshow with SDL2: in a window on a PC, full screen on the Pi."""
import ctypes
import random
import time
from concurrent.futures import ThreadPoolExecutor

import sdl2
from sdl2 import syswm

from media import card, fit_scale, message
from screen import monitor_power

MOVE = 0.06         # how far the slow zoom travels
MOVING = ["crossfade", "slide", "wipe", "zoom", "black"]


def check(ok):
    if not ok:
        raise RuntimeError("SDL: " + sdl2.SDL_GetError().decode())
    return ok


def smooth(p):
    p = min(max(p, 0.0), 1.0)
    return p * p * (3 - 2 * p)


class Shown:
    """A slide that has been handed to the graphics chip."""

    def __init__(self, player, slide):
        self.player, self.slide = player, slide
        self.bg = player.texture(slide.bg) if slide.bg else None
        self.zoom_in = random.random() < 0.5
        self.move = slide.picture is not None and slide.path is not None
        if slide.video:
            self.pic = check(sdl2.SDL_CreateTexture(
                player.ren, sdl2.SDL_PIXELFORMAT_IYUV, sdl2.SDL_TEXTUREACCESS_STREAMING,
                *slide.size))
            self.upload(slide.video.first)
        else:
            self.pic = player.texture(slide.picture)
            slide.picture = None         # the graphics chip has it now
        self.since = None

    def upload(self, frame):
        ptr = ctypes.POINTER(ctypes.c_uint8)
        args = []
        for plane in frame.planes[:3]:
            args += [ctypes.cast(ctypes.c_void_p(plane.buffer_ptr), ptr), plane.line_size]
        check(sdl2.SDL_UpdateYUVTexture(self.pic, None, *args) == 0)

    def draw(self, zoom=1.0, dx=0.0):
        W, H = self.player.size
        if self.bg:
            self.player.copy(self.bg, dx, 0, W, H)
        scale, _ = fit_scale(self.slide.size, (W, H))
        w, h = self.slide.size[0] * scale * zoom, self.slide.size[1] * scale * zoom
        if self.slide.soft:         # room for the border, which is one picture pixel wide
            w, h = w + 2 * scale * zoom, h + 2 * scale * zoom
        self.player.copy(self.pic, dx + (W - w) / 2, (H - h) / 2, w, h, clip=dx)

    def close(self):
        self.slide.close()
        for t in (self.bg, self.pic):
            if t:
                sdl2.SDL_DestroyTexture(t)


class Player:
    def __init__(self, store, playlist, status, notice=lambda: None, fullscreen=False,
                 size=(1280, 720), screen=None):
        # status: what to say when there are no photos. notice: small card over the photos.
        # Both give (lines, text for a QR code or None).
        self.store, self.playlist = store, playlist
        self.status, self.notice = status, notice
        self.card = self.card_key = None
        self.screen, self.lit, self.look_at = screen, True, 0
        sdl2.SDL_SetHint(sdl2.SDL_HINT_RENDER_SCALE_QUALITY, b"linear")
        sdl2.SDL_SetHint(sdl2.SDL_HINT_VIDEO_ALLOW_SCREENSAVER, b"0")
        check(sdl2.SDL_Init(sdl2.SDL_INIT_VIDEO) == 0)
        flags = sdl2.SDL_WINDOW_RESIZABLE | sdl2.SDL_WINDOW_ALLOW_HIGHDPI
        if fullscreen:
            flags |= sdl2.SDL_WINDOW_FULLSCREEN_DESKTOP
        middle = sdl2.SDL_WINDOWPOS_CENTERED
        self.win = check(sdl2.SDL_CreateWindow(b"Google Display", middle, middle, *size, flags))
        self.ren = check(sdl2.SDL_CreateRenderer(
            self.win, -1, sdl2.SDL_RENDERER_PRESENTVSYNC | sdl2.SDL_RENDERER_TARGETTEXTURE))
        self.fullscreen = fullscreen
        sdl2.SDL_ShowCursor(0 if fullscreen else 1)
        self.layer, self.layer_size, self.size = None, None, size
        self.loader = ThreadPoolExecutor(1)
        self.current = self.incoming = self.future = None
        self.message_key = None
        self.version = -1
        self.dirty, self.skip, self.running = True, False, True
        self.kind, self.trans_start = "none", 0
        self.reload_wanted = False
        self.retry_at = 0
        self.wanted = None              # (path, is_video) picked on the settings page
        self.chosen = False             # is the slide being loaded one of those?
        self.measure()

    # --- drawing helpers -------------------------------------------------
    def measure(self):
        w, h = ctypes.c_int(), ctypes.c_int()
        sdl2.SDL_GetRendererOutputSize(self.ren, w, h)
        self.size = (max(w.value, 1), max(h.value, 1))

    def texture(self, image):
        # Everything is RGBA32, matching the off-screen layer below. SDL's renderer for the
        # Pi gets red and blue the wrong way round when some layouts are mixed.
        see_through = image.mode == "RGBA"
        data = (image if see_through else image.convert("RGBA")).tobytes()
        t = check(sdl2.SDL_CreateTexture(self.ren, sdl2.SDL_PIXELFORMAT_RGBA32,
                                         sdl2.SDL_TEXTUREACCESS_STATIC, *image.size))
        check(sdl2.SDL_UpdateTexture(t, None, data, image.width * 4) == 0)
        sdl2.SDL_SetTextureBlendMode(t, sdl2.SDL_BLENDMODE_BLEND if see_through
                                     else sdl2.SDL_BLENDMODE_NONE)
        return t

    def copy(self, tex, x, y, w, h, clip=None):
        """clip: keep the picture inside the screen-sized area that starts at x = clip."""
        if clip:
            sdl2.SDL_RenderSetClipRect(self.ren, sdl2.SDL_Rect(round(clip), 0, *self.size))
        sdl2.SDL_RenderCopyF(self.ren, tex, None, sdl2.SDL_FRect(x, y, w, h))
        if clip:
            sdl2.SDL_RenderSetClipRect(self.ren, None)

    def get_layer(self):
        if self.layer_size != self.size:
            if self.layer:
                sdl2.SDL_DestroyTexture(self.layer)
            self.layer = check(sdl2.SDL_CreateTexture(
                self.ren, sdl2.SDL_PIXELFORMAT_RGBA32, sdl2.SDL_TEXTUREACCESS_TARGET, *self.size))
            sdl2.SDL_SetTextureBlendMode(self.layer, sdl2.SDL_BLENDMODE_BLEND)
            self.layer_size = self.size
        return self.layer

    def clear(self):
        sdl2.SDL_SetRenderDrawColor(self.ren, 0, 0, 0, 255)
        sdl2.SDL_RenderClear(self.ren)

    def zoom(self, shown, now, config):
        if not (config["motion"] and shown.move):
            return 1.0
        life = config["seconds"] + 2 * config["transition_seconds"]
        p = min(max((now - shown.since) / life, 0), 1)
        return 1 + MOVE * (p if shown.zoom_in else 1 - p)

    def draw(self, now, config):
        old, new = self.current, self.incoming
        if not new:
            self.clear()
            if old:
                old.draw(self.zoom(old, now, config))
            return
        p = smooth((now - self.trans_start) / config["transition_seconds"])
        W, H = self.size
        zo = self.zoom(old, now, config) if old else 1
        zn = self.zoom(new, now, config)
        if self.kind == "slide":
            self.clear()
            old.draw(zo, -W * p)
            new.draw(zn, W * (1 - p))
            return
        if self.kind == "black":
            self.clear()
            (old.draw(zo) if p < 0.5 else new.draw(zn))
            sdl2.SDL_SetRenderDrawBlendMode(self.ren, sdl2.SDL_BLENDMODE_BLEND)
            sdl2.SDL_SetRenderDrawColor(self.ren, 0, 0, 0, round(255 * (1 - abs(2 * p - 1))))
            sdl2.SDL_RenderFillRect(self.ren, None)
            return
        # The rest build the new slide off screen, then lay it over the old one.
        layer = self.get_layer()
        sdl2.SDL_SetRenderTarget(self.ren, layer)
        self.clear()
        new.draw(zn)
        sdl2.SDL_SetRenderTarget(self.ren, None)
        self.clear()
        if old:
            old.draw(zo)
        if self.kind == "wipe":
            part = round(W * p)
            sdl2.SDL_SetTextureAlphaMod(layer, 255)
            if part:
                area = sdl2.SDL_Rect(0, 0, part, H)
                sdl2.SDL_RenderCopy(self.ren, layer, area, area)
        else:
            sdl2.SDL_SetTextureAlphaMod(layer, round(255 * p))
            grow = 1 + 0.15 * (1 - p) if self.kind == "zoom" else 1
            self.copy(layer, W * (1 - grow) / 2, H * (1 - grow) / 2, W * grow, H * grow)

    # --- slideshow logic -------------------------------------------------
    def show(self, path, video):
        """Show this item as soon as it's loaded. Safe to call from other threads."""
        self.wanted = (path, video)

    def showing(self):
        shown = self.incoming or self.current
        return shown and shown.slide.path

    def load(self, reload, showing):
        """Runs on the loader thread, so slow files never make the picture stutter."""
        if reload:
            self.playlist.last = showing or self.playlist.last
            self.playlist.reload()
        slide = self.playlist.load_next(self.size)
        if slide:
            return slide, None
        lines, qr = self.status()
        key = (tuple(lines), qr, self.size)
        if key == self.message_key:
            return None, key             # already on screen
        return message(lines, self.size, qr), key

    def events(self):
        e = sdl2.SDL_Event()
        while sdl2.SDL_PollEvent(e):
            if e.type == sdl2.SDL_QUIT:
                self.running = False
            elif e.type == sdl2.SDL_WINDOWEVENT:
                self.measure()
                self.dirty = True
            elif e.type == sdl2.SDL_KEYDOWN:
                key = e.key.keysym.sym
                if key in (sdl2.SDLK_ESCAPE, sdl2.SDLK_q):
                    self.running = False
                elif key in (sdl2.SDLK_RIGHT, sdl2.SDLK_SPACE):
                    self.skip = True
                elif key == sdl2.SDLK_f:
                    self.fullscreen = not self.fullscreen
                    sdl2.SDL_SetWindowFullscreen(
                        self.win, sdl2.SDL_WINDOW_FULLSCREEN_DESKTOP if self.fullscreen else 0)
                    sdl2.SDL_ShowCursor(0 if self.fullscreen else 1)

    def finished(self, now, config):
        """Has the current slide had its time?"""
        c = self.current
        if c is None or self.skip or self.message_key:
            return True
        if c.slide.video:
            v = c.slide.video
            return v.ended or (v.started_at is not None
                               and now - v.started_at >= config["video_max_seconds"])
        return now - c.since >= config["seconds"] + (config["transition_seconds"]
                                                     if self.kind != "none" else 0)

    def step(self, now):
        """Advance to time `now` and draw. Returns True while something is moving."""
        config = self.store.get()
        if self.store.version != self.version:
            self.version, self.reload_wanted = self.store.version, True

        if self.incoming and now - self.trans_start >= config["transition_seconds"]:
            if self.current:
                self.current.close()
            self.current, self.incoming = self.incoming, None
            if self.current.slide.video:
                self.current.slide.video.start(now)
            self.dirty = True

        if self.wanted and (self.future is None or self.future.done()):
            unused = None                        # make way for the item someone picked
            if self.future:
                ready = self.discard(self.future)
                unused = None if self.chosen else ready
            (path, video), self.wanted = self.wanted, None
            self.future = self.loader.submit(
                lambda: (self.playlist.load_chosen(path, video, self.size, unused), None))
            self.chosen = True
        elif self.future is None and now >= self.retry_at:
            self.future = self.loader.submit(self.load, self.reload_wanted, self.showing())
            self.reload_wanted = self.chosen = False
        elif self.future and self.future.done() and self.reload_wanted and not self.chosen:
            self.discard(self.future)            # chosen under the old settings
            self.future = None
            self.retry_at = 0
        elif self.future and self.future.done() and not self.incoming \
                and (self.chosen or self.finished(now, config)):
            slide, key = self.future.result()
            self.future, self.chosen = None, False
            if key:
                self.retry_at = now + 2          # nothing to show yet, so look again soon
                self.reload_wanted = True
            if slide:
                self.begin(slide, key, now, config)
        self.skip = self.skip and not self.incoming

        moving = bool(self.incoming)
        if self.current:
            if self.current.slide.video:
                frame = self.current.slide.video.due(now)
                if frame is not None:
                    self.current.upload(frame)
                    self.dirty = True
                moving = moving or not self.current.slide.video.ended
            elif self.current.move and config["motion"]:
                moving = self.dirty = True
        self.update_card()
        if self.dirty or self.incoming:
            self.draw(now, config)
            if self.card:
                tex, (w, h) = self.card
                margin = self.size[1] * 0.04
                self.copy(tex, margin, self.size[1] - h - margin, w, h)
            self.dirty = False
            self.drawn = True
        else:
            self.drawn = False
        return moving

    @staticmethod
    def discard(future):
        """Drop a loaded slide that won't be shown. Returns its path."""
        try:
            slide = future.result()[0]
        except Exception:
            return None
        if slide:
            slide.close()
        return slide and slide.path

    def update_card(self):
        wanted = None if self.message_key else self.notice()
        key = wanted and (tuple(wanted[0]), wanted[1], self.size)
        if key == self.card_key:
            return
        if self.card:
            sdl2.SDL_DestroyTexture(self.card[0])
        self.card, self.card_key, self.dirty = None, key, True
        if wanted:
            image = card(wanted[0], self.size, wanted[1])
            self.card = self.texture(image), image.size

    def begin(self, slide, key, now, config):
        notice_to_notice = bool(key and self.message_key)   # text fading into text is a mess
        self.message_key = key
        shown = Shown(self, slide)
        shown.since = now
        kind = config["transition"]
        self.kind = random.choice(MOVING) if kind == "random" else kind
        self.skip = False
        if notice_to_notice:
            self.kind = "none"
        if self.current is None or self.kind == "none":
            if self.current:
                self.current.close()
            self.current = shown
            if slide.video:
                slide.video.start(now)
            self.dirty = True
        else:
            self.incoming, self.trans_start = shown, now

    # --- switching the screen off and on -----------------------------------
    def power(self, on):
        """Put the monitor to sleep or wake it. Only possible on the Pi."""
        info = syswm.SDL_SysWMinfo()
        sdl2.SDL_VERSION(info.version)
        if not syswm.SDL_GetWindowWMInfo(self.win, info) \
                or info.subsystem != syswm.SDL_SYSWM_KMSDRM:
            return
        if not monitor_power(info.info.kmsdrm.drm_fd, on):
            print("screen: the monitor can't be switched, so it will show black instead")

    def follow_schedule(self, now):
        """Returns False while the screen should be off."""
        if self.screen is None or now < self.look_at:
            return self.lit
        self.look_at = now + 0.5
        on = self.screen.on()
        if on == self.lit:
            return on
        print(f"screen: {'on' if on else 'off'}")
        if on:
            self.power(True)
            self.dirty = True
        else:
            for shown in (self.current, self.incoming):
                if shown:
                    shown.close()
            self.current = self.incoming = self.message_key = None
            for _ in range(2):          # both of the screen's buffers
                self.clear()
                sdl2.SDL_RenderPresent(self.ren)
            time.sleep(0.1)
            self.power(False)
        self.lit = on
        return on

    def run(self):
        try:
            while self.running:
                t = time.monotonic()
                self.events()
                if not self.follow_schedule(t):
                    time.sleep(0.2)
                    continue
                moving = self.step(t)
                if self.drawn:
                    sdl2.SDL_RenderPresent(self.ren)
                # Video frames and still pictures don't need a full-speed loop.
                pause = 0.004 if moving else 0.05
                spent = time.monotonic() - t
                if not self.drawn or spent < 0.004:
                    time.sleep(pause)
        except KeyboardInterrupt:
            pass
        finally:
            self.close()

    def close(self):
        for shown in (self.current, self.incoming):
            if shown:
                shown.close()
        self.current = self.incoming = None
        if not self.lit:
            self.power(True)
        self.loader.shutdown(wait=True)
        if self.future:
            self.discard(self.future)
        sdl2.SDL_DestroyRenderer(self.ren)
        sdl2.SDL_DestroyWindow(self.win)
        sdl2.SDL_Quit()
