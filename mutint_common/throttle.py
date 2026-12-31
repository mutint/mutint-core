"""Request limits: the `throttle` guard.

Each visitor may make so many requests a minute, and for the kinds that cost the server
real work so many an hour. Past that the answer is **429 Too Many Requests** with a
`Retry-After` saying how many seconds to wait. A person reading the site never meets it; a
crawler walking every table does, quickly.

**Who a visitor is**: the account, signed in; otherwise the address
(`hosted.client_address`, which reads through the trusted proxies). Superusers are never
limited.

**What a request costs is the view's `@costly` mark** (`guard_registry`), so core limits a
plugin's pages without naming them:

| kind | anonymous | signed in |
|---|---|---|
| `ordinary` | 300 a minute | 600 a minute |
| `costly` | 30 a minute, 300 an hour | 120 a minute |
| `download` | 10 a minute, 100 an hour | 60 a minute |
| `api` | 60 a minute, 1,000 an hour | the same |
| `free` | not counted | not counted |

Static files never reach this: whitenoise or the proxy answers them first.

The ordinary limit is high on purpose. A classroom shares one address, and the genome
browser asks for an alignment in dozens of small pieces. The hourly figures are what stop a
patient crawler that stays under the minute's.

**Every number is the guard's setting**: `MUTINT_GUARDS['throttle'] = {'anonymous':
{'costly': ['60/m', '600/h']}}` changes that one kind and leaves the rest. A limit is
`N/m` or `N/h`; an empty list is no limit.

**The counters are a table** (`RequestCount`, unlogged) and not the cache: the cache is
per-process and a site runs several, so each would count for itself. One request is one
statement, an upsert that returns the new counts, a few tenths of a millisecond on the
local socket. Windows are fixed -- this minute, this hour -- so a visitor can make twice
the limit across a boundary; the hourly limit is what bounds that. Rows are removed once
their window is over, a few at a time as requests arrive, and by `./mutint nightly`.

**A refusal is logged** (`mutint_common.throttle`, WARNING), once per visitor per kind per
minute, so the log says who is being refused without a line a request.
"""

import logging
import random
import time

from django.http import HttpResponse, JsonResponse

from mutint_common import guard_registry, hosted

logger = logging.getLogger(__name__)

GUARD = 'throttle'
ANONYMOUS, SIGNED_IN = 'anonymous', 'signed_in'
DEFAULTS = {
    ANONYMOUS: {
        guard_registry.COST_ORDINARY: ['300/m'],
        guard_registry.COST_COSTLY: ['30/m', '300/h'],
        guard_registry.COST_DOWNLOAD: ['10/m', '100/h'],
        guard_registry.COST_API: ['60/m', '1000/h'],
    },
    SIGNED_IN: {
        guard_registry.COST_ORDINARY: ['600/m'],
        guard_registry.COST_COSTLY: ['120/m'],
        guard_registry.COST_DOWNLOAD: ['60/m'],
        guard_registry.COST_API: ['60/m', '1000/h'],
    },
}
WINDOWS = {'m': 60, 'h': 3600}

#: One request in this many also deletes finished windows.
PRUNE_ONE_IN = 200


def config():
    return guard_registry.config(GUARD)


def parse_limit(text):
    """`'30/m'` -> `(30, 'm', 60)`."""
    count, _, unit = str(text).strip().partition('/')
    unit = unit.strip().lower()[:1]
    if unit not in WINDOWS:
        raise ValueError('%r is not a limit: write N/m or N/h.' % (text,))
    return int(count), unit, WINDOWS[unit]


def limits_for(chosen, signed_in, cost):
    """The limits on one kind of request for one kind of visitor, the installation's own
    laid over the defaults one kind at a time."""
    who = SIGNED_IN if signed_in else ANONYMOUS
    own = (chosen.get(who) or {})
    texts = own[cost] if cost in own else DEFAULTS[who].get(cost, ())
    return [parse_limit(text) for text in texts]


def identity(request):
    user = getattr(request, 'user', None)
    if user is not None and user.is_authenticated:
        return 'u:%d' % user.pk, True
    return 'a:%s' % (hosted.client_address(request) or 'unknown'), False


def count(who, cost, limits, now=None):
    """Count one request against each limit. Returns `[(count, limit, seconds_left)]`."""
    from django.db import connection

    from mutint_common.models import RequestCount
    now = int(now if now is not None else time.time())
    rows, params = [], []
    for _, unit, seconds in limits:
        start = now - now % seconds
        rows.append('(%s, %s, %s, 1)')
        params += ['%s|%s|%s' % (who, cost, unit), start, start + seconds]
    table = connection.ops.quote_name(RequestCount._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(
            'INSERT INTO %s (key, start, expires, count) VALUES %s '
            'ON CONFLICT (key, start) DO UPDATE SET count = %s.count + 1 '
            'RETURNING key, count, expires' % (table, ', '.join(rows), table), params)
        found = {row[0]: (row[1], row[2]) for row in cursor.fetchall()}
    result = []
    for limit, unit, _ in limits:
        made, expires = found['%s|%s|%s' % (who, cost, unit)]
        result.append((made, limit, max(1, expires - now)))
    return result


def prune(now=None):
    from mutint_common.models import RequestCount
    return RequestCount.objects.filter(
        expires__lt=int(now if now is not None else time.time())).delete()[0]


def refusal(request, seconds):
    sentence = 'Too many requests. Try again in %d second%s.' % (
        seconds, '' if seconds == 1 else 's')
    if 'json' in request.headers.get('Accept', '') or request.mutint_cost == guard_registry.COST_API:
        response = JsonResponse({'error': sentence}, status=429)
    else:
        response = HttpResponse(sentence + '\n', status=429,
                                content_type='text/plain; charset=utf-8')
    response.headers['Retry-After'] = str(seconds)
    return response


def view(request, chosen):
    cost = getattr(request, 'mutint_cost', guard_registry.COST_ORDINARY)
    if cost == guard_registry.COST_FREE:
        return None
    user = getattr(request, 'user', None)
    if user is not None and user.is_authenticated and user.is_superuser:
        return None
    who, signed_in = identity(request)
    limits = limits_for(chosen, signed_in, cost)
    if not limits:
        return None
    counted = count(who, cost, limits)
    if random.randrange(PRUNE_ONE_IN) == 0:
        prune()
    over = [(made, limit, left) for made, limit, left in counted if made > limit]
    if not over:
        return None
    wait = max(left for _, _, left in over)
    if any(made == limit + 1 for made, limit, _ in over):
        logger.warning('refusing %s: over the limit for %s requests (%s)', who, cost,
                       ', '.join('%d of %d' % (made, limit) for made, limit, _ in over))
    return refusal(request, wait)


def connect():
    guard_registry.register_guard(GUARD, view=view, defaults=DEFAULTS)
