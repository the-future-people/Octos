"""
A walk-in's receipt on WhatsApp (8 Dec 2026, Khofi: "if it came through the
WhatsApp fine, but if not, say a photocopy, the cashier enters the number and
it still goes; if we have the number, use their name").

- A number typed at the till for a walk-in: a customer we know is named on
  the receipt and linked to the job; a new number goes as a walk-in, with no
  "Walk-in Customer" record made (the old attempt never saved anyway).
- A receipt with no number can be given one on the receipt screen.
- The customers app's own credit approval is the belt manager's too.
"""
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from apps.customers.models import CustomerProfile
from apps.finance.models import CreditAccount, Receipt
from apps.jobs.models import Job
from apps.jobs.tests import JobsFixtureMixin

QUEUE = 'apps.finance.tasks.send_receipt_whatsapp.delay'


class Base(JobsFixtureMixin, TestCase):

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.ama = CustomerProfile.objects.create(
            phone='+233244123456', customer_type=CustomerProfile.INDIVIDUAL, first_name='Ama', last_name='Owusu',
            tier=CustomerProfile.REGULAR, visit_count=0, total_spend=Decimal('0'), confidence_score=0,
            is_priority=False, is_walkin=False, affiliation_active=True)

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.cashier)

    def photocopy(self):
        return Job.objects.create(branch=self.branch, job_type=Job.INSTANT, title='Photocopy',
                                  status=Job.PENDING_PAYMENT, estimated_cost=Decimal('5.00'), intake_by=self.attendant)

    def pay(self, job, phone, send=True):
        with patch(QUEUE) as queued, self.captureOnCommitCallbacks(execute=True):
            r = self.api.post(f'/api/v1/jobs/{job.pk}/cashier/confirm/', {
                'payment_method': 'CASH', 'cash_tendered': '5.00', 'deposit_percentage': 100,
                'customer_phone': phone, 'send_whatsapp': send}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        return r.data, queued


class AtTheTillTests(Base):

    def test_a_number_we_know_is_named_and_linked(self):
        job = self.photocopy()
        data, queued = self.pay(job, '0244123456')
        receipt = Receipt.objects.get(job=job)
        job.refresh_from_db()
        self.assertEqual((receipt.customer_name, job.customer), ('Ama Owusu', self.ama))
        self.assertEqual((data['receipt_name'], data['whatsapp']['queued']), ('Ama Owusu', True))
        queued.assert_called_once_with(receipt.pk)

    def test_a_new_number_goes_as_a_walk_in(self):
        job = self.photocopy()
        before = CustomerProfile.objects.count()
        data, queued = self.pay(job, '0201234567')
        receipt = Receipt.objects.get(job=job)
        self.assertEqual((receipt.customer_name, receipt.customer_phone), ('Walk-in Customer', '0201234567'))
        self.assertEqual(CustomerProfile.objects.count(), before)
        self.assertEqual(data['receipt_phone'], '0201234567')
        queued.assert_called_once()


class OnTheReceiptScreenTests(Base):

    def test_a_receipt_with_no_number_can_be_given_one(self):
        job = self.photocopy()
        data, _ = self.pay(job, '', send=False)
        self.assertEqual(data['receipt_phone'], '')
        url = f"/api/v1/finance/receipts/{data['receipt_id']}/send-whatsapp/"
        self.assertEqual(self.api.post(url).status_code, 400)                       # no number: as before
        with patch(QUEUE) as queued, self.captureOnCommitCallbacks(execute=True):
            r = self.api.post(url, {'phone': '024 412 3456'}, format='json')
        self.assertEqual(r.status_code, 202, r.data)
        receipt = Receipt.objects.get(pk=data['receipt_id'])
        job.refresh_from_db()
        self.assertEqual((receipt.customer_name, job.customer), ('Ama Owusu', self.ama))
        queued.assert_called_once()

    def test_a_number_that_isnt_one(self):
        job = self.photocopy()
        data, _ = self.pay(job, '', send=False)
        r = self.api.post(f"/api/v1/finance/receipts/{data['receipt_id']}/send-whatsapp/", {'phone': '12'},
                          format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn("doesn't look right", r.data['detail'])


class CreditApprovalTests(Base):

    def test_the_second_door_is_shut_too(self):
        account = CreditAccount.objects.create(customer=self.ama, branch=self.branch, credit_limit=Decimal('2000'),
                                               status=CreditAccount.Status.PENDING, nominated_by=self.bm)
        api = APIClient()
        api.force_authenticate(self.bm)
        self.assertEqual(api.post(f'/api/v1/customers/credit/{account.pk}/approve/').status_code, 403)
        account.refresh_from_db()
        self.assertEqual(account.status, CreditAccount.Status.PENDING)
