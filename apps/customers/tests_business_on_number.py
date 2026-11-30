"""
A business on a person's number (30 Nov 2026).

Dr. Michael Dwumfour wanted his invoice in his company's name; the only
number he has is his own, and every customer needed one of their own, so
the company couldn't be registered. Now a business may have none: it is
linked to him as its rep and uses his number wherever it must be reached.

Run: docker compose run --rm web python manage.py test apps.customers.tests_business_on_number -t .
"""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.communications.models import Message
from apps.communications.tests import make_conversation, make_org, make_user
from apps.customers.businesses import CantRegister, register_on_number
from apps.customers.models import CustomerProfile, Membership

MEMORY = {**settings.STORAGES, 'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'}}
HIS = '+233244006297'


def person(phone=HIS, first='Michael', last='Dwumfour', title='DR'):
    return CustomerProfile.objects.create(phone=phone, first_name=first, last_name=last, title=title,
                                          customer_type='INDIVIDUAL')


class RegisterOnNumberTests(TestCase):

    def setUp(self):
        self.him = person()

    def test_the_business_borrows_his_number(self):
        biz = register_on_number(self.him, 'Dwumfour Consult Ltd', 'East Legon')
        self.assertIsNone(biz.phone)
        self.assertTrue(biz.on_borrowed_number)
        self.assertEqual(biz.contact_phone, HIS)
        self.assertEqual(biz.contact_person, self.him)
        link = Membership.objects.get(person=self.him, organisation=biz)
        self.assertEqual((link.role, link.named, link.ended_at), ('REP', True, None))
        self.assertEqual((biz.first_name, biz.last_name, biz.title), ('Michael', 'Dwumfour', 'DR'))
        self.assertEqual(biz.display_name, 'Dwumfour Consult Ltd')

    def test_asking_twice_gives_the_same_business(self):
        first = register_on_number(self.him, 'Dwumfour Consult Ltd')
        again = register_on_number(self.him, '  dwumfour   consult ltd ')
        self.assertEqual(first, again)
        self.assertEqual(CustomerProfile.objects.filter(customer_type='BUSINESS').count(), 1)

    def test_many_businesses_can_be_without_numbers(self):
        other = person('+233244000777', 'Ama', 'Owusu', 'MS')
        register_on_number(self.him, 'Dwumfour Consult Ltd')
        register_on_number(other, 'Owusu Fabrics')
        self.assertEqual(CustomerProfile.objects.filter(phone__isnull=True).count(), 2)

    def test_an_empty_number_is_stored_as_none(self):
        biz = CustomerProfile.objects.create(customer_type='BUSINESS', company_name='Blank Ltd', phone='')
        self.assertIsNone(biz.phone)

    def test_only_a_person_lends_a_number(self):
        biz = register_on_number(self.him, 'Dwumfour Consult Ltd')
        with self.assertRaises(CantRegister):
            register_on_number(biz, 'Another Ltd')
        with self.assertRaises(CantRegister):
            register_on_number(self.him, '   ')

    def test_the_rep_is_the_contact_before_others(self):
        biz = register_on_number(self.him, 'Dwumfour Consult Ltd')
        staff = person('+233244000555', 'Kojo', 'Asante', 'MR')
        Membership.objects.create(person=staff, organisation=biz, role='STAFF', named=True)
        self.assertEqual(biz.contact_phone, HIS)

    def test_its_own_line_comes_first_when_added(self):
        biz = register_on_number(self.him, 'Dwumfour Consult Ltd')
        biz.phone = '+233302000111'
        biz.save()
        self.assertEqual(biz.contact_phone, '+233302000111')
        self.assertIsNone(biz.contact_person)


