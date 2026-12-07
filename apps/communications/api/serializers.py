from rest_framework import serializers
from apps.communications.models import Conversation, Message


class MessageSerializer(serializers.ModelSerializer):
    sent_by_name = serializers.CharField(source='sent_by.full_name', read_only=True)
    # The message this one quotes, and Octos's report on its own messages (8 Nov 2026).
    reply_preview = serializers.SerializerMethodField()
    report = serializers.SerializerMethodField()
    # Customer files (25 Nov 2026): kept, the day it's deleted, or the record of its deletion.
    file_keep = serializers.SerializerMethodField()
    # A quote staff sent from the inbox (25 Nov 2026): its card follows the order.
    quote = serializers.SerializerMethodField()

    def get_quote(self, obj):
        if obj.kind != 'quote' or not obj.order_id:
            return None
        from apps.communications.services.quotes import card
        return card(obj)

    def get_file_keep(self, obj):
        from apps.communications.services import customer_files
        if obj.file_deleted_at:
            who = obj.file_deleted_by.first_name if obj.file_deleted_by_id else 'Octos'
            return {'deleted': {'at': obj.file_deleted_at.isoformat(), 'by': who,
                                'reason': obj.file_delete_reason, 'sha256': obj.file_sha256}}
        if not obj.media_file or obj.kind in customer_files.OUR_KINDS:
            return None
        if obj.direction != Message.INBOUND and not obj.sent_by_id:
            return None
        # Whether a job of theirs holds the chat's files, worked out once per chat.
        locks = self.context.setdefault('_file_locks', {}) if hasattr(self.context, 'setdefault') else {}
        if obj.conversation_id not in locks:
            locks[obj.conversation_id] = customer_files.lock_text(customer_files.open_job(obj.conversation))
        locked = locks[obj.conversation_id]
        if obj.kept_at:
            who = obj.kept_by.first_name if obj.kept_by_id else 'Octos'
            return {'kept': {'at': obj.kept_at.isoformat(), 'by': who}, 'locked': locked}
        on = customer_files.deletes_on(obj)
        return {'deletes_on': on.isoformat() if on else None, 'locked': locked}

    def get_reply_preview(self, obj):
        q = obj.reply_to
        if q is None:
            return None
        if q.direction == Message.INBOUND:
            who = (q.conversation.contact_name or 'The customer').title()
        elif q.sent_by_id:
            who = q.sent_by.full_name or 'Staff'
        else:
            who = 'Octos'
        return {'id': q.id, 'who': who, 'body': (q.body or '')[:200], 'media_name': q.media_name,
                'media_mime': q.media_mime}

    def get_report(self, obj):
        # A chat's runs are read once for all its messages (9 Nov 2026): one
        # search per message, every 3 seconds, slowed the whole server.
        from apps.communications.services.reports import is_octos_message, octos_report, runs_by_reply
        if not is_octos_message(obj):
            return None
        cache = self.context.setdefault('_octos_runs', {}) if hasattr(self.context, 'setdefault') else {}
        if obj.conversation_id not in cache:
            cache[obj.conversation_id] = runs_by_reply(obj.conversation_id)
        return octos_report(obj, cache[obj.conversation_id].get(obj.body))

    class Meta:
        model = Message
        fields = [
            'id', 'conversation', 'direction', 'channel', 'message_type', 'status', 'error', 'kind',
            'body', 'media_url', 'media_file', 'media_id', 'media_name', 'media_mime',
            'media_size', 'media_pages', 'media_info', 'sent_by', 'sent_by_name',
            'reply_to', 'reply_preview', 'report', 'file_keep', 'quote',
            'external_id', 'call_duration', 'caller_id',
            'is_internal_note', 'created_at',
        ]
        read_only_fields = ['sent_by', 'direction', 'created_at']


class MessageCreateSerializer(serializers.ModelSerializer):
    # body is required and must not be blank for outbound messages
    body = serializers.CharField(required=True, allow_blank=False)

    class Meta:
        model = Message
        fields = ['body', 'message_type', 'media_file', 'is_internal_note']


def _latest_job(conversation):
    """The newest job linked to a conversation, or None. Uses prefetched jobs when there are any."""
    jobs = list(conversation.jobs.all())
    return max(jobs, key=lambda j: j.created_at) if jobs else None


def latest_jobs(conversation_ids):
    """
    Each chat's folder chip for a page of the inbox, in two queries (7 Dec
    2026). Each of the 40 chats looked up its jobs and then its newest job's
    lines one at a time: some 80 queries per load, on every screen, at every
    message.
    """
    from apps.communications.assistant.tools import _ref
    from apps.jobs.models import JobLineItem
    links = Conversation.jobs.through.objects.filter(conversation_id__in=conversation_ids).values(
        'conversation_id', 'job_id', 'job__created_at', 'job__job_number', 'job__title')
    newest = {}
    for link in links:
        held = newest.get(link['conversation_id'])
        if held is None or link['job__created_at'] > held['job__created_at']:
            newest[link['conversation_id']] = link
    names = {}
    for job_id, name in (JobLineItem.objects.filter(job_id__in={l['job_id'] for l in newest.values()})
                         .order_by('position', 'created_at').values_list('job_id', 'service__name')):
        names.setdefault(job_id, []).append(name)
    chips = {}
    for chat_id, link in newest.items():
        listed = names.get(link['job_id'], [])
        if not listed:
            what = link['job__title'] or '—'
        else:
            what = ', '.join(listed[:3]) + (f' +{len(listed) - 3} more' if len(listed) > 3 else '')
        chips[chat_id] = {'id': link['job_id'], 'ref': _ref(link['job__job_number']), 'what': what}
    return chips


