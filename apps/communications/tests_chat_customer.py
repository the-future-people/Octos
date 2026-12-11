"""
A job's customer from its WhatsApp chat, and the link closing the visit (Layer 2, Step 2.4b).
"""
from unittest.mock import patch

from django.test import override_settings

from apps.communications.models import Conversation
from apps.communications.services.chat_customer import chat_identity, chat_label, customer_for_chat
from apps.communications.services.whatsapp_inbound import _receive
from apps.communications.tests import CommunicationsTestBase, make_conversation
from apps.customers.models import CustomerProfile
from apps.spine import kinds
from apps.spine.models import Event, Visit
from apps.spine.obligations import files_handled

PHONE = '233244123494'


class ChatCustomerTests(CommunicationsTestBase):
    def test_an_unregistered_chat_gets_a_light_record(self):
        chat = make_conversation(self.branch, contact_phone='+233244111222', contact_name='Ama Owusu')
        customer, created = customer_for_chat(chat)
        self.assertTrue(created)
        self.assertEqual(customer.first_name, 'Ama')
        self.assertTrue(customer.phone.endswith('244111222'))
        chat.refresh_from_db()
        self.assertEqual(chat.customer, customer)

    def test_asking_twice_makes_one_record(self):
        chat = make_conversation(self.branch, contact_phone='+233244111223', contact_name='Kofi')
        first, _ = customer_for_chat(chat)
        chat.refresh_from_db()
        second, created = customer_for_chat(chat)
        self.assertEqual(first, second)
        self.assertFalse(created)

    def test_an_existing_customer_with_the_number_written_locally_is_found(self):
        existing = CustomerProfile.objects.create(phone='0244111224', first_name='Efua')
        chat = make_conversation(self.branch, contact_phone='+233244111224', contact_name='E')
        customer, created = customer_for_chat(chat)
        self.assertEqual(customer, existing)
        self.assertFalse(created)

    def test_a_username_chat_with_no_number_gets_none(self):
        chat = make_conversation(self.branch, contact_phone='', contact_name='Yaw')
        self.assertEqual(customer_for_chat(chat), (None, False))

    def test_a_username_chat_is_labelled_by_name_and_handle(self):
        chat = make_conversation(self.branch, contact_phone='', contact_name='Linc')
        chat.contact_username = 'linc_gh'
        self.assertEqual(chat_label(chat), 'Linc (WhatsApp @linc_gh)')

    def test_a_chat_with_a_number_is_labelled_by_name(self):
        chat = make_conversation(self.branch, contact_phone='+233244111226', contact_name='Ama')
        self.assertEqual(chat_label(chat), 'Ama (WhatsApp)')

    def test_a_job_with_no_chat_has_no_identity(self):
        self.assertIsNone(chat_identity(None))

    def test_the_endpoint_returns_the_customer(self):
        chat = make_conversation(self.branch, contact_phone='+233244111225', contact_name='Abena')
        response = self.client.post(f'/api/v1/communications/{chat.pk}/customer/')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['created'])
        self.assertTrue(response.json()['phone'].endswith('244111225'))


@override_settings(OCTOS_ASSISTANT_MODE='off')
@patch('apps.communications.services.whatsapp_inbound._keep_media')
@patch('apps.communications.assistant.counter.shop_open', return_value=True)
class LinkJobTests(CommunicationsTestBase):
    def _chat_with_files(self):
        _receive({'id': 'wamid.J1', 'from': PHONE, 'type': 'image',
                  'image': {'id': 'media-J1', 'mime_type': 'image/jpeg'}}, 'Ama')
        return Conversation.objects.get(contact_phone='+' + PHONE)

    def _job(self):
        from apps.jobs.models import Job
        job = Job.objects.filter(branch=self.branch).first()
        if job is None:
            self.skipTest('no job fixture available in this test base')
        return job

    def test_linking_a_job_closes_the_visit_and_handles_the_files(self, _open, _media):
        chat = self._chat_with_files()
        job = self._job()
        response = self.client.post(f'/api/v1/communications/{chat.pk}/link-job/', {'job_id': job.pk},
                                    format='json')
        self.assertEqual(response.status_code, 200)
        visit = Visit.objects.get(conversation=chat)
        self.assertEqual(visit.outcome, 'JOB_CREATED')
        self.assertTrue(files_handled(visit))
        self.assertTrue(Event.objects.filter(kind=kinds.JOB_LINKED, conversation=chat).exists())

    def test_a_linked_jobs_receipt_name_comes_from_the_chat(self, _open, _media):
        chat = self._chat_with_files()
        job = self._job()
        chat.jobs.add(job)
        name, phone = chat_identity(job)
        self.assertIn('WhatsApp', name)
        self.assertEqual(phone, '+' + PHONE)

    def test_the_old_job_key_still_links_instead_of_unlinking(self, _open, _media):
        chat = self._chat_with_files()
        job = self._job()
        self.client.post(f'/api/v1/communications/{chat.pk}/link-job/', {'job': job.pk}, format='json')
        self.assertIn(job, chat.jobs.all())


