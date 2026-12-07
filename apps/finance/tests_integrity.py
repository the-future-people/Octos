"""
The day's checks on the owner's line (7 Dec 2026, from the security review).

Each section is one way money can go missing, named by person, shown only
when there is something: cancellations before payment, files opened with
nothing made of them, drawers off, petty cash, wallet credit, price cuts and
price-list changes, customers' numbers changed, files deleted, MoMo with no
or a reused reference. And the customer now hears when change goes into
their wallet.
"""
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.communications.models import Conversation, Message, OwnerMessage
from apps.customers.models import CustomerEditLog, CustomerProfile
from apps.finance.models import CashierFloat, DailySalesSheet, Receipt
from apps.finance.services import integrity
from apps.jobs.models import Job, JobStatusLog, PricingRule
from apps.jobs.tests import JobsFixtureMixin
from apps.spine import kinds
from apps.spine.models import Event
from apps.spine.recorder import record


class Base(JobsFixtureMixin, TestCase):

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.sheet, _ = DailySalesSheet.objects.get_or_create(branch=cls.branch, date=timezone.localdate(),
                                                             defaults={'opened_by': cls.bm})
        cls.ama = CustomerProfile.objects.create(
            phone='0555000321', customer_type=CustomerProfile.INDIVIDUAL, first_name='Ama', last_name='Owusu',
            tier=CustomerProfile.REGULAR, visit_count=0, total_spend=Decimal('0'), confidence_score=0,
            is_priority=False, is_walkin=False, affiliation_active=True)

    def job(self, **extra):
        fields = dict(branch=self.branch, job_type=Job.INSTANT, title='Flyers', status=Job.PENDING_PAYMENT,
                      estimated_cost=Decimal('45.00'), intake_by=self.attendant)
        fields.update(extra)
        return Job.objects.create(**fields)

    def cancel(self, job, by):
        JobStatusLog.objects.create(job=job, from_status=job.status, to_status=Job.CANCELLED, actor=by,
                                    transitioned_at=timezone.now(), notes='Customer changed their mind')
        Job.objects.filter(pk=job.pk).update(status=Job.CANCELLED)

    def receipt(self, n, ref, method='MOMO'):
        return Receipt.objects.create(job=self.job(), daily_sheet=self.sheet, receipt_number=f'RCP-IN-{n}',
                                      sequence=n, payment_method=method, amount_paid=Decimal('45'),
                                      momo_reference=ref, pos_approval_code='', customer_name='Walk-in',
                                      customer_phone='', company_name='', cashier=self.cashier)


