"""
Octos speaking after a person looked (4 Dec 2026, read with Khofi).

From five days of chats:
- Followed up after the file was opened, five times: chat 564, Celestine,
  Afia, chat 703, and Fizzy, who answered "You already printed it for me
  boss." Now a file a person opened, or a chat a person looked at, is the
  team's: Octos never follows the customer up about it. 30 minutes on with
  nothing done, the person is nudged ("Needs you" plus a notification).
- "What would you like done with it?" at exactly 2 minutes with the chat
  open (Johnson, Jap, kKD'26): being in focus faded when the inbox's window
  was hidden. Looking at the chat after the message came now counts, and a
  file alone that a person looked at is theirs.
- Mr Adukor-Asola: his files opened at 12:15, his instructions at 12:26
  taken over by Octos. Once a person has a visit's files, Octos answers
  questions only (Khofi's choice).

Run: docker compose run --rm web python manage.py test apps.communications.tests_seen_4dec -t .
"""
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from apps.communications.assistant import brain
from apps.communications.models import AssistantRun, Conversation, Message
from apps.communications.services import opened
from apps.communications.services.quiet_remote import flag_quiet
from apps.communications.tests import make_conversation, make_org
from apps.communications.tests_assistant_brain import Model, says, text
from apps.communications.tests_octos_update import OPEN, Base
from apps.spine import kinds
from apps.spine.models import Event, Visit
from apps.spine.recorder import record


def staff(email='ama@farhat.test', first_name='Ama'):
    return get_user_model().objects.create_user(email=email, password='x', first_name=first_name)


class SeenSinceTests(TestCase):
    """The inbox's window hidden: what the person looked at still counts."""

    def setUp(self):
        self.chat = make_conversation(None, contact_phone='+233244990001')
        self.addCleanup(cache.delete, opened._focus_key(self.chat.pk))
        self.addCleanup(cache.delete, opened._seen_key(self.chat.pk))

    def test_looked_at_after_the_message_counts_once_focus_fades(self):
        message_at = timezone.now() - timedelta(seconds=10)
        opened.chat_opened(self.chat, staff())
        cache.delete(opened._focus_key(self.chat.pk))          # the window went behind the print software
        self.assertTrue(opened.seen_since(self.chat.pk, message_at))

    def test_looked_at_long_before_the_message_does_not(self):
        opened.chat_opened(self.chat, staff())
        cache.delete(opened._focus_key(self.chat.pk))
        self.assertFalse(opened.seen_since(self.chat.pk, timezone.now() + timedelta(minutes=1)))


class TheirsTests(Base):
    """What Octos does with a message once a person has looked."""

    def setUp(self):
        super().setUp()
        self.ama = staff()
        self.addCleanup(cache.delete, opened._focus_key(self.conv.pk))
        self.addCleanup(cache.delete, opened._seen_key(self.conv.pk))

    def opened_files(self, minutes_ago):
        record(kinds.FILE_OPENED, actor=Event.STAFF, actor_user=self.ama, conversation=self.conv,
               occurred_at=timezone.now() - timedelta(minutes=minutes_ago), key=f'file-opened:t{minutes_ago}')

    def aged(self, message, minutes):
        Message.objects.filter(pk=message.pk).update(created_at=timezone.now() - timedelta(minutes=minutes))
        message.refresh_from_db()
        return message

    def test_instructions_after_the_files_were_opened_are_theirs(self):
        # Mr Adukor-Asola, 3 Dec 2026.
        self.opened_files(13)
        model = Model(says(text("I'll print it on A4, one copy. Black and white or colour?")))
        with patch(OPEN, return_value=True):
            run = self.respond(model, self.customer('To be pasted on. My letter head and printed'))
        self.assertEqual(run.decision, AssistantRun.SKIPPED)
        self.assertEqual(run.reason, 'Ama opened their files: theirs, Octos answers questions only')
        self.assertFalse(model.calls)

    def test_questions_are_still_answered(self):
        self.opened_files(13)
        model = Model(says(text('Ama is on it, she will tell you the price shortly.')))
        with patch(OPEN, return_value=True):
            run = self.respond(model, self.customer('How much will it cost?'))
        self.assertTrue(model.calls)                                   # Octos read it and spoke
        self.assertNotIn('theirs', run.reason)

    def test_out_of_hours_octos_answers_as_before(self):
        self.opened_files(13)
        model = Model(says(text("Thanks, we'll print it when we open.")))
        with patch(OPEN, return_value=False):
            run = self.respond(model, self.customer('To be pasted on. My letter head and printed'))
        self.assertEqual(run.decision, AssistantRun.REPLIED)

    def test_a_chat_looked_at_and_left_holds_octos_for_the_wait(self):
        # Johnson, 3 Dec 2026: the window hidden, Octos asked at 2 minutes.
        files = self.aged(self.customer(file=True), 1)
        opened.chat_opened(self.conv, self.ama)
        cache.delete(opened._focus_key(self.conv.pk))
        model = Model(says(text('x')))
        with patch(OPEN, return_value=True), \
                patch('apps.communications.tasks.answer_whatsapp.apply_async') as again:
            self.assertIsNone(self.respond(model, files))
        self.assertFalse(model.calls)
        self.assertEqual(again.call_args.kwargs['countdown'], brain.READER_RETRY)

    def test_a_file_nobody_looked_at_still_gets_its_question(self):
        model = Model(says(text('Got your file 👍 What would you like done with it?')))
        with patch(OPEN, return_value=True):
            run = self.respond(model, self.aged(self.customer(file=True), 4))
        self.assertNotEqual(run.reason, 'a person looked at the chat after their file came: theirs')


