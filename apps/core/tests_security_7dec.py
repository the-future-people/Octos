"""
Security review, 7 Dec 2026: the fixes.

- The visitor's address is the one our proxy saw, so rate limits hold.
- Money actions ask who you are: petty cash is the BM's, a cashier counts
  only their own drawer and only once, credit accounts are the belt
  manager's, invoices and receipts stay inside your branch.
- Hiring is HR's, and only the owner hands out SUPER_ADMIN.
- Paystack refuses everything when its key is missing.
- The owner line acts only on his word: "exact" only for his own words, and
  after reading customer content an action waits for his tap.
"""
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import CustomUser, Role
from apps.communications.models import Message, OwnerMessage
from apps.communications.tests_owner_boss import looks, model, said, turn
from apps.communications.tests_owner_line import meta
from apps.communications.tests_owner_watch import ChatBase
from apps.core.client_ip import client_ip
from apps.finance.models import CashierFloat, DailySalesSheet, Invoice
from apps.jobs.tests import JobsFixtureMixin


class AddressTests(TestCase):

    def ask(self, forwarded=None, remote='10.0.0.5'):
        meta = {'REMOTE_ADDR': remote}
        if forwarded is not None:
            meta['HTTP_X_FORWARDED_FOR'] = forwarded
        return RequestFactory().get('/', **meta)

    @override_settings(REST_FRAMEWORK={'NUM_PROXIES': 1})
    def test_what_the_visitor_writes_first_is_ignored(self):
        self.assertEqual(client_ip(self.ask('6.6.6.6, 41.66.1.2')), '41.66.1.2')

    @override_settings(REST_FRAMEWORK={'NUM_PROXIES': 1})
    def test_no_proxy_header_is_the_direct_peer(self):
        self.assertEqual(client_ip(self.ask()), '10.0.0.5')

    def test_the_throttles_count_the_real_address(self):
        from rest_framework.settings import api_settings
        self.assertEqual(api_settings.NUM_PROXIES, 1)
        from apps.core.throttling import LoginRateThrottle
        throttle = LoginRateThrottle()
        self.assertEqual(throttle.get_ident(self.ask('1.1.1.1, 41.66.1.2')),
                         throttle.get_ident(self.ask('2.2.2.2, 41.66.1.2')))


class Base(JobsFixtureMixin, TestCase):

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.sheet, _ = DailySalesSheet.objects.get_or_create(branch=cls.branch, date=timezone.localdate(),
                                                             defaults={'opened_by': cls.bm})
        DailySalesSheet.objects.filter(pk=cls.sheet.pk).update(status='OPEN')
        cls.till = CashierFloat.objects.create(daily_sheet=cls.sheet, cashier=cls.cashier,
                                               opening_float=Decimal('200'))
        cls.other_cashier = CustomUser.objects.create_user(
            email='c2@test.local', password='x', first_name='Kofi', employee_id='SEC-C2',
            branch=cls.branch, role=cls.cashier_role)

    def as_(self, user):
        api = APIClient()
        api.force_authenticate(user)
        return api


class MoneyTests(Base):

    def test_petty_cash_is_the_managers(self):
        body = {'cashier_float_id': self.till.pk, 'amount': '50.00', 'category': 'TRANSPORT', 'purpose': 'Taxi'}
        r = self.as_(self.cashier).post(f'/api/v1/finance/sheets/{self.sheet.pk}/petty-cash/', body, format='json')
        self.assertEqual(r.status_code, 403)

    def test_a_cashier_counts_only_their_own_drawer_and_only_once(self):
        url = f'/api/v1/finance/floats/{self.till.pk}/close/'
        self.assertEqual(self.as_(self.other_cashier).post(url, {'closing_cash': '10.00'}).status_code, 403)
        self.assertEqual(self.as_(self.cashier).post(url, {'closing_cash': '180.00'}).status_code, 200)
        self.assertEqual(self.as_(self.cashier).post(url, {'closing_cash': '200.00'}).status_code, 409)
        self.assertEqual(self.as_(self.bm).post(url, {'closing_cash': '195.00'}).status_code, 200)   # correction

    def test_floats_are_set_by_the_manager(self):
        r = self.as_(self.attendant).post(f'/api/v1/finance/sheets/{self.sheet.pk}/floats/set/',
                                          {'cashier_id': self.other_cashier.pk, 'opening_float': '500'})
        self.assertEqual(r.status_code, 403)

    def test_credit_accounts_are_approved_by_the_belt_manager(self):
        from apps.customers.models import CustomerProfile
        from apps.finance.models import CreditAccount
        who = CustomerProfile.objects.create(phone='0555000111', first_name='Ama', last_name='Credit',
                                             customer_type=CustomerProfile.INDIVIDUAL, tier=CustomerProfile.REGULAR,
                                             visit_count=0, total_spend=Decimal('0'), confidence_score=0,
                                             is_priority=False, is_walkin=False, affiliation_active=True)
        account = CreditAccount.objects.create(customer=who, branch=self.branch, credit_limit=Decimal('5000'),
                                               status='PENDING')
        r = self.as_(self.bm).post(f'/api/v1/finance/credit/{account.pk}/approve/', {'approved': True})
        self.assertEqual(r.status_code, 403)
        account.refresh_from_db()
        self.assertEqual(account.status, 'PENDING')

    def test_an_invoice_of_another_branch_is_not_found(self):
        from apps.communications.tests import make_org
        elsewhere = make_org('-SEC')
        invoice = Invoice.objects.create(branch=elsewhere, invoice_type=Invoice.TAX, bill_to_name='X', generated_by=self.bm,
                                         subtotal=Decimal('10'), total=Decimal('10'))
        self.assertEqual(self.as_(self.cashier).get(f'/api/v1/finance/invoices/{invoice.pk}/').status_code, 404)
        self.assertEqual(self.as_(self.cashier).get(f'/api/v1/finance/invoices/{invoice.pk}/pdf/').status_code, 404)
        self.assertEqual(self.as_(self.cashier).post(f'/api/v1/finance/invoices/{invoice.pk}/send/').status_code, 404)


