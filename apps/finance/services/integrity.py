"""
The day's checks (7 Dec 2026): what stood out, on the owner's line at close.

From the security review: most of the signs of money going missing were
already recorded and nobody looked at them together. Each section is one
pattern, named by person, and only shown when there is something to see:

- jobs cancelled before they were paid (work done off the books starts here);
- customers' files opened and nothing made of them (Octos's 30-minute nudge);
- drawers that didn't balance, and petty cash taken;
- wallet credit added or spent (change kept for a customer);
- price cuts, and changes to the price list;
- an existing customer's phone number changed (receipts then go elsewhere);
- customers' files deleted;
- MoMo payments with no reference, or a reference used before.

Nothing here accuses anyone: one cancellation is ordinary, the same name
every evening is a question. gather() is also what Octos reads when he asks
on his line ("anything odd today?").
"""
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.utils import timezone

MOMO_LOOKBACK_DAYS = 90
MOST = 6                     # lines per section before "and N more"


def _ghs(amount):
    return f'GHS {Decimal(str(amount or 0)):,.2f}'


def _name(user):
    if user is None:
        return 'Octos'
    return (getattr(user, 'first_name', '') or getattr(user, 'email', '') or 'Someone').strip()


def _clock(moment):
    return timezone.localtime(moment).strftime('%H:%M').lstrip('0') if moment else ''


def _day_bounds(day):
    start = timezone.make_aware(datetime.combine(day, time.min))
    return start, start + timedelta(days=1)


def _ref(job_number):
    from apps.communications.assistant.tools import _ref as short
    return short(job_number or '')


def gather(day=None):
    """One day's checks, as plain data: {section: [rows]}, empty sections left out."""
    day = day or timezone.localdate()
    start, end = _day_bounds(day)
    found = {
        'cancelled': _cancelled(start, end),
        'opened_no_job': _opened_no_job(start, end),
        'drawers': _drawers(day),
        'petty_cash': _petty_cash(day),
        'wallet': _wallet(start, end),
        'price_cuts': _price_cuts(start, end),
        'price_list': _price_list(start, end),
        'numbers_changed': _numbers_changed(start, end),
        'files_deleted': _files_deleted(start, end),
        'momo': _momo(start, end),
    }
    return {'day': day.isoformat(), **{k: v for k, v in found.items() if v}}


def _cancelled(start, end):
    from apps.jobs.models import Job, JobStatusLog
    rows = []
    logs = (JobStatusLog.objects.filter(to_status=Job.CANCELLED, transitioned_at__gte=start, transitioned_at__lt=end)
            .select_related('job', 'job__intake_by', 'actor').order_by('transitioned_at'))
    for log in logs:
        job = log.job
        if (job.amount_paid or 0) > 0:
            continue                                     # refunds are another matter
        rows.append({'job': _ref(job.job_number), 'what': job.title or '', 'amount': _ghs(job.estimated_cost),
                     'taken_by': _name(job.intake_by), 'taken_at': _clock(job.created_at),
                     'cancelled_by': _name(log.actor), 'cancelled_at': _clock(log.transitioned_at),
                     'own': job.intake_by_id is not None and job.intake_by_id == log.actor_id,
                     'why': (log.notes or '')[:80]})
    return rows


def _opened_no_job(start, end):
    from apps.accounts.models import CustomUser
    from apps.spine import kinds
    from apps.spine.models import Event
    looked = Counter()
    for payload in (Event.objects.filter(kind=kinds.OCTOS_FLAGGED_QUIET, occurred_at__gte=start,
                                         occurred_at__lt=end).values_list('payload', flat=True)):
        who = (payload or {}).get('looked')
        if who:
            looked[who] += 1
    people = CustomUser.objects.in_bulk(list(looked))
    return [{'person': _name(people.get(pk)), 'chats': n} for pk, n in looked.most_common()]


def _drawers(day):
    from apps.finance.models import CashierFloat
    rows = []
    for till in (CashierFloat.objects.filter(daily_sheet__date=day).exclude(variance=0)
                 .select_related('cashier', 'daily_sheet__branch')):
        rows.append({'cashier': _name(till.cashier), 'off_by': _ghs(till.variance),
                     'short': till.variance < 0, 'note': (till.variance_notes or '')[:80]})
    return rows


