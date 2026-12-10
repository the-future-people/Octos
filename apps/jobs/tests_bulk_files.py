"""
A job or an invoice from a folder of files (10 Dec 2026): jobs/services/bulk_files.py.
"""
import io
import shutil
import tempfile
import zipfile
from decimal import Decimal
from unittest import skipUnless
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient

from apps.customers.models import CustomerProfile
from apps.jobs.models import Job, JobFile, JobLineItem, PricingRule, Service
from apps.jobs.services import bulk_files
from apps.jobs.services.proforma_engine import ProformaEngine
from apps.jobs.tests import JobsFixtureMixin
from apps.storefront.models import StagedUpload


def pdf(pages, colour=(), grey=()):
    """A PDF of `pages` pages; the pages in `colour` carry a red chart, those in `grey` a grey one."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    out = io.BytesIO()
    c = canvas.Canvas(out, pagesize=A4)
    for n in range(1, pages + 1):
        c.setFillColorRGB(0, 0, 0)
        c.drawString(72, 760, f'Page {n}: the study looked at printing in Accra.')
        if n in colour:
            c.setFillColorRGB(0.85, 0.15, 0.1)
            c.rect(72, 400, 200, 150, fill=1, stroke=0)
        if n in grey:
            c.setFillColorRGB(0.5, 0.5, 0.5)
            c.rect(72, 400, 200, 150, fill=1, stroke=0)
        c.showPage()
    c.save()
    return out.getvalue()


def docx(pages):
    """A Word file of `pages` pages, a page break between each."""
    W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    body = ''.join(
        f'<w:p><w:r><w:t>Chapter page {n}</w:t></w:r></w:p>'
        + ('<w:p><w:r><w:br w:type="page"/></w:r></w:p>' if n < pages else '')
        for n in range(1, pages + 1))
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as z:
        z.writestr('[Content_Types].xml',
                   '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                   '</Types>')
        z.writestr('_rels/.rels',
                   '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                   '</Relationships>')
        z.writestr('word/document.xml', f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{W}"><w:body>{body}</w:body></w:document>')
    return out.getvalue()


def picture(colour):
    from PIL import Image, ImageDraw
    image = Image.new('RGB', (600, 800), 'white')
    ImageDraw.Draw(image).rectangle((100, 100, 400, 400), fill=(30, 90, 200) if colour else (90, 90, 90))
    out = io.BytesIO()
    image.save(out, 'PNG')
    return out.getvalue()


class CountingTests(SimpleTestCase):

    def test_every_page_is_counted_and_colour_found_page_by_page(self):
        found = bulk_files.count(pdf(5, colour=(2, 4), grey=(3,)), 'Report.pdf', 'application/pdf')
        self.assertEqual(found['pages'], 5)
        self.assertEqual(found['colour'], [2, 4])     # the grey chart is not colour
        self.assertFalse(found['ask'])

    def test_blue_links_and_headings_stay_black_and_white(self):
        from reportlab.pdfgen import canvas
        out = io.BytesIO()
        c = canvas.Canvas(out)
        c.setFillColorRGB(0, 0, 0.8)
        for i in range(30):    # a reference list of blue links
            c.drawString(72, 760 - 14 * i, 'https://www.example.com/journal/article/2026/printing-in-accra')
        c.showPage()
        c.setFillColorRGB(0.18, 0.33, 0.59)    # Word's blue heading
        c.setFont('Helvetica-Bold', 24)
        c.drawString(72, 700, 'CHAPTER TWO: LITERATURE REVIEW')
        c.showPage()
        c.save()
        self.assertEqual(bulk_files.count(out.getvalue(), 'refs.pdf')['colour'], [])

    def test_files_counted_at_the_same_time_take_turns(self):
        # Two reads at once crashed the whole server (10 Dec 2026): a folder's
        # files are counted two at a time.
        from concurrent.futures import ThreadPoolExecutor
        data = pdf(40, colour=tuple(range(1, 40, 3)))
        with ThreadPoolExecutor(4) as pool:
            counts = list(pool.map(lambda _: bulk_files.read_pdf(data)[0], range(8)))
        self.assertEqual(counts, [40] * 8)

    def test_a_blank_page_still_counts(self):
        from reportlab.pdfgen import canvas
        out = io.BytesIO()
        c = canvas.Canvas(out)
        c.drawString(72, 700, 'One')
        c.showPage()
        c.showPage()     # nothing on it
        c.save()
        self.assertEqual(bulk_files.count(out.getvalue(), 'two.pdf')['pages'], 2)

    def test_a_picture_is_one_page_coloured_or_not(self):
        self.assertEqual(bulk_files.count(picture(True), 'photo.png', 'image/png')['colour'], [1])
        self.assertEqual(bulk_files.count(picture(False), 'scan.png', 'image/png')['colour'], [])

    def test_excel_asks_and_unknown_files_are_refused(self):
        self.assertEqual(bulk_files.count(b'x', 'Data tables.xlsx'),
                         {'kind': 'sheet', 'pages': None, 'colour': [], 'ask': True})
        with self.assertRaises(bulk_files.Unreadable) as raised:
            bulk_files.count(b'x', 'logo.cdr')
        self.assertIn('.cdr', str(raised.exception))

    def test_a_broken_pdf_says_so(self):
        with self.assertRaises(bulk_files.Unreadable):
            bulk_files.count(b'%PDF-1.4 not really', 'broken.pdf', 'application/pdf')

    def test_powerpoint_and_word_go_through_a_pdf(self):
        self.assertEqual(bulk_files.kind_of('Launch flyer.pptx'), 'slides')
        self.assertEqual(bulk_files.kind_of('Chapter 1.docx'), 'word')

    @skipUnless(shutil.which('soffice'), 'LibreOffice is not installed here')
    def test_a_word_file_is_counted_as_it_prints(self):
        found = bulk_files.count(docx(3), 'Chapter 1 – Introduction.docx', '')
        self.assertEqual(found['pages'], 3)
        self.assertEqual(found['colour'], [])

    def test_page_lists_read_as_ranges(self):
        self.assertEqual(bulk_files.ranges([1, 2, 3, 7, 9, 10]), '1–3, 7, 9–10')
        claim = {'pages': 10, 'colour': [4, 5, 9]}
        self.assertEqual(bulk_files.split(claim, 'found'),
                         {'bw': 7, 'colour': 3, 'bw_pages': 'pages 1–3, 6–8, 10', 'colour_pages': 'pages 4–5, 9'})
        self.assertEqual(bulk_files.split(claim, 'bw')['bw'], 10)
        self.assertEqual(bulk_files.split(claim, 'colour')['colour'], 10)
        with self.assertRaises(ValueError):
            bulk_files.split({'pages': None, 'colour': []}, 'found', None, 'Data.xlsx')
        self.assertEqual(bulk_files.split({'pages': None, 'colour': []}, 'found', '4')['bw'], 4)


@patch('apps.jobs.services.availability.can_make', return_value=True)
@patch('apps.finance.sheet_engine.SheetEngine.get_branch_lock_status',
       return_value={'can_create_jobs': True, 'lock_reason': ''})
class CounterTests(JobsFixtureMixin, TestCase):

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.bw = Service.objects.create(name='A4 B&W Printing 1-sided', code='BULKBW', category='INSTANT',
                                        unit='PER_PAGE', requires_design=False, requires_file_upload=True,
                                        is_active=True)
        cls.col = Service.objects.create(name='A4 Colour Printing 1-sided', code='BULKCOL', category='INSTANT',
                                         unit='PER_PAGE', requires_design=False, requires_file_upload=True,
                                         is_active=True)
        PricingRule.objects.create(service=cls.bw, branch=None, base_price=Decimal('0.50'),
                                   color_multiplier=Decimal('1.00'), is_active=True)
        PricingRule.objects.create(service=cls.col, branch=None, base_price=Decimal('2.00'),
                                   color_multiplier=Decimal('1.00'), is_active=True)
        cls.customer = CustomerProfile.objects.create(
            phone='0200001234', customer_type=CustomerProfile.INDIVIDUAL, first_name='Kwame', last_name='Asante',
            visit_count=0, total_spend=Decimal('0'), tier=CustomerProfile.REGULAR, confidence_score=0,
            is_priority=False, is_walkin=False, affiliation_active=True)

    def setUp(self):
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, True)
        settings = override_settings(MEDIA_ROOT=media)
        settings.enable()
        self.addCleanup(settings.disable)
        self.api = APIClient()
        self.api.force_authenticate(user=self.bm)

    def counted(self, content, name):
        upload = io.BytesIO(content)
        upload.name = name
        response = self.api.post('/api/v1/jobs/files/count/', {'file': upload}, format='multipart')
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def row(self, token, **extra):
        return {'token': token, 'mode': 'found', 'copies': 3, 'bw_service': self.bw.pk,
                'colour_service': self.col.pk, **extra}

    def lines_for(self, row, pages=999):
        """The two lines the screen sends for a file, with a made-up page count the server must ignore."""
        out = []
        for part, service in (('bw', self.bw), ('colour', self.col)):
            out.append({'service': service.pk, 'quantity': row['copies'], 'sets': row['copies'], 'pages': pages,
                        'bulk': {'token': row['token'], 'part': part, 'mode': row['mode']}})
        return out

    def test_count_holds_the_file_and_signs_what_was_found(self, *_):
        found = self.counted(pdf(32, colour=(8, 15, 22)), 'Chapter 2 – Literature Review.pdf')
        self.assertEqual((found['pages'], found['colour']), (32, [8, 15, 22]))
        self.assertTrue(found['token'])
        self.assertEqual(StagedUpload.objects.get().page_count, 32)

    def test_a_file_octos_cannot_read_is_refused_plainly(self, *_):
        upload = io.BytesIO(b'xx')
        upload.name = 'logo.cdr'
        response = self.api.post('/api/v1/jobs/files/count/', {'file': upload}, format='multipart')
        self.assertEqual(response.status_code, 400)
        self.assertIn('.cdr', response.data['detail'])
        self.assertFalse(StagedUpload.objects.exists())

    def test_quote_prices_black_and_white_and_colour_pages_apart(self, *_):
        mixed = self.counted(pdf(32, colour=(8, 15, 22)), 'Chapter 2.pdf')['token']
        plain = self.counted(pdf(6), 'Questionnaire.pdf')['token']
        response = self.api.post('/api/v1/jobs/files/quote/', {'rows': [
            self.row(mixed), self.row(plain, copies=50), self.row(mixed, mode='bw'),
        ]}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        rows = response.data['rows']
        self.assertEqual((rows[0]['bw'], rows[0]['colour']), (29, 3))
        self.assertEqual((rows[0]['bw_total'], rows[0]['colour_total'], rows[0]['total']), ('43.50', '18.00', '61.50'))
        self.assertEqual(rows[1]['total'], '150.00')
        self.assertEqual(rows[2]['total'], '48.00')          # all 32 pages as black and white
        self.assertEqual(response.data['total'], '259.50')

    def test_excel_is_priced_only_once_its_pages_are_said(self, *_):
        sheet = self.counted(b'not really a spreadsheet', 'Data tables.xlsx')
        self.assertTrue(sheet['ask'])
        rows = self.api.post('/api/v1/jobs/files/quote/', {'rows': [self.row(sheet['token']),
                                                                      self.row(sheet['token'], pages=4)]},
                             format='json').data['rows']
        self.assertIn('Say how many pages', rows[0]['error'])
        self.assertEqual(rows[1]['total'], '6.00')

    def test_the_job_takes_its_pages_from_the_count_and_the_file_once(self, *_):
        token = self.counted(pdf(32, colour=(8, 15, 22)), 'Chapter 2.pdf')['token']
        response = self.api.post('/api/v1/jobs/create/', {
            'branch': self.branch.pk, 'idempotency_key': 'bulk-001', 'customer': self.customer.pk,
            'line_items': self.lines_for(self.row(token)),
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        job = Job.objects.get(pk=response.data['id'])
        bw, colour = JobLineItem.objects.filter(job=job).order_by('id')
        self.assertEqual((bw.pages, colour.pages), (29, 3))
        self.assertEqual(colour.specifications, {'file': 'Chapter 2.pdf', 'print': 'pages 8, 15, 22'})
        self.assertEqual(bw.specifications['print'], 'pages 1–7, 9–14, 16–21, 23–32')
        self.assertEqual(job.estimated_cost, Decimal('61.50'))
        files = JobFile.objects.filter(job=job)
        self.assertEqual(files.count(), 1)
        record = files.get()
        self.assertEqual(record.line_item, bw)
        self.assertFalse(StagedUpload.objects.exists())
        # The held file became the job's without a copy, and still opens.
        self.assertTrue(record.file.name.startswith('staged/'))
        with record.file.open('rb') as handle:
            self.assertTrue(handle.read(5).startswith(b'%PDF'))

    def test_a_token_that_was_altered_is_refused(self, *_):
        token = self.counted(pdf(2), 'Cover.pdf')['token']
        response = self.api.post('/api/v1/jobs/create/', {
            'branch': self.branch.pk, 'idempotency_key': 'bulk-002',
            'line_items': [{'service': self.bw.pk, 'sets': 1, 'pages': 2,
                            'bulk': {'token': token[:-3] + 'abc', 'part': 'bw'}}],
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Job.objects.exists())

    def test_an_invoice_holds_the_files_until_it_becomes_a_job(self, *_):
        token = self.counted(pdf(10, colour=(4,)), 'Chapter 3.pdf')['token']
        response = self.api.post('/api/v1/jobs/proformas/create/', {
            'customer': self.customer.pk,
            'line_items': [{'service': line['service'], 'quantity': 2, 'pages': 1, 'bulk': line['bulk']}
                           for line in self.lines_for(self.row(token, copies=2))],
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        from apps.jobs.models import ProformaInvoice
        proforma = ProformaInvoice.objects.get()
        self.assertEqual([li['pages'] for li in proforma.line_items], [9, 1])
        held = StagedUpload.objects.get()
        self.assertEqual([li['held_file'] for li in proforma.line_items], [held.pk, held.pk])
        self.assertEqual(held.expires_at.date(), proforma.valid_until + __import__('datetime').timedelta(days=1))

        engine = ProformaEngine(self.branch)
        engine.issue(proforma, actor=self.bm)
        job = engine.convert(proforma, actor=self.bm)
        job = job[0] if isinstance(job, tuple) else job
        record = JobFile.objects.get(job=job)
        self.assertEqual(record.original_filename, 'Chapter 3.pdf')
        self.assertEqual(record.line_item.pages, 9)
        self.assertFalse(StagedUpload.objects.exists())

    def test_a_revision_keeps_only_files_the_invoice_held(self, *_):
        token = self.counted(pdf(3), 'Notes.pdf')['token']
        engine = ProformaEngine(self.branch)
        p = engine.create(customer=self.customer, actor=self.bm, raw_lines=[
            {'service': self.bw.pk, 'quantity': 1, 'pages': 1, 'bulk': {'token': token, 'part': 'bw'}}])
        engine.issue(p, actor=self.bm)
        held = p.line_items[0]['held_file']
        revision = engine.revise(p, [
            {'service': self.bw.pk, 'quantity': 4, 'pages': 3, 'held_file': held},
            {'service': self.bw.pk, 'quantity': 1, 'pages': 1, 'held_file': held + 999},
        ], actor=self.bm)
        self.assertEqual([li['held_file'] for li in revision.line_items], [held, None])
