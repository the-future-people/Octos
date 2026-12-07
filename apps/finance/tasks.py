import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task
def send_receipt_whatsapp(receipt_id):
    """
    The receipt on WhatsApp, drawn and sent by the worker (17 Nov 2026), so it
    goes even when the cashier has moved on. A failure is marked on the
    receipt, where it shows; staff can print it or try again.
    """
    from apps.finance.models import Receipt
    from apps.finance.receipt_engine import ReceiptEngine

    receipt = Receipt.objects.select_related('job__branch', 'daily_sheet__branch').filter(pk=receipt_id).first()
    if receipt is None:
        return
    branch = receipt.job.branch if receipt.job_id else receipt.daily_sheet.branch
    sent, reason = ReceiptEngine(branch).send_whatsapp(receipt)
    if not sent:
        logger.warning('Receipt %s not sent on WhatsApp: %s', receipt.receipt_number, reason)
        Receipt.objects.filter(pk=receipt.pk).update(whatsapp_status=Receipt.DeliveryStatus.FAILED)


@shared_task
def open_sheets():
    from django.core.management import call_command
    call_command('run_sheet_tasks', 'open')

@shared_task
def close_sheets():
    from django.core.management import call_command
    call_command('run_sheet_tasks', 'close')

@shared_task
def warn_sheets():
    from django.core.management import call_command
    call_command('run_sheet_tasks', 'warn')

@shared_task
def attendant_signoff():
    """Every 5 minutes. Octos signs off attendants past their deadline."""
    from django.core.management import call_command
    call_command('run_sheet_tasks', 'attendant_signoff')

@shared_task
def suspend_overdue():
    from django.core.management import call_command
    call_command('run_sheet_tasks', 'suspend')

@shared_task
def check_credit_due():
    from django.core.management import call_command
    call_command('check_credit_due')

@shared_task
def recovery_float_check():
    """
    Runs at 4pm daily. Creates a recovery float for any open sheet
    that has no float record yet — handles disrupted/delayed-start days
    so the cashier can always sign off normally.
    """
    from django.core.management import call_command
    call_command('recovery_float_check')


@shared_task
def prepare_weekly_filings():
    """
    Saturday evening. Builds the draft so the figures are waiting when the
    manager opens the page; submitting stays a person's act.

    A convenience, not the guarantee — the portal prepares the week itself
    on Monday if this never ran.
    """
    from django.core.management import call_command
    call_command('prepare_weekly_filings')


@shared_task
def expire_wallet_credits():
    """
    Runs once daily. Zeroes out wallet balances inactive for 6+ months,
    writing an EXPIRED CustomerWalletTransaction entry for each — never
    a silent deletion.
    """
    from django.core.management import call_command
    call_command('expire_wallet_credits')

@shared_task
def remind_due_bills():
    """Bills due today and unpaid: one reminder each (3 Dec 2026)."""
    from apps.finance.services.billing import remind_due
    return remind_due()


@shared_task
def send_integrity_report():
    """The day's checks to the owner's line (finance/services/integrity.py)."""
    from apps.finance.services.integrity import send
    send()
