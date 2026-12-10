"""
Proforma engine — proforma invoices and their conversion into jobs.

"Proforma" is used throughout, in the code and in the interface, because
it is the word customers use. Institutional procurement asks for a
proforma by name; a second internal word for the same document would need
translating by whoever is covering the counter.

A proforma is a price commitment sent to a customer. Everything here
follows from that:

  - Revisions are new rows, never edits. A customer holding a printed v1
    must be able to accept v1, so v1 has to still exist as a document.
  - Pricing goes through PricingEngine. Manual amounts would be a route
    around the pricing rules, and a proforma is the worst place for that
    because the figure is promised to someone.
  - Registered customers only. Conversion needs a real profile for credit
    terms and history, and free text carries none of it.
  - Branch Manager only. Issuing, revising and converting are all price
    commitments on behalf of the branch.

Lifecycle:

    DRAFT -> ISSUED -> CONVERTED
                    -> SUPERSEDED   (revised, new version issued)
                    -> EXPIRED      (21 days, terminal)

Expiry is deliberately terminal. An expired proforma is replaced by a new one
at current prices, never revived — otherwise a stale price becomes
negotiable and the 21-day limit means nothing.

Two ways back from EXPIRED (21 Nov 2026), neither of which revives a price:

  - record_owed(): the work WAS done and delivered, it just never went
    through Octos (Mr. Dwumfour: printed, delivered, never paid, and the
    proforma quietly expired). Its price isn't an offer any more, it's what
    he was served at, so it becomes a job, done and handed over, owing its
    whole value. It then shows wherever money owed shows (owing.py).
  - renew(): the work was never done. The same lines on a fresh proforma at
    today's prices, so nobody retypes them.
"""

import logging
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

VALIDITY_DAYS = 21

# Roles permitted to issue, revise and convert. Deliberately narrow: this
# is a price commitment made on behalf of the branch.
# OCTOS (7 Nov 2026): Octos's own account. Its prices come only from the
# engine, never typed, which is what this rule guards against.
PROFORMA_ROLES = {'BRANCH_MANAGER', 'REGIONAL_MANAGER', 'BELT_MANAGER', 'SUPER_ADMIN', 'OCTOS'}


