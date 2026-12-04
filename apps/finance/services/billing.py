"""
Bill it: pay later (3 Dec 2026).

Mr. Dwumfour's company had its work done; Khofi converted the proforma to a
job "on credit", and the cashier had no way to put it on account: the only
way money could be owed in Octos was a quote converted and paid at the
counter. Another company, known to us, had work done and was too busy to
pick it up and pay. Both are work that goes out now and is paid later.

A bill is a credit decision, so only a branch manager or above makes it
(PROFORMA_ROLES); the cashier only takes the money when it comes. Billing:

  - marks the job done and handed over, so it is owed (owing.py): its balance
    shows in Balances, the customer's statement, who-owes and the money lens
  - takes it out of the cashier's queue (it is no longer waiting to be paid
    before collection)
  - makes the invoice (finance.Invoice, pay_later) with the due date: 7 days,
    company policy (settings.BILL_DUE_DAYS)
  - sends it to the customer on WhatsApp (in the chat, or the approved
    invoice_due message when their window is shut, else by SMS)
  - tells the owner when the customer has no credit account, with the reason

Moves no money: the money counts on the day it is paid, against the job, like
any balance (balance_service, which takes part-payments of a bill).
On the due date, if it is still unpaid, Octos reminds the customer once and
tells the owner (remind_due, daily).
"""
import logging
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

ZERO = Decimal('0.00')
DEAD = ('CANCELLED', 'VOIDED')


class CantBill(Exception):
    """Why this can't be billed, in words for the person billing it."""


def due_days():
    return int(getattr(settings, 'BILL_DUE_DAYS', 7))


def may_bill(actor):
    from apps.jobs.services.proforma_engine import PROFORMA_ROLES
    role = getattr(getattr(actor, 'role', None), 'name', '') or ''
    return bool(getattr(actor, 'is_superuser', False)) or role in PROFORMA_ROLES


def _ghs(amount):
    return f'GHS {Decimal(str(amount or 0)):,.2f}'


def open_bill(job):
    """The job's unpaid pay-later invoice, or None."""
    from apps.finance.models import Invoice
    return (Invoice.objects.filter(job=job, pay_later=True).exclude(status=Invoice.PAID)
            .order_by('-created_at').first())


def credit_room(customer, amount):
    """
    (has_account, fits, words) for billing this amount to them. With an active
    credit account the bill must fit its limit, counting what they already owe
    on unpaid bills; without one it is allowed with a reason.
    """
    from apps.finance.models import Invoice
    account = getattr(customer, 'credit_account', None) if customer is not None else None
    if account is None or account.status != 'ACTIVE':
        return False, True, 'No credit account.'
    billed = sum((inv.job.balance_due or ZERO) for inv in Invoice.objects.filter(
        job__customer=customer, pay_later=True).exclude(status=Invoice.PAID).select_related('job'))
    used = Decimal(str(account.current_balance or 0)) + billed
    left = Decimal(str(account.credit_limit or 0)) - used - Decimal(str(amount))
    if left < 0:
        return True, False, (f'Over their credit limit of {_ghs(account.credit_limit)} by {_ghs(-left)}. '
                             'It needs approval before it can be billed.')
    return True, True, f'Credit limit {_ghs(account.credit_limit)} · {_ghs(left)} left after this.'


def preview(job):
    """What the Bill it sheet shows, or the reason it can't be billed."""
    problem = ''
    try:
        _check(job)
    except CantBill as why:
        problem = str(why)
    return _sheet(job.job_number, job.customer, job.balance_due or ZERO, problem)


def preview_proforma(proforma):
    """The same sheet for "Done already: bill it" on an accepted proforma."""
    customer = proforma.customer
    problem = ''
    if not proforma.is_convertible:
        problem = (f'{proforma.proforma_number} expired on {proforma.valid_until}: record it as owed instead.'
                   if proforma.is_expired else
                   f'{proforma.proforma_number} is {proforma.get_status_display().lower()}.')
    elif customer is None:
        problem = 'A proforma without a registered customer cannot be billed.'
    elif not customer.contact_phone:
        problem = f'{customer.display_name} has no number to send the invoice to.'
    return _sheet(proforma.proforma_number, customer, proforma.total or ZERO, problem)


