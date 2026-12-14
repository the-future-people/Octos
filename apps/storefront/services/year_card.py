"""
The year-end card: each customer's year, worked out from their own
orders, and only what is true for them.

  orders      jobs placed that year (cancelled, voided and drafts left out)
  favourite   the service on most of those jobs' lines
  first       the month of their first order that year
  biggest     their busiest month, only when it held at least two orders

A customer with no orders that year gets the FAMILY card: no figures.
"""

import secrets
from collections import Counter
from datetime import date

from django.conf import settings
from django.db.models.functions import TruncMonth

from apps.storefront.services.welcome import business_name, first_name

KIND_PREFIX = 'yearcard'
MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July',
          'August', 'September', 'October', 'November', 'December']
DEAD = ('DRAFT', 'CANCELLED', 'VOIDED')
ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'


def text_kind(year):
    return f'{KIND_PREFIX}-{year}'


def year_of(customer, year):
    from apps.jobs.models import Job, JobLineItem

    jobs = (Job.objects.filter(customer=customer, created_at__year=year)
            .exclude(status__in=DEAD))
    n = jobs.count()
    if not n:
        return None

    names = Counter(JobLineItem.objects.filter(job__in=jobs)
                    .values_list('service__name', flat=True))
    names.pop(None, None)
    favourite = names.most_common(1)[0][0] if names else ''

    first_at = jobs.order_by('created_at').values_list('created_at', flat=True).first()
    per_month = Counter(m.month for m in jobs.annotate(m=TruncMonth('created_at')).values_list('m', flat=True) if m)
    month, count = per_month.most_common(1)[0]
    return {
        'orders': n,
        'favourite': _short(favourite),
        'first_month': MONTHS[first_at.month - 1] if first_at else '',
        'biggest_month': MONTHS[month - 1] if count >= 2 else '',
        'biggest_count': count if count >= 2 else 0,
    }


def _short(name):
    """'Flexy Banner 6ft' reads as 'Flexy Banner' on a tile."""
    words = (name or '').split()
    return ' '.join(words[:2])


def _code():
    from apps.storefront.models import YearCard
    for _ in range(10):
        c = ''.join(secrets.choice(ALPHABET) for _ in range(8))
        if not YearCard.objects.filter(code=c).exists():
            return c
    raise RuntimeError('Could not mint a card code')


def card_for(customer, year):
    """The customer's card for the year, made once and kept."""
    from apps.storefront.models import YearCard

    card = YearCard.objects.filter(customer=customer, year=year).first()
    if card:
        return card
    stats = year_of(customer, year)
    return YearCard.objects.create(
        customer=customer, year=year, code=_code(),
        kind=YearCard.ORDERED if stats else YearCard.FAMILY,
        first_name=first_name(customer), stats=stats or {},
    )


def host():
    return getattr(settings, 'STOREFRONT_HOST', 'print-octos.vercel.app')


def card_text(card) -> str:
    """One SMS, plain ASCII, under 160 characters."""
    hello = f'Hi {card.first_name}, thank' if card.first_name else 'Thank'
    text = (f'{hello} you for being with {business_name()} in {card.year}! '
            f'We made you a little thank-you card: {host()}/y/{card.code} Afehyia pa!')
    if len(text) > 160:
        text = (f'Thank you for being with {business_name()} in {card.year}! '
                f'Your thank-you card: {host()}/y/{card.code} Afehyia pa!')
    return text


def card_page(card) -> dict:
    """What the card page needs, and nothing about anyone else."""
    return {
        'year': card.year,
        'next_year': card.year + 1,
        'kind': card.kind,
        'first_name': card.first_name,
        'business': business_name(),
        'stats': card.stats,
    }


def recipients():
    """
    Everyone registered, with a number WhatsApp can take (11 Dec 2026).

    Registered: a record someone filled in, at the counter, in the app or
    through Octos. Left out are the light records Octos makes on its own
    from a WhatsApp chat (just a number and a WhatsApp first name: no last
    name, business, email or branch), and walk-ins. Numbers are read with
    Octos's phone rule, so foreign customers are included.
    """
    from django.db.models import Q

    from apps.core.phones import to_international
    from apps.customers.models import CustomerProfile
    light = Q(last_name='', company_name='', email='', preferred_branch__isnull=True)
    seen = set()
    for c in (CustomerProfile.objects.filter(is_walkin=False).exclude(phone__isnull=True).exclude(phone='')
              .exclude(light).order_by('created_at')):
        number = to_international(c.phone)
        if number and number not in seen:
            seen.add(number)
            yield c, number


def light_records():
    """How many records were left out as made from a chat alone (for the dry run)."""
    from django.db.models import Q

    from apps.customers.models import CustomerProfile
    return (CustomerProfile.objects.filter(is_walkin=False, last_name='', company_name='', email='',
                                           preferred_branch__isnull=True)
            .exclude(phone__isnull=True).exclude(phone='').count())


TEMPLATE = 'year_end_card'


