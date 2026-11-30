#!/usr/bin/env python3
"""Make vertical reels (1080 x 1920, 30 fps, MP4) for @gcanth from the site's photographs or tips.

Reels reach far more people who do not follow you than photos do. Instagram's own
music cannot be added automatically, so these are made silent: post them from the
Instagram app and add a track there.

  python scripts/ig_reels.py photos <name> "<title>" <photo id> <photo id> ...
      Each photograph in turn, with its name and place. Tall and square photographs
      fill the screen with a slow push-in. Wide ones are shown whole over a soft,
      dark copy of themselves, and panoramas glide from one end to the other, so
      nothing important is cropped away. The title sits over the first photograph,
      and the reel ends on the signature and the site.
  python scripts/ig_reels.py tip <tip id>
      The tip from instagram-tips.json over its own photograph: the title first, then
      each slide's heading with its points or sentences appearing one at a time, each
      held long enough to read, then the question and the end card.

Everything stays inside the safe area: clear of Instagram's top bar, the caption and
buttons along the bottom and the like, comment and share buttons on the right, and
inside the 4:5 crop the feed shows.

Files are written to ig/reels/<name>.mp4. Do not upload them to the site's repository: they are large, and they are for posting from the Instagram app.
Needs ffmpeg, numpy and Pillow.
"""
import json, os, re, subprocess, sys
import numpy as np
from PIL import Image, ImageDraw, ImageOps, ImageFilter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ig_tips as T

ROOT = T.ROOT
W, H, FPS = 1080, 1920, 30
OUT = os.path.join(ROOT, "ig", "reels")

X0, X1 = 96, W - 150          # clear of the like, comment and share buttons on the right
LABEL_Y = 300                 # below Instagram's top bar, inside the 4:5 feed crop
Y0, Y1 = 390, 1390            # main content: inside the feed crop and above the caption
SHOT = 2.8                    # seconds each photograph is on screen (plus the dissolve): quick enough to hold attention
FIRST = 3.6                   # the first photograph, with the hook, a little longer
XF = 0.6                      # dissolve between shots
END = 3.0                     # end card
READ_WPS, READ_PAD, READ_MIN = 3.3, 0.5, 1.6   # reading time for each line of a tip
BG = np.array(T.BG, np.float32)


# ---------- small helpers ----------
def ease(t):
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


def load(path):
    return ImageOps.exif_transpose(Image.open(path)).convert("RGB")


def photo_path(data, pid):
    p = T.photo_by_id(data, pid)
    if not p:
        raise SystemExit(f"No photograph with id '{pid}' in photos.json")
    return p, os.path.join(ROOT, p.get("file") or f"images/{pid}.jpg")


def arr(im):
    return np.asarray(im, dtype=np.float32)


def layer():
    return Image.new("RGBA", (W, H), (0, 0, 0, 0))


class Layer:
    """A transparent overlay, kept as numpy arrays so it can be faded and raised cheaply."""
    def __init__(self, im):
        a = arr(im)
        self.rgb, self.a = a[..., :3], a[..., 3:] / 255.0
        ys = np.nonzero(self.a[..., 0].max(axis=1) > 0)[0]
        self.top, self.bot = (int(ys[0]), int(ys[-1]) + 1) if len(ys) else (0, 0)

    def onto(self, base, alpha, dy=0):
        if alpha <= 0.002 or self.bot <= self.top:
            return base
        t0, t1 = self.top, self.bot
        d0, d1 = t0 + dy, t1 + dy
        if d0 < 0 or d1 > H:
            return base
        a = self.a[t0:t1] * alpha
        base[d0:d1] = base[d0:d1] * (1 - a) + self.rgb[t0:t1] * a
        return base


def scrim(top=0.0, bottom=0.0, start=0.45):
    """Darkening: a band at the top for the label, a deeper one at the bottom for text."""
    y = np.arange(H, dtype=np.float32)[:, None, None]
    t = np.clip(1 - y / 420, 0, 1) * top
    b = np.clip((y - H * start) / (H * (0.86 - start)), 0, 1) ** 1.3 * bottom
    return 1 - np.clip(t + b, 0, 0.92)


