"""
The year-end card as one picture, for WhatsApp (11 Dec 2026).

Khofi chose WhatsApp only for the 2026 cards. A WhatsApp message can't move
or lay things out, so the card is drawn here as a picture in the card page's
design (print-octos src/pages/YearCard.jsx): Farhat red over cream, the
name in gold, the customer's own year in tiles, "Afehyia pa!". The picture
goes in the message's header; the "View your card" button under it opens
the moving card. The name and the customer's numbers sit in the top half,
which is what WhatsApp shows in the chat before the picture is opened.

Fonts: Fraunces and DM Sans (SIL Open Font License). Emoji: Twemoji
(CC-BY 4.0), drawn once from its pictures into assets/cards/emoji.
"""
import io
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ASSETS = Path(__file__).resolve().parent.parent / 'assets' / 'cards'

S = 2                                   # drawn at twice the size, crisp on any phone
W = 540 * S
RED, RED_DARK = (227, 30, 36), (196, 18, 24)
GOLD, AMBER = (255, 212, 59), (245, 166, 35)
CREAM, INK, MUTED = (253, 246, 234), (42, 26, 16), (90, 70, 54)
TILE, TILE_LINE = (255, 250, 241), (240, 217, 168)
BOX_LINE = (240, 200, 80)
PINK, DEEP_RED = (251, 224, 222), (178, 20, 26)
WHITE = (255, 255, 255)

EMOJI = {
    'trophy': '1f3c6', 'orders': '1f4cb', 'favourite': '1f5bc', 'first': '1f331', 'medal': '1f3c5',
    'sparkles': '2728', 'pray': '1f64f', 'gift': '1f381', 'year': '1f389', 'trust': '1f91d',
    'heart': '2764', 'printer': '1f5a8',
}

_fonts = {}


def _font(kind, size):
    key = (kind, size)
    if key not in _fonts:
        if kind == 'serif':
            _fonts[key] = ImageFont.truetype(str(ASSETS / 'Fraunces-800.ttf'), size * S)
        elif kind == 'serif7':
            _fonts[key] = ImageFont.truetype(str(ASSETS / 'Fraunces-700.ttf'), size * S)
        else:
            f = ImageFont.truetype(str(ASSETS / 'DMSans.ttf'), size * S)
            f.set_variation_by_axes([14, 700 if kind == 'bold' else 400])
            _fonts[key] = f
    return _fonts[key]


def _emoji(name, size):
    pic = Image.open(ASSETS / 'emoji' / f'{EMOJI[name]}.png').convert('RGBA')
    return pic.resize((size * S, size * S), Image.LANCZOS)


def _width(draw, text, font):
    return draw.textlength(text, font=font)


def _wrap(draw, segments, width):
    """[(text, font, colour)] into lines of the same, broken at spaces, the text's own spacing kept."""
    import re
    tokens = [(piece, font, colour) for text, font, colour in segments
              for piece in re.split(r'(\s+)', text) if piece]
    lines, line, used = [], [], 0
    for piece, font, colour in tokens:
        if piece.isspace() and not line:
            continue                          # no space at the start of a line
        w = _width(draw, piece, font)
        if line and not piece.isspace() and used + w > width:
            while line and line[-1][0].isspace():
                used -= _width(draw, line[-1][0], line[-1][1])
                line.pop()
            lines.append(line)
            line, used = [], 0
        line.append((piece, font, colour))
        used += w
    while line and line[-1][0].isspace():
        line.pop()
    if line:
        lines.append(line)
    return lines


def _paragraph(draw, segments, top, width, line_height, centre=True, left=0):
    """Draws wrapped text; returns where it ends."""
    for line in _wrap(draw, segments, width):
        total = sum(_width(draw, t, f) for t, f, _ in line)
        x = (W - total) / 2 if centre else left
        for text, font, colour in line:
            draw.text((x, top), text, font=font, fill=colour)
            x += _width(draw, text, font)
        top += line_height
    return top


def _centred(draw, text, font, colour, top):
    draw.text(((W - _width(draw, text, font)) / 2, top), text, font=font, fill=colour)


