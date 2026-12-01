"""
A receipt WhatsApp wouldn't deliver goes by SMS (1 Dec 2026).

Mr. Abraham Darkwa paid GHS 32.00 and his receipt came back from WhatsApp as
"131026: Message undeliverable" (no WhatsApp on that number, or an app too
old to receive it). Nothing told anyone, and he got nothing. Now, when
WhatsApp reports a receipt failed, the customer gets the same facts by text
message, once, and the team sees a note in the chat saying so.
"""
import logging

logger = logging.getLogger(__name__)

NOTE_START = "WhatsApp couldn't deliver receipt "


def text_for(receipt, name):
    from apps.communications.services.templates import hello_name
    return (f'Hello {hello_name(name)}, Farhat Printing Press has received GHS {receipt.amount_paid:,.2f} '
            f'from you (receipt {receipt.receipt_number}). Thank you for choosing Farhat.')


def after_whatsapp_failed(message_id):
    """
    The SMS for a failed receipt message: True when it went, False when it
    didn't or wasn't needed (not a receipt, already sent, no number).
    """
    from apps.communications.models import Message
    from apps.communications.services.names import for_job
    from apps.finance.models import Receipt
    from apps.storefront.services.sms import send_sms

    message = Message.objects.select_related('conversation').filter(pk=message_id).first()
    if message is None or message.kind != 'receipt' or message.status != Message.FAILED:
        return False
    number = (message.media_name or '').rsplit('.', 1)[0]
    receipt = Receipt.objects.select_related('job').filter(receipt_number=number).first() if number else None
    if receipt is None:
        return False
    chat = message.conversation
    if chat.messages.filter(is_internal_note=True, body__startswith=f'{NOTE_START}{receipt.receipt_number}').exists():
        return False                                    # once per receipt
    phone = receipt.customer_phone or chat.contact_phone
    typed = receipt.customer_name or ''
    name = for_job(receipt.job, fallback='' if '(WhatsApp' in typed else typed.split(' (')[0]) if receipt.job_id else ''
    sent = bool(phone) and send_sms(phone, text_for(receipt, name), kind='receipt')
    Message.objects.create(
        conversation=chat, direction=Message.OUTBOUND, channel=Message.SYSTEM,
        message_type=Message.NOTE, is_internal_note=True,
        body=(f'{NOTE_START}{receipt.receipt_number} ({message.error or "no reason given"}). '
              + ('It went by SMS instead.' if sent else "The SMS didn't go either: print it for them.")))
    logger.info('Receipt %s failed on WhatsApp; SMS %s', receipt.receipt_number, 'sent' if sent else 'not sent')
    return sent
