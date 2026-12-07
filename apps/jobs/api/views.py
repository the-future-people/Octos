from rest_framework import generics, filters, status
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from rest_framework.parsers import MultiPartParser, FormParser
from django.db import models

from apps.jobs.models import Job, JobFile, Service, PricingRule, job_file
from apps.jobs.status_engine import JobStatusEngine
from apps.jobs.routing_engine import RoutingEngine
from apps.jobs.pricing_engine import PricingEngine
from apps.organization.models import Branch

from .serializers import (
    JobListSerializer, JobDetailSerializer, JobCreateSerializer,
    JobTransitionSerializer, JobRouteSerializer, JobFileUploadSerializer,
    ServiceSerializer, PricingRuleSerializer, CashierPaymentSerializer,
    JobAxisMoveSerializer, JobHaltSerializer,
)


# ─────────────────────────────────────────────────────────────────────────────
# Jobs
# ─────────────────────────────────────────────────────────────────────────────

from django.conf import settings as _settings

def _managers_set_company_prices(role):
    """
    While there is one branch, its manager sets the company's prices. When
    Octos goes multi-branch, set MANAGERS_SET_COMPANY_PRICES = False and
    only a Super Admin can.
    """
    return (getattr(_settings, 'MANAGERS_SET_COMPANY_PRICES', True)
            and role in ('BRANCH_MANAGER', 'REGIONAL_MANAGER', 'BELT_MANAGER'))


class JobListView(generics.ListAPIView):
    serializer_class   = JobListSerializer
    permission_classes = [IsAuthenticated]
    filter_backends    = [filters.SearchFilter]
    # The customer's fields are first_name / last_name / phone (18 Nov 2026):
    # the old contact_name / contact_phone made every search a server error.
    search_fields = ['job_number', 'title', 'customer__first_name', 'customer__last_name',
                     'customer__phone', 'customer__company_name']

    def get_queryset(self):
        user = self.request.user
        qs   = Job.objects.select_related(
            'branch', 'assigned_to', 'customer', 'intake_by'
        ).prefetch_related('halts')

        if hasattr(user, 'branch') and user.branch:
            qs = qs.filter(branch=user.branch)

        branch_id    = self.request.query_params.get('branch')
        job_type     = self.request.query_params.get('job_type')
        status_param = self.request.query_params.get('status')

        if self.request.query_params.get('company'):
            qs = qs.filter(branch__isnull=True)
        elif branch_id:
            qs = qs.filter(branch_id=branch_id)
        if job_type:
            qs = qs.filter(job_type=job_type)
        if status_param:
            qs = qs.filter(status=status_param)

        # Lifecycle queues. Each name maps to exactly one definition, here,
        # so the Jobs portal counters and the list they filter into can
        # never disagree about what "ready for pickup" means.
        queue = self.request.query_params.get('queue')
        if queue:
            qs = qs.exclude(status='CANCELLED')
            if queue == 'awaiting_payment':
                qs = qs.exclude(payment_state='SETTLED')
            elif queue == 'in_production':
                qs = qs.filter(work_state__in=[
                    'RECEIVED', 'IN_PRODUCTION', 'FINISHING', 'QUALITY_CHECK',
                ])
            elif queue == 'ready_for_pickup':
                qs = qs.filter(
                    work_state='DONE',
                    handover_state='AWAITING_COLLECTION',
                )
            elif queue == 'out_for_delivery':
                qs = qs.filter(handover_state='OUT_FOR_DELIVERY')
            elif queue == 'handed_over':
                qs = qs.filter(handover_state='HANDED_OVER')
            elif queue == 'halted':
                # Existence check, not a join filter. A LEFT JOIN gives a
                # NULL resumed_at to jobs with no halts at all, so filtering
                # on halts__resumed_at__isnull=True returned every job.
                from apps.jobs.models import JobHalt
                qs = qs.filter(
                    pk__in=JobHalt.objects.filter(
                        resumed_at__isnull=True,
                    ).values('job_id')
                )

        daily_sheet = self.request.query_params.get('daily_sheet')
        if daily_sheet:
            qs = qs.filter(daily_sheet_id=daily_sheet)

        customer = self.request.query_params.get('customer')
        if customer:
            qs = qs.filter(customer_id=customer)

        intake_by = self.request.query_params.get('intake_by')
        if intake_by == 'me':
            qs = qs.filter(intake_by=user)
        elif intake_by:
            qs = qs.filter(intake_by_id=intake_by)

        period = self.request.query_params.get('period')
        if period:
            from django.utils import timezone
            from datetime import timedelta
            now = timezone.now()
            since = {
                'day':   now.replace(hour=0, minute=0, second=0, microsecond=0),
                'week':  (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0),
                'month': now.replace(day=1, hour=0, minute=0, second=0, microsecond=0),
                'year':  now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0),
            }.get(period)
            if since:
                qs = qs.filter(created_at__gte=since)

        return qs


class JobDetailView(generics.RetrieveAPIView):
    serializer_class   = JobDetailSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        qs   = Job.objects.select_related(
            'branch', 'assigned_to', 'customer', 'intake_by'
        ).prefetch_related(
            'files', 'status_logs', 'halts', 'line_items__service',
        )

        if hasattr(user, 'branch') and user.branch:
            qs = qs.filter(branch=user.branch)

        return qs

    def retrieve(self, request, *args, **kwargs):
        """
        Prediction is stitched on rather than serialized, and only when
        asked for. Working out when a job will be ready walks the
        branch's opening hours and every station on its route — real work
        that the cashier and the branch manager have no use for on a job
        they are only reading.

        The coordinator's workspace asks for it, because the gap between
        what was promised and what the floor can actually do is the thing
        that decides whether a job jumps the queue.
        """
        response = super().retrieve(request, *args, **kwargs)
        if request.query_params.get('predict'):
            from apps.jobs.api.coordinator_views import _predicted_ready
            response.data['predicted'] = _predicted_ready(self.get_object())
        return response


class JobCreateView(generics.CreateAPIView):
    serializer_class   = JobCreateSerializer
    permission_classes = [IsAuthenticated]

    def perform_create(self, serializer):
        job = serializer.save()
        self._link_chat(job)
        from apps.core.broadcast import broadcast_invalidation
        broadcast_invalidation(job.branch.id, [
            'paymentQueue', 'jobStats', 'recentJobs',
            'jobs', 'todaySummary', 'attendant-stats',
            'attendant-my-jobs-recent', 'attendant-my-jobs',
            'cashierSummary',
        ])

    def _link_chat(self, job):
        """
        Recorded from a chat (17 Nov 2026): { conversation: <id> } with the job.
        Linked here, not by a second call from the screen afterwards, which
        could fail unseen. Then the receipt reaches the customer in that chat,
        even one writing from a WhatsApp username with no number.
        A chat this person can't see is ignored; a problem never undoes the job.
        """
        chat_id = self.request.data.get('conversation')
        if not chat_id:
            return
        import logging
        try:
            from apps.communications.services.access import visible_conversations
            from apps.communications.services.job_link import link_to_chat
            conversation = visible_conversations(self.request.user).filter(pk=chat_id).first()
            if conversation is not None:
                link_to_chat(conversation, job, self.request.user)
        except Exception:
            logging.getLogger(__name__).exception('Could not link %s to chat %s', job.job_number, chat_id)


