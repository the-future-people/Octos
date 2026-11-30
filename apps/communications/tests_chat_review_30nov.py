"""
Friday 27 to Monday 30 November 2026, read with Khofi.

Biggest waited at a shop that should have opened, for a print Octos had
timed for 8:05am though nobody had set it up, and was told "We're open
now". Christopher's files made Octos fail twice; its own holding line
looked like an answer, so nobody was reminded. Reminders and take-backs
ran at night, and Octos undid a delivery a teammate had offered. Kelvin was
asked about a voice note a person had heard; Biggest's got no word at all.

Run: docker compose run --rm web python manage.py test apps.communications.tests_chat_review_30nov -t .
"""
from datetime import datetime, time as clock, timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.communications.assistant import brain, prompt
from apps.communications.models import AssistantRun, Conversation, Message
from apps.communications.services import handover
from apps.communications.tests import make_conversation, make_org
from apps.communications.tests_assistant_brain import Model, says, text, tool
from apps.organization.services import shop_state
from apps.spine import kinds
from apps.spine.models import Event
from apps.spine.recorder import record

def customer_wrote(conv, ago, body):
    msg = Message.objects.create(conversation=conv, direction=Message.INBOUND, channel=Message.WHATSAPP, body=body)
    Message.objects.filter(pk=msg.pk).update(created_at=timezone.now() - ago)
    return msg


def handed_over(conv, minutes_ago, reason='Octos hit a problem and could not answer.'):
    handover.octos_hands_over(conv, reason)
    Conversation.objects.filter(pk=conv.pk).update(handled_since=timezone.now() - timedelta(minutes=minutes_ago))
    conv.refresh_from_db()


class AHandOverWaitsForAPersonTests(TestCase):
    """Christopher, 28 Nov: Octos's own "Let me check that with the team" was the last word."""

    def setUp(self):
        make_org()
        self.conv = make_conversation(None, contact_phone='+233244626818')
        alerts = patch('apps.notifications.services.notify_many')
        alerts.start()
        self.addCleanup(alerts.stop)
        customer_wrote(self.conv, timedelta(minutes=41), 'First page coloured')
        Message.objects.create(conversation=self.conv, direction=Message.OUTBOUND, channel=Message.WHATSAPP,
                               body='Let me check that with the team. Someone will get back to you shortly 🙏')
        handed_over(self.conv, 40)

    def test_octos_own_holding_line_answers_nothing(self):
        theirs = self.conv.messages.get(body='First page coloured').created_at
        self.assertEqual(handover.waiting_since(self.conv), theirs)

    def test_the_person_is_reminded_after_30_minutes_open(self):
        with patch.object(handover, 'shop_hours', return_value=(True, None)), \
                patch('apps.communications.services.owner_line.customer_waiting'):
            self.assertEqual(handover.watch(), (1, 0))

    def test_a_job_made_for_the_chat_means_it_is_in_hand(self):
        record(kinds.JOB_LINKED, actor=Event.STAFF, conversation=self.conv, reason='linked')
        self.assertIsNone(handover.waiting_since(self.conv))


class TheClockRunsInShopHoursTests(TestCase):
    """Reminders at 9:27pm Saturday and 4:38am Monday, then Octos took the chats back."""

    def setUp(self):
        self.branch = make_org()
        self.conv = make_conversation(None, contact_phone='+233244000301')
        alerts = patch('apps.notifications.services.notify_many')
        alerts.start()
        self.addCleanup(alerts.stop)
        customer_wrote(self.conv, timedelta(hours=8), 'OK delivery will do')
        handed_over(self.conv, 8 * 60, reason='A teammate offered delivery')

    def test_nothing_happens_while_the_shop_is_shut(self):
        Conversation.objects.filter(pk=self.conv.pk).update(reminded_at=timezone.now() - timedelta(hours=1))
        with patch.object(handover, 'shop_hours', return_value=(False, None)):
            self.assertEqual(handover.watch(), (0, 0))
        self.conv.refresh_from_db()
        self.assertEqual(self.conv.handled_by, Conversation.STAFF)

    def test_the_clock_starts_when_we_open(self):
        with patch('apps.communications.services.owner_line.customer_waiting') as told:
            with patch.object(handover, 'shop_hours', return_value=(True, timezone.now() - timedelta(minutes=10))):
                self.assertEqual(handover.watch(), (0, 0))         # open 10 minutes: not yet
            with patch.object(handover, 'shop_hours', return_value=(True, timezone.now() - timedelta(minutes=31))):
                self.assertEqual(handover.watch(), (1, 0))
        told.assert_called_once()

    def test_a_reminder_from_the_night_waits_ten_minutes_after_opening(self):
        Conversation.objects.filter(pk=self.conv.pk).update(reminded_at=timezone.now() - timedelta(hours=3))
        with patch.object(handover, 'shop_hours', return_value=(True, timezone.now() - timedelta(minutes=5))):
            self.assertEqual(handover.watch(), (0, 0))

    def test_opened_today_is_the_earliest_opening_so_far(self):
        branch = self.branch
        branch.is_trading = True
        branch.opening_time, branch.closing_time = clock(7, 30), clock(19, 30)
        branch.saturday_opening_time = branch.saturday_closing_time = None
        branch.save()
        monday = timezone.make_aware(datetime(2026, 11, 30, 9, 0))
        self.assertEqual(timezone.localtime(shop_state.opened_today(monday)).time(), clock(7, 30))
        self.assertIsNone(shop_state.opened_today(monday.replace(hour=6)))
        self.assertIsNone(shop_state.opened_today(monday - timedelta(days=1)))      # Sunday


