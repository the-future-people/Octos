"""
python manage.py timings [--date 2026-12-07] [--top 25]

Where the time went on a day (7 Dec 2026):
- requests: the kinds of request that cost the server most in total, with
  calls, average and slowest, and database queries per call;
- live updates: how often screens were told to reload what;
- Octos's answers: from the customer's message to the reply, split into the
  pause Octos means to take, the rest of the waiting (holds, a busy worker),
  and the work itself (reading, thinking, looking things up, sending).
"""
import statistics
from datetime import date, timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone


class Command(BaseCommand):
    help = "Where the time went on a day: requests, live updates, Octos's answers."

    def add_arguments(self, parser):
        parser.add_argument('--date', help='YYYY-MM-DD, today by default')
        parser.add_argument('--top', type=int, default=25)

    def handle(self, *args, **options):
        day = date.fromisoformat(options['date']) if options['date'] else timezone.localdate()
        self.requests(day, options['top'])
        self.octos(day)

    def requests(self, day, top):
        from apps.core.timing import read
        try:
            rows, broadcasts = read(day)
        except Exception as exc:
            self.stdout.write(f'Request timings could not be read: {exc}')
            return
        self.stdout.write(f'\n== Requests on {day:%a %d %b} (slowest in total first)')
        if not rows:
            self.stdout.write('   nothing recorded yet')
        self.stdout.write(f'   {"request":<58} {"calls":>6} {"total s":>8} {"avg ms":>7} {"max ms":>7} '
                          f'{"queries":>7} {"db ms":>6} {"slow":>5}')
        for r in rows[:top]:
            self.stdout.write(f'   {r["path"][:58]:<58} {r["calls"]:>6} {r["total_s"]:>8.1f} {r["avg_ms"]:>7} '
                              f'{r["max_ms"]:>7} {r["avg_queries"]:>7.1f} {r["avg_db_ms"]:>6} {r["slow"]:>5}')
        self.stdout.write('\n== Live updates (each one makes every open screen reload)')
        if not broadcasts:
            self.stdout.write('   none recorded yet')
        for name, n in sorted(broadcasts.items(), key=lambda kv: -kv[1])[:15]:
            self.stdout.write(f'   {name:<40} {n:>6}')

    def octos(self, day):
        from apps.communications.assistant import counter
        from apps.communications.models import AssistantRun
        start = timezone.make_aware(timezone.datetime.combine(day, timezone.datetime.min.time()))
        runs = list(AssistantRun.objects.filter(created_at__gte=start, created_at__lt=start + timedelta(days=1),
                                                decision=AssistantRun.REPLIED, trigger__isnull=False)
                    .select_related('trigger', 'conversation').order_by('created_at'))
        self.stdout.write(f"\n== Octos's answers on {day:%a %d %b}: {len(runs)} replies")
        if not runs:
            return
        rows = []
        for run in runs:
            began = run.created_at - timedelta(milliseconds=run.duration_ms)
            waited = max(0.0, (began - run.trigger.created_at).total_seconds())
            try:
                planned = float(counter.quiet_window(run.trigger, now=run.trigger.created_at))
            except Exception:
                planned = 0.0
            rows.append({'run': run, 'total': waited + run.duration_ms / 1000, 'planned': min(planned, waited),
                         'other': max(0.0, waited - planned), 'work': run.duration_ms / 1000,
                         'lookups': len(run.tool_calls or [])})

        def line(label, values):
            values = sorted(values)
            p90 = values[min(len(values) - 1, int(len(values) * 0.9))]
            self.stdout.write(f'   {label:<34} median {statistics.median(values):6.1f}s   '
                              f'90% within {p90:6.1f}s   longest {values[-1]:6.1f}s')

        line('message to reply', [r['total'] for r in rows])
        line('pause Octos means to take', [r['planned'] for r in rows])
        line('other waiting (holds, busy worker)', [r['other'] for r in rows])
        line('working (thinking, lookups, send)', [r['work'] for r in rows])
        self.stdout.write('\n   Slowest five:')
        for r in sorted(rows, key=lambda r: -r['total'])[:5]:
            run = r['run']
            self.stdout.write(
                f'   {timezone.localtime(run.trigger.created_at):%H:%M} {run.conversation.display_name or run.conversation.pk!s:<22.22} '
                f'{r["total"]:6.0f}s = pause {r["planned"]:.0f} + other {r["other"]:.0f} + work {r["work"]:.0f} '
                f'({r["lookups"]} lookups) · {run.reason[:50]}')
