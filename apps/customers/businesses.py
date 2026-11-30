"""
A business on a person's number (30 Nov 2026).

Dr. Michael Dwumfour asked for his invoice in his company's name, and the
only number he has is his own. Every customer needed a number of their own,
so the company couldn't be registered. A number is how Octos knows who is
writing, so it stays one person's: the business is registered without a
number, linked to him as its rep, and borrows his whenever it must be
reached (CustomerProfile.contact_phone). Receipts and invoices carry the
business's name and address and his number; never his name.

Who calls this: the counter's Register customer (the number typed is a
person's, and the attendant says "with him as rep"), and Octos on WhatsApp
(set_up_business, when a registered customer asks to use their company).
"""
from django.db import transaction

from apps.customers.models import CustomerEditLog, CustomerProfile, Membership

KINDS = ('BUSINESS', 'INSTITUTION')
ROLES = {'REP', 'STAFF', 'OWNER', 'MEMBER'}


class CantRegister(Exception):
    """Why a business can't go on this person's number, in words for the counter."""


def register_on_number(person, company_name, address='', *, customer_type='BUSINESS', role='REP',
                       institution_subtype='', email='', actor=None, via='the counter'):
    """
    The business, registered with no number of its own and linked to the
    person whose number it uses. Asked twice for the same name (a second
    tap, Octos asked again), the business they already rep is returned.
    """
    company_name = ' '.join((company_name or '').split())
    if person is None or person.customer_type != 'INDIVIDUAL' or not person.phone:
        raise CantRegister('A business borrows a person’s number: pick a registered person.')
    if not company_name:
        raise CantRegister('Give the business’s name.')
    if customer_type not in KINDS:
        raise CantRegister('Choose Business or Institution.')
    role = role if role in ROLES else 'REP'

    already = (Membership.objects.filter(person=person, ended_at__isnull=True,
                                         organisation__company_name__iexact=company_name)
               .select_related('organisation').first())
    if already:
        return already.organisation

    with transaction.atomic():
        business = CustomerProfile.objects.create(
            customer_type=customer_type,
            institution_subtype=institution_subtype if customer_type == 'INSTITUTION' else '',
            company_name=company_name,
            address=(address or '').strip(),
            email=(email or '').strip(),
            phone=None,
            # The contact named on the record, as the counter's form asks for
            # one: the person, as they are registered.
            title=person.title, title_other=person.title_other,
            first_name=person.first_name, last_name=person.last_name,
            preferred_branch=person.preferred_branch or getattr(actor, 'branch', None),
        )
        Membership.objects.create(person=person, organisation=business, role=role, named=True,
                                  note=f'Registered on their number by {via}.')
        what = f'{business.display_name} registered on {person.full_name}’s number, with them as its {role.lower()}'
        for customer in (business, person):
            CustomerEditLog.objects.create(customer=customer, changed_by=actor, field_name='link',
                                           old_value='', new_value=what[:500])
    return business
