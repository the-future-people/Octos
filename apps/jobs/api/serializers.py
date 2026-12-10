from rest_framework import serializers
from apps.jobs.models import (
    Job, JobFile, JobLineItem, Service, PricingRule, JobStatusLog, JobHalt,
)
from apps.jobs.models.job_halt import JobHalt
from apps.jobs.pricing_engine import PricingEngine
from apps.finance import payment_methods as pm


# ─────────────────────────────────────────────────────────────
# Service & Pricing
# ─────────────────────────────────────────────────────────────

class ServiceSerializer(serializers.ModelSerializer):
    class Meta:
        model  = Service
        fields = [
            'id', 'name', 'code', 'category', 'unit',
            'description', 'requires_design', 'requires_file_upload',
            'is_active', 'spec_template', 'smart_defaults', 'image',
            'addons', 'variant_of', 'variant_label', 'base_price', 'addon_only',
            'cost_basis', 'cost_size', 'cost_amount', 'unit_cost',
        ]

    # What one priced unit costs to make, from the cost settings (17 Nov 2026).
    unit_cost = serializers.SerializerMethodField()

    def get_unit_cost(self, obj):
        from apps.jobs.services.costing import unit_cost
        cost = unit_cost(obj)
        return f'{cost:.2f}' if cost is not None else None

    # The finishing this service offers, for the counter's tick-boxes.
    addons = serializers.SerializerMethodField()
    # The base rate, shown beside each version (one side, both sides).
    base_price = serializers.SerializerMethodField()

    # Offered as an add-on, with no form of its own (a packed envelope,
    # eyelets, sticker cutting): it only goes with something else.
    addon_only = serializers.SerializerMethodField()

    def get_addon_only(self, obj):
        return obj.addon_for.exists() and not obj.spec_template

    def get_base_price(self, obj):
        from apps.jobs.services.availability import display_price
        return display_price(obj)

    def get_addons(self, obj):
        from apps.jobs.services.availability import can_make, is_packing
        return [
            {'id': a.pk, 'name': a.name, 'unit': a.unit, 'packing': is_packing(a)}
            for a in obj.addons.filter(is_active=True) if can_make(a)
        ]


class PricingRuleSerializer(serializers.ModelSerializer):
    service_name = serializers.CharField(source='service.name', read_only=True)
    branch_name  = serializers.CharField(source='branch.name', read_only=True)

    class Meta:
        model  = PricingRule
        fields = [
            'id', 'service', 'service_name', 'branch', 'branch_name',
            'base_price', 'color_multiplier', 'bulk_prices', 'is_active',
        ]

    def validate_bulk_prices(self, value):
        """[{"from": 200, "price": 2.30}, ...]: each start more than 1, each price a number, kept in order."""
        from decimal import Decimal, InvalidOperation
        bands = []
        for band in value or []:
            try:
                start, price = int(band['from']), Decimal(str(band['price']))
            except (KeyError, TypeError, ValueError, InvalidOperation):
                raise serializers.ValidationError('Each bulk price needs a starting count and a price.')
            if start < 2 or price <= 0:
                raise serializers.ValidationError('A bulk price starts from 2 or more, at a price above zero.')
            bands.append({'from': start, 'price': f'{price:.2f}'})
        return sorted(bands, key=lambda b: b['from'])


# ─────────────────────────────────────────────────────────────
# Job Files
# ─────────────────────────────────────────────────────────────

class JobFileSerializer(serializers.ModelSerializer):
    uploaded_by_name = serializers.SerializerMethodField()
    url              = serializers.SerializerMethodField()
    filename         = serializers.SerializerMethodField()
    size_kb          = serializers.SerializerMethodField()

    class Meta:
        model  = JobFile
        fields = [
            'id', 'url', 'filename', 'size_kb', 'file_type',
            'uploaded_by', 'uploaded_by_name', 'notes', 'created_at',
            # Measured on upload. A coordinator judges a file on these,
            # so they travel with the record rather than requiring the
            # file to be opened elsewhere.
            'metadata_state', 'page_count', 'width_px', 'height_px',
            'width_mm', 'height_mm', 'dpi', 'colour_mode', 'content_type',
        ]
        read_only_fields = ['uploaded_by', 'created_at']

    def get_uploaded_by_name(self, obj):
        return obj.uploaded_by.full_name if obj.uploaded_by else None

    def get_url(self, obj):
        """
        A route, never a storage path. The raw file.url would expose where
        the bytes live and bypass the permission check on the way in.

        Signed, because a browser fetching an <img> or an <iframe> sends
        none of the client's headers and the request arrives anonymous.
        The signature is issued here, to a caller who has already passed
        the branch check, and it expires.
        """
        from apps.jobs.api.file_views import sign_file_id
        return f'/api/v1/jobs/files/{obj.pk}/?t={sign_file_id(obj.pk)}'

    def get_filename(self, obj):
        """
        The name it arrived under, in preference to the stored name, which
        may carry a collision suffix the customer never chose.
        """
        if obj.original_filename:
            return obj.original_filename
        import os
        return os.path.basename(obj.file.name) if obj.file else None
    
    def get_size_kb(self, obj):
        """
        Read from the record where it was measured. Falling back to storage
        keeps rows uploaded before measurement working, at the cost of a
        stat call — which becomes a network call once files move off disk.

        None where the record survives but the bytes do not, which is what
        an ephemeral filesystem leaves behind after a deploy.
        """
        if obj.size_bytes is not None:
            return round(obj.size_bytes / 1024, 1)
        try:
            return round(obj.file.size / 1024, 1)
        except (FileNotFoundError, ValueError, OSError):
            return None


