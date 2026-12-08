from __future__ import annotations

import logging
from typing import Optional

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

# Why a receipt can't go on WhatsApp, in words the cashier can act on.
NO_NUMBER = 'This receipt has no phone number to send it to.'
NOT_WRITTEN = (
    "This customer hasn't written to us on WhatsApp in the last 24 hours, "
    "so WhatsApp won't let us send it. Print the receipt, or ask them to "
    "send us a message first, then try again."
)
SPAM = "This number is marked as spam in the inbox, so nothing is sent to it. Print the receipt."
NOT_APPROVED = (
    "WhatsApp didn't take the receipt: the approved receipt message may not be "
    "ready yet. Print it for now."
)


def receipt_caption(name, amount):
    """The words under a receipt picture, inside or outside the 24-hour window alike."""
    from apps.communications.services.templates import hello_name
    return (f'Hello {hello_name(name)}, here is your receipt from Farhat Printing Press for '
            f'GHS {amount:,.2f}. Thank you for choosing Farhat 🙏')


class ReceiptEngine:
    """
    Generates and delivers receipts for all payment confirmations.

    Responsibilities:
    - Generate sequential receipt numbers per branch per year
    - Snapshot customer and payment details at time of issue
    - Apply VAT fields (zero until branch is GRA registered)
    - Queue WhatsApp delivery
    - Format for thermal printer (80mm)

    Rules:
    - Receipts are immutable once issued — no edits ever
    - MoMo payments require a reference number
    - POS payments require an approval code
    - Walk-in customers with no profile get a minimal snapshot
    - Receipt number sequence is atomic — no gaps, no duplicates
    """

    def __init__(self, branch) -> None:
        self.branch = branch

    # ── Issue ─────────────────────────────────────────────────────────────

    @transaction.atomic
    def issue(
        self,
        job,
        cashier,
        daily_sheet,
        payment_method: str,
        amount_paid,
        balance_due=0,
        momo_reference: str = '',
        pos_approval_code: str = '',
        customer_phone: str = '',
        company_name: str = '',
        split_legs: list = None,
    ):
        """
        Issue a receipt for a completed payment.

        Args:
            job              : Job instance payment is for
            cashier          : CustomUser confirming the payment
            daily_sheet      : DailySalesSheet the job belongs to
            payment_method   : CASH | MOMO | POS | CREDIT
            amount_paid      : Decimal amount collected
            balance_due      : Decimal balance still owed (0 if full payment)
            momo_reference   : Mandatory for MOMO payments
            pos_approval_code: Mandatory for POS payments
            customer_phone   : For walk-in customers with no profile
            company_name     : Company or sender name — optional

        Returns:
            Receipt instance

        Raises:
            ValueError: MoMo reference missing for MOMO payment
            ValueError: POS approval code missing for POS payment
        """
        from apps.finance.models import Receipt

        # ── Validate payment reference fields ─────────────────────────
        from apps.finance import payment_methods as pm

        entry      = pm.get(payment_method)
        references = {
            'momo_reference'   : momo_reference,
            'pos_approval_code': pos_approval_code,
        }
        if entry and entry.requires and not references.get(entry.requires):
            raise ValueError(
                f'A reference is mandatory for {entry.label} payments.'
            )

        # ── Customer snapshot ─────────────────────────────────────────
        customer_name, phone = self._snapshot_customer(job, customer_phone)

        # A business's or institution's job: the receipt is the
        # organisation's alone, with its name and number. Never the person
        # who ordered it, nor the rep the record was opened with.
        org = getattr(job, 'customer', None)
        if org is not None and org.customer_type in ('BUSINESS', 'INSTITUTION'):
            customer_name = org.company_name or customer_name
            phone = org.contact_phone or phone   # its rep's when it has none (30 Nov 2026)
            company_name = ''   # the name above is the company: not twice

        # ── VAT calculation ───────────────────────────────────────────
        subtotal, vat_amount, nhil_amount, getfund_amount = self._calc_vat(
            amount_paid
        )

        # ── Generate receipt number ───────────────────────────────────
        year           = timezone.now().year
        receipt_number, sequence = Receipt.generate_receipt_number(
            branch_code=self.branch.code,
            year=year,
        )

        # ── Create receipt ────────────────────────────────────────────
        receipt = Receipt.objects.create(
            job               = job,
            daily_sheet       = daily_sheet,
            cashier           = cashier,
            receipt_number    = receipt_number,
            sequence          = sequence,
            payment_method    = payment_method,
            amount_paid       = amount_paid,
            balance_due       = balance_due,
            momo_reference    = momo_reference    if payment_method != 'SPLIT' else '',
            pos_approval_code = pos_approval_code if payment_method != 'SPLIT' else '',
            customer_name     = customer_name,
            customer_phone    = phone,
            company_name      = company_name,
            subtotal          = subtotal,
            vat_rate          = self.branch.vat_rate,
            vat_amount        = vat_amount,
            nhil_amount       = nhil_amount,
            getfund_amount    = getfund_amount,
        )

        logger.info(
            'ReceiptEngine: issued %s for job %s — GHS %s',
            receipt_number,
            job.job_number,
            amount_paid,
        )

        # A new number stays on the receipt only (8 Dec 2026). The profile
        # this used to make never saved (it set full_name, which has no
        # setter), and a record named "Walk-in Customer" would only clutter
        # the customer list: the number reaches them, and the next time they
        # write to us on WhatsApp they can be registered properly.
        return receipt

    # ── WhatsApp delivery ─────────────────────────────────────────────────

    def whatsapp_refusal(self, receipt):
        """
        Why WhatsApp can't take this receipt right now, in words the cashier
        can act on; '' when it can. Quick: nothing is drawn or sent here, so
        the cashier hears at once, and the slow part goes to the worker
        (queue_whatsapp, 17 Nov 2026).
        """
        from apps.communications.models import Conversation
        from apps.communications.services.chat_customer import chat_for
        from apps.core.phones import to_international

        # A shut window is no longer a refusal (21 Nov 2026): the approved
        # receipt message (receipt_ready) reaches them, even if they never wrote.
        if receipt.customer_phone:
            if not to_international(receipt.customer_phone):
                return NO_NUMBER
            spam = Conversation.objects.filter(
                channel=Conversation.WHATSAPP, branch__isnull=True, status=Conversation.SPAM,
                contact_phone=to_international(receipt.customer_phone)).exists()
            return SPAM if spam else ''
        chat = chat_for(receipt.job)
        if chat is None:
            return NO_NUMBER
        return SPAM if chat.status == Conversation.SPAM else ''

    def queue_whatsapp(self, receipt):
        """
        Send the receipt on WhatsApp in the background (17 Nov 2026): it goes
        whatever the cashier does next, closing the receipt included. Returns
        (queued, reason): a reason when it can't go, said straight away.
        """
        from django.db import transaction
        from apps.finance.tasks import send_receipt_whatsapp

        reason = self.whatsapp_refusal(receipt)
        if reason:
            return False, reason
        transaction.on_commit(lambda: send_receipt_whatsapp.delay(receipt.pk))
        return True, ''

    def send_whatsapp(self, receipt):
        """
        The receipt on WhatsApp. Returns (sent, reason).

        WhatsApp lets a business send a free message only to someone who
        wrote to it in the last 24 hours. Inside that window the receipt goes
        as a picture with a caption, as before. Outside it, or to a customer
        who never wrote (21 Nov 2026), it goes as the approved receipt
        message, receipt_ready, with the picture on top, the way Uber and
        Bolt reach you.

        SENT here means handed to WhatsApp. Whether it arrived shows on
        the customer's conversation (delivered, read). A receipt never
        falls back to SMS: see NO_SMS_FALLBACK in whatsapp_outbound.
        """
        from apps.communications.services.chat_customer import chat_for
        from apps.communications.services.whatsapp_outbound import (
            chat_for_phone, send_template_to, try_send_text, try_send_to, window_open)
        from apps.finance.models import Receipt

        # No number: a customer writing from a WhatsApp username (14 Nov 2026).
        # The job's own chat still reaches them, by their WhatsApp user id.
        chat = None
        if not receipt.customer_phone:
            chat = chat_for(receipt.job)
            if chat is None:
                return False, NO_NUMBER

        # Formatting first, on its own: a receipt that can't be written out
        # (one with no job, say) must not be reported as WhatsApp being down.
        try:
            text = self._format_whatsapp_message(receipt)
        except Exception:
            logger.exception(
                'ReceiptEngine: receipt %s could not be formatted for WhatsApp',
                receipt.receipt_number,
            )
            return False, "This receipt couldn't be prepared for WhatsApp. Print it instead."

        # The receipt as a picture, in Farhat's colours (13 Nov 2026), with a
        # one-line caption. If it can't be drawn, the text receipt goes
        # instead: a customer never gets nothing.
        image, caption, name = None, text, ''
        try:
            from apps.finance.services.receipt_image import receipt_data, render
            data = receipt_data(receipt)
            image = render(data)
            name = data.get('first_name') or ''
            # The same words as the approved template (23 Nov 2026): Emmanuel's
            # receipt said "Hello Emmanuel … for GHS 35.00", Hermann's the
            # shorter caption with no amount. No receipt number: a long digit
            # run becomes a phone link, an amount with "GHS" doesn't.
            caption = receipt_caption(name, receipt.amount_paid)
        except Exception:
            logger.exception(
                'ReceiptEngine: receipt %s picture could not be drawn; sending the text receipt',
                receipt.receipt_number,
            )
            image, caption = None, text

        # The window shut, or they never wrote: the approved receipt message.
        target = chat if chat is not None else chat_for_phone(receipt.customer_phone, receipt.customer_name)
        if target is not None and not window_open(target):
            if image is None:
                return False, NOT_WRITTEN
            from apps.communications.services.templates import hello_name
            try:
                send_template_to(target, 'receipt_ready',
                                 [hello_name(name), f'GHS {receipt.amount_paid:,.2f}'],
                                 kind='receipt', image=image, filename=f'{receipt.receipt_number}.png')
            except Exception:
                logger.warning('ReceiptEngine: receipt %s template was refused', receipt.receipt_number,
                               exc_info=True)
                return False, NOT_APPROVED
            receipt.whatsapp_status = Receipt.DeliveryStatus.SENT
            receipt.whatsapp_sent_at = timezone.now()
            receipt.save(update_fields=['whatsapp_status', 'whatsapp_sent_at'])
            return True, ''

        try:
            if chat is not None:
                message = try_send_to(chat, caption, kind='receipt',
                                      image=image, filename=f'{receipt.receipt_number}.png')
            else:
                message = try_send_text(
                    receipt.customer_phone, caption, kind='receipt',
                    image=image, filename=f'{receipt.receipt_number}.png',
                )
        except Exception:
            logger.exception(
                'ReceiptEngine: WhatsApp receipt %s could not be queued',
                receipt.receipt_number,
            )
            return False, "WhatsApp couldn't be reached just now. Try again, or print the receipt."

        if message is None:
            return False, NOT_WRITTEN

        receipt.whatsapp_status = Receipt.DeliveryStatus.SENT
        receipt.whatsapp_sent_at = timezone.now()
        receipt.save(update_fields=['whatsapp_status', 'whatsapp_sent_at'])
        return True, ''
    # ── Thermal print format ──────────────────────────────────────────────

    def format_thermal(self, receipt) -> str:
        """
        Format receipt as plain text for 80mm thermal printer.
        Monospace layout — 42 characters wide.
        Line items are tabulated downward, one per row.
        VAT lines always shown (0.00 when not registered).
        """
        W     = 42
        SEP   = '-' * W
        THICK = '=' * W

        def centre(text: str) -> str:
            return text.center(W)

        def row(label: str, value: str) -> str:
            gap = W - len(label) - len(value)
            return f"{label}{' ' * max(gap, 1)}{value}"

        branch = self.branch
        job    = receipt.job
        lines: list[str] = []

        # ── Header ────────────────────────────────────────────────────
        lines += [
            centre('FARHAT PRINTING PRESS'),
            centre(branch.name),
            centre(branch.address[:W] if branch.address else ''),
            centre(branch.phone or ''),
            THICK,
            centre('RECEIPT'),
            SEP,
        ]

        # ── Receipt meta ──────────────────────────────────────────────
        lines += [
            row('Receipt No:', receipt.receipt_number),
            row('Date:', receipt.created_at.strftime('%d/%m/%Y %I:%M %p')),
            row(
                'Cashier:',
                receipt.cashier.full_name if receipt.cashier else 'Paid online',
            ),
            SEP,
        ]

        # ── Customer ──────────────────────────────────────────────────
        lines.append(row('Customer:', receipt.customer_name or 'Walk-in'))
        # A business account already reads as the business on the customer
        # line, so printing the same name twice adds nothing.
        if receipt.company_name and receipt.company_name != receipt.customer_name:
            lines.append(row('Company:', receipt.company_name))
        from apps.core.phones import display as _display_phone
        org = receipt.job.customer if receipt.job_id else None
        if org is not None and org.customer_type in ('BUSINESS', 'INSTITUTION') and org.address:
            lines.append(row('Address:', org.address[:32]))
        lines.append(row('Phone:', _display_phone(receipt.customer_phone) if receipt.customer_phone else '—'))
        lines.append(SEP)

        # ── Job details ───────────────────────────────────────────────
        lines += [
            row('Job No:', job.job_number),
            row('Type:', job.job_type or '—'),
            SEP,
        ]

        # ── Line items — tabulated downward ───────────────────────────
        # Items, numbered and described one way everywhere (13 Nov 2026):
        # jobs/services/item_lines.py, shared with the payment modal.
        from apps.jobs.services.item_lines import thermal as thermal_items
        item_rows = thermal_items(job.line_items.select_related('service').order_by('position'), W)
        if item_rows:
            lines.extend(item_rows)
        else:
            lines.append(row('Service:', job.title[:30] if job.title else '—'))

        # What they saved: the bulk price and any discount (17 Nov 2026).
        from apps.jobs.services.savings import savings
        saved = savings(job)
        if saved:
            lines.append(SEP)
            lines.append(row('List price:', f"GHS {saved['list']}"))
            if saved['bulk']:
                lines.append(row('Bulk price:', f"-GHS {saved['bulk']}"))
            if saved['discount']:
                lines.append(row('Discount:', f"-GHS {saved['discount']}"))
            lines.append(row('Price:', f"GHS {saved['total']}"))

        lines.append(SEP)

        # ── Payment ───────────────────────────────────────────────────
        split_legs = receipt.payment_legs.all().order_by('sequence')

        if split_legs.exists():
            lines.append(row('Payment Method:', 'SPLIT'))
            lines.append(SEP)
            for leg in split_legs:
                method_label = dict(leg.Method.choices).get(leg.payment_method, leg.payment_method)
                lines.append(row(f"{method_label}:", f"GHS {float(leg.amount):,.2f}"))
                if leg.momo_reference:
                    lines.append(row('  MoMo Ref:', leg.momo_reference))
                if leg.pos_approval_code:
                    lines.append(row('  POS Code:', leg.pos_approval_code))
        else:
            lines.append(row('Payment Method:', receipt.get_payment_method_display()))
            if receipt.momo_reference:
                lines.append(row('MoMo Ref:', receipt.momo_reference))
            if receipt.pos_approval_code:
                lines.append(row('POS Code:', receipt.pos_approval_code))

        lines.append(SEP)

        # ── Amounts — VAT always shown ────────────────────────────────
        lines.append(row('Subtotal:', f"GHS {float(receipt.subtotal):,.2f}"))
        lines.append(row(
            f"VAT ({receipt.vat_rate}%):",
            f"GHS {float(receipt.vat_amount):,.2f}"
        ))
        lines.append(row('NHIL:', f"GHS {float(receipt.nhil_amount):,.2f}"))
        lines.append(row('GetFund:', f"GHS {float(receipt.getfund_amount):,.2f}"))

        lines += [
            THICK,
            row('AMOUNT PAID:', f"GHS {float(receipt.amount_paid):,.2f}"),
        ]

        if float(receipt.balance_due) > 0:
            lines.append(row('BALANCE DUE:', f"GHS {float(receipt.balance_due):,.2f}"))

        if saved:
            lines.append(centre(f"YOU SAVED GHS {saved['saved']}"))
        lines += [
            THICK,
            centre('Thank you for choosing Farhat!'),
            centre('Keep this receipt for your records.'),
            '',
        ]

        # ── Floor work: when it will be ready, and where to follow it ──
        # Only production and design that have joined the line. The PIN
        # is never printed: paper is left on counters; it goes to the
        # customer's phone when the job is ready.
        if job.job_type in ('PRODUCTION', 'DESIGN') and job.estimated_ready_at:
            from django.utils import timezone
            from apps.storefront.models import OnlineOrder
            from apps.storefront.services.messages import STOREFRONT
            at = timezone.localtime(job.estimated_ready_at)
            day = 'TODAY' if at.date() == timezone.localdate() else at.strftime('%a %d %b').upper()
            lines.append(SEP)
            lines.append(row('READY ABOUT', f"{at.strftime('%I:%M %p').lstrip('0')} {day}"))
            if job.balance_due:
                lines.append(row('BALANCE ON COLLECTION', f"GHS {float(job.balance_due):,.2f}"))
            order = OnlineOrder.objects.filter(job=job).only('short_code').first()
            if order and order.short_code:
                link = f"{STOREFRONT}/t/{order.short_code}".replace('https://', '')
                lines.append('Follow it:')
                lines.append(f"  {link[:W - 2]}")
            lines += [
                'Your collection PIN will be sent to',
                'your phone when it is ready.',
            ]
        return '\n'.join(lines)

    def _format_whatsapp_message(self, receipt) -> str:
        """
        Format receipt as a WhatsApp message.
        Concise, readable on a phone screen.
        """
        job    = receipt.job
        branch = self.branch

        lines = [
            f"*FARHAT PRINTING PRESS*",
            f"_{branch.name}_",
            f"",
            f"*Receipt:* {receipt.receipt_number}",
            f"*Date:* {receipt.created_at.strftime('%d/%m/%Y %I:%M %p')}",
            f"",
            f"*Job:* {job.job_number}",
        ]

        # Line items
        # The same numbered items as the printed receipt (13 Nov 2026).
        from apps.jobs.services.item_lines import whatsapp as whatsapp_items
        item_rows = whatsapp_items(job.line_items.select_related('service').order_by('position'))
        if item_rows:
            lines.append("*Services:*")
            lines.extend(item_rows)
        else:
            lines.append(f"*Service:* {job.title}")

        from apps.jobs.services.savings import savings
        saved = savings(job)
        if saved:
            lines.append(f"")
            lines.append(f"List price: GHS {saved['list']}")
            if saved['bulk']:
                lines.append(f"Bulk price: -GHS {saved['bulk']}")
            if saved['discount']:
                lines.append(f"Discount: -GHS {saved['discount']}")
            lines.append(f"*You saved GHS {saved['saved']}* 🎉")

        lines += [
            f"",
            f"*Amount Paid:* GHS {float(receipt.amount_paid):,.2f}",
        ]

        if float(receipt.balance_due) > 0:
            lines.append(f"*Balance Due:* GHS {float(receipt.balance_due):,.2f}")

        lines += [
            f"*Payment:* {receipt.get_payment_method_display()}",
        ]

        if receipt.company_name and receipt.company_name != receipt.customer_name:
            lines.append(f"*Company:* {receipt.company_name}")

        lines += [
            f"",
            f"Thank you for your patronage! 🙏",
        ]

        return '\n'.join(lines)

    # ── Internal helpers ──────────────────────────────────────────────────

    def _snapshot_customer(self, job, walk_in_phone: str) -> tuple[str, str]:
        """
        Return (customer_name, phone) for the receipt snapshot.
        Falls back to walk-in details if no customer profile.

        Business accounts are named by the business, never the individual
        who happened to come in. A representative may leave the company or
        be replaced, and the receipt records who owes the money — which is
        the business. display_name already resolves this: company_name for
        a business, the person's name otherwise.
        """
        if job.customer:
            return (
                job.customer.display_name or 'Customer',
                getattr(job.customer, 'contact_phone', '') or walk_in_phone,
            )
        # A number typed at the till for a walk-in job (8 Dec 2026): a
        # customer we already know is named on the receipt and linked to the
        # job; a new number goes as a walk-in.
        known = self._known_customer(walk_in_phone)
        if known is not None:
            job.customer = known
            job.save(update_fields=['customer', 'updated_at'])
            return known.display_name or 'Customer', known.contact_phone or walk_in_phone
        # No record, but the job is linked to a WhatsApp chat (11 Nov 2026):
        # the chat names them, so the receipt can always be matched to the
        # person and their chat, never just "Walk-in Customer".
        from apps.communications.services.chat_customer import chat_identity
        who = chat_identity(job)
        if who is not None:
            return who[0], who[1] or walk_in_phone
        return 'Walk-in Customer', walk_in_phone

    def _calc_vat(self, amount) -> tuple:
        """
        Calculate VAT breakdown.
        Returns (subtotal, vat_amount, nhil_amount, getfund_amount).
        All zero until branch is VAT registered.
        """
        if not self.branch.vat_registered:
            return amount, 0, 0, 0

        vat_rate       = float(self.branch.vat_rate) / 100
        nhil_rate      = float(self.branch.nhil_rate) / 100
        getfund_rate   = float(self.branch.getfund_rate) / 100
        total_rate     = 1 + vat_rate + nhil_rate + getfund_rate

        subtotal       = round(float(amount) / total_rate, 2)
        vat_amount     = round(subtotal * vat_rate, 2)
        nhil_amount    = round(subtotal * nhil_rate, 2)
        getfund_amount = round(subtotal * getfund_rate, 2)

        return subtotal, vat_amount, nhil_amount, getfund_amount

    @staticmethod
    def _known_customer(phone):
        """The customer this number belongs to, in any stored form, or None."""
        if not phone:
            return None
        from apps.customers.models import CustomerProfile
        from apps.customers.selectors import get_customer_by_phone
        try:
            return get_customer_by_phone(phone=phone)
        except (CustomerProfile.DoesNotExist, Exception):
            return None

    def add_number(self, receipt, phone):
        """
        A number for a receipt that had none, or a corrected one, typed on
        the receipt screen (8 Dec 2026). Known customers are named and linked
        to a walk-in job. Returns '' or why the number won't do.
        """
        from apps.core.phones import to_international
        if not to_international(phone or ''):
            return 'That number doesn\'t look right. Type the 10 digits, starting with 0.'
        update = ['customer_phone']
        receipt.customer_phone = phone
        job = receipt.job
        if job is not None and job.customer_id is None:
            known = self._known_customer(phone)
            if known is not None:
                job.customer = known
                job.save(update_fields=['customer', 'updated_at'])
                receipt.customer_name = known.display_name or receipt.customer_name
                receipt.customer_phone = known.contact_phone or phone
                update.append('customer_name')
        receipt.save(update_fields=update)
        return ''

    # ── Class-level convenience ───────────────────────────────────────────

    @classmethod
    def issue_for_job(cls, job, cashier, daily_sheet, **kwargs):
        """Shorthand: ReceiptEngine.issue_for_job(job, cashier, sheet, ...)"""
        return cls(job.branch).issue(
            job=job,
            cashier=cashier,
            daily_sheet=daily_sheet,
            **kwargs,
        )