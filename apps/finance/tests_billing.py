"""
Bill it: pay later (3 Dec 2026).

Mr. Dwumfour's company had its work done and pays later; another company we
know was too busy to pick up and pay. A branch manager bills the work: it is
done and handed over (so it is owed), out of the cashier's queue, and the
customer gets an invoice due in 7 days. No credit account needs a reason and
tells the owner; a credit account must have room. The cashier takes the
money in parts or whole; on the due date Octos reminds them once.
"""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.customers.models import CustomerProfile
from apps.finance.models import CreditAccount, Invoice
from apps.finance.services import billing, owing
from apps.jobs.models import Job, PricingRule, ProformaInvoice
from apps.jobs.services.proforma_engine import ProformaEngine
from apps.jobs.tests import JobsFixtureMixin

SEND = 'apps.finance.services.billing.send_invoice'
TELL = 'apps.communications.services.owner_line.tell'


@override_settings(BILL_DUE_DAYS=7)
class Base(JobsFixtureMixin, TestCase):

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.dwumfour = CustomerProfile.objects.create(
            phone='0555000777', customer_type=CustomerProfile.INDIVIDUAL, first_name='Kwabena',
            last_name='Dwumfour', visit_count=0, total_spend=Decimal('0'), tier=CustomerProfile.REGULAR,
            confidence_score=0, is_priority=False, is_walkin=False, affiliation_active=True)
        PricingRule.objects.create(service=cls.service, branch=cls.branch, base_price=Decimal('10.00'),
                                   color_multiplier=Decimal('1.00'), is_active=True)

    def setUp(self):
        self.sending = patch(SEND, return_value=(True, 'chat'))
        self.sent = self.sending.start()
        self.addCleanup(self.sending.stop)
        told = patch(TELL)
        self.told = told.start()
        self.addCleanup(told.stop)

    def job(self, cost='300.00', **extra):
        fields = dict(branch=self.branch, job_type=Job.PRODUCTION, title='Company brochures',
                      customer=self.dwumfour, status=Job.PENDING_PAYMENT, estimated_cost=Decimal(cost),
                      intake_by=self.bm)
        fields.update(extra)
        return Job.objects.create(**fields)

    def account(self, limit='500.00', balance='0.00', status='ACTIVE'):
        return CreditAccount.objects.create(customer=self.dwumfour, branch=self.branch, credit_limit=Decimal(limit),
                                            current_balance=Decimal(balance), status=status)

    def issued(self, quantity=30):
        engine = ProformaEngine(self.branch)
        p = engine.create(customer=self.dwumfour, raw_lines=[{'service': self.service.pk, 'quantity': quantity,
                                                               'pages': 1}], actor=self.bm)
        engine.issue(p, actor=self.bm)
        p.refresh_from_db()
        return p