class JobFileUploadSerializer(serializers.ModelSerializer):
    class Meta:
        model  = JobFile
        fields = ['file', 'file_type', 'notes']


# ─────────────────────────────────────────────────────────────
# Job Status Log
# ─────────────────────────────────────────────────────────────

class JobStatusLogSerializer(serializers.ModelSerializer):
    actor_name = serializers.SerializerMethodField()

    class Meta:
        model  = JobStatusLog
        fields = [
            'id', 'axis', 'from_status', 'to_status',
            'actor', 'actor_name', 'notes', 'transitioned_at',
        ]

    def get_actor_name(self, obj):
        return obj.actor.full_name if obj.actor else None


# ─────────────────────────────────────────────────────────────
# Job Line Items
# ─────────────────────────────────────────────────────────────

class JobLineItemSerializer(serializers.ModelSerializer):
    """Read serializer — used in job detail responses."""
    service_name = serializers.CharField(source='service.name', read_only=True)
    service_code = serializers.CharField(source='service.code', read_only=True)

    class Meta:
        model  = JobLineItem
        fields = [
            'id', 'service', 'service_name', 'service_code',
            'quantity', 'pages', 'sets', 'is_color',
            'paper_size', 'sides', 'specifications',
            'file_source', 'unit_price', 'line_total',
            'label', 'position', 'parent',
        ]
        read_only_fields = ['id', 'unit_price', 'line_total', 'label', 'parent']


class JobLineItemCreateSerializer(serializers.Serializer):
    """
    Write serializer — used when creating a job with line items.
    Accepts one line item's parameters and returns pricing.
    """
    service        = serializers.PrimaryKeyRelatedField(queryset=Service.objects.all())
    quantity       = serializers.IntegerField(default=1, min_value=1)
    pages          = serializers.IntegerField(default=1, min_value=1)
    sets           = serializers.IntegerField(default=1, min_value=1)
    is_color       = serializers.BooleanField(default=False)
    paper_size     = serializers.CharField(default='A4', max_length=10)
    sides          = serializers.ChoiceField(choices=['SINGLE', 'DOUBLE'], default='SINGLE')
    specifications = serializers.DictField(
        child=serializers.CharField(allow_blank=True),
        required=False,
        default=dict,
    )
    file_source    = serializers.ChoiceField(
        choices=[c[0] for c in JobLineItem.FILE_SOURCE_CHOICES],
        default=JobLineItem.NA,
    )
    position       = serializers.IntegerField(default=0, min_value=0)
    output_mode    = serializers.CharField(required=False, allow_null=True, default=None)
    ring_size      = serializers.IntegerField(required=False, allow_null=True, default=None)
    delivery       = serializers.CharField(required=False, allow_null=True, default=None)
    # The artwork checked at the counter, the same check the app uses.
    artwork_token  = serializers.CharField(required=False, allow_blank=True, write_only=True)
    # A file from a dropped folder (jobs/services/bulk_files.py): {token,
    # part: bw|colour, mode, pages}. Its pages come from what Octos counted.
    bulk           = serializers.DictField(required=False, write_only=True)
    # The finishing chosen at the counter: add-on ids, or dicts with
    # 'service' and, for packing, 'per_copy'. Priced by the server.
    addons         = serializers.ListField(required=False, default=list, write_only=True)


# ─────────────────────────────────────────────────────────────
# Job List & Detail
# ─────────────────────────────────────────────────────────────