class TheCounterTests(TestCase):

    def setUp(self):
        self.branch = make_org()
        self.user = make_user('desk@octos.test', self.branch)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.him = person()

    def test_register_a_business_on_his_number(self):
        r = self.client.post(f'/api/v1/customers/{self.him.pk}/business/',
                             {'company_name': 'Dwumfour Consult Ltd', 'address': 'East Legon', 'role': 'REP'},
                             format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(r.data['display_name'], 'Dwumfour Consult Ltd')
        self.assertIsNone(r.data['phone'])
        self.assertTrue(r.data['on_borrowed_number'])
        self.assertEqual(r.data['contact_phone'], '024 400 6297')
        him = self.client.get(f'/api/v1/customers/{self.him.pk}/').data
        self.assertEqual([l['name'] for l in him['links']], ['Dwumfour Consult Ltd'])

    def test_no_name_no_business(self):
        r = self.client.post(f'/api/v1/customers/{self.him.pk}/business/', {'company_name': ''}, format='json')
        self.assertEqual(r.status_code, 400)

    def test_its_only_number_cant_walk_away(self):
        biz = register_on_number(self.him, 'Dwumfour Consult Ltd')
        link = Membership.objects.get(organisation=biz)
        self.user.is_superuser = True
        self.user.save()
        r = self.client.post(f'/api/v1/customers/links/{link.pk}/end/')
        self.assertEqual(r.status_code, 400)
        self.assertIn('uses', r.data['detail'])

    def test_a_person_keeps_their_number(self):
        from rest_framework.exceptions import ValidationError
        from apps.customers.services import edit_customer
        with self.assertRaises(ValidationError):
            edit_customer(pk=self.him.pk, user=self.user, data={'phone': ''})
        biz = register_on_number(self.him, 'Dwumfour Consult Ltd')
        biz.phone = '+233302000111'
        biz.save()
        edit_customer(pk=biz.pk, user=self.user, data={'phone': ''})
        biz.refresh_from_db()
        self.assertIsNone(biz.phone)
        self.assertEqual(biz.contact_phone, HIS)


class ReachingTheBusinessTests(TestCase):

    def setUp(self):
        self.him = person()
        self.biz = register_on_number(self.him, 'Dwumfour Consult Ltd', 'East Legon')

    def test_its_jobs_find_his_chat(self):
        from apps.communications.services.job_link import phones_of
        self.assertEqual(phones_of(self.biz), [HIS])

    def test_its_lead_is_his(self):
        from types import SimpleNamespace
        from apps.jobs.services.counter_intake import _lead_for
        lead = _lead_for(SimpleNamespace(customer=self.biz))
        self.assertEqual(lead.phone, HIS)
        self.assertEqual(lead.customer, self.him)

    def test_the_receipt_names_the_business_with_his_number(self):
        from types import SimpleNamespace
        from apps.finance.receipt_engine import ReceiptEngine
        engine = ReceiptEngine.__new__(ReceiptEngine)
        name, phone = engine._snapshot_customer(SimpleNamespace(customer=self.biz, pk=None), '')
        self.assertEqual((name, phone), ('Dwumfour Consult Ltd', HIS))


@override_settings(STORAGES=MEMORY)
class OctosOnWhatsAppTests(TestCase):

    def setUp(self):
        from apps.jobs.models import PricingRule, Service
        self.branch = make_org()
        self.branch.is_trading = True
        self.branch.save()
        call_command('setup_octos', stdout=open('/dev/null', 'w'))
        s = Service.objects.create(code='PRN2', name='A4 Printing (both sides)', category='INSTANT', unit='sheet',
                                   is_active=True, smart_defaults={'sides': 'DOUBLE'})
        PricingRule.objects.create(service=s, branch=None, base_price=Decimal('1.50'), is_active=True)
        self.conv = make_conversation(None, contact_phone=HIS, contact_name='Michael')
        from apps.communications.tests_whatsapp_outbound import customer_wrote
        customer_wrote(self.conv, timedelta(minutes=2))

    def test_use_my_company_sets_it_up_on_his_number(self):
        from apps.communications.assistant import proformas
        him = person()
        result = proformas.set_up_business(self.conv, 'Dwumfour Consult Ltd', 'East Legon')
        self.assertTrue(result['ok'])
        biz = CustomerProfile.objects.get(company_name='Dwumfour Consult Ltd')
        self.assertEqual(biz.contact_person, him)
        note = self.conv.messages.get(is_internal_note=True)
        self.assertIn('Octos set up Dwumfour Consult Ltd', note.body)
        again = proformas.set_up_business(self.conv, 'Dwumfour Consult Ltd', 'East Legon')
        self.assertTrue(again['already'])

    def test_someone_new_is_asked_their_own_name_first(self):
        from apps.communications.assistant import proformas
        asked = proformas.set_up_business(self.conv, 'Dwumfour Consult Ltd', 'East Legon')
        self.assertTrue(asked['needs_customer_details'])
        done = proformas.set_up_business(self.conv, 'Dwumfour Consult Ltd', 'East Legon',
                                         first_name='Michael', last_name='Dwumfour')
        self.assertTrue(done['ok'])
        self.conv.refresh_from_db()
        self.assertEqual(self.conv.customer.phone, HIS)

    def test_the_proforma_goes_in_the_business_name(self):
        from apps.communications.assistant import proformas
        from apps.jobs.models import ProformaInvoice
        him = person()
        biz = register_on_number(him, 'Dwumfour Consult Ltd', 'East Legon')
        with patch('apps.jobs.pdf.proforma_pdf.build_proforma_pdf', return_value=b'%PDF-1.4'):
            result = proformas.send_proforma(self.conv, [{'service_code': 'PRN2', 'quantity': 1,
                                                          'specifications': {'pages': 4}}],
                                             for_business='Dwumfour Consult')
        proforma = ProformaInvoice.objects.get(proforma_number=result['proforma'])
        self.assertEqual(proforma.customer, biz)
        self.assertEqual(proforma.contact_phone, HIS)
        self.assertIn('Dwumfour', proforma.contact_person)
        self.assertTrue(self.conv.messages.filter(message_type=Message.DOCUMENT).exists())

    def test_a_business_he_doesnt_rep_is_refused(self):
        from apps.communications.assistant import proformas
        person()
        result = proformas.send_proforma(self.conv, [{'service_code': 'PRN2', 'quantity': 1}],
                                         for_business='Somebody Else Ltd')
        self.assertIn("aren't linked", result['error'])

    def test_octos_is_told_who_he_represents(self):
        from apps.communications.assistant import prompt
        him = person()
        register_on_number(him, 'Dwumfour Consult Ltd')
        self.conv.customer = him
        self.conv.save()
        line = prompt._customer_line(self.conv)
        self.assertIn('They represent: Dwumfour Consult Ltd', line)
        self.assertIn('Is this for you, or for Dwumfour Consult Ltd?', prompt.RULES)


class TheQuotePanelTests(TestCase):

    def setUp(self):
        self.branch = make_org()
        self.user = make_user('quote@octos.test', self.branch)
        self.user.is_superuser = True
        self.user.save()
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.conv = make_conversation(self.branch, contact_phone=HIS)

    def test_send_as_lists_his_businesses(self):
        him = person()
        biz = register_on_number(him, 'Dwumfour Consult Ltd')
        r = self.client.get(f'/api/v1/communications/{self.conv.pk}/quote/for/')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['person']['id'], him.pk)
        self.assertEqual(r.data['businesses'], [{'id': biz.pk, 'name': 'Dwumfour Consult Ltd'}])

    def test_someone_unknown_has_none(self):
        r = self.client.get(f'/api/v1/communications/{self.conv.pk}/quote/for/')
        self.assertEqual(r.data, {'person': None, 'businesses': []})