def _sheet(ref, customer, amount, problem):
    has_account, fits, words = credit_room(customer, amount) if customer else (False, True, '')
    if not problem and has_account and not fits:
        problem = words
    due = timezone.localdate() + timedelta(days=due_days())
    return {
        'ref': ref,
        'bill_to': customer.display_name if customer else '',
        'phone': customer.contact_phone if customer else '',
        'amount': f'{amount:.2f}',
        'due_date': due.isoformat(),
        'due_days': due_days(),
        'credit_account': has_account,
        'credit_words': words,
        'needs_reason': not has_account,
        'problem': problem,
    }


def _check(job):
    if job.status in DEAD:
        raise CantBill(f'{job.job_number} is {job.get_status_display().lower()}.')
    if job.customer_id is None:
        raise CantBill('A walk-in job has nobody to bill. Register the customer and put the job under them first.')
    if not job.customer.contact_phone:
        raise CantBill(f'{job.customer.display_name} has no number to send the invoice to.')
    if job.payment_state == 'SETTLED' or (job.balance_due or ZERO) <= 0:
        raise CantBill('Nothing is owed on this job.')
    if open_bill(job) is not None:
        raise CantBill(f'{job.job_number} is already billed.')


def bill_later(job, actor, reason='', now=None):
    """
    Bill the job, to be paid within BILL_DUE_DAYS. Returns (invoice, sent, how).
    Raises CantBill or PermissionError. The bill is recorded first; sending it
    to the customer and telling the owner come after, so a WhatsApp hiccup
    never undoes a bill.
    """
    billed = _bill(job, actor, reason, now)
    return billed[0], *deliver(*billed)


def deliver(invoice, has_account, by, reason):
    """After a bill is recorded: send it, and tell the owner if there's no account. (sent, how)."""
    sent, how = send_invoice(invoice)
    if not has_account:
        _tell_owner_billed(invoice, by, reason)
    return sent, how


@transaction.atomic
def _bill(job, actor, reason, now):
    from apps.finance.models import Invoice
    from apps.finance.services.invoice_service import InvoiceService
    from apps.jobs.models import Job, JobStatusLog

    if not may_bill(actor):
        raise PermissionError('Only the branch manager or the owner can bill work to be paid later.')
    job = Job.objects.select_for_update(of=('self',)).select_related('customer', 'branch').get(pk=job.pk)
    _check(job)
    customer = job.customer
    amount = job.balance_due or ZERO
    has_account, fits, words = credit_room(customer, amount)
    if has_account and not fits:
        raise CantBill(words)
    reason = ' '.join((reason or '').split())
    if not has_account and not reason:
        raise CantBill('They have no credit account: say in a line why they are paying later.')

    now = now or timezone.now()
    due = timezone.localdate(now) + timedelta(days=due_days())
    by = actor.get_full_name() if hasattr(actor, 'get_full_name') else str(actor)
    why = f'Billed to pay later by {by}, due {due:%a %d %b}.' + (f' Reason: {reason}' if reason else '')

    # The work goes out now: done and handed over, and so owed.
    moves = [(JobStatusLog.Axis.WORK, job.work_state, 'DONE'),
             (JobStatusLog.Axis.HANDOVER, job.handover_state, 'HANDED_OVER')]
    for axis, frm, to in moves:
        if frm != to:
            JobStatusLog.objects.create(job=job, axis=axis, from_status=frm or '', to_status=to,
                                        actor=actor, notes=why, transitioned_at=now)
    job.work_state = 'DONE'
    job.handover_state = 'HANDED_OVER'
    job.handed_over_at = job.handed_over_at or now
    if job.status == Job.PENDING_PAYMENT:
        job.status = Job.COMPLETE           # out of the cashier's queue
    job.notes = f'{job.notes}\n{why}'.strip() if job.notes else why
    job.save(update_fields=['work_state', 'handover_state', 'handed_over_at', 'status', 'notes', 'updated_at'])

    invoice, errors = InvoiceService.create({
        'job_id': job.pk, 'invoice_type': Invoice.TAX, 'due_date': due, 'bm_note': reason,
        'bill_to_name': customer.display_name, 'bill_to_phone': customer.contact_phone,
        'bill_to_company': customer.company_name or '', 'delivery_channel': Invoice.WHATSAPP,
    }, actor, job.branch)
    if errors:
        raise CantBill(errors[0])
    _price_as_the_job(invoice, job)
    Invoice.objects.filter(pk=invoice.pk).update(pay_later=True, status=Invoice.DRAFT, sent_at=None)
    invoice.refresh_from_db()

    from apps.core.broadcast import broadcast_invalidation
    broadcast_invalidation(job.branch.id, ['paymentQueue', 'jobs', 'jobStats', 'cashierBalances',
                                           'cashierSummary', 'proformas', 'workload'])

    return invoice, has_account, by, reason