class JobListSerializer(serializers.ModelSerializer):
    branch_name      = serializers.CharField(source='branch.name', read_only=True)
    branch_address   = serializers.CharField(source='branch.address', read_only=True)
    branch_phone     = serializers.CharField(source='branch.phone', read_only=True)
    branch_email     = serializers.EmailField(source='branch.email', read_only=True)
    assigned_to_name = serializers.CharField(source='assigned_to.name', read_only=True)
    customer_name    = serializers.SerializerMethodField()
    customer_phone   = serializers.SerializerMethodField()
    customer_credit  = serializers.SerializerMethodField()
    customer_wallet_balance = serializers.SerializerMethodField()
    intake_by_name   = serializers.SerializerMethodField()
    # One answer for every screen (jobs/services/labels.py, 12 Nov 2026).
    for_whom         = serializers.SerializerMethodField()
    from_chat        = serializers.SerializerMethodField()
    recorded_by      = serializers.SerializerMethodField()
    contact_phone    = serializers.SerializerMethodField()
    items_display    = serializers.SerializerMethodField()
    deposit_due      = serializers.SerializerMethodField()
    line_items       = JobLineItemSerializer(many=True, read_only=True)
    line_item_count  = serializers.SerializerMethodField()
    is_halted        = serializers.SerializerMethodField()
    verification     = serializers.SerializerMethodField()

    class Meta:
        model  = Job
        fields = [
            'id', 'job_number', 'title', 'job_type', 'status',
            'priority', 'branch', 'branch_name', 'assigned_to',
            'assigned_to_name', 'customer_name', 'intake_by_name',
            'for_whom', 'from_chat', 'recorded_by', 'contact_phone', 'items_display',
            'intake_channel', 'is_routed', 'estimated_cost', 'deposit_percentage',
            'bulk_saving', 'discount_amount', 'discount_reason',
            'amount_paid', 'deposit_due', 'deadline', 'created_at',
            'customer', 'customer_phone', 'customer_credit',
            'customer_wallet_balance',
            'line_items', 'line_item_count', 'branch_address',
            'branch_phone', 'branch_email',
                        'payment_state', 'work_state', 'handover_state', 'is_halted',
            'verification',
        ]

    def get_customer_name(self, obj):
        return obj.customer.full_name if obj.customer else None
    def get_customer_phone(self, obj):
        """
        A coordinator who finds a problem needs to reach the person who
        sent it. Nothing here reaches the counter — that is the attendant's
        and the cashier's ground.
        """
        return obj.customer.contact_phone if obj.customer else None

    def get_intake_by_name(self, obj):
        return obj.intake_by.full_name if obj.intake_by else None

    def get_for_whom(self, obj):
        from apps.jobs.services.labels import for_whom
        return for_whom(obj)[0]

    def get_from_chat(self, obj):
        from apps.jobs.services.labels import for_whom
        return for_whom(obj)[1]

    def get_recorded_by(self, obj):
        from apps.jobs.services.labels import recorded_by
        return recorded_by(obj)

    def get_contact_phone(self, obj):
        from apps.jobs.services.labels import contact_phone
        return contact_phone(obj)

    def get_items_display(self, obj):
        # The receipt's own item lines (jobs/services/item_lines.py), for the
        # payment modal only: other lists skip the extra query (13 Nov 2026).
        if not self.context.get('items_display'):
            return None
        from apps.jobs.services.item_lines import describe_job
        return describe_job(obj.line_items.select_related('service').order_by('position'))

    def get_is_halted(self, obj):
        return any(h.resumed_at is None for h in obj.halts.all())

    def get_verification(self, obj):
        """
        Where this job stands on checking. Null for anything taken at the
        counter, which needs none.
        """
        if not obj.needs_verification:
            return None
        latest = obj.verifications.all()[0] if obj.verifications.all() else None
        if not latest:
            return {'required': True, 'checked': False}
        return {
            'required':        True,
            'checked':         True,
            'passed':          latest.passed,
            'outcome':         latest.outcome,
            'outcome_display': latest.get_outcome_display(),
            'note':            latest.note,
            'checked_at':      latest.checked_at.isoformat(),
            'checked_by':      latest.checked_by.full_name if latest.checked_by else None,
        }

    def get_customer_credit(self, obj):
        if not obj.customer:
            return None
        try:
            from apps.finance.models import CreditAccount
            account = CreditAccount.objects.get(
                customer=obj.customer,
                branch=obj.branch,
                status='ACTIVE',
            )
            return {
                'account_id'      : account.id,
                'current_balance' : str(account.current_balance),
                'available_credit': str(account.available_credit),
                'credit_limit'    : str(account.credit_limit),
                'display_name'    : account.customer.full_name,
            }
        except CreditAccount.DoesNotExist:
            return None

    def get_customer_wallet_balance(self, obj):
        if not obj.customer:
            return None
        return str(obj.customer.wallet_balance)

    def get_deposit_due(self, obj):
        if obj.estimated_cost is None:
            return None
        return str((obj.estimated_cost * obj.deposit_percentage) / 100)

    def get_line_item_count(self, obj):
        return obj.line_items.count()


