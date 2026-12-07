"""
How long things take (7 Dec 2026). Octos measured nothing: the slowness Khofi
felt in recording jobs and in WhatsApp answers could only be guessed at.

Every API request is timed with its database queries. A slow one (over
SLOW_REQUEST_MS, a second by default) is written to the log as it happens.
All of them are added up per kind of request ("/api/v1/jobs/<id>/file/"),
in memory, and handed to Redis about once a minute, a day per hash, kept a
week. Live-update announcements are counted the same way. Reading it:
`python manage.py timings` (management/commands/timings.py).

Cheap by design: one clock and one query hook per request, and a handful of
Redis writes a minute per process, never one per request.
"""
import logging
import re
import threading
import time

from django.conf import settings
from django.db import connection

logger = logging.getLogger('octos.timing')

FLUSH_EVERY = 60          # seconds between hand-overs to Redis
KEEP_DAYS = 8
_NUMBER = re.compile(r'/\d+(?=/|$)')
_UUID = re.compile(r'/[0-9a-f]{8}-[0-9a-f-]{27,}(?=/|$)', re.I)

_lock = threading.Lock()
_totals = {}               # field -> number, since the last flush
_peaks = {}                # path -> slowest ms, since the last flush
_last_flush = [time.monotonic()]


def shape(path):
    """/api/v1/jobs/5286/file/ is /api/v1/jobs/<id>/file/: one kind of request."""
    return _UUID.sub('/<uuid>', _NUMBER.sub('/<id>', path))


def slow_ms():
    return int(getattr(settings, 'SLOW_REQUEST_MS', 1000))


class _Queries:
    """Counts a request's database queries and the time they took."""

    def __init__(self):
        self.count = 0
        self.seconds = 0.0

    def __call__(self, execute, sql, params, many, context):
        started = time.perf_counter()
        try:
            return execute(sql, params, many, context)
        finally:
            self.count += 1
            self.seconds += time.perf_counter() - started


class TimingMiddleware:
    """Times every /api/ request. First in MIDDLEWARE, so it sees all of it."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not request.path.startswith('/api/'):
            return self.get_response(request)
        queries = _Queries()
        started = time.perf_counter()
        with connection.execute_wrapper(queries):
            response = self.get_response(request)
        ms = int((time.perf_counter() - started) * 1000)
        path = f'{request.method} {shape(request.path)}'
        db_ms = int(queries.seconds * 1000)
        if ms >= slow_ms():
            logger.warning('slow %s %sms, %s queries (%sms in the database), status %s',
                           path, ms, queries.count, db_ms, getattr(response, 'status_code', '?'))
        add(path, ms, queries.count, db_ms, slow=ms >= slow_ms())
        return response


def add(path, ms, queries=0, db_ms=0, slow=False):
    """One request's numbers into this process's running totals."""
    with _lock:
        for field, value in ((f'{path}|n', 1), (f'{path}|ms', ms), (f'{path}|q', queries),
                             (f'{path}|db', db_ms), (f'{path}|slow', 1 if slow else 0)):
            _totals[field] = _totals.get(field, 0) + value
        _peaks[path] = max(_peaks.get(path, 0), ms)
    _maybe_flush()


def count_broadcast(events):
    """A live-update announcement, counted by what it asked screens to reload."""
    with _lock:
        for event in events:
            name = 'conversation:<id>' if str(event).startswith('conversation:') else str(event)
            field = f'broadcast {name}|n'
            _totals[field] = _totals.get(field, 0) + 1
    _maybe_flush()


def _maybe_flush(force=False):
    if not force and time.monotonic() - _last_flush[0] < FLUSH_EVERY:
        return
    with _lock:
        totals, peaks = dict(_totals), dict(_peaks)
        _totals.clear()
        _peaks.clear()
        _last_flush[0] = time.monotonic()
    if not totals:
        return
    try:
        client = _redis()
        key, peak_key = _keys()
        pipe = client.pipeline()
        for field, value in totals.items():
            pipe.hincrby(key, field, value)
        for path, ms in peaks.items():
            pipe.hget(peak_key, path)
        results = pipe.execute()
        known = results[len(totals):]
        pipe = client.pipeline()
        for (path, ms), old in zip(peaks.items(), known):
            if old is None or int(old) < ms:
                pipe.hset(peak_key, path, ms)
        pipe.expire(key, KEEP_DAYS * 86400)
        pipe.expire(peak_key, KEEP_DAYS * 86400)
        pipe.execute()
    except Exception:
        logger.debug('Timings not saved', exc_info=True)


def _redis():
    from django.core.cache import cache
    return cache._cache.get_client(write=True)


def _keys(day=None):
    from django.utils import timezone
    day = day or timezone.localdate()
    return f'octos:timing:{day:%Y-%m-%d}', f'octos:timing-peak:{day:%Y-%m-%d}'


def read(day=None):
    """
    One day's numbers: (requests, broadcasts). requests is a list of dicts,
    slowest in total first; broadcasts maps what was announced to how often.
    """
    _maybe_flush(force=True)
    client = _redis()
    key, peak_key = _keys(day)
    raw = {k.decode() if isinstance(k, bytes) else k: int(v) for k, v in client.hgetall(key).items()}
    peaks = {k.decode() if isinstance(k, bytes) else k: int(v) for k, v in client.hgetall(peak_key).items()}
    paths, broadcasts = {}, {}
    for field, value in raw.items():
        name, _, part = field.rpartition('|')
        if name.startswith('broadcast '):
            broadcasts[name[len('broadcast '):]] = value
            continue
        paths.setdefault(name, {})[part] = value
    rows = []
    for name, p in paths.items():
        n = p.get('n', 0) or 1
        rows.append({'path': name, 'calls': p.get('n', 0), 'total_s': p.get('ms', 0) / 1000,
                     'avg_ms': p.get('ms', 0) // n, 'max_ms': peaks.get(name, 0),
                     'avg_queries': p.get('q', 0) / n, 'avg_db_ms': p.get('db', 0) // n,
                     'slow': p.get('slow', 0)})
    rows.sort(key=lambda r: r['total_s'], reverse=True)
    return rows, broadcasts