def _price_as_the_job(invoice, job):
    """
    The bill is for what the job costs. A job with no lines (an older or
    hand-priced one) gets one line in its name at its price, so the invoice is
    never GHS 0.00.
    """
    from apps.finance.models import InvoiceLineItem
    cost = Decimal(str(job.estimated_cost or 0))
    if invoice.line_items.exists() or cost <= 0:
        return
    InvoiceLineItem.objects.create(invoice=invoice, service=None, label=(job.title or job.job_number)[:200],
                                   quantity=1, unit_price=cost, line_total=cost, position=0)
    invoice.compute_totals()
    invoice.save(update_fields=['subtotal', 'vat_amount', 'total', 'updated_at'])
    try:
        from apps.finance.pdf.invoice_pdf import _generate_invoice_pdf
        _generate_invoice_pdf(invoice)
    except Exception:
        logger.exception('Bill %s: PDF not redrawn', invoice.pk)


def _owed_words(invoice):
    """GHS 300.00, or GHS 200.00 left of GHS 300.00 when part is paid."""
    left = invoice.job.balance_due if invoice.job_id else invoice.total
    left = Decimal(str(left or 0))
    if 0 < left < invoice.total:
        return f'{_ghs(left)} left of {_ghs(invoice.total)}'
    return _ghs(invoice.total)


# ── Sending ─────────────────────────────────────────────────────────

def _pdf(invoice):
    from apps.finance.pdf.invoice_pdf import _generate_invoice_pdf
    _generate_invoice_pdf(invoice)
    with open(invoice.pdf_path, 'rb') as fh:
        return fh.read()


def _chat_and_name(customer):
    from apps.communications.services.names import name_for
    from apps.communications.services.whatsapp_outbound import chat_for_phone
    chat = chat_for_phone(customer.contact_phone, customer.display_name)
    return chat, (name_for(chat, customer) if chat is not None else '')


def invoice_words(invoice, name=''):
    hello = f'Hello {name}, here' if name else 'Hello, here'
    return (f'{hello} is your invoice from Farhat Printing Press for {invoice.bill_to_name}: '
            f'{_owed_words(invoice)}, due by {invoice.due_date:%A %d %B}. Pay at Farhat Westland by cash, '
            f'MoMo or card, quoting {invoice.invoice_number}. Thank you for choosing Farhat 🙏')


def send_invoice(invoice):
    """
    The invoice to the customer. Returns (sent, how): how is 'chat',
    'template' or 'sms'. In their WhatsApp window it goes with its PDF; with
    the window shut, as the approved invoice_due message when Meta has
    approved it; else the facts by SMS.
    """
    from apps.communications.services.templates import approved, hello_name
    from apps.communications.services.whatsapp_outbound import send_template_to, send_text, window_open
    from apps.finance.models import Invoice
    from apps.storefront.services.sms import send_sms

    customer = invoice.job.customer
    chat, name = _chat_and_name(customer)
    filename = f'{invoice.invoice_number}.pdf'
    how = None
    try:
        if chat is not None and window_open(chat):
            send_text(chat, invoice_words(invoice, name), kind='invoice', document=_pdf(invoice), filename=filename)
            how = 'chat'
        elif chat is not None and approved('invoice_due'):
            send_template_to(chat, 'invoice_due', [hello_name(name), _owed_words(invoice),
                                                   f'{invoice.due_date:%A %d %B}', invoice.invoice_number],
                             kind='invoice', document=_pdf(invoice), filename=filename)
            how = 'template'
    except Exception:
        logger.warning('Invoice %s did not go on WhatsApp', invoice.invoice_number, exc_info=True)
        how = None
    if how is None:
        how = 'sms' if send_sms(customer.contact_phone, invoice_words(invoice, name), kind='invoice') else None
    if how:
        Invoice.objects.filter(pk=invoice.pk).update(status=Invoice.SENT, sent_at=timezone.now())
    return bool(how), how or ''