class BillingTests(Base):

    def test_the_work_goes_out_owed_and_leaves_the_cashier(self):
        job = self.job()
        invoice, sent, how = billing.bill_later(job, self.bm, reason='Company, known to us, busy this week')
        job.refresh_from_db()
        self.assertEqual((job.status, job.payment_state, job.work_state, job.handover_state),
                         (Job.COMPLETE, 'UNPAID', 'DONE', 'HANDED_OVER'))
        self.assertIn(job.pk, set(owing.owing_jobs([self.branch.pk]).values_list('pk', flat=True)))
        self.assertTrue(invoice.pay_later)
        self.assertEqual(invoice.invoice_type, Invoice.TAX)
        self.assertEqual(invoice.total, Decimal('300.00'))           # one line in the job's name
        self.assertEqual(invoice.due_date, timezone.localdate() + timedelta(days=7))
        self.assertEqual(invoice.bm_note, 'Company, known to us, busy this week')
        self.assertEqual((sent, how), (True, 'chat'))
        self.assertIn('Billed to pay later', job.notes)
        self.assertEqual(job.amount_paid or 0, 0)                    # billing moves no money

    def test_no_credit_account_needs_a_reason_and_tells_the_owner(self):
        with self.assertRaisesMessage(billing.CantBill, 'no credit account'):
            billing.bill_later(self.job(), self.bm, reason='   ')
        self.assertFalse(Invoice.objects.exists())
        billing.bill_later(self.job(), self.bm, reason='Known company')
        self.told.assert_called_once()
        self.assertIn('Known company', self.told.call_args.args[1])

    def test_a_credit_account_needs_no_reason_but_must_have_room(self):
        self.account(limit='500.00', balance='100.00')
        billing.bill_later(self.job('300.00'), self.bm)
        self.told.assert_not_called()                                # within their terms: no knock
        with self.assertRaisesMessage(billing.CantBill, 'Over their credit limit'):
            billing.bill_later(self.job('200.00'), self.bm)          # 100 + 300 billed + 200 > 500

    def test_a_suspended_account_is_no_account(self):
        self.account(status='SUSPENDED')
        with self.assertRaisesMessage(billing.CantBill, 'no credit account'):
            billing.bill_later(self.job(), self.bm)

    def test_only_the_bm_or_owner(self):
        with self.assertRaises(PermissionError):
            billing.bill_later(self.job(), self.cashier, reason='x')

    def test_never_twice_never_walk_ins_never_settled(self):
        job = self.job()
        billing.bill_later(job, self.bm, reason='x')
        with self.assertRaisesMessage(billing.CantBill, 'already billed'):
            billing.bill_later(job, self.bm, reason='x')
        with self.assertRaisesMessage(billing.CantBill, 'walk-in'):
            billing.bill_later(self.job(customer=None), self.bm, reason='x')
        with self.assertRaisesMessage(billing.CantBill, 'Nothing is owed'):
            billing.bill_later(self.job(amount_paid=Decimal('300.00'), payment_state='SETTLED'), self.bm, reason='x')

    def test_a_deposit_paid_job_bills_what_is_left(self):
        job = self.job(amount_paid=Decimal('100.00'), payment_state='DEPOSIT_PAID', status=Job.IN_PROGRESS)
        sheet = billing.preview(job)
        self.assertEqual(sheet['amount'], '200.00')
        invoice, _, _ = billing.bill_later(job, self.bm, reason='x')
        self.assertEqual(billing._owed_words(invoice), 'GHS 200.00 left of GHS 300.00')

    def test_the_sheet(self):
        sheet = billing.preview(self.job())
        self.assertEqual(sheet['bill_to'], 'Kwabena Dwumfour')
        self.assertEqual((sheet['needs_reason'], sheet['credit_account'], sheet['problem']), (True, False, ''))
        self.assertEqual(sheet['due_days'], 7)
        self.account(limit='100.00')
        sheet = billing.preview(self.job())
        self.assertFalse(sheet['needs_reason'])
        self.assertIn('Over their credit limit', sheet['problem'])


