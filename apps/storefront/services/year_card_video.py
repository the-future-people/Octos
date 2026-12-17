"""
The year-end card as a short video, for WhatsApp (17 Dec 2026).

Khofi saw the moving card page and wanted customers to feel it in their chat,
not as a still picture. A business may only start a WhatsApp conversation with
an approved template, and a template can carry a video in its header, so each
customer gets their own card, told as a story in about ten seconds:

  0s    red, "Your 2026 with us / Thank you, Ama!", confetti falling: the
        first frame is what the chat shows before they press play
  2.4s  the red lifts like a curtain to the top, uncovering the cream
  3.1s  the medal drops onto the gold edge and bounces
  3.7s  the tiles pop in one by one; the order count runs up
  5s    the biggest month slides up, then the thank-you
  6.5s  Afehyia pa! pops with a burst of confetti, and keeps a gentle beat
  7.3s  the wishes and the signature; the finished card holds to the end

Drawn with the card picture's own pieces (year_card_image: its fonts,
colours, emoji and helpers), frame by frame in Pillow, joined by ffmpeg into a
720 x 1280 MP4 of about 0.6 MB. No sound: most people watch muted.
"""
import math
import os
import random
import shutil
import subprocess
import tempfile

from PIL import Image, ImageDraw

from apps.storefront.services import year_card_image as yci

S, W = yci.S, yci.W                     # 2, 1080
H = 1920                                # 9:16, played at 720 x 1280
FPS = 30
DURATION = 10.6
font, emoji, width, wrap = yci._font, yci._emoji, yci._width, yci._wrap
RED, RED_DARK, GOLD, AMBER, CREAM = yci.RED, yci.RED_DARK, yci.GOLD, yci.AMBER, yci.CREAM
INK, MUTED, DEEP_RED, PINK, WHITE = yci.INK, yci.MUTED, yci.DEEP_RED, yci.PINK, yci.WHITE
TILE, TILE_LINE, BOX_LINE = yci.TILE, yci.TILE_LINE, yci.BOX_LINE

HEADER = 330 * S                        # where the red comes to rest (the wave's ends)


def _ffmpeg():
    path = shutil.which('ffmpeg')
    if not path:
        raise RuntimeError('ffmpeg is not installed here')
    return path


def render(card, seconds=DURATION):
    """The card as MP4 bytes. Raises when the video can't be made."""
    with tempfile.TemporaryDirectory() as folder:
        out = os.path.join(folder, 'card.mp4')
        _frames(card, out, seconds)
        with open(out, 'rb') as f:
            return f.read()


# ── Easing ──────────────────────────────────────────────────────────────

def clamp(x):
    return max(0.0, min(1.0, x))


def span(t, start, length):
    return clamp((t - start) / length)


def ease_out(p):
    return 1 - (1 - p) ** 3


def ease_in_out(p):
    return 4 * p ** 3 if p < 0.5 else 1 - (-2 * p + 2) ** 3 / 2


def back_out(p, s=1.9):
    p -= 1
    return 1 + (s + 1) * p ** 3 + s * p ** 2


def bounce(p):
    if p < 1 / 2.75:
        return 7.5625 * p * p
    if p < 2 / 2.75:
        p -= 1.5 / 2.75
        return 7.5625 * p * p + .75
    if p < 2.5 / 2.75:
        p -= 2.25 / 2.75
        return 7.5625 * p * p + .9375
    p -= 2.625 / 2.75
    return 7.5625 * p * p + .984375


# ── Sprites: each piece of the card drawn once, on its own ───────────────

def text_sprite(text, f, colour):
    probe = ImageDraw.Draw(Image.new('RGBA', (1, 1)))
    l, t, r, b = probe.textbbox((0, 0), text, font=f)
    img = Image.new('RGBA', (int(r) + 8, int(b) + 8), (0, 0, 0, 0))
    ImageDraw.Draw(img).text((4, 4), text, font=f, fill=colour)
    return img