class JobDetailSerializer(serializers.ModelSerializer):
    branch_name         = serializers.CharField(source='branch.name', read_only=True)
    assigned_to_name    = serializers.CharField(source='assigned_to.name', read_only=True)
    customer_name       = serializers.SerializerMethodField()
    customer_phone      = serializers.SerializerMethodField()
    intake_by_name      = serializers.SerializerMethodField()
    files               = JobFileSerializer(many=True, read_only=True)
    status_logs         = JobStatusLogSerializer(many=True, read_only=True)
    allowed_transitions = serializers.SerializerMethodField()
    balance_due         = serializers.SerializerMethodField()
    deposit_due         = serializers.SerializerMethodField()
    line_items          = JobLineItemSerializer(many=True, read_only=True)
    computed_total      = serializers.SerializerMethodField()
    active_halt         = serializers.SerializerMethodField()
    allowed_axis_moves  = serializers.SerializerMethodField()
    spec_changes        = serializers.SerializerMethodField()

    def get_spec_changes(self, obj):
        """
        Every correction made to this order during inspection: what it
        said, what it says now, who changed it and what the customer
        agreed to. The workspace shows customer approval from this.
        """
        return [
            {
                'line_item':         c.line_item_id,
                'field':             c.field,
                'old_value':         c.old_value,
                'new_value':         c.new_value,
                'customer_response': c.customer_response,
                'changed_by_name':   (c.changed_by.full_name or c.changed_by.email),
                'changed_at':        c.changed_at.isoformat(),
            }
            for c in obj.spec_changes.select_related('changed_by').all()
        ]

    class Meta:
        model  = Job
        fields = [
            'id', 'job_number', 'title', 'job_type', 'status', 'priority',
            'branch', 'branch_name', 'assigned_to', 'assigned_to_name',
            'customer', 'customer_name', 'customer_phone',
            'intake_by', 'intake_by_name',
            'description', 'specifications', 'intake_channel',
            'estimated_time', 'estimated_cost', 'final_cost',
            'bulk_saving', 'discount_amount', 'discount_reason',
            'deposit_percentage', 'amount_paid', 'deposit_due', 'balance_due',
            'deadline', 'is_routed', 'routing_reason', 'notes',
            'files', 'status_logs', 'allowed_transitions',
            'line_items', 'computed_total',
            'payment_state', 'work_state', 'handover_state',
            'handed_over_at', 'active_halt', 'allowed_axis_moves',
            'spec_changes',
            'created_at', 'updated_at',
        ]

    def get_customer_name(self, obj):
        return obj.customer.full_name if obj.customer else None

    def get_customer_phone(self, obj):
        """
        A coordinator who finds a problem needs to reach the person who
        sent it. Nothing here reaches the counter — that is the attendant's
        and the cashier's ground.
        """
        return obj.customer.contact_phone if obj.customer else None

    def get_intake_by_name(self, obj):
        return obj.intake_by.full_name if obj.intake_by else None

    def get_allowed_transitions(self, obj):
        from apps.jobs.status_engine import JobStatusEngine
        request = self.context.get('request')
        actor   = request.user if request else None
        return JobStatusEngine(obj).get_allowed_transitions(actor=actor)

    def get_balance_due(self, obj):
        b = obj.balance_due
        return str(b) if b is not None else None

    def get_deposit_due(self, obj):
        if obj.estimated_cost is None:
            return None
        return str((obj.estimated_cost * obj.deposit_percentage) / 100)

    def get_computed_total(self, obj):
        return str(obj.computed_total)

    def get_active_halt(self, obj):
        halt = obj.halts.filter(resumed_at__isnull=True).first()
        if not halt:
            return None
        return {
            'id'                 : halt.id,
            'reason'             : halt.reason,
            'reason_display'     : halt.get_reason_display(),
            'note'               : halt.note,
            'work_state_at_halt' : halt.work_state_at_halt,
            'halted_at'          : halt.halted_at.isoformat(),
            'halted_by'          : halt.halted_by.full_name if halt.halted_by else None,
        }

    def get_allowed_axis_moves(self, obj):
        """
        What this actor may do next on each axis. Drives which buttons the
        coordinator, cashier and attendant portals render — an empty list
        means the actor does not own that axis, or nothing is legal yet.
        """
        from apps.jobs.status_engine import JobStatusEngine
        request = self.context.get('request')
        actor   = request.user if request else None
        engine  = JobStatusEngine(obj)
        return {
            'payment'  : engine.get_allowed_axis_moves('PAYMENT', actor=actor),
            'work'     : engine.get_allowed_axis_moves('WORK', actor=actor),
            'handover' : engine.get_allowed_axis_moves('HANDOVER', actor=actor),
        }


# ─────────────────────────────────────────────────────────────
# Job Create
# ─────────────────────────────────────────────────────────────

