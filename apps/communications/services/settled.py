"""
Did the team already deal with it? (20 Nov 2026)

Before Octos speaks into a chat it picked up (taken back from a person who
never wrote, or a remote customer gone quiet after a file), it looks for
proof, not from the customer, that the team already acted: a person wrote
or sent a file back, a job was made, a receipt went out, an order was paid.
If there is, it stays quiet. Khofi: a "just checking in" after the work was
done makes Octos sound like he isn't part of the team and doesn't know
what's going on.

Opening a file is not proof the work was done: Noel's photo was opened and
nobody wrote back. Opening a file and then making a walk-in job, the same
person within 15 minutes, is (Celestine, 1 Dec 2026).

4 Dec 2026: but a file a person opened is theirs. Octos no longer follows
the customer up about it, or asks what they want (Fizzy: "You already
printed it for me boss."); if nothing shows it was done 30 minutes on, the
person is nudged instead (seen_by, quiet_remote.py).
"""
from datetime import timedelta

from django.db.models import Q


WALK_IN_AFTER = timedelta(minutes=15)


def _walk_in_after_opening(conversation, since):
    """
    A job with no customer, made by the person who opened this chat's files,
    within 15 minutes of opening them (1 Dec 2026). Celestine's files were
    opened at 10:20 and a walk-in job made at 10:21 by the same person; with
    nothing linking it to her chat, Octos followed her up at 11:00 as if
    nobody had. Not linked to her: only proof that she was seen to.
    """
    from apps.jobs.models import Job
    from apps.spine import kinds
    from apps.spine.models import Event
    opened = list(Event.objects.filter(conversation=conversation, kind=kinds.FILE_OPENED, occurred_at__gt=since,
                                       actor_user__isnull=False).order_by('occurred_at')
                  .values_list('actor_user_id', 'occurred_at'))
    if not opened:
        return None
    people = {who for who, _ in opened}
    first, last = opened[0][1], opened[-1][1]
    return (Job.objects.filter(customer__isnull=True, conversations__isnull=True, intake_by_id__in=people,
                               created_at__gte=first - timedelta(minutes=2), created_at__lte=last + WALK_IN_AFTER)
            .exclude(status__in=[Job.CANCELLED, Job.VOIDED]).order_by('created_at').first())


def opened_by(conversation, since):
    """The first person to open this chat's files since `since`, or None."""
    from apps.spine import kinds
    from apps.spine.models import Event
    event = (Event.objects.filter(conversation=conversation, kind=kinds.FILE_OPENED, actor_user__isnull=False,
                                  occurred_at__gte=since)
             .select_related('actor_user').order_by('occurred_at').first())
    return event.actor_user if event else None


def seen_by(conversation, since):
    """
    A person who looked at this chat since `since`, as (user, what they did,
    when), or (None, '', None). Opening the files first; else having the
    chat open (recorded at most every 10 minutes per person).
    """
    from apps.spine import kinds
    from apps.spine.models import Event
    seen = Event.objects.filter(conversation=conversation, actor_user__isnull=False, occurred_at__gte=since)
    for kind, did in ((kinds.FILE_OPENED, 'opened their file'), (kinds.CHAT_OPENED, 'had their chat open')):
        event = seen.filter(kind=kind).select_related('actor_user').order_by('occurred_at').first()
        if event is not None:
            return event.actor_user, did, event.occurred_at
    return None, '', None


def team_dealt_with(conversation, since):
    """What the team did after `since`, in a few words, or '' when nothing shows it."""
    from apps.communications.models import Message
    from apps.jobs.models import Job
    from apps.spine import kinds
    from apps.spine.models import Event
    from apps.storefront.models import OnlineOrder

    person = (conversation.messages.filter(direction=Message.OUTBOUND, is_internal_note=False,
                                           sent_by__isnull=False, created_at__gt=since)
              .select_related('sent_by').order_by('created_at').first())
    if person is not None:
        who = person.sent_by.first_name or 'A teammate'
        return f'{who} sent them a file' if person.media_file or person.media_id else f'{who} replied'
    jobs = Q(conversations=conversation)
    if conversation.customer_id:
        jobs |= Q(customer_id=conversation.customer_id)
    job = (Job.objects.filter(jobs, created_at__gt=since).exclude(status__in=[Job.CANCELLED, Job.VOIDED])
           .order_by('created_at').first())
    if job is not None:
        return f'job {job.job_number} was made'
    if Event.objects.filter(conversation=conversation, occurred_at__gt=since,
                            kind__in=[kinds.JOB_CREATED, kinds.JOB_LINKED, kinds.STAFF_HANDED_BACK]).exists():
        return 'the team recorded the job'
    if conversation.messages.filter(kind='receipt', created_at__gt=since).exists():
        return 'their receipt was sent'
    walk_in = _walk_in_after_opening(conversation, since)
    if walk_in is not None:
        return f'job {walk_in.job_number} was made as a walk-in right after their files were opened'
    paid = (OnlineOrder.objects.filter(notes__contains=f'(conversation {conversation.pk})', paid_at__gt=since)
            .order_by('paid_at').first())
    if paid is not None:
        return f'they paid for {paid.order_number}'
    return ''