class JobTransitionView(APIView):
    """
    POST /api/v1/jobs/<id>/transition/
    Body: { to_status, notes? }
    Advances job through its lifecycle using the status engine.
    Role-based guards are enforced inside the engine.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        from apps.core.finance_scope import get_branch_scope
        from apps.organization.models import Branch

        scope = get_branch_scope(request.user)
        allowed_branch_ids = Branch.objects.filter(scope['branch_filter']).values_list('pk', flat=True)

        try:
            job = Job.objects.get(pk=pk, branch_id__in=allowed_branch_ids)
        except Job.DoesNotExist:
            return Response(
                {'detail': 'Job not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        serializer = JobTransitionSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        try:
            result = JobStatusEngine.advance(
                job       = job,
                to_status = serializer.validated_data['to_status'],
                actor     = request.user,
                notes     = serializer.validated_data.get('notes', ''),
            )
            from apps.core.broadcast import broadcast_invalidation
            broadcast_invalidation(job.branch.id, [
                'jobs', 'job-detail', 'jobStats', 'recentJobs',
                'paymentQueue', 'attendant-my-jobs', 'attendant-my-jobs-recent',
            ])
            return Response(result)
        except PermissionError as e:
            return Response({'detail': str(e)}, status=status.HTTP_403_FORBIDDEN)
        except ValueError as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)


class JobAxisMoveView(APIView):
    """
    POST /api/v1/jobs/<id>/move/
    Body: { axis: PAYMENT|WORK|HANDOVER, to_state, notes? }

    Moves one lifecycle axis. Ownership and cross-axis rules are enforced
    inside the engine: the cashier owns payment, the coordinator owns work,
    the attendant owns handover, and an attendant can never release an
    unpaid job.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        from apps.jobs.api.scope import job_branch_scope
        from apps.core.broadcast import broadcast_invalidation

        scope = job_branch_scope(request.user)
        allowed_branch_ids = Branch.objects.filter(
            scope['branch_filter']
        ).values_list('pk', flat=True)

        try:
            job = Job.objects.get(pk=pk, branch_id__in=allowed_branch_ids)
        except Job.DoesNotExist:
            return Response({'detail': 'Job not found.'},
                            status=status.HTTP_404_NOT_FOUND)

        serializer = JobAxisMoveSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        axis   = serializer.validated_data['axis']
        engine = JobStatusEngine(job)
        method = {
            'PAYMENT'  : engine.move_payment,
            'WORK'     : engine.move_work,
            'HANDOVER' : engine.move_handover,
        }[axis]

        try:
            result = method(
                serializer.validated_data['to_state'],
                request.user,
                serializer.validated_data.get('notes', ''),
            )
        except PermissionError as e:
            return Response({'detail': str(e)}, status=status.HTTP_403_FORBIDDEN)
        except ValueError as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)

        broadcast_invalidation(job.branch.id, [
            'jobs', 'job-detail', 'jobStats', 'recentJobs',
            'paymentQueue', 'productionQueue', 'collectionQueue',
            'attendant-my-jobs', 'attendant-my-jobs-recent',
        ])
        return Response(result)


class JobHaltView(APIView):
    """
    POST /api/v1/jobs/<id>/halt/
    Body: { reason, note? }

    Stops work without losing the stage the job was in.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        from apps.jobs.api.scope import job_branch_scope
        from apps.core.broadcast import broadcast_invalidation

        scope = job_branch_scope(request.user)
        allowed_branch_ids = Branch.objects.filter(
            scope['branch_filter']
        ).values_list('pk', flat=True)

        try:
            job = Job.objects.get(pk=pk, branch_id__in=allowed_branch_ids)
        except Job.DoesNotExist:
            return Response({'detail': 'Job not found.'},
                            status=status.HTTP_404_NOT_FOUND)

        serializer = JobHaltSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        try:
            halt = JobStatusEngine(job).halt(
                reason = serializer.validated_data['reason'],
                actor  = request.user,
                note   = serializer.validated_data.get('note', ''),
            )
        except PermissionError as e:
            return Response({'detail': str(e)}, status=status.HTTP_403_FORBIDDEN)
        except ValueError as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)

        broadcast_invalidation(job.branch.id, [
            'jobs', 'job-detail', 'jobStats', 'productionQueue',
        ])
        return Response({
            'success'            : True,
            'halt_id'            : halt.id,
            'job_number'         : job.job_number,
            'reason'             : halt.reason,
            'work_state_at_halt' : halt.work_state_at_halt,
            'halted_at'          : halt.halted_at.isoformat(),
        }, status=status.HTTP_201_CREATED)


class JobResumeView(APIView):
    """
    POST /api/v1/jobs/<id>/resume/
    Closes the active halt. The work state was never overwritten, so the
    job picks up exactly where it stopped.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        from apps.jobs.api.scope import job_branch_scope
        from apps.core.broadcast import broadcast_invalidation

        scope = job_branch_scope(request.user)
        allowed_branch_ids = Branch.objects.filter(
            scope['branch_filter']
        ).values_list('pk', flat=True)

        try:
            job = Job.objects.get(pk=pk, branch_id__in=allowed_branch_ids)
        except Job.DoesNotExist:
            return Response({'detail': 'Job not found.'},
                            status=status.HTTP_404_NOT_FOUND)

        try:
            halt = JobStatusEngine(job).resume(actor=request.user)
        except PermissionError as e:
            return Response({'detail': str(e)}, status=status.HTTP_403_FORBIDDEN)
        except ValueError as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)

        broadcast_invalidation(job.branch.id, [
            'jobs', 'job-detail', 'jobStats', 'productionQueue',
        ])
        return Response({
            'success'    : True,
            'halt_id'    : halt.id,
            'job_number' : job.job_number,
            'work_state' : job.work_state,
            'resumed_at' : halt.resumed_at.isoformat(),
        })

# ─────────────────────────────────────────────────────────────────────────────
# Cashier
# ─────────────────────────────────────────────────────────────────────────────

class CashierQueueView(generics.ListAPIView):
    """
    GET /api/v1/jobs/cashier/queue/?kind=instant|processed

    Returns PENDING_PAYMENT jobs for the cashier's branch, oldest first
    so she works the queue in sequence.

    Instant and processed are separate queues because they are separate
    kinds of work: an instant job is a counter sale, while a processed
    job is taking a deposit on work that has to be made. The server
    decides which is which, from the job's type, so every portal that
    asks gets the same answer.

    No kind means the whole queue, which is what the sign-off wizard
    and older callers expect.
    """
    serializer_class   = JobListSerializer
    permission_classes = [IsAuthenticated]

    def get_serializer_context(self):
        # The payment modal shows the receipt's own item lines (13 Nov 2026).
        return {**super().get_serializer_context(), 'items_display': True}

    KINDS = {
        'instant'  : [Job.INSTANT],
        'processed': [Job.PRODUCTION, Job.DESIGN],
    }

    def _base_queryset(self):
        user = self.request.user
        qs   = Job.objects.select_related(
            'branch', 'customer', 'intake_by'
        ).filter(status=Job.PENDING_PAYMENT)

        if hasattr(user, 'branch') and user.branch:
            qs = qs.filter(branch=user.branch)

        return qs.order_by('created_at')  # FIFO

    def get_queryset(self):
        qs   = self._base_queryset()
        kind = self.request.query_params.get('kind')

        if kind in self.KINDS:
            qs = qs.filter(job_type__in=self.KINDS[kind])

        return qs

    def list(self, request, *args, **kwargs):
        """Both counts ride along, so a tab can show its badge without
        a second request for a queue it isn't displaying."""
        response = super().list(request, *args, **kwargs)
        base     = self._base_queryset()
        counts   = {
            kind: base.filter(job_type__in=types).count()
            for kind, types in self.KINDS.items()
        }
        if isinstance(response.data, dict):
            response.data['counts'] = counts
        else:
            response.data = {'results': response.data, 'counts': counts}
        return response

