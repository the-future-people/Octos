import calendar
import logging
import os
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.mail import EmailMessage
from django.core.management import call_command
from django.db.models import Sum, Q, Count
from django.db.models.functions import (
    TruncYear, TruncMonth, TruncWeek, TruncDay,
    ExtractYear, ExtractMonth, ExtractWeek, ExtractDay
)
from django.http import FileResponse, HttpResponse
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT, TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer,
    HRFlowable, PageBreak, BaseDocTemplate, Frame, PageTemplate
)
from reportlab.platypus.flowables import Flowable
from rest_framework import generics, status
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import CustomUser
from apps.analytics.models import MonthlyCloseSummary
from apps.core.finance_scope import get_finance_scope, REGIONAL_ROLES, NATIONAL_ROLES
from apps.customers.models import CustomerProfile
from apps.finance.credit_engine import CreditEngine
from apps.finance.float_engine import FloatEngine
from apps.finance.models import (
    DailySalesSheet, CashierFloat, PettyCash, POSTransaction,
    Receipt, CreditAccount, CreditPayment, BranchTransferCredit,
    Invoice, InvoiceLineItem, WeeklyReport, MonthlyClose, SheetDownloadLog
)
from apps.finance.monthly_close_engine import MonthlyCloseEngine
from apps.finance.receipt_engine import ReceiptEngine
from apps.finance.services.eod_service import EODService
from apps.finance.services.invoice_service import InvoiceService
from apps.finance.services.sheet_summary_service import SheetSummaryService
from apps.finance.services.weekly_report_service import WeeklyReportService
from apps.finance.sheet_engine import SheetEngine
from apps.hr.shift_engine import ShiftEngine as HRShiftEngine
from apps.jobs.models import Job
from apps.notifications.services import notify

from .serializers import (
    DailySalesSheetListSerializer, DailySalesSheetDetailSerializer,
    DailySalesSheetNotesSerializer, CashierFloatSerializer,
    CashierFloatSetSerializer, CashierFloatCloseSerializer,
    PettyCashSerializer, PettyCashCreateSerializer,
    POSTransactionSerializer, POSSettleSerializer, ReceiptSerializer,
    CreditAccountSerializer, CreditAccountCreateSerializer,
    CreditAccountApproveSerializer, CreditPaymentSerializer,
    CreditSettlementSerializer, BranchTransferCreditSerializer,
    CashierSignOffSerializer, InvoiceSerializer, InvoiceCreateSerializer,
    WeeklyReportListSerializer, WeeklyReportDetailSerializer,
    WeeklyReportNotesSerializer,
)

logger = logging.getLogger(__name__)

FINANCE_ROLES = (
    'FINANCE', 'NATIONAL_FINANCE_HEAD', 'NATIONAL_FINANCE_DEPUTY',
    'BELT_FINANCE_OFFICER', 'BELT_FINANCE_DEPUTY',
    'REGIONAL_FINANCE_OFFICER', 'REGIONAL_FINANCE_DEPUTY', 'SUPER_ADMIN',
)

# ============================================================================
# Pagination
# ============================================================================

class StandardResultsPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = 'page_size'
    max_page_size = 100


# ============================================================================
# Daily Sales Sheet
# ============================================================================

class DailySalesSheetListView(generics.ListAPIView):
    """
    GET /api/v1/finance/sheets/
    Returns sheets for the requesting user's branch.
    Belt/Region managers see all sheets across their scope.
    """
    serializer_class = DailySalesSheetListSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = None

    def get_queryset(self):
        user = self.request.user
        qs = DailySalesSheet.objects.select_related(
            'branch', 'opened_by', 'closed_by'
        )

        if hasattr(user, 'branch') and user.branch:
            qs = qs.filter(branch=user.branch)

        date_param = self.request.query_params.get('date')
        if date_param:
            qs = qs.filter(date=date_param)

        year_param = self.request.query_params.get('year')
        if year_param:
            qs = qs.filter(date__year=year_param)

        period = self.request.query_params.get('period')
        if period:
            now = timezone.localdate()
            since = {
                'day': now,
                'week': now - timedelta(days=now.weekday()),
                'month': now.replace(day=1),
                'year': now.replace(month=1, day=1),
            }.get(period)
            if since:
                qs = qs.filter(date__gte=since)

        return qs


class DailySalesSheetDetailView(generics.RetrieveAPIView):
    """
    GET /api/v1/finance/sheets/<id>/
    Full sheet detail including floats and petty cash.
    """
    serializer_class = DailySalesSheetDetailSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        qs = DailySalesSheet.objects.select_related(
            'branch', 'opened_by', 'closed_by'
        ).prefetch_related('cashier_floats', 'petty_cash_entries')

        if hasattr(user, 'branch') and user.branch:
            qs = qs.filter(branch=user.branch)
        return qs


