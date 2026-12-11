"""
The customer behind a WhatsApp chat, for a job made at the counter (Layer 2, Step 2.4b, 11 Nov 2026).

Every job whose files came in on WhatsApp carries who it is for, even when they
never registered: the chat's own customer if it has one, else an existing
record with the same number (phone or secondary phone), else a light record
made from the chat (its number, and a first name only when the WhatsApp name
reads as one: never "The", "Osekre01" or an email, 20 Nov 2026). A chat with a username and
no number has no number to make a record from; the job is still linked to it.
"""
from django.db import transaction
from django.db.models import Q


def _digits(phone):
    return ''.join(c for c in (phone or '') if c.isdigit())


def whatsapp_number(phone):
    """
    A chat's number in full international form, or None (11 Dec 2026).

    WhatsApp's numbers always carry their country code, written as bare
    digits ("16517672006"). Read as Ghanaian, a US number lost its country
    and became +233517672006: Kevin's record and receipt had a number that
    reached no one, and "This receipt has no phone number to send it to."
    So a chat's number is read as international unless it is written the
    Ghanaian way, with a leading 0, as some older chats are.
    """
    from apps.core.phones import to_international
    raw = (phone or '').strip()
    if not raw:
        return None
    if not raw.startswith(('+', '0')):
        raw = '+' + _digits(raw)
    return to_international(raw)


def _forms(phone):
    """Every way the shop might have stored this number (apps.core.phones)."""
    from apps.core.phones import lookup_forms
    number = whatsapp_number(phone)
    return lookup_forms(number) if number else []


def _stored_form(phone):
    """The number written the way Octos keeps every number: international."""
    return whatsapp_number(phone)


def customer_for_chat(conversation):
    """(customer, created) for this chat, or (None, False) when it has no number."""
    from apps.customers.models import CustomerProfile
    if conversation.customer_id:
        return conversation.customer, False
    forms = _forms(conversation.contact_phone)
    if not forms:
        return None, False
    with transaction.atomic():
        customer = (CustomerProfile.objects
                    .filter(Q(phone__in=forms) | Q(secondary_phone__in=forms)).first())
        created = customer is None
        if created:
            from apps.communications.services.names import first_name_from
            customer = CustomerProfile.objects.create(
                phone=_stored_form(conversation.contact_phone),
                first_name=first_name_from(conversation.contact_name)[:100],
            )
        conversation.customer = customer
        conversation.save(update_fields=['customer'])
    return customer, created


def chat_label(conversation):
    """
    How a chat's person is named on a receipt or a screen: their WhatsApp name,
    with their number, or their @username when the number is hidden.
    """
    name = (conversation.contact_name or '').strip()
    username = (getattr(conversation, 'contact_username', '') or '').strip()
    if conversation.contact_phone:
        return f'{name or "WhatsApp customer"} (WhatsApp)'
    handle = f'@{username}' if username else 'number hidden'
    return f'{name or handle} (WhatsApp {handle})' if name else f'{handle} (WhatsApp)'


def chat_for(job):
    """The WhatsApp chat this job is linked to (the newest, if several), or None."""
    from apps.communications.models import Conversation
    if job is None or getattr(job, 'pk', None) is None:
        return None
    return Conversation.objects.filter(jobs=job, channel=Conversation.WHATSAPP).order_by('-pk').first()


def chat_identity(job):
    """
    (name, phone) for a job with no customer record, from the WhatsApp chat it
    is linked to, or None when it has no chat (11 Nov 2026). So a receipt for a
    WhatsApp customer is never just "Walk-in Customer": it can always be
    matched back to the person and their chat.
    """
    from apps.communications.models import Conversation
    if job is None or getattr(job, 'pk', None) is None:
        return None
    conversation = Conversation.objects.filter(jobs=job).order_by('-pk').first()
    if conversation is None:
        return None
    return chat_label(conversation), conversation.contact_phone or ''
