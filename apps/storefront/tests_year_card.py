"""
The year-end card: a customer's year, only what is true, behind a private code.
"""

from datetime import datetime
from unittest import mock

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.customers.models import CustomerProfile
from apps.jobs.models import Job, JobLineItem, Service
from apps.organization.models import Branch
from apps.storefront.models import YearCard
from apps.storefront.services import year_card as yc


@override_settings(MNOTIFY_API_KEY='k', MNOTIFY_SENDER_ID='FarhatPrint', STOREFRONT_HOST='print-octos.vercel.app',
                   YEAR_CARD_FORMAT='picture')
class YearCardTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.branch = Branch.objects.create(name='Card Westland', code='CDWL', address='x')
        cls.banner = Service.objects.create(name='Flexy Banner 6ft', code='CDBAN', category='PRODUCTION',
                                            unit='PER_SQFT', requires_design=False, requires_file_upload=True,
                                            is_active=True)
        cls.cards = Service.objects.create(name='Business Cards', code='CDBC', category='PRODUCTION',
                                           unit='PER_BOX', requires_design=False, requires_file_upload=True,
                                           is_active=True)

    def customer(self, phone, name='Ama'):
        # Registered: a last name as well (a WhatsApp-only record has none).
        return CustomerProfile.objects.create(phone=phone, first_name=name, last_name='Mensah')

    def job(self, customer, when, service, status='PAID'):
        j = Job.objects.create(branch=self.branch, job_type='PRODUCTION', title='t', customer=customer, status=status)
        JobLineItem.objects.create(job=j, service=service, quantity=1, pages=1)
        Job.objects.filter(pk=j.pk).update(created_at=timezone.make_aware(when))
        return j

    def test_a_customers_year_from_their_own_orders(self):
        c = self.customer('0559000001')
        self.job(c, datetime(2026, 3, 4), self.banner)
        self.job(c, datetime(2026, 10, 2), self.banner)
        self.job(c, datetime(2026, 10, 20), self.cards)
        self.job(c, datetime(2026, 11, 1), self.banner, status='CANCELLED')
        self.job(c, datetime(2025, 6, 1), self.cards)
        s = yc.year_of(c, 2026)
        self.assertEqual(s['orders'], 3)
        self.assertEqual(s['favourite'], 'Flexy Banner')
        self.assertEqual(s['first_month'], 'March')
        self.assertEqual((s['biggest_month'], s['biggest_count']), ('October', 2))

    def test_no_orders_means_the_thank_you_card(self):
        c = self.customer('0559000002', 'Kofi')
        card = yc.card_for(c, 2026)
        self.assertEqual(card.kind, YearCard.FAMILY)
        self.assertEqual(card.stats, {})

    def test_one_month_is_not_a_biggest_month(self):
        c = self.customer('0559000003')
        self.job(c, datetime(2026, 5, 5), self.banner)
        self.assertEqual(yc.year_of(c, 2026)['biggest_month'], '')

    def test_the_text_is_one_ascii_sms_with_the_link(self):
        c = self.customer('0559000004', 'Christabelle')
        card = yc.card_for(c, 2026)
        text = yc.card_text(card)
        self.assertLessEqual(len(text), 160)
        self.assertTrue(text.isascii())
        self.assertIn(f'/y/{card.code}', text)
        self.assertIn('Afehyia pa', text)

    def test_the_page_opens_by_code_and_is_marked_opened(self):
        c = self.customer('0559000005')
        self.job(c, datetime(2026, 2, 2), self.banner)
        card = yc.card_for(c, 2026)
        resp = APIClient().get(f'/api/v1/storefront/y/{card.code.lower()}/')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['first_name'], 'Ama')
        self.assertEqual(resp.data['stats']['orders'], 1)
        card.refresh_from_db()
        self.assertIsNotNone(card.opened_at)
        self.assertEqual(APIClient().get('/api/v1/storefront/y/NOPE1234/').status_code, 404)

    def test_registered_customers_only_and_foreign_numbers_too(self):
        ama = self.customer('0559000006')
        kevin = CustomerProfile.objects.create(phone='+16517672006', first_name='Kevin', last_name='Doe')
        chat_only = CustomerProfile.objects.create(phone='0559000008', first_name='Esi')   # made from a chat
        walkin = CustomerProfile.objects.create(phone='0559000009', first_name='W', last_name='K', is_walkin=True)
        who = {c.pk: n for c, n in yc.recipients()}
        self.assertEqual(who.get(ama.pk), '+233559000006')
        self.assertEqual(who.get(kevin.pk), '+16517672006')
        self.assertNotIn(chat_only.pk, who)
        self.assertNotIn(walkin.pk, who)

    def test_a_chat_record_that_ordered_this_year_gets_a_card(self):
        # 18 Dec 2026: 205 of the 224 chat records had ordered (on WhatsApp); only those who just chatted stay out.
        ordered = CustomerProfile.objects.create(phone='0559000040', first_name='Efua')
        self.job(ordered, datetime(2026, 5, 2), self.banner)
        only_cancelled = CustomerProfile.objects.create(phone='0559000041', first_name='Yaw')
        self.job(only_cancelled, datetime(2026, 5, 2), self.banner, status='CANCELLED')
        last_year = CustomerProfile.objects.create(phone='0559000042', first_name='Akos')
        self.job(last_year, datetime(2025, 5, 2), self.banner)
        chatted = CustomerProfile.objects.create(phone='0559000043', first_name='Kojo')
        who = {c.pk for c, _ in yc.recipients(2026)}
        self.assertIn(ordered.pk, who)
        self.assertNotIn(only_cancelled.pk, who)
        self.assertNotIn(last_year.pk, who)
        self.assertNotIn(chatted.pk, who)
        self.assertEqual(yc.light_records(2026), 3)
        self.assertEqual(yc.card_for(ordered, 2026).kind, YearCard.ORDERED)

    @mock.patch('apps.communications.services.whatsapp_outbound.send_template_to')
    def test_send_is_on_whatsapp_once_each_and_a_dry_run_sends_nothing(self, send):
        self.customer('0559000006')
        self.customer('0559000007', 'Kwame')
        call_command('year_end_cards', '--year', '2026')
        self.assertEqual(send.call_count, 0)
        call_command('year_end_cards', '--year', '2026', '--send', '--pause', '0')
        self.assertEqual(send.call_count, 2)
        call_command('year_end_cards', '--year', '2026', '--send', '--pause', '0')
        self.assertEqual(send.call_count, 2)
        chat, name, params = send.call_args.args[:3]
        self.assertEqual(name, 'year_end_card')
        self.assertEqual(params, ['Kwame', '2026'])
        card = YearCard.objects.get(customer__first_name='Kwame')
        self.assertEqual(send.call_args.kwargs['url_suffixes'], [card.code])
        self.assertTrue(send.call_args.kwargs['image'].startswith(b'\x89PNG'))
        self.assertIsNotNone(card.sent_at)

    @mock.patch('apps.communications.services.whatsapp_outbound.send_template_to')
    def test_a_limit_sends_some_and_the_rest_next_time(self, send):
        for n in range(3):
            self.customer(f'055900002{n}', f'Kofi{n}')
        call_command('year_end_cards', '--year', '2026', '--send', '--pause', '0', '--limit', '2')
        self.assertEqual(send.call_count, 2)
        call_command('year_end_cards', '--year', '2026', '--send', '--pause', '0')
        self.assertEqual(send.call_count, 3)

    @mock.patch('apps.communications.services.whatsapp_outbound.send_template_to')
    def test_someone_who_asked_not_to_hear_from_us_is_skipped(self, send):
        from apps.communications.models import Conversation
        self.customer('0559000030', 'Abena')
        Conversation.objects.create(channel=Conversation.WHATSAPP, contact_phone='+233559000030',
                                    marketing_opt_out=True)
        call_command('year_end_cards', '--year', '2026', '--send', '--pause', '0')
        self.assertEqual(send.call_count, 0)
        self.assertIsNone(YearCard.objects.get(customer__first_name='Abena').sent_at)

    @mock.patch('apps.communications.services.whatsapp_outbound.send_template_to')
    def test_a_test_card_is_not_marked_sent(self, send):
        c = self.customer('0559000040')
        self.job(c, datetime(2026, 2, 2), self.banner)
        call_command('year_end_cards', '--year', '2026', '--test', '0556244194', '--as-customer', str(c.pk))
        self.assertEqual(send.call_count, 1)
        self.assertIsNone(YearCard.objects.get(customer=c).sent_at)