class ForeignChatNumberTests(CommunicationsTestBase):
    """11 Dec 2026: Kevin's +1 651 767 2006 became +233 517 672 006, and his receipt had nowhere to go."""

    def test_a_foreign_chat_keeps_its_own_country(self):
        chat = make_conversation(self.branch, contact_phone='+16517672006', contact_name='Kevin')
        customer, created = customer_for_chat(chat)
        self.assertTrue(created)
        self.assertEqual(customer.phone, '+16517672006')

    def test_bare_digits_from_whatsapp_are_international(self):
        chat = make_conversation(self.branch, contact_phone='16517672006', contact_name='Kevin')
        customer, _ = customer_for_chat(chat)
        self.assertEqual(customer.phone, '+16517672006')

    def test_a_ghanaian_customer_with_the_same_last_nine_digits_is_not_taken_for_them(self):
        ghanaian = CustomerProfile.objects.create(phone='+233517672006', first_name='Kwame')
        chat = make_conversation(self.branch, contact_phone='+16517672006', contact_name='Kevin')
        customer, created = customer_for_chat(chat)
        self.assertTrue(created)
        self.assertNotEqual(customer, ghanaian)

    def test_ghanaian_chats_still_find_old_local_records(self):
        existing = CustomerProfile.objects.create(phone='0244111230', first_name='Efua')
        for written in ('+233244111230', '233244111230', '0244111230'):
            with self.subTest(written=written):
                chat = make_conversation(self.branch, contact_phone=written, contact_name='E')
                self.assertEqual(customer_for_chat(chat)[0], existing)

    def test_the_receipt_goes_to_a_foreign_number(self):
        from apps.core.phones import to_international
        chat = make_conversation(self.branch, contact_phone='+16517672006', contact_name='Kevin')
        customer, _ = customer_for_chat(chat)
        self.assertTrue(to_international(customer.phone))


class FixChatNumbersTests(CommunicationsTestBase):

    def make_kevin(self):
        chat = make_conversation(self.branch, contact_phone='+16517672006', contact_name='Kevin')
        kevin = CustomerProfile.objects.create(phone='+233517672006', first_name='Kevin')
        chat.customer = kevin
        chat.save(update_fields=['customer'])
        return chat, kevin

    def run_it(self, *args):
        from io import StringIO
        from django.core.management import call_command
        out = StringIO()
        call_command('fix_chat_numbers', *args, stdout=out)
        return out.getvalue()

    def test_it_only_shows_without_apply(self):
        _, kevin = self.make_kevin()
        said = self.run_it()
        self.assertIn('WOULD customer', said)
        kevin.refresh_from_db()
        self.assertEqual(kevin.phone, '+233517672006')

    def test_apply_puts_the_country_back(self):
        _, kevin = self.make_kevin()
        said = self.run_it('--apply')
        self.assertIn('Fixed 1', said)
        kevin.refresh_from_db()
        self.assertEqual(kevin.phone, '+16517672006')
        self.assertNotIn('517672006', said.replace('•', ''))   # numbers stay hidden

    def test_a_record_older_than_the_chat_is_left_for_a_person(self):
        ghanaian = CustomerProfile.objects.create(phone='+233517672006', first_name='Kwame')
        chat = make_conversation(self.branch, contact_phone='+16517672006', contact_name='Kevin')
        CustomerProfile.objects.filter(pk=ghanaian.pk).update(created_at=chat.created_at.replace(year=2025))
        chat.customer = ghanaian
        chat.save(update_fields=['customer'])
        said = self.run_it('--apply')
        self.assertIn('LOOK', said)
        ghanaian.refresh_from_db()
        self.assertEqual(ghanaian.phone, '+233517672006')