class JobCreateSerializer(serializers.ModelSerializer):
    """
    Create a new job — supports both:
      1. Multi-line-item (new POS-style): pass `line_items` list
      2. Single-service (legacy): pass `service`, `quantity`, `pages`, `is_color`

    Guards enforced at validate():
      - Sunday block — no jobs ever on Sunday
      - Branch lock — no jobs past closing_time (19:25)
      - Must have a sheet — no jobs without an open daily sheet

    For multi-line jobs:
      - title is auto-generated from line items
      - estimated_cost is sum of all line item totals
      - each line item is priced individually via PricingEngine

    For single-service jobs (Production/Design):
      - title defaults to service name
      - estimated_cost calculated from single service params
    """

    # ── Multi-line-item path ──────────────────────────────────
    line_items = JobLineItemCreateSerializer(many=True, required=False)

    # ── Single-service legacy path ────────────────────────────
    service  = serializers.PrimaryKeyRelatedField(
        queryset=Service.objects.all(),
        write_only=True,
        required=False,
    )
    quantity = serializers.IntegerField(write_only=True, default=1, min_value=1, required=False)
    pages    = serializers.IntegerField(write_only=True, default=1, min_value=1, required=False)
    is_color = serializers.BooleanField(write_only=True, default=False, required=False)

    deposit_percentage = serializers.ChoiceField(choices=[70, 100], default=100)
    # One per attempt at the counter: the same key twice is the same job.
    idempotency_key = serializers.CharField(write_only=True, required=False, allow_blank=True, max_length=64)
    # Which job was made (17 Nov 2026). The reply only echoed what was sent,
    # so the screen never had the id to link a job to its chat, and the
    # success screen showed "—" for the job number.
    id         = serializers.IntegerField(read_only=True)
    job_number = serializers.CharField(read_only=True)

    class Meta:
        model  = Job
        fields = [
            'id', 'job_number',
            'job_type', 'priority', 'branch',
            'customer', 'ordered_by', 'description', 'specifications',
            'intake_channel', 'deadline', 'notes',
            # single-service
            'service', 'quantity', 'pages', 'is_color',
            # multi-line
            'line_items',
            'deposit_percentage',
            'idempotency_key',
            'post_closing_reason',
        ]
        extra_kwargs = {
            'branch': {'required': False},
            # Derived from the services in create(); a client that sends
            # one is ignored rather than refused, so older callers keep
            # working while the rule stays in one place.
            'job_type': {'read_only': True},
        }

    def validate(self, attrs):
        # Who placed it, when that isn't who it is for: a person, never a
        # business. The same person twice is just the customer.
        who = attrs.get('ordered_by')
        if who is not None:
            if who.customer_type != 'INDIVIDUAL':
                raise serializers.ValidationError({'ordered_by': 'The person who ordered must be an individual.'})
            if attrs.get('customer') and who.pk == attrs['customer'].pk:
                attrs['ordered_by'] = None
        from django.utils import timezone
        from apps.finance.sheet_engine import SheetEngine

        # ── Branch — default to user's branch ─────────────────
        request = self.context.get('request')
        if not attrs.get('branch') and request and hasattr(request.user, 'branch'):
            attrs['branch'] = request.user.branch
        if not attrs.get('branch'):
            raise serializers.ValidationError({'branch': 'Branch is required.'})

        # ── Sunday block — no jobs ever ────────────────────────
        if timezone.localdate().weekday() == 6:
            raise serializers.ValidationError(
                'Branch is closed on Sundays. No jobs can be recorded.'
            )

        # ── Must have line_items or service ────────────────────
        has_line_items = bool(attrs.get('line_items'))
        has_service    = bool(attrs.get('service'))
        if not has_line_items and not has_service:
            raise serializers.ValidationError(
                'Provide either line_items (multi-service) or service (single-service).'
            )

        # ── Branch lock — role-aware ───────────────────────────
        branch    = attrs['branch']
        role_name = 'ATTENDANT'
        if request and hasattr(request.user, 'role') and request.user.role:
            role_name = {
                'BRANCH_MANAGER': 'BRANCH_MANAGER',
                'CASHIER':        'CASHIER',
                'ATTENDANT':      'ATTENDANT',
            }.get(getattr(request.user.role, 'name', ''), 'ATTENDANT')
        lock = SheetEngine(branch).get_branch_lock_status(role_name=role_name)

        # Recorded after closing, with a reason: the Branch Manager only,
        # and only once the branch really is closed. The job is otherwise
        # made exactly as any other: files, finishing, who it is for.
        late = (attrs.get('post_closing_reason') or '').strip()
        if late:
            if role_name != 'BRANCH_MANAGER':
                raise serializers.ValidationError('Only a Branch Manager can record a job after closing.')
            try:
                from apps.hr.shift_engine import ShiftEngine as HRShiftEngine
                schedule = HRShiftEngine(branch).get_role_schedule('BRANCH_MANAGER')
                still_open = schedule.get('can_create_jobs') and not schedule.get('is_post_closing')
            except Exception:
                still_open = False   # as before: if the schedule can't be read, allow it
            if still_open:
                raise serializers.ValidationError('The branch is still open. Record it as a normal job.')
            attrs['post_closing_reason'] = late
        elif not lock['can_create_jobs']:
            raise serializers.ValidationError(lock['lock_reason'])

        return attrs

    def create(self, validated_data):
        # The same attempt twice is the same job: the second press, or a
        # retry after an error shown once the job was already made.
        key = (validated_data.pop('idempotency_key', '') or '').strip()
        if key:
            from apps.jobs.models import JobRequestKey
            done = JobRequestKey.objects.filter(key=key).select_related('job').first()
            if done is not None:
                return done.job

        line_items_data = validated_data.pop('line_items', None)
        service         = validated_data.pop('service', None)
        quantity        = validated_data.pop('quantity', 1)
        pages           = validated_data.pop('pages', 1)
        is_color        = validated_data.pop('is_color', False)
        branch          = validated_data['branch']

        # ── Multi-line-item path ──────────────────────────────
        if line_items_data:
            total        = 0
            bulk_saving  = 0
            priced_items = []
            staged_files = []   # each line's checked file, or None
            bulk_held    = set()   # dropped files already given a line
            addon_lines  = []   # each line's priced finishing

            for item_data in line_items_data:
                svc   = item_data['service']

                # The artwork checked at the counter: the file that passed is
                # the file attached, and a document's pages come from it,
                # never typed. Taken out of the line's data before the line
                # is made.
                token = item_data.pop('artwork_token', '') or ''
                staged = None
                if token:
                    from apps.jobs.services.counter_artwork import read
                    from apps.jobs.services.availability import counts_pages, sheets_for
                    staged = read(token, svc, item_data.get('specifications'))
                    if counts_pages(svc):
                        sheets = staged.page_count or 1   # the document's pages: the price halves them for both sides
                        item_data['pages'] = sheets
                        # The spec's pages win over the column when a line is
                        # saved (_reconcile_pages): the file's count goes in both.
                        specs = dict(item_data.get('specifications') or {})
                        if 'pages' in specs:
                            specs['pages'] = str(sheets)
                            item_data['specifications'] = specs
                    item_data['file_source'] = JobLineItem.UPLOAD
                # A file from a dropped folder: its black-and-white or colour
                # part, pages as Octos counted them. The file goes with the job
                # once, on the first of its lines (10 Dec 2026).
                bulk = item_data.pop('bulk', None)
                if bulk and not token:
                    from apps.jobs.services.bulk_files import line_from
                    try:
                        held, line = line_from(bulk, svc)
                    except ValueError as problem:
                        raise serializers.ValidationError(str(problem))
                    item_data['pages'] = line['pages']
                    item_data['is_color'] = line['is_color']
                    item_data['specifications'] = {**(item_data.get('specifications') or {}),
                                                   **line['specifications']}
                    item_data['file_source'] = JobLineItem.UPLOAD
                    if held.pk not in bulk_held:
                        bulk_held.add(held.pk)
                        staged = held
                staged_files.append(staged)
                pg    = item_data.get('pages', 1)
                sets  = item_data.get('sets', 1)
                color = item_data.get('is_color', False)

                condition_params = {}
                if item_data.get('output_mode'):
                    condition_params['output_mode'] = item_data['output_mode']
                if item_data.get('ring_size'):
                    condition_params['ring_size'] = item_data['ring_size']

                # Priced by area: through quote_line, so the size is used and
                # the price saved is the price shown (13 Nov 2026). Others: as before.
                from apps.jobs.services.line_pricing import is_area, price_area_line
                if is_area(svc):
                    pricing = price_area_line(svc, branch, item_data, sets)
                else:
                    pricing = PricingEngine.get_price(
                        service          = svc,
                        branch           = branch,
                        quantity         = sets,
                        is_color         = color,
                        pages            = pg,
                        condition_params = condition_params or None,
                    )
                # A pricing failure must not become a zero-priced job. The
                # engine already reports what went wrong — usually a missing
                # condition, such as a passport photo arriving without its
                # output_mode — and defaulting to 0 turned that into real work
                # recorded as free.
                if not pricing['success']:
                    raise serializers.ValidationError(
                        pricing.get('error')
                        or f"Could not price {svc.name}. Check the service's pricing rules."
                    )

                unit_price = float(pricing.get('base_price', pricing.get('total', 0)))
                line_total = float(pricing['total'])
                total     += line_total
                bulk_saving += float(pricing.get('bulk_saving') or 0)

                # Its finishing, priced by the app's own rules: lamination
                # by the sheet, binding by the copy, an envelope one per
                # copy or one for all. Never trusted from the screen.
                from apps.jobs.services.availability import price_addons
                chosen = item_data.pop('addons', None) or []
                extras, extras_total, problem = price_addons(
                    svc, chosen, sets, {**(item_data.get('specifications') or {}), 'pages': pg},
                )
                if problem:
                    raise serializers.ValidationError(problem)
                total += float(extras_total)
                addon_lines.append(extras)

                priced_items.append({
                    **{k: v for k, v in item_data.items()
                       if k not in ('output_mode', 'ring_size', 'delivery')},
                    'unit_price': unit_price,
                    'line_total': line_total,
                })
                
            # Auto-generate title from services, each once: a folder of files
            # is many lines of the same printing (10 Dec 2026).
            names = list(dict.fromkeys(i['service'].name for i in priced_items))
            if len(names) == 1:
                validated_data['title'] = names[0]
            elif len(names) <= 3:
                validated_data['title'] = ', '.join(names)
            else:
                validated_data['title'] = ', '.join(names[:3]) + f' +{len(names)-3} more'

            validated_data['estimated_cost'] = total
            validated_data['bulk_saving'] = round(bulk_saving, 2)

        # ── Single-service legacy path ────────────────────────
        else:
            validated_data['title'] = service.name
            pricing = PricingEngine.get_price(
                service  = service,
                branch   = branch,
                quantity = quantity,
                is_color = is_color,
                pages    = pages,
            )
            if not pricing['success']:
                raise serializers.ValidationError(
                    pricing.get('error')
                    or f"Could not price {service.name}. Check the service's pricing rules."
                )
            validated_data['estimated_cost'] = pricing['total']
            priced_items = None

        # ── Job type ──────────────────────────────────────────
        # Derived from the services, never taken from the client: a
        # banner is production wherever it was booked from.
        from apps.jobs.services.job_service import derive_job_type
        try:
            validated_data['job_type'] = derive_job_type(
                [i['service'] for i in priced_items] if priced_items else [service]
            )
        except ValueError as e:
            raise serializers.ValidationError(str(e))

        # Production work is collected later, and the ready text is what
        # brings the customer back. Without a phone number they never hear.
        if validated_data['job_type'] == 'PRODUCTION':
            customer = validated_data.get('customer')
            person = validated_data.get('ordered_by')
            if not ((customer and customer.contact_phone) or (person and person.phone)):
                raise serializers.ValidationError({
                    'customer': (
                        "Production work needs the customer's name and phone, "
                        "so we can text them when it's ready. Register them first."
                    ),
                })

        # ── Status ────────────────────────────────────────────
        validated_data['status'] = Job.PENDING_PAYMENT

        # ── Daily sheet ───────────────────────────────────────
        from apps.finance.sheet_engine import SheetEngine
        engine   = SheetEngine(branch)
        sheet, _ = engine.get_or_open_today()
        if sheet is None:
            raise serializers.ValidationError(
                'No active sheet for today. Cannot record jobs.'
            )
        validated_data['daily_sheet'] = sheet

        # After closing: logged with the Branch Manager and the reason for
        # HQ. With a cashier still on duty it waits for payment as usual;
        # with none, it is held, off the sheet, until the morning handover.
        if validated_data.get('post_closing_reason'):
            from django.utils import timezone as _tz
            from apps.finance.models import CashierFloat
            validated_data['post_closing'] = True
            validated_data['post_closing_approved_by'] = self.context['request'].user
            cashier_on = CashierFloat.objects.filter(
                daily_sheet__branch=branch, daily_sheet__date=_tz.localdate(),
                is_signed_off=False, morning_acknowledged=True,
            ).exists()
            if not cashier_on:
                validated_data['status'] = Job.INTAKE_HELD
                validated_data['daily_sheet'] = None

        # ── Intake user ───────────────────────────────────────
        validated_data['intake_by'] = self.context['request'].user

        # ── Create job ────────────────────────────────────────
        job = Job.objects.create(**validated_data)

        # ── Record first job opener on sheet ──────────────────
        engine.set_first_job_opener(sheet, validated_data['intake_by'])

        # ── Create line items ─────────────────────────────────
        if priced_items:
            from decimal import Decimal
            for i, item_data in enumerate(priced_items):
                item_data['position'] = item_data.get('position', i)
                piece = JobLineItem.objects.create(job=job, **item_data)
                # Each finishing its own priced line, attached to the piece
                # it finishes: the same shape an online order converts to.
                for extra in (addon_lines[i] if i < len(addon_lines) else []):
                    JobLineItem.objects.create(
                        job=job, service_id=extra['service'], parent=piece,
                        quantity=extra['quantity'] or 1, pages=1,
                        specifications={'detail': extra['detail']} if extra.get('detail') else {},
                        unit_price=Decimal(str(extra['unit_price'])),
                        line_total=Decimal(str(extra['total'])),
                        position=item_data['position'],
                    )

        elif service:
            # Single-service — create one line item for consistency
            pricing = PricingEngine.get_price(
                service  = service,
                branch   = branch,
                quantity = quantity,
                is_color = is_color,
                pages    = pages,
            )
            JobLineItem.objects.create(
                job        = job,
                service    = service,
                quantity   = quantity,
                pages      = pages,
                is_color   = is_color,
                unit_price = pricing['base_price'],
                line_total = pricing['total'],
                position   = 0,
            )

        # This attempt's key, remembered with the job it made.
        if key:
            from apps.jobs.models import JobRequestKey
            JobRequestKey.objects.get_or_create(key=key, defaults={'job': job})

        # The counter's files onto the job and their lines.
        if line_items_data:
            from apps.jobs.services.counter_artwork import attach
            attach(job, staged_files, self.context['request'].user)

        return job