def vignette():
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    r = np.sqrt(((xx - W / 2) / (W * 0.62)) ** 2 + ((yy - H * 0.47) / (H * 0.6)) ** 2)
    return np.clip(1.08 - 0.5 * r ** 2.2, 0.4, 1.0)[..., None]


VIG = None


def vig():
    global VIG
    if VIG is None:
        VIG = vignette()
    return VIG


# ---------- moving pictures ----------
def cover(im, zoom):
    """Crop of im filling the frame at `zoom` (1 = just fills), centred a little high."""
    iw, ih = im.size
    s = max(W / iw, H / ih) * zoom
    vw, vh = W / s, H / s
    x0, y0 = (iw - vw) / 2, (ih - vh) * 0.45
    return im.transform((W, H), Image.AFFINE, (vw / W, 0, x0, 0, vh / H, y0), resample=Image.BICUBIC)


def soft_back(im):
    """A blurred, darkened copy of the photograph that fills the frame."""
    b = ImageOps.fit(im, (W // 4, H // 4), Image.LANCZOS).filter(ImageFilter.GaussianBlur(10))
    b = b.resize((W, H), Image.BICUBIC).filter(ImageFilter.GaussianBlur(6))
    return arr(b) * 0.34 + BG * 0.25


class Shot:
    """One photograph on screen. kind: 'fill' (tall or square), 'fit' (wide) or 'pano'."""
    def __init__(self, im, force_fill=False):
        self.im = im
        a = im.width / im.height
        self.kind = "fill" if (a <= 1.05 or force_fill) else ("pano" if a > 1.9 else "fit")
        if self.kind == "fill":
            return
        self.back = soft_back(im)
        if self.kind == "fit":
            self.w = W
            self.h = int(round(W / a))
        else:
            self.h = 820
            self.w = int(round(self.h * a))
        self.src = im.resize((int(self.w * 1.06), int(self.h * 1.06)), Image.LANCZOS)
        self.cy = (Y0 + Y1) / 2 - 40       # leave room for the name below

    def box_bottom(self):
        return int(self.cy + self.h / 2) if self.kind != "fill" else None

    def frame(self, t):
        """t from 0 to 1 across the shot."""
        e = ease(t)
        if self.kind == "fill":
            return arr(cover(self.im, 1.0 + 0.07 * e))
        out = self.back.copy()
        if self.kind == "fit":
            s = 1.0 + 0.04 * e                     # gentle push-in on the photograph
            vw, vh = self.w * s, self.h * s
            sx = self.src.width / vw
            left, top = (W - vw) / 2, self.cy - vh / 2
            box = (int(max(0, left)), int(top), int(min(W, left + vw)), int(top + vh))
            img = self.src.transform((box[2] - box[0], box[3] - box[1]), Image.AFFINE,
                                     (sx, 0, (box[0] - left) * sx, 0, sx, (box[1] - top) * sx), resample=Image.BICUBIC)
        else:                                      # panorama: glide from one end to the other
            sx = self.src.width / (self.w * 1.06)
            travel = self.w - W
            x = travel * (0.04 + 0.92 * e)
            top = self.cy - self.h / 2
            box = (0, int(top), W, int(top + self.h))
            img = self.src.transform((W, self.h), Image.AFFINE, (sx, 0, x * sx, 0, sx, (box[1] - top) * sx + self.h * 0.03 * sx),
                                     resample=Image.BICUBIC)
        out[box[1]:box[1] + img.height, box[0]:box[0] + img.width] = arr(img)
        return out


# ---------- text layers ----------
def title_layer(title, kicker):
    lay = layer()
    d = ImageDraw.Draw(lay)
    for size in range(112, 60, -4):
        f = T.display(size)
        lines = T.wrap(d, title, f, X1 - X0)
        if len(lines) <= 3:
            break
    step = int(size * 1.08)
    y = Y1 - 60 - step * len(lines)
    if kicker:
        T.spaced(d, (X0, y - 60), kicker, T.mono(28), T.ACCENT + (255,))
    for ln in lines:
        d.text((X0, y), ln, font=f, fill=T.FG + (255,))
        y += step
    d.text((X0, y + 22), "@gcanth", font=T.mono(28), fill=T.MUTED + (255,))
    return Layer(lay)


def name_layer(p, y=None):
    """The photograph's name and place: below a wide photograph, or low on a full one."""
    lay = layer()
    d = ImageDraw.Draw(lay)
    tf = T.display(58)
    lines = T.wrap(d, p.get("title") or "", tf, X1 - X0)[:2]
    place = (p.get("location") or "").strip()
    hgt = len(lines) * 64 + (52 if place else 0)
    if y is None:
        y = Y1 - 40 - hgt
    if place:
        T.spaced(d, (X0, y), place, T.mono(26), T.ACCENT + (255,))
        y += 52
    for ln in lines:
        d.text((X0, y), ln, font=tf, fill=T.FG + (255,))
        y += 64
    return Layer(lay)


def end_layer(line="Photographs and prints at"):
    lay = layer()
    d = ImageDraw.Draw(lay)
    sig = Image.open(os.path.join(ROOT, "assets", "signature.png")).convert("RGBA")
    sw = 640
    sig = sig.resize((sw, int(sig.height * sw / sig.width)), Image.LANCZOS)
    sy = 640
    lay.alpha_composite(sig, ((W - sw) // 2, sy))
    y = sy + sig.height + 70
    f = T.body(36)
    d.text((W // 2, y), line, font=f, fill=T.MUTED + (255,), anchor="mm")
    d.text((W // 2, y + 70), T.SITE, font=T.display(64), fill=T.FG + (255,), anchor="mm")
    d.text((W // 2, y + 150), "@gcanth", font=T.mono(30), fill=T.ACCENT + (255,), anchor="mm")
    return Layer(lay)


# ---------- writing ----------
def write(frames_iter, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
           "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
           "-shortest", "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p", "-profile:v", "high",
           "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", path]
    pr = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for fr in frames_iter:
        pr.stdin.write(np.clip(fr, 0, 255).astype(np.uint8).tobytes())
    pr.stdin.close()
    if pr.wait():
        raise SystemExit("ffmpeg failed")
    return path


# ---------- photo reels ----------
def reel_photos(data, name, title, ids, kicker="Grant C Anthony"):
    shots, names = [], []
    for i, pid in enumerate(ids):
        p, path = photo_path(data, pid)
        sh = Shot(load(path), force_fill=(i == 0 and load(path).width / load(path).height <= 1.6))
        shots.append(sh)
        if sh.kind == "fill":
            names.append(name_layer(p))
        else:
            names.append(name_layer(p, y=sh.box_bottom() + 44))
    ttl = title_layer(title, kicker)
    endl = end_layer()
    starts, t = [], 0.0
    for i in range(len(shots)):
        starts.append(t)
        t += FIRST if i == 0 else SHOT
    end_at = t
    total = end_at + XF + END
    dark_fill = scrim(top=0.25, bottom=0.75)
    dark_first = scrim(top=0.3, bottom=0.88, start=0.38)
    v = vig()

    def picture(i, t):
        t0 = starts[i]
        t1 = (starts[i + 1] if i + 1 < len(starts) else end_at) + XF
        fr = shots[i].frame((t - t0) / (t1 - t0))
        if shots[i].kind == "fill":
            fr = fr * (dark_first if i == 0 else dark_fill)
        return fr * v

    def gen():
        for fi in range(int(round(total * FPS))):
            t = fi / FPS
            i = max(k for k, s in enumerate(starts) if s <= t + 1e-6)
            fr = picture(i, t)
            if i > 0 and t - starts[i] < XF:
                k = ease((t - starts[i]) / XF)
                fr = picture(i - 1, t) * (1 - k) + fr * k
            # words
            if i == 0 or (i == 1 and t - starts[1] < XF):
                out = 1 - ease((t - starts[1]) / 0.4) if len(starts) > 1 and t >= starts[1] - 0.4 else 1.0
                ttl.onto(fr, out)
            for k in range(1, len(shots)):
                a0 = starts[k] + 0.35
                a1 = (starts[k + 1] if k + 1 < len(starts) else end_at) - 0.1
                if a0 <= t <= a1 + 0.4:
                    a = ease((t - a0) / 0.5) * (1 - ease((t - a1) / 0.4))
                    names[k].onto(fr, a, dy=int(round(18 * (1 - ease((t - a0) / 0.5)))))
            if t >= end_at:                       # into the end card
                k = ease((t - end_at) / XF)
                fr = fr * (1 - k * 0.92) + BG * (k * 0.92)
                endl.onto(fr, k, dy=int(round(30 * (1 - ease((t - end_at) / 0.9)))))
            yield fr

    return write(gen(), os.path.join(OUT, f"{name}.mp4"))


# ---------- tip reels ----------
def read_time(text):
    return max(READ_MIN, len(text.split()) / READ_WPS + READ_PAD)


def sentences(text):
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", T.smart(text).strip())
    return [p for p in parts if p]


def tip_pages(post, data):
    """Each page: a heading and the lines that appear one after another."""
    p = T.photo_by_id(data, post["photo"])
    pages = []
    if post.get("type") == "settings":
        rows = T.settings_rows(p)
        if rows:
            pages.append({"h": "The settings", "rows": rows})
    for s in post.get("slides", []):
        if s.get("points"):
            pages.append({"h": s.get("h", ""), "items": [T.smart(x) for x in s["points"]], "numbered": True})
        else:
            pages.append({"h": s.get("h", ""), "items": sentences(s.get("t", "")), "numbered": False})
    return pages


def page_layers(pg):
    """Lay a page out to fit the safe area; return the heading layer and one layer per line."""
    probe = ImageDraw.Draw(layer())
    box = X1 - X0
    rows = pg.get("rows")
    for hs, bs in [(96, 56), (90, 54), (84, 50), (84, 48), (78, 46), (72, 44), (66, 42), (62, 40), (58, 38), (54, 36), (50, 34)]:
        hf, bf = T.display(hs), T.body(bs)
        hl = T.wrap(probe, pg["h"], hf, box) if pg["h"] else []
        hh = len(hl) * int(hs * 1.1) + (56 if hl else 0)
        if rows:
            blocks = [[lab, val] for lab, val in rows]
            bh = len(blocks) * (int(bs * 0.6) + int(hs * 0.8) + 40)
        else:
            indent = 78 if pg.get("numbered") else 0
            blocks = [T.wrap(probe, x, bf, box - indent) for x in pg["items"]]
            bh = sum(len(b) * int(bs * 1.38) for b in blocks) + 40 * (len(blocks) - 1)
        if hh + bh <= Y1 - Y0:
            break
    y = Y0 + max(0, (Y1 - Y0 - hh - bh) // 2 - 30)
    head = layer()
    d = ImageDraw.Draw(head)
    for ln in hl:
        d.text((X0, y), ln, font=hf, fill=T.FG + (255,))
        y += int(hs * 1.1)
    if hl:
        y += 56
    lines = []
    for i, b in enumerate(blocks):
        L = layer()
        d = ImageDraw.Draw(L)
        if rows:
            T.spaced(d, (X0, y), b[0], T.mono(int(bs * 0.56)), T.ACCENT + (255,))
            d.text((X0, y + int(bs * 0.6) + 8), b[1], font=T.display(int(hs * 0.72)), fill=T.FG + (255,))
            y += int(bs * 0.6) + int(hs * 0.8) + 40
        else:
            if pg.get("numbered"):
                d.text((X0, y + int(bs * 0.3)), f"{i + 1:02d}", font=T.mono(int(bs * 0.62)), fill=T.ACCENT + (255,))
            for ln in b:
                d.text((X0 + (78 if pg.get("numbered") else 0), y), ln, font=bf, fill=T.FG + (255,))
                y += int(bs * 1.38)
            y += 40
        lines.append(Layer(L))
    words = [" ".join(b) for b in blocks]
    return Layer(head), lines, words


def question_layer(post, data):
    lay = layer()
    d = ImageDraw.Draw(lay)
    y = Y0 + 40
    T.spaced(d, (X0, y), "Over to you", T.mono(28), T.ACCENT + (255,))
    y += 84
    for size in range(84, 48, -4):
        qf = T.display(size, italic=True)
        ql = T.wrap(d, post["question"], qf, X1 - X0)
        if len(ql) * int(size * 1.15) <= 520:
            break
    for ln in ql:
        d.text((X0, y), ln, font=qf, fill=T.FG + (255,))
        y += int(size * 1.15)
    d.text((X0, y + 40), "Tell me in the comments.", font=T.body(38), fill=T.MUTED + (255,))
    lesson = T.lesson_by_id(data, post.get("lesson"))
    if lesson:
        by = Y1 - 150
        d.line([(X0, by), (X1, by)], fill=T.LINE + (255,), width=2)
        T.spaced(d, (X0, by + 40), "The full lesson, free", T.mono(24), T.ACCENT + (255,))
        d.text((X0, by + 84), lesson["title"], font=T.display(50), fill=T.FG + (255,))
    return Layer(lay)


def reel_tip(data, tips, tip_id):
    post = next((t for t in tips["posts"] if t["id"] == tip_id), None)
    if not post:
        raise SystemExit(f"No tip with id '{tip_id}'")
    p, path = photo_path(data, post["photo"])
    im = load(path)
    series = tips.get("series", "Light, explained")
    no = T.number_of(tips, post)
    lab = layer()
    T.spaced(ImageDraw.Draw(lab), (X0, LABEL_Y), f"{series}  No. {no:02d}", T.mono(26), T.ACCENT + (255,))
    label = Layer(lab)
    ttl = title_layer(post["title"], post.get("kicker", ""))
    blurred = im.filter(ImageFilter.GaussianBlur(max(im.size) / 160))

    # timeline: cover, then each page (heading, then its lines one by one), the question, the end card
    events = []                                    # (layer, t_in, t_out)
    t = 0.0
    COVER = 3.0
    events.append((ttl, -1.0, COVER))           # on the very first frame: the hook is the thumbnail
    t = COVER
    for pg in tip_pages(post, data):
        head, lines, words = page_layers(pg)
        t0 = t + 0.3
        events.append([head, t0, None])
        t = t0 + 0.9
        for L, w in zip(lines, words):
            events.append([L, t, None])
            t += read_time(w)
        t += 0.4
        for e in events:
            if e[2] is None:
                e[2] = t
    q = question_layer(post, data)
    events.append((q, t + 0.3, None))
    t += 0.3 + max(4.2, read_time(post["question"]) + 1.6)
    end_at = t
    total = end_at + XF + END
    endl = end_layer("More free lessons at")
    # bright photographs (snow, sand, pale sky) need more darkening for the words to stand out
    lum = float(arr(cover(im, 1.0))[900:1500].mean())
    bright = lum > 110
    cover_dark = scrim(top=0.35, bottom=0.96, start=0.3) if bright else scrim(top=0.3, bottom=0.88, start=0.38)
    dim = 0.16 if bright else 0.26
    v = vig()

    def gen():
        for fi in range(int(round(total * FPS))):
            t = fi / FPS
            z = 1.0 + 0.10 * (t / total)                       # one slow push across the whole reel
            k = ease((t - COVER + 0.3) / 0.8)                  # from the sharp photograph to the soft, dark one
            if k < 1:
                fr = arr(cover(im, z)) * cover_dark
                if k > 0:
                    fr = fr * (1 - k) + (arr(cover(blurred, z)) * dim + BG * 0.2) * k
            else:
                fr = arr(cover(blurred, z)) * dim + BG * 0.2
            fr = fr * v
            label.onto(fr, 1 - ease((t - end_at) / 0.4))
            for L, a0, a1 in events:
                if t < a0:
                    continue
                a = ease((t - a0) / 0.45)
                if a1 is not None:
                    a *= 1 - ease((t - a1) / 0.35)
                L.onto(fr, a * (1 - ease((t - end_at) / 0.4)), dy=int(round(22 * (1 - ease((t - a0) / 0.45)))))
            if t >= end_at:
                kk = ease((t - end_at) / XF)
                fr = fr * (1 - kk * 0.85) + BG * (kk * 0.85)
                endl.onto(fr, kk, dy=int(round(30 * (1 - ease((t - end_at) / 0.9)))))
            yield fr

    return write(gen(), os.path.join(OUT, f"tip-{tip_id}.mp4"))


if __name__ == "__main__":
    with open(os.path.join(ROOT, "photos.json"), encoding="utf-8") as f:
        data = json.load(f)
    a = sys.argv[1:]
    if len(a) >= 4 and a[0] == "photos":
        print(reel_photos(data, a[1], a[2], a[3:]))
    elif len(a) == 2 and a[0] == "tip":
        print(reel_tip(data, T.load_tips(), a[1]))
    else:
        print(__doc__)
