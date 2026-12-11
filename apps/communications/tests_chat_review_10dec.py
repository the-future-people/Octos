"""
The week's chats, read together on 10 Dec 2026 (7–10 Dec).

  Naj Couture   their business's automatic reply got "Good to hear from you
                again, Ms. Sackey… what can we help you with?"
  Esther        pasted a CV for Nancy and was greeted "Hi Nancy"
  late thanks   10:25pm and 10:30pm thank-yous (tests_chat_review_24nov.py)
"""
from django.test import SimpleTestCase, TestCase, override_settings

from apps.communications.assistant import brain, prompt
from apps.communications.tests import make_conversation
from apps.communications.tests_week_review import inbound


class AwayMessageTests(SimpleTestCase):

    def test_a_business_auto_reply_is_recognised(self):
        for words in (
            'Thank you for contacting Naj Couture Ltd! Please let us know how we can help you.',
            'Hello 👋 Thank you for reaching out to Cromer Serviced Apartments. Please leave your name, '
            'preferred date, and service required, and we’ll get back to you shortly.',
            'This is an automated reply. Our office hours are 8am to 5pm.',
            'We are currently away. We will respond to you as soon as possible.',
        ):
            with self.subTest(words=words[:30]):
                self.assertTrue(brain.away_message(words))

    def test_a_customer_writing_is_not(self):
        for words in ('Thank you', 'Thanks for the quick service 🙏', 'Please print 3 copies',
                      'I will come tomorrow', "I'll get back to you on the colour", 'Is it ready?',
                      'Are you there up to what time ?'):
            with self.subTest(words=words):
                self.assertFalse(brain.away_message(words))


@override_settings(ANTHROPIC_API_KEY='test-key')
class AwayMessageSilenceTests(TestCase):

    def test_octos_says_nothing_to_one(self):
        chat = make_conversation(None, contact_phone='+233244000146', contact_name='Naj Couture Ltd')
        message = inbound(chat, 'Thank you for contacting Naj Couture Ltd! Please let us know how we can help you.')
        self.assertEqual(brain._silence(chat, message, message.created_at),
                         "their business's automatic reply: nothing to answer")


class NameFromADocumentTests(SimpleTestCase):

    def test_octos_never_takes_a_name_from_what_they_send(self):
        self.assertIn('never from something they send (a CV, a letter, a form, an application)', prompt.RULES)


# ── Beside a person (GPS, Eunice, Fiifi) ────────────────────────────────

from datetime import timedelta
from unittest.mock import patch

from django.utils import timezone

from apps.communications.assistant import brain as _brain
from apps.communications.models import AssistantRun, Conversation, Message
from apps.communications.services import handover
from apps.communications.tests import make_org, make_user
from apps.communications.tests_assistant_brain import Model, says, text
from apps.communications.tests_chat_review_30nov import customer_wrote


def staff_wrote(conv, user, ago, body):
    msg = Message.objects.create(conversation=conv, direction=Message.OUTBOUND, channel=Message.WHATSAPP,
                                 body=body, sent_by=user)
    Message.objects.filter(pk=msg.pk).update(created_at=timezone.now() - ago)
    return msg


