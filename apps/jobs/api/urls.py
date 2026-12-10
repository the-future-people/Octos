from django.urls import path

from apps.jobs.api.addon_views import AddonQuoteView
from . import views
from . import proforma_views
from . import coordinator_views
from . import operator_views
from . import file_views
from . import desk_views
from .bulk_file_views import BulkFileCountView, BulkFileQuoteView
from .pulse_views import BranchPulseView
from .today_views import AttendantTodayView
from .service_photo_views import ServicePhotoView
from .discount_views import (CostSettingsView, DiscountDecisionView, DiscountView, DiscountWaitingView,
                             ServiceCostView)
from .views import BranchPerformanceView, JobHistoryView, JobStatsView, LateJobView, ResolveHandoverView, ServiceListView, ServicePerformanceView
from apps.jobs.api import promise_views


urlpatterns = [
    # Jobs CRUD
    path('',        views.JobListView.as_view(),   name='job-list'),
    path('create/', views.JobCreateView.as_view(), name='job-create'),
    path('<int:pk>/', views.JobDetailView.as_view(), name='job-detail'),
    path('promise/', promise_views.PromiseView.as_view(), name='counter-promise'),

    # Job actions
    path('<int:pk>/transition/', views.JobTransitionView.as_view(),  name='job-transition'),
    path('<int:pk>/files/',      views.JobFileUploadView.as_view(),  name='job-file-upload'),
    path('addons/quote/', AddonQuoteView.as_view(), name='addon-quote'),
    # A folder of files at the counter: counted, then priced (10 Dec 2026).
    path('files/count/', BulkFileCountView.as_view(), name='bulk-file-count'),
    path('files/quote/', BulkFileQuoteView.as_view(), name='bulk-file-quote'),
    # Files. MEDIA_URL points here, so file.url resolves to this view
    # rather than to a path served straight off disk.
    path('files/<int:pk>/', file_views.JobFileDownloadView.as_view(), name='job-file'),

    # Coordinator
    path('coordinator/verification-queue/', coordinator_views.VerificationQueueView.as_view(), name='verification-queue'),
    path('coordinator/board/',              coordinator_views.ProductionBoardView.as_view(),   name='production-board'),
    path('coordinator/suspended/',          coordinator_views.SuspendedJobsView.as_view(),     name='suspended-jobs'),
    path('<int:pk>/verify/',                coordinator_views.VerifyJobView.as_view(),         name='job-verify'),
    path('<int:pk>/intake-check/',          coordinator_views.IntakeCheckView.as_view(),       name='job-intake-check'),
    path('<int:pk>/verify/reject/',         coordinator_views.RejectVerificationView.as_view(), name='job-verify-reject'),
    path('<int:pk>/verify/suspend/',        coordinator_views.SuspendJobView.as_view(),        name='job-verify-suspend'),
    path('<int:pk>/inspect/',               coordinator_views.ClaimInspectionView.as_view(),   name='job-inspect'),
    path('<int:pk>/inspect/release/',       coordinator_views.ReleaseInspectionView.as_view(), name='job-inspect-release'),
    path('<int:pk>/lines/<int:line_id>/specs/', coordinator_views.ChangeSpecsView.as_view(), name='job-line-specs'),
    path('coordinator/floor/',              coordinator_views.FloorView.as_view(),     name='coordinator-floor'),
    path('steps/<int:step_id>/done/',       coordinator_views.StepDoneView.as_view(),  name='step-done'),
    path('steps/<int:step_id>/move/',       coordinator_views.StepMoveView.as_view(),  name='step-move'),
    path('steps/<int:step_id>/check/',      coordinator_views.StepCheckView.as_view(), name='step-check'),

    # Operator: the machine screen
    path('operator/queue/',                   operator_views.OperatorQueueView.as_view(),  name='operator-queue'),
    path('operator/steps/<int:step_id>/start/', operator_views.OperatorStartView.as_view(), name='operator-start'),
    path('operator/steps/<int:step_id>/done/',  operator_views.OperatorDoneView.as_view(),  name='operator-done'),
    path('operator/steps/<int:step_id>/problem/', operator_views.OperatorProblemView.as_view(), name='operator-problem'),
    path('operator/unlock/',                  operator_views.OperatorUnlockView.as_view(), name='operator-unlock'),

    # Front desk: the attendant's Work tab (14 Nov 2026)
    path('desk/queue/',             desk_views.DeskQueueView.as_view(),   name='desk-queue'),
    path('desk/shelf/',             desk_views.DeskShelfView.as_view(),   name='desk-shelf'),
    path('desk/waiting-for/',       desk_views.DeskWaitingForView.as_view(), name='desk-waiting-for'),
    path('<int:pk>/desk/replace/',  desk_views.DeskReplaceView.as_view(), name='desk-replace'),
    path('<int:pk>/desk/here/',     desk_views.DeskHereView.as_view(),    name='desk-here'),
    path('<int:pk>/desk/cashier/',  desk_views.DeskCashierView.as_view(), name='desk-cashier'),
    path('<int:pk>/desk/take/',     desk_views.DeskTakeView.as_view(),    name='desk-take'),
    path('<int:pk>/desk/start/',    desk_views.DeskStartView.as_view(),   name='desk-start'),
    path('<int:pk>/desk/done/',     desk_views.DeskDoneView.as_view(),    name='desk-done'),
    path('<int:pk>/desk/problem/',  desk_views.DeskProblemView.as_view(), name='desk-problem'),
    path('<int:pk>/desk/resume/',   desk_views.DeskResumeView.as_view(),  name='desk-resume'),

    # Lifecycle axes
    path('<int:pk>/move/',   views.JobAxisMoveView.as_view(), name='job-axis-move'),
    path('<int:pk>/halt/',   views.JobHaltView.as_view(),     name='job-halt'),
    path('<int:pk>/resume/', views.JobResumeView.as_view(),   name='job-resume'),

    # Proformas
    path('proformas/',                  proforma_views.ProformaListView.as_view(),    name='proforma-list'),
    path('proformas/create/',           proforma_views.ProformaCreateView.as_view(),  name='proforma-create'),
    path('proformas/<int:pk>/',         proforma_views.ProformaDetailView.as_view(),  name='proforma-detail'),
    path('proformas/<int:pk>/issue/',   proforma_views.ProformaIssueView.as_view(),   name='proforma-issue'),
    path('proformas/<int:pk>/revise/',  proforma_views.ProformaReviseView.as_view(),  name='proforma-revise'),
    path('proformas/<int:pk>/convert/', proforma_views.ProformaConvertView.as_view(), name='proforma-convert'),
    path('proformas/<int:pk>/record-owed/', proforma_views.ProformaRecordOwedView.as_view(), name='proforma-record-owed'),
    path('proformas/<int:pk>/bill/',    proforma_views.ProformaBillView.as_view(),    name='proforma-bill'),
    path('proformas/<int:pk>/renew/',   proforma_views.ProformaRenewView.as_view(),   name='proforma-renew'),
    path('proformas/<int:pk>/pdf/',     proforma_views.ProformaPDFView.as_view(),     name='proforma-pdf'),

    # Routing
    path('<int:pk>/route/suggest/', views.JobRouteSuggestView.as_view(),  name='job-route-suggest'),
    path('<int:pk>/route/confirm/', views.JobRouteConfirmView.as_view(),  name='job-route-confirm'),

    # Cashier
    path('cashier/queue/',           views.CashierQueueView.as_view(),          name='cashier-queue'),
    path('cashier/summary/',         views.CashierSummaryView.as_view(),         name='cashier-summary'),
    path('<int:pk>/cashier/confirm/', views.CashierConfirmPaymentView.as_view(), name='cashier-confirm'),
    path('<int:pk>/bill/',           views.JobBillView.as_view(),               name='job-bill'),
    path('<int:pk>/cashier/balance/', views.CashierBalanceConfirmView.as_view(), name='cashier-balance'),
    path('cashier/balances/',        views.CashierBalancesView.as_view(),       name='cashier-balances'),
    
    # Services
    path('services/', views.ServiceListView.as_view(), name='service-list'),

    # Pricing
    path('pricing/',          views.PricingRuleListView.as_view(),   name='pricing-list'),
    path('pricing/create/',   views.PricingRuleCreateView.as_view(), name='pricing-create'),
    path('pricing/<int:pk>/', views.PricingRuleDetailView.as_view(), name='pricing-detail'),
    path('pricing/<int:pk>/', views.PricingRuleDetailView.as_view(), name='pricing-detail'),
    path('price/bulk/',       views.PriceBulkView.as_view(),       name='price-bulk'),
    path('price/calculate/',  views.PriceCalculateView.as_view(),  name='price-calculate'),
    # Drafts
    path('drafts/',              views.DraftListView.as_view(),   name='draft-list'),
    path('drafts/save/',         views.SaveDraftView.as_view(),   name='draft-save'),
    path('drafts/<int:pk>/discard/', views.DiscardDraftView.as_view(), name='draft-discard'),
    path('reports/services/', views.ServicePerformanceView.as_view(), name='service-performance'),
    path('stats/',            views.JobStatsView.as_view(),           name='job-stats'),
    path('workload/',         views.ActiveWorkloadView.as_view(),     name='job-workload'),
    path('pulse/',            BranchPulseView.as_view(),              name='job-pulse'),
    path('attendant/today/',  AttendantTodayView.as_view(),           name='attendant-today'),
    path('workload/<str:view>/', views.WorkloadListView.as_view(),    name='job-workload-list'),
    path('<int:pk>/mark-collected/', views.JobMarkCollectedView.as_view(), name='job-mark-collected'),
    path('<int:pk>/file/',           views.JobFileView.as_view(),          name='job-file'),
    path('<int:pk>/remind/',         views.JobRemindView.as_view(),        name='job-remind'),
    path('performance/',      views.BranchPerformanceView.as_view(),  name='branch-performance'),
    path('history/', views.JobHistoryView.as_view(), name='job-history'),
    path('services/',        views.ServiceListView.as_view(),   name='service-list'),
    path('services/create/', views.ServiceCreateView.as_view(), name='service-create'),
    path('services/<int:pk>/photo/', ServicePhotoView.as_view(),  name='service-photo'),
    path('services/<int:pk>/cost/',  ServiceCostView.as_view(),   name='service-cost'),
    path('costs/',                   CostSettingsView.as_view(),  name='cost-settings'),
    path('discounts/',               DiscountView.as_view(),      name='discounts'),
    path('discounts/waiting/',       DiscountWaitingView.as_view(), name='discounts-waiting'),
    path('discounts/<int:pk>/approve/', DiscountDecisionView.as_view(approve=True),  name='discount-approve'),
    path('discounts/<int:pk>/decline/', DiscountDecisionView.as_view(approve=False), name='discount-decline'),
    path('late/', views.LateJobView.as_view(), name='late-job'),
    path('intake-held/', views.IntakeHeldQueueView.as_view(), name='intake-held-queue'),
    path('<int:pk>/resolve-handover/', views.ResolveHandoverView.as_view(), name='resolve-handover'),
    path('<int:pk>/dispute-handover/', views.DisputeHandoverView.as_view(), name='dispute-handover'),
]