def heading_sprite(text):
    f = font('serif7', 20)
    s = text_sprite(text, f, GOLD)
    img = Image.new('RGBA', (s.width + 2 * 44 * S, s.height), (0, 0, 0, 0))
    img.paste(s, (44 * S, 0), s)
    d = ImageDraw.Draw(img)
    y = s.height // 2 + 2 * S
    d.line([(4 * S, y), (32 * S, y)], fill=(255, 226, 226), width=S)
    d.line([(img.width - 32 * S, y), (img.width - 4 * S, y)], fill=(255, 226, 226), width=S)
    return img


def brand_sprite():
    f = font('bold', 12)
    a, b = text_sprite('FARHAT ', f, WHITE), text_sprite(' PRINTING  PRESS', f, GOLD)
    img = Image.new('RGBA', (a.width + b.width - 8, max(a.height, b.height)), (0, 0, 0, 0))
    img.paste(a, (0, 0), a)
    img.paste(b, (a.width - 8, 0), b)
    return img


def medal_sprite(ordered):
    r = 46 * S
    size = 2 * (r + 5 * S) + 4
    img = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    c = size / 2
    d.ellipse([c - r - 5 * S, c - r - 5 * S, c + r + 5 * S, c + r + 5 * S], fill=(255, 245, 225))
    d.ellipse([c - r, c - r, c + r, c + r], fill=(250, 200, 40))
    pic = emoji('trophy' if ordered else 'gift', 50)
    img.paste(pic, (int(c - pic.width / 2), int(c - pic.height / 2)), pic)
    return img


def tile_sprite(emo, value, label, tw, th):
    img = Image.new('RGBA', (tw + 2, th + 2), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, tw, th], radius=12 * S, fill=TILE, outline=TILE_LINE, width=S)
    pic = emoji(emo, 22)
    img.paste(pic, (int(tw / 2 - pic.width / 2), 12 * S), pic)
    y = 42 * S
    for line in wrap(d, [(value, font('serif', 20), DEEP_RED)], tw - 12 * S) if value else []:
        text = ''.join(t for t, _, _ in line)
        d.text(((tw - width(d, text, font('serif', 20))) / 2, y), text, font=font('serif', 20), fill=DEEP_RED)
        y += 24 * S
    for line in wrap(d, [(label, font('regular', 12), MUTED)], tw - 12 * S):
        text = ''.join(t for t, _, _ in line)
        d.text(((tw - width(d, text, font('regular', 12))) / 2, y + 2 * S), text, font=font('regular', 12), fill=MUTED)
        y += 16 * S
    return img


def tile_height(tiles, tw):
    d = ImageDraw.Draw(Image.new('RGB', (1, 1)))
    hs = []
    for _, value, label in tiles:
        h = 44 * S
        if value:
            h += len(wrap(d, [(value, font('serif', 20), DEEP_RED)], tw - 12 * S)) * 24 * S
        h += len(wrap(d, [(label, font('regular', 12), MUTED)], tw - 12 * S)) * 16 * S
        hs.append(h + 10 * S)
    return max(hs)


def box_sprite(emo, segments, outline):
    side = 24 * S
    bw = W - 2 * side
    text_w = bw - 72 * S
    d0 = ImageDraw.Draw(Image.new('RGB', (1, 1)))
    lines = wrap(d0, segments, text_w)
    h = max(52 * S, len(lines) * 20 * S + 24 * S)
    img = Image.new('RGBA', (bw + 4, h + 4), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, bw, h], radius=12 * S, fill=TILE, outline=outline, width=S + 1)
    pic = emoji(emo, 26)
    img.paste(pic, (16 * S, int(h / 2 - pic.height / 2)), pic)
    y = 12 * S
    for line in lines:
        x = 56 * S
        for text, f, colour in line:
            d.text((x, y), text, font=f, fill=colour)
            x += width(d, text, f)
        y += 20 * S
    return img