@override_settings(ANTHROPIC_API_KEY='test-key', OCTOS_ASSISTANT_MODE='live')
class TheLastRoundAnswersTests(TestCase):
    """Christopher's three files: "Octos kept looking things up without answering", twice."""

    def setUp(self):
        branch = make_org()
        branch.is_trading = True
        branch.save()
        self.conv = make_conversation(None, contact_phone='+233244626819')
        self.asked = customer_wrote(self.conv, timedelta(seconds=30), 'First page coloured')
        for name in ('apps.notifications.services.notify_many',):
            p = patch(name)
            p.start()
            self.addCleanup(p.stop)
        closed = patch('apps.communications.assistant.counter.shop_open', return_value=False)
        closed.start()
        self.addCleanup(closed.stop)

    def run_with(self, model):
        with patch('anthropic.Anthropic', return_value=model):
            return brain.respond(self.conv.pk, self.asked.pk)

    def test_after_four_look_ups_octos_must_write(self):
        look = says(tool('find_services', {'query': 'A4 colour'}), stop='tool_use')
        model = Model(look, look, look, look,
                      says(text('How many pages is the Excel sheet? Someone from the team will check the rest.')))
        run = self.run_with(model)
        self.assertEqual(model.calls[-1]['tool_choice'], {'type': 'none'})
        self.assertEqual(model.calls[0]['tool_choice'], {'type': 'auto'})
        self.assertIn(brain.LAST_ROUND_NOTE, str(model.calls[-1]['messages'][-1]['content']))
        self.assertEqual(run.decision, AssistantRun.HANDED_OVER)
        self.assertIn('before it finished looking things up (find_services)', run.reason)
        self.assertIn('Excel sheet', self.conv.messages.filter(direction=Message.OUTBOUND, is_internal_note=False).last().body)

    def test_a_failed_run_keeps_what_it_looked_up(self):
        class Breaks(Model):
            def create(self, **kwargs):
                if self.calls:
                    raise RuntimeError('API down')
                return super().create(**kwargs)
        model = Breaks(says(tool('find_services', {'query': 'A4 colour'}), stop='tool_use'))
        run = self.run_with(model)
        self.assertEqual(run.decision, AssistantRun.FAILED)
        self.assertEqual([c['name'] for c in run.tool_calls], ['find_services'])

    def test_a_customer_at_a_closed_door_reaches_the_owner_at_once(self):
        model = Model(says(tool('hand_to_person', {'reason': 'At Westland since 7:13, door still shut', 'urgent': True}),
                           stop='tool_use'),
                      says(text("I'm so sorry. I've told the owner right away.")))
        with patch('apps.communications.services.owner_line.closed_door') as door:
            run = self.run_with(model)
        self.assertEqual(run.decision, AssistantRun.HANDED_OVER)
        door.assert_called_once()
        self.assertIn('door still shut', door.call_args.args[1])

    def test_an_ordinary_hand_over_is_not_urgent(self):
        model = Model(says(tool('hand_to_person', {'reason': 'Wants a discount'}), stop='tool_use'),
                      says(text('The team will follow up.')))
        with patch('apps.communications.services.owner_line.closed_door') as door:
            self.run_with(model)
        door.assert_not_called()


class VoiceNotesTests(TestCase):

    def setUp(self):
        make_org()
        self.conv = make_conversation(None, contact_phone='+233244005810')

    def test_alright_after_an_unheard_voice_note_still_gets_an_answer(self):
        # Biggest, 28 Nov: the voice note then "Alright" got no word.
        Message.objects.create(conversation=self.conv, direction=Message.OUTBOUND, channel=Message.WHATSAPP,
                               body='The team will follow up.')
        Message.objects.create(conversation=self.conv, direction=Message.INBOUND, channel=Message.WHATSAPP,
                               message_type=Message.AUDIO, media_id='v-1')
        alright = Message.objects.create(conversation=self.conv, direction=Message.INBOUND,
                                         channel=Message.WHATSAPP, body='Alright')
        self.assertNotEqual(brain._silence(self.conv, alright, timezone.now()),
                            'the customer was only closing the conversation')

    def test_a_voice_note_a_person_heard_is_marked_for_octos(self):
        # Kelvin, 27 Nov: asked to retype what Kingsford had already heard.
        Message.objects.create(conversation=self.conv, direction=Message.INBOUND, channel=Message.WHATSAPP,
                               message_type=Message.AUDIO, media_id='v-2')
        record(kinds.STAFF_HANDED_BACK, actor=Event.STAFF, conversation=self.conv, reason='handed back')
        Message.objects.create(conversation=self.conv, direction=Message.INBOUND, channel=Message.WHATSAPP,
                               body='What about you?')
        history = str(brain._history(self.conv))
        self.assertIn('dealt with by a person on the team before they handed the chat back', history)


class TheRulesTests(TestCase):

    def test_what_octos_is_told(self):
        rules = prompt.RULES
        self.assertIn("believe them, whatever the hours say", rules)
        self.assertIn('urgent set', rules)
        self.assertIn('never contradict it, correct it or take it back', rules)
        self.assertIn('give no ready time and repeat none you gave before', rules)
        self.assertIn('never "yes" or "not yet"', rules)
        self.assertIn("there's no job open on this chat", rules)
        self.assertIn('never describe the person', rules)