class CashierSummaryView(APIView):
    """
    GET /api/v1/jobs/cashier/summary/
    Returns today's payment totals per method for the cashier's branch.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from django.utils import timezone
        from apps.jobs.selectors.revenue_selectors import get_cashier_summary

        user = request.user
        if not hasattr(user, 'branch') or not user.branch:
            return Response(
                {'detail': 'User has no branch assigned.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        data = get_cashier_summary(user.branch, timezone.localdate())
        return Response(data)
       
class CashierBalancesView(APIView):
    """
    GET /api/v1/jobs/cashier/balances/
    Jobs with a balance owing, at the cashier's branch (owing.py: a deposit
    paid, or handed over unpaid): finished ones first, so the balance is
    taken before the attendant hands over (13 Nov 2026).
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from django.db.models import Case, IntegerField, Value, When

        branch = getattr(request.user, 'branch', None)
        if not branch:
            return Response({'detail': 'No branch assigned.'}, status=400)
        from apps.finance.services.owing import owing_jobs
        jobs = (owing_jobs([branch.pk])
                .annotate(finished=Case(When(work_state='DONE', then=Value(0)), default=Value(1),
                                        output_field=IntegerField()))
                .select_related('customer', 'intake_by')
                .order_by('finished', 'created_at'))
        rows = JobListSerializer(jobs, many=True, context={'request': request, 'items_display': True}).data
        bills = _bills_for([j.pk for j in jobs])
        for row, job in zip(rows, jobs):
            row['balance_due'] = f"{job.balance_due or 0:.2f}"
            row['amount_paid'] = f"{job.amount_paid or 0:.2f}"
            row['work_state'] = job.work_state
            row['handover_state'] = job.handover_state
            row['bill'] = bills.get(job.pk)
        total = sum((j.balance_due or 0) for j in jobs)
        return Response({'count': len(rows), 'total': f"{total:.2f}", 'results': rows})


class JobBillView(APIView):
    """
    GET  /api/v1/jobs/<id>/bill/   what the Bill it sheet shows
    POST /api/v1/jobs/<id>/bill/   Body: {reason?}. Bills the job to be paid later (3 Dec 2026).
    Branch manager and above (finance/services/billing.py).
    """
    permission_classes = [IsAuthenticated]

    def _job(self, request, pk):
        from apps.finance.services.billing import may_bill
        if not may_bill(request.user):
            return None, Response({'detail': 'Only the branch manager or the owner can bill work to be paid later.'},
                                  status=403)
        branch = getattr(request.user, 'branch', None)
        jobs = Job.objects.select_related('customer', 'branch')
        job = (jobs.filter(pk=pk, branch=branch).first() if branch else
               jobs.filter(pk=pk).first() if request.user.is_superuser else None)
        if job is None:
            return None, Response({'detail': 'Job not found.'}, status=404)
        return job, None

    def get(self, request, pk):
        from apps.finance.services.billing import preview
        job, refused = self._job(request, pk)
        return refused or Response(preview(job))

    def post(self, request, pk):
        from apps.finance.services.billing import CantBill, bill_later
        job, refused = self._job(request, pk)
        if refused:
            return refused
        try:
            invoice, sent, how = bill_later(job, request.user, str(request.data.get('reason') or '')[:300])
        except (CantBill, PermissionError) as why:
            return Response({'detail': str(why)}, status=400)
        return Response(_billed(invoice, sent, how), status=201)


def _billed(invoice, sent, how):
    """The answer after a bill, in words for the person who made it."""
    went = {'chat': 'sent to them on WhatsApp', 'template': 'sent to them on WhatsApp',
            'sms': 'sent to them by SMS'}.get(how, 'not sent: nothing reached them, so send it yourself')
    return {
        'detail': (f'{invoice.invoice_number} billed to {invoice.bill_to_name}: GHS {invoice.total:,.2f}, '
                   f'due {invoice.due_date:%a %d %b}. The invoice was {went}.'),
        'invoice_number': invoice.invoice_number,
        'invoice_id': invoice.pk,
        'due_date': invoice.due_date.isoformat(),
        'sent': sent,
        'how': how,
    }


def _bills_for(job_ids):
    """Billed jobs among these (3 Dec 2026): {job_id: {invoice_number, due_date, overdue_days}}."""
    from django.utils import timezone
    from apps.finance.models import Invoice
    today = timezone.localdate()
    bills = {}
    for inv in (Invoice.objects.filter(job_id__in=job_ids, pay_later=True).exclude(status=Invoice.PAID)
                .order_by('created_at')):
        bills[inv.job_id] = {
            'invoice_number': inv.invoice_number,
            'due_date': inv.due_date.isoformat() if inv.due_date else None,
            'overdue_days': max(0, (today - inv.due_date).days) if inv.due_date else 0,
        }
    return bills