def paragraph_sprite(segments, max_w, line_h):
    d0 = ImageDraw.Draw(Image.new('RGB', (1, 1)))
    lines = wrap(d0, segments, max_w)
    img = Image.new('RGBA', (W, len(lines) * line_h + 10 * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    y = 0
    for line in lines:
        total = sum(width(d, t, f) for t, f, _ in line)
        x = (W - total) / 2
        for text, f, colour in line:
            d.text((x, y), text, font=f, fill=colour)
            x += width(d, text, f)
        y += line_h
    return img


def thanks_sprite(line):
    f = font('bold', 17)
    pray = emoji('pray', 20)
    s = text_sprite(line, f, DEEP_RED)
    img = Image.new('RGBA', (s.width + 8 * S + pray.width, max(s.height, pray.height) + 4), (0, 0, 0, 0))
    img.paste(s, (0, 0), s)
    img.paste(pray, (s.width + 4 * S, 0), pray)
    return img


def band_sprite():
    band_h, side = 58 * S, 40 * S
    bw = W - 2 * side
    img = Image.new('RGBA', (bw, band_h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, bw, band_h], radius=band_h // 2, fill=PINK)
    f = font('serif', 30)
    ww = width(d, 'Afehyia pa!', f)
    d.text(((bw - ww) / 2, 8 * S), 'Afehyia pa!', font=f, fill=DEEP_RED)
    return img, ww


def signature_sprite():
    img = Image.new('RGBA', (W, 50 * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    heart = emoji('heart', 14)
    d.line([(70 * S, 7 * S), (W / 2 - 14 * S, 7 * S)], fill=TILE_LINE, width=S)
    d.line([(W / 2 + 14 * S, 7 * S), (W - 70 * S, 7 * S)], fill=TILE_LINE, width=S)
    img.paste(heart, (int(W / 2 - heart.width / 2), 0), heart)
    s = text_sprite('With love, the Farhat Printing Press family', font('regular', 13), MUTED)
    img.paste(s, (int(W / 2 - s.width / 2), 22 * S), s)
    return img


# ── Putting a sprite down, faded, moved and scaled ──────────────────────

def put(frame, sprite, cx, top, alpha=1.0, scale=1.0, dy=0, rotate=0.0):
    if alpha <= 0.01 or scale <= 0.01:
        return
    s = sprite
    if abs(scale - 1) > 0.005:
        s = s.resize((max(1, int(s.width * scale)), max(1, int(s.height * scale))), Image.BILINEAR)
    if rotate:
        s = s.rotate(rotate, resample=Image.BICUBIC, expand=True)
    if alpha < 0.999:
        a = s.getchannel('A').point(lambda v: int(v * alpha))
        s = s.copy()
        s.putalpha(a)
    # Scaled about its own centre; kept on the frame.
    x = int(cx - s.width / 2)
    y = int(top + dy + sprite.height / 2 - s.height / 2)
    paste(frame, s, x, y)


def paste(frame, s, x, y):
    """alpha_composite that crops whatever falls off the frame."""
    l, t = max(0, -x), max(0, -y)
    r, b = min(s.width, W - x), min(s.height, H - y)
    if r <= l or b <= t:
        return
    frame.alpha_composite(s.crop((l, t, r, b)) if (l or t or r < s.width or b < s.height) else s, (x + l, y + t))


# ── Confetti ────────────────────────────────────────────────────────────

class Confetti:
    COLOURS = [GOLD, AMBER, (255, 236, 236), (255, 255, 255)]

    def __init__(self, seed):
        rng = random.Random(seed)
        self.rng = rng
        self.pieces = []
        self.shapes = {}
        for _ in range(30):
            self.pieces.append(self._piece(rng.uniform(-H * 0.2, H * 0.9), rng.uniform(0, 3)))
        self.burst = []

    def _shape(self, colour, w, h):
        key = (colour, w, h)
        if key not in self.shapes:
            base = Image.new('RGBA', (w, h), colour + (235,))
            self.shapes[key] = [base.rotate(a, expand=True, resample=Image.BICUBIC) for a in range(0, 180, 12)]
        return self.shapes[key]

    def _piece(self, y, phase):
        rng = self.rng
        colour = rng.choice(self.COLOURS)
        w, h = rng.choice([(10, 4), (8, 4), (6, 6), (12, 4)])
        return dict(x=rng.uniform(0, W), y=y, vy=rng.uniform(140, 260) * S / 2, sway=rng.uniform(10, 30) * S,
                    freq=rng.uniform(0.8, 1.8), phase=phase, spin=rng.uniform(-3, 3),
                    shapes=self._shape(colour, w * S, h * S))

    def start_burst(self, cx, cy):
        rng = self.rng
        for _ in range(70):
            ang = rng.uniform(math.pi * 1.05, math.pi * 1.95)
            sp = rng.uniform(500, 1100) * S / 2
            p = self._piece(cy, rng.uniform(0, 3))
            p.update(x=cx + rng.uniform(-200, 200), y=cy, bx=math.cos(ang) * sp, by=math.sin(ang) * sp, life=0.0)
            self.burst.append(p)

    def draw(self, frame, t, dt, limit_y=None):
        for p in self.pieces:
            p['y'] += p['vy'] * dt
            if p['y'] > (limit_y or H) + 20:
                p['y'] = -20
                p['x'] = self.rng.uniform(0, W)
            x = p['x'] + math.sin(t * p['freq'] * 2 + p['phase']) * p['sway']
            shape = p['shapes'][int((t * p['spin'] * 4 + p['phase'] * 5)) % len(p['shapes'])]
            if limit_y is None or p['y'] < limit_y:
                paste(frame, shape, int(x) % W, int(p['y']))
        alive = []
        for p in self.burst:
            p['life'] += dt
            p['by'] += 1500 * S / 2 * dt          # gravity
            p['bx'] *= 0.985
            p['x'] += p['bx'] * dt
            p['y'] += p['by'] * dt
            if p['y'] < H + 20 and p['life'] < 3.5:
                shape = p['shapes'][int(p['life'] * 20 + p['phase'] * 5) % len(p['shapes'])]
                if 0 <= p['x'] < W - 30 and p['y'] > 0:
                    paste(frame, shape, int(p['x']), int(p['y']))
                alive.append(p)
        self.burst = alive


# ── The story ───────────────────────────────────────────────────────────

def _frames(card, out, seconds):
    ordered = card.kind == 'ORDERED'
    stats = card.stats or {}

    # The red, full height, cached once.
    red = Image.new('RGBA', (W, H), RED)
    dr = ImageDraw.Draw(red)
    for y in range(H):
        t = y / H
        dr.line([(0, y), (W, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(RED, RED_DARK)) + (255,))

    brand = brand_sprite()
    heading = heading_sprite(f'Your {card.year} with us' if ordered else "Season's greetings")
    big = font('serif', 54 if not card.first_name or len(card.first_name) <= 9 else 44)
    thank = text_sprite('Thank you,' if card.first_name else 'Thank you!', big, WHITE)
    name = text_sprite(f'{card.first_name}!', big, GOLD) if card.first_name else None
    sub = text_sprite('You made this year special for us.' if ordered else 'For being part of the Farhat family.',
                      font('regular', 16), WHITE)
    medal = medal_sprite(ordered)

    side, gap = 24 * S, 10 * S
    tw = (W - 2 * side - 2 * gap) // 3
    if ordered:
        orders = stats.get('orders') or 0
        tiles = [('orders', str(orders), 'order' if orders == 1 else 'orders')]
        if stats.get('favourite'):
            tiles.append(('favourite', stats['favourite'], 'your favourite'))
        if stats.get('first_month'):
            tiles.append(('first', stats['first_month'], 'your first order'))
        while len(tiles) < 3:
            tiles.append(('sparkles', '', 'Thank you!'))
    else:
        orders = 0
        tiles = [('year', '', 'Another year together'), ('trust', '', 'Your trust and support'),
                 ('heart', '', 'It means a lot')]
    th = tile_height(tiles, tw)
    tile_imgs = [tile_sprite(e, v, l, tw, th) for e, v, l in tiles]
    counting = {}

    def count_tile(n):
        if n not in counting:
            counting[n] = tile_sprite(tiles[0][0], str(n), tiles[0][2], tw, th)
        return counting[n]

    regular, bold = font('regular', 15), font('bold', 15)
    if ordered and stats.get('biggest_month'):
        box = box_sprite('medal', [
            ('Your biggest month was ', regular, INK), (stats['biggest_month'], bold, DEEP_RED),
            (', with ', regular, INK), (f"{stats.get('biggest_count')} orders", bold, DEEP_RED),
            ('. We loved every one.', regular, INK)], BOX_LINE)
    elif not ordered:
        box = box_sprite('sparkles', [
            ('Whether you printed with us this year or many years ago, ', bold, INK),
            ("you're part of our story, and we're grateful.", regular, INK)], BOX_LINE)
    else:
        box = None
    para = paragraph_sprite([('Every order you trusted us with kept our presses running and our team smiling.'
                              if ordered else "Banners, cards, flyers, stickers and more, ready when you are. You can now send us your files on WhatsApp, too.",
                              font('regular', 15), INK)], W - 70 * S, 22 * S)
    thanks = thanks_sprite('Thank you for choosing Farhat.')
    band, band_words = band_sprite()
    spark = emoji('sparkles', 20)
    wish = paragraph_sprite([(f'Wishing you and your family a joyful season and a blessed {card.year + 1}.',
                              font('regular', 15), INK)], W - 70 * S, 22 * S)
    signature = signature_sprite()

    # Where everything rests (the card's own layout), then centred in the frame.
    y = HEADER + 56 * S + 10 * S
    tiles_top = y
    y += th + 12 * S
    box_top = y
    if box:
        y += box.height + 12 * S
    para_top = y + 2 * S
    y = para_top + para.height + 2 * S
    thanks_top = y
    y += 40 * S
    band_top = y
    y += band.height + 14 * S
    wish_top = y
    y += wish.height + 8 * S
    sig_top = y
    content_end = sig_top + signature.height
    shift = max(0, (H - content_end) // 2 - 10 * S)     # breathing room above the header
    rest = HEADER + shift

    confetti = Confetti(card.code)
    frames = int(seconds * FPS)
    ff = subprocess.Popen(
        [_ffmpeg(), '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{W}x{H}', '-r', str(FPS),
         '-i', '-', '-vf', 'scale=720:1280:flags=lanczos', '-c:v', 'libx264', '-preset', 'veryfast',
         '-crf', '24', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', out],
        stdin=subprocess.PIPE)
    burst_done = False
    for i in range(frames):
        t = i / FPS
        frame = Image.new('RGBA', (W, H), CREAM + (255,))

        # 1. The curtain: full red, then lifting to the header (2.4s → 3.3s).
        lift = ease_in_out(span(t, 2.4, 0.9))
        edge = int(H + 40 - (H + 40 - rest) * lift)
        frame.alpha_composite(red.crop((0, 0, W, min(edge + 30 * S, H))), (0, 0))
        dip = 14 * S
        wave = [(x, edge - int(dip * (1 - ((x - W / 2) / (W / 2)) ** 2))) for x in range(0, W + 1, 8)]
        d = ImageDraw.Draw(frame)
        d.polygon(wave + [(W, H), (0, H)], fill=CREAM + (255,))
        d.line(wave, fill=AMBER + (255,), width=4 * S)

        # Confetti falls over the red, always.
        confetti.draw(frame, t, 1 / FPS, limit_y=edge - 10)

        # The header words: present from the first frame (the chat shows it),
        # starting lower and settling into place as the curtain lifts.
        settle = shift * lift + (H / 2 - 210 * S) * (1 - lift)
        top_of = lambda y0: y0 + settle
        put(frame, brand, W / 2, top_of(30 * S))
        put(frame, heading, W / 2, top_of(54 * S))
        glow = 1 + 0.03 * math.sin(t * 3) * (1 - span(t, 2.4, 0.5))
        put(frame, thank, W / 2, top_of(92 * S), scale=glow)
        if name:
            put(frame, name, W / 2, top_of(160 * S), scale=glow * (1 + 0.06 * max(0, math.sin(t * 2.2))) if t < 2.4 else 1)
        put(frame, sub, W / 2, top_of(238 * S), alpha=ease_out(span(t, 0.8, 0.6)))

        # 2. The medal drops onto the wave and bounces (3.1s).
        p = span(t, 3.1, 0.7)
        if p > 0:
            cy = rest + 2 * S
            drop = bounce(p)
            sway = math.sin((t - 3.8) * 2.2) * 4 if t > 3.8 else 0
            put(frame, medal, W / 2, cy - medal.height / 2 - (1 - drop) * 260 * S, rotate=sway)

        # 3. The tiles pop in one by one; the first counts up.
        for k, img in enumerate(tile_imgs):
            p = span(t, 3.7 + k * 0.35, 0.45)
            if p <= 0:
                continue
            sprite = img
            if k == 0 and ordered and orders:
                c = ease_out(span(t, 3.8, 1.0))
                sprite = count_tile(int(round(orders * c)))
            put(frame, sprite, side + k * (tw + gap) + tw / 2, tiles_top + shift, alpha=min(1, p * 2),
                scale=0.6 + 0.4 * back_out(p))

        # 4. The biggest month slides up; the thank-you follows.
        if box:
            p = ease_out(span(t, 5.0, 0.6))
            put(frame, box, W / 2, box_top + shift, alpha=p, dy=(1 - p) * 40 * S)
        p = ease_out(span(t, 5.5, 0.6))
        put(frame, para, W / 2, para_top + shift, alpha=p, dy=(1 - p) * 24 * S)
        p = ease_out(span(t, 5.9, 0.5))
        put(frame, thanks, W / 2, thanks_top + shift, alpha=p, dy=(1 - p) * 20 * S)

        # 5. Afehyia pa! pops, with a burst; it keeps a gentle beat.
        p = span(t, 6.5, 0.55)
        if p > 0:
            beat = 1 + 0.025 * math.sin((t - 7.1) * 4) if t > 7.1 else 1
            sc = (0.4 + 0.6 * back_out(p, 2.4)) * beat
            put(frame, band, W / 2, band_top + shift, alpha=min(1, p * 3), scale=sc)
            if p >= 0.3:
                tw_ = 0.6 + 0.4 * abs(math.sin(t * 3))
                for sx in (W / 2 - band_words / 2 - spark.width - 10 * S, W / 2 + band_words / 2 + 10 * S):
                    put(frame, spark, sx + spark.width / 2, band_top + shift + band.height / 2 - spark.height / 2,
                        scale=sc * tw_, alpha=min(1, (p - 0.3) * 3))
            if not burst_done and p >= 0.25:
                confetti.start_burst(W / 2, band_top + shift)
                burst_done = True

        # 6. The wishes and the signature.
        p = ease_out(span(t, 7.3, 0.6))
        put(frame, wish, W / 2, wish_top + shift, alpha=p, dy=(1 - p) * 20 * S)
        p = ease_out(span(t, 7.8, 0.6))
        put(frame, signature, W / 2, sig_top + shift, alpha=p, dy=(1 - p) * 16 * S)

        ff.stdin.write(frame.convert('RGB').tobytes())
    ff.stdin.close()
    if ff.wait() != 0:
        raise RuntimeError('ffmpeg could not make the video')


