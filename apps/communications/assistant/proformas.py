"""
Octos issues proformas (7 Nov 2026, decided with Khofi).

A customer asks for a quotation "for my office" or "for the school". Octos
gathers the lines as it would for an order, then issues a proforma through
the same engine a Branch Manager uses, as its own account (issued by
Octos, so its quotes are always told apart), and sends the PDF here.

Proformas go to registered customers only (the engine's rule: converting
one needs a real record). So the customer is found by the chat's record or
the phone number; when there is none, Octos asks for the least a proforma
needs (a person's first and last name, or a business's name and a contact
person), registers them and links them to the chat.
"""
import logging
from decimal import Decimal

logger = logging.getLogger(__name__)

# The Octos account now lives in accounts (13 Nov 2026). Imported here under
# the same names so existing callers and test patches keep working.
from apps.accounts.system import OCTOS_ROLE, octos_user  # noqa: F401


def find_customer(conversation):
    """The chat's customer record, else one with this phone number, else None."""
    from apps.customers.models import CustomerProfile
    if getattr(conversation, 'customer_id', None):
        return conversation.customer
    phone = conversation.contact_phone or ''
    try:
        from apps.core.phones import lookup_forms
        forms = list(lookup_forms(phone)) or [phone]
    except Exception:
        forms = [phone]
    return CustomerProfile.objects.filter(phone__in=forms).first()


TITLES = {'mr': 'MR', 'mrs': 'MRS', 'ms': 'MS', 'miss': 'MISS', 'dr': 'DR', 'prof': 'PROF', 'rev': 'REV'}


def _register(conversation, details):
    """A customer record from the least a proforma needs, linked to the chat; None if too little."""
    from apps.customers.models import CustomerProfile
    first = (details.get('first_name') or '').strip()
    last = (details.get('last_name') or '').strip()
    company = (details.get('company_name') or '').strip()
    contact = (details.get('contact_person') or '').strip()
    if company and contact:
        # The number is the person's, the business borrows it (30 Nov 2026):
        # the chat is the person's record, the proforma the business's.
        from apps.customers.businesses import register_on_number
        bits = contact.split()
        title = TITLES.get(bits[0].rstrip('.').lower(), '') if len(bits) > 1 else ''
        if title:
            bits = bits[1:]
        person = CustomerProfile.objects.create(
            phone=conversation.contact_phone, customer_type=CustomerProfile.INDIVIDUAL, title=title,
            first_name=bits[0] if bits else '', last_name=' '.join(bits[1:]),
            notes='Registered by Octos on WhatsApp, for a proforma.')
        type(conversation).objects.filter(pk=conversation.pk).update(customer=person)
        conversation.customer = person
        business = register_on_number(person, company, details.get('address') or '', via='Octos on WhatsApp')
        _noted(conversation, person, business)
        return business
    elif first and last:
        customer = CustomerProfile.objects.create(
            phone=conversation.contact_phone, customer_type=CustomerProfile.INDIVIDUAL,
            first_name=first, last_name=last,
            notes='Registered by Octos on WhatsApp, for a proforma.')
    else:
        return None
    type(conversation).objects.filter(pk=conversation.pk).update(customer=customer)
    conversation.customer = customer
    return customer


def _raw_lines(lines):
    """Octos's lines (service codes, specifications, add-on codes) as the engine's."""
    from apps.jobs.models import Service
    raw = []
    for number, line in enumerate(lines, start=1):
        service = Service.objects.filter(code=line.get('service_code'), is_active=True).first()
        if service is None:
            raise ValueError(f"Line {number}: no active service {line.get('service_code')!r}.")
        specs = dict(line.get('specifications') or {})
        addon_ids = []
        for code in line.get('addon_codes') or []:
            addon = service.addons.filter(code=code, is_active=True).first()
            if addon is None:
                raise ValueError(f'Line {number}: {code} is not offered with {service.name}.')
            addon_ids.append(addon.pk)
        raw.append({
            'service': service.pk,
            'quantity': int(line.get('quantity') or 1),
            'pages': int(specs.pop('pages', 1) or 1),
            'is_color': bool(specs.pop('is_color', False)),
            'width_in': specs.pop('width_in', None),
            'height_in': specs.pop('height_in', None),
            'ring_size': specs.pop('ring_size', None),
            'output_mode': specs.pop('output_mode', None),
            'specifications': specs,
            'addons': addon_ids,
        })
    return raw


def _noted(conversation, person, business):
    """The team sees what Octos set up, as a note in the chat."""
    from apps.communications.models import Message
    Message.objects.create(
        conversation=conversation, direction=Message.OUTBOUND, channel=Message.SYSTEM,
        message_type=Message.NOTE, is_internal_note=True,
        body=(f'Octos set up {business.display_name} ({business.get_customer_type_display().lower()}'
              f'{", " + business.address if business.address else ""}) on {person.full_name}’s number, '
              f'with them as its rep. Check the name and address on the customer page if you like.'))


def businesses_of(person):
    """The businesses and institutions this person is linked to now, rep first."""
    if person is None or person.customer_type != 'INDIVIDUAL':
        return []
    links = list(person.memberships.filter(ended_at__isnull=True).select_related('organisation'))
    links.sort(key=lambda m: (m.role != 'REP', m.started_at))
    return [m.organisation for m in links]


def _business_named(person, name):
    """The business of theirs this name means, or None: an exact name first, then a part of it."""
    wanted = ' '.join(str(name or '').lower().split())
    theirs = businesses_of(person)
    if wanted.isdigit():          # the Quote panel sends the business's id
        return next((org for org in theirs if org.pk == int(wanted)), None)
    if not wanted:
        return theirs[0] if len(theirs) == 1 else None
    for org in theirs:
        if org.display_name.lower() == wanted or (org.company_name or '').lower() == wanted:
            return org
    near = [org for org in theirs if wanted in org.display_name.lower() or org.display_name.lower() in wanted]
    return near[0] if len(near) == 1 else None