class YearCardPictureTests(TestCase):

    def test_both_cards_draw_with_and_without_a_name(self):
        from types import SimpleNamespace as N
        from apps.storefront.services.year_card_image import render
        for card in (N(code='AB12CD34', year=2026, kind='ORDERED', first_name='Christabel',
                       stats={'orders': 23, 'favourite': 'Business Cards', 'first_month': 'January',
                              'biggest_month': 'September', 'biggest_count': 6}),
                     N(code='AB12CD35', year=2026, kind='ORDERED', first_name='',
                       stats={'orders': 1, 'favourite': '', 'first_month': 'June', 'biggest_month': '', 'biggest_count': 0}),
                     N(code='AB12CD36', year=2026, kind='FAMILY', first_name='Kojo', stats={})):
            with self.subTest(kind=card.kind, name=card.first_name):
                png = render(card)
                self.assertTrue(png.startswith(b'\x89PNG'))


class CardButtonTests(TestCase):

    @override_settings(WHATSAPP_ACCESS_TOKEN='t', WHATSAPP_PHONE_NUMBER_ID='1')
    def test_the_view_your_card_button_carries_the_cards_code(self):
        from apps.communications.services import whatsapp_client
        with mock.patch.object(whatsapp_client, '_send', return_value='wamid.X') as sent, \
                mock.patch.object(whatsapp_client, 'upload_media', return_value='MEDIA1'):
            whatsapp_client.send_template('+233559000050', 'year_end_card', params=['Ama', '2026'],
                                          header=('image', b'png', 'card.png', 'image/png'),
                                          url_suffixes=['AB12CD34'])
        parts = sent.call_args.args[1]['template']['components']
        self.assertEqual(parts[-1], {'type': 'button', 'sub_type': 'url', 'index': '0',
                                     'parameters': [{'type': 'text', 'text': 'AB12CD34'}]})
        self.assertEqual(parts[0]['parameters'][0]['image'], {'id': 'MEDIA1'})


