"""
Latency, 7 Dec 2026: measuring it, and the first three fixes.

- Every API request timed with its queries; slow ones logged; totals per kind
  of request kept a day at a time (core/timing.py, `manage.py timings`).
- The inbox list looked up each chat's newest job and its lines one chat at
  a time: about 80 queries per load. Now the same handful for any page.
- An open chat refreshed every 20 seconds loaded every message and every
  Octos run it ever had. Now only what it shows.
- One message arriving announced the chat to every screen once per save.
  Now once per change.
"""
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from apps.communications.models import Conversation, Message
from apps.communications.tests import make_conversation, make_org, make_user
from apps.core import timing


class ShapeTests(TestCase):

    def test_one_kind_of_request(self):
        self.assertEqual(timing.shape('/api/v1/jobs/5286/file/'), '/api/v1/jobs/<id>/file/')
        self.assertEqual(timing.shape('/api/v1/communications/12'), '/api/v1/communications/<id>')


class MiddlewareTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.branch = make_org('-TM')
        cls.user = make_user('tm@test.local', cls.branch)

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.user)

    @patch('apps.core.timing.add')
    def test_every_api_request_is_timed_with_its_queries(self, add):
        self.api.get('/api/v1/communications/')
        path, ms, queries, db_ms = add.call_args.args[:4]
        self.assertEqual(path, 'GET /api/v1/communications/')
        self.assertGreater(queries, 0)

    @patch('apps.core.timing.add')
    def test_a_slow_request_is_logged(self, _add):
        with self.settings(SLOW_REQUEST_MS=0), self.assertLogs('octos.timing', 'WARNING') as logs:
            self.api.get('/api/v1/communications/')
        self.assertIn('slow GET /api/v1/communications/', logs.output[0])


class InboxListTests(TestCase):
    """The same few queries for a page of chats, however many have jobs."""

    @classmethod
    def setUpTestData(cls):
        from apps.jobs.models import Job, JobLineItem, Service
        cls.branch = make_org('-IL')
        cls.user = make_user('il@test.local', cls.branch)
        cls.services = [Service.objects.create(name=f'Service {i}', code=f'IL-S{i}', category='PRINT')
                        for i in range(5)]
        for i in range(12):
            chat = make_conversation(cls.branch, contact_phone=f'+2332449{i:05d}', contact_name=f'Chat {i}')
            for j in range(2):
                job = Job.objects.create(branch=cls.branch, status='PENDING', title=f'Job {i}.{j}',
                                         job_number=f'FP-IL-2026-{i:03d}{j}')
                chat.jobs.add(job)
                for k in range(4 if j else 1):
                    JobLineItem.objects.create(job=job, service=cls.services[k], quantity=1, pages=1,
                                               unit_price=Decimal('1'), line_total=Decimal('1'), position=k)

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.user)

    def test_the_chip_is_the_newest_job_as_before(self):
        from apps.communications.api.serializers import _latest_job
        rows = self.api.get('/api/v1/communications/').data['results']
        chat = Conversation.objects.get(pk=rows[0]['id'])
        job = _latest_job(chat)
        self.assertEqual(rows[0]['job'], {'id': job.pk, 'ref': job.job_number.rsplit('-', 1)[-1].lstrip('0'),
                                          'what': job.line_item_summary})
        self.assertEqual(rows[0]['job']['what'], 'Service 0, Service 1, Service 2 +1 more')

    def test_queries_do_not_grow_with_the_chats(self):
        with CaptureQueriesContext(connection) as twelve:
            self.api.get('/api/v1/communications/')
        Conversation.objects.filter(contact_name__in=[f'Chat {i}' for i in range(6)]).delete()
        with CaptureQueriesContext(connection) as six:
            self.api.get('/api/v1/communications/')
        self.assertEqual(len(twelve), len(six))
        self.assertLess(len(twelve), 15)


