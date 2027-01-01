"""A content security policy, reported and not enforced: the `content_policy` guard.

A content security policy tells a browser where a page's scripts, styles and frames may
come from, so that markup which should never have reached a page cannot run. MutInt's pages
were not written under one: most carry scripts and styles inline, which a useful policy
forbids.

So this guard sends the policy as **`Content-Security-Policy-Report-Only`**. A browser
blocks nothing and posts a report of each thing it would have blocked to
`/security/csp-report`. Those reports are the list of what has to change before the policy
can be enforced, and **Manage > Traffic** counts them.

- **The policy** is the guard's `policy` setting, a dict of directive to a list of sources.
  The default allows this site's own files, inline styles, and images from `data:` URLs.
- **`enforce: True`** sends it as `Content-Security-Policy` instead. Not before the reports
  are empty.
- **Only HTML answers carry it**, and one that already has a report-only policy keeps its
  own. breseq's report carries an enforced `sandbox` policy of its own, which is separate.

**Reports are lines of JSON** in `data/logs/csp-YYYY-MM-DD.log`: the page's path, the
directive and what was blocked. Anyone can post one, so a report is cut to its few useful
fields, a body over `MAX_BODY` is refused, and a day's file stops growing at `MAX_DAY_BYTES`.
The route is marked `free`: a page that breaks the policy twenty times posts twenty
reports, and they must not use up the reader's requests.
"""

import collections
import datetime
import json
import logging
import os
import time
from urllib.parse import urlsplit

from django.http import HttpResponse
from django.views.decorators.csrf import csrf_exempt

from mutint_common import guard_registry, traffic

logger = logging.getLogger(__name__)

GUARD = 'content_policy'
REPORT_PATH = '/security/csp-report'
DEFAULTS = {
    'enforce': False,
    'policy': {
        'default-src': ["'self'"],
        'script-src': ["'self'"],
        'style-src': ["'self'", "'unsafe-inline'"],
        'img-src': ["'self'", 'data:'],
        'font-src': ["'self'", 'data:'],
        'object-src': ["'none'"],
        'base-uri': ["'self'"],
        'form-action': ["'self'"],
        'frame-ancestors': ["'self'"],
    },
}
REPORT_ONLY = 'Content-Security-Policy-Report-Only'
ENFORCED = 'Content-Security-Policy'
PREFIX = 'csp-'
MAX_BODY = 16 * 1024
MAX_DAY_BYTES = 4 * 1024 * 1024
FIELD_LENGTH = 200


def config():
    return guard_registry.config(GUARD)


def header_value(policy):
    parts = ['%s %s' % (directive, ' '.join(sources)) for directive, sources in policy.items()
             if sources]
    parts.append('report-uri %s' % REPORT_PATH)
    return '; '.join(parts)


def after(request, response, chosen):
    if not response.get('Content-Type', '').lower().startswith('text/html'):
        return response
    name = ENFORCED if chosen.get('enforce') else REPORT_ONLY
    if name not in response.headers:
        response.headers[name] = header_value(chosen['policy'])
    return response


def _path_only(address):
    """A page's or a file's address without its query: a report names where, not who."""
    text = str(address or '')
    parts = urlsplit(text)
    if parts.scheme in ('http', 'https'):
        return ('%s://%s%s' % (parts.scheme, parts.netloc, parts.path))[:FIELD_LENGTH]
    return text[:FIELD_LENGTH]


def _described(report):
    """The few fields of a browser's report worth keeping, under either spelling."""
    def field(*names):
        for name in names:
            if report.get(name) not in (None, ''):
                return report[name]
        return ''

    return {
        'page': _path_only(field('document-uri', 'documentURL')),
        'directive': str(field('effective-directive', 'effectiveDirective',
                               'violated-directive'))[:FIELD_LENGTH],
        'blocked': _path_only(field('blocked-uri', 'blockedURL')),
        'source': _path_only(field('source-file', 'sourceFile')),
        'line': field('line-number', 'lineNumber'),
    }


def reports_in(body):
    """The reports in a posted body: the older `{"csp-report": {...}}` and the Reporting
    API's list of `{"type": "csp-violation", "body": {...}}`."""
    try:
        posted = json.loads(body.decode('utf-8', 'replace'))
    except ValueError:
        return []
    found = []
    if isinstance(posted, dict) and isinstance(posted.get('csp-report'), dict):
        found.append(posted['csp-report'])
    elif isinstance(posted, list):
        found += [one['body'] for one in posted
                  if isinstance(one, dict) and isinstance(one.get('body'), dict)]
    return [_described(report) for report in found[:20]]


def _path_for(day, folder=None):
    return os.path.join(folder or traffic.directory(),
                        '%s%s%s' % (PREFIX, day.isoformat(), traffic.SUFFIX))


def record(reports, now=None):
    if not reports:
        return 0
    moment = datetime.datetime.fromtimestamp(
        now if now is not None else time.time(), datetime.timezone.utc)
    path = _path_for(moment.date())
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        if os.path.getsize(path) >= MAX_DAY_BYTES:
            return 0
    except OSError:
        pass
    stamp = moment.strftime('%Y-%m-%dT%H:%M:%SZ')
    text = ''.join(json.dumps(dict(report, when=stamp), sort_keys=True) + '\n'
                   for report in reports)
    descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o640)
    try:
        os.write(descriptor, text.encode('utf-8'))
    finally:
        os.close(descriptor)
    return len(reports)


@csrf_exempt
def report(request):
    """Where browsers post what the policy would have blocked."""
    if config() is None:
        return HttpResponse(status=404)
    if request.method != 'POST':
        return HttpResponse(status=405)
    try:
        length = int(request.META.get('CONTENT_LENGTH') or 0)
    except ValueError:
        length = 0
    if length > MAX_BODY:
        return HttpResponse(status=413)
    record(reports_in(request.read(MAX_BODY)))
    return HttpResponse(status=204)


def summary(days=7, top=30, today=None, folder=None):
    """What the last `days` of reports say would be blocked, the commonest first."""
    today = today or datetime.datetime.now(datetime.timezone.utc).date()
    counts = collections.Counter()
    pages = collections.defaultdict(set)
    total = 0
    for back in range(days):
        for line in traffic.tail_lines(_path_for(today - datetime.timedelta(days=back), folder)):
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            key = (entry.get('directive') or '?', entry.get('blocked') or '?')
            counts[key] += 1
            total += 1
            if len(pages[key]) < 3:
                pages[key].add(urlsplit(entry.get('page') or '').path or '?')
    rows = [{'directive': directive, 'blocked': blocked, 'count': count,
             'pages': sorted(pages[(directive, blocked)])}
            for (directive, blocked), count in counts.most_common(top)]
    return {'days': days, 'total': total, 'rows': rows}


def connect():
    guard_registry.register_guard(GUARD, after=after, defaults=DEFAULTS,
                                  priority=guard_registry.PRIORITY_RESPONSE)