class ProformaEngine:

    def __init__(self, branch):
        self.branch = branch

    # ── Guards ───────────────────────────────────────────────────

    @staticmethod
    def _may_issue(actor):
        role = getattr(getattr(actor, 'role', None), 'name', '') or ''
        return role in PROFORMA_ROLES

    def _require_permission(self, actor, verb):
        if not self._may_issue(actor):
            raise PermissionError(
                f"{actor.full_name or actor.email} cannot {verb} a proforma."
            )

    # ── Pricing ──────────────────────────────────────────────────

    def _price_lines(self, raw_lines, held_ok=frozenset()):
        """
        Price each requested line and return the stored line_items shape
        plus the subtotal.

        Through quote_line() and price_addons(), the path every other quote
        takes (7 Nov 2026): both sides counted in sheets, banner sizes made
        into an area, a product's minimum, and add-ons. A proforma and a
        quote for the same job always agree.

        A pricing failure raises rather than defaulting to zero. Six real
        jobs were once recorded as free because a conditional service
        returned success=False and the caller wrote the zero anyway.
        """
        from apps.jobs.models import Service
        from apps.jobs.pricing_engine import quote_line
        from apps.jobs.services.availability import price_addons

        priced   = []
        subtotal = Decimal('0.00')
        self.bulk_saving = Decimal('0.00')      # what bulk prices took off, for the proforma

        for line in raw_lines:
            service  = Service.objects.get(pk=line['service'])
            quantity = int(line.get('quantity') or 1)
            pages    = int(line.get('pages') or 1)

            specs = dict(line.get('specifications') or {})

            # A file from a dropped folder (10 Dec 2026): its pages as Octos
            # counted them, and the file held for the job this becomes. A
            # revision keeps a file only the proforma already held.
            held = None
            if line.get('bulk'):
                from apps.jobs.services.bulk_files import line_from
                staged, counted = line_from(line['bulk'], service)
                pages, held = counted['pages'], staged.pk
                specs.update(counted['specifications'])
                if counted['is_color']:
                    specs['is_color'] = True
            elif line.get('held_file') and line['held_file'] in held_ok:
                held = line['held_file']

            specs['pages'] = pages
            for key in ('width_in', 'height_in', 'ring_size', 'output_mode'):
                if line.get(key) not in (None, ''):
                    specs[key] = line[key]
            if line.get('is_color'):
                specs['is_color'] = True

            result = quote_line(service, self.branch, specs, quantity)
            if not result.get('success'):
                raise ValueError(result.get('error') or f"Could not price {service.name}.")
            own = Decimal(str(result['total']))
            self.bulk_saving += Decimal(str(result.get('bulk_saving') or 0))

            addons, addons_total = [], Decimal('0.00')
            if line.get('addons'):
                extras, extras_total, problem = price_addons(service, list(line['addons']), quantity, specs)
                if problem:
                    raise ValueError(problem)
                addons = [{'service': e['service'], 'service_name': e['service_name'],
                           'quantity': e['quantity'], 'detail': e.get('detail'),
                           'unit_price': e['unit_price'], 'total': e['total']} for e in extras]
                addons_total = Decimal(str(extras_total))

            line_total = own + addons_total
            subtotal  += line_total
            name = service.name
            if addons:
                name += ' + ' + ', '.join(
                    a['service_name'] + (f" ({a['detail']})" if a.get('detail') else '') for a in addons)

            priced.append({
                'service_id'     : service.pk,
                'service_name'   : name,
                'quantity'       : quantity,
                'pages'          : pages,
                'is_color'       : bool(specs.get('is_color')),
                'output_mode'    : line.get('output_mode'),
                'ring_size'      : line.get('ring_size'),
                'specifications' : {k: (str(v) if isinstance(v, Decimal) else v)
                                    for k, v in specs.items() if k != 'pages'},
                'addons'         : addons,
                'own_total'      : str(own),
                'held_file'      : held,
                'unit_price'     : str((line_total / quantity).quantize(Decimal('0.01'))),
                'total'          : str(line_total),
            })

        return priced, subtotal

    # ── Create ───────────────────────────────────────────────────

    @transaction.atomic
    def create(self, customer, raw_lines, actor, notes='',
               contact_person='', contact_phone='', contact_email=''):
        """Create a DRAFT proforma. Nothing is committed to the customer yet."""
        from apps.jobs.models import ProformaInvoice

        self._require_permission(actor, 'create')

        if not raw_lines:
            raise ValueError('A proforma needs at least one service.')

        priced, subtotal = self._price_lines(raw_lines)

        number, sequence = ProformaInvoice.generate_proforma_number(
            self.branch.code, timezone.localdate().year,
        )

        proforma = ProformaInvoice.objects.create(
            branch          = self.branch,
            customer        = customer,
            issued_to       = customer.display_name,
            contact_person  = contact_person or '',
            contact_phone   = contact_phone or customer.contact_phone or '',
            contact_email   = contact_email or '',
            proforma_number = number,
            sequence        = sequence,
            version         = 1,
            line_items      = priced,
            subtotal        = subtotal,
            total           = subtotal,
            bulk_saving     = self.bulk_saving,
            valid_until     = timezone.localdate() + timedelta(days=VALIDITY_DAYS),
            status          = ProformaInvoice.Status.DRAFT,
            issued_by       = actor,
            notes           = notes,
        )
        from apps.jobs.services.bulk_files import hold_with
        hold_with(proforma)
        return proforma

    # ── Issue ────────────────────────────────────────────────────

    @transaction.atomic
    def issue(self, proforma, actor):
        """Send it. The clock starts here."""
        from apps.jobs.models import ProformaInvoice

        self._require_permission(actor, 'issue')

        if proforma.status != ProformaInvoice.Status.DRAFT:
            raise ValueError(
                f"{proforma.proforma_number} has already been issued."
            )

        proforma.status      = ProformaInvoice.Status.ISSUED
        proforma.issued_at   = timezone.now()
        proforma.valid_until = timezone.localdate() + timedelta(days=VALIDITY_DAYS)
        proforma.save(update_fields=[
            'status', 'issued_at', 'valid_until', 'updated_at',
        ])
        return proforma

    # ── Revise ───────────────────────────────────────────────────

    @transaction.atomic
    def revise(self, proforma, raw_lines, actor, notes=''):
        """
        Issue a new version. The customer never edits anything — they ask,
        the manager revises, and a fresh document goes out.

        This is also how partial acceptance works: a customer taking three
        of five items gets a revision containing those three, so the
        accepted document matches the job exactly.
        """
        from apps.jobs.models import ProformaInvoice

        self._require_permission(actor, 'revise')

        # A service withdrawn since issue means the branch no longer offers
        # it. Patching the document around the hole would send a customer a
        # revision that quietly dropped something they asked for, so the
        # whole proforma is refused and a fresh one is raised at current
        # prices instead.
        from apps.jobs.models import Service
        quoted_ids = {li['service_id'] for li in proforma.line_items}
        live_ids   = set(
            Service.objects
            .filter(pk__in=quoted_ids, is_active=True)
            .values_list('pk', flat=True)
        )
        withdrawn = quoted_ids - live_ids
        if withdrawn:
            names = ', '.join(
                li['service_name'] for li in proforma.line_items
                if li['service_id'] in withdrawn
            )
            raise ValueError(
                f"{proforma.proforma_number} quotes a service no longer "
                f"offered ({names}). Raise a new proforma instead."
            )

        if proforma.status not in (ProformaInvoice.Status.DRAFT,
                                ProformaInvoice.Status.ISSUED):
            raise ValueError(
                f"{proforma.proforma_number} is {proforma.get_status_display().lower()} "
                f"and cannot be revised."
            )
        if proforma.is_expired:
            raise ValueError(
                f"{proforma.proforma_number} has expired. Raise a new proforma at "
                f"current prices."
            )

        held_ok = frozenset(li.get('held_file') for li in proforma.line_items if li.get('held_file'))
        priced, subtotal = self._price_lines(raw_lines, held_ok)

        base = proforma.proforma_number.split('-v')[0]

        revision = ProformaInvoice.objects.create(
            branch          = proforma.branch,
            customer        = proforma.customer,
            issued_to       = proforma.issued_to,
            contact_person  = proforma.contact_person,
            contact_phone   = proforma.contact_phone,
            contact_email   = proforma.contact_email,
            proforma_number = f"{base}-v{proforma.version + 1}",
            sequence        = proforma.sequence,
            version         = proforma.version + 1,
            supersedes      = proforma,
            line_items      = priced,
            subtotal        = subtotal,
            total           = subtotal,
            bulk_saving     = self.bulk_saving,
            issued_at       = timezone.now(),
            valid_until     = timezone.localdate() + timedelta(days=VALIDITY_DAYS),
            status          = ProformaInvoice.Status.ISSUED,
            issued_by       = actor,
            notes           = notes or proforma.notes,
        )

        proforma.status = ProformaInvoice.Status.SUPERSEDED
        proforma.save(update_fields=['status', 'updated_at'])

        from apps.jobs.services.bulk_files import hold_with
        hold_with(revision)
        return revision

    # ── Convert ──────────────────────────────────────────────────

    @transaction.atomic
    def convert(self, proforma, actor, agreed_terms=''):
        """
        The customer accepted. Create the job and put it in front of the
        cashier.

        The job is recorded today, not on the day the proforma went out —
        materials are consumed today and revenue must not diverge from the
        sheet that carries the cost. The cashier applies the deposit or the
        credit arrangement; agreed_terms only records what was agreed.
        """
        from apps.jobs.models import Job, ProformaInvoice
        from apps.finance.sheet_engine import SheetEngine

        self._require_permission(actor, 'convert')

        if not proforma.is_convertible:
            if proforma.is_expired:
                raise ValueError(
                    f"{proforma.proforma_number} expired on {proforma.valid_until}. "
                    f"Raise a new proforma at current prices."
                )
            raise ValueError(
                f"{proforma.proforma_number} is "
                f"{proforma.get_status_display().lower()} and cannot be converted."
            )

        sheet, _ = SheetEngine(self.branch).get_or_open_today()
        if sheet is None:
            raise ValueError(
                'No open sheet today, so the job cannot be recorded. '
                'Convert once the branch has opened.'
            )

        job = self._job_from(
            proforma, actor,
            status          = Job.PENDING_PAYMENT,
            daily_sheet     = sheet,
            work_state      = 'RECEIVED',
            handover_state  = 'AWAITING_COLLECTION',
            notes           = f"Converted from {proforma.proforma_number}.",
        )

        proforma.status       = ProformaInvoice.Status.CONVERTED
        proforma.job          = job
        proforma.converted_at = timezone.now()
        proforma.converted_by = actor
        proforma.agreed_terms = agreed_terms or ''
        proforma.save(update_fields=[
            'status', 'job', 'converted_at', 'converted_by',
            'agreed_terms', 'updated_at',
        ])

        from apps.core.broadcast import broadcast_invalidation
        broadcast_invalidation(self.branch.id, [
            'paymentQueue', 'jobs', 'jobStats', 'recentJobs',
            'proformas', 'cashierSummary',
        ])

        return job

    # ── Back from expiry ─────────────────────────────────────────

    @transaction.atomic
    def record_owed(self, proforma, actor, delivered_on=None, note=''):
        """
        The work on an expired proforma was done and delivered, and never
        paid: it becomes a job at the quoted price, done and handed over,
        with its whole value owed. No receipt and no sheet: no money moved
        and it isn't today's work, so today's sales are untouched. Money
        counts only when he pays, against this job, like any balance.
        """
        from apps.jobs.models import Job, JobStatusLog, ProformaInvoice

        self._require_permission(actor, 'convert')
        if not proforma.is_expired:
            raise ValueError(
                f"{proforma.proforma_number} is {proforma.get_status_display().lower()}: "
                f"only an expired proforma is recorded this way. Convert it instead.")
        if proforma.job_id:
            raise ValueError(f"{proforma.proforma_number} already has a job ({proforma.job.job_number}).")

        now = timezone.now()
        delivered = now
        if delivered_on:
            from datetime import datetime, time
            if delivered_on > timezone.localdate():
                raise ValueError('The delivery date cannot be in the future.')
            delivered = timezone.make_aware(datetime.combine(delivered_on, time(12, 0)))
        by = actor.get_full_name() if hasattr(actor, 'get_full_name') else str(actor)
        why = (f"Work on {proforma.proforma_number} was delivered and never paid; "
               f"recorded as owed by {by} on {timezone.localdate():%d %b %Y}.")
        job = self._job_from(
            proforma, actor,
            status          = Job.COMPLETE,
            daily_sheet     = None,
            work_state      = 'DONE',
            handover_state  = 'HANDED_OVER',
            handed_over_at  = delivered,
            notes           = why + (f" {note.strip()}" if note and note.strip() else ''),
        )
        for axis, frm, to in ((JobStatusLog.Axis.WORK, 'RECEIVED', 'DONE'),
                              (JobStatusLog.Axis.HANDOVER, 'AWAITING_COLLECTION', 'HANDED_OVER')):
            JobStatusLog.objects.create(job=job, axis=axis, from_status=frm, to_status=to,
                                        actor=actor, notes=why, transitioned_at=now)

        proforma.status       = ProformaInvoice.Status.CONVERTED
        proforma.job          = job
        proforma.converted_at = now
        proforma.converted_by = actor
        proforma.agreed_terms = 'OWED'          # delivered before it was recorded: owed in full
        proforma.save(update_fields=['status', 'job', 'converted_at', 'converted_by',
                                     'agreed_terms', 'updated_at'])

        from apps.core.broadcast import broadcast_invalidation
        broadcast_invalidation(self.branch.id, ['jobs', 'jobStats', 'proformas', 'cashierBalances'])
        return job

    def bill_done(self, proforma, actor, reason=''):
        """
        "Done already: bill it" (3 Dec 2026). The customer accepted and the
        work is done and gone (Mr. Dwumfour's): the job is made done and
        handed over, then billed to pay later (finance/services/billing.py).
        Returns (job, invoice, sent, how).
        """
        from apps.finance.services import billing
        from apps.jobs.models import Job, JobStatusLog, ProformaInvoice

        self._require_permission(actor, 'bill')
        if not proforma.is_convertible:
            if proforma.is_expired:
                raise ValueError(f"{proforma.proforma_number} expired on {proforma.valid_until}: record it as owed "
                                 f"instead, or raise a new one.")
            raise ValueError(f"{proforma.proforma_number} is {proforma.get_status_display().lower()}.")
        if proforma.customer_id is None:
            raise ValueError('A proforma without a registered customer cannot be billed.')
        if not proforma.customer.contact_phone:
            raise ValueError(f'{proforma.customer.display_name} has no number to send the invoice to.')
        has_account, fits, words = billing.credit_room(proforma.customer, proforma.total)
        if has_account and not fits:
            raise ValueError(words)
        if not has_account and not ' '.join((reason or '').split()):
            raise ValueError('They have no credit account: say in a line why they are paying later.')

        with transaction.atomic():
            now = timezone.now()
            why = f"Work on {proforma.proforma_number} was done and goes out to be paid later."
            job = self._job_from(
                proforma, actor,
                status          = Job.COMPLETE,
                daily_sheet     = None,
                work_state      = 'DONE',
                handover_state  = 'HANDED_OVER',
                handed_over_at  = now,
                notes           = why,
            )
            for axis, frm, to in ((JobStatusLog.Axis.WORK, 'RECEIVED', 'DONE'),
                                  (JobStatusLog.Axis.HANDOVER, 'AWAITING_COLLECTION', 'HANDED_OVER')):
                JobStatusLog.objects.create(job=job, axis=axis, from_status=frm, to_status=to,
                                            actor=actor, notes=why, transitioned_at=now)
            proforma.status       = ProformaInvoice.Status.CONVERTED
            proforma.job          = job
            proforma.converted_at = now
            proforma.converted_by = actor
            proforma.agreed_terms = 'BILLED'       # done, and billed to pay later
            proforma.save(update_fields=['status', 'job', 'converted_at', 'converted_by',
                                         'agreed_terms', 'updated_at'])
            try:                                    # one step: no job is left behind unbilled
                billed = billing._bill(job, actor, reason, now)
            except billing.CantBill as why_not:
                raise ValueError(str(why_not))
        sent, how = billing.deliver(*billed)
        return job, billed[0], sent, how

    @transaction.atomic
    def renew(self, proforma, actor):
        """
        An expired proforma whose work was never done: the same lines on a
        fresh proforma at today's prices, issued. The old one stays expired.
        """
        if not proforma.is_expired:
            raise ValueError(f"{proforma.proforma_number} hasn't expired: revise it instead.")
        raw = []
        for li in proforma.line_items:
            line = {'service': li['service_id'], 'quantity': li['quantity'], 'pages': li.get('pages') or 1,
                    'is_color': li.get('is_color', False), 'specifications': li.get('specifications') or {}}
            for key in ('width_in', 'height_in', 'ring_size', 'output_mode'):
                if li.get(key) not in (None, ''):
                    line[key] = li[key]
            if li.get('addons'):
                line['addons'] = [{'service': a['service'], 'quantity': a['quantity']} for a in li['addons']]
            raw.append(line)
        fresh = self.create(
            customer=proforma.customer, raw_lines=raw, actor=actor,
            contact_person=proforma.contact_person, contact_phone=proforma.contact_phone,
            contact_email=proforma.contact_email,
            notes=(f"Renewed from {proforma.proforma_number} at today's prices. " + (proforma.notes or '')).strip())
        return self.issue(fresh, actor)

    def _job_from(self, proforma, actor, **fields):
        """The job a proforma's lines make, priced as quoted. `fields` sets its state."""
        from apps.jobs.models import Job, JobLineItem, Service

        names = [li['service_name'] for li in proforma.line_items]
        if len(names) == 1:
            title = names[0]
        elif len(names) <= 3:
            title = ', '.join(names)
        else:
            title = ', '.join(names[:3]) + f' +{len(names) - 3} more'

        # An all-instant proforma is instant work ordered ahead, and typing
        # it as production would put it on a work ladder it never travels.
        # Anything with a production or design line is production.
        from apps.jobs.services.job_service import derive_job_type
        line_service_ids = [li['service_id'] for li in proforma.line_items]
        job_type = derive_job_type(
            Service.objects.filter(pk__in=line_service_ids)
        )

        job = Job.objects.create(
            branch          = self.branch,
            job_type        = job_type,
            title           = title,
            customer        = proforma.customer,
            intake_by       = actor,
            intake_channel  = Job.PROFORMA,
            estimated_cost  = proforma.total,
            # The proforma's savings come with it (17 Nov 2026): the price
            # agreed is the price paid, and the receipt says what was saved.
            bulk_saving     = proforma.bulk_saving,
            discount_amount = proforma.discount_amount,
            discount_reason = proforma.discount_reason,
            discount_by     = proforma.discount_by,
            payment_state   = 'UNPAID',
            **fields,
        )

        for i, li in enumerate(proforma.line_items):
            # The line's own price, and its add-ons as finishing on it (child
            # lines, as the counter records them), with its sizes, so the
            # floor gets what was quoted (7 Nov 2026). Older proformas carry
            # no add-ons and their total is the line's own.
            own = Decimal(li.get('own_total') or li['total'])
            line = JobLineItem.objects.create(
                job            = job,
                service        = Service.objects.get(pk=li['service_id']),
                quantity       = li['quantity'],
                pages          = li['pages'],
                is_color       = li['is_color'],
                specifications = li.get('specifications') or {},
                unit_price     = (own / max(1, int(li['quantity']))).quantize(Decimal('0.01')),
                line_total     = own,
                position       = i,
            )
            for a in li.get('addons') or []:
                JobLineItem.objects.create(
                    job        = job,
                    parent     = line,
                    service    = Service.objects.get(pk=a['service']),
                    quantity   = a['quantity'],
                    pages      = 1,
                    is_color   = False,
                    unit_price = Decimal(str(a['unit_price'])),
                    line_total = Decimal(str(a['total'])),
                    position   = i,
                )
        # Files from a dropped folder, held since the proforma was made.
        from apps.jobs.services.bulk_files import attach_held
        attach_held(job, proforma, actor)
        return job

    # ── Expiry ───────────────────────────────────────────────────

    @staticmethod
    def expire_stale_proformas():
        """
        Terminal by design. Runs daily; returns the number expired.
        """
        from apps.jobs.models import ProformaInvoice

        stale = ProformaInvoice.objects.filter(
            status=ProformaInvoice.Status.ISSUED,
            valid_until__lt=timezone.localdate(),
        )
        count = stale.count()
        stale.update(status=ProformaInvoice.Status.EXPIRED)
        return count