class OpenChatTests(TestCase):
    """An open chat refreshed reads what it shows, not the whole history."""

    @classmethod
    def setUpTestData(cls):
        cls.branch = make_org('-OC')
        cls.user = make_user('oc@test.local', cls.branch)
        cls.chat = make_conversation(cls.branch)
        for i in range(60):
            Message.objects.create(conversation=cls.chat, direction=Message.INBOUND if i % 2 else Message.OUTBOUND,
                                   channel=Message.WHATSAPP, body=f'message {i}',
                                   sent_by=cls.user if i % 4 == 0 else None)

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.user)

    def test_whole_chat_on_open(self):
        data = self.api.get(f'/api/v1/communications/{self.chat.pk}/').data
        self.assertEqual(len(data['messages']), 60)
        self.assertEqual(data['messages'][0]['body'], 'message 0')

    def test_after_brings_the_new_and_the_last_fifteen(self):
        ids = list(self.chat.messages.order_by('id').values_list('id', flat=True))
        data = self.api.get(f'/api/v1/communications/{self.chat.pk}/', {'after': ids[-1]}).data
        self.assertEqual([m['id'] for m in data['messages']], ids[-15:])

    def test_senders_are_not_looked_up_one_by_one(self):
        self.api.get(f'/api/v1/communications/{self.chat.pk}/')   # the first open is recorded once
        with CaptureQueriesContext(connection) as sixty:
            self.api.get(f'/api/v1/communications/{self.chat.pk}/')
        Message.objects.filter(conversation=self.chat, body__in=[f'message {i}' for i in range(30)]).delete()
        with CaptureQueriesContext(connection) as thirty:
            self.api.get(f'/api/v1/communications/{self.chat.pk}/')
        self.assertEqual(len(sixty), len(thirty))


class AnnounceOnceTests(TransactionTestCase):
    """One change, one announcement; an undone change announces nothing."""

    def setUp(self):
        self.branch = make_org('-AO')
        self.chat = make_conversation(self.branch)

    @patch('apps.core.broadcast.broadcast_invalidation')
    def test_a_message_and_its_chat_saved_together_announce_once(self, told):
        with transaction.atomic():
            Message.objects.create(conversation=self.chat, direction=Message.INBOUND,
                                   channel=Message.WHATSAPP, body='Hello')
            self.chat.last_message_preview = 'Hello'
            self.chat.save(update_fields=['last_message_preview'])
        self.assertEqual(told.call_count, 1)

    @patch('apps.core.broadcast.broadcast_invalidation')
    def test_an_undone_save_does_not_stop_the_next(self, told):
        try:
            with transaction.atomic():
                Message.objects.create(conversation=self.chat, direction=Message.INBOUND,
                                       channel=Message.WHATSAPP, body='lost')
                raise RuntimeError
        except RuntimeError:
            pass
        self.assertEqual(told.call_count, 0)
        Message.objects.create(conversation=self.chat, direction=Message.INBOUND,
                               channel=Message.WHATSAPP, body='Hello again')
        self.assertGreaterEqual(told.call_count, 1)                    # heard, not stuck


class CommandTests(TestCase):

    def test_it_reads_a_day(self):
        from apps.communications.models import AssistantRun
        branch = make_org('-CT')
        chat = make_conversation(branch)
        said = Message.objects.create(conversation=chat, direction=Message.INBOUND,
                                      channel=Message.WHATSAPP, body='How much is A4 colour?')
        AssistantRun.objects.create(conversation=chat, trigger=said, mode='live', decision=AssistantRun.REPLIED,
                                    reply='GHS 3 a page.', duration_ms=6400)
        out = StringIO()
        with patch('apps.core.timing.read', return_value=([{
                'path': 'GET /api/v1/communications/', 'calls': 40, 'total_s': 12.0, 'avg_ms': 300,
                'max_ms': 2100, 'avg_queries': 9.0, 'avg_db_ms': 40, 'slow': 2}], {'conversations': 120})):
            call_command('timings', stdout=out)
        text = out.getvalue()
        self.assertIn('GET /api/v1/communications/', text)
        self.assertIn('conversations', text)
        self.assertIn("Octos's answers", text)
        self.assertIn('1 replies', text)
