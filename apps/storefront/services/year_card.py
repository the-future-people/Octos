"""
The year-end card: each customer's year, worked out from their own
orders, and only what is true for them.

  orders      jobs placed that year (cancelled, voided and drafts left out)
  favourite   the service on most of those jobs' lines
  first       the month of their first order that year
  biggest     their busiest month, only when it held at least two orders

A customer with no orders that year gets the FAMILY card: no figures.
"""

import logging
import secrets
from collections import Counter
from datetime import date

from django.conf import settings
from django.db.models import Q
from django.db.models.functions import TruncMonth

from apps.storefront.services.welcome import business_name, first_name

logger = logging.getLogger(__name__)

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


def _light():
    """A record Octos made on its own from a WhatsApp chat: a number and a WhatsApp first name, nothing typed."""
    return Q(last_name='', company_name='', email='', preferred_branch__isnull=True)


def _ordered_in(year):
    """Customers with at least one live job that year (what their card is made from)."""
    from apps.jobs.models import Job
    return (Job.objects.filter(created_at__year=year).exclude(status__in=DEAD)
            .exclude(customer__isnull=True).values('customer_id'))


def recipients(year=None):
    """
    Everyone registered, and everyone who ordered that year, with a number
    WhatsApp can take.

    Registered (11 Dec 2026): a record someone filled in, at the counter, in
    the app or through Octos. Ordered (18 Dec 2026): a light record Octos made
    from a WhatsApp chat (just a number and a WhatsApp first name) is still a
    customer when it has a job that year, usually an order taken on WhatsApp.
    Left out are light records that only ever chatted, and walk-ins. Numbers
    are read with Octos's phone rule, so foreign customers are included.
    """
    from apps.core.phones import to_international
    from apps.customers.models import CustomerProfile
    year = year or date.today().year
    seen = set()
    for c in (CustomerProfile.objects.filter(is_walkin=False).exclude(phone__isnull=True).exclude(phone='')
              .exclude(_light() & ~Q(id__in=_ordered_in(year))).order_by('created_at')):
        number = to_international(c.phone)
        if number and number not in seen:
            seen.add(number)
            yield c, number


def light_records(year=None):
    """How many records were left out as made from a chat alone, with no order that year (for the dry run)."""
    from apps.customers.models import CustomerProfile
    year = year or date.today().year
    return (CustomerProfile.objects.filter(_light(), is_walkin=False)
            .exclude(phone__isnull=True).exclude(phone='')
            .exclude(id__in=_ordered_in(year)).count())


TEMPLATE = 'year_end_card'
TEMPLATE_VIDEO = 'year_end_card_video'      # the card as a short video (17 Dec 2026)


def card_format():
    """'video' (Khofi's choice, 17 Dec 2026) or 'picture': YEAR_CARD_FORMAT on Railway."""
    return 'picture' if getattr(settings, 'YEAR_CARD_FORMAT', 'video') == 'picture' else 'video'


def whatsapp_params(card):
    """The template's {1} and {2}: their first name (or 'there') and the year."""
    return [card.first_name or 'there', str(card.year)]