class SubmitTheCardTests(TestCase):
    """whatsapp_templates --submit sends year_end_card to Meta (14 Dec 2026): the button's
    link once took the name of Meta's address, and the card went to the card site instead."""

    @override_settings(WHATSAPP_ACCESS_TOKEN='t', WHATSAPP_BUSINESS_ACCOUNT_ID='waba', WHATSAPP_APP_ID='app')
    def test_the_card_goes_to_meta_with_its_picture_and_button(self):
        import json
        import requests

        class Reply:
            def __init__(self, data):
                self.status_code, self._data, self.text = 200, data, json.dumps(data)

            def json(self):
                return self._data

        at_meta = ['order_ready', 'job_question', 'proforma_ready', 'general_followup', 'reconnect',
                   'thank_you_order', 'owner_update', 'receipt_ready', 'invoice_due', 'account_statement',
                   'year_end_card_video', 'invoice_reminder']
        listed = Reply({'data': [{'name': n, 'status': 'APPROVED'} for n in at_meta]})
        posted = []

        def post(url, **kwargs):
            posted.append((url, kwargs.get('json')))
            if url.endswith('/uploads'):
                return Reply({'id': 'upload:1'})
            if 'upload:' in url:
                return Reply({'h': 'HANDLE'})
            return Reply({'status': 'PENDING'})

        with mock.patch.object(requests, 'get', return_value=listed), mock.patch.object(requests, 'post', post):
            call_command('whatsapp_templates', '--submit', stdout=__import__('io').StringIO())

        sent = [(url, body) for url, body in posted if body and body['name'] == 'year_end_card']
        self.assertEqual(len(sent), 1)
        url, body = sent[0]
        self.assertTrue(url.endswith('/waba/message_templates'), url)
        self.assertEqual(body['name'], 'year_end_card')
        self.assertEqual(body['category'], 'MARKETING')
        kinds = [c['type'] for c in body['components']]
        self.assertEqual(kinds, ['HEADER', 'BODY', 'BUTTONS'])
        self.assertEqual(body['components'][0]['example'], {'header_handle': ['HANDLE']})
        button = body['components'][2]['buttons'][0]
        self.assertEqual(button['type'], 'URL')
        self.assertTrue(button['url'].endswith('/y/{{1}}'))


    @override_settings(WHATSAPP_ACCESS_TOKEN='t', WHATSAPP_BUSINESS_ACCOUNT_ID='waba', WHATSAPP_APP_ID='app')
    def test_the_video_card_goes_to_meta_as_a_video(self):
        """year_end_card_video (17 Dec 2026): a VIDEO header with a sample video, marketing, the same button."""
        import json
        import requests

        class Reply:
            def __init__(self, data):
                self.status_code, self._data, self.text = 200, data, json.dumps(data)

            def json(self):
                return self._data

        at_meta = ['order_ready', 'job_question', 'proforma_ready', 'general_followup', 'reconnect',
                   'thank_you_order', 'owner_update', 'receipt_ready', 'invoice_due', 'account_statement',
                   'year_end_card', 'invoice_reminder']
        uploads, posted = [], []

        def post(url, **kwargs):
            posted.append((url, kwargs.get('json')))
            if url.endswith('/uploads'):
                uploads.append(kwargs.get('params') or {})
                return Reply({'id': 'upload:1'})
            if 'upload:' in url:
                return Reply({'h': 'VIDEO_HANDLE'})
            return Reply({'status': 'PENDING'})

        with mock.patch.object(requests, 'get', return_value=Reply({'data': [{'name': n, 'status': 'APPROVED'} for n in at_meta]})), \
                mock.patch.object(requests, 'post', post), \
                mock.patch('apps.communications.management.commands.whatsapp_templates._sample_card_video',
                           return_value=(b'\x00\x00\x00\x18ftypmp42', 'video/mp4')):
            call_command('whatsapp_templates', '--submit', stdout=__import__('io').StringIO())

        sent = [(u, b) for u, b in posted if b and b.get('name') == 'year_end_card_video']
        self.assertEqual(len(sent), 1)
        url, body = sent[0]
        self.assertTrue(url.endswith('/waba/message_templates'))
        self.assertEqual(body['category'], 'MARKETING')
        self.assertEqual(body['components'][0], {'type': 'HEADER', 'format': 'VIDEO',
                                                 'example': {'header_handle': ['VIDEO_HANDLE']}})
        self.assertIn('Press play', body['components'][1]['text'])
        self.assertTrue(body['components'][2]['buttons'][0]['url'].endswith('/y/{{1}}'))
        self.assertIn('video/mp4', str(uploads))


