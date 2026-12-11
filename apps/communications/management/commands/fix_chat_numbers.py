"""
Put back the country of foreign WhatsApp customers' numbers (11 Dec 2026).

Until today a customer record made from a WhatsApp chat took the chat's last
nine digits as a Ghanaian number: Kevin's +1 651 767 2006 was saved as
+233 517 672 006, and his receipt had nowhere to go. This finds every such
record and, with --apply, writes the chat's real number on it and on its
receipts, so a receipt can be sent again.

    python manage.py fix_chat_numbers           # shows what it would change
    python manage.py fix_chat_numbers --apply   # changes it

Only records made from that chat are changed. A record that was already a
Ghanaian customer's, with the same last nine digits, is listed for a person
to look at and left as it is.
"""
import re

from django.core.management.base import BaseCommand
from django.db import transaction

from apps.communications.models import Conversation
from apps.communications.services.chat_customer import whatsapp_number
from apps.customers.models import CustomerProfile
from apps.finance.models import Receipt


def _hide(number):
    return re.sub(r'\d(?=\d{3})', '•', number or '')


class Command(BaseCommand):
    help = "Put back the country of foreign WhatsApp customers' numbers."

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='Make the changes (otherwise only shows them).')

    def handle(self, *args, apply=False, **options):
        fixed = looked = 0
        chats = (Conversation.objects.filter(channel=Conversation.WHATSAPP, customer__isnull=False)
                 .exclude(contact_phone='').select_related('customer'))
        for chat in chats:
            right = whatsapp_number(chat.contact_phone)
            if not right or right.startswith('+233'):
                continue
            customer = chat.customer
            if customer.phone == right:
                continue
            tail = re.sub(r'\D', '', right)[-9:]
            ghanaian_forms = {f'+233{tail}', f'233{tail}', f'0{tail}'}
            name = customer.display_name or 'no name'
            if customer.phone not in ghanaian_forms:
                continue      # a different number altogether: someone chose it
            taken = CustomerProfile.objects.filter(phone=right).exclude(pk=customer.pk).first()
            made_from_chat = customer.created_at >= chat.created_at
            ghanaian_chat = Conversation.objects.filter(contact_phone__in=ghanaian_forms).exists()
            if taken or not made_from_chat or ghanaian_chat:
                looked += 1
                why = ('another record already has the real number' if taken
                       else 'the record is older than the chat' if not made_from_chat
                       else 'a Ghanaian chat has that number')
                self.stdout.write(f'LOOK  customer {customer.pk} {name}: {_hide(customer.phone)} '
                                  f'vs chat {chat.pk} {_hide(right)} ({why})')
                continue
            receipts = Receipt.objects.filter(customer_phone__in=ghanaian_forms, job__customer=customer)
            self.stdout.write(f'{"FIXED" if apply else "WOULD"} customer {customer.pk} {name}: '
                              f'{_hide(customer.phone)} -> {_hide(right)}, {receipts.count()} receipt(s)')
            if apply:
                with transaction.atomic():
                    CustomerProfile.objects.filter(pk=customer.pk).update(phone=right)
                    receipts.update(customer_phone=right)
            fixed += 1
        verb = 'Fixed' if apply else 'Would fix'
        self.stdout.write(f'{verb} {fixed}; {looked} to look at by hand.'
                          + ('' if apply else ' Run again with --apply to make the changes.'))
