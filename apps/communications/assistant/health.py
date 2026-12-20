"""
The AI account's health: the owner hears at once when Octos can't think.

On 19 Dec 2026 the Anthropic credit ran out at 16:44. For the next hour and
a half every customer got "Let me check that with the team" and was handed
to a person, and the owner found out from the chats. Now the first call
refused for the account itself (no credit, or a key Anthropic won't take)
tells the owner on WhatsApp, again every 3 hours while it lasts, and the
first call that works afterwards says Octos is answering again.

Every call to the model goes through create(), so the customer chats, the
owner's line and the Can-Do Sandbox are all watched. An ordinary failure
(a bad request from one chat, an overloaded moment) tells no one: only a
problem with the account stops every chat at once.
"""

import logging
from datetime import datetime, timedelta

from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)

DOWN = 'ai-health:down'            # when the account first refused, kept until a call works
TOLD = 'ai-health:told'            # the owner was told within the last REMIND
REMIND = timedelta(hours=3)
DOWN_FOR = 60 * 60 * 24 * 7        # how long the down mark is kept with no call at all

CREDIT, KEY = 'credit', 'key'

SAY = {
    CREDIT: ("Octos can't answer customers: the Anthropic credit has run out. Each customer gets "
             "\"Let me check that with the team\" and is handed to the team until it's topped up.\n"
             "Top up at console.anthropic.com, in Plans & Billing."),
    KEY: ("Octos can't answer customers: Anthropic refused the API key ({detail}). Each customer gets "
          "\"Let me check that with the team\" and is handed to the team.\n"
          "Check ANTHROPIC_API_KEY on Railway, on web and worker."),
}


def problem(exc):
    """'credit' or 'key' when the account itself is refused, else None."""
    import anthropic
    if isinstance(exc, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return KEY
    if isinstance(exc, anthropic.BadRequestError) and 'credit balance' in str(exc).lower():
        return CREDIT
    return None


def create(client, **kwargs):
    """client.messages.create, watched: a refused account is told to the owner, a recovery too."""
    try:
        response = client.messages.create(**kwargs)
    except Exception as exc:
        try:
            refused(exc)
        except Exception:
            logger.exception('Could not tell the owner the AI account was refused')
        raise
    try:
        working()
    except Exception:
        logger.exception('Could not tell the owner the AI is working again')
    return response


def refused(exc, now=None):
    """Mark the account down and tell the owner, at most every 3 hours. Returns True when told."""
    kind = problem(exc)
    if kind is None:
        return False
    now = now or timezone.now()
    cache.add(DOWN, now.isoformat(), timeout=DOWN_FOR)
    if not cache.add(TOLD, now.isoformat(), timeout=int(REMIND.total_seconds())):
        return False
    from apps.communications.models import OwnerMessage
    from apps.communications.services import owner_line
    detail = getattr(exc, 'status_code', '') or type(exc).__name__
    logger.error('The AI account was refused (%s): %s', kind, exc)
    owner_line.tell(OwnerMessage.URGENT, SAY[kind].format(detail=detail),
                    key=f'ai-down:{kind}:{now.strftime("%Y%m%d%H%M")}')
    return True


def working(now=None):
    """A call worked: if the account had been down, say Octos is back. Returns True when told."""
    since = cache.get(DOWN)
    if since is None or not cache.delete(DOWN):
        return False
    cache.delete(TOLD)
    from apps.communications.models import AssistantRun, OwnerMessage
    from apps.communications.services import owner_line
    now = now or timezone.now()
    down_at = datetime.fromisoformat(since)
    minutes = max(1, int((now - down_at).total_seconds() // 60))
    missed = (AssistantRun.objects.filter(decision=AssistantRun.FAILED, created_at__gte=down_at)
              .values('conversation').distinct().count())
    body = f'Octos is answering customers again. The AI was down for {_span(minutes)}.'
    if missed:
        body += (f' {missed} chat{"s" if missed != 1 else ""} got the holding reply meanwhile and went to the team: '
                 'check they were answered.')
    # An alert, like the one it answers: the owner's line keeps his latest alerts in mind, so
    # Octos must see this one above "the credit has run out" (20 Dec 2026: it didn't, and
    # Octos told him the credit had run out a minute after saying it was back).
    owner_line.tell(OwnerMessage.URGENT, body, key=f'ai-back:{since}')
    return True


def _span(minutes):
    if minutes < 60:
        return f'{minutes} minute{"s" if minutes != 1 else ""}'
    hours, rest = divmod(minutes, 60)
    return f'{hours} h {rest} min' if rest else f'{hours} h'