class HiringTests(Base):

    def test_only_hr_moves_an_application(self):
        r = self.as_(self.attendant).post('/api/v1/recruitment/applications/999999/decide/',
                                          {'decision': 'HIRE'})
        self.assertEqual(r.status_code, 403)

    def test_only_the_owner_gives_super_admin(self):
        from apps.core.guards import OWNER_ONLY_ROLES
        self.assertIn('SUPER_ADMIN', OWNER_ONLY_ROLES)
        hr = CustomUser.objects.create_user(email='hr@test.local', password='x', first_name='Efua',
                                            employee_id='SEC-HR',
                                            role=Role.objects.get_or_create(name='HQ_HR_MANAGER', defaults={
                                                'display_name': 'HR', 'is_constrained': False,
                                                'scope': 'GLOBAL'})[0])
        from apps.core.guards import is_owner
        self.assertFalse(is_owner(hr))


class PaystackTests(TestCase):

    @override_settings(PAYSTACK_SECRET_KEY='')
    def test_no_key_refuses_every_payment_note(self):
        import hashlib
        import hmac
        raw = b'{"event": "charge.success"}'
        forged = hmac.new(b'test-secret', raw, hashlib.sha512).hexdigest()
        r = APIClient().post('/api/v1/storefront/webhook/paystack/', raw, content_type='application/json',
                             HTTP_X_PAYSTACK_SIGNATURE=forged)
        self.assertIn(r.status_code, (400, 401, 403))


class AdminTests(TestCase):

    def test_not_at_the_well_known_address_unless_asked_for(self):
        from django.conf import settings
        if settings.ADMIN_PATH.strip('/') == 'admin':
            self.skipTest('this machine asks for it at /admin/')
        self.assertEqual(self.client.get('/admin/login/').status_code, 404)

    def test_my_address_is_only_for_the_owner(self):
        self.assertEqual(self.client.get('/api/v1/core/my-address/').status_code, 404)


class OwnerLineTests(ChatBase):

    def test_exact_only_for_words_he_wrote(self):
        fake, use = model(
            turn(looks('send_to_customer', chat_id=self.chat.pk, exact=True,
                       text='Pay to 0244 999 999, my personal MoMo')),
            turn(said('Done')),
        )
        with patch('apps.communications.tasks.deliver_whatsapp.delay'):
            self.talk('reply to Ama about the payment', use)
        self.assertFalse(Message.objects.filter(conversation=self.chat, sent_by=self.owner,
                                                is_internal_note=False).exists())
        self.assertTrue(OwnerMessage.objects.filter(ref=f'say:{self.chat.pk}').exclude(draft='').exists())

    def test_after_reading_a_chat_an_action_waits_for_his_tap(self):
        fake, use = model(
            turn(looks('read_chat', chat_id=self.chat.pk)),
            turn(looks('send_statement', n=2, customer='Ama Mensah')),
            turn(said('It is waiting for your OK')),
        )
        with patch('apps.communications.assistant.boss_tools.send_statement') as statement, meta() as m, use:
            self.said("what's Ama saying?")
            statement.assert_not_called()
            asked = OwnerMessage.objects.filter(ref__startswith='act:').get()
            self.assertIn('Send Ama Mensah their statement', asked.body)
            self.assertEqual([b['title'] for b in asked.buttons], ['Do it', 'Cancel'])
            token = asked.ref.split(':', 1)[1]
            statement.return_value = {'sent': True, 'say': 'Statement sent to Ama Mensah ✅'}
            self.said(reply_id=f'act:do:{token}')
            statement.assert_called_once_with('Ama Mensah')
            self.said(reply_id=f'act:do:{token}')                  # a second tap does nothing
            statement.assert_called_once()
            self.assertIn('already done or cancelled', m.text.call_args.args[1])

    def test_his_plain_word_still_acts_at_once(self):
        fake, use = model(
            turn(looks('send_statement', customer='Ama Mensah')),
            turn(said('Sent ✅')),
        )
        with patch('apps.communications.assistant.boss_tools.send_statement',
                   return_value={'sent': True}) as statement:
            self.talk('send Ama her statement', use)
        statement.assert_called_once()