class PayingTests(Base):

    def pay(self, job, amount=None, method='CASH'):
        api = APIClient()
        api.force_authenticate(self.cashier)
        body = {'payment_method': method}
        if amount is not None:
            body['amount'] = amount
        return api.post(f'/api/v1/jobs/{job.pk}/cashier/balance/', body, format='json')

    def test_a_bill_is_paid_in_parts_then_settles(self):
        job = self.job()
        invoice, _, _ = billing.bill_later(job, self.bm, reason='x')
        r = self.pay(job, '120.00')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['balance_due'], '180.00')
        job.refresh_from_db()
        self.assertEqual(job.payment_state, 'DEPOSIT_PAID')
        invoice.refresh_from_db()
        self.assertNotEqual(invoice.status, Invoice.PAID)
        self.assertEqual(self.pay(job, '200.00').status_code, 400)   # more than they owe
        r = self.pay(job)                                            # the rest
        self.assertEqual(r.status_code, 200, r.data)
        job.refresh_from_db()
        invoice.refresh_from_db()
        self.assertEqual((job.payment_state, invoice.status), ('SETTLED', Invoice.PAID))

    def test_any_other_balance_is_still_taken_whole(self):
        job = self.job(amount_paid=Decimal('100.00'), payment_state='DEPOSIT_PAID', status=Job.IN_PROGRESS,
                       work_state='DONE')
        r = self.pay(job, '50.00')                                    # amount ignored: not a bill
        self.assertEqual(r.status_code, 200, r.data)
        job.refresh_from_db()
        self.assertEqual(job.payment_state, 'SETTLED')

    def test_balances_show_the_bill(self):
        job = self.job()
        invoice, _, _ = billing.bill_later(job, self.bm, reason='x')
        Invoice.objects.filter(pk=invoice.pk).update(due_date=timezone.localdate() - timedelta(days=2))
        api = APIClient()
        api.force_authenticate(self.cashier)
        rows = api.get('/api/v1/jobs/cashier/balances/').data['results']
        row = next(r for r in rows if r['id'] == job.pk)
        self.assertEqual(row['bill']['invoice_number'], invoice.invoice_number)
        self.assertEqual(row['bill']['overdue_days'], 2)


class ProformaBillTests(Base):

    def test_done_already_bill_it(self):
        p = self.issued()
        job, invoice, sent, how = ProformaEngine(self.branch).bill_done(p, self.bm, reason='Mr. Dwumfour pays Friday')
        p.refresh_from_db()
        self.assertEqual((p.status, p.agreed_terms, p.job), (ProformaInvoice.Status.CONVERTED, 'BILLED', job))
        self.assertEqual((job.status, job.work_state, job.handover_state), (Job.COMPLETE, 'DONE', 'HANDED_OVER'))
        self.assertIsNone(job.daily_sheet)                            # never at the till
        self.assertEqual(invoice.total, p.total)
        self.assertEqual(invoice.job, job)

    def test_nothing_is_left_half_done(self):
        p = self.issued()
        with self.assertRaisesMessage(ValueError, 'no credit account'):
            ProformaEngine(self.branch).bill_done(p, self.bm, reason='')
        p.refresh_from_db()
        self.assertEqual(p.status, ProformaInvoice.Status.ISSUED)
        self.assertFalse(Job.objects.filter(customer=self.dwumfour).exists())
        with self.assertRaises(PermissionError):
            ProformaEngine(self.branch).bill_done(p, self.cashier, reason='x')

    def test_from_the_proformas_page(self):
        p = self.issued()
        api = APIClient()
        api.force_authenticate(self.bm)
        sheet = api.get(f'/api/v1/jobs/proformas/{p.pk}/bill/').data
        self.assertEqual((sheet['amount'], sheet['needs_reason']), ('300.00', True))
        r = api.post(f'/api/v1/jobs/proformas/{p.pk}/bill/', {'reason': 'Pays Friday'}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertIn('billed to Kwabena Dwumfour: GHS 300.00', r.data['detail'])
        self.assertIn('sent to them on WhatsApp', r.data['detail'])

    def test_the_cashier_cannot(self):
        api = APIClient()
        api.force_authenticate(self.cashier)
        self.assertEqual(api.get(f'/api/v1/jobs/proformas/{self.issued().pk}/bill/').status_code, 403)
        self.assertEqual(api.post(f'/api/v1/jobs/{self.job().pk}/bill/', {'reason': 'x'}).status_code, 403)

    def test_a_job_from_the_job_file(self):
        job = self.job()
        api = APIClient()
        api.force_authenticate(self.bm)
        self.assertEqual(api.get(f'/api/v1/jobs/{job.pk}/bill/').data['amount'], '300.00')
        r = api.post(f'/api/v1/jobs/{job.pk}/bill/', {'reason': ''}, format='json')
        self.assertEqual(r.status_code, 400)
        r = api.post(f'/api/v1/jobs/{job.pk}/bill/', {'reason': 'Known company'}, format='json')
        self.assertEqual(r.status_code, 201, r.data)


class SendingTests(Base):
    """The invoice itself reaching the customer: chat, approved message, or SMS."""

    def setUp(self):
        super().setUp()
        self.sending.stop()
        pdf = patch('apps.finance.services.billing._pdf', return_value=b'%PDF')
        pdf.start()
        self.addCleanup(pdf.stop)

    def bill(self):
        with patch(SEND, return_value=(False, '')):
            invoice, _, _ = billing.bill_later(self.job(), self.bm, reason='x')
        return invoice

    @patch('apps.communications.services.whatsapp_outbound.send_text')
    @patch('apps.communications.services.whatsapp_outbound.window_open', return_value=True)
    def test_in_their_window_it_goes_with_the_pdf(self, _open, send_text):
        invoice = self.bill()
        self.assertEqual(billing.send_invoice(invoice), (True, 'chat'))
        self.assertEqual(send_text.call_args.kwargs['document'], b'%PDF')
        self.assertIn('due by', send_text.call_args.args[1])
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.SENT)

    @patch('apps.storefront.services.sms.send_sms', return_value=True)
    @patch('apps.communications.services.templates.approved', return_value=False)
    @patch('apps.communications.services.whatsapp_outbound.window_open', return_value=False)
    def test_window_shut_and_no_template_yet_goes_by_sms(self, _open, _approved, sms):
        self.assertEqual(billing.send_invoice(self.bill()), (True, 'sms'))
        self.assertEqual(sms.call_args.args[0], '0555000777')


