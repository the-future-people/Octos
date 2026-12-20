"""
Send the year-end thank-you cards, on WhatsApp (11 Dec 2026: Khofi chose
WhatsApp only; the SMS link card is retired).

  python manage.py year_end_cards                       dry run: who gets which card
  python manage.py year_end_cards --test 0556244194      one real card to that phone (a sample customer's year)
  python manage.py year_end_cards --send                 everyone due a card, once each
  python manage.py year_end_cards --send --limit 200     at most 200 this run (WhatsApp's daily limit)
  python manage.py year_end_cards --requeue-refused      cards Meta took then refused go back in the queue

A card Meta takes and then refuses for a reason that may pass (131048: its
spam rate limit on a burst of marketing) goes back in the queue on its own,
from the next morning, after those never tried (20 Dec 2026).

On its own (14 Dec 2026): every morning at 10:00 from 18 to 31 December,
YEAR_CARD_DAILY (250) a day until everyone has theirs; the owner hears how
each morning went on his line. A card sent by hand counts toward the day's 250.

Each card goes as the approved year_end_card message: the customer's card
as the picture, "Hi Ama, thank you for being with Farhat Printing Press in
2026!..." and a "View your card" button to the moving card. Meta must have
approved it first (python manage.py whatsapp_templates).

Safe to run again: a card already sent is skipped, so a send that stops
halfway, or that WhatsApp's daily limit cut short, carries on from there.
"""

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
        parser.add_argument('--requeue-refused', action='store_true',
                            help='Put cards Meta refused after taking them back in the queue (once each).')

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
            self.stdout.write(f'Test card as a {yc.card_format()} ({card.kind}, {customer}) to {number}: {result}'
                              + (f' ({detail})' if detail else '')
                              + f'\n  Hi {card.first_name or "there"}, thank you for being with Farhat Printing Press '
                              f'in {year}! ...\n  Button: View your card -> https://{yc.host()}/y/{card.code}')
            return

        if opts['requeue_refused']:
            counts = yc.requeue_refused(year)
            self.stdout.write(f"Back in the queue: {counts['requeued']} (from tomorrow morning, after those never tried). "
                              f"Kept as sent, as WhatsApp won't take them: {counts['noted']}. "
                              f"Already handled: {counts['']}.")
            return

        people = list(yc.recipients(year))
        todo = yc.still_to_send(year)
        due = yc.waiting(year)

        if not opts['send']:
            ordered = sum(1 for c, _ in todo if yc.year_of(c, year))
            self.stdout.write(
                f'DRY RUN for {year}: {len(people)} customers (registered, or ordered in {year}), {len(people) - due} already sent, '
                f'{due} to send.\n'
                f'  Of those, {due - len(todo)} were refused by Meta and wait for a later morning.\n'
                f'  {ordered} of the {len(todo)} sendable now get their year, {len(todo) - ordered} the thank-you card.\n'
                f'  WhatsApp would not take: {YearCard.objects.filter(year=year, sent_at__isnull=False).exclude(refused="").count()} '
                f'(kept with the reason, for another way to reach them).\n'
                f'  Left out: {yc.light_records(year)} records Octos made from WhatsApp chats alone, with no order in {year}.\n'
                f'  Sent today so far: {yc.sent_today(year)} of {yc.daily_limit()}. Nothing was sent.\n'
                f'  As: their own {yc.card_format()} (YEAR_CARD_FORMAT), message '
                f'{yc.TEMPLATE_VIDEO if yc.card_format() == "video" else yc.TEMPLATE}.\n'
                f'  On its own: each morning at 10:00 from 18 December, {yc.daily_limit()} a day, until everyone has one.\n'
                f'  Test first:  python manage.py year_end_cards --test YOUR_PHONE\n'
                f'  By hand:     python manage.py year_end_cards --send --limit 250')
            return

        counts = yc.send_batch(year, limit=opts['limit'], pause=opts['pause'], say=self.stdout.write)
        self.stdout.write(f"Sent {counts['sent']}, refused {counts['refused']}, opted out {counts['opted out']}, "
                          f"no WhatsApp number {counts['no chat']}. Still to go: {counts['left']}.")
        if counts['stopped']:
            self.stdout.write(f"Stopped early: {counts['stopped']}\nRun --send again later (tomorrow if it was the "
                              'daily limit); those already sent are skipped.')


class _Sample:
    """A test card: the customer's card, sent to another phone, and not marked as sent."""

    def __init__(self, card):
        self._card = card
        self.pk = None

    def __getattr__(self, name):
        return getattr(self._card, name)