def whatsapp_params(card):
    """The template's {1} and {2}: their first name (or 'there') and the year."""
    return [card.first_name or 'there', str(card.year)]


def send_whatsapp(card, number):
    """
    The card on WhatsApp: its picture, the words, and the button to the
    moving card. Returns ('sent' | 'opted out' | 'no chat', detail).
    Raises WhatsAppError when Meta refuses.
    """
    from django.utils import timezone

    from apps.communications.services.whatsapp_outbound import chat_for_phone, send_template_to
    from apps.storefront.models import YearCard
    from apps.storefront.services.year_card_image import render

    chat = chat_for_phone(number, card.first_name)
    if chat is None:
        return 'no chat', 'not a number WhatsApp can take, or marked spam'
    if chat.marketing_opt_out:
        return 'opted out', 'asked not to receive greetings'
    send_template_to(chat, TEMPLATE, whatsapp_params(card), kind=text_kind(card.year),
                     image=render(card), filename=f'Farhat-{card.year}-thank-you.png',
                     url_suffixes=[card.code])
    YearCard.objects.filter(pk=card.pk).update(sent_at=timezone.now())
    return 'sent', ''


# ── Sending in daily batches (14 Dec 2026) ─────────────────────────────────
# From 18 December the cards go out on their own each morning, as many as
# WhatsApp lets the business start in a day (250 until Meta raises the
# limit; YEAR_CARD_DAILY on Railway), until everyone has one. A card sent
# by hand that day counts toward the same 250.

STOPPING = ('131048', '130429', '132001', '132015', '132016')   # Meta's own limits, or the message not approved


def daily_limit():
    return int(getattr(settings, 'YEAR_CARD_DAILY', 250))


def sent_today(year):
    from django.utils import timezone

    from apps.storefront.models import YearCard
    return YearCard.objects.filter(year=year, sent_at__date=timezone.localdate()).count()


def still_to_send(year):
    """Everyone registered whose card hasn't gone yet, as (customer, number)."""
    from apps.storefront.models import YearCard
    sent = set(YearCard.objects.filter(year=year, sent_at__isnull=False).values_list('customer_id', flat=True))
    return [(c, n) for c, n in recipients() if c.pk not in sent]


def send_batch(year, limit=0, pause=0.5, say=None):
    """
    Send cards to those still waiting: at most `limit` tries at WhatsApp
    (0 = no limit). Opted-out customers and numbers WhatsApp can't take
    don't use up a place, as WhatsApp never hears of them. Stops at Meta's
    own limits. Returns {'sent', 'refused', 'opted out', 'no chat', 'left',
    'stopped'}.
    """
    import time

    from apps.communications.services.whatsapp_client import WhatsAppError

    counts = {'sent': 0, 'refused': 0, 'opted out': 0, 'no chat': 0, 'stopped': ''}
    for customer, number in still_to_send(year):
        if limit and counts['sent'] + counts['refused'] >= limit:
            break
        card = card_for(customer, year)
        try:
            result, _ = send_whatsapp(card, number)
        except WhatsAppError as refused:
            result = 'refused'
            if say:
                say(f'  not sent to customer {customer.pk}: {refused.code} {refused.message[:90]}')
            if refused.code in STOPPING:
                counts['stopped'] = f'{refused.code}: {refused.message}'
        counts[result] += 1
        if counts['stopped']:
            break
        if result in ('sent', 'refused'):
            time.sleep(pause)
    counts['left'] = len(still_to_send(year))
    return counts


def todays_batch(today=None):
    """
    The morning's send, 18 to 31 December (the schedule's own dates; checked
    here too, so a January run can never make next year's cards early). Tells
    the owner on his line how it went. Returns the counts, or None.
    """
    from django.utils import timezone

    from apps.communications.models import OwnerMessage
    from apps.communications.services import owner_line

    today = today or timezone.localdate()
    if today.month != 12 or today.day < 18:
        return None
    year = today.year
    room = daily_limit() - sent_today(year)
    if room <= 0:
        return None
    counts = send_batch(year, limit=room)
    if not any(counts[k] for k in ('sent', 'refused', 'opted out', 'no chat')) and not counts['stopped']:
        return counts          # everyone already has theirs: nothing to say
    if counts['stopped']:
        body = (f"Year-end cards: sent {counts['sent']} this morning, then WhatsApp stopped us "
                f"({counts['stopped'][:120]}). {counts['left']} still to go; Octos tries again tomorrow morning.")
    elif counts['left']:
        body = (f"Year-end cards: sent {counts['sent']} this morning. {counts['left']} still to go; "
                f"the next {daily_limit()} go tomorrow morning.")
    else:
        body = f"Year-end cards: sent {counts['sent']} this morning. Everyone registered now has their card."
    extra = [f"{counts[k]} {k}" for k in ('refused', 'opted out', 'no chat') if counts[k]]
    if extra:
        body += f" ({', '.join(extra)}.)"
    owner_line.tell(OwnerMessage.ANSWER, body, key=f'year-cards:{today.isoformat()}')
    return counts
