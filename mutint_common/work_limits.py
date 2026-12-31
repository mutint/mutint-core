"""Limits on the work one request, or many at once, may ask of the server: the
`work_limits` guard.

Request limits (`throttle.py`) bound how *often* a visitor may ask. This bounds what is
running *at once*, which is what actually takes a site down: a few dozen mutation tables
being built at the same moment hold every server thread, and nobody else gets a page.

- **`per_visitor`** costly requests may run at once for one address (2), **`per_account`**
  for a signed-in reader (4).
- **`site`** may run at once in all: half the server's threads, so the other half is always
  free for cheap pages. `serve` says how many threads there are (`MUTINT_WEB_THREADS`).
- A request past either waits up to **`wait_seconds`** (2) for a place, then is told
  **503** with `Retry-After`.
- **`statement_seconds`** (30) is the longest one database statement may run for a page
  being *read* (GET and HEAD). A query that slow is a fault or an attack, and it would
  otherwise hold its thread until the server's own timeout.

Costly means the view's `@costly` mark says `costly` or `download`. Superusers are not
limited; writes carry no statement limit, because an import's statements are legitimately
long and are made by people the site already trusts.

**A place is a PostgreSQL advisory lock**, taken on the request's own connection and
released when the response is on its way (when it has been sent, for a streamed download).
A lock and not a counter because a process that dies holding a place gives it back: the
lock goes with its connection. A counter in a table would stay wrong until somebody noticed.
Two key spaces, both the two-integer form, so they cannot meet the ledger lock in
`mutint_experiment/accessions.py`, which is the one-integer form.
"""

import logging
import os
import threading
import time
import zlib

from django.http import HttpResponse, JsonResponse

from mutint_common import guard_registry, hosted

logger = logging.getLogger(__name__)

GUARD = 'work_limits'
DEFAULTS = {'per_visitor': 2, 'per_account': 4, 'site': None, 'wait_seconds': 2,
            'statement_seconds': 30}

#: First integer of an advisory lock key: which kind of place.
SITE_SPACE = 0x4D5501
VISITOR_SPACE = 0x4D5502

POLL_SECONDS = 0.1
RETRY_AFTER_SECONDS = 5
LIMITED = (guard_registry.COST_COSTLY, guard_registry.COST_DOWNLOAD)

_held = threading.local()


def config():
    return guard_registry.config(GUARD)


def site_places(chosen):
    if chosen.get('site'):
        return int(chosen['site'])
    try:
        threads = int(os.environ.get('MUTINT_WEB_THREADS', '') or 8)
    except ValueError:
        threads = 8
    return max(2, threads // 2)


def _visitor_base(who):
    """Where a visitor's places start in their key space: the low four bits are the place."""
    return (zlib.crc32(who.encode('utf-8')) & 0x7FFFFFF0)


def _try(cursor, space, number):
    cursor.execute('SELECT pg_try_advisory_lock(%s, %s)', [space, number])
    return bool(cursor.fetchone()[0])


def _take_one(cursor, space, base, places):
    for place in range(places):
        if _try(cursor, space, base + place):
            return (space, base + place)
    return None


def take(who, per_visitor, site, wait_seconds):
    """Take a visitor's place and a site place. Returns the keys held, or None when none
    came free in time."""
    from django.db import connection
    deadline = time.monotonic() + wait_seconds
    base = _visitor_base(who)
    with connection.cursor() as cursor:
        while True:
            mine = _take_one(cursor, VISITOR_SPACE, base, min(per_visitor, 16))
            if mine is not None:
                shared = _take_one(cursor, SITE_SPACE, 0, site)
                if shared is not None:
                    return [mine, shared]
                _release(cursor, [mine])
            if time.monotonic() >= deadline:
                return None
            time.sleep(POLL_SECONDS)


def _release(cursor, keys):
    for space, number in keys:
        cursor.execute('SELECT pg_advisory_unlock(%s, %s)', [space, number])


def release(keys):
    if not keys:
        return
    from django.db import connection
    try:
        with connection.cursor() as cursor:
            _release(cursor, keys)
    except Exception:  # noqa: BLE001 -- a connection that is gone has released them itself
        logger.debug('could not release places; the connection has', exc_info=True)
    held = getattr(_held, 'keys', None)
    if held:
        _held.keys = [key for key in held if key not in keys]


def release_leftovers(**kwargs):
    """`request_finished`: give back anything this thread still holds. `after` normally has;
    this is for the request that never reached it."""
    held = getattr(_held, 'keys', None)
    if held:
        release(list(held))


def busy(request):
    sentence = 'The server is busy. Try again in a few seconds.'
    if 'json' in request.headers.get('Accept', ''):
        response = JsonResponse({'error': sentence}, status=503)
    else:
        response = HttpResponse(sentence + '\n', status=503,
                                content_type='text/plain; charset=utf-8')
    response.headers['Retry-After'] = str(RETRY_AFTER_SECONDS)
    return response


def _set_statement_limit(seconds):
    from django.db import connection
    with connection.cursor() as cursor:
        cursor.execute('SET statement_timeout = %s', [int(seconds * 1000)])


def view(request, chosen):
    user = getattr(request, 'user', None)
    signed_in = user is not None and user.is_authenticated
    if signed_in and user.is_superuser:
        return None
    if getattr(request, 'mutint_cost', None) in LIMITED:
        if signed_in:
            who, places = 'u:%d' % user.pk, chosen['per_account']
        else:
            who, places = 'a:%s' % (hosted.client_address(request) or 'unknown'), chosen['per_visitor']
        keys = take(who, places, site_places(chosen), chosen['wait_seconds'])
        if keys is None:
            logger.warning('busy: no place for a %s request from %s', request.mutint_cost, who)
            return busy(request)
        request._mutint_places = keys
        _held.keys = list(getattr(_held, 'keys', None) or []) + keys
    if chosen.get('statement_seconds') and request.method in ('GET', 'HEAD'):
        _set_statement_limit(chosen['statement_seconds'])
        request._mutint_statement_limit = True
    return None


def after(request, response, chosen):
    if getattr(request, '_mutint_statement_limit', False):
        request._mutint_statement_limit = False
        try:
            _set_statement_limit(0)
        except Exception:  # noqa: BLE001
            logger.debug('could not lift the statement limit', exc_info=True)
    keys = getattr(request, '_mutint_places', None)
    if keys:
        request._mutint_places = None
        closers = getattr(response, '_resource_closers', None)
        if getattr(response, 'streaming', False) and closers is not None:
            # A streamed download is still being built after this returns: keep the place
            # until the server has finished sending it.
            closers.append(lambda: release(keys))
        else:
            release(keys)
    return response


def connect():
    from django.core.signals import request_finished
    request_finished.connect(release_leftovers, dispatch_uid='mutint_common.work_limits')
    guard_registry.register_guard(GUARD, view=view, after=after, defaults=DEFAULTS,
                                  priority=guard_registry.PRIORITY_DEFAULT + 10)
