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


@override_settings(MNOTIFY_API_KEY='k', MNOTIFY_SENDER_ID='FarhatPrint', STOREFRONT_HOST='print-octos.vercel.app')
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
                   'thank_you_order', 'owner_update', 'receipt_ready', 'invoice_due', 'account_statement']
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
