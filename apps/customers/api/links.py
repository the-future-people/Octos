"""
Managing the links between people and organisations, from the portal.

GET  customers/<id>/links/        a person's organisations, or an organisation's people
POST customers/<id>/links/        { other, role, named }   link them
PATCH customers/links/<id>/       { role, named }          change a link
POST customers/links/<id>/end/                             they've left (branch manager)
POST customers/<id>/business/     { company_name, address, customer_type, role, ... }
                                  a business registered on this person's number (30 Nov 2026)

Anyone at the counter may link and change: they are there when Edward
says "I'm with Piwak". Ending a link is the branch manager's, because it
changes who a business expects to see ordering in its name. Every change
is written to both customers' edit logs.
"""

from django.db import IntegrityError, transaction
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

ORGS = ('BUSINESS', 'INSTITUTION')
ROLES = {'REP', 'STAFF', 'OWNER', 'MEMBER'}


# Who may end a link: the branch's manager, and the managers above a
# branch. Roles are read by name, as the portal shows them.
ENDS_LINKS = {'BRANCH MANAGER', 'BELT MANAGER', 'REGIONAL MANAGER'}


def _is_manager(user):
    role = str(getattr(user, 'role', '') or '').strip().upper()
    return bool(getattr(user, 'is_superuser', False) or role in ENDS_LINKS)


def _log(customer, user, what):
    from apps.customers.models import CustomerEditLog
    try:
        CustomerEditLog.objects.create(customer=customer, changed_by=user, field_name='link',
                                       old_value='', new_value=what[:500])
    except Exception:
        pass


def _row(m, side):
    other = m.organisation if side == 'person' else m.person
    return {
        'id': m.id,
        'customer': other.id,
        'name': other.company_name or other.full_name if side == 'person' else other.full_name,
        'phone': other.contact_phone,
        'type': other.customer_type,
        'role': m.role,
        'named': m.named,
        'active': m.ended_at is None,
        'started_at': m.started_at.isoformat(),
        'ended_at': m.ended_at.isoformat() if m.ended_at else None,
    }


class CustomerLinksView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        from apps.customers.models import CustomerProfile, Membership
        c = CustomerProfile.objects.filter(pk=pk).first()
        if c is None:
            return Response({'detail': 'No such customer.'}, status=status.HTTP_404_NOT_FOUND)
        side = 'organisation' if c.customer_type in ORGS else 'person'
        qs = (Membership.objects.filter(**{side: c})
              .select_related('person', 'organisation').order_by('ended_at', '-started_at'))
        return Response({'side': side, 'links': [_row(m, side) for m in qs],
                         'can_end': _is_manager(request.user)})

    def post(self, request, pk):
        from apps.customers.models import CustomerProfile, Membership
        c = CustomerProfile.objects.filter(pk=pk).first()
        other = CustomerProfile.objects.filter(pk=request.data.get('other')).first()
        if c is None or other is None:
            return Response({'detail': 'Choose who to link.'}, status=status.HTTP_400_BAD_REQUEST)
        if c.customer_type in ORGS:
            person, org = other, c
        else:
            person, org = c, other
        if person.customer_type in ORGS or org.customer_type not in ORGS:
            return Response({'detail': 'A link joins a person to a business or institution.'},
                            status=status.HTTP_400_BAD_REQUEST)
        role = str(request.data.get('role') or 'MEMBER').upper()
        if role not in ROLES:
            role = 'MEMBER'
        try:
            with transaction.atomic():
                m = Membership.objects.create(person=person, organisation=org, role=role,
                                              named=bool(request.data.get('named')))
        except IntegrityError:
            return Response({'detail': f'{person.full_name} is already linked to {org.company_name or org.full_name}.'},
                            status=status.HTTP_400_BAD_REQUEST)
        what = f'linked: {person.full_name} {m.get_role_display()} of {org.company_name or org.full_name}'
        _log(person, request.user, what)
        _log(org, request.user, what)
        side = 'organisation' if c.customer_type in ORGS else 'person'
        return Response(_row(m, side), status=status.HTTP_201_CREATED)


class LinkView(APIView):
    permission_classes = [IsAuthenticated]

    def patch(self, request, pk):
        from apps.customers.models import Membership
        m = Membership.objects.filter(pk=pk, ended_at__isnull=True).select_related('person', 'organisation').first()
        if m is None:
            return Response({'detail': 'No such link.'}, status=status.HTTP_404_NOT_FOUND)
        changes = []
        role = str(request.data.get('role') or '').upper()
        if role in ROLES and role != m.role:
            m.role = role
            changes.append(f'role {role.lower()}')
        if 'named' in request.data and bool(request.data['named']) != m.named:
            m.named = bool(request.data['named'])
            changes.append('named' if m.named else 'no longer named')
        if changes:
            m.save(update_fields=['role', 'named'])
            what = f'link changed: {m.person.full_name} at {m.organisation.company_name or m.organisation.full_name}: {", ".join(changes)}'
            _log(m.person, request.user, what)
            _log(m.organisation, request.user, what)
        return Response({'id': m.id, 'role': m.role, 'named': m.named})


class LinkEndView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        from apps.customers.models import Membership
        if not _is_manager(request.user):
            return Response({'detail': 'Ending a link is for the branch manager.'}, status=status.HTTP_403_FORBIDDEN)
        m = Membership.objects.filter(pk=pk).select_related('person', 'organisation').first()
        if m is None:
            return Response({'detail': 'No such link.'}, status=status.HTTP_404_NOT_FOUND)
        org = m.organisation
        if org.on_borrowed_number and not org.members.filter(ended_at__isnull=True).exclude(pk=m.pk).exists():
            # Its only number goes with them (30 Nov 2026).
            return Response({'detail': f'{org.display_name} uses {m.person.full_name}’s number. Add the business’s '
                                       'own number, or link someone else, before ending this link.'},
                            status=status.HTTP_400_BAD_REQUEST)
        m.end()
        what = f'link ended: {m.person.full_name} has left {m.organisation.company_name or m.organisation.full_name}'
        _log(m.person, request.user, what)
        _log(m.organisation, request.user, what)
        return Response({'id': m.id, 'ended_at': m.ended_at.isoformat()})

class BusinessOnNumberView(APIView):
    """
    POST customers/<person id>/business/: register a business or institution
    on this person's number, with them as its rep (30 Nov 2026). The counter
    offers it when the number typed for a new business is a person's.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        from apps.customers.api.serializers import CustomerSerializer
        from apps.customers.businesses import CantRegister, register_on_number
        from apps.customers.models import CustomerProfile
        person = CustomerProfile.objects.filter(pk=pk).first()
        if person is None:
            return Response({'detail': 'No such customer.'}, status=status.HTTP_404_NOT_FOUND)
        data = request.data
        try:
            business = register_on_number(
                person, data.get('company_name'), data.get('address') or '',
                customer_type=str(data.get('customer_type') or 'BUSINESS').upper(),
                role=str(data.get('role') or 'REP').upper(),
                institution_subtype=data.get('institution_subtype') or '',
                email=data.get('email') or '', actor=request.user,
                via=getattr(request.user, 'full_name', '') or 'the counter',
            )
        except CantRegister as why:
            return Response({'detail': str(why)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(CustomerSerializer(business).data, status=status.HTTP_201_CREATED)