def _header(card, ordered):
    """The red top: brand, heading, the name in gold, confetti, the wavy gold edge."""
    height = 330 * S
    img = Image.new('RGB', (W, height + 60 * S), CREAM)
    draw = ImageDraw.Draw(img)
    for y in range(height + 20 * S):          # a soft top-to-bottom red
        t = y / (height + 20 * S)
        draw.line([(0, y), (W, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(RED, RED_DARK)))
    # The wave: cream below a gold line, dipping in the middle like the page.
    wave = [(x, height - int(14 * S * (1 - ((x - W / 2) / (W / 2)) ** 2))) for x in range(0, W + 1, 8)]
    draw.polygon(wave + [(W, height + 60 * S), (0, height + 60 * S)], fill=CREAM)
    draw.line(wave, fill=AMBER, width=4 * S)

    rng = random.Random(card.code)            # the same confetti for the same card
    for _ in range(18):
        x, y = rng.randint(10, W - 10), rng.randint(10, height - 40 * S)
        if W * 0.16 < x < W * 0.84 and 24 * S < y < 300 * S:
            continue                          # keep the words and the medal clear
        colour = rng.choice([GOLD, AMBER, (255, 236, 236)])
        piece = Image.new('RGBA', (9 * S, 4 * S), colour + (230,)).rotate(rng.randint(0, 180), expand=True)
        img.paste(piece, (x, y), piece)

    brand = 'FARHAT  PRINTING  PRESS'
    f = _font('bold', 12)
    x = (W - _width(draw, brand, f)) / 2
    draw.text((x, 30 * S), 'FARHAT ', font=f, fill=WHITE)
    draw.text((x + _width(draw, 'FARHAT ', f), 30 * S), ' PRINTING  PRESS', font=f, fill=GOLD)

    heading = f'Your {card.year} with us' if ordered else "Season's greetings"
    fh = _font('serif7', 20)
    hw = _width(draw, heading, fh)
    _centred(draw, heading, fh, GOLD, 56 * S)
    for side in (-1, 1):
        x0 = W / 2 + side * (hw / 2 + 12 * S)
        draw.line([(x0, 70 * S), (x0 + side * 26 * S, 70 * S)], fill=(255, 226, 226), width=S)

    big = _font('serif', 54 if not card.first_name or len(card.first_name) <= 9 else 44)
    if card.first_name:
        _centred(draw, 'Thank you,', big, WHITE, 92 * S)
        _centred(draw, f'{card.first_name}!', big, GOLD, 160 * S)
    else:
        _centred(draw, 'Thank you!', big, WHITE, 120 * S)
    sub = 'You made this year special for us.' if ordered else 'For being part of the Farhat family.'
    _centred(draw, sub, _font('regular', 16), WHITE, 238 * S)

    # The medal on the edge.
    r, cy = 46 * S, height + 2 * S
    draw.ellipse([W / 2 - r - 5 * S, cy - r - 5 * S, W / 2 + r + 5 * S, cy + r + 5 * S], fill=(255, 245, 225))
    draw.ellipse([W / 2 - r, cy - r, W / 2 + r, cy + r], fill=(250, 200, 40))
    pic = _emoji('trophy' if ordered else 'gift', 50)
    img.paste(pic, (int(W / 2 - pic.width / 2), int(cy - pic.height / 2)), pic)
    return img, height + 56 * S


def _tiles(draw, img, top, tiles):
    """Three tiles: emoji, a value in red serif (or none), a label."""
    gap, side = 10 * S, 24 * S
    tw = (W - 2 * side - 2 * gap) // 3
    heights = []
    for value, label in [(v, l) for _, v, l in tiles]:
        h = 44 * S
        if value:
            h += len(_wrap(draw, [(value, _font('serif', 20), DEEP_RED)], tw - 12 * S)) * 24 * S
        h += len(_wrap(draw, [(label, _font('regular', 12), MUTED)], tw - 12 * S)) * 16 * S
        heights.append(h + 10 * S)
    th = max(heights)
    for i, (emoji, value, label) in enumerate(tiles):
        x = side + i * (tw + gap)
        draw.rounded_rectangle([x, top, x + tw, top + th], radius=12 * S, fill=TILE, outline=TILE_LINE, width=S)
        pic = _emoji(emoji, 22)
        img.paste(pic, (int(x + tw / 2 - pic.width / 2), top + 12 * S), pic)
        y = top + 42 * S
        for line in _wrap(draw, [(value, _font('serif', 20), DEEP_RED)], tw - 12 * S) if value else []:
            text = ''.join(t for t, _, _ in line)
            draw.text((x + (tw - _width(draw, text, _font('serif', 20))) / 2, y), text, font=_font('serif', 20), fill=DEEP_RED)
            y += 24 * S
        for line in _wrap(draw, [(label, _font('regular', 12), MUTED)], tw - 12 * S):
            text = ''.join(t for t, _, _ in line)
            draw.text((x + (tw - _width(draw, text, _font('regular', 12))) / 2, y + 2 * S), text, font=_font('regular', 12), fill=MUTED)
            y += 16 * S
    return top + th


def _box(draw, img, top, emoji, segments, outline):
    """A rounded box with an emoji on the left and wrapped words."""
    side = 24 * S
    text_left, text_w = side + 56 * S, W - 2 * side - 72 * S
    lines = _wrap(draw, segments, text_w)
    h = max(52 * S, len(lines) * 20 * S + 24 * S)
    draw.rounded_rectangle([side, top, W - side, top + h], radius=12 * S, fill=TILE, outline=outline, width=S + 1)
    pic = _emoji(emoji, 26)
    img.paste(pic, (side + 16 * S, int(top + h / 2 - pic.height / 2)), pic)
    _paragraph(draw, segments, top + 12 * S, text_w, 20 * S, centre=False, left=text_left)
    return top + h


def render(card):
    """The card as PNG bytes."""
    ordered = card.kind == 'ORDERED'
    stats = card.stats or {}
    canvas = Image.new('RGB', (W, 1400 * S), CREAM)
    header, top = _header(card, ordered)
    canvas.paste(header, (0, 0))
    draw = ImageDraw.Draw(canvas)
    bold, regular = _font('bold', 15), _font('regular', 15)

    if ordered:
        orders = stats.get('orders') or 0
        tiles = [('orders', str(orders), 'order' if orders == 1 else 'orders')]
        if stats.get('favourite'):
            tiles.append(('favourite', stats['favourite'], 'your favourite'))
        if stats.get('first_month'):
            tiles.append(('first', stats['first_month'], 'your first order'))
        while len(tiles) < 3:
            tiles.append(('sparkles', '', 'Thank you!'))
        top = _tiles(draw, canvas, top + 10 * S, tiles) + 12 * S
        if stats.get('biggest_month'):
            top = _box(draw, canvas, top, 'medal', [
                ('Your biggest month was ', regular, INK), (stats['biggest_month'], bold, DEEP_RED),
                (', with ', regular, INK), (f"{stats.get('biggest_count')} orders", bold, DEEP_RED),
                ('. We loved every one.', regular, INK)], BOX_LINE) + 16 * S
        top = _paragraph(draw, [('Every order you trusted us with kept our presses running and our team smiling.',
                                 _font('regular', 15), INK)], top + 4 * S, W - 70 * S, 22 * S)
        line = 'Thank you for choosing Farhat.'
    else:
        top = _tiles(draw, canvas, top + 10 * S, [
            ('year', '', 'Another year together'), ('trust', '', 'Your trust and support'),
            ('heart', '', 'It means a lot')]) + 12 * S
        top = _box(draw, canvas, top, 'sparkles', [
            ('Whether you printed with us this year or many years ago, ', bold, INK),
            ("you're part of our story, and we're grateful.", regular, INK)], BOX_LINE) + 10 * S
        top = _box(draw, canvas, top, 'printer', [
            ('Banners, cards, flyers, stickers and more, ', bold, INK),
            ('ready when you are. You can now send us your files on WhatsApp, too.', regular, INK)],
            TILE_LINE) + 14 * S
        line = 'Thank you for choosing Farhat.'

    thanks = _font('bold', 17)
    pray = _emoji('pray', 20)
    tw = _width(draw, line, thanks) + 8 * S + pray.width
    x = (W - tw) / 2
    draw.text((x, top + 6 * S), line, font=thanks, fill=DEEP_RED)
    canvas.paste(pray, (int(x + tw - pray.width), top + 6 * S), pray)
    top += 34 * S
    if not ordered:
        _centred(draw, "We'd love to see you again soon.", _font('regular', 15), INK, top)
        top += 26 * S

    # "Afehyia pa!" in its pink band, between sparkles.
    top += 10 * S
    band_h, side = 58 * S, 40 * S
    draw.rounded_rectangle([side, top, W - side, top + band_h], radius=band_h // 2, fill=PINK)
    words, f = 'Afehyia pa!', _font('serif', 30)
    ww = _width(draw, words, f)
    draw.text(((W - ww) / 2, top + 8 * S), words, font=f, fill=DEEP_RED)
    spark = _emoji('sparkles', 20)
    for x in ((W - ww) / 2 - spark.width - 10 * S, (W + ww) / 2 + 10 * S):
        canvas.paste(spark, (int(x), int(top + band_h / 2 - spark.height / 2)), spark)
    top += band_h + 14 * S
    top = _paragraph(draw, [(f'Wishing you and your family a joyful season and a blessed {card.year + 1}.',
                             _font('regular', 15), INK)], top, W - 70 * S, 22 * S) + 16 * S

    # The signature, under a line with a heart.
    heart = _emoji('heart', 14)
    draw.line([(70 * S, top + 7 * S), (W / 2 - 14 * S, top + 7 * S)], fill=TILE_LINE, width=S)
    draw.line([(W / 2 + 14 * S, top + 7 * S), (W - 70 * S, top + 7 * S)], fill=TILE_LINE, width=S)
    canvas.paste(heart, (int(W / 2 - heart.width / 2), top), heart)
    top += 26 * S
    _centred(draw, 'With love, the Farhat Printing Press family', _font('regular', 13), MUTED, top)
    top += 40 * S

    out = io.BytesIO()
    canvas.crop((0, 0, W, top)).save(out, 'PNG', optimize=False)
    return out.getvalue()