@override_settings(ANTHROPIC_API_KEY='test-key', OCTOS_ASSISTANT_MODE='live')
class BesideAPersonTests(TestCase):
    """GPS waited 41 minutes for opening hours; Eunice's "Is it ready?" was never answered."""

    def setUp(self):
        self.branch = make_org('-BP')
        self.branch.is_trading = True
        self.branch.save()
        self.staff = make_user('kingsford@demo.local', self.branch)
        self.staff.first_name = 'Kingsford'
        self.staff.save()
        self.conv = make_conversation(None, contact_phone='+233244000927', contact_name='GPS')
        staff_wrote(self.conv, self.staff, timedelta(minutes=20), 'Untitled-293.jpg')
        handover.take_over(self.conv, self.staff)
        self.conv.refresh_from_db()
        for name in ('apps.notifications.services.notify_many',
                     'apps.communications.services.whatsapp_client.show_typing',
                     'apps.communications.assistant.brain._natural_pause',
                     'apps.communications.assistant.brain._being_read'):
            p = patch(name, return_value=False) if name.endswith('_being_read') else patch(name)
            p.start()
            self.addCleanup(p.stop)
        self.open = patch('apps.communications.assistant.counter.shop_open', return_value=True)
        self.open.start()
        self.addCleanup(self.open.stop)
        def send_text(conversation, body, **kwargs):
            return Message.objects.create(conversation=conversation, direction=Message.OUTBOUND,
                                          channel=Message.WHATSAPP, body=body)
        self.sent = patch('apps.communications.services.whatsapp_outbound.send_text', side_effect=send_text)
        self.send = self.sent.start()
        self.addCleanup(self.sent.stop)

    def respond(self, message, model=None):
        model = model or Model(says(text("We're open until 7:30pm today at Westland.")))
        with patch('anthropic.Anthropic', return_value=model):
            return _brain.respond(self.conv.pk, message.pk), model

    def test_a_question_waits_three_minutes_for_the_team(self):
        asked = customer_wrote(self.conv, timedelta(seconds=10), 'Are you there up to what time ?')
        with patch('apps.communications.tasks.answer_whatsapp.apply_async') as later, \
                self.captureOnCommitCallbacks(execute=True):
            run, model = self.respond(asked)
        self.assertEqual(run.reason, _brain.QUESTION_HELD)
        self.assertEqual(model.calls, [])
        self.assertGreaterEqual(later.call_args.kwargs['countdown'], 160)

    def test_then_octos_answers_only_that_and_the_chat_stays_theirs(self):
        asked = customer_wrote(self.conv, timedelta(minutes=4), 'Are you there up to what time ?')
        run, model = self.respond(asked)
        self.assertEqual(run.decision, AssistantRun.REPLIED)
        self.send.assert_called_once()
        self.assertIn('Kingsford from the team is handling this chat', str(model.calls[0]['system']))
        self.conv.refresh_from_db()
        self.assertEqual(self.conv.handled_by, Conversation.STAFF)

    def test_is_it_ready_counts_as_a_question(self):
        asked = customer_wrote(self.conv, timedelta(minutes=4), 'Is it ready?')
        run, _ = self.respond(asked)
        self.assertEqual(run.decision, AssistantRun.REPLIED)

    def test_a_teammate_answering_in_time_keeps_octos_out(self):
        asked = customer_wrote(self.conv, timedelta(minutes=4), 'How much will it be please')
        staff_wrote(self.conv, self.staff, timedelta(minutes=3), '5 cedis')
        run, model = self.respond(asked)
        self.assertEqual(run.decision, AssistantRun.SKIPPED)
        self.assertEqual(model.calls, [])

    def test_words_that_are_not_a_question_stay_theirs(self):
        said = customer_wrote(self.conv, timedelta(minutes=5), 'He will come for it now')
        run, model = self.respond(said)
        self.assertEqual(run.reason, 'a person has taken over this conversation')
        self.assertEqual(model.calls, [])

    def test_closed_and_quiet_for_an_hour_octos_takes_the_chat_back(self):
        # Eunice, 6:29am: the chat had been a teammate's since the day before.
        Message.objects.filter(conversation=self.conv, sent_by=self.staff).update(
            created_at=timezone.now() - timedelta(hours=14))
        Conversation.objects.filter(pk=self.conv.pk).update(handled_since=timezone.now() - timedelta(hours=14))
        asked = customer_wrote(self.conv, timedelta(seconds=20), 'Hello, do you print any size other than A4 like A3?')
        with patch('apps.communications.assistant.counter.shop_open', return_value=False):
            run, model = self.respond(asked, Model(says(text("Yes, we do 😊 What would you like printed?"))))
        self.assertEqual(run.decision, AssistantRun.REPLIED)
        self.conv.refresh_from_db()
        self.assertEqual(self.conv.handled_by, Conversation.OCTOS)
        self.assertTrue(self.conv.messages.filter(is_internal_note=True,
                                                  body__startswith='Octos took the conversation back: the shop is closed').exists())

    def test_closed_but_a_teammate_took_it_just_now_stays_theirs(self):
        Message.objects.filter(conversation=self.conv, sent_by=self.staff).update(
            created_at=timezone.now() - timedelta(hours=14))
        asked = customer_wrote(self.conv, timedelta(seconds=20), 'Hello?')
        with patch('apps.communications.assistant.counter.shop_open', return_value=False):
            run, _ = self.respond(asked)
        self.assertEqual(run.reason, 'a person has taken over this conversation')

    def test_closed_but_a_teammate_wrote_just_now_stays_theirs(self):
        # Fiifi, 9:33pm: a teammate was working his order after closing.
        staff_wrote(self.conv, self.staff, timedelta(minutes=10), 'The files are ready and punched.')
        asked = customer_wrote(self.conv, timedelta(seconds=20), 'Thank you, what time tomorrow?')
        with patch('apps.communications.assistant.counter.shop_open', return_value=False):
            run, model = self.respond(asked)
        self.assertEqual(run.reason, 'a person has taken over this conversation')
        self.assertEqual(model.calls, [])
