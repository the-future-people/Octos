"""
The owner hears at once when the AI account stops Octos (19 Dec 2026: the
credit ran out at 16:44 and the owner found out from the chats).
"""

from datetime import timedelta
from unittest.mock import patch

import anthropic

try:                       # the HTTP library anthropic is built on (httpx2 from anthropic 2)
    import httpx2 as http
except ImportError:        # pragma: no cover
    import httpx as http
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.communications.assistant import health
from apps.communications.models import AssistantRun, OwnerMessage

CREDIT_TEXT = ('Your credit balance is too low to access the Anthropic API. '
               'Please go to Plans & Billing to upgrade or purchase credits.')


def api_error(cls, status, message):
    request = http.Request('POST', 'https://api.anthropic.com/v1/messages')
    body = {'type': 'error', 'error': {'type': 'invalid_request_error', 'message': message}}
    return cls(message, response=http.Response(status, request=request), body=body)


def no_credit():
    return api_error(anthropic.BadRequestError, 400, CREDIT_TEXT)


class Client:
    """A model that fails or answers, as told."""
    def __init__(self, error=None):
        self.messages = self
        self.error = error

    def create(self, **kwargs):
        if self.error:
            raise self.error
        return 'answer'


@patch('apps.communications.services.owner_line.tell')
class HealthTests(TestCase):

    def tearDown(self):
        cache.clear()

    def call(self, error=None):
        try:
            return health.create(Client(error), model='m', max_tokens=1, messages=[])
        except Exception as exc:
            return exc

    def test_no_credit_tells_the_owner_once_and_the_error_still_reaches_the_caller(self, tell):
        result = self.call(no_credit())
        self.assertIsInstance(result, anthropic.BadRequestError)
        self.assertEqual(tell.call_count, 1)
        kind, body = tell.call_args.args
        self.assertEqual(kind, OwnerMessage.URGENT)
        self.assertIn('credit has run out', body)
        self.assertIn('Plans & Billing', body)
        self.call(no_credit())
        self.call(no_credit())
        self.assertEqual(tell.call_count, 1)

    def test_still_down_three_hours_later_is_told_again(self, tell):
        self.call(no_credit())
        cache.delete(health.TOLD)         # what three hours do
        self.call(no_credit())
        self.assertEqual(tell.call_count, 2)

    def test_a_key_anthropic_refuses_is_told_with_where_to_fix_it(self, tell):
        self.call(api_error(anthropic.AuthenticationError, 401, 'invalid x-api-key'))
        body = tell.call_args.args[1]
        self.assertIn('refused the API key (401)', body)
        self.assertIn('ANTHROPIC_API_KEY', body)

    def test_an_ordinary_failure_tells_no_one(self, tell):
        self.call(api_error(anthropic.BadRequestError, 400, 'messages: text content blocks must be non-empty'))
        self.call(RuntimeError('API down'))
        tell.assert_not_called()
        self.assertIsNone(cache.get(health.DOWN))

    def test_the_first_call_that_works_says_octos_is_back_once(self, tell):
        self.assertEqual(self.call(), 'answer')
        tell.assert_not_called()                  # never down: nothing to say
        self.call(no_credit())
        self.assertEqual(self.call(), 'answer')
        self.assertEqual(self.call(), 'answer')
        self.assertEqual(tell.call_count, 2)
        kind, body = tell.call_args.args
        self.assertEqual(kind, OwnerMessage.URGENT)       # so the owner's line sees it as the latest alert
        self.assertIn('answering customers again', body)
        self.assertNotIn('chat', body)            # no customer missed an answer
        self.call(no_credit())                    # down again later: told again
        self.assertEqual(tell.call_count, 3)

    def test_the_back_message_counts_the_chats_that_got_the_holding_reply(self, tell):
        from apps.communications.tests import make_conversation
        self.call(no_credit())
        cache.set(health.DOWN, (timezone.now() - timedelta(minutes=95)).isoformat(), timeout=600)
        for n in range(2):              # made-up numbers
            conversation = make_conversation(None, contact_phone=f'+23324400010{n}')
            AssistantRun.objects.create(conversation=conversation, mode='live', decision=AssistantRun.FAILED)
            AssistantRun.objects.create(conversation=conversation, mode='live', decision=AssistantRun.FAILED)
        self.call()
        body = tell.call_args.args[1]
        self.assertIn('down for 1 h 35 min', body)
        self.assertIn('2 chats got the holding reply', body)


class OwnersLineSeesTheRecoveryTests(TestCase):
    """20 Dec 2026: Octos said it was back, then told the owner the credit had run out."""

    def tearDown(self):
        cache.clear()

    @override_settings(OCTOS_OWNER_PHONE='0244000111')     # made up
    def test_the_back_message_is_the_latest_alert_octos_keeps_in_mind(self):
        from apps.communications.assistant import boss
        from apps.communications.services import owner_line

        with patch.object(owner_line, '_queue'):          # stored, not sent
            try:
                health.create(Client(no_credit()), model='m', max_tokens=1, messages=[])
            except anthropic.BadRequestError:
                pass
            health.create(Client(), model='m', max_tokens=1, messages=[])
        alerts = boss._recent_alerts(timezone.now() + timedelta(minutes=1))
        self.assertGreaterEqual(len(alerts), 2, alerts)
        self.assertIn('answering customers again', alerts[0])
        self.assertIn('credit has run out', alerts[1])
