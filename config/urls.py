from django.contrib import admin
from django.urls import include, path
from django.http import JsonResponse

def health_check(request):
    return JsonResponse({'status': 'ok'})


def _my_address(request):
    """
    GET /api/v1/core/my-address/  (the owner or a superuser): what the server
    sees of your address, to check TRUSTED_PROXIES (7 Dec 2026). "used" should
    be your real public address; if it is an internal one, the setting is off.
    """
    from rest_framework_simplejwt.authentication import JWTAuthentication
    from apps.core.client_ip import client_ip
    try:
        found = JWTAuthentication().authenticate(request)
    except Exception:
        found = None
    user = found[0] if found else None
    if user is None or not (user.is_superuser or getattr(user, 'is_business_owner', False)):
        return JsonResponse({'detail': 'Not found.'}, status=404)
    return JsonResponse({'used': client_ip(request), 'remote_addr': request.META.get('REMOTE_ADDR'),
                         'forwarded_for': request.META.get('HTTP_X_FORWARDED_FOR', '')})
from rest_framework_simplejwt.views import TokenRefreshView
from apps.accounts.api.views import AuditedTokenObtainPairView
from django.conf import settings
from django.conf.urls.static import static
from apps.communications.api.sandbox_views import SandboxCaseView, SandboxStartView
from config.views import (
    home_view, hr_portal_view, login_view, dashboard_view, inbox_view, jobs_view,
    cashier_view, attendant_view, belt_manager_view, onboarding_view, regional_manager_view,
    finance_portal_view, ops_portal_view, finance_ops_portal_view,
    careers_view,  careers_view,
    home_view,
)

urlpatterns = [
    # Health check
    path('api/v1/health/', health_check, name='health'),
    path('api/v1/core/my-address/', _my_address, name='my-address'),

    # Auth
    path('api/v1/auth/token/',         AuditedTokenObtainPairView.as_view(), name='token-obtain'),
    path('api/v1/auth/token/refresh/', TokenRefreshView.as_view(),           name='token-refresh'),

    # API v1
    path('api/v1/organization/',  include('apps.organization.api.urls')),
    path('api/v1/accounts/',      include('apps.accounts.api.urls')),
    path('api/v1/customers/',     include('apps.customers.api.urls')),
    path('api/v1/jobs/',          include('apps.jobs.api.urls')),
    path('api/v1/production/',    include('apps.production.api.urls')),
    path('api/v1/hr/',            include('apps.hr.api.urls')),
    path('api/v1/recruitment/',   include('apps.hr.api.urls')),
    path('api/v1/careers/',       include('apps.hr.api.careers_urls')),
    path('api/v1/communications/',include('apps.communications.api.urls')),
    # The website's "Not sure what to ask for?" (23 Nov 2026): public, no sign-in.
    path('api/v1/sandbox/', SandboxStartView.as_view(),
         name='sandbox-start'),
    path('api/v1/sandbox/<str:code>/', SandboxCaseView.as_view(),
         name='sandbox-case'),
    path('api/v1/finance/',       include('apps.finance.api.urls')),
    path('api/v1/notifications/', include('apps.notifications.api.urls')),
    path('api/v1/analytics/',     include('apps.analytics.api.urls')),
    path('api/v1/inventory/',     include('apps.inventory.api.urls')),
    path('api/v1/procurement/',   include('apps.procurement.api.urls')),
    path('api/v1/personal-notes/', include('apps.personal_notes.api.urls')),

    # The public surface. Unauthenticated by design: a stranger pricing
    # a banner has no account.
    path('api/v1/storefront/',    include('apps.storefront.urls')),
    path('api/v1/partners/',      include('apps.partners.urls')),

    # The owner's view of the whole business. Owner-only, read-only.
    path('api/v1/eye/',           include('apps.eye.api.urls')),

    # Portals
    path('',        home_view,    name='home'),
    path('careers/', careers_view, name='careers'),
    path('portal/login/',            login_view,              name='login'),
    path('portal/dashboard/',        dashboard_view,          name='dashboard'),
    path('portal/inbox/',            inbox_view,              name='inbox'),
    path('portal/jobs/',             jobs_view,               name='jobs'),
    path('portal/cashier/',          cashier_view,            name='cashier'),
    path('portal/attendant/',        attendant_view,          name='attendant'),
    path('portal/belt-manager/',     belt_manager_view,       name='belt-manager'),
    path('portal/regional-manager/', regional_manager_view,   name='regional-manager'),
    path('portal/finance/',          finance_portal_view,     name='finance-portal'),
    path('portal/ops/',              ops_portal_view,         name='ops-portal'),
    path('portal/finance-ops/',      finance_ops_portal_view, name='finance-ops-portal'),
    path('onboarding/<str:token>/', onboarding_view, name='onboarding'),

path('portal/hr/', hr_portal_view, name='hr-portal'),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

# Django's admin (7 Dec 2026): at a private address of your choosing
# (ADMIN_PATH on Railway), and nowhere at all when it is not set. At /admin/
# it was a login page anyone could try passwords on, without limit, for
# full control of the database.
if getattr(settings, 'ADMIN_PATH', ''):
    urlpatterns.insert(0, path(settings.ADMIN_PATH.strip('/') + '/', admin.site.urls))