@override_settings(STOREFRONT_HOST='print-octos.vercel.app', YEAR_CARD_DAILY=2, YEAR_CARD_FORMAT='picture')
@mock.patch('apps.communications.services.owner_line.tell')
@mock.patch('apps.communications.services.whatsapp_outbound.send_template_to')
class DailyBatchTests(TestCase):
    """The cards go on their own each morning from 18 December, the day's limit at a time (14 Dec 2026)."""

    def on(self, month, day, hour=10):
        when = timezone.make_aware(datetime(2026, month, day, hour, 0))
        return mock.patch('django.utils.timezone.now', return_value=when)

    def people(self, n):
        return [CustomerProfile.objects.create(phone=f'05590007{i:02d}', first_name=f'Ama{i}', last_name='Mensah')
                for i in range(n)]

    def test_nothing_before_the_18th_or_after_december(self, send, tell):
        self.people(1)
        for month, day in ((12, 17), (1, 2), (11, 30)):
            with self.on(month, day):
                self.assertIsNone(yc.todays_batch())
        self.assertEqual(send.call_count, 0)
        self.assertEqual(YearCard.objects.count(), 0)

    def test_the_days_limit_then_the_rest_the_next_morning(self, send, tell):
        self.people(3)
        with self.on(12, 18):
            first = yc.todays_batch()
        self.assertEqual((first['sent'], first['left']), (2, 1))
        self.assertIn('1 still to go', tell.call_args.args[1])
        self.assertEqual(tell.call_args.kwargs['key'], 'year-cards:2026-12-18')
        with self.on(12, 18, hour=15):
            self.assertIsNone(yc.todays_batch())          # the day's 2 are used up
        with self.on(12, 19):
            second = yc.todays_batch()
        self.assertEqual((second['sent'], second['left']), (1, 0))
        self.assertIn('Every customer due a card now has theirs', tell.call_args.args[1])
        with self.on(12, 20):
            third = yc.todays_batch()
        self.assertEqual(third['sent'], 0)
        self.assertEqual(send.call_count, 3)
        self.assertEqual(tell.call_count, 2)               # nothing to say once everyone has one

    def test_a_card_sent_by_hand_that_day_counts_toward_the_limit(self, send, tell):
        self.people(3)
        with self.on(12, 18, hour=9):
            call_command('year_end_cards', '--year', '2026', '--send', '--limit', '1', '--pause', '0')
        with self.on(12, 18):
            counts = yc.todays_batch()
        self.assertEqual(counts['sent'], 1)
        self.assertEqual(send.call_count, 2)

    def test_opted_out_customers_do_not_use_up_a_place(self, send, tell):
        from apps.communications.models import Conversation
        first, second, _ = self.people(3)
        Conversation.objects.create(channel=Conversation.WHATSAPP, contact_phone='+233559000700',
                                    marketing_opt_out=True)
        with self.on(12, 18):
            counts = yc.todays_batch()
        self.assertEqual((counts['sent'], counts['opted out']), (2, 1))
        self.assertIn('1 opted out', tell.call_args.args[1])

    def test_meta_stopping_us_ends_the_morning_and_says_so(self, send, tell):
        from apps.communications.services.whatsapp_client import WhatsAppError
        self.people(3)
        send.side_effect = WhatsAppError('132001', 'Template name does not exist in the translation')
        with self.on(12, 18):
            counts = yc.todays_batch()
        self.assertEqual(send.call_count, 1)
        self.assertTrue(counts['stopped'].startswith('132001'))
        self.assertEqual(counts['left'], 3)
        self.assertIn('WhatsApp stopped us', tell.call_args.args[1])

    def test_the_schedule_runs_each_morning_18_to_31_december(self, send, tell):
        from django.conf import settings
        entry = settings.CELERY_BEAT_SCHEDULE['year-end-cards']
        self.assertEqual(entry['task'], 'apps.storefront.tasks.send_year_end_cards')
        s = entry['schedule']
        self.assertEqual((s.hour, s.minute, s.month_of_year), ({10}, {0}, {12}))
        self.assertEqual(s.day_of_month, set(range(18, 32)))