class GatherTests(Base):

    def test_a_quiet_day_says_so(self):
        found = integrity.gather()
        self.assertEqual(list(found), ['day'])
        self.assertIn('Nothing stood out today ✅', integrity.words(found))

    def test_cancelled_before_payment_names_who_took_and_who_cancelled(self):
        self.cancel(self.job(), self.attendant)
        self.cancel(self.job(intake_by=self.cashier), self.attendant)
        self.cancel(self.job(amount_paid=Decimal('45'), payment_state='SETTLED'), self.bm)   # a refund: elsewhere
        rows = integrity.gather()['cancelled']
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0]['own'])
        self.assertEqual((rows[1]['taken_by'], rows[1]['cancelled_by']), (self.cashier.first_name,
                                                                          self.attendant.first_name))
        text = integrity.words(integrity.gather())
        self.assertIn('*Cancelled before payment* (2)', text)
        self.assertIn('own job', text)

    def test_files_opened_and_nothing_made(self):
        chat = Conversation.objects.create(channel=Conversation.WHATSAPP, contact_phone='+233555000321')
        for i in range(2):
            record(kinds.OCTOS_FLAGGED_QUIET, actor=Event.OCTOS, conversation=chat, key=f'quiet-in-{i}',
                   payload={'looked': self.attendant.pk})
        self.assertEqual(integrity.gather()['opened_no_job'], [{'person': self.attendant.first_name, 'chats': 2}])

    def test_a_drawer_off_and_petty_cash(self):
        CashierFloat.objects.create(daily_sheet=self.sheet, cashier=self.cashier, opening_float=Decimal('200'),
                                    closing_cash=Decimal('180'), variance=Decimal('-20'))
        row = integrity.gather()['drawers'][0]
        self.assertEqual((row['short'], row['off_by']), (True, 'GHS -20.00'))
        self.assertIn('short GHS 20.00 (no note)', integrity.words(integrity.gather()))

    def test_a_customers_number_changed(self):
        CustomerEditLog.objects.create(customer=self.ama, changed_by=self.attendant, field_name='phone',
                                       old_value='0555000321', new_value='0244999888')
        CustomerEditLog.objects.create(customer=self.ama, changed_by=self.attendant, field_name='phone',
                                       old_value='', new_value='0244999888')               # first number: fine
        rows = integrity.gather()['numbers_changed']
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]['was'], rows[0]['now']), ('0321', '9888'))

    def test_files_deleted_by_person(self):
        chat = Conversation.objects.create(channel=Conversation.WHATSAPP, contact_phone='+233555000321')
        Message.objects.create(conversation=chat, direction=Message.INBOUND, channel=Message.WHATSAPP,
                               file_deleted_at=timezone.now(), file_deleted_by=self.attendant,
                               file_delete_reason='The customer asked')
        self.assertEqual(integrity.gather()['files_deleted'][0]['files'], 1)

    def test_momo_with_no_reference_or_one_used_before(self):
        self.receipt(1, '')
        self.receipt(2, 'MP2612070001')
        self.receipt(3, 'MP2612070001')
        self.receipt(4, 'MP2612070002')
        self.receipt(5, '', method='CASH')
        rows = integrity.gather()['momo']
        self.assertEqual(rows[0], {'problem': 'no reference', 'count': 1})
        self.assertEqual((rows[1]['reference'], rows[1]['count']), ('MP2612070001', 2))
        self.assertEqual(len(rows), 2)

    def test_price_list_changes_are_recorded_with_who(self):
        rule = PricingRule.objects.create(service=self.service, branch=self.branch, base_price=Decimal('10.00'),
                                          color_multiplier=Decimal('1.00'), is_active=True)
        api = APIClient()
        api.force_authenticate(self.bm)
        self.assertEqual(api.patch(f'/api/v1/jobs/pricing/{rule.pk}/', {'base_price': '6.00'},
                                   format='json').status_code, 200)
        row = integrity.gather()['price_list'][0]
        self.assertEqual((row['by'], row['was'], row['now']), (self.bm.first_name, 'GHS 10.00', 'GHS 6.00'))


class WalletTests(Base):

    @patch('apps.storefront.services.sms.send_sms', return_value=True)
    def test_change_kept_in_a_wallet_is_told_to_the_customer_and_listed(self, sms):
        from apps.jobs.services.cashier_service import _apply_wallet_credit
        job = self.job(customer=self.ama, intake_by=self.cashier)
        with self.captureOnCommitCallbacks(execute=True):
            _apply_wallet_credit(job, Decimal('15.00'), True, self.cashier)
        self.assertEqual(sms.call_args.args[0], '0555000321')
        self.assertIn('GHS 15.00 of your change was kept in your Farhat wallet', sms.call_args.args[1])
        row = integrity.gather()['wallet'][0]
        self.assertEqual((row['by'], row['added'], row['amount']), (self.cashier.first_name, True, 'GHS 15.00'))


@override_settings(OCTOS_OWNER_PHONE='+233244000999')
class SendTests(Base):

    def test_once_a_day_on_his_line(self):
        self.cancel(self.job(), self.attendant)
        with patch('apps.communications.services.owner_line.window_open', return_value=False):
            first = integrity.send()
            again = integrity.send()
        self.assertIsNotNone(first)
        self.assertIsNone(again)
        self.assertIn("The day's checks", OwnerMessage.objects.get(pk=first.pk).body)

    def test_he_can_ask_for_it(self):
        from apps.communications.assistant import boss
        self.cancel(self.job(), self.attendant)
        got = boss._run_tool('day_checks', {}, [])
        self.assertEqual(len(got['cancelled']), 1)
        self.assertIn('error', boss._run_tool('day_checks', {'date': 'yesterday'}, []))