class DueTests(Base):

    @patch('apps.communications.assistant.counter.shop_open', return_value=True)
    @patch('apps.finance.services.billing._remind_customer')
    def test_reminded_once_on_the_due_date_and_the_owner_told(self, remind, _open):
        invoice, _, _ = billing.bill_later(self.job(), self.bm, reason='x')
        Invoice.objects.filter(pk=invoice.pk).update(status=Invoice.SENT, due_date=timezone.localdate())
        self.told.reset_mock()
        self.assertEqual(billing.remind_due(), 1)
        remind.assert_called_once()
        self.assertIn('Due, not paid', self.told.call_args.args[1])
        self.assertEqual(billing.remind_due(), 0)                    # once

    @patch('apps.communications.assistant.counter.shop_open', return_value=True)
    @patch('apps.finance.services.billing._remind_customer')
    def test_not_before_the_due_date(self, remind, _open):
        invoice, _, _ = billing.bill_later(self.job(), self.bm, reason='x')
        Invoice.objects.filter(pk=invoice.pk).update(status=Invoice.SENT)
        self.assertEqual(billing.remind_due(), 0)
        remind.assert_not_called()


class JobFileTests(Base):

    def test_the_job_file_knows(self):
        job = self.job()
        api = APIClient()
        api.force_authenticate(self.bm)
        data = api.get(f'/api/v1/jobs/{job.pk}/file/').data
        self.assertEqual((data['bill'], data['may_bill']), (None, True))
        invoice, _, _ = billing.bill_later(job, self.bm, reason='x')
        data = api.get(f'/api/v1/jobs/{job.pk}/file/').data
        self.assertEqual(data['bill']['invoice_number'], invoice.invoice_number)
        api.force_authenticate(self.cashier)
        self.assertFalse(api.get(f'/api/v1/jobs/{job.pk}/file/').data['may_bill'])


class SendAgainTests(Base):

    def test_the_send_button_really_sends_a_bill(self):
        invoice, _, _ = billing.bill_later(self.job(), self.bm, reason='x')
        api = APIClient()
        api.force_authenticate(self.bm)
        self.sent.return_value = (True, 'sms')
        r = api.post(f'/api/v1/finance/invoices/{invoice.pk}/send/')
        self.assertEqual((r.status_code, r.data['detail']), (200, 'Invoice sent by SMS.'))
        self.sent.return_value = (False, '')
        self.assertEqual(api.post(f'/api/v1/finance/invoices/{invoice.pk}/send/').status_code, 502)