class VideoCardTests(TestCase):
    """The card as their own short video (17 Dec 2026)."""

    def card(self, first_name='Akosua', kind='ORDERED'):
        from types import SimpleNamespace
        stats = {'orders': 37, 'favourite': 'A4 Colour', 'first_month': 'March',
                 'biggest_month': 'October', 'biggest_count': 9} if kind == 'ORDERED' else {}
        return SimpleNamespace(code='VID12345', year=2026, first_name=first_name, kind=kind, stats=stats)

    def test_a_real_mp4_for_both_cards(self):
        import shutil
        import subprocess
        import tempfile

        from apps.storefront.services.year_card_video import render
        if not shutil.which('ffprobe'):
            self.skipTest('no ffprobe here')
        for card in (self.card(), self.card('', 'FAMILY')):
            mp4 = render(card, seconds=1.5)
            self.assertEqual(mp4[4:8], b'ftyp')
            self.assertLess(len(mp4), 16 * 1024 * 1024)            # Meta's limit for a video header
            with tempfile.NamedTemporaryFile(suffix='.mp4') as f:
                f.write(mp4)
                f.flush()
                probe = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                                        'stream=codec_name,width,height,pix_fmt', '-of', 'csv=p=0', f.name],
                                       capture_output=True, text=True).stdout.strip()
            self.assertEqual(probe, 'h264,720,1280,yuv420p')       # what WhatsApp plays

    @override_settings(STOREFRONT_HOST='print-octos.vercel.app')
    @mock.patch('apps.communications.services.whatsapp_outbound.send_template_to')
    def test_sent_as_the_video_message(self, send):
        customer = CustomerProfile.objects.create(phone='0559000801', first_name='Akosua', last_name='Mensah')
        card = yc.card_for(customer, 2026)
        with mock.patch('apps.storefront.services.year_card_video.render', return_value=b'\x00\x00\x00\x18ftypmp42') as render:
            result, detail = yc.send_whatsapp(card, '+233559000801')
        self.assertEqual((result, detail), ('sent', ''))
        render.assert_called_once()
        self.assertEqual(send.call_args.args[1], 'year_end_card_video')
        self.assertEqual(send.call_args.kwargs['video'], b'\x00\x00\x00\x18ftypmp42')
        self.assertEqual(send.call_args.kwargs['url_suffixes'], [card.code])
        card.refresh_from_db()
        self.assertIsNotNone(card.sent_at)

    @override_settings(STOREFRONT_HOST='print-octos.vercel.app')
    @mock.patch('apps.communications.services.whatsapp_outbound.send_template_to')
    def test_the_picture_goes_when_the_video_cannot_be_made(self, send):
        customer = CustomerProfile.objects.create(phone='0559000802', first_name='Kwabena', last_name='Asare')
        card = yc.card_for(customer, 2026)
        with mock.patch('apps.storefront.services.year_card_video.render', side_effect=RuntimeError('no ffmpeg')):
            result, detail = yc.send_whatsapp(card, '+233559000802')
        self.assertEqual(result, 'sent')
        self.assertIn('picture', detail)
        self.assertEqual(send.call_args.args[1], 'year_end_card')
        self.assertIn('image', send.call_args.kwargs)

    @override_settings(YEAR_CARD_FORMAT='picture', STOREFRONT_HOST='print-octos.vercel.app')
    @mock.patch('apps.communications.services.whatsapp_outbound.send_template_to')
    def test_picture_when_chosen(self, send):
        customer = CustomerProfile.objects.create(phone='0559000803', first_name='Esi', last_name='Ofori')
        with mock.patch('apps.storefront.services.year_card_video.render') as render:
            yc.send_whatsapp(yc.card_for(customer, 2026), '+233559000803')
        render.assert_not_called()
        self.assertEqual(send.call_args.args[1], 'year_end_card')