class DailySalesSheetTodayView(APIView):
    """
    GET /api/v1/finance/sheets/today/
    Returns today's sheet for the user's branch.
    Creates one if it doesn't exist (fallback open).
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        if not hasattr(user, 'branch') or not user.branch:
            return Response(
                {'detail': 'User has no branch assigned.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        sheet, _ = SheetEngine(user.branch).get_or_open_today(opened_by=user)

        if sheet is None:
            return Response(
                {'detail': 'No sheet today - branch may be closed (Sunday).'},
                status=status.HTTP_404_NOT_FOUND,
            )

        data = DailySalesSheetDetailSerializer(
            sheet, context={'request': request}
        ).data
        return Response(data)


class TodaySummaryView(APIView):
    """
    GET /api/v1/finance/sheets/today/summary/
    Single-call endpoint for the BM portal day sheet.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        if not hasattr(user, 'branch') or not user.branch:
            return Response(
                {'detail': 'User has no branch assigned.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        sheet, _ = SheetEngine(user.branch).get_or_open_today(opened_by=user)

        if sheet is None:
            return Response(
                {'detail': 'No sheet today - branch may be closed (Sunday).'},
                status=status.HTTP_404_NOT_FOUND,
            )

        summary = SheetSummaryService.get_summary(sheet, sheet.branch)
        return Response(summary)


class DailySalesSheetSummaryView(APIView):
    """
    GET /api/v1/finance/sheets/<pk>/summary/
    Unified day sheet summary for the BM portal.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        try:
            sheet = DailySalesSheet.objects.select_related(
                'branch', 'opened_by', 'closed_by'
            ).get(pk=pk)
        except DailySalesSheet.DoesNotExist:
            return Response(
                {'detail': 'Sheet not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        user_branch = getattr(request.user, 'branch', None)
        if user_branch and sheet.branch != user_branch:
            return Response(
                {'detail': 'Access denied.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        summary = SheetSummaryService.get_summary(sheet, sheet.branch)
        return Response(summary)


class DailySalesSheetNotesView(APIView):
    """
    PATCH /api/v1/finance/sheets/<id>/notes/
    BM can add or update notes on a sheet.
    """
    permission_classes = [IsAuthenticated]

    def patch(self, request, pk):
        try:
            sheet = DailySalesSheet.objects.get(pk=pk)
        except DailySalesSheet.DoesNotExist:
            return Response(
                {'detail': 'Sheet not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        from apps.core.guards import refuse
        refused = refuse(request.user, {'BRANCH_MANAGER'}, sheet.branch_id)
        if refused:
            return refused

        if sheet.status != DailySalesSheet.Status.OPEN:
            return Response(
                {'detail': 'Cannot edit a closed sheet.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = DailySalesSheetNotesSerializer(
            sheet, data=request.data, partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


class DailySalesSheetCloseView(APIView):
    """
    POST /api/v1/finance/sheets/<id>/close/
    BM closes the daily sheet.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        try:
            sheet = DailySalesSheet.objects.select_related('branch').get(
                pk=pk,
                branch=request.user.branch,
            )
        except DailySalesSheet.DoesNotExist:
            return Response(
                {'detail': 'Sheet not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        if sheet.status != DailySalesSheet.Status.OPEN:
            return Response(
                {'detail': f"Sheet is already {sheet.status}."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        errors = []

        # Gate 1: All cashiers signed off
        signoff_gate = FloatEngine.validate_signoff_gate(sheet)
        if not signoff_gate['passed']:
            errors.extend(signoff_gate['errors'])
        # Attendant gate: everyone who recorded jobs today has signed off.
        # Past their deadline Octos signs off for them first, so the manager
        # is never held up waiting for the scheduled task (13 Nov 2026).
        from apps.finance.attendant_signoff_engine import AttendantSignOffEngine
        attendant_gate = AttendantSignOffEngine(sheet.branch).gate(sheet)
        if not attendant_gate['passed']:
            errors.extend(attendant_gate['errors'])

        # Stage tomorrow's floats BEFORE Gate 3
        floats_data = request.data.get('floats', [])
        tomorrow = sheet.date + timedelta(days=1)
        if tomorrow.weekday() == 6:
            tomorrow = tomorrow + timedelta(days=1)

        for f in floats_data:
            try:
                cashier = CustomUser.objects.get(
                    pk=f['cashier_id'],
                    branch=sheet.branch,
                )
                FloatEngine.stage_float(
                    cashier=cashier,
                    amount=Decimal(str(f['opening_float'])),
                    set_by=request.user,
                    target_date=tomorrow,
                    branch=sheet.branch,
                )
            except Exception as e:
                logger.warning(f"Failed to stage float: {e}")

        # Gate 3: Tomorrow's float set
        float_gate = FloatEngine.validate_tomorrow_float_gate(sheet)
        if not float_gate['passed']:
            errors.extend(float_gate['errors'])

        if errors:
            return Response(
                {
                    'detail': 'Sheet cannot be closed.',
                    'errors': errors,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            engine = SheetEngine(sheet.branch)
            closed = engine.close_sheet(
                sheet=sheet,
                closed_by=request.user,
                auto=False,
            )
        except ValueError as e:
            return Response(
                {'detail': str(e)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(DailySalesSheetListSerializer(closed).data)


# ============================================================================
# Cashier Float
# ============================================================================

class CashierFloatSetView(APIView):
    """
    POST /api/v1/finance/sheets/<id>/floats/set/
    BM sets the opening float for a cashier at day start.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        try:
            sheet = DailySalesSheet.objects.get(pk=pk)
        except DailySalesSheet.DoesNotExist:
            return Response(
                {'detail': 'Sheet not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        from apps.core.guards import refuse
        refused = refuse(request.user, {'BRANCH_MANAGER'}, sheet.branch_id)
        if refused:
            return refused

        serializer = CashierFloatSetSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        try:
            cashier = CustomUser.objects.get(
                pk=serializer.validated_data['cashier_id']
            )
        except CustomUser.DoesNotExist:
            return Response(
                {'detail': 'Cashier not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        float_record, created = CashierFloat.objects.get_or_create(
            daily_sheet=sheet,
            cashier=cashier,
            defaults={
                'opening_float': serializer.validated_data['opening_float'],
                'float_set_by': request.user,
                'float_set_at': timezone.now(),
            },
        )

        if not created:
            return Response(
                {'detail': 'Float already set for this cashier today.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            CashierFloatSerializer(float_record).data,
            status=status.HTTP_201_CREATED,
        )


class CashierFloatCloseView(APIView):
    """
    POST /api/v1/finance/floats/<id>/close/
    Cashier submits their closing cash count.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        try:
            float_record = CashierFloat.objects.get(pk=pk)
        except CashierFloat.DoesNotExist:
            return Response(
                {'detail': 'Float record not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        # Their own count, once (7 Dec 2026): anyone could submit any
        # cashier's closing cash, as often as they liked, so a short drawer
        # could be counted again until it balanced. A correction is the BM's.
        from apps.core.guards import is_owner, refuse
        sheet_branch = getattr(float_record.daily_sheet, 'branch_id', None)
        manager = refuse(request.user, {'BRANCH_MANAGER'}, sheet_branch) is None
        if float_record.cashier_id != request.user.pk and not manager:
            return Response({'detail': "Only the cashier counts their own drawer."}, status=status.HTTP_403_FORBIDDEN)
        counted = float_record.is_signed_off or bool(float_record.closing_cash)   # 0 until a count is in
        if counted and not manager:
            return Response({'detail': 'Your closing count is already in. The branch manager can correct it.'},
                            status=status.HTTP_409_CONFLICT)

        serializer = CashierFloatCloseSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        float_record.closing_cash = serializer.validated_data['closing_cash']
        float_record.variance_notes = serializer.validated_data.get('variance_notes', '')
        float_record.compute_variance()
        float_record.save(update_fields=[
            'closing_cash', 'variance_notes', 'variance', 'updated_at'
        ])

        return Response(CashierFloatSerializer(float_record).data)


# ============================================================================
# Cashier Sign-Off
# ============================================================================

class CashierSignOffView(APIView):
    """
    POST /api/v1/finance/floats/<id>/sign-off/
    Cashier submits closing cash, variance notes, shift notes.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        try:
            float_record = CashierFloat.objects.select_related(
                'cashier', 'daily_sheet'
            ).get(pk=pk, cashier=request.user)
        except CashierFloat.DoesNotExist:
            return Response(
                {'detail': 'Float record not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        if float_record.is_signed_off:
            return Response(
                {'detail': 'Already signed off.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        is_handover = request.data.get('is_handover', False)
        is_overtime = request.data.get('is_overtime', False)
        is_cover = request.data.get('is_cover', False)

        # Mid-day handover
        if is_handover:
            handover_amount = request.data.get('handover_amount', 0)
            breakdown = request.data.get('breakdown', {})
            shift_notes = request.data.get('shift_notes', '')

            result = FloatEngine.mid_day_handover(
                float_record=float_record,
                handover_amount=handover_amount,
                breakdown=breakdown,
                signed_off_by=request.user,
                shift_notes=shift_notes,
            )

            if not result['ok']:
                return Response(
                    {'detail': result['error']},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            return Response({
                'detail': 'Handover recorded. Next cashier float staged.',
                'is_handover': True,
                'handover_amount': str(result['float'].handover_float),
                'next_float_id': result['next_staged'].pk,
            })

        # Overtime extension
        if is_overtime or is_cover:
            overtime_until = request.data.get('overtime_until')
            overtime_reason = request.data.get('overtime_reason', '')
            cover_until = request.data.get('cover_until')

            float_record.is_overtime = is_overtime
            float_record.overtime_reason = overtime_reason
            float_record.overtime_until = overtime_until
            float_record.is_cover = is_cover
            float_record.cover_until = cover_until

            if request.data.get('covering_for_id'):
                try:
                    float_record.covering_for = CustomUser.objects.get(
                        pk=request.data['covering_for_id']
                    )
                except CustomUser.DoesNotExist:
                    return Response(
                        {'detail': 'User to cover not found.'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

            float_record.save(update_fields=[
                'is_overtime', 'overtime_reason', 'overtime_until',
                'is_cover', 'covering_for', 'cover_until', 'updated_at',
            ])

            return Response({
                'detail': 'Shift extended.',
                'is_overtime': float_record.is_overtime,
                'overtime_until': float_record.overtime_until,
                'is_cover': float_record.is_cover,
                'cover_until': float_record.cover_until,
            })

        # EOD sign-off
        closing_cash = request.data.get('closing_cash', 0)
        breakdown = request.data.get('breakdown', {})
        variance_notes = request.data.get('variance_notes', '')
        shift_notes = request.data.get('shift_notes', '')

        result = FloatEngine.sign_off(
            float_record=float_record,
            closing_cash=closing_cash,
            breakdown=breakdown,
            variance_notes=variance_notes,
            shift_notes=shift_notes,
            signed_off_by=request.user,
            is_overtime=False,
        )

        if not result['ok']:
            return Response(
                {'detail': result['error']},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(CashierFloatSerializer(result['float']).data)


def _compute_expected_cash(float_record):
    """Expected cash = opening float + all cash payments collected by this cashier today."""
    cash_collected = Receipt.objects.filter(
        cashier=float_record.cashier,
        daily_sheet=float_record.daily_sheet,
        payment_method='CASH',
        is_void=False,
    ).aggregate(t=Sum('amount_paid'))['t'] or Decimal('0.00')

    return float_record.opening_float + cash_collected


class CashierMyNumbersView(APIView):
    """
    GET /api/v1/finance/cashier/my-numbers/?period=today|30d
    My shift (12 Nov 2026): the drawer (the sign-off rule), takings by method,
    drawer accuracy, wait to pay, busiest hours, WhatsApp receipts. The
    signed-in cashier's own numbers only.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from apps.finance.services.my_numbers import my_numbers
        period = '30d' if request.query_params.get('period') == '30d' else 'today'
        return Response(my_numbers(request.user, period))


class CashierShiftStatusView(APIView):
    """
    GET /api/v1/finance/cashier/shift-status/
    Returns current shift state for the logged-in cashier.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        branch = getattr(user, 'branch', None)

        if not branch:
            return Response(
                {'detail': 'No branch assigned.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        today = timezone.localdate()
        now = timezone.now()

        float_status = FloatEngine.get_float_status(
            cashier=user,
            branch=branch,
            date=today,
        )

        # Resolve sheet_number
        sheet_number = ''
        if float_status.get('sheet_id'):
            try:
                sheet_number = DailySalesSheet.objects.filter(
                    pk=float_status['sheet_id']
                ).values_list('sheet_number', flat=True).first() or ''
            except Exception:
                pass

        # Signed off - return immediately
        if float_status['float_status'] == 'SIGNED_OFF':
            try:
                float_record = CashierFloat.objects.get(pk=float_status['float_id'])
                expected_cash = str(float_record.expected_cash)
            except Exception:
                expected_cash = '0'

            return Response({
                'has_shift': True,
                'float_status': 'SIGNED_OFF',
                'float_id': float_status['float_id'],
                'sheet_id': float_status['sheet_id'],
                'sheet_number': sheet_number,
                'opening_float': float_status['opening_float'],
                'opening_breakdown': float_status['opening_breakdown'],
                'expected_cash': expected_cash,
                'shift_end': None,
                'minutes_remaining': 0,
                'should_prompt': False,
                'should_lock': True,
                'is_signed_off': True,
                'is_overtime': False,
                'overtime_until': None,
                'is_cover': False,
                'cover_until': None,
            })

        # No float - return immediately
        if float_status['float_status'] == 'NO_FLOAT':
            return Response({
                'has_shift': False,
                'float_status': 'NO_FLOAT',
                'float_id': None,
                'sheet_id': None,
                'sheet_number': '',
                'opening_float': None,
                'opening_breakdown': None,
                'shift_end': None,
                'minutes_remaining': None,
                'should_prompt': False,
                'should_lock': False,
                'is_signed_off': False,
                'is_overtime': False,
                'overtime_until': None,
                'is_cover': False,
                'cover_until': None,
            })

        # Pending acknowledgement
        if float_status['float_status'] == 'PENDING_ACK':
            return Response({
                'has_shift': True,
                'float_status': 'PENDING_ACK',
                'float_id': float_status['float_id'],
                'sheet_id': float_status['sheet_id'],
                'sheet_number': sheet_number,
                'opening_float': float_status['opening_float'],
                'opening_breakdown': float_status['opening_breakdown'],
                'shift_end': None,
                'minutes_remaining': None,
                'should_prompt': False,
                'should_lock': False,
                'is_signed_off': False,
                'is_overtime': False,
                'overtime_until': None,
                'is_cover': False,
                'cover_until': None,
            })

        # Active shift - compute timing
        float_record = None
        if float_status['float_id']:
            try:
                float_record = CashierFloat.objects.get(pk=float_status['float_id'])
            except CashierFloat.DoesNotExist:
                pass

        # Overtime active
        if (float_record and float_record.is_overtime and float_record.overtime_until):
            delta = float_record.overtime_until - now
            mins_remaining = max(0, int(delta.total_seconds() / 60))
            return Response({
                'has_shift': True,
                'float_status': 'ACTIVE',
                'float_id': float_status['float_id'],
                'sheet_id': float_status['sheet_id'],
                'opening_float': float_status['opening_float'],
                'opening_breakdown': float_status['opening_breakdown'],
                'sheet_number': sheet_number,
                'shift_end': float_record.overtime_until.time(),
                'minutes_remaining': mins_remaining,
                'should_prompt': mins_remaining <= 60,
                'should_lock': mins_remaining <= 0,
                'is_signed_off': False,
                'is_overtime': True,
                'overtime_until': float_record.overtime_until,
                'is_cover': float_record.is_cover,
                'cover_until': float_record.cover_until,
            })

        # Normal active shift - get role schedule
        cash_schedule = HRShiftEngine(branch).get_role_schedule('CASHIER', target_date=today)
        signoff_dt = timezone.datetime.fromisoformat(cash_schedule['signoff_at'])
        delta = signoff_dt - now
        mins_remaining = max(0, int(delta.total_seconds() / 60))
        shift_end = timezone.datetime.fromisoformat(cash_schedule['shift_end']).time()

        float_status_val = float_status['float_status']
        if mins_remaining <= 0 and float_status_val == 'ACTIVE':
            float_status_val = 'PENDING_SIGNOFF'

        expected_cash = '0'
        if float_record:
            expected_cash = str(_compute_expected_cash(float_record))

        return Response({
            'has_shift': True,
            'float_status': float_status_val,
            'float_id': float_status['float_id'],
            'sheet_id': float_status['sheet_id'],
            'sheet_number': sheet_number,
            'opening_float': float_status['opening_float'],
            'opening_breakdown': float_status['opening_breakdown'],
            'expected_cash': expected_cash,
            'shift_end': shift_end,
            'minutes_remaining': mins_remaining,
            'should_prompt': mins_remaining <= 60,
            'should_lock': mins_remaining <= 0,
            'is_signed_off': False,
            'is_overtime': float_record.is_overtime if float_record else False,
            'overtime_until': float_record.overtime_until if float_record else None,
            'is_cover': float_record.is_cover if float_record else False,
            'cover_until': float_record.cover_until if float_record else None,
        })


# ============================================================================
# Petty Cash
# ============================================================================

class CashierHistoryView(APIView):
    """
    GET /api/v1/finance/cashier/history/
    Returns the logged-in cashier's personal collection history.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        level = request.query_params.get('level', 'year')

        qs = Receipt.objects.filter(
            cashier=user,
            is_void=False,
        ).select_related('daily_sheet')

        # Apply drill-down filters
        year_param = request.query_params.get('year')
        month_param = request.query_params.get('month')
        week_param = request.query_params.get('week')

        if year_param:
            qs = qs.filter(created_at__year=int(year_param))
        if month_param:
            qs = qs.filter(created_at__month=int(month_param))
        if week_param:
            qs = qs.filter(created_at__week=int(week_param))

        def _totals(queryset):
            return {
                'cash': float(queryset.filter(payment_method='CASH').aggregate(
                    t=Sum('amount_paid'))['t'] or 0),
                'momo': float(queryset.filter(payment_method='MOMO').aggregate(
                    t=Sum('amount_paid'))['t'] or 0),
                'pos': float(queryset.filter(payment_method='POS').aggregate(
                    t=Sum('amount_paid'))['t'] or 0),
                'count': queryset.count(),
            }

        # Year level
        if level == 'year':
            years = (
                qs.annotate(yr=ExtractYear('created_at'))
                  .values('yr')
                  .distinct()
                  .order_by('-yr')
            )
            result = []
            for row in years:
                y = row['yr']
                sub = qs.filter(created_at__year=y)
                t = _totals(sub)
                result.append({
                    'label': str(y),
                    'year': y,
                    'cash': t['cash'],
                    'momo': t['momo'],
                    'pos': t['pos'],
                    'total': t['cash'] + t['momo'] + t['pos'],
                    'count': t['count'],
                })
            return Response({'level': 'year', 'results': result})

        # Month level
        if level == 'month':
            months = (
                qs.annotate(mo=ExtractMonth('created_at'))
                  .values('mo')
                  .distinct()
                  .order_by('-mo')
            )
            result = []
            for row in months:
                m = row['mo']
                sub = qs.filter(created_at__month=m)
                t = _totals(sub)
                result.append({
                    'label': calendar.month_name[m],
                    'month': m,
                    'year': int(year_param) if year_param else None,
                    'cash': t['cash'],
                    'momo': t['momo'],
                    'pos': t['pos'],
                    'total': t['cash'] + t['momo'] + t['pos'],
                    'count': t['count'],
                })
            return Response({'level': 'month', 'results': result})

        # Week level
        if level == 'week':
            weeks = (
                qs.annotate(wk=ExtractWeek('created_at'))
                  .values('wk')
                  .distinct()
                  .order_by('-wk')
            )
            result = []
            for row in weeks:
                w = row['wk']
                sub = qs.filter(created_at__week=w)
                t = _totals(sub)
                result.append({
                    'label': f'Week {w}',
                    'week': w,
                    'month': int(month_param) if month_param else None,
                    'year': int(year_param) if year_param else None,
                    'cash': t['cash'],
                    'momo': t['momo'],
                    'pos': t['pos'],
                    'total': t['cash'] + t['momo'] + t['pos'],
                    'count': t['count'],
                })
            return Response({'level': 'week', 'results': result})

        # Day level
        if level == 'day':
            days = (
                qs.annotate(dy=TruncDay('created_at'))
                  .values('dy')
                  .distinct()
                  .order_by('-dy')
            )
            result = []
            for row in days:
                d = row['dy']
                sub = qs.filter(created_at__date=d.date())
                t = _totals(sub)
                result.append({
                    'label': d.strftime('%a, %d %b %Y'),
                    'date': d.date().isoformat(),
                    'cash': t['cash'],
                    'momo': t['momo'],
                    'pos': t['pos'],
                    'total': t['cash'] + t['momo'] + t['pos'],
                    'count': t['count'],
                })
            return Response({'level': 'day', 'results': result})

        return Response(
            {'detail': 'Invalid level. Use year, month, week, or day.'},
            status=status.HTTP_400_BAD_REQUEST,
        )


class PettyCashCreateView(APIView):
    """
    POST /api/v1/finance/sheets/<id>/petty-cash/
    Record a petty cash disbursement - requires BM approval.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        try:
            sheet = DailySalesSheet.objects.get(pk=pk)
        except DailySalesSheet.DoesNotExist:
            return Response(
                {'detail': 'Sheet not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        from apps.core.guards import refuse
        # Petty cash is the BM's to approve, never the taker's own (7 Dec 2026).
        refused = refuse(request.user, {'BRANCH_MANAGER'}, sheet.branch_id)
        if refused:
            return refused

        if sheet.status != DailySalesSheet.Status.OPEN:
            return Response(
                {'detail': 'Cannot record petty cash on a closed sheet.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = PettyCashCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        try:
            float_record = CashierFloat.objects.get(
                pk=serializer.validated_data['cashier_float_id'],
                daily_sheet=sheet,
            )
        except CashierFloat.DoesNotExist:
            return Response(
                {'detail': 'Cashier float not found for this sheet.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        entry = PettyCash.objects.create(
            daily_sheet=sheet,
            cashier_float=float_record,
            amount=serializer.validated_data['amount'],
            category=serializer.validated_data['category'],
            purpose=serializer.validated_data['purpose'],
            approved_by=request.user,
            approved_at=timezone.now(),
            recorded_by=request.user,
        )

        return Response(
            PettyCashSerializer(entry).data,
            status=status.HTTP_201_CREATED,
        )


# ============================================================================
# POS Transactions
# ============================================================================

class POSTransactionListView(generics.ListAPIView):
    """
    GET /api/v1/finance/pos/
    Returns POS transactions for the user's branch.
    """
    serializer_class = POSTransactionSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        qs = POSTransaction.objects.select_related('job', 'cashier')
        status_param = self.request.query_params.get('status')

        if hasattr(user, 'branch') and user.branch:
            qs = qs.filter(job__branch=user.branch)
        if status_param:
            qs = qs.filter(status=status_param)

        return qs


class POSTransactionSettleView(APIView):
    """
    POST /api/v1/finance/pos/<id>/settle/
    Mark a POS transaction as settled by the bank.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        try:
            txn = POSTransaction.objects.get(pk=pk)
        except POSTransaction.DoesNotExist:
            return Response(
                {'detail': 'POS transaction not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        from apps.core.guards import FINANCE_ROLES, refuse
        refused = refuse(request.user, {'BRANCH_MANAGER'} | FINANCE_ROLES,
                         getattr(txn.daily_sheet, 'branch_id', None))
        if refused:
            return refused

        if txn.status != POSTransaction.Status.PENDING:
            return Response(
                {'detail': f"Transaction is already {txn.status}."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = POSSettleSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        txn.status = POSTransaction.Status.SETTLED
        txn.settlement_date = serializer.validated_data['settlement_date']
        txn.settled_by = request.user
        txn.save(update_fields=[
            'status', 'settlement_date', 'settled_by', 'updated_at'
        ])

        return Response(POSTransactionSerializer(txn).data)


# ============================================================================
# Receipts
# ============================================================================

class ReceiptDetailView(generics.RetrieveAPIView):
    """
    GET /api/v1/finance/receipts/<id>/
    """
    serializer_class = ReceiptSerializer
    permission_classes = [IsAuthenticated]
    queryset = Receipt.objects.select_related(
        'job', 'job__intake_by', 'cashier'
    ).prefetch_related('job__line_items__service')

    def get_queryset(self):
        # Only receipts of branches this person sees (7 Dec 2026).
        from apps.core.guards import visible_branch_ids
        ids = visible_branch_ids(self.request.user)
        return self.queryset if ids is None else self.queryset.filter(job__branch_id__in=ids)


class ReceiptSendWhatsAppView(APIView):
    """
    POST /api/v1/finance/receipts/<id>/send-whatsapp/
    Re-send or send receipt via WhatsApp.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        try:
            receipt = Receipt.objects.select_related('job__branch').get(pk=pk)
        except Receipt.DoesNotExist:
            return Response(
                {'detail': 'Receipt not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        from apps.core.guards import refuse
        refused = refuse(request.user, branch_id=receipt.job.branch_id)
        if refused:
            return refused

        engine = ReceiptEngine(receipt.job.branch)
        # A number typed on the receipt screen (8 Dec 2026): a walk-in's
        # receipt had none, and there was nowhere to give one.
        phone = str(request.data.get('phone') or '').strip()
        if phone:
            problem = engine.add_number(receipt, phone)
            if problem:
                return Response({'detail': problem}, status=status.HTTP_400_BAD_REQUEST)

        # Checked now, sent by the worker (17 Nov 2026): the cashier can close
        # the receipt or move on, and it still goes.
        queued, reason = engine.queue_whatsapp(receipt)
        if queued:
            return Response({'detail': 'Sending on WhatsApp. You can carry on.', 'queued': True},
                            status=status.HTTP_202_ACCEPTED)
        return Response({'detail': reason}, status=status.HTTP_400_BAD_REQUEST)


class ReceiptPdfView(APIView):
    """
    GET /api/v1/finance/receipts/<id>/pdf/
    The receipt picture (Farhat's colours) as a PDF, to download or share (13 Nov 2026).
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        from io import BytesIO

        from django.http import HttpResponse
        from PIL import Image

        from apps.finance.services.receipt_image import receipt_data, render

        branch = getattr(request.user, 'branch', None)
        receipt = (Receipt.objects.select_related('job', 'cashier')
                   .filter(pk=pk, daily_sheet__branch=branch).first()) if branch else None
        if receipt is None:
            return Response({'detail': 'Receipt not found.'}, status=404)
        picture = Image.open(BytesIO(render(receipt_data(receipt)))).convert('RGB')
        out = BytesIO()
        picture.save(out, format='PDF', resolution=150)
        response = HttpResponse(out.getvalue(), content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{receipt.receipt_number}.pdf"'
        return response


class ReceiptThermalView(APIView):
    """
    GET /api/v1/finance/receipts/<id>/thermal/
    Returns the thermal-formatted receipt as plain text.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        try:
            receipt = Receipt.objects.select_related('job__branch', 'cashier').get(pk=pk)
        except Receipt.DoesNotExist:
            return Response(
                {'detail': 'Receipt not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        from apps.core.guards import refuse
        refused = refuse(request.user, branch_id=receipt.job.branch_id)
        if refused:
            return refused

        engine = ReceiptEngine(receipt.job.branch)
        text = engine.format_thermal(receipt)

        return Response({'text': text})


class ReceiptListView(generics.ListAPIView):
    """
    GET /api/v1/finance/receipts/
    Branch-scoped receipt list.
    """
    serializer_class = ReceiptSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = StandardResultsPagination

    def get_queryset(self):
        branch = getattr(self.request.user, 'branch', None)
        if not branch:
            return Receipt.objects.none()

        qs = Receipt.objects.select_related(
            'job', 'job__intake_by', 'cashier', 'daily_sheet'
        ).prefetch_related(
            'job__line_items__service'
        ).filter(
            daily_sheet__branch=branch
        ).order_by('-created_at')

        # One job's receipts (13 Nov 2026): without this, ?job= was ignored and
        # the job page showed the branch's newest receipt as the job's own.
        job_id = self.request.query_params.get('job')
        if job_id:
            qs = qs.filter(job_id=job_id)

        period = self.request.query_params.get('period')
        now = timezone.now()
        today = now.date()

        if period == 'day':
            qs = qs.filter(created_at__date=today)
        elif period == 'week':
            week_start = today - timedelta(days=today.weekday())
            qs = qs.filter(created_at__date__gte=week_start)
        elif period == 'month':
            qs = qs.filter(
                created_at__year=today.year,
                created_at__month=today.month,
            )

        return qs

    def list(self, request, *args, **kwargs):
        # The period's takings beside the page (18 Nov 2026): the phone's
        # Receipts shows the total and the split by method, counted here over
        # every receipt in the period, not just the page on screen. Voided
        # receipts are listed but not counted.
        response = super().list(request, *args, **kwargs)
        kept = self.filter_queryset(self.get_queryset()).filter(is_void=False).order_by()  # no ordering: it would split the groups
        rows = kept.values('payment_method').annotate(amount=Sum('amount_paid'), count=Count('id'))
        by_method = {r['payment_method']: {'amount': f"{r['amount'] or 0:.2f}", 'count': r['count']} for r in rows}
        total = sum((r['amount'] or Decimal('0')) for r in rows)
        if isinstance(response.data, dict):
            response.data['totals'] = {
                'amount': f'{total:.2f}',
                'count': sum(r['count'] for r in rows),
                'by_method': by_method,
            }
        return response


class CashierReceiptListView(generics.ListAPIView):
    """
    GET /api/v1/finance/cashier/receipts/
    Returns receipts issued by the logged-in cashier.
    """
    serializer_class   = ReceiptSerializer
    permission_classes = [IsAuthenticated]
    pagination_class   = None

    def get_queryset(self):
        from django.utils import timezone
        from datetime import timedelta

        user = self.request.user
        # line_items is a reverse relation and intake_by is a second hop
        # through job — neither is covered by select_related('job'), so each
        # receipt was firing two extra queries. A month view meant well over
        # a thousand round trips to render ten rows.
        qs = Receipt.objects.filter(
            cashier=user,
            is_void=False,
        ).select_related(
            'job', 'job__intake_by', 'cashier', 'daily_sheet',
        ).prefetch_related(
            'job__line_items__service',
        ).order_by('-created_at')

        period = self.request.query_params.get('period')
        date_param = self.request.query_params.get('date')

        if period:
            now = timezone.now()
            if period == 'day':
                qs = qs.filter(created_at__date=timezone.localdate())
            elif period == 'week':
                week_start = (now - timedelta(days=now.weekday())).replace(
                    hour=0, minute=0, second=0, microsecond=0)
                qs = qs.filter(created_at__gte=week_start)
            elif period == 'month':
                qs = qs.filter(
                    created_at__year=now.year,
                    created_at__month=now.month,
                )
        elif date_param:
            qs = qs.filter(created_at__date=date_param)

        return qs


# ============================================================================
# Credit Accounts
# ============================================================================

class CreditAccountListView(generics.ListAPIView):
    """
    GET /api/v1/finance/credit/
    """
    serializer_class = CreditAccountSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        from apps.core.finance_scope import get_branch_scope
        from apps.organization.models import Branch

        qs = CreditAccount.objects.select_related('customer', 'nominated_by', 'approved_by')

        scope = get_branch_scope(self.request.user)
        allowed_branch_ids = Branch.objects.filter(scope['branch_filter']).values_list('pk', flat=True)
        return qs.filter(branch_id__in=allowed_branch_ids)


class CreditAccountDetailView(generics.RetrieveAPIView):
    """
    GET /api/v1/finance/credit/<id>/
    """
    serializer_class = CreditAccountSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        from apps.core.finance_scope import get_branch_scope
        from apps.organization.models import Branch

        qs = CreditAccount.objects.select_related(
            'customer', 'recommended_by', 'approved_by'
        )
        scope = get_branch_scope(self.request.user)
        allowed_branch_ids = Branch.objects.filter(scope['branch_filter']).values_list('pk', flat=True)
        return qs.filter(branch_id__in=allowed_branch_ids)


class CreditAccountCreateView(APIView):
    """
    POST /api/v1/finance/credit/
    BM recommends a credit account.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = CreditAccountCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        try:
            customer = CustomerProfile.objects.get(pk=serializer.validated_data['customer_id'])
        except CustomerProfile.DoesNotExist:
            return Response(
                {'detail': 'Customer not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        if hasattr(customer, 'credit_account'):
            return Response(
                {'detail': 'Customer already has a credit account.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        account = CreditAccount.objects.create(
            customer=customer,
            account_type=serializer.validated_data['account_type'],
            credit_limit=serializer.validated_data['credit_limit'],
            payment_terms=serializer.validated_data.get('payment_terms', 30),
            organisation_name=serializer.validated_data.get('organisation_name', ''),
            contact_person=serializer.validated_data.get('contact_person', ''),
            contact_phone=serializer.validated_data.get('contact_phone', ''),
            notes=serializer.validated_data.get('notes', ''),
            recommended_by=request.user,
            approved_by=request.user,
            status=CreditAccount.Status.SUSPENDED,
        )

        return Response(
            CreditAccountSerializer(account).data,
            status=status.HTTP_201_CREATED,
        )


class CreditAccountApproveView(APIView):
    """
    POST /api/v1/finance/credit/<id>/approve/
    Belt Manager approves or rejects a recommended credit account.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        try:
            account = CreditAccount.objects.get(pk=pk)
        except CreditAccount.DoesNotExist:
            return Response(
                {'detail': 'Credit account not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        from apps.core.guards import refuse
        refused = refuse(request.user, {'BELT_MANAGER'}, account.branch_id)
        if refused:
            return refused

        serializer = CreditAccountApproveSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        if serializer.validated_data['approved']:
            account.status = CreditAccount.Status.ACTIVE
            account.approved_by = request.user
            account.approved_at = timezone.now()
            account.notes = serializer.validated_data.get('notes', account.notes)
        else:
            account.status = CreditAccount.Status.CLOSED
            account.notes = serializer.validated_data.get('notes', account.notes)

        account.save()

        return Response(CreditAccountSerializer(account).data)


# ============================================================================
# Credit Settlements
# ============================================================================

class CreditSettlementView(APIView):
    """
    POST /api/v1/finance/credit/<id>/settle/
    Record a credit settlement payment against an account.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        try:
            account = CreditAccount.objects.select_related('customer').get(pk=pk)
        except CreditAccount.DoesNotExist:
            return Response(
                {'detail': 'Credit account not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        serializer = CreditSettlementSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        user = request.user
        sheet = self._get_today_sheet(user)
        if not sheet:
            return Response(
                {'detail': 'No open sheet for today - cannot process settlement.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            engine = CreditEngine(account)
            payment = engine.settle(
                amount=serializer.validated_data['amount'],
                payment_method=serializer.validated_data['payment_method'],
                actor=user,
                daily_sheet=sheet,
                momo_reference=serializer.validated_data.get('momo_reference', ''),
                pos_approval_code=serializer.validated_data.get('pos_approval_code', ''),
                notes=serializer.validated_data.get('notes', ''),
            )
        except ValueError as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)

        # Bust summary cache so BM portal reflects settlement immediately
        from apps.finance.services.sheet_summary_service import SheetSummaryService
        SheetSummaryService.invalidate(sheet.pk)

        return Response(
            CreditPaymentSerializer(payment).data,
            status=status.HTTP_201_CREATED,
        )

    def _get_today_sheet(self, user):
        try:
            return DailySalesSheet.objects.get(
                branch=user.branch,
                date=timezone.localdate(),
                status=DailySalesSheet.Status.OPEN,
            )
        except DailySalesSheet.DoesNotExist:
            return None


# ============================================================================
# Branch Transfer Credits
# ============================================================================

class BranchTransferCreditListView(generics.ListAPIView):
    """
    GET /api/v1/finance/transfers/
    Belt Manager sees all pending transfer credits for reconciliation.
    """
    serializer_class = BranchTransferCreditSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        qs = BranchTransferCredit.objects.select_related(
            'job', 'origin_branch', 'destination_branch', 'reconciled_by'
        )
        status_param = self.request.query_params.get('status')
        if status_param:
            qs = qs.filter(status=status_param)
        return qs


class BranchTransferCreditReconcileView(APIView):
    """
    POST /api/v1/finance/transfers/<id>/reconcile/
    Belt Manager marks a transfer credit as reconciled.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        try:
            transfer = BranchTransferCredit.objects.get(pk=pk)
        except BranchTransferCredit.DoesNotExist:
            return Response(
                {'detail': 'Transfer credit not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        from apps.core.guards import FINANCE_ROLES, refuse
        refused = refuse(request.user, {'BELT_MANAGER'} | FINANCE_ROLES)
        if refused:
            return refused

        if transfer.status == BranchTransferCredit.Status.RECONCILED:
            return Response(
                {'detail': 'Already reconciled.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        transfer.status = BranchTransferCredit.Status.RECONCILED
        transfer.reconciled_by = request.user
        transfer.reconciled_at = timezone.now()
        transfer.reconciliation_notes = request.data.get('notes', '')
        transfer.save(update_fields=[
            'status', 'reconciled_by', 'reconciled_at',
            'reconciliation_notes', 'updated_at',
        ])

        return Response(BranchTransferCreditSerializer(transfer).data)


class DailySalesSheetPDFView(APIView):
    """
    GET /api/v1/finance/sheets/<pk>/pdf/
    Generates and serves the day sheet as a read-only PDF.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        try:
            sheet = DailySalesSheet.objects.get(pk=pk)
        except DailySalesSheet.DoesNotExist:
            return Response({'detail': 'Sheet not found.'}, status=status.HTTP_404_NOT_FOUND)

        if request.user.branch != sheet.branch:
            return Response({'detail': 'Access denied.'}, status=status.HTTP_403_FORBIDDEN)

        if sheet.status not in (DailySalesSheet.Status.CLOSED, DailySalesSheet.Status.AUTO_CLOSED):
            return Response(
                {'detail': 'Sheet must be closed before downloading.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Download limit: 2 per BM, then view-only
        user_role = getattr(getattr(request.user, 'role', None), 'name', '')
        hq_roles = {'SUPER_ADMIN', 'REGIONAL_MANAGER', 'BELT_MANAGER',
                    'NATIONAL_FINANCE_HEAD', 'NATIONAL_FINANCE_DEPUTY'}
        is_hq = user_role in hq_roles

        download_count = SheetDownloadLog.objects.filter(
            sheet=sheet, downloaded_by=request.user
        ).count()

        view_only = (not is_hq) and (download_count >= 2)

        # Generate PDF if not cached
        media_root = getattr(settings, 'MEDIA_ROOT', 'media')
        sheets_dir = os.path.join(media_root, 'sheets')
        os.makedirs(sheets_dir, exist_ok=True)
        output_path = os.path.join(sheets_dir, f"sheet_{sheet.pk}_{sheet.date}.pdf")

        if not os.path.exists(output_path):
            call_command('generate_sheet_pdf', sheet_id=sheet.pk, output=output_path)

        # Log download (only if not view-only)
        if not view_only:
            from apps.core.client_ip import client_ip
            ip = client_ip(request)
            SheetDownloadLog.objects.create(
                sheet=sheet, downloaded_by=request.user, ip_address=ip or None
            )

        # Serve
        disposition = 'inline' if view_only else 'attachment'
        response = FileResponse(
            open(output_path, 'rb'),
            content_type='application/pdf',
        )
        response['Content-Disposition'] = (
            f'{disposition}; filename="sheet_{sheet.branch.code}_{sheet.date}.pdf"'
        )
        if view_only:
            response['X-Download-Limit-Reached'] = 'true'
        return response


class BranchLockStatusView(APIView):
    """
    GET /api/v1/finance/lock-status/
    Returns current branch lock state.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        if not hasattr(user, 'branch') or not user.branch:
            return Response(
                {'detail': 'User has no branch assigned.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        role_map = {
            'ATTENDANT'     : 'ATTENDANT',
            'CASHIER'       : 'CASHIER',
            'BRANCH_MANAGER': 'BRANCH_MANAGER',
        }
        user_role = getattr(getattr(user, 'role', None), 'name', 'ATTENDANT')
        lock_role = role_map.get(user_role, 'ATTENDANT')
        status_data = SheetEngine(user.branch).get_branch_lock_status(role_name=lock_role)

        # Check cashier sign-off status
        today = timezone.localdate()
        cashier_signed_off = not CashierFloat.objects.filter(
            daily_sheet__branch=user.branch,
            daily_sheet__date=today,
            is_signed_off=False,
            opening_float__isnull=False,
        ).exists()
        status_data['cashier_signed_off'] = cashier_signed_off

        # Sheet info for topbar display
        try:
            from apps.finance.models import DailySalesSheet
            sheet = DailySalesSheet.objects.filter(
                branch=user.branch,
                date=today,
            ).values('sheet_number', 'status').first()
            status_data['sheet_number'] = sheet['sheet_number'] if sheet else None
            status_data['sheet_status'] = sheet['status'] if sheet else None
        except Exception:
            status_data['sheet_number'] = None
            status_data['sheet_status'] = None

        # Check for active float dispute - hard blocks BM portal
        float_dispute_active = CashierFloat.objects.filter(
            daily_sheet__branch=user.branch,
            daily_sheet__date=today,
            physical_confirm_disputed=True,
            morning_acknowledged=False,
        ).select_related('cashier').first()

        if float_dispute_active:
            status_data['float_dispute_active'] = True
            status_data['dispute_cashier_name'] = float_dispute_active.cashier.full_name
            status_data['dispute_float_amount'] = str(float_dispute_active.opening_float)
            status_data['dispute_float_id'] = float_dispute_active.pk
        else:
            status_data['float_dispute_active'] = False

        # ── Closure awareness — shared by Cashier and Attendant lock overlays ──
        from datetime import timedelta
        from apps.finance.models import PublicHoliday

        tomorrow = today + timedelta(days=1)
        today_holiday    = PublicHoliday.objects.filter(branch=user.branch, date=today).first()
        tomorrow_holiday = PublicHoliday.objects.filter(branch=user.branch, date=tomorrow).first()

        status_data['is_today_sunday']      = today.weekday() == 6
        status_data['is_today_holiday']     = bool(today_holiday)
        status_data['today_holiday_name']   = today_holiday.name if today_holiday else None
        status_data['tomorrow_is_sunday']   = tomorrow.weekday() == 6
        status_data['tomorrow_holiday_name'] = tomorrow_holiday.name if tomorrow_holiday else None

        return Response(status_data)


class DeclareHolidayView(APIView):
    """
    POST /api/v1/finance/holidays/declare/
    Body: { date, name }

    BM declares a specific date as a public holiday for their branch.
    Ghana sometimes observes midweek holidays on the following Friday —
    there's no reliable way to compute this, so the BM declares the
    actual observed closure date directly. The 5am sheet-opening task
    reads this to auto-set is_public_holiday/public_holiday_name.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from datetime import datetime
        from apps.finance.models import PublicHoliday
        from django.db import IntegrityError

        branch = getattr(request.user, 'branch', None)
        if not branch:
            return Response(
                {'detail': 'No branch assigned.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        date_str = request.data.get('date', '').strip()
        name     = request.data.get('name', '').strip()

        if not date_str:
            return Response({'detail': 'date is required.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            target_date = datetime.strptime(date_str, '%Y-%m-%d').date()
        except ValueError:
            return Response({'detail': 'Invalid date format. Use YYYY-MM-DD.'}, status=status.HTTP_400_BAD_REQUEST)

        if not name:
            return Response({'detail': 'name is required.'}, status=status.HTTP_400_BAD_REQUEST)

        if target_date.weekday() == 6:
            return Response(
                {'detail': 'Sunday is already closed — no need to declare it as a holiday.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            holiday = PublicHoliday.objects.create(
                branch=branch,
                date=target_date,
                name=name,
                declared_by=request.user,
            )
        except IntegrityError:
            return Response(
                {'detail': f'A holiday is already declared for {target_date} at this branch.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response({
            'id': holiday.pk,
            'date': str(holiday.date),
            'name': holiday.name,
            'detail': f'{name} declared as a holiday for {target_date}.',
        }, status=status.HTTP_201_CREATED)


class HolidayListView(generics.ListAPIView):
    """
    GET /api/v1/finance/holidays/?upcoming=true
    Returns declared holidays for the requesting user's branch.
    Used by portals to check upcoming closures for lock-screen messaging.
    """
    permission_classes = [IsAuthenticated]
    pagination_class = None

    def get_serializer_class(self):
        from rest_framework import serializers
        from apps.finance.models import PublicHoliday

        class _Serializer(serializers.ModelSerializer):
            class Meta:
                model = PublicHoliday
                fields = ['id', 'date', 'name', 'branch']
        return _Serializer

    def get_queryset(self):
        from apps.finance.models import PublicHoliday
        branch = getattr(self.request.user, 'branch', None)
        if not branch:
            return PublicHoliday.objects.none()

        qs = PublicHoliday.objects.filter(branch=branch)

        if self.request.query_params.get('upcoming') == 'true':
            from django.utils import timezone
            qs = qs.filter(date__gte=timezone.localdate())

        return qs.order_by('date')


class EODSummaryView(APIView):
    """
    GET /api/v1/finance/sheets/<pk>/eod-summary/
    Returns a comprehensive end-of-day summary.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        try:
            sheet = DailySalesSheet.objects.select_related(
                'branch', 'opened_by', 'closed_by'
            ).get(pk=pk)
        except DailySalesSheet.DoesNotExist:
            return Response(
                {'detail': 'Sheet not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        if sheet.branch != getattr(request.user, 'branch', None):
            return Response(
                {'detail': 'Access denied.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        summary = EODService.get_summary(sheet, sheet.branch)
        # Each attendant's sign-off and what still needs the manager (13 Nov 2026).
        from apps.finance.attendant_signoff_engine import AttendantSignOffEngine
        summary['attendant_signoffs'] = AttendantSignOffEngine(sheet.branch).sheet_overview(sheet)
        # Files a person opened today with no job made or linked for the chat
        # (11 Nov 2026): for the BM to look at before closing. Never a gate.
        from apps.spine.unrecorded import unrecorded_files
        day = timezone.localtime(sheet.created_at).date()
        summary['unrecorded_files'] = [
            {**row, 'first_opened_at': row['first_opened_at'].isoformat()}
            for row in unrecorded_files(sheet.branch, day)
        ]
        # Jobs recorded after closing time, with when, by whom, for whom, and
        # where the files came from; amber where a chat's job says otherwise.
        from apps.spine.unrecorded import after_hours_jobs
        summary['after_hours_jobs'] = [
            {**row, 'recorded_at': row['recorded_at'].isoformat()}
            for row in after_hours_jobs(sheet.branch, day)
        ]
        return Response(summary)


# ============================================================================
# Invoices
# ============================================================================

class InvoiceListView(generics.ListAPIView):
    """
    GET /api/v1/finance/invoices/
    Returns invoices for the requesting user's branch.
    """
    serializer_class = InvoiceSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = StandardResultsPagination

    def get_queryset(self):
        user = self.request.user
        qs = Invoice.objects.select_related(
            'branch', 'job', 'generated_by'
        ).prefetch_related('line_items__service')

        if hasattr(user, 'branch') and user.branch:
            qs = qs.filter(branch=user.branch)

        # One job's invoices (18 Nov 2026): without this, ?job= was ignored and
        # every job page showed the branch's newest invoice as its own, so
        # "Make the invoice" never appeared. The same fix as receipts (13 Nov).
        # Lost in 1b2bf43 and restored 3 Dec 2026.
        job_id = self.request.query_params.get('job')
        if job_id:
            qs = qs.filter(job_id=job_id)

        invoice_type = self.request.query_params.get('type')
        status_param = self.request.query_params.get('status')
        if invoice_type:
            qs = qs.filter(invoice_type=invoice_type)
        if status_param:
            qs = qs.filter(status=status_param)

        period = self.request.query_params.get('period')
        today = timezone.now().date()
        if period == 'day':
            qs = qs.filter(issue_date=today)
        elif period == 'week':
            week_start = today - timedelta(days=today.weekday())
            qs = qs.filter(issue_date__gte=week_start)
        elif period == 'month':
            qs = qs.filter(issue_date__year=today.year, issue_date__month=today.month)

        return qs.order_by('-issue_date', '-id')


class InvoiceDetailView(generics.RetrieveAPIView):
    """
    GET /api/v1/finance/invoices/<id>/
    """
    serializer_class = InvoiceSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return Invoice.objects.select_related(
            'branch', 'job', 'generated_by'
        ).prefetch_related('line_items__service').filter(**self._mine())

    def _mine(self):
        # Only invoices of branches this person sees (7 Dec 2026).
        from apps.core.guards import visible_branch_ids
        ids = visible_branch_ids(self.request.user)
        return {} if ids is None else {'branch_id__in': ids}


class InvoiceCreateView(APIView):
    """
    POST /api/v1/finance/invoices/
    Create a job-linked or standalone invoice.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = InvoiceCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        branch = getattr(request.user, 'branch', None)
        if not branch:
            return Response(
                {'detail': 'No branch assigned.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        invoice, errors = InvoiceService.create(
            data=serializer.validated_data,
            user=request.user,
            branch=branch,
        )
        if errors:
            return Response({'detail': errors[0]}, status=status.HTTP_400_BAD_REQUEST)

        return Response(InvoiceSerializer(invoice).data, status=status.HTTP_201_CREATED)


class InvoiceSendView(APIView):
    """
    POST /api/v1/finance/invoices/<id>/send/
    Re-send an existing invoice via its delivery channel.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        try:
            invoice = Invoice.objects.get(pk=pk)
        except Invoice.DoesNotExist:
            return Response(
                {'detail': 'Invoice not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        from apps.core.guards import refuse
        refused = refuse(request.user, branch_id=invoice.branch_id)
        if refused:
            return refused

        if invoice.pay_later and invoice.job_id:
            # A bill (3 Dec 2026) really goes: in their chat, as the approved
            # message, or by SMS; and says so when nothing reached them.
            from apps.finance.services.billing import send_invoice
            sent, how = send_invoice(invoice)
            if not sent:
                return Response({'detail': 'It did not reach them: WhatsApp and SMS both failed. Try again shortly.'},
                                status=status.HTTP_502_BAD_GATEWAY)
            return Response({'detail': 'Invoice sent by SMS.' if how == 'sms' else 'Invoice sent on WhatsApp.'})

        _deliver_invoice(invoice)
        return Response({'detail': 'Invoice sent.'})


class InvoicePDFView(APIView):
    """
    GET /api/v1/finance/invoices/<id>/pdf/
    Download the invoice PDF.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        try:
            invoice = Invoice.objects.get(pk=pk)
        except Invoice.DoesNotExist:
            return Response({'detail': 'Invoice not found.'}, status=status.HTTP_404_NOT_FOUND)

        from apps.core.guards import refuse
        refused = refuse(request.user, branch_id=invoice.branch_id)
        if refused:
            return refused

        # Generate PDF if not exists
        if not invoice.pdf_path or not os.path.exists(invoice.pdf_path):
            try:
                from apps.finance.pdf.invoice_pdf import _generate_invoice_pdf
                _generate_invoice_pdf(invoice)
            except Exception as e:
                return Response(
                    {'detail': f'PDF generation failed: {e}'},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR,
                )

        response = FileResponse(
            open(invoice.pdf_path, 'rb'),
            content_type='application/pdf',
        )
        response['Content-Disposition'] = (
            f'attachment; filename="{invoice.invoice_number}.pdf"'
        )
        return response


def _deliver_invoice(invoice):
    """Send invoice via its delivery channel. Marks status as SENT."""
    invoice.status = Invoice.SENT
    invoice.sent_at = timezone.now()
    invoice.save(update_fields=['status', 'sent_at', 'updated_at'])


# ============================================================================
# Weekly Report
# ============================================================================

class WeeklyReportListView(generics.ListAPIView):
    """
    GET /api/v1/finance/weekly/
    Returns weekly reports for the requesting user's branch.
    """
    serializer_class = WeeklyReportListSerializer
    permission_classes = [IsAuthenticated]
    # The page groups every filing into month folders, so a truncated
    # response silently drops whole months off the end — March and April
    # vanished at 25 of 30 records with nothing to say they had. The list
    # is bounded by how long the branch has traded and stays small for
    # years; when it stops being small, page by year rather than by count,
    # so a page break never falls inside a month.
    pagination_class = None

    def get_queryset(self):
        user = self.request.user
        qs = WeeklyReport.objects.select_related('branch', 'submitted_by').prefetch_related('daily_sheets')
        if hasattr(user, 'branch') and user.branch:
            qs = qs.filter(branch=user.branch)
        return qs


class WeeklyReportDetailView(generics.RetrieveAPIView):
    """
    GET /api/v1/finance/weekly/<id>/
    Full weekly report detail including daily sheets.
    """
    serializer_class = WeeklyReportDetailSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        qs = WeeklyReport.objects.select_related('branch', 'submitted_by').prefetch_related('daily_sheets')
        if hasattr(user, 'branch') and user.branch:
            qs = qs.filter(branch=user.branch)
        return qs


class WeeklyReportPrepareView(APIView):
    """
    POST /api/v1/finance/weekly/prepare/
    Creates or refreshes a DRAFT weekly report for the current week.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        branch = getattr(request.user, 'branch', None)
        if not branch:
            return Response(
                {'detail': 'No branch assigned.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        report, created = WeeklyReportService.prepare(branch)
        return Response(
            WeeklyReportDetailSerializer(report).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class WeeklyReportNotesView(APIView):
    """
    PATCH /api/v1/finance/weekly/<id>/notes/
    BM adds or updates notes on a draft report.
    """
    permission_classes = [IsAuthenticated]

    def patch(self, request, pk):
        try:
            report = WeeklyReport.objects.get(pk=pk, branch=request.user.branch)
        except WeeklyReport.DoesNotExist:
            return Response({'detail': 'Report not found.'}, status=status.HTTP_404_NOT_FOUND)

        if report.is_locked:
            return Response({'detail': 'Report is locked.'}, status=status.HTTP_400_BAD_REQUEST)

        serializer = WeeklyReportNotesSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        report.bm_notes = serializer.validated_data['bm_notes']
        report.save(update_fields=['bm_notes', 'updated_at'])
        return Response(WeeklyReportDetailSerializer(report).data)


class WeeklyReportSubmitView(APIView):
    """
    POST /api/v1/finance/weekly/<id>/submit/
    BM submits and locks the weekly report.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        try:
            report = WeeklyReport.objects.prefetch_related('daily_sheets').get(
                pk=pk, branch=request.user.branch
            )
        except WeeklyReport.DoesNotExist:
            return Response({'detail': 'Report not found.'}, status=status.HTTP_404_NOT_FOUND)

        report, errors = WeeklyReportService.submit(report, submitted_by=request.user)
        if errors:
            return Response({'detail': errors[0]}, status=status.HTTP_400_BAD_REQUEST)

        return Response(WeeklyReportDetailSerializer(report).data)


class WeeklyReportPDFView(APIView):
    """
    GET /api/v1/finance/weekly/<id>/pdf/
    Download the weekly report PDF.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        try:
            report = WeeklyReport.objects.get(pk=pk, branch=request.user.branch)
        except WeeklyReport.DoesNotExist:
            return Response({'detail': 'Report not found.'}, status=status.HTTP_404_NOT_FOUND)

        if not report.pdf_path or not os.path.exists(report.pdf_path):
            try:
                from apps.finance.pdf.weekly_report_pdf import _generate_weekly_pdf
                _generate_weekly_pdf(report)
            except Exception as e:
                return Response({'detail': f'PDF generation failed: {e}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        response = FileResponse(
            open(report.pdf_path, 'rb'),
            content_type='application/pdf',
        )
        response['Content-Disposition'] = (
            f'attachment; filename="weekly_{report.branch.code}_W{report.week_number}_{report.year}.pdf"'
        )
        return response


class MonthlyCloseStatusView(APIView):
    """
    GET /api/v1/finance/monthly-close/?month=3&year=2026
    Returns the monthly close record + integrity check status.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        branch = getattr(request.user, 'branch', None)
        if not branch:
            return Response({'detail': 'No branch assigned.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            month = int(request.query_params.get('month', timezone.localdate().month))
            year = int(request.query_params.get('year', timezone.localdate().year))
        except ValueError:
            return Response({'detail': 'Invalid month or year.'}, status=status.HTTP_400_BAD_REQUEST)

        engine = MonthlyCloseEngine(branch, month, year)
        close, _ = engine.get_or_create()
        integrity = engine.check_integrity()

        return Response({
            'id': close.pk,
            'month': close.month,
            'year': close.year,
            'month_name': close.month_name,
            'status': close.status,
            'can_submit': close.can_submit,
            'can_endorse': close.can_endorse,
            'can_reject': close.can_reject,
            'is_locked': close.is_locked,
            'integrity': integrity,
            'submitted_by': close.submitted_by.full_name if close.submitted_by else None,
            'submitted_at': close.submitted_at.isoformat() if close.submitted_at else None,
            'endorsed_by': close.endorsed_by.full_name if close.endorsed_by else None,
            'endorsed_at': close.endorsed_at.isoformat() if close.endorsed_at else None,
            'rejected_by': close.rejected_by.full_name if close.rejected_by else None,
            'rejected_at': close.rejected_at.isoformat() if close.rejected_at else None,
            'rejection_reason': close.rejection_reason,
            'bm_notes': close.bm_notes,
            'finance_reviewer': close.finance_reviewer.full_name if close.finance_reviewer else None,
            'finance_cleared_at': close.finance_cleared_at.isoformat() if close.finance_cleared_at else None,
            'clarification_request': close.clarification_request,
            'clarification_response': close.clarification_response,
            'clarification_due_at': close.clarification_due_at.isoformat() if close.clarification_due_at else None,
            'rm_notes': close.rm_notes,
            'summary_snapshot': close.summary_snapshot,
        })


class MonthlyClosePrepareView(APIView):
    """
    POST /api/v1/finance/monthly-close/prepare/
    Builds and persists summary_snapshot on an OPEN monthly close.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        branch = getattr(request.user, 'branch', None)
        if not branch:
            return Response({'detail': 'No branch assigned.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            month = int(request.data.get('month', timezone.localdate().month))
            year = int(request.data.get('year', timezone.localdate().year))
        except (ValueError, TypeError):
            return Response({'detail': 'Invalid month or year.'}, status=status.HTTP_400_BAD_REQUEST)

        engine = MonthlyCloseEngine(branch, month, year)
        close, _ = engine.get_or_create()

        if close.status != 'OPEN':
            return Response(
                {'detail': f'Cannot prepare - current status is {close.status}.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        integrity = engine.check_integrity()
        if not integrity['can_submit']:
            errors = [c['detail'] for c in integrity['checks'].values() if not c['pass']]
            return Response({'detail': errors}, status=status.HTTP_400_BAD_REQUEST)

        snapshot = engine.build_snapshot()
        close.summary_snapshot = snapshot
        close.save(update_fields=['summary_snapshot'])

        return Response({
            'id': close.pk,
            'month': close.month,
            'year': close.year,
            'status': close.status,
            'can_submit': close.can_submit,
            'integrity': integrity,
            'summary_snapshot': close.summary_snapshot,
        })


class MonthlyCloseSubmitView(APIView):
    """
    POST /api/v1/finance/monthly-close/submit/
    BM submits the monthly close.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        branch = getattr(request.user, 'branch', None)
        if not branch:
            return Response({'detail': 'No branch assigned.'}, status=status.HTTP_400_BAD_REQUEST)

        today = timezone.localdate()
        month = request.data.get('month', today.month)
        year = request.data.get('year', today.year)
        notes = request.data.get('bm_notes', '')

        engine = MonthlyCloseEngine(branch, int(month), int(year))
        close, errors = engine.submit(request.user, notes)

        if errors:
            return Response({'detail': errors}, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            'id': close.pk,
            'status': close.status,
            'submitted_at': close.submitted_at.isoformat(),
            'message': f"{close.month_name} {close.year} submitted successfully. Assigned to Finance for review.",
        })


class MonthlyCloseEndorseView(APIView):
    """
    POST /api/v1/finance/monthly-close/<id>/endorse/
    Belt Manager endorses the monthly close.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        role = getattr(getattr(request.user, 'role', None), 'name', '')
        if role not in ('REGIONAL_MANAGER', 'SUPER_ADMIN'):
            return Response(
                {'detail': 'Only a Regional Manager can endorse monthly closes.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        try:
            close = MonthlyClose.objects.get(pk=pk)
        except MonthlyClose.DoesNotExist:
            return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        notes = request.data.get('rm_notes', '')
        engine = MonthlyCloseEngine(close.branch, close.month, close.year)
        close, errors = engine.endorse(request.user, notes)

        if errors:
            return Response({'detail': errors}, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            'id': close.pk,
            'status': close.status,
            'endorsed_at': close.endorsed_at.isoformat(),
            'message': f"{close.month_name} {close.year} endorsed. Awaiting lock on PDF download.",
        })


class MonthlyCloseRejectView(APIView):
    """
    POST /api/v1/finance/monthly-close/<id>/reject/
    Belt Manager rejects the monthly close.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        try:
            close = MonthlyClose.objects.get(pk=pk)
        except MonthlyClose.DoesNotExist:
            return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        reason = request.data.get('reason', '').strip()
        if not reason:
            return Response({'detail': 'Rejection reason is required.'}, status=status.HTTP_400_BAD_REQUEST)

        engine = MonthlyCloseEngine(close.branch, close.month, close.year)
        close, errors = engine.reject(request.user, reason)

        if errors:
            return Response({'detail': errors}, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            'id': close.pk,
            'status': close.status,
            'rejected_at': close.rejected_at.isoformat(),
            'message': 'Monthly close rejected. BM has been notified.',
        })


class MonthlyClosePDFView(APIView):
    """
    GET /api/v1/finance/monthly-close/<id>/pdf/
    Generate and download the monthly close PDF.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        try:
            close = MonthlyClose.objects.get(pk=pk)
        except MonthlyClose.DoesNotExist:
            return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        if not close.summary_snapshot:
            return Response(
                {'detail': 'No snapshot available - monthly close has not been submitted yet.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        engine = MonthlyCloseEngine(close.branch, close.month, close.year)
        pdf_bytes = engine.generate_pdf(close)

        filename = f"monthly_close_{close.branch.code}_{calendar.month_name[close.month]}_{close.year}.pdf"

        response = HttpResponse(pdf_bytes, content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response


class MonthlyClosePendingView(APIView):
    """
    GET /api/v1/finance/monthly-close/pending/
    Belt Manager: list all monthly closes awaiting endorsement.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        pending = MonthlyClose.objects.filter(
            status=MonthlyClose.Status.FINANCE_CLEARED,
        ).select_related(
            'branch', 'submitted_by', 'finance_reviewer'
        ).order_by('-year', '-month')

        data = [
            {
                'id': c.pk,
                'branch': c.branch.name,
                'branch_code': c.branch.code,
                'month': c.month,
                'year': c.year,
                'month_name': c.month_name,
                'submitted_by': c.submitted_by.full_name if c.submitted_by else '--',
                'submitted_at': c.submitted_at.isoformat() if c.submitted_at else None,
                'finance_reviewer': c.finance_reviewer.full_name if c.finance_reviewer else '--',
                'finance_cleared_at': c.finance_cleared_at.isoformat() if c.finance_cleared_at else None,
                'bm_notes': c.bm_notes,
                'finance_notes': c.finance_notes,
                'total_collected': str(
                    c.summary_snapshot.get('revenue', {}).get('total_collected', 0)
                ),
                'total_jobs': c.summary_snapshot.get('jobs', {}).get('total', 0),
            }
            for c in pending
        ]
        return Response(data)


class FloatAcknowledgeView(APIView):
    """
    POST /api/v1/finance/floats/<id>/acknowledge/
    Cashier confirms receipt of opening float with denomination breakdown.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        try:
            float_record = CashierFloat.objects.get(pk=pk)
        except CashierFloat.DoesNotExist:
            return Response(
                {'detail': 'Float record not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        breakdown = request.data.get('breakdown')
        if not breakdown or not isinstance(breakdown, dict):
            return Response(
                {'detail': 'Denomination breakdown is required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        result = FloatEngine.acknowledge(
            float_record=float_record,
            breakdown=breakdown,
            cashier=request.user,
        )

        if not result['ok']:
            return Response(
                {'detail': result['error']},
                status=status.HTTP_400_BAD_REQUEST,
            )

        f = result['float']
        return Response({
            'detail': 'Float acknowledged. Have a great shift!',
            'float_id': f.pk,
            'opening_float': str(f.opening_float),
            'morning_acknowledged': True,
            'acknowledged_at': f.morning_acknowledged_at.isoformat(),
        })


class MonthlyCloseDetailView(APIView):
    """
    GET /api/v1/finance/monthly-close/<pk>/
    Returns full monthly close detail including summary_snapshot.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        try:
            close = MonthlyClose.objects.select_related(
                'branch', 'submitted_by', 'endorsed_by', 'rejected_by'
            ).get(pk=pk)
        except MonthlyClose.DoesNotExist:
            return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        return Response({
            'id': close.pk,
            'branch': close.branch.name,
            'branch_code': close.branch.code,
            'month': close.month,
            'year': close.year,
            'month_name': close.month_name,
            'status': close.status,
            'submitted_by': close.submitted_by.full_name if close.submitted_by else '--',
            'submitted_at': close.submitted_at.isoformat() if close.submitted_at else None,
            'endorsed_by': close.endorsed_by.full_name if close.endorsed_by else None,
            'endorsed_at': close.endorsed_at.isoformat() if close.endorsed_at else None,
            'rejected_by': close.rejected_by.full_name if close.rejected_by else None,
            'rejected_at': close.rejected_at.isoformat() if close.rejected_at else None,
            'rejection_reason': close.rejection_reason,
            'bm_notes': close.bm_notes,
            'summary_snapshot': close.summary_snapshot,
        })


class MonthlyCloseMyQueueView(APIView):
    """
    GET /api/v1/finance/monthly-close/my-queue/
    Finance: list closes assigned to the current user.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        role = getattr(getattr(request.user, 'role', None), 'name', '')
        if role not in FINANCE_ROLES:
            return Response(
                {'detail': 'Access denied.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        scope = get_finance_scope(request.user)

        if role in REGIONAL_ROLES:
            closes = MonthlyClose.objects.filter(
                scope['branch_filter'],
                status__in=[
                    MonthlyClose.Status.FINANCE_REVIEWING,
                    MonthlyClose.Status.RESUBMITTED,
                ],
            ).select_related(
                'branch', 'submitted_by', 'finance_reviewer'
            ).order_by('-year', '-month')
        else:
            closes = MonthlyClose.objects.filter(
                finance_reviewer=request.user,
                status__in=[
                    MonthlyClose.Status.FINANCE_REVIEWING,
                    MonthlyClose.Status.RESUBMITTED,
                ],
            ).select_related(
                'branch', 'submitted_by', 'finance_reviewer'
            ).order_by('-year', '-month')

        data = []
        for c in closes:
            risk_score = None
            try:
                summary = MonthlyCloseSummary.objects.filter(monthly_close=c).first()
                if summary:
                    risk_score = summary.risk_score
            except Exception:
                pass

            snap = c.summary_snapshot or {}
            revenue = snap.get('revenue', {})
            jobs = snap.get('jobs', {})

            data.append({
                'id': c.pk,
                'branch': c.branch.name,
                'branch_code': c.branch.code,
                'month': c.month,
                'year': c.year,
                'month_name': c.month_name,
                'status': c.status,
                'submitted_by': c.submitted_by.full_name if c.submitted_by else '--',
                'submitted_at': c.submitted_at.isoformat() if c.submitted_at else None,
                'bm_notes': c.bm_notes,
                'clarification_request': c.clarification_request,
                'clarification_response': c.clarification_response,
                'clarification_due_at': c.clarification_due_at.isoformat() if c.clarification_due_at else None,
                'risk_score': risk_score,
                'total_collected': revenue.get('total_collected', '0'),
                'total_cash': revenue.get('total_cash', '0'),
                'total_momo': revenue.get('total_momo', '0'),
                'total_pos': revenue.get('total_pos', '0'),
                'total_petty_cash_out': revenue.get('total_petty_cash_out', '0'),
                'total_credit_issued': revenue.get('total_credit_issued', '0'),
                'total_credit_settled': revenue.get('total_credit_settled', '0'),
                'cash_pct': revenue.get('cash_pct', 0),
                'momo_pct': revenue.get('momo_pct', 0),
                'pos_pct': revenue.get('pos_pct', 0),
                'total_jobs': jobs.get('total', 0),
                'jobs_complete': jobs.get('complete', 0),
                'jobs_cancelled': jobs.get('cancelled', 0),
                'completion_rate': jobs.get('completion_rate', 0),
                'top_services': snap.get('top_services', [])[:3],
                'weekly_breakdown': snap.get('weekly_breakdown', []),
            })

        data.sort(key=lambda x: (x['risk_score'] or 0), reverse=True)
        return Response(data)


class MonthlyCloseMyHistoryView(APIView):
    """
    GET /api/v1/finance/monthly-close/my-history/
    Finance: list closes this user has cleared.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        role = getattr(getattr(request.user, 'role', None), 'name', '')
        if role not in FINANCE_ROLES:
            return Response(
                {'detail': 'Access denied.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        scope = get_finance_scope(request.user)

        if role in REGIONAL_ROLES:
            closes = MonthlyClose.objects.filter(
                scope['branch_filter'],
                status__in=[
                    MonthlyClose.Status.FINANCE_CLEARED,
                    MonthlyClose.Status.ENDORSED,
                    MonthlyClose.Status.LOCKED,
                ],
            ).select_related('branch', 'submitted_by').order_by('-year', '-month')
        else:
            closes = MonthlyClose.objects.filter(
                finance_reviewer=request.user,
                status__in=[
                    MonthlyClose.Status.FINANCE_CLEARED,
                    MonthlyClose.Status.ENDORSED,
                    MonthlyClose.Status.LOCKED,
                ],
            ).select_related('branch', 'submitted_by').order_by('-year', '-month')

        data = [
            {
                'id': c.pk,
                'branch': c.branch.name,
                'branch_code': c.branch.code,
                'month': c.month,
                'year': c.year,
                'month_name': c.month_name,
                'status': c.status,
                'submitted_by': c.submitted_by.full_name if c.submitted_by else '--',
                'submitted_at': c.submitted_at.isoformat() if c.submitted_at else None,
                'finance_cleared_at': c.finance_cleared_at.isoformat() if c.finance_cleared_at else None,
                'total_collected': str(
                    c.summary_snapshot.get('revenue', {}).get('total_collected', 0)
                ),
                'total_jobs': c.summary_snapshot.get('jobs', {}).get('total', 0),
            }
            for c in closes
        ]
        return Response(data)


class MonthlyCloseMyBranchesView(APIView):
    """
    GET /api/v1/finance/monthly-close/my-branches/
    Finance: all closes assigned to this user, grouped by branch.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        role = getattr(getattr(request.user, 'role', None), 'name', '')
        if role not in FINANCE_ROLES:
            return Response(
                {'detail': 'Access denied.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        scope = get_finance_scope(request.user)

        if role in REGIONAL_ROLES:
            all_closes = MonthlyClose.objects.filter(
                scope['branch_filter'],
            ).select_related(
                'branch', 'submitted_by', 'finance_reviewer'
            ).order_by('branch__name', '-year', '-month')
        else:
            all_closes = MonthlyClose.objects.filter(
                finance_reviewer=request.user,
            ).select_related(
                'branch', 'submitted_by', 'finance_reviewer'
            ).order_by('branch__name', '-year', '-month')

        branches = defaultdict(lambda: {'active': None, 'history': []})

        active_statuses = {
            MonthlyClose.Status.FINANCE_REVIEWING,
            MonthlyClose.Status.RESUBMITTED,
            MonthlyClose.Status.NEEDS_CLARIFICATION,
        }
        history_statuses = {
            MonthlyClose.Status.FINANCE_CLEARED,
            MonthlyClose.Status.ENDORSED,
            MonthlyClose.Status.LOCKED,
        }

        for c in all_closes:
            key = c.branch.code
            snap = c.summary_snapshot or {}
            revenue = snap.get('revenue', {})
            jobs = snap.get('jobs', {})

            if c.status in active_statuses:
                branches[key]['branch'] = c.branch.name
                branches[key]['branch_code'] = c.branch.code
                branches[key]['active'] = {
                    'id': c.pk,
                    'month': c.month,
                    'year': c.year,
                    'month_name': c.month_name,
                    'status': c.status,
                    'submitted_by': c.submitted_by.full_name if c.submitted_by else '--',
                    'submitted_at': c.submitted_at.isoformat() if c.submitted_at else None,
                    'bm_notes': c.bm_notes,
                    'clarification_request': c.clarification_request,
                    'clarification_response': c.clarification_response,
                    'clarification_due_at': c.clarification_due_at.isoformat() if c.clarification_due_at else None,
                    'total_collected': revenue.get('total_collected', '0'),
                    'total_cash': revenue.get('total_cash', '0'),
                    'total_momo': revenue.get('total_momo', '0'),
                    'total_pos': revenue.get('total_pos', '0'),
                    'total_petty_cash_out': revenue.get('total_petty_cash_out', '0'),
                    'total_credit_settled': revenue.get('total_credit_settled', '0'),
                    'cash_pct': revenue.get('cash_pct', 0),
                    'momo_pct': revenue.get('momo_pct', 0),
                    'pos_pct': revenue.get('pos_pct', 0),
                    'total_jobs': jobs.get('total', 0),
                    'jobs_complete': jobs.get('complete', 0),
                    'jobs_cancelled': jobs.get('cancelled', 0),
                    'completion_rate': jobs.get('completion_rate', 0),
                    'top_services': snap.get('top_services', [])[:3],
                    'weekly_breakdown': snap.get('weekly_breakdown', []),
                }
            elif c.status in history_statuses:
                if 'branch' not in branches[key]:
                    branches[key]['branch'] = c.branch.name
                    branches[key]['branch_code'] = c.branch.code
                branches[key]['history'].append({
                    'id': c.pk,
                    'month': c.month,
                    'year': c.year,
                    'month_name': c.month_name,
                    'status': c.status,
                    'total_collected': revenue.get('total_collected', '0'),
                    'finance_cleared_at': c.finance_cleared_at.isoformat() if c.finance_cleared_at else None,
                })

        result = []
        for key, data in branches.items():
            if 'branch' not in data:
                continue
            result.append({
                'branch': data['branch'],
                'branch_code': data['branch_code'],
                'active': data['active'],
                'history': data['history'],
            })

        result.sort(key=lambda x: (0 if x['active'] else 1, x['branch']))

        return Response(result)


class MonthlyCloseClearView(APIView):
    """
    POST /api/v1/finance/monthly-close/<id>/clear/
    Finance clears the monthly close.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        role = getattr(getattr(request.user, 'role', None), 'name', '')
        if role not in FINANCE_ROLES:
            return Response(
                {'detail': 'Only Finance reviewers can clear monthly closes.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        try:
            close = MonthlyClose.objects.get(pk=pk)
        except MonthlyClose.DoesNotExist:
            return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        # Ensure this Finance user is the assigned reviewer
        if close.finance_reviewer != request.user and role != 'SUPER_ADMIN':
            return Response(
                {'detail': 'This close is not assigned to you.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        notes = request.data.get('finance_notes', '')
        engine = MonthlyCloseEngine(close.branch, close.month, close.year)
        close, errors = engine.clear(request.user, notes)

        if errors:
            return Response({'detail': errors}, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            'id': close.pk,
            'status': close.status,
            'finance_cleared_at': close.finance_cleared_at.isoformat(),
            'message': f"{close.month_name} {close.year} cleared. Regional Manager notified.",
        })


class MonthlyCloseRequestClarificationView(APIView):
    """
    POST /api/v1/finance/monthly-close/<id>/request-clarification/
    Finance flags items requiring BM clarification.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        role = getattr(getattr(request.user, 'role', None), 'name', '')
        if role not in FINANCE_ROLES:
            return Response(
                {'detail': 'Only Finance reviewers can request clarification.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        try:
            close = MonthlyClose.objects.get(pk=pk)
        except MonthlyClose.DoesNotExist:
            return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        if close.finance_reviewer != request.user and role != 'SUPER_ADMIN':
            return Response(
                {'detail': 'This close is not assigned to you.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        clarification = request.data.get('clarification', '').strip()
        if not clarification:
            return Response(
                {'detail': 'Clarification request cannot be empty.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        engine = MonthlyCloseEngine(close.branch, close.month, close.year)
        close, errors = engine.request_clarification(request.user, clarification)

        if errors:
            return Response({'detail': errors}, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            'id': close.pk,
            'status': close.status,
            'clarification_due_at': close.clarification_due_at.isoformat(),
            'message': 'Clarification requested. Branch Manager has 24 hours to respond.',
        })


class FloatPhysicalConfirmView(APIView):
    """
    POST /api/v1/finance/floats/<id>/physical-confirm/
    Cashier confirms or disputes physical receipt of float.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        try:
            float_record = CashierFloat.objects.select_related(
                'daily_sheet', 'cashier'
            ).get(pk=pk, cashier=request.user)
        except CashierFloat.DoesNotExist:
            return Response(
                {'detail': 'Float record not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        if float_record.morning_acknowledged:
            return Response(
                {'detail': 'Float already acknowledged.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        received = request.data.get('received', True)

        if received:
            return Response({
                'detail': 'Receipt confirmed. Please count your float.',
                'float_status': 'PENDING_ACK',
                'float_id': float_record.pk,
                'opening_float': str(float_record.opening_float),
            })
        else:
            float_record.physical_confirm_disputed = True
            float_record.physical_confirm_disputed_at = timezone.now()
            float_record.save(update_fields=[
                'physical_confirm_disputed',
                'physical_confirm_disputed_at',
                'updated_at',
            ])

            self._notify_rm_dispute(float_record)
            self._notify_bm_dispute(float_record)

            return Response({
                'detail': 'Dispute recorded. RM and BM have been notified.',
                'float_status': 'PENDING_PHYSICAL_CONFIRM',
                'disputed': True,
            })

    def _notify_rm_dispute(self, float_record):
        try:
            branch = float_record.daily_sheet.branch
            rm_users = CustomUser.objects.filter(
                role__name='REGIONAL_MANAGER',
                is_active=True,
                region=branch.region,
            )
            for rm in rm_users:
                notify(
                    recipient=rm,
                    verb='FLOAT_DISPUTE',
                    message=(
                        f"{float_record.cashier.full_name} at {branch.name} "
                        f"reported not receiving their opening float of "
                        f"GHS {float_record.opening_float}. "
                        f"Branch Manager has been notified and portal blocked."
                    ),
                    link='/portal/regional-manager/',
                )
        except Exception:
            logger.exception('FloatPhysicalConfirmView: failed to notify RM of dispute')

    def _notify_bm_dispute(self, float_record):
        try:
            branch = float_record.daily_sheet.branch
            bm = CustomUser.objects.filter(
                branch=branch,
                role__name='BRANCH_MANAGER',
                is_active=True,
            ).first()
            if bm:
                notify(
                    recipient=bm,
                    verb='FLOAT_DISPUTE',
                    message=(
                        f"{float_record.cashier.full_name} reported not receiving "
                        f"their opening float of GHS {float_record.opening_float}. "
                        f"Please hand over the float and ask them to re-confirm. "
                        f"Your portal is blocked until this is resolved."
                    ),
                    link='/portal/dashboard/',
                )
        except Exception:
            logger.exception('FloatPhysicalConfirmView: failed to notify BM of dispute')


class FloatReConfirmView(APIView):
    """
    POST /api/v1/finance/floats/<id>/re-confirm/
    Cashier re-confirms physical receipt after BM has handed over the float.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        try:
            float_record = CashierFloat.objects.select_related(
                'daily_sheet', 'cashier'
            ).get(pk=pk, cashier=request.user)
        except CashierFloat.DoesNotExist:
            return Response(
                {'detail': 'Float record not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        if not float_record.physical_confirm_disputed:
            return Response(
                {'detail': 'No active dispute on this float.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if float_record.morning_acknowledged:
            return Response(
                {'detail': 'Float already acknowledged.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        float_record.physical_confirm_disputed = False
        float_record.save(update_fields=['physical_confirm_disputed', 'updated_at'])

        self._notify_rm_resolved(float_record)

        return Response({
            'detail': 'Receipt confirmed. Please count your float.',
            'float_status': 'PENDING_ACK',
            'float_id': float_record.pk,
            'opening_float': str(float_record.opening_float),
        })

    def _notify_rm_resolved(self, float_record):
        try:
            branch = float_record.daily_sheet.branch
            rm_users = CustomUser.objects.filter(
                role__name='REGIONAL_MANAGER',
                is_active=True,
                region=branch.region,
            )
            for rm in rm_users:
                notify(
                    recipient=rm,
                    verb='FLOAT_DISPUTE_RESOLVED',
                    message=(
                        f"Float dispute at {branch.name} resolved. "
                        f"{float_record.cashier.full_name} has confirmed receipt of "
                        f"GHS {float_record.opening_float}. BM portal unblocked."
                    ),
                    link='/portal/regional-manager/',
                )
        except Exception:
            logger.exception('FloatReConfirmView: failed to notify RM of resolution')

class MarkDisruptedView(APIView):
    """
    POST /api/v1/finance/sheets/<pk>/mark-disrupted/
    BM submits a disruption claim with evidence.
    Sheet must be closed or auto-closed — not still open.
    Sets disruption_status to PENDING_REVIEW.
    Owner must approve before it takes effect.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        from django.utils import timezone

        try:
            sheet = DailySalesSheet.objects.get(pk=pk, branch=request.user.branch)
        except DailySalesSheet.DoesNotExist:
            return Response({'detail': 'Sheet not found.'}, status=status.HTTP_404_NOT_FOUND)

        if sheet.disruption_status in ('PENDING_REVIEW', 'APPROVED'):
            return Response(
                {'detail': 'Disruption already submitted or approved.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        reason   = request.data.get('reason', '').strip()
        evidence = request.data.get('evidence', '').strip()
        notes    = request.data.get('notes', '').strip()

        if not reason:
            return Response({'detail': 'reason is required.'}, status=status.HTTP_400_BAD_REQUEST)
        if reason not in [r[0] for r in DailySalesSheet.DisruptionReason.choices]:
            return Response({'detail': f'Invalid reason.'}, status=status.HTTP_400_BAD_REQUEST)
        if not evidence:
            return Response(
                {'detail': 'evidence is required — provide a URL, reference number, or provable source.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Close the sheet if still open
        if sheet.status == DailySalesSheet.Status.OPEN:
            sheet.status    = DailySalesSheet.Status.CLOSED
            sheet.closed_at = timezone.now()
            sheet.closed_by = request.user

        sheet.disruption_reason       = reason
        sheet.disruption_evidence     = evidence
        sheet.disruption_notes        = notes
        sheet.disruption_status       = 'PENDING_REVIEW'
        sheet.disruption_submitted_by = request.user
        sheet.disruption_submitted_at = timezone.now()
        sheet.save()

        return Response({
            'detail': 'Disruption submitted for owner review.',
            'sheet_id': sheet.pk,
            'disruption_status': sheet.disruption_status,
        })


class ReportMissingDayDisruptionView(APIView):
    """
    POST /api/v1/finance/sheets/report-disruption/
    Body: { date, reason, evidence, notes }

    Used when NO sheet exists at all for a given date (e.g. power was
    out before the 5am auto-open task could fire). Creates the sheet
    retroactively in CLOSED status with disruption fields set to
    PENDING_REVIEW, same as MarkDisruptedView but for a sheet that
    was never created.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from django.utils import timezone
        from datetime import datetime

        branch = request.user.branch
        if not branch:
            return Response({'detail': 'No branch assigned.'}, status=status.HTTP_400_BAD_REQUEST)

        date_str = request.data.get('date', '').strip()
        reason   = request.data.get('reason', '').strip()
        evidence = request.data.get('evidence', '').strip()
        notes    = request.data.get('notes', '').strip()

        if not date_str:
            return Response({'detail': 'date is required.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            target_date = datetime.strptime(date_str, '%Y-%m-%d').date()
        except ValueError:
            return Response({'detail': 'Invalid date format. Use YYYY-MM-DD.'}, status=status.HTTP_400_BAD_REQUEST)

        if not reason or reason not in [r[0] for r in DailySalesSheet.DisruptionReason.choices]:
            return Response({'detail': 'Valid reason is required.'}, status=status.HTTP_400_BAD_REQUEST)
        if not evidence:
            return Response(
                {'detail': 'evidence is required — provide a URL, reference number, or provable source.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # If a sheet already exists for this date, don't duplicate — redirect logic
        existing = DailySalesSheet.objects.filter(branch=branch, date=target_date).first()
        if existing:
            return Response(
                {'detail': 'A sheet already exists for this date.', 'sheet_id': existing.pk},
                status=status.HTTP_400_BAD_REQUEST,
            )

        sheet = DailySalesSheet.objects.create(
            branch                   = branch,
            date                     = target_date,
            status                   = DailySalesSheet.Status.CLOSED,
            closed_at                = timezone.now(),
            closed_by                = request.user,
            disruption_reason        = reason,
            disruption_evidence      = evidence,
            disruption_notes         = notes,
            disruption_status        = 'PENDING_REVIEW',
            disruption_submitted_by  = request.user,
            disruption_submitted_at  = timezone.now(),
        )

        return Response({
            'detail': 'Disruption reported for missing day. Sheet created and pending owner review.',
            'sheet_id': sheet.pk,
        }, status=status.HTTP_201_CREATED)



class ApproveDisruptionView(APIView):
    """
    POST /api/v1/finance/sheets/<pk>/approve-disruption/
    Owner only. Approves a pending disruption claim.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        from django.utils import timezone

        if not request.user.is_business_owner:
            return Response(
                {'detail': 'Only the business owner can approve disruptions.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        try:
            sheet = DailySalesSheet.objects.get(pk=pk)
        except DailySalesSheet.DoesNotExist:
            return Response({'detail': 'Sheet not found.'}, status=status.HTTP_404_NOT_FOUND)

        if sheet.disruption_status != 'PENDING_REVIEW':
            return Response(
                {'detail': 'No pending disruption to approve.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        sheet.disruption_status     = 'APPROVED'
        sheet.disruption_reviewed_by  = request.user
        sheet.disruption_reviewed_at  = timezone.now()
        sheet.save(update_fields=[
            'disruption_status', 'disruption_reviewed_by', 'disruption_reviewed_at'
        ])

        # Remove any snapshots already created for this sheet before
        # approval — they'd otherwise corrupt the prediction engine's
        # historical curve with a non-representative disrupted day.
        try:
            from apps.analytics.models import HourlySheetSnapshot
            deleted, _ = HourlySheetSnapshot.objects.filter(daily_sheet=sheet).delete()
            if deleted:
                import logging
                logging.getLogger(__name__).info(
                    'ApproveDisruptionView: removed %d snapshot(s) for sheet %s after approval',
                    deleted, sheet.pk,
                )
        except Exception:
            import logging
            logging.getLogger(__name__).exception(
                'ApproveDisruptionView: snapshot cleanup failed for sheet %s', sheet.pk
            )

        return Response({'detail': 'Disruption approved.', 'sheet_id': sheet.pk})


class RejectDisruptionView(APIView):
    """
    POST /api/v1/finance/sheets/<pk>/reject-disruption/
    Owner only. Rejects a pending disruption claim.
    Body: { rejection_reason }
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        from django.utils import timezone

        if not request.user.is_business_owner:
            return Response(
                {'detail': 'Only the business owner can reject disruptions.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        try:
            sheet = DailySalesSheet.objects.get(pk=pk)
        except DailySalesSheet.DoesNotExist:
            return Response({'detail': 'Sheet not found.'}, status=status.HTTP_404_NOT_FOUND)

        if sheet.disruption_status != 'PENDING_REVIEW':
            return Response(
                {'detail': 'No pending disruption to reject.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        rejection_reason = request.data.get('rejection_reason', '').strip()
        if not rejection_reason:
            return Response(
                {'detail': 'rejection_reason is required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        sheet.disruption_status           = 'REJECTED'
        sheet.disruption_reviewed_by      = request.user
        sheet.disruption_reviewed_at      = timezone.now()
        sheet.disruption_rejection_reason = rejection_reason
        sheet.save(update_fields=[
            'disruption_status', 'disruption_reviewed_by',
            'disruption_reviewed_at', 'disruption_rejection_reason',
        ])

        return Response({'detail': 'Disruption rejected.', 'sheet_id': sheet.pk})


class BranchStatementView(APIView):
    """
    GET /api/v1/finance/branch-statement/?date_from=YYYY-MM-DD&date_to=YYYY-MM-DD
    Generates an investor/bank-presentable PDF statement for the
    requesting user's branch over the given date range.

    Access gated: the business owner, or an account with can_make_statement
    (14 Dec 2026: Khofi's own Branch Manager account). The owner may add
    &branch=<id> for any branch; anyone else gets their own branch.
    Deliberately NOT self-serve for regular BMs — see project notes.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from datetime import datetime
        from apps.finance.services.branch_statement_service import BranchStatementService
        from apps.finance.pdf.branch_statement_pdf import build_branch_statement_pdf
        from django.http import HttpResponse

        user = request.user
        if not (user.is_business_owner or user.can_make_statement):
            return Response(
                {'detail': 'You do not have permission to generate branch statements.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        # The owner may name any branch (the Eye, 14 Dec 2026); anyone else
        # let make it gets their own branch only.
        branch = getattr(user, 'branch', None)
        asked = request.query_params.get('branch')
        if asked and user.is_business_owner:
            from apps.organization.models import Branch
            branch = Branch.objects.filter(pk=asked).first() if str(asked).isdigit() else None
            if not branch:
                return Response({'detail': 'No such branch.'}, status=status.HTTP_404_NOT_FOUND)
        if not branch:
            return Response({'detail': 'No branch assigned.'}, status=status.HTTP_400_BAD_REQUEST)

        date_from_str = request.query_params.get('date_from')
        date_to_str   = request.query_params.get('date_to')
        if not date_from_str or not date_to_str:
            return Response(
                {'detail': 'date_from and date_to are required (YYYY-MM-DD).'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            date_from = datetime.strptime(date_from_str, '%Y-%m-%d').date()
            date_to   = datetime.strptime(date_to_str, '%Y-%m-%d').date()
        except ValueError:
            return Response({'detail': 'Invalid date format. Use YYYY-MM-DD.'}, status=status.HTTP_400_BAD_REQUEST)

        if date_from > date_to:
            return Response({'detail': 'date_from must be before date_to.'}, status=status.HTTP_400_BAD_REQUEST)

        payload  = BranchStatementService.generate(branch, date_from, date_to)
        pdf_bytes = build_branch_statement_pdf(payload)

        filename = f"{branch.code}-statement-{date_from}-to-{date_to}.pdf"
        response = HttpResponse(pdf_bytes, content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response

class StrandedSheetsView(APIView):
    """
    GET /api/v1/finance/sheets/stranded/

    Sheets that were never closed on their own day, with everything the
    recovery form needs. Also reports whether the manager may proceed
    unaided or whether the backlog has grown past the point where a
    regional manager must intervene.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from apps.finance.services.recovery_service import RecoveryService

        branch = getattr(request.user, 'branch', None)
        if not branch:
            return Response(
                {'detail': 'No branch assigned.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        gate = RecoveryService.can_recover(branch, actor=request.user)
        sheets = RecoveryService.get_stranded_sheets(branch)

        return Response({
            'stranded_count' : gate['stranded_count'],
            'can_recover'    : gate['allowed'],
            'requires_rm'    : gate['requires_rm'],
            'max_bm_days'    : RecoveryService.MAX_BM_RECOVERY_DAYS,
            'sheets'         : [
                RecoveryService.get_recovery_context(s) for s in sheets
            ],
        })


class RecoverSheetView(APIView):
    """
    POST /api/v1/finance/sheets/<id>/recover/

    Records a backdated reconciliation for a sheet that was never closed
    on its own day, then closes it — which stages the following day's
    float and unblocks the next stranded day.

    Restricted to branch managers and above: this writes a financial
    record for a day that has already passed.
    """
    permission_classes = [IsAuthenticated]

    ALLOWED_ROLES = ('BRANCH_MANAGER', 'REGIONAL_MANAGER', 'SUPER_ADMIN')

    def post(self, request, pk):
        from apps.finance.services.recovery_service import RecoveryService
        from apps.accounts.models import CustomUser
        from .serializers import SheetRecoverySerializer

        role = getattr(getattr(request.user, 'role', None), 'name', 'ATTENDANT')
        if role not in self.ALLOWED_ROLES:
            return Response(
                {'detail': 'You do not have permission to recover a sheet.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        branch = getattr(request.user, 'branch', None)
        if not branch:
            return Response(
                {'detail': 'No branch assigned.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            sheet = DailySalesSheet.objects.select_related('branch').get(
                pk=pk, branch=branch,
            )
        except DailySalesSheet.DoesNotExist:
            return Response(
                {'detail': 'Sheet not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        serializer = SheetRecoverySerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        data = serializer.validated_data

        try:
            cashier = CustomUser.objects.get(
                pk=data['reconciled_with'], branch=branch,
            )
        except CustomUser.DoesNotExist:
            return Response(
                {'detail': 'Cashier not found at this branch.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        result = RecoveryService.recover_sheet(
            sheet           = sheet,
            opening_float   = data['opening_float'],
            closing_cash    = data['closing_cash'],
            reason          = data['reason'],
            notes           = data['notes'],
            recovered_by    = request.user,
            reconciled_with = cashier,
            variance_notes  = data.get('variance_notes', ''),
        )

        if not result['ok']:
            return Response(
                {'detail': result['error']},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response({
            'sheet_id' : result['sheet'].pk,
            'date'     : result['sheet'].date,
            'status'   : result['sheet'].status,
            'variance' : str(result['variance']),
            'detail'   : (
                f"{result['sheet'].date:%d %b} recovered and closed. "
                f"The following day's float has been staged."
            ),
        })

class WalletBalanceListView(APIView):
    """
    GET /api/v1/finance/wallets/

    Customers currently holding wallet credit at this branch. Read-only:
    wallet credit is redeemable against a job at the counter and never
    paid out, so there is nothing for a cashier to action here — it exists
    so she can see, for the customer in front of her, that money is waiting.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from apps.customers.models import CustomerProfile

        branch = getattr(request.user, 'branch', None)
        if not branch:
            return Response(
                {'detail': 'No branch assigned.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        holders = CustomerProfile.objects.filter(
            wallet_balance__gt=0,
        ).order_by('-wallet_balance')

        return Response([
            {
                'customer_id'  : c.pk,
                'name'         : c.full_name,
                'phone'        : c.contact_phone,
                'company_name' : c.company_name,
                'balance'      : str(c.wallet_balance),
                'last_activity': c.wallet_last_activity_at,
            }
            for c in holders
        ])

class MonthlyCloseRespondClarificationView(APIView):
    """
    POST /api/v1/finance/monthly-close/<id>/respond-clarification/

    The branch manager answers what Finance asked. The engine has always
    had respond_clarification and the model has always had the state to
    move into — there was simply no way in, so a close that reached
    NEEDS_CLARIFICATION could not leave it.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        try:
            close = MonthlyClose.objects.get(pk=pk)
        except MonthlyClose.DoesNotExist:
            return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

        # The manager of the branch the close belongs to, and nobody else.
        # Finance asked this branch a question; another branch's manager
        # answering it would be nonsense.
        branch = getattr(request.user, 'branch', None)
        role   = getattr(getattr(request.user, 'role', None), 'name', '')
        if role != 'SUPER_ADMIN' and (not branch or branch.id != close.branch_id):
            return Response(
                {'detail': 'This close belongs to another branch.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        answer = request.data.get('response', '').strip()
        if not answer:
            return Response(
                {'detail': 'A response cannot be empty.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        engine = MonthlyCloseEngine(close.branch, close.month, close.year)
        close, errors = engine.respond_clarification(request.user, answer)

        if errors:
            return Response({'detail': errors}, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            'id':      close.pk,
            'status':  close.status,
            'message': f"Response sent. {close.month_name} {close.year} is back with Finance.",
        })


class MonthReviewView(APIView):
    """
    GET /api/v1/finance/monthly-close/review/?month=8&year=2026

    Every day of the month, inside the weekly filing that covers it, with
    the checks and any note already written. This is what the branch
    manager reads before filing — twenty-six days is more than anyone
    reads carefully every time, so the days worth a second look say so.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from apps.finance.selectors.month_review import get_month_review

        branch = getattr(request.user, 'branch', None)
        if not branch:
            return Response({'detail': 'No branch assigned.'},
                            status=status.HTTP_400_BAD_REQUEST)

        try:
            month = int(request.query_params.get('month', timezone.localdate().month))
            year  = int(request.query_params.get('year', timezone.localdate().year))
        except ValueError:
            return Response({'detail': 'Invalid month or year.'},
                            status=status.HTTP_400_BAD_REQUEST)

        return Response(get_month_review(branch, month, year))


class DayNoteCreateView(DailySalesSheetNotesView):
    """
    POST /api/v1/finance/sheets/<pk>/notes/
    Body: { body, kind? }

    The same address as the sheet's own note, which is a PATCH, so it is
    inherited from that view. They were two routes with one path, and the
    first, PATCH only, answered every POST with 405: no explanation written
    while reviewing a month was ever saved (18 Nov 2026).

    Says why a day is the way it is. Usually written while reviewing the
    month, against a day the checks flagged — an explanation given once,
    so it is not asked for again.

    Notes are never edited or removed: a day that looked odd, was
    explained, and was queried anyway should read in that order.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        from apps.finance.models import DailySalesSheet, DaySheetNote
        from apps.finance.services.close_checks import check_month

        try:
            sheet = DailySalesSheet.objects.select_related('branch').get(pk=pk)
        except DailySalesSheet.DoesNotExist:
            return Response({'detail': 'Not found.'},
                            status=status.HTTP_404_NOT_FOUND)

        branch = getattr(request.user, 'branch', None)
        role   = getattr(getattr(request.user, 'role', None), 'name', '')
        if role != 'SUPER_ADMIN' and (not branch or branch.id != sheet.branch_id):
            return Response({'detail': 'That day belongs to another branch.'},
                            status=status.HTTP_403_FORBIDDEN)

        body = request.data.get('body', '').strip()
        if not body:
            return Response({'detail': 'A note cannot be empty.'},
                            status=status.HTTP_400_BAD_REQUEST)

        kind = request.data.get('kind', DaySheetNote.Kind.REVIEW)
        if kind not in DaySheetNote.Kind.values:
            return Response({'detail': 'Unknown note type.'},
                            status=status.HTTP_400_BAD_REQUEST)

        # What the checks said at the time. Thresholds will change, and a
        # note explaining a flag reads oddly later if the flag it answered
        # no longer fires.
        checks = check_month(sheet.branch, sheet.date.month, sheet.date.year)
        flagged_for = checks['days'].get(sheet.date.isoformat(), [])

        note = DaySheetNote.objects.create(
            daily_sheet = sheet,
            kind        = kind,
            body        = body,
            author      = request.user,
            flagged_for = flagged_for,
        )

        return Response({
            'id':         note.pk,
            'kind':       note.kind,
            'body':       note.body,
            'author':     request.user.full_name,
            'created_at': note.created_at.isoformat(),
        }, status=status.HTTP_201_CREATED)


class OutstandingWeekView(APIView):
    """
    GET /api/v1/finance/weekly/outstanding/

    The week this branch owes, or nothing. Polled by the branch manager's
    portal, which blocks until it is filed.

    A draft is prepared as a side effect when one is missing: the Saturday
    task is a convenience and this is the guarantee, so a week nobody
    prepared is still a week that can be filed right now.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from apps.finance.models import DailySalesSheet
        from apps.finance.services.weekly_report_service import WeeklyReportService

        # Filing is the manager's job. The cashier and the attendant keep
        # working — a branch that cannot trade because a filing is late is
        # a worse outcome than a late filing.
        role = getattr(getattr(request.user, 'role', None), 'name', '')
        if role != 'BRANCH_MANAGER':
            return Response({'outstanding': None})

        branch = getattr(request.user, 'branch', None)
        if not branch:
            return Response({'outstanding': None})

        report = WeeklyReportService.outstanding_week(branch)
        if report is None:
            return Response({'outstanding': None})

        # A week with a day still open cannot be submitted, and the modal
        # must say which day rather than offer a button that fails.
        open_days = list(
            DailySalesSheet.objects
            .filter(
                branch = branch,
                date__range = [report.date_from, report.date_to],
                status = DailySalesSheet.Status.OPEN,
            )
            .order_by('date')
            .values_list('date', flat=True)
        )

        return Response({
            'outstanding': {
                'id':          report.pk,
                'week_number': report.week_number,
                'date_from':   report.date_from.isoformat(),
                'date_to':     report.date_to.isoformat(),
                'jobs':        report.total_jobs_created,
                'total':       str(report.total_collected),
                'can_submit':  not open_days,
                'open_days':   [d.isoformat() for d in open_days],
            }
        })
