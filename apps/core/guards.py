"""
Who may do what, checked in one place (7 Dec 2026).

The security review found money and hiring actions any logged-in person
could take: approving a credit account, recording petty cash as approved by
themselves, setting floats, overwriting a cashier's closing count, settling
POS, deciding job applications and creating staff accounts with any role,
and opening any invoice or receipt by its number. Each now asks here.

refuse(user, roles, branch_id) gives back the Response to return, or None
to go ahead. The owner (business owner, superuser, SUPER_ADMIN) may always.
A branch the person can't see answers "not found", never "forbidden", so
record numbers can't be probed.
"""
from rest_framework import status
from rest_framework.response import Response

from apps.core.finance_scope import (BELT_ROLES, NATIONAL_ROLES, REGIONAL_ROLES, get_branch_scope,
                                     get_finance_scope, get_role_name)

FINANCE_ROLES = NATIONAL_ROLES | BELT_ROLES | REGIONAL_ROLES
HR_STAFF = {'HQ_HR_MANAGER', 'REGIONAL_HR_COORDINATOR', 'BELT_MANAGER', 'REGIONAL_MANAGER', 'SUPER_ADMIN'}
# Roles only the owner may hand out: they can do everything.
OWNER_ONLY_ROLES = {'SUPER_ADMIN'}


def is_owner(user):
    return bool(user and getattr(user, 'is_authenticated', False) and (
        user.is_superuser or getattr(user, 'is_business_owner', False) or get_role_name(user) == 'SUPER_ADMIN'))


def visible_branch_ids(user):
    """The branches this person may see, or None for all of them."""
    from apps.organization.models import Branch, Region
    if is_owner(user) or get_role_name(user) in NATIONAL_ROLES:
        return None
    ids = set(Branch.objects.filter(get_branch_scope(user)['branch_filter']).values_list('pk', flat=True))
    finance = get_finance_scope(user)
    if finance.get('is_belt') or finance.get('is_regional'):
        regions = Region.objects.filter(finance['region_filter'])
        ids |= set(Branch.objects.filter(region__in=regions).values_list('pk', flat=True))
    own = getattr(user, 'branch_id', None)
    if own:
        ids.add(own)
    return ids


def may_see_branch(user, branch_id):
    ids = visible_branch_ids(user)
    return ids is None or branch_id in ids


def refuse(user, roles=None, branch_id=None):
    """The Response refusing this person, or None when they may go ahead."""
    if is_owner(user):
        return None
    if roles is not None and get_role_name(user) not in roles:
        return Response({'detail': "You don't have permission to do that."}, status=status.HTTP_403_FORBIDDEN)
    if branch_id is not None and not may_see_branch(user, branch_id):
        return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
    return None