def _petty_cash(day):
    from apps.finance.models import PettyCash
    rows = []
    for spent in PettyCash.objects.filter(daily_sheet__date=day).select_related('recorded_by', 'approved_by'):
        rows.append({'by': _name(spent.recorded_by or spent.approved_by), 'amount': _ghs(spent.amount),
                     'for': (spent.purpose or '')[:60]})
    return rows


def _wallet(start, end):
    from apps.finance.models import CustomerWalletTransaction as W
    rows = []
    for t in (W.objects.filter(created_at__gte=start, created_at__lt=end,
                               transaction_type__in=[W.TransactionType.CREDIT_ADDED, W.TransactionType.REDEEMED_JOB])
              .select_related('customer', 'recorded_by', 'job').order_by('created_at')):
        rows.append({'by': _name(t.recorded_by), 'customer': t.customer.display_name,
                     'added': t.transaction_type == W.TransactionType.CREDIT_ADDED, 'amount': _ghs(t.amount),
                     'job': _ref(getattr(t.job, 'job_number', ''))})
    return rows


def _price_cuts(start, end):
    from apps.jobs.models import Job
    rows = []
    for job in (Job.objects.filter(updated_at__gte=start, updated_at__lt=end, discount_amount__gt=0)
                .select_related('discount_by').order_by('updated_at')):
        rows.append({'by': _name(job.discount_by), 'job': _ref(job.job_number), 'cut': _ghs(job.discount_amount),
                     'now': _ghs(job.estimated_cost), 'why': (job.discount_reason or '')[:60]})
    return rows


def _price_list(start, end):
    from apps.spine import kinds
    from apps.spine.models import Event
    rows = []
    for e in (Event.objects.filter(kind=kinds.PRICE_CHANGED, occurred_at__gte=start, occurred_at__lt=end)
              .select_related('actor_user').order_by('occurred_at')):
        p = e.payload or {}
        rows.append({'by': _name(e.actor_user), 'service': p.get('service', ''), 'was': p.get('was', ''),
                     'now': p.get('now', ''), 'at': _clock(e.occurred_at)})
    return rows


def _numbers_changed(start, end):
    from apps.customers.models import CustomerEditLog
    rows = []
    for log in (CustomerEditLog.objects.filter(changed_at__gte=start, changed_at__lt=end,
                                               field_name__in=['phone', 'contact_phone', 'contact_person'])
                .exclude(old_value='').select_related('customer', 'changed_by').order_by('changed_at')):
        rows.append({'by': _name(log.changed_by), 'customer': log.customer.display_name,
                     'was': log.old_value[-4:], 'now': log.new_value[-4:] if log.new_value else 'none'})
    return rows


def _files_deleted(start, end):
    from apps.communications.models import Message
    counts = defaultdict(Counter)
    for name, why in (Message.objects.filter(file_deleted_at__gte=start, file_deleted_at__lt=end,
                                             file_deleted_by__isnull=False)
                      .values_list('file_deleted_by__first_name', 'file_delete_reason')):
        counts[name or 'Someone'][why or 'no reason'] += 1
    return [{'by': who, 'files': sum(why.values()), 'why': ', '.join(f'{w} ({n})' for w, n in why.most_common(3))}
            for who, why in sorted(counts.items(), key=lambda kv: -sum(kv[1].values()))]


def _momo(start, end):
    from apps.finance.models import Receipt
    rows = []
    today = Receipt.objects.filter(created_at__gte=start, created_at__lt=end, payment_method='MOMO', is_void=False)
    blank = today.filter(momo_reference='').count()
    if blank:
        rows.append({'problem': 'no reference', 'count': blank})
    since = start - timedelta(days=MOMO_LOOKBACK_DAYS)
    for ref in set(today.exclude(momo_reference='').values_list('momo_reference', flat=True)):
        uses = list(Receipt.objects.filter(momo_reference=ref, created_at__gte=since, is_void=False)
                    .select_related('cashier', 'job').order_by('created_at'))
        if len(uses) > 1:
            rows.append({'problem': 'used before', 'reference': ref, 'count': len(uses),
                         'cashiers': sorted({_name(u.cashier) for u in uses}),
                         'jobs': [_ref(getattr(u.job, 'job_number', '')) for u in uses]})
    return rows


