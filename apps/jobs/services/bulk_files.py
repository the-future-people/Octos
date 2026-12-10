"""
A job or an invoice from a folder of files (10 Dec 2026).

A customer brings a flash drive: a dozen Word files, each with its own
pages and its own copies. Opening each one to count its pages is slow and
easy to get wrong, and a wrong count is money lost or a customer
overcharged. So the counter drops the whole folder in and Octos counts.

    count(content, name, type)   its pages and which of them are in colour
    hold(content, name, type, found)   the file kept, and a signed claim of what was found
    line_from(bulk, service)     one line's pages, read from the claim, never typed
    quote(rows, branch)          every row priced exactly as job creation prices it
    hold_with(proforma)          an invoice's files kept until it becomes a job
    attach_held(job)             those files onto the job when it does

Every page is counted as it prints (Khofi, 10 Dec 2026: no skipping of
blank pages for now). Word and PowerPoint are counted from the PDF
LibreOffice makes of them, the same copy WhatsApp files are counted from,
so the count is the pages that come out of the machine, not what Word's
status bar says. Colour is found page by page, so a 40-page report with 3
colour charts is 37 black-and-white pages and 3 colour ones. Excel prints
to whatever its print areas say, so it asks.

The counter can't type over what was found: the pages and colour pages
travel in a signed claim with the held file, and the job's lines take
their pages from it. What the counter chooses is what to print it as
(as found, all black and white, or all colour), on which services, and
how many copies.
"""
import os
import threading
from datetime import datetime, time as dtime, timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

# How long a dropped folder waits for its job or invoice.
HOLD_SECONDS = 6 * 60 * 60

# A page is in colour when it has a patch of real colour: a photo, a
# chart's bars or slices, a coloured box or diagram. Each pixel counts as
# coloured when its strongest and weakest of red, green and blue are more
# than CHROMA apart; then thin things (text, links, Word's blue headings,
# rules) are worn away, and what is left must cover more than SHARE of the
# page, about a 1.5 cm square. Greys, black text and a yellowed scan are not
# colour. Read at a small size: enough to see colour, quick to draw.
RENDER_SCALE = 0.5          # 36 dots per inch
CHROMA = 60
THIN = 5                    # wears away anything under about 3 mm across
SHARE = 0.0015

MAX_BYTES = 100 * 1024 * 1024

SHEET_EXTENSIONS = ('.xlsx', '.xls', '.xlsm', '.ods', '.csv')
PICTURE_EXTENSIONS = ('.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.tif', '.tiff')

MODES = ('found', 'bw', 'colour')

# PDFium reads one document at a time per process. Two files read at once
# (a folder dropped in, two counted together) corrupted its memory and
# killed the whole server (10 Dec 2026, "double free or corruption"), so
# every read waits its turn. A read takes well under a second a page.
PDFIUM = threading.Lock()


class Unreadable(Exception):
    """The file can't be counted; the message says why, plainly."""


# ── Counting ──────────────────────────────────────────────────────

def kind_of(name, content_type=''):
    from apps.jobs.services.word_to_pdf import is_slides, is_word
    lowered = (name or '').lower()
    if lowered.endswith('.pdf') or (content_type or '').startswith('application/pdf'):
        return 'pdf'
    if is_slides(name):
        return 'slides'
    if is_word(name, content_type):
        return 'word'
    if lowered.endswith(SHEET_EXTENSIONS):
        return 'sheet'
    # Pictures by their name: .cdr, .ai and .psd come as image/... too.
    if lowered.endswith(PICTURE_EXTENSIONS) or (
            not os.path.splitext(lowered)[1] and (content_type or '').startswith('image/')):
        return 'picture'
    return None


def count(content, name, content_type=''):
    """
    {'kind', 'pages', 'colour', 'ask'}: the pages it prints to, the
    numbers of its colour pages, and whether the counter must say the
    pages (Excel). Raises Unreadable.
    """
    kind = kind_of(name, content_type)
    if kind is None:
        ext = os.path.splitext(name or '')[1] or 'this kind of'
        raise Unreadable(f"Octos can't count the pages of {ext} files. Add it as its own item.")
    if kind == 'sheet':
        return {'kind': kind, 'pages': None, 'colour': [], 'ask': True}
    if kind == 'picture':
        from PIL import Image, UnidentifiedImageError
        import io
        try:
            with Image.open(io.BytesIO(content)) as image:
                image.thumbnail((400, 400))
                coloured = is_colour(image)
        except (UnidentifiedImageError, OSError):
            raise Unreadable("That picture couldn't be opened.")
        return {'kind': kind, 'pages': 1, 'colour': [1] if coloured else [], 'ask': False}

    pdf = content
    if kind in ('word', 'slides'):
        from apps.jobs.services.word_to_pdf import ConversionFailed, to_pdf
        try:
            pdf = to_pdf(content, name)
        except ConversionFailed as failed:
            raise Unreadable(str(failed))
    pages, colour = read_pdf(pdf)
    return {'kind': kind, 'pages': pages, 'colour': colour, 'ask': False}