def _tell_owner_billed(invoice, by, reason):
    try:
        from apps.communications.models import OwnerMessage
        from apps.communications.services import owner_line
        body = (f'🧾 *Billed, paying later*\n{invoice.bill_to_name}: {_owed_words(invoice)}, due '
                f'{invoice.due_date:%a %d %b}.\nNo credit account. {by}’s reason: _“{reason}”_')
        owner_line.tell(OwnerMessage.URGENT, body, key=f'billed:{invoice.pk}', ref=f'invoice:{invoice.pk}',
                        knock=f'{invoice.bill_to_name} was billed to pay later.')
    except Exception:
        logger.exception('Could not tell the owner about invoice %s', invoice.pk)


# ── Paid, and due ───────────────────────────────────────────────────

def settle_bills(job):
    """The job is fully paid: its pay-later invoices are paid."""
    from apps.finance.models import Invoice
    Invoice.objects.filter(job=job, pay_later=True).exclude(status=Invoice.PAID).update(status=Invoice.PAID)


def remind_due(now=None):
    """
    Daily, while the shop is open: each unpaid bill due today or before and
    not yet reminded gets one reminder to the customer and a line to the
    owner. Returns how many were reminded.
    """
    from apps.communications.assistant.counter import shop_open
    from apps.finance.models import Invoice
    now = now or timezone.now()
    if not shop_open(now):
        return 0
    count = 0
    # A bill that never reached them is reminded too: the reminder may be the first word they get.
    due = (Invoice.objects.filter(pay_later=True, status__in=[Invoice.DRAFT, Invoice.SENT], reminded_at__isnull=True,
                                  due_date__lte=timezone.localdate(now))
           .select_related('job__customer'))
    for invoice in due:
        left = invoice.job.balance_due or ZERO
        if left <= 0 or invoice.job.payment_state == 'SETTLED':
            settle_bills(invoice.job)
            continue
        Invoice.objects.filter(pk=invoice.pk).update(reminded_at=now)
        _remind_customer(invoice, left)
        _tell_owner_due(invoice, left)
        count += 1
    return count


def reminder_words(invoice, left, name=''):
    hello = f'Good morning {name} 😊' if name else 'Good morning 😊'
    part = '' if left >= invoice.total else f' ({_ghs(left)} left of {_ghs(invoice.total)})'
    return (f'{hello} A reminder that invoice {invoice.invoice_number} for {_ghs(invoice.total)}{part} from '
            'Farhat Printing Press is due today. You can pay at Farhat Westland by cash, MoMo or card. Thank you.')


def _remind_customer(invoice, left):
    from apps.communications.services.templates import approved, hello_name
    from apps.communications.services.whatsapp_outbound import send_template_to, send_text, window_open
    from apps.storefront.services.sms import send_sms
    customer = invoice.job.customer
    chat, name = _chat_and_name(customer)
    try:
        if chat is not None and window_open(chat):
            send_text(chat, reminder_words(invoice, left, name), kind='invoice_reminder')
            return 'chat'
        if chat is not None and approved('invoice_reminder'):
            send_template_to(chat, 'invoice_reminder', [hello_name(name), invoice.invoice_number, _ghs(left)],
                             kind='invoice_reminder')
            return 'template'
    except Exception:
        logger.warning('Reminder for %s did not go on WhatsApp', invoice.invoice_number, exc_info=True)
    return 'sms' if send_sms(customer.contact_phone, reminder_words(invoice, left, name), kind='invoice_reminder') else ''


def _tell_owner_due(invoice, left):
    try:
        from apps.communications.models import OwnerMessage
        from apps.communications.services import owner_line
        part = f'{_ghs(left)} left of {_ghs(invoice.total)}' if left < invoice.total else _ghs(left)
        body = (f'⏰ *Due, not paid*\n{invoice.bill_to_name} · {invoice.invoice_number} · {part}.\n'
                'I’ve reminded them.')
        owner_line.tell(OwnerMessage.URGENT, body, key=f'due:{invoice.pk}', ref=f'invoice:{invoice.pk}',
                        knock=f'{invoice.bill_to_name}’s invoice is due and unpaid.')
    except Exception:
        logger.exception('Could not tell the owner about due invoice %s', invoice.pk)