def set_up_business(conversation, company_name, address='', kind='business', first_name='', last_name=''):
    """
    "Use my company" (Dr. Dwumfour, 30 Nov 2026): the business, registered on
    this chat's number with the customer as its rep. Needs to know who they
    are first: their record, or their first and last name to make one.
    """
    from apps.customers.businesses import CantRegister, register_on_number
    from apps.customers.models import CustomerProfile

    person = find_customer(conversation)
    if person is not None and person.customer_type != 'INDIVIDUAL':
        return {'error': f'This number belongs to {person.display_name} itself, so their documents already '
                         'go in its name.'}
    if person is None:
        first, last = (first_name or '').strip(), (last_name or '').strip()
        if not conversation.contact_phone:
            return {'error': 'Their number is hidden: ask for it and save it with use_phone_number first.'}
        if not (first and last):
            return {'needs_customer_details': True, 'ask_for': "the customer's own first and last name"}
        person = CustomerProfile.objects.create(
            phone=conversation.contact_phone, customer_type=CustomerProfile.INDIVIDUAL,
            first_name=first, last_name=last, notes='Registered by Octos on WhatsApp.')
        type(conversation).objects.filter(pk=conversation.pk).update(customer=person)
        conversation.customer = person
    known = _business_named(person, company_name)
    if known is not None and company_name:
        return {'ok': True, 'business': known.display_name, 'already': True,
                'say': f'They already have {known.display_name} on their number: carry on in its name.'}
    try:
        business = register_on_number(
            person, company_name, address,
            customer_type='INSTITUTION' if (kind or '').lower().startswith('inst') else 'BUSINESS',
            via='Octos on WhatsApp')
    except CantRegister as why:
        return {'error': str(why)}
    _noted(conversation, person, business)
    return {'ok': True, 'business': business.display_name,
            'say': (f'Tell them warmly you have set up {business.display_name} with them as its rep, on this '
                    'number, then carry on with what they wanted, in its name.')}


def send_proforma(conversation, lines, customer_details=None, sent_by=None, for_business=''):
    """
    Issue a proforma for these lines and send its PDF in this chat.
    Returns what happened, for Octos to tell the customer in its own words.

    sent_by: a person who sent it from the inbox's Quote panel (25 Nov
    2026). Still issued by the Octos account, whose prices only ever come
    from the engine (the rule PROFORMA_ROLES guards), noting who asked; the
    message in the chat is theirs.
    """
    from apps.jobs.pdf.proforma_pdf import build_proforma_pdf
    from apps.jobs.services.proforma_engine import ProformaEngine
    from apps.organization.models import Branch
    from apps.communications.services import whatsapp_outbound

    if not lines:
        return {'error': 'No lines: gather what the customer wants first.'}
    actor = octos_user()
    if actor is None:
        return {'error': "Octos isn't set up to issue proformas yet (manage.py setup_octos). Hand this to a person."}
    branch = Branch.objects.filter(is_trading=True, is_active=True).first()
    if branch is None:
        return {'error': 'No branch is trading.'}

    customer = find_customer(conversation)
    details = customer_details or {}
    if for_business and customer is not None and customer.customer_type == 'INDIVIDUAL':
        # In their business's name (30 Nov 2026), addressed to them who asked.
        business = _business_named(customer, for_business)
        if business is None:
            return {'error': f"They aren't linked to {for_business} yet. Ask for its name and address and set it "
                             'up with set_up_business first.'}
        details.setdefault('contact_person', customer.full_name)
        customer = business
    if customer is None:
        customer = _register(conversation, details)
        if customer is None:
            return {'needs_customer_details': True,
                    'ask_for': "the customer's first and last name, or for a business, its name and a contact person"}

    try:
        raw = _raw_lines(lines)
        engine = ProformaEngine(branch)
        proforma = engine.create(
            customer=customer, raw_lines=raw, actor=actor,
            contact_person=(details.get('contact_person') or '').strip(),
            contact_phone=conversation.contact_phone,
            notes=(f'Sent by {sent_by.full_name or sent_by.email} from the WhatsApp inbox.' if sent_by
                   else 'Issued by Octos on WhatsApp.'))
        proforma = engine.issue(proforma, actor=actor)
    except (ValueError, PermissionError) as refused:
        return {'error': str(refused)}

    pdf = build_proforma_pdf(proforma)
    total = f'GHS {Decimal(proforma.total):.2f}'
    valid = proforma.valid_until.strftime('%-d %B %Y') if hasattr(proforma.valid_until, 'strftime') else str(proforma.valid_until)
    caption = f'Proforma {proforma.proforma_number}: {total}, valid until {valid}.'
    try:
        whatsapp_outbound.send_text(conversation, caption, document=pdf, filename=f'{proforma.proforma_number}.pdf',
                                    sent_by=sent_by, kind='proforma' if sent_by else '')
        sent = True
    except Exception:
        logger.exception('Could not send proforma %s', proforma.proforma_number)
        sent = False

    return {
        'proforma': proforma.proforma_number,
        'issued_to': proforma.issued_to,
        'lines': [{'name': li['service_name'], 'quantity': li['quantity'],
                   'total': f"GHS {Decimal(li['total']):.2f}"} for li in proforma.line_items],
        'total': total,
        'valid_until': valid,
        'sent_here_as_pdf': sent,
    }