# ─────────────────────────────────────────────────────────────
# Job Transitions & Routing
# ─────────────────────────────────────────────────────────────

class JobTransitionSerializer(serializers.Serializer):
    to_status = serializers.CharField()
    notes     = serializers.CharField(required=False, allow_blank=True)


class JobAxisMoveSerializer(serializers.Serializer):
    """
    One move on one lifecycle axis. Deliberately does not validate
    to_state against a list here — legal next states depend on the job's
    current state and job_type, which the engine already owns. Validating
    in two places invites the two lists drifting apart.
    """
    axis     = serializers.ChoiceField(choices=['PAYMENT', 'WORK', 'HANDOVER'])
    to_state = serializers.CharField()
    notes    = serializers.CharField(required=False, allow_blank=True)


class JobHaltSerializer(serializers.Serializer):
    reason = serializers.ChoiceField(
        choices=[c[0] for c in JobHalt.Reason.choices]
    )
    # Optional by design — a mandatory note becomes ritual, the same text
    # typed every time, and tells you less than the reason code alone.
    note = serializers.CharField(required=False, allow_blank=True)


class JobRouteSerializer(serializers.Serializer):
    branch_id = serializers.IntegerField()
    notes     = serializers.CharField(required=False, allow_blank=True)


# ─────────────────────────────────────────────────────────────
# Cashier Payment
# ─────────────────────────────────────────────────────────────