def read_pdf(pdf):
    """(pages, [numbers of the colour pages]). Raises Unreadable."""
    with PDFIUM:
        return _read_pdf(pdf)


def _read_pdf(pdf):
    import pypdfium2 as pdfium
    try:
        document = pdfium.PdfDocument(pdf)
    except pdfium.PdfiumError:
        raise Unreadable("That PDF couldn't be opened. It may be damaged or have a password.")
    try:
        pages = len(document)
        if not pages:
            raise Unreadable('That file has no pages.')
        colour = []
        for index in range(pages):
            page = document[index]
            try:
                bitmap = page.render(scale=RENDER_SCALE)
                try:
                    if is_colour(bitmap.to_pil()):
                        colour.append(index + 1)
                finally:
                    bitmap.close()
            finally:
                page.close()
        return pages, colour
    finally:
        document.close()


def is_colour(image):
    """Whether a page or picture has a patch of real colour, enough to need the colour machine."""
    from PIL import ImageChops, ImageFilter
    rgb = image.convert('RGB')
    r, g, b = rgb.split()
    spread = ImageChops.subtract(ImageChops.lighter(ImageChops.lighter(r, g), b),
                                 ImageChops.darker(ImageChops.darker(r, g), b))
    patches = spread.point(lambda v: 255 if v > CHROMA else 0).filter(ImageFilter.MinFilter(THIN))
    coloured = patches.histogram()[255]
    return coloured > SHARE * (rgb.width * rgb.height)


# ── Holding the file, with what was found ─────────────────────────

def hold(content, name, content_type, found):
    """The file kept for the job or invoice to take, and the signed claim of what was found."""
    from apps.jobs.models import JobFile
    from apps.storefront.models import StagedUpload
    from apps.storefront.services.verdicts import file_hash, sign_claim

    upload = SimpleUploadedFile(name, content, content_type=content_type or 'application/octet-stream')
    digest = file_hash(upload)
    staged = StagedUpload.objects.create(
        file=upload,
        original_filename=name,
        size_bytes=len(content),
        content_type=content_type or '',
        file_hash=digest,
        metadata_state=JobFile.MEASURED if found.get('pages') else JobFile.UNSUPPORTED,
        page_count=found.get('pages'),
        verdict='fine',
        checks=[],
        expires_at=timezone.now() + timedelta(seconds=HOLD_SECONDS),
    )
    token = sign_claim({
        'bulk': 1,
        'staged': staged.pk,
        'file_hash': digest,
        'pages': found.get('pages'),
        'colour': found.get('colour') or [],
    }, age_seconds=HOLD_SECONDS)
    return staged, token


def claim_for(token):
    """(the held file, the claim), or ValueError saying what to do."""
    from apps.storefront.models import StagedUpload
    from apps.storefront.services.verdicts import read_token

    claim = read_token(token)
    if not claim or claim.get('bulk') != 1:
        raise ValueError('A file needs counting again. Drop it in again.')
    staged = StagedUpload.objects.filter(pk=claim.get('staged')).first()
    if staged is None or not staged.is_live or staged.file_hash != claim.get('file_hash'):
        raise ValueError('A file is no longer waiting. Drop it in again.')
    return staged, claim


# ── Lines ─────────────────────────────────────────────────────────

def ranges(numbers):
    """[1, 2, 3, 7, 9, 10] -> '1–3, 7, 9–10'"""
    out, start, last = [], None, None
    for n in sorted(numbers):
        if start is None:
            start = last = n
        elif n == last + 1:
            last = n
        else:
            out.append(f'{start}' if start == last else f'{start}–{last}')
            start = last = n
    if start is not None:
        out.append(f'{start}' if start == last else f'{start}–{last}')
    return ', '.join(out)


def split(claim, mode, typed_pages=None, name='this file'):
    """
    {'bw': pages, 'colour': pages, 'bw_pages': words, 'colour_pages': words}.
    The pages are the claim's; only a file Octos couldn't count (Excel)
    takes the pages the counter says.
    """
    pages = claim.get('pages')
    colour = list(claim.get('colour') or [])
    if pages is None:
        try:
            pages = int(typed_pages or 0)
        except (TypeError, ValueError):
            pages = 0
        if pages < 1:
            raise ValueError(f'Say how many pages {name} prints to.')
        colour = []
    if mode not in MODES:
        mode = 'found'
    if mode == 'bw' or (mode == 'found' and not colour):
        return {'bw': pages, 'colour': 0, 'bw_pages': 'all pages', 'colour_pages': ''}
    if mode == 'colour' or len(colour) >= pages:
        return {'bw': 0, 'colour': pages, 'bw_pages': '', 'colour_pages': 'all pages'}
    others = [n for n in range(1, pages + 1) if n not in set(colour)]
    return {'bw': len(others), 'colour': len(colour),
            'bw_pages': 'pages ' + ranges(others), 'colour_pages': 'pages ' + ranges(colour)}


