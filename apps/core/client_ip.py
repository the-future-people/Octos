"""
The visitor's real address (7 Dec 2026).

Railway's edge sits in front of Octos and adds the address it saw to the end
of X-Forwarded-For. Whatever the visitor put there themselves comes first, so
reading the first entry believed the visitor: rate limits on logins, codes and
order look-ups could be dodged by sending a new made-up address every time,
and audit logs recorded whatever was claimed. The trustworthy entry is the one
added by our own proxy: TRUSTED_PROXIES (settings.REST_FRAMEWORK['NUM_PROXIES'])
from the end. The same rule DRF's throttles now use.
"""
from django.conf import settings


def proxies():
    return int((getattr(settings, 'REST_FRAMEWORK', {}) or {}).get('NUM_PROXIES') or 0)


def client_ip(request):
    """The address our own proxy saw, or the direct peer's when there is no proxy."""
    if request is None:
        return None
    meta = getattr(request, 'META', {}) or {}
    remote = meta.get('REMOTE_ADDR') or None
    forwarded = meta.get('HTTP_X_FORWARDED_FOR')
    hops = proxies()
    if not forwarded or hops == 0:
        return remote
    addresses = [a.strip() for a in forwarded.split(',') if a.strip()]
    if not addresses:
        return remote
    return addresses[-min(hops, len(addresses))]