class CashierPaymentSerializer(serializers.Serializer):
    deposit_percentage = serializers.ChoiceField(choices=[70, 100])
    # SPLIT and WALLET are not payment methods — split is a container for
    # legs that are themselves methods, and wallet is customer credit the
    # branch holds. Both are appended here rather than muddying the
    # registry, which answers "how did money arrive".
    payment_method     = serializers.ChoiceField(
        choices=pm.codes() + ['SPLIT', 'WALLET'],
        default='CASH',
    )
    momo_reference    = serializers.CharField(required=False, allow_blank=True)
    pos_approval_code = serializers.CharField(required=False, allow_blank=True)
    customer_phone    = serializers.CharField(required=False, allow_blank=True)
    # Send the receipt on WhatsApp too (17 Nov 2026): done by the server with
    # the payment, not by the screen afterwards, so it goes even if the
    # cashier closes the screen first.
    send_whatsapp     = serializers.BooleanField(required=False, default=False)
    company_name      = serializers.CharField(required=False, allow_blank=True)
    notes             = serializers.CharField(required=False, allow_blank=True)
    cash_tendered     = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, allow_null=True
    )
    change_given      = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, allow_null=True
    )
    # Part of a billed job's balance (3 Dec 2026). Ignored for any other job.
    amount            = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, allow_null=True
    )

    # Split payment legs
    split_legs = serializers.ListField(
        child=serializers.DictField(),
        required=False,
        allow_empty=True,
        default=list,
    )

    # Full credit
    credit_account_id = serializers.IntegerField(
        required=False, allow_null=True
    )

    # Partial credit
    partial_credit_amount  = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, allow_null=True
    )
    partial_credit_account = serializers.IntegerField(
        required=False, allow_null=True
    )

    # Wallet — saving overpayment as credit (add) instead of cash change
    wallet_credit_amount = serializers.DecimalField(
        max_digits=8, decimal_places=2, required=False, allow_null=True
    )
    wallet_consent = serializers.BooleanField(required=False, default=False)

    def validate_momo_reference(self, value):
        if value and not value.isdigit():
            raise serializers.ValidationError(
                'MoMo reference must contain digits only.'
            )
        if value and len(value) != 11:
            raise serializers.ValidationError(
                f'MoMo reference must be exactly 11 digits (got {len(value)}).'
            )
        return value

    def validate_split_legs(self, value):
        if not value:
            return value
        if len(value) != 2:
            raise serializers.ValidationError(
                'Split payment must have exactly 2 legs.'
            )
        for leg in value:
            method = leg.get('method', '')
            amount = leg.get('amount')
            entry = pm.get(method)
            if entry is None or not entry.can_split:
                raise serializers.ValidationError(
                    f'Invalid payment method in split leg: {method}'
                )
            if not amount or float(amount) <= 0:
                raise serializers.ValidationError(
                    'Each split leg must have a positive amount.'
                )
            if entry.requires:
                ref = leg.get('reference', '')
                if not ref:
                    raise serializers.ValidationError(
                        f'{entry.label} leg requires a reference.'
                    )
                if entry.requires_digits and (
                    not ref.isdigit() or len(ref) != entry.requires_digits
                ):
                    raise serializers.ValidationError(
                        f'{entry.label} reference must be exactly '
                        f'{entry.requires_digits} digits (got {len(ref)}).'
                    )
        return value

    def validate(self, attrs):
        method = attrs.get('payment_method', 'CASH')

        entry = pm.get(method)
        if entry and entry.requires and not attrs.get(entry.requires):
            raise serializers.ValidationError(
                {entry.requires: f'A reference is required for {entry.label} payments.'}
            )
        if method == 'SPLIT' and not attrs.get('split_legs'):
            raise serializers.ValidationError(
                {'split_legs': 'Split legs are required for split payments.'}
            )
        return attrs

