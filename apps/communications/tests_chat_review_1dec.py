"""
Tuesday 1 December 2026, read with Khofi.

Mr. Al-Hassan's two receipts said "Hello there": a hyphen made his name not a
name. Mr. Abraham Darkwa's receipt came back "131026: Message undeliverable"
and nothing else happened. Celestine's files were opened and a walk-in job
made a minute later by the same person, and Octos still followed her up as
if nobody had.

Run: docker compose run --rm web python manage.py test apps.communications.tests_chat_review_1dec -t .
"""
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import TestCase
from django.utils import timezone

from apps.communications.models import Message
from apps.communications.services import names, settled, whatsapp_inbound
from apps.communications.tests import make_conversation, make_org, make_user
from apps.finance.services import receipt_sms
from apps.jobs.models import Job
from apps.spine import kinds
from apps.spine.models import Event
from apps.spine.recorder import record


class HyphenatedNamesTests(TestCase):

    def test_names_with_a_hyphen_or_apostrophe_are_names(self):
        self.assertEqual(names.first_name_from('Mr Al-Hassan Atakpo Sulemana'), 'Al-Hassan')
        self.assertEqual(names.first_name_from('ABDUL-KARIM Musah'), 'Abdul-Karim')
        self.assertEqual(names.first_name_from('nana-yaa'), 'Nana-Yaa')
        self.assertEqual(names.first_name_from("O'Neil"), "O'neil")

    def test_what_was_never_a_name_still_isnt(self):
        for text in ('The', 'A', 'Osekre01', "PEOPLE'S", 'Al--Hassan', '-Ama', 'Ama-', 'Aaaa', 'GOD',
                     'doedominic2010@gmail.com', 'Pingfenceenterprise', 'Kwame-Nkrumah-Mensah-Ampofo'):
            self.assertEqual(names.first_name_from(text), '', text)


class AWalkInRightAfterOpeningTests(TestCase):
    """Celestine: files opened 10:19 to 10:27, a walk-in job at 10:21, a follow-up at 11:00."""

    def setUp(self):
        self.branch = make_org()
        self.desk = make_user('desk@octos.test', self.branch)
        self.chat = make_conversation(self.branch, contact_phone='+233244002084')
        self.since = timezone.now() - timedelta(hours=1)
        self.opened = timezone.now() - timedelta(minutes=40)
        e, _ = record(kinds.FILE_OPENED, actor=Event.STAFF, conversation=self.chat, reason='opened a file')
        Event.objects.filter(pk=e.pk).update(occurred_at=self.opened, actor_user=self.desk)

    def walk_in(self, by, minutes_after):
        job = Job.objects.create(branch=self.branch, status='PENDING', intake_by=by)
        Job.objects.filter(pk=job.pk).update(created_at=self.opened + timedelta(minutes=minutes_after))
        return job

    def test_the_opener_making_a_walk_in_job_means_she_was_seen_to(self):
        job = self.walk_in(self.desk, 1)
        said = settled.team_dealt_with(self.chat, self.since)
        self.assertIn(job.job_number or 'job', said)
        self.assertIn('walk-in right after their files were opened', said)

    def test_someone_elses_walk_in_proves_nothing(self):
        other = make_user('other@octos.test', self.branch)
        self.walk_in(other, 1)
        self.assertEqual(settled.team_dealt_with(self.chat, self.since), '')

    def test_a_walk_in_long_after_proves_nothing(self):
        self.walk_in(self.desk, 40)
        self.assertEqual(settled.team_dealt_with(self.chat, self.since), '')

    def test_opening_alone_is_still_not_proof(self):
        self.assertEqual(settled.team_dealt_with(self.chat, self.since), '')


class AReceiptWhatsAppRefusedTests(TestCase):
    """Abraham: "131026: Message undeliverable", and he got nothing."""

    def setUp(self):
        make_org()
        self.chat = make_conversation(None, contact_phone='+233244004559')
        self.sent = Message.objects.create(
            conversation=self.chat, direction=Message.OUTBOUND, channel=Message.WHATSAPP,
            message_type=Message.IMAGE, kind='receipt', media_name='RCP-WLB-2026-06296.png',
            external_id='wamid.R1', body='Hello Abraham, here is your receipt…')
        self.receipt = SimpleNamespace(receipt_number='RCP-WLB-2026-06296', amount_paid=Decimal('32.00'),
                                       customer_phone='+233244004559', customer_name='Mr Abraham Darkwa',
                                       job=None, job_id=None)

    def failed(self):
        status = {'id': 'wamid.R1', 'status': 'failed', 'errors': [{'code': 131026, 'title': 'Message undeliverable'}]}
        with patch('apps.communications.tasks.receipt_by_sms.delay') as later, \
                self.captureOnCommitCallbacks(execute=True):
            whatsapp_inbound._apply_status(status)
        return later

    def test_a_failed_receipt_is_queued_for_sms(self):
        later = self.failed()
        later.assert_called_once_with(self.sent.pk)

    def lookup(self):
        chain = MagicMock()
        chain.return_value.filter.return_value.first.return_value = self.receipt
        return patch('apps.finance.models.Receipt.objects.select_related', chain)

    def test_it_goes_by_sms_once_and_the_team_sees_why(self):
        Message.objects.filter(pk=self.sent.pk).update(status=Message.FAILED, error='131026: Message undeliverable')
        with self.lookup(), patch('apps.storefront.services.sms.send_sms', return_value=True) as sms:
            self.assertTrue(receipt_sms.after_whatsapp_failed(self.sent.pk))
            self.assertFalse(receipt_sms.after_whatsapp_failed(self.sent.pk))      # once
        sms.assert_called_once()
        phone, text = sms.call_args.args[:2]
        self.assertEqual(phone, '+233244004559')
        self.assertIn('GHS 32.00', text)
        self.assertIn('RCP-WLB-2026-06296', text)
        note = self.chat.messages.get(is_internal_note=True)
        self.assertIn("couldn't deliver receipt RCP-WLB-2026-06296 (131026: Message undeliverable)", note.body)
        self.assertIn('It went by SMS instead.', note.body)

    def test_only_receipts_go_by_sms(self):
        Message.objects.filter(pk=self.sent.pk).update(status=Message.FAILED, kind='')
        with patch('apps.storefront.services.sms.send_sms') as sms:
            self.assertFalse(receipt_sms.after_whatsapp_failed(self.sent.pk))
        sms.assert_not_called()

    def test_when_the_sms_fails_too_the_team_is_told_to_print(self):
        Message.objects.filter(pk=self.sent.pk).update(status=Message.FAILED, error='131026: Message undeliverable')
        with self.lookup(), patch('apps.storefront.services.sms.send_sms', return_value=False):
            receipt_sms.after_whatsapp_failed(self.sent.pk)
        self.assertIn('print it for them', self.chat.messages.get(is_internal_note=True).body)
