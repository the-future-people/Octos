"""
Send the year-end thank-you cards, on WhatsApp (11 Dec 2026: Khofi chose
WhatsApp only; the SMS link card is retired).

  python manage.py year_end_cards                       dry run: who gets which card
  python manage.py year_end_cards --test 0556244194      one real card to that phone (a sample customer's year)
  python manage.py year_end_cards --send                 everyone registered, once each
  python manage.py year_end_cards --send --limit 200     at most 200 this run (WhatsApp's daily limit)

Each card goes as the approved year_end_card message: the customer's card
as the picture, "Hi Ama, thank you for being with Farhat Printing Press in
2026!..." and a "View your card" button to the moving card. Meta must have
approved it first (python manage.py whatsapp_templates).

Safe to run again: a card already sent is skipped, so a send that stops
halfway, or that WhatsApp's daily limit cut short, carries on from there.
"""

import time

from django.core.management.base import BaseCommand
from django.utils import timezone


class Command(BaseCommand):
    help = 'Year-end thank-you cards on WhatsApp: dry run, test, or send.'

    def add_arguments(self, parser):
        parser.add_argument('--year', type=int, default=timezone.localdate().year)
        parser.add_argument('--test', metavar='PHONE', help='Send one card to this phone.')
        parser.add_argument('--as-customer', type=int, help='With --test: whose year to show.')
        parser.add_argument('--send', action='store_true', help='Send to everyone registered.')
        parser.add_argument('--limit', type=int, default=0, help='At most this many this run.')
        parser.add_argument('--pause', type=float, default=0.5, help='Seconds between messages.')

    def handle(self, *args, **opts):
        from apps.communications.services.whatsapp_client import WhatsAppError
        from apps.customers.models import CustomerProfile
        from apps.storefront.models import YearCard
        from apps.storefront.services import year_card as yc

        year = opts['year']

        if opts['test']:
            from apps.core.phones import to_international
            number = to_international(opts['test'])
            if not number:
                self.stdout.write(f"{opts['test']} isn't a number WhatsApp can take.")
                return
            if opts['as_customer']:
                customer = CustomerProfile.objects.get(pk=opts['as_customer'])
            else:
                customer = (CustomerProfile.objects.filter(jobs__created_at__year=year)
                            .exclude(jobs__status__in=yc.DEAD).distinct().first()
                            or CustomerProfile.objects.first())
            card = yc.card_for(customer, year)
            try:
                result, detail = yc.send_whatsapp(_Sample(card), number)
            except WhatsAppError as refused:
                result, detail = 'refused', f'{refused.code}: {refused.message}'
            self.stdout.write(f'Test card ({card.kind}, {customer}) to {number}: {result}'
                              + (f' ({detail})' if detail else '')
                              + f'\n  Hi {card.first_name or "there"}, thank you for being with Farhat Printing Press '
                              f'in {year}! ...\n  Button: View your card -> https://{yc.host()}/y/{card.code}')
            return

        people = list(yc.recipients())
        sent_ids = set(YearCard.objects.filter(year=year, sent_at__isnull=False).values_list('customer_id', flat=True))
        todo = [(c, n) for c, n in people if c.pk not in sent_ids]

        if not opts['send']:
            ordered = sum(1 for c, _ in todo if yc.year_of(c, year))
            self.stdout.write(
                f'DRY RUN for {year}: {len(people)} registered customers, {len(people) - len(todo)} already sent, '
                f'{len(todo)} to send.\n'
                f'  {ordered} get their year, {len(todo) - ordered} get the thank-you card.\n'
                f'  Left out: {yc.light_records()} records Octos made from WhatsApp chats alone (not registered).\n'
                f'  On WhatsApp as the approved year_end_card message. Nothing was sent.\n'
                f'  Test first:  python manage.py year_end_cards --test YOUR_PHONE\n'
                f'  Then send:   python manage.py year_end_cards --send')
            return

        if opts['limit']:
            todo = todo[:opts['limit']]
        counts = {'sent': 0, 'opted out': 0, 'no chat': 0, 'refused': 0}
        stop = None
        for customer, number in todo:
            card = yc.card_for(customer, year)
            try:
                result, _ = yc.send_whatsapp(card, number)
            except WhatsAppError as refused:
                result = 'refused'
                self.stdout.write(f'  not sent to customer {customer.pk}: {refused.code} {refused.message[:90]}')
                # Meta's own limits: stop rather than burn through the list.
                if refused.code in ('131048', '130429', '132001', '132015', '132016'):
                    stop = f'{refused.code}: {refused.message}'
            counts[result] += 1
            if stop:
                break
            time.sleep(opts['pause'])
        self.stdout.write(f"Sent {counts['sent']}, refused {counts['refused']}, opted out {counts['opted out']}, "
                          f"no WhatsApp number {counts['no chat']}. Already sent before: {len(people) - len(todo)}.")
        if stop:
            self.stdout.write(f'Stopped early: {stop}\nRun --send again later (tomorrow if it was the daily limit); '
                              'those already sent are skipped.')


class _Sample:
    """A test card: the customer's card, sent to another phone, and not marked as sent."""

    def __init__(self, card):
        self._card = card
        self.pk = None

    def __getattr__(self, name):
        return getattr(self._card, name)