class ConversationListSerializer(serializers.ModelSerializer):
    display_name = serializers.SerializerMethodField()
    assigned_to_name = serializers.CharField(
        source='assigned_to.full_name', read_only=True
    )

    class Meta:
        model = Conversation
        fields = [
            'id', 'display_name', 'branch', 'channel', 'status',
            'assigned_to', 'assigned_to_name',
            'handled_by', 'handled_since', 'handoff_reason', 'counter_until',
            'unread_count', 'last_message_at', 'last_message_preview',
            'created_at', 'job',
        ]

    job = serializers.SerializerMethodField()

    def get_job(self, obj):
        """The folder chip: the newest linked job's short reference and what it is."""
        page = self.context.get('latest_jobs')
        if page is not None:                 # worked out for the whole page (7 Dec 2026)
            return page.get(obj.pk)
        from apps.communications.assistant.tools import _ref
        job = _latest_job(obj)
        if job is None:
            return None
        return {'id': job.pk, 'ref': _ref(job.job_number), 'what': job.line_item_summary}

    def get_display_name(self, obj):
        return obj.display_name


class ConversationDetailSerializer(serializers.ModelSerializer):
    display_name = serializers.SerializerMethodField()
    assigned_to_name = serializers.CharField(
        source='assigned_to.full_name', read_only=True
    )
    # With ?after=<id>, only messages after it and the last 15 (so ticks and files
    # that just arrived update too): a few KB instead of the whole chat (9 Nov 2026).
    messages = serializers.SerializerMethodField()
    RECENT = 15

    def get_messages(self, obj):
        """
        7 Dec 2026: asked of the database. It loaded every message in the chat
        and kept the new ones, every 20 seconds on every screen with the chat
        open; and looked up who sent each one, one at a time.
        """
        from django.db.models import Q
        from apps.communications.services.reports import is_octos_message, runs_by_reply
        found = obj.messages.select_related('sent_by', 'kept_by', 'file_deleted_by',
                                            'reply_to', 'reply_to__sent_by', 'reply_to__conversation')
        after = self.context.get('after')
        if after is not None:
            recent = list(obj.messages.order_by('-id').values_list('id', flat=True)[:self.RECENT])
            found = found.filter(Q(id__gt=after) | Q(id__in=recent))
        items = list(found.order_by('id'))
        runs = self.context.setdefault('_octos_runs', {}) if hasattr(self.context, 'setdefault') else {}
        runs[obj.pk] = runs_by_reply(obj.pk, {m.body for m in items if is_octos_message(m)})
        return MessageSerializer(items, many=True, context=self.context).data

    class Meta:
        model = Conversation
        fields = [
            'id', 'display_name', 'branch', 'channel', 'status',
            'contact_phone', 'contact_email', 'contact_name',
            'customer', 'assigned_to', 'assigned_to_name',
            'handled_by', 'handled_since', 'handoff_reason', 'counter_until',
            'unread_count', 'last_message_at', 'jobs',
            'messages', 'created_at', 'updated_at',
            'job_card', 'window_closes_at', 'octos_writing', 'visit_started_at',
        ]

    job_card = serializers.SerializerMethodField()
    visit_started_at = serializers.SerializerMethodField()
    window_closes_at = serializers.SerializerMethodField()
    # Octos is working on a reply right now (9 Nov 2026).
    octos_writing = serializers.SerializerMethodField()

    def get_octos_writing(self, obj):
        from django.core.cache import cache
        return bool(cache.get(f'octos_writing:{obj.pk}'))

    def get_job_card(self, obj):
        """
        The newest linked job, described with the same facts Octos tells
        customers (stage in plain words, promise, the cashier's balance),
        so the screen and Octos can never disagree about a job.
        """
        from django.utils import timezone
        from apps.communications.assistant.tools import _job_facts
        job = _latest_job(obj)
        if job is None:
            return None
        return {'id': job.pk, **_job_facts(job, timezone.localtime())}

    def get_visit_started_at(self, obj):
        """
        When this customer's current visit began (the spine's 2-hour rule), so
        a job recorded from the chat offers this visit's files only (12 Nov 2026).
        """
        from apps.spine.models import Visit
        visit = Visit.objects.filter(conversation=obj).order_by('-opened_at').first()
        return visit.opened_at if visit else None

    def get_window_closes_at(self, obj):
        """When free replies stop being allowed: the same rule the sender uses."""
        from apps.communications.services.window import window_closes_at
        return window_closes_at(obj)

    def get_display_name(self, obj):
        return obj.display_name


class ConversationAssignSerializer(serializers.Serializer):
    user_id = serializers.IntegerField()