@override_settings(STOREFRONT_HOST='print-octos.vercel.app', YEAR_CARD_DAILY=5, YEAR_CARD_FORMAT='picture')
@mock.patch('apps.communications.services.owner_line.tell')
@mock.patch('apps.communications.services.whatsapp_outbound.send_template_to')
class ChunkedMorningTests(TestCase):
    """The morning in chunks, told once at its end (17 Dec 2026)."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        for i in range(7):
            CustomerProfile.objects.create(phone=f'05590009{i:02d}', first_name=f'Yaa{i}', last_name='Owusu')

    def tearDown(self):
        from django.core.cache import cache
        cache.clear()                                  # the morning's tally lives there

    def on(self, day, hour=10):
        when = timezone.make_aware(datetime(2026, 12, day, hour, 0))
        return mock.patch('django.utils.timezone.now', return_value=when)

    def test_chunks_until_the_days_limit_then_one_message(self, send, tell):
        with self.on(18):
            first = yc.todays_batch(chunk=2)
            self.assertTrue(first['more'])
            tell.assert_not_called()
            second = yc.todays_batch(chunk=2)
            self.assertTrue(second['more'])
            last = yc.todays_batch(chunk=2)
        self.assertFalse(last['more'])                 # the day's 5 are used
        self.assertEqual(send.call_count, 5)
        self.assertEqual(tell.call_count, 1)
        self.assertIn('sent 5 this morning', tell.call_args.args[1])
        self.assertIn('2 still to go', tell.call_args.args[1])

    def test_the_task_runs_again_for_the_next_chunk_and_never_twice_at_once(self, send, tell):
        from django.core.cache import cache

        from apps.storefront import tasks
        with self.on(18), mock.patch.object(tasks.send_year_end_cards, 'apply_async') as again, \
                mock.patch.object(yc, 'CHUNK', 2):
            tasks.send_year_end_cards()
        again.assert_called_once()
        cache.add('year-cards-running', 1, 60)
        with self.on(18), mock.patch('apps.storefront.services.year_card.todays_batch') as batch:
            self.assertIsNone(tasks.send_year_end_cards())
        batch.assert_not_called()


@override_settings(STOREFRONT_HOST='print-octos.vercel.app', YEAR_CARD_DAILY=2, YEAR_CARD_FORMAT='picture')
@mock.patch('apps.communications.services.owner_line.tell')
@mock.patch('apps.communications.services.whatsapp_outbound.send_template_to')
class RefusedCardTests(TestCase):
    """
    20 Dec 2026: Meta took 138 cards, then refused them (110 for its spam rate
    limit), and they counted as sent. Now a refusal that may pass goes back in
    the queue for a later morning; one that won't keeps its reason.
    """

    def on(self, day, hour=10):
        return mock.patch('django.utils.timezone.now',
                          return_value=timezone.make_aware(datetime(2026, 12, day, hour, 0)))

    def people(self, n):
        return [CustomerProfile.objects.create(phone=f'05590008{i:02d}', first_name=f'Esi{i}', last_name='Owusu')
                for i in range(n)]          # made-up numbers

    def meta_refused(self, customer, code, title, wamid='wamid.Y1'):
        """The card's message as Meta's webhook leaves it: failed, with the reason."""
        from apps.communications.models import Message
        from apps.communications.services import whatsapp_inbound
        from apps.communications.services.whatsapp_outbound import chat_for_phone
        from apps.core.phones import to_international
        chat = chat_for_phone(to_international(customer.phone), customer.first_name)     # the card's chat
        message = Message.objects.create(conversation=chat, direction=Message.OUTBOUND, channel=Message.WHATSAPP,
                                         kind=yc.text_kind(2026), external_id=wamid, body='Hi')
        with self.captureOnCommitCallbacks(execute=True):
            whatsapp_inbound._apply_status({'id': wamid, 'status': 'failed',
                                            'errors': [{'code': code, 'title': title}]})
        message.refresh_from_db()
        return message

    def test_a_spam_limit_refusal_goes_back_in_the_queue_from_tomorrow_after_the_rest(self, send, tell):
        first, second, third = self.people(3)
        with self.on(19):
            yc.todays_batch()                                     # 2 a day: first and second
        with self.on(19, hour=10):
            self.meta_refused(first, 131048, 'Spam rate limit hit')
        card = YearCard.objects.get(customer=first)
        self.assertIsNone(card.sent_at)
        self.assertEqual((card.refusals, card.retry_on.isoformat()), (1, '2026-12-20'))
        self.assertIn('131048', card.refused)
        with self.on(19, hour=15):
            self.assertEqual(yc.sent_today(2026), 2)              # it still used up a place today
            self.assertEqual([c for c, _ in yc.still_to_send(2026)], [third])     # not again today
            self.assertIsNone(yc.todays_batch())
        with self.on(20):
            self.assertEqual([c for c, _ in yc.still_to_send(2026)], [third, first])   # never tried first
            counts = yc.todays_batch()
        self.assertEqual((counts['sent'], counts['left']), (2, 0))
        self.assertIsNotNone(YearCard.objects.get(customer=first).sent_at)

    def test_a_number_whatsapp_cant_reach_stays_counted_with_its_reason(self, send, tell):
        customer, = self.people(1)
        with self.on(19):
            yc.todays_batch()
            self.meta_refused(customer, 131026, 'Message undeliverable')
        card = YearCard.objects.get(customer=customer)
        self.assertIsNotNone(card.sent_at)
        self.assertEqual((card.refusals, card.refused), (0, '131026: Message undeliverable'))
        self.assertEqual(yc.waiting(2026), 0)

    def test_three_refusals_and_it_stops_trying(self, send, tell):
        customer, = self.people(1)
        with self.on(19):
            yc.todays_batch()
        YearCard.objects.filter(customer=customer).update(refusals=yc.MAX_REFUSALS)
        with self.on(19):
            self.meta_refused(customer, 131048, 'Spam rate limit hit')
        self.assertIsNotNone(YearCard.objects.get(customer=customer).sent_at)

    def test_the_weekends_refusals_are_put_back_once_by_the_command(self, send, tell):
        from io import StringIO
        a, b = self.people(2)
        with self.on(19):
            yc.todays_batch()
        with mock.patch('apps.storefront.services.year_card.refused', return_value=''):   # before this change
            self.meta_refused(a, 131048, 'Spam rate limit hit', wamid='wamid.A')
            self.meta_refused(b, 130472, "User's number is part of an experiment", wamid='wamid.B')
        self.assertEqual(YearCard.objects.filter(sent_at__isnull=True).count(), 0)
        out = StringIO()
        with self.on(20, hour=18):
            call_command('year_end_cards', '--requeue-refused', stdout=out)
            self.assertIn('Back in the queue: 1', out.getvalue())
            self.assertIn("won't take them: 1", out.getvalue())
            call_command('year_end_cards', '--requeue-refused', stdout=out)   # again: nothing twice
        self.assertIn('Back in the queue: 0', out.getvalue().splitlines()[-1])
        self.assertEqual(YearCard.objects.get(customer=a).refusals, 1)
        self.assertEqual(YearCard.objects.get(customer=a).retry_on.isoformat(), '2026-12-21')

    def test_an_older_failure_after_a_resend_changes_nothing(self, send, tell):
        customer, = self.people(1)
        with self.on(19):
            yc.todays_batch()
        with mock.patch('apps.storefront.services.year_card.refused', return_value=''):
            old = self.meta_refused(customer, 131048, 'Spam rate limit hit', wamid='wamid.OLD')
        from apps.communications.models import Message
        Message.objects.create(conversation=old.conversation, direction=Message.OUTBOUND,
                               channel=Message.WHATSAPP, kind=old.kind, external_id='wamid.NEW', body='Hi')
        self.assertEqual(yc.refused(old), '')
        self.assertIsNotNone(YearCard.objects.get(customer=customer).sent_at)

    def test_the_dry_run_says_who_waits_and_who_whatsapp_wont_take(self, send, tell):
        from io import StringIO
        a, b, c = self.people(3)
        with self.on(19):
            yc.todays_batch()
            self.meta_refused(a, 131048, 'Spam rate limit hit', wamid='wamid.A')
            self.meta_refused(b, 131026, 'Message undeliverable', wamid='wamid.B')
            out = StringIO()
            call_command('year_end_cards', stdout=out)
        text = out.getvalue()
        self.assertIn('1 already sent, 2 to send', text)
        self.assertIn('Of those, 1 were refused by Meta and wait for a later morning', text)
        self.assertIn('WhatsApp would not take: 1', text)