def send_whatsapp(card, number):
    """
    The card on WhatsApp: their own video of it (or its picture), the
    words, and the button to the moving card. Returns ('sent' | 'opted out'
    | 'no chat', detail). Raises WhatsAppError when Meta refuses.

    The video (17 Dec 2026) is made here, just before it goes. If it can't
    be made, the picture goes instead, so nobody misses their card.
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
    video, detail = None, ''
    if card_format() == 'video':
        from apps.storefront.services.year_card_video import render as render_video
        try:
            video = render_video(card)
        except Exception:
            logger.exception('Year-end video for card %s could not be made; sending the picture', card.code)
            detail = 'the picture: the video could not be made'
    if video is not None:
        send_template_to(chat, TEMPLATE_VIDEO, whatsapp_params(card), kind=text_kind(card.year),
                         video=video, filename=f'Farhat-{card.year}-thank-you.mp4', url_suffixes=[card.code])
    else:
        send_template_to(chat, TEMPLATE, whatsapp_params(card), kind=text_kind(card.year),
                         image=render(card), filename=f'Farhat-{card.year}-thank-you.png',
                         url_suffixes=[card.code])
    now = timezone.now()
    YearCard.objects.filter(pk=card.pk).update(sent_at=now, tried_at=now)
    return 'sent', detail


# ── Sending in daily batches (14 Dec 2026) ─────────────────────────────────
# From 18 December the cards go out on their own each morning, as many as
# WhatsApp lets the business start in a day (250 until Meta raises the
# limit; YEAR_CARD_DAILY on Railway), until everyone has one. A card sent
# by hand that day counts toward the same 250.

STOPPING = ('131048', '130429', '132001', '132015', '132016')   # Meta's own limits, or the message not approved


def daily_limit():
    return int(getattr(settings, 'YEAR_CARD_DAILY', 250))


def sent_today(year):
    """
    Cards WhatsApp took today, each one a new conversation against the day's
    limit. Counted by when each was tried, not sent_at: a card Meta refuses
    goes back in the queue, but it still used up a place today (20 Dec 2026).
    """
    from django.utils import timezone

    from apps.storefront.models import YearCard
    return YearCard.objects.filter(year=year, tried_at__date=timezone.localdate()).count()


def still_to_send(year, today=None):
    """
    Everyone due a card (recipients) whose card hasn't gone yet, as (customer,
    number): first those never tried, then those Meta refused, once the day
    they wait for has come.
    """
    from django.utils import timezone

    from apps.storefront.models import YearCard
    today = today or timezone.localdate()
    cards = {c['customer_id']: c for c in YearCard.objects.filter(year=year).values(
        'customer_id', 'sent_at', 'refusals', 'retry_on')}
    todo = []
    for customer, number in recipients(year):
        card = cards.get(customer.pk)
        if card and (card['sent_at'] or (card['retry_on'] and card['retry_on'] > today)):
            continue
        todo.append((card['refusals'] if card else 0, customer, number))
    todo.sort(key=lambda row: row[0])          # stable: the queue's own order within each group
    return [(customer, number) for _, customer, number in todo]


def waiting(year):
    """Everyone still due a card, including those Meta refused who wait for a later morning."""
    from apps.storefront.models import YearCard
    sent = set(YearCard.objects.filter(year=year, sent_at__isnull=False).values_list('customer_id', flat=True))
    return sum(1 for c, _ in recipients(year) if c.pk not in sent)


# ── Meta refusing a card it took (20 Dec 2026) ────────────────────────────
# Meta accepts the card, then a few seconds later the webhook says it was not
# delivered. Some refusals pass: Meta throttling a burst of marketing (131048),
# its throughput (130429) or "healthy ecosystem" (131049). Those cards go back
# in the queue from tomorrow, at most MAX_REFUSALS times. Others won't pass on
# WhatsApp (131026: the number can't receive it; 130472: Meta's experiment),
# so the card stays counted and keeps the reason, for an SMS later.

RETRY_LATER = ('131048', '130429', '131049')
MAX_REFUSALS = 3


def refused(message):
    """
    A card's message Meta failed: put the card back in the queue when the
    refusal may pass, or note why. Returns 'requeued', 'noted' or ''.
    """
    from datetime import timedelta

    from django.utils import timezone

    from apps.communications.models import Message
    from apps.storefront.models import YearCard

    year = _year_of_kind(message.kind)
    card = _card_for_message(message, year) if year else None
    if card is None or card.sent_at is None:
        return ''
    newer = (Message.objects.filter(conversation=message.conversation, kind=message.kind,
                                    direction=Message.OUTBOUND, created_at__gt=message.created_at).exists())
    if newer:
        return ''                      # an older try: the card has been sent again since
    reason = (message.error or '')[:200]
    code = reason.split(':', 1)[0].strip()
    if code in RETRY_LATER and card.refusals < MAX_REFUSALS:
        YearCard.objects.filter(pk=card.pk).update(
            sent_at=None, refusals=card.refusals + 1, refused=reason,
            retry_on=timezone.localdate() + timedelta(days=1))
        return 'requeued'
    YearCard.objects.filter(pk=card.pk).update(refused=reason)
    return 'noted'


def requeue_refused(year):
    """Run refused() over the cards Meta has already failed this year (the weekend's, before this). Returns counts."""
    from apps.communications.models import Message
    counts = {'requeued': 0, 'noted': 0, '': 0}
    for message in (Message.objects.filter(kind=text_kind(year), direction=Message.OUTBOUND,
                                           status=Message.FAILED)
                    .select_related('conversation').order_by('created_at')):
        counts[refused(message)] += 1
    return counts


def _year_of_kind(kind):
    prefix, _, year = (kind or '').partition('-')
    return int(year) if prefix == KIND_PREFIX and year.isdigit() else None


def _card_for_message(message, year):
    """The card a message carried: by the chat's customer, else by the number."""
    from apps.core.phones import to_international
    from apps.storefront.models import YearCard

    chat = message.conversation
    if chat is None:
        return None
    if chat.customer_id:
        card = YearCard.objects.filter(customer_id=chat.customer_id, year=year).first()
        if card is not None:
            return card
    number = to_international(chat.contact_phone or '')
    if not number:
        return None
    for card in YearCard.objects.filter(year=year).select_related('customer'):
        if to_international(card.customer.phone or '') == number:
            return card
    return None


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
    counts['left'] = waiting(year)
    return counts


CHUNK = 25          # cards per run of the morning's task: each video takes seconds to make


def todays_batch(today=None, chunk=None):
    """
    The morning's send, 18 to 31 December (the schedule's own dates; checked
    here too, so a January run can never make next year's cards early). Tells
    the owner on his line how it went. Returns the counts, or None.

    With a chunk (17 Dec 2026), it sends that many and says whether there is
    more for today (counts['more']); the task runs again for the next chunk,
    so no single run lasts long. The morning is told once, at its end, with
    the whole morning's numbers.
    """
    from django.core.cache import cache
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
    limit = min(room, chunk) if chunk else room
    counts = send_batch(year, limit=limit)
    used = counts['sent'] + counts['refused']
    counts['more'] = bool(chunk and not counts['stopped'] and counts['left'] and used >= limit and room - used > 0)

    tally_key = f'year-cards-tally:{today.isoformat()}'
    tally = cache.get(tally_key) or {k: 0 for k in ('sent', 'refused', 'opted out', 'no chat')}
    for k in tally:
        tally[k] += counts[k]
    if counts['more']:
        cache.set(tally_key, tally, 24 * 3600)
        return counts
    cache.delete(tally_key)
    counts = {**counts, **tally}
    if not any(counts[k] for k in ('sent', 'refused', 'opted out', 'no chat')) and not counts['stopped']:
        return counts          # everyone already has theirs: nothing to say
    if counts['stopped']:
        body = (f"Year-end cards: sent {counts['sent']} this morning, then WhatsApp stopped us "
                f"({counts['stopped'][:120]}). {counts['left']} still to go; Octos tries again tomorrow morning.")
    elif counts['left']:
        body = (f"Year-end cards: sent {counts['sent']} this morning. {counts['left']} still to go; "
                f"the next {daily_limit()} go tomorrow morning.")
    else:
        body = f"Year-end cards: sent {counts['sent']} this morning. Every customer due a card now has theirs."
    extra = [f"{counts[k]} {k}" for k in ('refused', 'opted out', 'no chat') if counts[k]]
    if extra:
        body += f" ({', '.join(extra)}.)"
    owner_line.tell(OwnerMessage.ANSWER, body, key=f'year-cards:{today.isoformat()}')
    return counts