class CashierBalanceConfirmView(APIView):
    """
    POST /api/v1/jobs/<id>/cashier/balance/   Body: as the payment confirm, without deposit_percentage.
    Takes exactly the balance on a deposit-paid job and settles it (13 Nov 2026).
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        from apps.jobs.services.balance_service import confirm_balance

        role = getattr(getattr(request.user, 'role', None), 'name', '')
        if role not in ('CASHIER', 'BRANCH_MANAGER'):
            return Response({'detail': 'Only the cashier takes payments.'}, status=403)
        branch = getattr(request.user, 'branch', None)
        job = Job.objects.filter(pk=pk, branch=branch).first() if branch else None
        if job is None:
            return Response({'detail': 'Job not found.'}, status=404)

        data = {**request.data, 'deposit_percentage': 100}
        serializer = CashierPaymentSerializer(data=data)
        serializer.is_valid(raise_exception=True)
        try:
            result = confirm_balance(job, serializer.validated_data, request.user)
        except ValueError as refused:
            return Response({'detail': str(refused)}, status=400)
        _queue_whatsapp_receipt(result, serializer.validated_data)
        return Response(result)


class CashierConfirmPaymentView(APIView):
    """
    POST /api/v1/jobs/<id>/cashier/confirm/
    Body: { deposit_percentage: 70|100, notes? }

    Cashier selects the deposit tier, system calculates amount_paid,
    then advances the job to PAID via the status engine.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        from apps.jobs.services.cashier_service import confirm_payment

        try:
            job = Job.objects.get(pk=pk, status=Job.PENDING_PAYMENT)
        except Job.DoesNotExist:
            return Response(
                {'detail': 'Job not found or not awaiting payment.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        serializer = CashierPaymentSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        try:
            result = confirm_payment(job, serializer.validated_data, request.user)
        except (ValueError, PermissionError) as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)

        _queue_whatsapp_receipt(result, serializer.validated_data)
        return Response(result)


def _queue_whatsapp_receipt(result, data):
    """
    With send_whatsapp: the receipt goes on WhatsApp in the background, and
    the reply says so, or why it can't (17 Nov 2026). Never fails the payment.
    """
    if not data.get('send_whatsapp') or not result.get('receipt_id'):
        return
    import logging
    from apps.finance.models import Receipt
    from apps.finance.receipt_engine import ReceiptEngine
    try:
        receipt = Receipt.objects.select_related('job__branch', 'daily_sheet__branch').get(pk=result['receipt_id'])
        branch = receipt.job.branch if receipt.job_id else receipt.daily_sheet.branch
        queued, reason = ReceiptEngine(branch).queue_whatsapp(receipt)
        result['whatsapp'] = {'queued': queued, 'detail': 'Sending on WhatsApp.' if queued else reason}
    except Exception:
        logging.getLogger(__name__).exception('Could not queue the WhatsApp receipt %s', result.get('receipt_id'))
        result['whatsapp'] = {'queued': False, 'detail': "WhatsApp couldn't be reached just now. Try again, or print it."}
class JobFileUploadView(APIView):
    """
    POST /api/v1/jobs/<id>/files/
    Upload a file attachment to a job.
    """
    permission_classes = [IsAuthenticated]
    parser_classes     = [MultiPartParser, FormParser]

    def post(self, request, pk):
        from apps.core.finance_scope import get_branch_scope
        from apps.organization.models import Branch

        scope = get_branch_scope(request.user)
        allowed_branch_ids = Branch.objects.filter(scope['branch_filter']).values_list('pk', flat=True)

        try:
            job = Job.objects.get(pk=pk, branch_id__in=allowed_branch_ids)
        except Job.DoesNotExist:
            return Response(
                {'detail': 'Job not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        serializer = JobFileUploadSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        job_file = JobFile.objects.create(
            job=job,
            uploaded_by=request.user,
            **serializer.validated_data,
        )
        # Measured after the row exists, reading back from storage rather
        # than from the request. The bytes on disk are what will be served
        # later, so they are what should be measured — and a file that
        # cannot be read must not fail the upload it arrived on.
        from apps.jobs.services.file_metadata import extract
        extract(job_file)

        from .serializers import JobFileSerializer
        return Response(
            JobFileSerializer(job_file).data,
            status=status.HTTP_201_CREATED,
        )


# ─────────────────────────────────────────────────────────────────────────────
# Routing
# ─────────────────────────────────────────────────────────────────────────────

class JobRouteSuggestView(APIView):
    """GET /api/v1/jobs/<id>/route/suggest/?service=<id>"""
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        try:
            job = Job.objects.select_related('branch').get(pk=pk)
        except Job.DoesNotExist:
            return Response({'detail': 'Job not found.'}, status=status.HTTP_404_NOT_FOUND)

        service_id = request.query_params.get('service')
        if not service_id:
            return Response({'detail': 'service query param is required.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            service = Service.objects.get(pk=service_id)
        except Service.DoesNotExist:
            return Response({'detail': 'Service not found.'}, status=status.HTTP_404_NOT_FOUND)

        result = RoutingEngine.suggest(job=job, service=service)

        if result['success']:
            result['suggestions'] = [
                {
                    'branch_id'           : s['branch_id'],
                    'branch_name'         : s['branch_name'],
                    'branch_code'         : s['branch_code'],
                    'score'               : s['score'],
                    'ring'                : s['ring'],
                    'is_hq'               : s['is_hq'],
                    'load_percentage'     : s['load_percentage'],
                    'is_superheavy_route' : s['is_superheavy_route'],
                }
                for s in result['suggestions']
            ]
            if result['top_suggestion']:
                top = result['top_suggestion']
                result['top_suggestion'] = {
                    'branch_id'   : top['branch_id'],
                    'branch_name' : top['branch_name'],
                    'score'       : top['score'],
                    'is_hq'       : top['is_hq'],
                }

        return Response(result)


class JobRouteConfirmView(APIView):
    """POST /api/v1/jobs/<id>/route/confirm/"""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        try:
            job = Job.objects.get(pk=pk)
        except Job.DoesNotExist:
            return Response({'detail': 'Job not found.'}, status=status.HTTP_404_NOT_FOUND)

        serializer = JobRouteSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        try:
            branch = Branch.objects.get(pk=serializer.validated_data['branch_id'])
        except Branch.DoesNotExist:
            return Response({'detail': 'Branch not found.'}, status=status.HTTP_404_NOT_FOUND)

        job.assigned_to    = branch
        job.is_routed      = True
        job.routing_reason = serializer.validated_data.get('notes', '')
        job.save(update_fields=['assigned_to', 'is_routed', 'routing_reason', 'updated_at'])

        return Response({
            'success'      : True,
            'job_number'   : job.job_number,
            'routed_to'    : branch.name,
            'routed_to_id' : branch.id,
        })


# ─────────────────────────────────────────────────────────────────────────────
# Services & Pricing
# ─────────────────────────────────────────────────────────────────────────────

class ServiceListView(generics.ListAPIView):
    serializer_class   = ServiceSerializer
    permission_classes = [IsAuthenticated]
    pagination_class   = None

    def get_queryset(self):
        qs       = Service.objects.filter(is_active=True)
        category = self.request.query_params.get('category')
        if category:
            qs = qs.filter(category=category)
        return qs

    def list(self, request, *args, **kwargs):
        from django.core.cache import cache
        category   = request.query_params.get('category', '__all__')
        cache_key  = f'services:list:{category}'
        cached     = cache.get(cache_key)
        if cached is not None:
            from rest_framework.response import Response
            return Response(cached)
        response = super().list(request, *args, **kwargs)
        cache.set(cache_key, response.data, 1800)
        return response

class ServiceCreateView(APIView):
    """
    POST /api/v1/jobs/services/create/
    Create a new service with pricing rule and optional consumable mappings.
    """
    permission_classes = [IsAuthenticated]
    parser_classes     = [MultiPartParser, FormParser]

    def post(self, request):
        from apps.jobs.api.serializers import ServiceCreateSerializer
        from apps.jobs.services.job_service import create_service

        serializer = ServiceCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        # Prices are company-wide: a new service's price is the company's,
        # never one branch's.
        try:
            service = create_service(
                user              = request.user,
                branch            = None,
                validated_data    = serializer.validated_data,
                raw_mappings_json = request.data.get('consumable_mappings'),
            )
        except (ValueError, PermissionError) as err:
            # "Already exists", "invalid price": said plainly, not a crash.
            return Response({'detail': str(err)}, status=status.HTTP_400_BAD_REQUEST)

        # Bust the services list cache so new service is immediately visible
        from django.core.cache import cache
        cache.delete('services:list:__all__')
        for cat in ('INSTANT', 'PRODUCTION', 'DESIGN'):
            cache.delete(f'services:list:{cat}')

        return Response(ServiceSerializer(service).data, status=status.HTTP_201_CREATED)
    
class PricingRuleListView(generics.ListAPIView):
    serializer_class   = PricingRuleSerializer
    permission_classes = [IsAuthenticated]
    # The catalogue needs every price at once, not a first page of them.
    pagination_class   = None

    def get_queryset(self):
        qs         = PricingRule.objects.select_related('service', 'branch').filter(is_active=True)
        branch_id  = self.request.query_params.get('branch')
        service_id = self.request.query_params.get('service')
        if self.request.query_params.get('company'):
            qs = qs.filter(branch__isnull=True)
        elif branch_id:
            qs = qs.filter(branch_id=branch_id)
        if service_id:
            qs = qs.filter(service_id=service_id)
        return qs

class PricingRuleDetailView(APIView):
    """
    PATCH /api/v1/jobs/pricing/<id>/
    Update base_price and color_multiplier for a pricing rule.
    Restricted to Branch Managers and above, scoped to their branch.
    """
    permission_classes = [IsAuthenticated]

    def patch(self, request, pk):
        from apps.core.finance_scope import get_branch_scope

        role = getattr(getattr(request.user, 'role', None), 'name', '')
        if role not in ('BRANCH_MANAGER', 'REGIONAL_MANAGER', 'BELT_MANAGER', 'SUPER_ADMIN'):
            return Response(
                {'detail': 'You do not have permission to modify pricing.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        try:
            rule = PricingRule.objects.get(pk=pk)
        except PricingRule.DoesNotExist:
            return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        # Company-wide prices: Super Admin, and managers while that is allowed.
        if rule.branch_id is None and role != 'SUPER_ADMIN' and not _managers_set_company_prices(role):
            return Response(
                {'detail': 'Only a Super Admin can modify company-wide default pricing.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        if rule.branch_id is not None:
            from apps.organization.models import Branch
            scope = get_branch_scope(request.user)
            allowed_branch_ids = set(
                Branch.objects.filter(scope['branch_filter']).values_list('pk', flat=True)
            )
            if rule.branch_id not in allowed_branch_ids:
                return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        if 'base_price' in request.data:
            rule.base_price = request.data['base_price']
        if 'color_multiplier' in request.data:
            rule.color_multiplier = request.data['color_multiplier']
        if 'bulk_prices' in request.data:
            # Bulk prices, counted on the whole line (17 Nov 2026).
            checked = PricingRuleSerializer(rule, data={'bulk_prices': request.data['bulk_prices']}, partial=True)
            if not checked.is_valid():
                return Response(checked.errors, status=status.HTTP_400_BAD_REQUEST)
            rule.bulk_prices = checked.validated_data['bulk_prices']
        was = PricingRule.objects.filter(pk=rule.pk).values('base_price', 'color_multiplier', 'bulk_prices').first()
        rule.save(update_fields=['base_price', 'color_multiplier', 'bulk_prices', 'updated_at'])
        _record_price_change(request.user, rule, was)

        return Response(PricingRuleSerializer(rule).data)

def _record_price_change(user, rule, was):
    """Who changed a price, from what to what: for the day's checks (7 Dec 2026)."""
    try:
        from apps.spine import kinds
        from apps.spine.models import Event
        from apps.spine.recorder import record
        before = f"GHS {was['base_price']}" if was else 'new'
        if was and str(was['base_price']) == str(rule.base_price) and was['bulk_prices'] == rule.bulk_prices \
                and str(was['color_multiplier']) == str(rule.color_multiplier):
            return
        where = rule.branch.name if rule.branch_id else 'all branches'
        record(kinds.PRICE_CHANGED, actor=Event.STAFF, actor_user=user, branch=rule.branch,
               reason=f'{rule.service.name} at {where}',
               payload={'service': f'{rule.service.name} ({where})', 'was': before, 'now': f'GHS {rule.base_price}',
                        'rule': rule.pk})
    except Exception:
        import logging
        logging.getLogger(__name__).exception('Price change not recorded for rule %s', rule.pk)


class PricingRuleCreateView(APIView):
    """
    POST /api/v1/jobs/pricing/
    Create a pricing rule for a service at a branch.
    Restricted to Branch Managers and above, scoped to their branch.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from decimal import Decimal
        from apps.core.finance_scope import get_branch_scope

        role = getattr(getattr(request.user, 'role', None), 'name', '')
        if role not in ('BRANCH_MANAGER', 'REGIONAL_MANAGER', 'BELT_MANAGER', 'SUPER_ADMIN'):
            return Response(
                {'detail': 'You do not have permission to create pricing rules.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        target_branch_id = request.data.get('branch')

        company = target_branch_id in (None, '', 'null')
        if company and role != 'SUPER_ADMIN' and not _managers_set_company_prices(role):
            return Response(
                {'detail': 'Only a Super Admin can set company-wide prices.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        # One company price per service: setting it again updates it rather
        # than leaving two active prices that disagree.
        if company:
            existing = PricingRule.objects.filter(
                service_id=request.data.get('service'), branch__isnull=True, is_active=True,
            ).first()
            if existing:
                existing.base_price = Decimal(str(request.data['base_price']))
                existing.color_multiplier = Decimal(str(request.data.get('color_multiplier', '1.00')))
                existing.save(update_fields=['base_price', 'color_multiplier', 'updated_at'])
                return Response(PricingRuleSerializer(existing).data)

        if target_branch_id not in (None, '', 'null'):
            scope = get_branch_scope(request.user)
            allowed_branch_ids = set(
                Branch.objects.filter(scope['branch_filter']).values_list('pk', flat=True)
            )
            if int(target_branch_id) not in allowed_branch_ids:
                return Response(
                    {'detail': 'You do not have permission to set pricing for this branch.'},
                    status=status.HTTP_403_FORBIDDEN,
                )

        try:
            rule = PricingRule.objects.create(
                service          = Service.objects.get(pk=request.data['service']),
                branch           = Branch.objects.get(pk=target_branch_id) if target_branch_id not in (None, '', 'null') else None,
                base_price       = Decimal(str(request.data['base_price'])),
                color_multiplier = Decimal(str(request.data.get('color_multiplier', '1.00'))),
                is_active        = True,
            )
        except Service.DoesNotExist:
            return Response({'detail': 'Service not found.'}, status=status.HTTP_404_NOT_FOUND)
        except Branch.DoesNotExist:
            return Response({'detail': 'Branch not found.'}, status=status.HTTP_404_NOT_FOUND)
        except Exception as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)

        _record_price_change(request.user, rule, None)
        return Response(PricingRuleSerializer(rule).data, status=status.HTTP_201_CREATED)

class PriceBulkView(APIView):
    """
    GET /api/v1/jobs/price/bulk/?branch=<id>
    Returns base pricing for all active services at a branch.
    Used by the frontend to calculate prices locally without round trips.
    Cached 5 minutes per branch.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from django.core.cache import cache
        from apps.jobs.models import PricingRule

        branch_id = request.query_params.get('branch')
        if not branch_id:
            return Response({'detail': 'branch is required.'}, status=status.HTTP_400_BAD_REQUEST)

        cache_key = f'price_bulk:{branch_id}'
        cached = cache.get(cache_key)
        if cached is not None:
            return Response(cached)

        try:
            branch = Branch.objects.get(pk=branch_id)
        except Branch.DoesNotExist:
            return Response({'detail': 'Branch not found.'}, status=status.HTTP_404_NOT_FOUND)

        # Only allow access to own branch unless RM or above
        user_branch = getattr(request.user, 'branch', None)
        user_role   = getattr(getattr(request.user, 'role', None), 'name', '')
        if user_role not in ('REGIONAL_MANAGER', 'BRANCH_MANAGER') and user_branch and user_branch.id != branch.id:
            return Response({'detail': 'Access denied.'}, status=status.HTTP_403_FORBIDDEN)

        # Fetch branch-specific rules
        branch_rules = {
            r.service_id: r
            for r in PricingRule.objects.filter(
                branch=branch, is_active=True
            ).select_related('service')
        }
        # Fetch company-wide fallback rules
        default_rules = {
            r.service_id: r
            for r in PricingRule.objects.filter(
                branch__isnull=True, is_active=True
            ).select_related('service')
        }

        result = {}
        all_service_ids = set(branch_rules) | set(default_rules)
        for sid in all_service_ids:
            rule = branch_rules.get(sid) or default_rules.get(sid)
            if rule:
                result[sid] = {
                    'base_price':       str(rule.base_price),
                    'color_multiplier': str(rule.color_multiplier),
                    'unit':             rule.service.unit,
                    'pricing_tiers':    rule.pricing_tiers,
                    'source':           'branch' if sid in branch_rules else 'default',
                }

        cache.set(cache_key, result, 300)
        return Response(result)


class PriceCalculateView(APIView):
    """
    GET /api/v1/jobs/price/calculate/?service=&branch=&quantity=&pages=&is_color=
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        service_id = request.query_params.get('service')
        branch_id  = request.query_params.get('branch')

        if not service_id or not branch_id:
            return Response(
                {'detail': 'service and branch are required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            quantity = int(request.query_params.get('quantity', 1))
            pages    = int(request.query_params.get('pages', 1))
        except ValueError:
            return Response(
                {'detail': 'quantity and pages must be integers.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        is_color = request.query_params.get('is_color', 'false').lower() == 'true'

        try:
            service = Service.objects.get(pk=service_id)
            branch  = Branch.objects.get(pk=branch_id)
        except Service.DoesNotExist:
            return Response({'detail': 'Service not found.'}, status=status.HTTP_404_NOT_FOUND)
        except Branch.DoesNotExist:
            return Response({'detail': 'Branch not found.'}, status=status.HTTP_404_NOT_FOUND)

        # Anything the service's spec_template declares, carried through
        # as given. Naming each field here is how ring_size and
        # output_mode ended up hardcoded in three places.
        reserved = {'service', 'branch', 'quantity', 'is_color'}
        specs    = {
            key: value for key, value in request.query_params.items()
            if key not in reserved
        }
        if specs.get('pages'):
            try:
                specs['pages'] = int(specs['pages'])
            except ValueError:
                return Response({'detail': 'pages must be a whole number.'},
                                status=status.HTTP_400_BAD_REQUEST)
        # A size as measured, 2.5 or 36.75 inches (26 Nov 2026): it was cut
        # to a whole number. Only the money is rounded, by quote_line.
        from decimal import Decimal, InvalidOperation
        for key in ('width_in', 'height_in'):
            if specs.get(key):
                try:
                    size = Decimal(str(specs[key]))
                except InvalidOperation:
                    size = None
                if size is None or not size.is_finite() or size <= 0:
                    return Response({'detail': f'{key} must be a size in inches, like 2.5.'},
                                    status=status.HTTP_400_BAD_REQUEST)
                specs[key] = float(size.quantize(Decimal('0.01')))
        specs['is_color'] = is_color

        from apps.jobs.pricing_engine import quote_line
        result = quote_line(
            service        = service,
            branch         = branch,
            specifications = specs,
            quantity       = quantity,
        )
        if not result.get('success'):
            return Response(result, status=status.HTTP_400_BAD_REQUEST)
        return Response(result)

class SaveDraftView(APIView):
    """
    POST /api/v1/jobs/drafts/save/
    Auto-saves an in-progress job as a DRAFT.
    Called when attendant closes the NJ modal with items in cart.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from apps.jobs.services.job_service import save_draft

        branch = getattr(request.user, 'branch', None)
        if not branch:
            return Response({'detail': 'User has no branch assigned.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            result = save_draft(request.user, branch, request.data)
        except ValueError as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(result, status=status.HTTP_201_CREATED)
class LateJobView(APIView):
    """
    POST /api/v1/jobs/late/
    BM creates a post-closing job after branch closing time.
    Requires a mandatory reason. Job goes directly to cashier queue.
    Logged with BM name, timestamp and reason for HQ audit.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from apps.jobs.services.job_service import create_late_job
        from apps.jobs.api.serializers import JobListSerializer

        branch = getattr(request.user, 'branch', None)
        if not branch:
            return Response({'detail': 'No branch assigned.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            job = create_late_job(request.user, branch, request.data)
        except PermissionError as e:
            return Response({'detail': str(e)}, status=status.HTTP_403_FORBIDDEN)
        except ValueError as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            JobListSerializer(job, context={'request': request}).data,
            status=status.HTTP_201_CREATED,
        )
class DraftListView(generics.ListAPIView):
    """
    GET /api/v1/jobs/drafts/
    Returns all active DRAFT jobs for the user's branch.
    Ordered oldest first so attendants work the queue.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from apps.jobs.models import Job
        from django.utils import timezone

        branch = getattr(request.user, 'branch', None)
        if not branch:
            return Response([])

        drafts = Job.objects.filter(
            branch           = branch,
            status           = Job.DRAFT,
            draft_expires_at__gt = timezone.now(),
        ).prefetch_related('line_items__service').order_by('created_at')

        data = []
        for j in drafts:
            items = j.line_items.all()
            data.append({
                'id'            : j.id,
                'job_number'    : j.job_number,
                'title'         : j.title,
                'estimated_cost': str(j.estimated_cost or 0),
                'created_at'    : j.created_at.isoformat(),
                'expires_at'    : j.draft_expires_at.isoformat(),
                'intake_by'     : j.intake_by.full_name if j.intake_by else '—',
                'line_items'    : [
                    {
                        'service'   : item.service_id,
                        'service_name': item.service.name,
                        'pages'     : item.pages,
                        'sets'      : item.sets,
                        'quantity'  : item.quantity,
                        'is_color'  : item.is_color,
                        'paper_size': item.paper_size,
                        'sides'     : item.sides,
                        'unit_price': str(item.unit_price),
                        'line_total': str(item.line_total),
                        'label'     : item.label,
                    }
                    for item in items
                ],
            })

        return Response(data)


class DiscardDraftView(APIView):
    """
    POST /api/v1/jobs/drafts/<pk>/discard/
    Marks a draft as ABANDONED — kept for analytics, not resumable.
    Status change now goes through JobStatusEngine for a consistent
    audit trail with every other transition in the system.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        from apps.jobs.models import Job
        from django.utils import timezone

        try:
            job = Job.objects.get(pk=pk, status=Job.DRAFT)
        except Job.DoesNotExist:
            return Response(
                {'detail': 'Draft not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        if job.branch != getattr(request.user, 'branch', None):
            return Response(
                {'detail': 'Access denied.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        try:
            JobStatusEngine.advance(
                job       = job,
                to_status = Job.CANCELLED,
                actor     = request.user,
                notes     = 'Draft discarded by attendant.',
            )
        except (ValueError, PermissionError) as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)

        job.abandoned_at = timezone.now()
        job.save(update_fields=['abandoned_at', 'updated_at'])

        return Response({'detail': 'Draft discarded.'})

class ServicePerformanceView(APIView):
    """
    GET /api/v1/jobs/reports/services/?period=day|week|month|year
    Returns service performance stats for the branch.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from django.db.models import Sum, Count
        from django.utils import timezone
        from datetime import timedelta
        from apps.jobs.models import JobLineItem

        branch = getattr(request.user, 'branch', None)
        if not branch:
            return Response({'detail': 'No branch assigned.'}, status=400)

        period = request.query_params.get('period', 'month')
        now    = timezone.now()

        if period == 'day':
            since = now.replace(hour=0, minute=0, second=0, microsecond=0)
        elif period == 'week':
            since = now - timedelta(days=now.weekday())
            since = since.replace(hour=0, minute=0, second=0, microsecond=0)
        elif period == 'year':
            since = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
        else:  # month
            since = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

        qs = JobLineItem.objects.filter(
            job__branch=branch,
            job__status='COMPLETE',
            job__created_at__gte=since,
        ).values(
            'service__name'
        ).annotate(
            job_count  = Count('job', distinct=True),
            revenue    = Sum('line_total'),
        ).order_by('-revenue')

        total_revenue = sum(float(r['revenue'] or 0) for r in qs)

        data = [
            {
                'service'   : r['service__name'],
                'job_count' : r['job_count'],
                'revenue'   : str(r['revenue'] or 0),
                'percentage': round(float(r['revenue'] or 0) / total_revenue * 100, 1)
                              if total_revenue else 0,
            }
            for r in qs
        ]

        return Response({'period': period, 'since': since.isoformat(), 'services': data})

class JobStatsView(APIView):
    """
    GET /api/v1/jobs/stats/?daily_sheet=<id>
    Returns aggregated branch stats + personal attendant stats.
    Personal stats require the requesting user to have jobs on the sheet.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from apps.jobs.selectors.stats_selectors import get_branch_stats, get_personal_stats

        user   = request.user
        branch = getattr(user, 'branch', None)
        if not branch:
            return Response({'detail': 'No branch assigned.'}, status=400)

        sheet_id = request.query_params.get('daily_sheet')

        period   = request.query_params.get('period')
        job_type = request.query_params.get('job_type')
        branch_stats = get_branch_stats(branch, sheet_id, period=period, job_type=job_type)

        personal = {}
        try:
            personal = get_personal_stats(user, branch, sheet_id)
        except Exception:
            pass  # never let personal stats break branch stats

        return Response({**branch_stats, 'personal': personal})

class ActiveWorkloadView(APIView):
    """
    GET /api/v1/jobs/workload/
    Returns active workload counts for the BM Overview.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from apps.jobs.selectors.stats_selectors import get_active_workload

        branch = getattr(request.user, 'branch', None)
        if not branch:
            return Response({'detail': 'No branch assigned.'}, status=400)

        return Response(get_active_workload(branch))
    
    
class JobMarkCollectedView(APIView):
    """
    POST /api/v1/jobs/<id>/mark-collected/   Body: { reason, note? }
    From the BM's Ready for pickup page (12 Nov 2026): clears a backlog of jobs
    collected long ago or made as tests. Through the status engine, so only an
    allowed role, never a job with money owing, always logged with who and why.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        from apps.jobs.services.mark_collected import Refused, mark_collected

        branch = getattr(request.user, 'branch', None)
        job = Job.objects.filter(pk=pk, branch=branch).first() if branch else None
        if job is None:
            return Response({'detail': 'Job not found.'}, status=404)
        try:
            mark_collected(job, request.user, request.data.get('reason', ''), request.data.get('note', ''))
        except Refused as refused:
            return Response({'detail': str(refused)}, status=400)
        return Response({'job_number': job.job_number, 'handover_state': job.handover_state})


class JobFileView(APIView):
    """
    GET /api/v1/jobs/<id>/file/
    The job's complete file for the BM's job page (13 Nov 2026): owner, facts,
    items, every payment and receipt, and its history with who and when.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        from apps.jobs.services.job_file import build

        branch = getattr(request.user, 'branch', None)
        job = Job.objects.filter(pk=pk, branch=branch).select_related('customer', 'intake_by').first() if branch else None
        if job is None:
            return Response({'detail': 'Job not found.'}, status=404)
        from apps.finance.services.billing import may_bill
        return Response({**build(job), 'may_bill': may_bill(request.user)})


class JobRemindView(APIView):
    """POST /api/v1/jobs/<id>/remind/  The pickup reminder, now (13 Nov 2026)."""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        from apps.jobs.services.job_file import remind_now

        branch = getattr(request.user, 'branch', None)
        job = Job.objects.filter(pk=pk, branch=branch).first() if branch else None
        if job is None:
            return Response({'detail': 'Job not found.'}, status=404)
        try:
            how = remind_now(job, request.user)
        except ValueError as refused:
            return Response({'detail': str(refused)}, status=400)
        return Response({'detail': f'Reminder sent by {"WhatsApp" if how == "whatsapp" else "SMS"}.'})


class WorkloadListView(APIView):
    """
    GET /api/v1/jobs/workload/<view>/
    The jobs behind one Overview tile (12 Nov 2026), from the same definition
    the tile counts with. view: pending_payment, in_production,
    ready_for_pickup, awaiting_feedback, overdue.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, view):
        from apps.jobs.selectors.workload_selectors import WORKLOAD_VIEWS, get_workload_list

        branch = getattr(request.user, 'branch', None)
        if not branch:
            return Response({'detail': 'No branch assigned.'}, status=400)
        if view not in WORKLOAD_VIEWS:
            return Response({'detail': 'No such workload page.'}, status=404)
        return Response(get_workload_list(branch, view))


class JobHistoryView(APIView):
    """
    GET /api/v1/jobs/history/
    
    Aggregated job history at any drill-down level.
    
    Params:
      level = year | month | week | day
      year  = 2026
      month = 3  (1-12)
      week  = 1  (week number within month, 1-5)
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from apps.jobs.selectors.job_selectors import (
            get_year_level, get_month_level, get_week_level, get_day_level,
        )

        user   = request.user
        branch = getattr(user, 'branch', None)
        if not branch:
            return Response({'detail': 'No branch assigned.'}, status=400)

        level = request.query_params.get('level', 'year')
        year  = request.query_params.get('year')
        month = request.query_params.get('month')
        week  = request.query_params.get('week')

        year  = int(year)  if year  else None
        month = int(month) if month else None
        week  = int(week)  if week  else None

        base_qs = Job.objects.filter(branch=branch)

        if level == 'year':
            return Response(get_year_level(base_qs, branch))
        elif level == 'month' and year:
            return Response(get_month_level(base_qs, branch, year))
        elif level == 'week' and year and month:
            return Response(get_week_level(base_qs, branch, year, month))
        elif level == 'day' and year and month and week is not None:
            data = get_day_level(base_qs, branch, year, month, week)
            if data is None:
                return Response({'detail': 'Week not found.'}, status=400)
            return Response(data)
        else:
            return Response({'detail': 'Invalid parameters.'}, status=400)

class IntakeHeldQueueView(APIView):
    """
    GET /api/v1/jobs/intake-held/
    Returns INTAKE_HELD jobs for the cashier's branch that genuinely
    predate this cashier's current shift — i.e. real overnight backlog
    from before this morning's float acknowledgment, not anything
    recorded during the live session itself.

    Without this cutoff, any INTAKE_HELD job created later the same
    day (e.g. a BM late job entered mid-afternoon) would surface
    immediately on the next portal refresh, rather than waiting for
    tomorrow's morning handover — which is the intended design.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from apps.finance.models import CashierFloat

        branch = getattr(request.user, 'branch', None)
        if not branch:
            return Response(
                {'detail': 'No branch assigned.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        active_float = CashierFloat.objects.filter(
            cashier=request.user,
            is_signed_off=False,
        ).order_by('-created_at').first()

        if not active_float or not active_float.morning_acknowledged_at:
            # No active shift, or float not yet acknowledged this morning —
            # FloatAcknowledgeModal blocks first anyway, but stay empty
            # here rather than guessing a cutoff.
            return Response([])

        jobs = Job.objects.filter(
            branch      = branch,
            status      = Job.INTAKE_HELD,
            daily_sheet = None,
            created_at__lt = active_float.morning_acknowledged_at,
        ).select_related(
            'intake_by', 'customer'
        ).prefetch_related(
            'line_items__service'
        ).order_by('created_at')

        data = [
            {
                'id'             : j.id,
                'job_number'     : j.job_number,
                'title'          : j.title,
                'estimated_cost' : str(j.estimated_cost or 0),
                'cash_tendered'  : str(j.cash_tendered or 0),
                'recorded_by'    : j.intake_by.full_name if j.intake_by else '—',
                'recorded_at'    : j.created_at.isoformat(),
                'post_closing_reason': j.post_closing_reason,
                'customer_name'  : j.customer.full_name if j.customer else 'Walk-in',
                'line_items'     : [
                    {
                        'label'     : li.label or li.service.name,
                        'line_total': str(li.line_total),
                        'quantity'  : li.quantity,
                        'pages'     : li.pages,
                    }
                    for li in j.line_items.all()
                ],
            }
            for j in jobs
        ]

        return Response(data)


class ResolveHandoverView(APIView):
    """
    POST /api/v1/jobs/<id>/resolve-handover/
    Cashier confirms receipt of cash for an INTAKE_HELD job.
    Links the job to today's sheet and moves it to PENDING_PAYMENT
    via JobStatusEngine — this is now logged like any other transition.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        from django.utils import timezone
        from apps.finance.sheet_engine import SheetEngine

        branch = getattr(request.user, 'branch', None)
        if not branch:
            return Response(
                {'detail': 'No branch assigned.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            job = Job.objects.get(
                pk          = pk,
                branch      = branch,
                status      = Job.INTAKE_HELD,
                daily_sheet = None,
            )
        except Job.DoesNotExist:
            return Response(
                {'detail': 'Job not found or not in INTAKE_HELD state.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        # Get or open today's sheet
        sheet, _ = SheetEngine(branch).get_or_open_today()
        if not sheet:
            return Response(
                {'detail': 'No active sheet for today.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Advance through the engine — logged in JobStatusLog like any
        # other transition, closing the audit-trail gap this used to have.
        try:
            JobStatusEngine.advance(
                job       = job,
                to_status = Job.PENDING_PAYMENT,
                actor     = request.user,
                notes     = 'Morning handover affirmed by cashier.',
            )
        except (ValueError, PermissionError) as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)

        # Link to today's sheet and record who resolved the handover
        job.daily_sheet          = sheet
        job.handover_resolved_at = timezone.now()
        job.handover_resolved_by = request.user
        job.save(update_fields=[
            'daily_sheet', 'handover_resolved_at', 'handover_resolved_by', 'updated_at',
        ])

        return Response({
            'id'        : job.id,
            'job_number': job.job_number,
            'status'    : job.status,
            'sheet_id'  : sheet.pk,
            'detail'    : f'{job.job_number} handed over and added to payment queue.',
        })


class DisputeHandoverView(APIView):
    """
    POST /api/v1/jobs/<id>/dispute-handover/
    Cashier reports NOT having received cash from the BM for an
    INTAKE_HELD job this morning. Job stays INTAKE_HELD — this is a
    flag, not a status transition (mirrors CashierFloat's
    physical_confirm_disputed pattern). Escalates instantly to the
    Regional Manager and sits on this cashier's audit trail.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        from django.utils import timezone

        branch = getattr(request.user, 'branch', None)
        if not branch:
            return Response(
                {'detail': 'No branch assigned.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            job = Job.objects.select_related('intake_by').get(
                pk          = pk,
                branch      = branch,
                status      = Job.INTAKE_HELD,
                daily_sheet = None,
            )
        except Job.DoesNotExist:
            return Response(
                {'detail': 'Job not found or not in INTAKE_HELD state.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        if job.handover_disputed:
            return Response(
                {'detail': 'This job is already flagged as disputed.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        job.handover_disputed    = True
        job.handover_disputed_at = timezone.now()
        job.handover_disputed_by = request.user
        job.save(update_fields=[
            'handover_disputed', 'handover_disputed_at',
            'handover_disputed_by', 'updated_at',
        ])

        self._notify_rm(job, branch, request.user)

        return Response({
            'id'        : job.id,
            'job_number': job.job_number,
            'status'    : job.status,
            'disputed'  : True,
            'detail'    : (
                f'Dispute recorded for {job.job_number}. '
                f'Regional Manager has been notified.'
            ),
        })

    def _notify_rm(self, job, branch, cashier):
        try:
            from apps.notifications.services import notify
            from apps.accounts.models import CustomUser

            region = getattr(branch, 'region', None)
            if not region:
                return

            rm_users = CustomUser.objects.filter(
                region=region,
                role__name='REGIONAL_MANAGER',
                is_active=True,
            )
            for rm in rm_users:
                notify(
                    recipient=rm,
                    verb='HANDOVER_DISPUTE',
                    message=(
                        f"{cashier.full_name} at {branch.name} reported not "
                        f"receiving cash from the BM for late job {job.job_number} "
                        f"(GHS {job.estimated_cost or 0}). Immediate follow-up required."
                    ),
                    link='/portal/regional-manager/',
                )
        except Exception:
            import logging
            logging.getLogger(__name__).exception(
                'DisputeHandoverView: failed to notify RM for job %s', job.pk
            )


class BranchPerformanceView(APIView):
    """
    GET /api/v1/jobs/performance/?period=day|week|month
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from apps.jobs.selectors.performance_selectors import get_performance

        branch = getattr(request.user, 'branch', None)
        if not branch:
            return Response({'detail': 'No branch assigned.'}, status=400)

        period = request.query_params.get('period', 'day')
        return Response(get_performance(branch, period))