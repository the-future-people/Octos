"""
A person opened a customer's file (11 Nov 2026).

Recorded on the spine as file.opened, once per file, with who opened it. It
discharges the visit's files obligation (no more questions about those files)
and is a presence anchor: a person has them (apps/spine/presence.py).

Only an explicit open counts, not a photo appearing in a thread someone is
looking at: the inbox's Open (?download=1), a photo looked at full size in
the photo viewer, or photos opened as one PDF (the last two from 20 Nov
2026, when opening an album never told Octos).
"""
from apps.communications.models import Message


def file_opened(message, user):
    """Record that this person opened this customer's file. Safe to call twice."""
    if message is None or message.direction != Message.INBOUND:
        return None
    from apps.spine import kinds
    from apps.spine.models import Event
    from apps.spine.recorder import record
    conversation = message.conversation
    name = getattr(user, 'full_name', '') or getattr(user, 'email', '') or 'Staff'
    event, _ = record(kinds.FILE_OPENED, actor=Event.STAFF, actor_user=user,
                      conversation=conversation, customer=conversation.customer,
                      key=f'file-opened:{message.pk}',
                      payload={'message_id': message.pk, 'file': message.media_name or ''},
                      reason=f'{name} opened {message.media_name or "the file"}.')
    return event


FOCUS_SECONDS = 120   # a real open keeps the chat in focus this long (15 Nov 2026)   # the inbox re-fetches an open chat every few seconds
RECORD_EVERY = 600      # the spine hears of it at most every 10 minutes per person


def chat_opened(conversation, user):
    """
    A person has this chat open in the inbox (14 Nov 2026). Called each time
    the inbox fetches it. Marks the chat "in focus" for a minute, in the cache,
    so the frequent fetches cost nothing; and records chat.opened on the spine
    at most every 10 minutes per person, so the record is honest without a
    row every few seconds.
    """
    from django.core.cache import cache
    from django.utils import timezone
    user_id = getattr(user, 'pk', None) or 0
    cache.set(_focus_key(conversation.pk), user_id or True, FOCUS_SECONDS)
    cache.set(_seen_key(conversation.pk), timezone.now().timestamp(), SEEN_SECONDS)
    if not cache.add(f'chat-opened-recorded:{conversation.pk}:{user_id}', True, RECORD_EVERY):
        return None
    from apps.spine import kinds
    from apps.spine.models import Event
    from apps.spine.recorder import record
    name = getattr(user, 'full_name', '') or getattr(user, 'email', '') or 'Staff'
    stamp = timezone.now().strftime('%Y%m%d%H%M')
    event, _ = record(kinds.CHAT_OPENED, actor=Event.STAFF, actor_user=user,
                      conversation=conversation, customer=conversation.customer,
                      key=f'chat-opened:{conversation.pk}:{user_id}:{stamp}',
                      reason=f'{name} had the chat open.')
    return event


def in_focus(conversation_id):
    """True while someone at Farhat has this chat open in the inbox."""
    from django.core.cache import cache
    return bool(cache.get(_focus_key(conversation_id)))


def _focus_key(conversation_id):
    return f'chat-focus:{conversation_id}'


SEEN_SECONDS = 900      # how long "a person looked at it" is remembered
REFRESH_SLACK = 25      # the inbox refreshes an open chat every 20 seconds


def seen_since(conversation_id, moment):
    """
    A person had this chat open at or after `moment` (4 Dec 2026). Being in
    focus fades 2 minutes after the inbox last refreshed, and the inbox stops
    refreshing when its window is hidden: minimised, or covered by the print
    software. Johnson, Jap, kKD'26 and Mr Freeman got Octos's question at
    exactly 2 minutes with the chat open. Having looked at it since the
    message came is what counts, whatever the window does after.
    """
    from django.core.cache import cache
    if in_focus(conversation_id):
        return True
    at = cache.get(_seen_key(conversation_id))
    return bool(at) and at >= moment.timestamp() - REFRESH_SLACK


def _seen_key(conversation_id):
    return f'chat-seen:{conversation_id}'