class NudgeTests(TestCase):
    """30 minutes on with nothing done: the person who looked, never the customer."""

    def setUp(self):
        make_org('-SN')
        self.chat = make_conversation(None, contact_phone='+233244990002', contact_name='Fizzy')
        self.now = timezone.now()
        self.ama = staff()
        for target in ('apps.communications.assistant.counter.shop_open',):
            p = patch(target, return_value=True)
            p.start()
            self.addCleanup(p.stop)
        alerts = patch('apps.notifications.services.notify_many')
        alerts.start()
        self.addCleanup(alerts.stop)

    def sent_file(self, minutes_ago):
        record(kinds.MESSAGE_RECEIVED, actor=Event.CUSTOMER, conversation=self.chat,
               occurred_at=self.now - timedelta(minutes=minutes_ago), key=f'wa:sn-{minutes_ago}',
               payload={'has_file': True})
        return Visit.objects.get(conversation=self.chat, closed_at__isnull=True)

    def looked(self, kind, minutes_ago):
        record(kind, actor=Event.STAFF, actor_user=self.ama, conversation=self.chat,
               occurred_at=self.now - timedelta(minutes=minutes_ago), key=f'{kind}:sn-{minutes_ago}')

    @patch('apps.notifications.services.notify')
    @patch('apps.communications.assistant.brain.follow_up')
    def test_fizzy_is_never_followed_up_and_the_person_is_nudged(self, follow_up, notify):
        self.sent_file(40)
        self.looked(kinds.FILE_OPENED, 37)
        self.assertEqual(flag_quiet(self.now), 1)
        follow_up.assert_not_called()
        self.chat.refresh_from_db()
        self.assertEqual(self.chat.handled_by, Conversation.STAFF)
        self.assertIn('Ama opened their file at', self.chat.handoff_reason)
        self.assertEqual(notify.call_args.args[0], self.ama)
        self.assertFalse(self.chat.messages.filter(direction=Message.OUTBOUND, is_internal_note=False).exists())
        self.assertEqual(flag_quiet(self.now), 0)                      # once

    @patch('apps.notifications.services.notify')
    @patch('apps.communications.assistant.brain.follow_up')
    def test_a_chat_looked_at_counts_too(self, follow_up, _notify):
        self.sent_file(40)
        self.looked(kinds.CHAT_OPENED, 39)
        self.assertEqual(flag_quiet(self.now), 1)
        follow_up.assert_not_called()
        self.chat.refresh_from_db()
        self.assertIn('Ama had their chat open at', self.chat.handoff_reason)

    @patch('apps.communications.assistant.brain.follow_up', return_value=None)
    def test_nobody_looked_octos_follows_up_as_before(self, follow_up):
        Message.objects.create(conversation=self.chat, direction=Message.INBOUND, channel=Message.WHATSAPP,
                               message_type=Message.DOCUMENT, media_id='m-sn', media_name='letter.pdf')
        self.sent_file(40)
        flag_quiet(self.now)
        follow_up.assert_called_once()

    @patch('apps.notifications.services.notify')
    def test_done_means_no_nudge(self, notify):
        self.sent_file(40)
        self.looked(kinds.FILE_OPENED, 37)
        Message.objects.create(conversation=self.chat, direction=Message.OUTBOUND, channel=Message.WHATSAPP,
                               kind='receipt', body="Here's your receipt.")
        self.assertEqual(flag_quiet(self.now), 0)
        notify.assert_not_called()
