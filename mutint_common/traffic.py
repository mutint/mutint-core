"""The traffic log: the `traffic_log` guard.

One line a request, in `data/logs/traffic-YYYY-MM-DD.log`, saying who asked, for what, what
it cost and how it was answered. Without it nothing tells an attack from a busy day, or
says whether the request limits are set where they should be.

A line is fields separated by single spaces, the address second so that `fail2ban` and
`awk` read it without a parser:

```
2026-12-31T18:04:05Z 203.0.113.9 200 costly 132ms GET /mutations/breseq?sample_id=4 u=- c=hit "Mozilla/5.0 ..."
```

- the moment, in UTC;
- the visitor's address (`hosted.client_address`);
- the status: 429 is a request limit's refusal, 503 a busy server's;
- the view's cost (`guard_registry`);
- how long the answer took to make;
- the method and the path, query included, cut at 300 characters;
- `u=` the account's id, or `-`;
- `c=` `hit` for a kept page, `kept` for one just made and kept, else `-`;
- the browser's or the program's name for itself, cut at 200 characters.

**It is files and not a table**: a row a request is the write this site least wants, a line
appended to a file costs nothing, and the firewall's tools read files. Each server process
appends to the day's file; a line is one write, so lines do not interleave.

**It holds visitors' addresses**, so files older than `days` (30) are deleted, by
`./mutint traffic --prune`, which `./mutint nightly` runs.

`summary()` is what **Manage > Traffic** and `./mutint traffic` show: the busiest addresses
and programs of the last hours, and who was refused. It reads at most the last
`READ_BYTES` of each file it needs.
"""

import collections
import datetime
import logging
import os
import re
import threading
import time

from mutint_common import guard_registry, hosted

logger = logging.getLogger(__name__)

GUARD = 'traffic_log'
DEFAULTS = {'days': 30}
PREFIX, SUFFIX = 'traffic-', '.log'
PATH_LENGTH, AGENT_LENGTH = 300, 200
#: The most of one day's file a summary reads, from its end.
READ_BYTES = 64 * 1024 * 1024
REFUSED = (429, 503)

_UNSAFE = re.compile(r'[\x00-\x20"\x7f]')
_LINE = re.compile(
    r'^(?P<when>\S+) (?P<address>\S+) (?P<status>\d{3}) (?P<cost>\S+) (?P<ms>\d+)ms '
    r'(?P<method>\S+) (?P<path>\S+) u=(?P<user>\S+) c=(?P<cache>\S+) "(?P<agent>.*)"$')

_lock = threading.Lock()
_open = {}


def config():
    return guard_registry.config(GUARD)


def directory():
    from django.conf import settings
    return settings.MUTINT_LOG_DIR


def path_for(day, folder=None):
    return os.path.join(folder or directory(), '%s%s%s' % (PREFIX, day.isoformat(), SUFFIX))


def _clean(text, length):
    return _UNSAFE.sub('_', str(text))[:length] or '-'


def line_for(request, response, now=None):
    now = now if now is not None else time.time()
    began = getattr(request, 'mutint_began', None) or now
    user = getattr(request, 'user', None)
    account = str(user.pk) if user is not None and user.is_authenticated else '-'
    agent = _UNSAFE.sub(' ', request.headers.get('User-Agent', ''))[:AGENT_LENGTH].strip()
    return '%s %s %d %s %dms %s %s u=%s c=%s "%s"\n' % (
        datetime.datetime.fromtimestamp(now, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        _clean(hosted.client_address(request) or 'unknown', 64),
        response.status_code,
        getattr(request, 'mutint_cost', guard_registry.COST_ORDINARY),
        max(0, int((now - began) * 1000)),
        _clean(request.method, 10),
        _clean(request.get_full_path(), PATH_LENGTH),
        account,
        getattr(request, 'mutint_cache', None) or '-',
        agent)


def write(line, now=None):
    """Append one line to today's file."""
    day = datetime.datetime.fromtimestamp(
        now if now is not None else time.time(), datetime.timezone.utc).date()
    path = path_for(day)
    with _lock:
        descriptor = _open.get(path)
        if descriptor is None:
            for old_path, old in list(_open.items()):
                os.close(old)
                del _open[old_path]
            os.makedirs(os.path.dirname(path), exist_ok=True)
            descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o640)
            _open[path] = descriptor
        os.write(descriptor, line.encode('utf-8', 'replace'))