# ─────────────────────────────────────────────────────────────
# Service Create
# ─────────────────────────────────────────────────────────────

class ServiceConsumableMappingSerializer(serializers.Serializer):
    """One consumable mapping submitted with a new service."""
    consumable_id      = serializers.IntegerField()
    quantity_per_unit  = serializers.DecimalField(max_digits=8, decimal_places=4, min_value=0.0001)
    applies_to_color   = serializers.BooleanField(default=True)
    applies_to_bw      = serializers.BooleanField(default=True)


class ServiceCreateSerializer(serializers.Serializer):
    name              = serializers.CharField(max_length=100)
    code              = serializers.CharField(max_length=20)
    category          = serializers.ChoiceField(choices=['INSTANT', 'PRODUCTION', 'DESIGN'])
    unit              = serializers.ChoiceField(
        choices=['PER_COPY', 'PER_PIECE', 'PER_SQFT', 'PER_SQCM', 'PER_JOB', 'PER_PAGE', 'PER_SHEET'],
        default='PER_PIECE',
    )
    paper_size        = serializers.CharField(max_length=10, default='A4')
    description       = serializers.CharField(allow_blank=True, default='')
    base_price        = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=0)
    color_multiplier  = serializers.DecimalField(max_digits=6, decimal_places=2, min_value=1, default='1.00')
    image             = serializers.ImageField(required=False, allow_null=True)
    sides             = serializers.ChoiceField(
        choices=['SINGLE', 'DOUBLE', 'NA'],
        default='SINGLE',
    )
    consumable_mappings = ServiceConsumableMappingSerializer(many=True, required=False, default=list)

    def validate_name(self, value):
        from apps.jobs.models import Service
        if Service.objects.filter(name__iexact=value).exists():
            raise serializers.ValidationError('A service with this name already exists.')
        return value

    def validate_code(self, value):
        from apps.jobs.models import Service
        code = value.upper().replace(' ', '-')
        if Service.objects.filter(code=code).exists():
            raise serializers.ValidationError('A service with this code already exists.')
        return code