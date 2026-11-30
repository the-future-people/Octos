# apps/customers/services.py
from django.utils import timezone
from django.db import transaction

from apps.customers.models import CustomerProfile, CustomerEditLog
from apps.customers.utils import normalise_phone
from apps.finance.models import CreditAccount


# ── Customer creation ──────────────────────────────────────────────────────────

class CustomerAlreadyExists(Exception):
    pass


class EmployeePhoneConflict(Exception):
    pass


def create_customer(*, user, data: dict) -> CustomerProfile:
    """
    Creates a new CustomerProfile.
    - Normalises phone to canonical format before any check or save.
    - Raises CustomerAlreadyExists if phone is already registered.
    - Raises EmployeePhoneConflict if phone belongs to a branch employee.
    """
    phone = normalise_phone(data.get('phone', '').strip())
    if phone:
        data['phone'] = phone

    if phone and CustomerProfile.objects.filter(phone=phone).exists():
        raise CustomerAlreadyExists(
            f'A customer with phone {phone} already exists.'
        )

    if phone:
        from apps.accounts.models import CustomUser
        if CustomUser.objects.filter(phone=phone).exists():
            raise EmployeePhoneConflict(
                f'Phone {phone} belongs to a branch employee.'
            )

    branch = data.pop('preferred_branch', None) or getattr(user, 'branch', None)

    customer = CustomerProfile.objects.create(
        preferred_branch=branch,
        **data,
    )
    return customer


# ── Customer editing ───────────────────────────────────────────────────────────

class FieldNotEditable(Exception):
    pass


EDITABLE_FIELDS = {
    'INDIVIDUAL': [
        'title', 'title_other', 'first_name', 'last_name',
        'gender', 'date_of_birth', 'phone', 'secondary_phone',
        'email', 'preferred_contact', 'address', 'notes',
    ],
    'BUSINESS': [
        'title', 'title_other', 'first_name', 'last_name',
        'gender', 'date_of_birth', 'phone', 'secondary_phone',
        'email', 'preferred_contact', 'address', 'company_name', 'notes',
    ],
    'INSTITUTION': [
        'title', 'title_other', 'first_name', 'last_name',
        'gender', 'date_of_birth', 'phone', 'secondary_phone',
        'email', 'preferred_contact', 'address',
        'company_name', 'institution_subtype', 'notes',
    ],
}
# The Branch Manager's notes on a customer (18 Nov 2026): the profile has
# always saved them here, but 'notes' was missing from every list above, so
# each save was refused and the notes were lost without a word.


def edit_customer(*, pk: int, user, data: dict) -> CustomerProfile:
    """
    Applies allowed field edits to a CustomerProfile.
    Normalises phone before duplicate check and save.
    Writes an audit log entry for every changed field.
    """
    customer = CustomerProfile.objects.get(pk=pk)
    allowed  = EDITABLE_FIELDS.get(customer.customer_type, [])
    errors   = {}
    changes  = []

    for field, new_value in data.items():
        # Normalise phone before any comparison or save
        if field == 'phone' and new_value:
            new_value = normalise_phone(str(new_value).strip())

        old_value = str(getattr(customer, field, '') or '')
        new_value = str(new_value or '').strip()

        # A field present in the payload but identical to its current
        # value is a no-op, not an edit attempt — skip it before the
        # editability check. This is what lets a form legitimately send
        # its full state (including blank fields that don't apply to
        # this customer_type) without being rejected for fields nobody
        # actually tried to change.
        if old_value == new_value:
            continue

        if field not in allowed:
            errors[field] = f'Field "{field}" is not editable.'
            continue

        if field == 'phone' and not new_value:
            # Only a business with someone's number to use may go without one (30 Nov 2026).
            if customer.customer_type == 'INDIVIDUAL' or not customer.members.filter(ended_at__isnull=True).exists():
                errors['phone'] = 'A phone number is needed.'
                continue
        if field == 'phone' and new_value:
            if CustomerProfile.objects.filter(phone=new_value).exclude(pk=pk).exists():
                errors['phone'] = 'A customer with this phone number already exists.'
                continue

        setattr(customer, field, new_value)
        changes.append(CustomerEditLog(
            customer   = customer,
            changed_by = user,
            field_name = field,
            old_value  = old_value,
            new_value  = new_value,
        ))

    if errors:
        from rest_framework.exceptions import ValidationError
        raise ValidationError(errors)

    if changes:
        with transaction.atomic():
            customer.save()
            CustomerEditLog.objects.bulk_create(changes)

    return customer


# ── Credit nomination ──────────────────────────────────────────────────────────

def nominate_credit(
    *,
    customer_pk: int,
    user,
    credit_limit,
    payment_terms: int,
    account_type: str,
    contact_person: str = '',
) -> CreditAccount:
    customer = CustomerProfile.objects.get(pk=customer_pk)

    account = CreditAccount.objects.create(
        customer      = customer,
        branch        = getattr(user, 'branch', None),
        nominated_by  = user,
        nominated_at  = timezone.now(),
        status        = CreditAccount.Status.PENDING,
        credit_limit  = credit_limit,
        payment_terms = payment_terms,
        account_type  = account_type,
        contact_person= contact_person,
    )

    try:
        from apps.notifications.services import notify
        from apps.accounts.models import CustomUser
        belt_managers = CustomUser.objects.filter(
            role__name='BELT_MANAGER',
            branch__belt=user.branch.belt if user.branch else None,
        )
        for bm in belt_managers:
            notify(
                recipient=bm,
                message=(
                    f"{user.full_name} has nominated "
                    f"{customer.display_name} for a credit account "
                    f"(limit: GHS {credit_limit}). Please review."
                ),
                category='CREDIT',
                link=f'/credit/{account.id}/',
            )
    except Exception:
        pass

    return account