def after(request, response, chosen):
    write(line_for(request, response))
    return response


def prune(days=None, today=None, folder=None, prefixes=(PREFIX,)):
    """Delete the day files older than `days`. Returns how many went."""
    if days is None:
        days = (config() or DEFAULTS)['days']
    folder = folder or directory()
    today = today or datetime.datetime.now(datetime.timezone.utc).date()
    removed = 0
    try:
        names = os.listdir(folder)
    except OSError:
        return 0
    for name in names:
        prefix = next((one for one in prefixes if name.startswith(one)), None)
        if prefix is None or not name.endswith(SUFFIX):
            continue
        try:
            day = datetime.date.fromisoformat(name[len(prefix):-len(SUFFIX)])
        except ValueError:
            continue
        if (today - day).days > days:
            os.remove(os.path.join(folder, name))
            removed += 1
    return removed


def tail_lines(path, most=READ_BYTES):
    """The lines of the last `most` bytes of a file; none when it is not there."""
    try:
        with open(path, 'rb') as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - most))
            if size > most:
                handle.readline()
            for raw in handle:
                yield raw.decode('utf-8', 'replace').rstrip('\n')
    except OSError:
        return


def parse(line):
    match = _LINE.match(line)
    if match is None:
        return None
    found = match.groupdict()
    try:
        found['when'] = datetime.datetime.strptime(
            found['when'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return None
    found['status'] = int(found['status'])
    found['ms'] = int(found['ms'])
    return found


def _tally():
    return {'requests': 0, 'refused': 0, 'costly': 0, 'ms': 0, 'agent': ''}


def summary(hours=24, top=20, now=None, folder=None):
    """What the last `hours` held."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    since = now - datetime.timedelta(hours=hours)
    addresses = collections.defaultdict(_tally)
    agents = collections.defaultdict(_tally)
    costs = collections.Counter()
    statuses = collections.Counter()
    total = refused = hits = errors = 0
    day = since.date()
    while day <= now.date():
        for line in tail_lines(path_for(day, folder)):
            entry = parse(line)
            if entry is None or not since <= entry['when'] <= now:
                continue
            total += 1
            is_refused = entry['status'] in REFUSED
            refused += is_refused
            hits += entry['cache'] == 'hit'
            errors += entry['status'] >= 500 and not is_refused
            costs[entry['cost']] += 1
            statuses[entry['status']] += 1
            heavy = entry['cost'] in (guard_registry.COST_COSTLY, guard_registry.COST_DOWNLOAD)
            for table, name in ((addresses, entry['address']), (agents, entry['agent'] or '(none)')):
                row = table[name]
                row['requests'] += 1
                row['refused'] += is_refused
                row['costly'] += heavy
                row['ms'] += entry['ms']
            addresses[entry['address']]['agent'] = entry['agent']
        day += datetime.timedelta(days=1)

    def ranked(table):
        rows = [dict(row, name=name, seconds=round(row['ms'] / 1000.0, 1))
                for name, row in table.items()]
        rows.sort(key=lambda row: (-row['requests'], row['name']))
        return rows[:top]

    return {
        'hours': hours, 'total': total, 'refused': refused, 'hits': hits, 'errors': errors,
        'addresses': ranked(addresses), 'agents': ranked(agents),
        'distinct_addresses': len(addresses),
        'costs': sorted(costs.items(), key=lambda item: -item[1]),
        'statuses': sorted(statuses.items()),
    }


def connect():
    guard_registry.register_guard(GUARD, after=after, defaults=DEFAULTS,
                                  priority=guard_registry.PRIORITY_RESPONSE + 5)