# ── In words, for his line ─────────────────────────────────────────────────

def _more(lines, rows):
    if len(rows) > MOST:
        lines.append(f'  …and {len(rows) - MOST} more')


def words(found):
    day = datetime.fromisoformat(found['day']).date()
    head = f"🔎 *The day's checks*, {day:%a %d %b}"
    sections = [k for k in found if k != 'day']
    if not sections:
        return f'{head}\nNothing stood out today ✅'
    lines = [head]
    if 'cancelled' in found:
        rows = found['cancelled']
        lines.append(f'\n*Cancelled before payment* ({len(rows)})')
        for r in rows[:MOST]:
            who = (f"{r['cancelled_by']}, own job" if r['own'] else
                   f"taken by {r['taken_by']}, cancelled by {r['cancelled_by']}")
            lines.append(f"• {r['job']} {r['what'][:24]} {r['amount']}: {who} "
                         f"({r['taken_at']} to {r['cancelled_at']})")
        _more(lines, rows)
    if 'opened_no_job' in found:
        lines.append('\n*Files opened, nothing made of them after 30 min*')
        lines += [f"• {r['person']}: {r['chats']} chat{'s' if r['chats'] > 1 else ''}"
                  for r in found['opened_no_job'][:MOST]]
    if 'drawers' in found:
        lines.append("\n*Drawers that didn't balance*")
        for r in found['drawers'][:MOST]:
            note = f" ({r['note']})" if r['note'] else ' (no note)'
            lines.append(f"• {r['cashier']}: {'short' if r['short'] else 'over'} {r['off_by'].replace('-', '')}{note}")
    if 'petty_cash' in found:
        lines.append('\n*Petty cash*')
        lines += [f"• {r['amount']} by {r['by']}: {r['for']}" for r in found['petty_cash'][:MOST]]
        _more(lines, found['petty_cash'])
    if 'wallet' in found:
        lines.append('\n*Wallet credit*')
        lines += [f"• {r['by']} {'added' if r['added'] else 'spent'} {r['amount']} "
                  f"{'for' if r['added'] else 'of'} {r['customer']}" + (f" ({r['job']})" if r['job'] else '')
                  for r in found['wallet'][:MOST]]
        _more(lines, found['wallet'])
    if 'price_cuts' in found:
        lines.append('\n*Price cuts*')
        lines += [f"• {r['by']}: {r['cut']} off {r['job']}" + (f" ({r['why']})" if r['why'] else '')
                  for r in found['price_cuts'][:MOST]]
        _more(lines, found['price_cuts'])
    if 'price_list' in found:
        lines.append('\n*Price list changed*')
        lines += [f"• {r['by']} at {r['at']}: {r['service']}, {r['was']} to {r['now']}"
                  for r in found['price_list'][:MOST]]
        _more(lines, found['price_list'])
    if 'numbers_changed' in found:
        lines.append("\n*A customer's number changed*")
        lines += [f"• {r['by']}: {r['customer']}, …{r['was']} to …{r['now']}" for r in found['numbers_changed'][:MOST]]
        _more(lines, found['numbers_changed'])
    if 'files_deleted' in found:
        lines.append("\n*Customers' files deleted*")
        lines += [f"• {r['by']}: {r['files']} ({r['why']})" for r in found['files_deleted'][:MOST]]
    if 'momo' in found:
        lines.append('\n*MoMo to check against the statement*')
        for r in found['momo']:
            if r['problem'] == 'no reference':
                lines.append(f"• {r['count']} MoMo payment{'s' if r['count'] > 1 else ''} with no reference")
            else:
                lines.append(f"• Reference {r['reference']} used {r['count']} times "
                             f"({', '.join(r['jobs'])}; {', '.join(r['cashiers'])})")
    return '\n'.join(lines)


def send(day=None):
    """The day's checks to the owner's line, once a day."""
    from apps.communications.models import OwnerMessage
    from apps.communications.services import owner_line
    found = gather(day)
    return owner_line.tell(OwnerMessage.CLOSE, words(found), key=f"integrity:{found['day']}")