def is_colour_service(service):
    return bool((getattr(service, 'smart_defaults', None) or {}).get('is_color'))


def line_from(bulk, service):
    """
    (the held file, {'pages', 'is_color', 'specifications'}) for one line
    of a file: its black-and-white part or its colour part. The pages come
    from the claim. Raises ValueError.
    """
    from apps.jobs.services.line_pricing import is_area
    bulk = bulk or {}
    staged, claim = claim_for(bulk.get('token'))
    name = staged.original_filename or 'a file'
    if is_area(service):
        raise ValueError(f'{service.name} is priced by size, not by the page. Choose a printing service for {name}.')
    part = bulk.get('part')
    if part not in ('bw', 'colour'):
        raise ValueError(f'Say whether this line of {name} is black and white or colour.')
    parts = split(claim, bulk.get('mode'), bulk.get('pages'), name)
    if not parts[part]:
        raise ValueError(f'{name} has no {"colour" if part == "colour" else "black-and-white"} pages to print.')
    # Which file, and for a mixed file which of its pages, for the operator
    # and the receipt.
    specifications = {'file': name}
    which = parts['colour_pages' if part == 'colour' else 'bw_pages']
    if which and which != 'all pages':
        specifications['print'] = which
    return staged, {
        'pages': parts[part],
        'is_color': is_colour_service(service),
        'specifications': specifications,
    }


def quote(rows, branch):
    """
    Each row (one file) priced exactly as job creation prices its lines:
    {'rows': [{'bw', 'colour', 'bw_total', 'colour_total', 'total', 'error'}], 'total'}.
    """
    from decimal import Decimal
    from apps.jobs.models import Service
    from apps.jobs.pricing_engine import PricingEngine

    services = {s.pk: s for s in Service.objects.filter(
        pk__in={r.get(k) for r in rows for k in ('bw_service', 'colour_service') if r.get(k)},
        is_active=True)}
    out, total = [], Decimal('0.00')
    for row in rows:
        try:
            copies = max(1, int(row.get('copies') or 1))
            staged, claim = claim_for(row.get('token'))
            name = staged.original_filename or 'this file'
            parts = split(claim, row.get('mode'), row.get('pages'), name)
            priced = {'bw': parts['bw'], 'colour': parts['colour'],
                      'bw_pages': parts['bw_pages'], 'colour_pages': parts['colour_pages'],
                      'bw_total': '0.00', 'colour_total': '0.00', 'error': ''}
            row_total = Decimal('0.00')
            for part in ('bw', 'colour'):
                if not parts[part]:
                    continue
                service = services.get(row.get(f'{part}_service'))
                if service is None:
                    raise ValueError(f'Choose what to print the {"colour" if part == "colour" else "black-and-white"} pages of {name} on.')
                staged, line = line_from({**row, 'part': part}, service)
                price = PricingEngine.get_price(service=service, branch=branch, quantity=copies,
                                                is_color=line['is_color'], pages=line['pages'])
                if not price.get('success'):
                    raise ValueError(price.get('error') or f"{service.name} can't be priced.")
                amount = Decimal(str(price['total']))
                priced[f'{part}_total'] = f'{amount:.2f}'
                row_total += amount
            priced['total'] = f'{row_total:.2f}'
            total += row_total
        except (ValueError, TypeError) as problem:
            priced = {'error': str(problem), 'total': None}
        out.append(priced)
    return {'rows': out, 'total': f'{total:.2f}'}


# ── An invoice's files, kept until it becomes a job ───────────────

def hold_with(proforma):
    """The proforma's files kept until a day after it runs out."""
    from apps.storefront.models import StagedUpload
    ids = {li.get('held_file') for li in proforma.line_items or [] if li.get('held_file')}
    if not ids:
        return
    until = timezone.make_aware(datetime.combine(proforma.valid_until + timedelta(days=1), dtime(23, 59)))
    StagedUpload.objects.filter(pk__in=ids).update(expires_at=until)


def attach_held(job, proforma, actor):
    """Each held file onto the job's first line from it. A file swept since is skipped."""
    from apps.jobs.services.counter_artwork import attach
    from apps.storefront.models import StagedUpload

    wanted = [li.get('held_file') for li in proforma.line_items or []]
    if not any(wanted):
        return
    held = {s.pk: s for s in StagedUpload.objects.filter(pk__in=[w for w in wanted if w])}
    per_line, seen = [], set()
    for staged_id in wanted:
        staged = held.get(staged_id) if staged_id and staged_id not in seen else None
        if staged is not None:
            seen.add(staged_id)
        per_line.append(staged)
    # attach() matches the job's top lines in order, as _job_from made them.
    attach(job, per_line, actor)
