"""Kept pages: the `page_cache` guard.

A page made for a reader who is not signed in and has chosen nothing is the same page for
every such reader, and for every crawler. This guard keeps it, in the `pages` cache (files
under `data/cache`), and answers the next such request from the kept copy without running
the view. It is the cheapest protection a site has: a kept page costs a file read.

**Who may be given a kept page, and whose page may be kept**: a GET from somebody not signed
in whose browser carries no session. A reader who has set a filter, or signed in, has a
session, and every one of their pages is made for them alone. So a kept page can only ever
hold what anyone may see.

**What is kept** is a complete 200 answer that set no cookie, started no session, did not
say `no-store`, `no-cache` or `private`, and is under `max_bytes`. Files and anything
streamed are not kept; nor is anything under the `skip` prefixes, which are the pages about
one visitor (signing in) and about the installation.

**How long**: until anything on the installation changes (`mutint_common.changes`), and at
most `seconds`, five minutes. The second is the backstop for a change nothing reported.

**A page with a form in it carries a CSRF token**, which is one visitor's. The kept copy has
a placeholder where each token was, and every answer made from it gets the token of the
visitor asking. A token is recognised by unmasking: any 64 letters and digits in the page
that unmask to this request's secret.

**Every such answer has an `ETag`** and `Cache-Control: no-cache`, so a browser or a crawler
that already has the page asks whether it changed and is told 304 with no body. Nothing
outside this server is ever allowed to serve the page without asking.

It runs in the `view` phase after `throttle`, so a kept page still counts against a
visitor's requests, and before `work_limits`, so it takes no place.
"""

import hashlib
import logging
import re
import string
import time

from django.http import HttpResponse, HttpResponseNotModified
from django.utils.cache import patch_vary_headers

from mutint_common import changes, guard_registry

logger = logging.getLogger(__name__)

GUARD = 'page_cache'
DEFAULTS = {
    'seconds': 300,
    'max_bytes': 8 * 1024 * 1024,
    'skip': ['/accounts/', '/admin/', '/security/', '/update/', '/jobs/', '/storage/'],
}

HEADER = 'X-MutInt-Cache'
PLACEHOLDER = b'\x00mutint-csrf-token\x00'

#: Headers of a kept page that are made again for each answer.
_NOT_KEPT = frozenset(('vary', 'content-length', 'etag', 'cache-control', 'set-cookie',
                       HEADER.lower()))
_UNSHARED = ('no-store', 'no-cache', 'private')
_VARY_UNDERSTOOD = frozenset(('cookie', 'accept-encoding', 'accept'))

_CHARS = string.ascii_letters + string.digits
_INDEX = {char: index for index, char in enumerate(_CHARS)}
_TOKEN = re.compile(rb'(?<![A-Za-z0-9])[A-Za-z0-9]{64}(?![A-Za-z0-9])')


def config():
    return guard_registry.config(GUARD)


def _cache():
    from django.core.cache import caches
    return caches[changes.CACHE]


def unmask(token):
    """The secret inside a masked CSRF token: Django's own arithmetic."""
    mask, cipher = token[:32], token[32:]
    return ''.join(_CHARS[(_INDEX[c] - _INDEX[m]) % len(_CHARS)] for c, m in zip(cipher, mask))


def without_tokens(body, secret):
    """`body` with a placeholder where each of this visitor's CSRF tokens was."""
    if not secret:
        return body, False
    if len(secret) == 64:
        secret = unmask(secret)
    found = [False]

    def replace(match):
        if unmask(match.group().decode('ascii')) == secret:
            found[0] = True
            return PLACEHOLDER
        return match.group()

    return _TOKEN.sub(replace, body), found[0]


def eligible(request, chosen):
    if request.method != 'GET':
        return False
    user = getattr(request, 'user', None)
    if user is None or user.is_authenticated:
        return False
    session = getattr(request, 'session', None)
    if session is None or not session.is_empty():
        return False
    if request.headers.get('Authorization') or request.headers.get('Range'):
        return False
    if getattr(request, 'mutint_cost', None) == guard_registry.COST_FREE:
        return False
    return not any(request.path_info.startswith(prefix) for prefix in chosen.get('skip') or ())


def key_of(request):
    parts = (request.get_host(), request.scheme, request.get_full_path(),
             'json' if 'json' in request.headers.get('Accept', '') else '',
             request.headers.get('X-Requested-With', ''))
    return 'page:' + hashlib.sha256('\x00'.join(parts).encode('utf-8')).hexdigest()


def _etag(body):
    return '"%s"' % hashlib.sha1(body).hexdigest()[:20]


def _matches(request, etag):
    asked = request.headers.get('If-None-Match', '')
    return any(one.strip().removeprefix('W/') == etag for one in asked.split(','))


def _finish(request, response, etag):
    response.headers['ETag'] = etag
    if not response.has_header('Cache-Control'):
        response.headers['Cache-Control'] = 'no-cache'
    patch_vary_headers(response, ['Cookie'])
    return response


def _answer(request, entry):
    etag = entry['etag']
    if _matches(request, etag):
        response = HttpResponseNotModified()
    else:
        body = entry['body']
        if entry['tokens']:
            from django.middleware.csrf import get_token
            body = body.replace(PLACEHOLDER, get_token(request).encode('ascii'))
        response = HttpResponse(body)
    for name, value in entry['headers']:
        response.headers[name] = value
    response.headers[HEADER] = 'hit'
    return _finish(request, response, etag)


def view(request, chosen):
    if not eligible(request, chosen):
        return None
    key = key_of(request)
    entry = _cache().get(key)
    if entry is not None and changes.unchanged_since(entry['began']):
        request.mutint_cache = 'hit'
        return _answer(request, entry)
    request._mutint_cache_key = key
    return None


def keepable(request, response, chosen):
    if response.status_code != 200 or getattr(response, 'streaming', False):
        return False
    if response.cookies or response.has_header('Content-Range'):
        return False
    session = getattr(request, 'session', None)
    if session is None or not session.is_empty() or session.modified:
        return False
    control = response.get('Cache-Control', '').lower()
    if any(word in control for word in _UNSHARED):
        return False
    varies = {name.strip().lower() for name in response.get('Vary', '').split(',') if name.strip()}
    if varies - _VARY_UNDERSTOOD:
        return False
    return len(response.content) <= chosen['max_bytes']


def after(request, response, chosen):
    key = getattr(request, '_mutint_cache_key', None)
    if key is None:
        return response
    request._mutint_cache_key = None
    if not keepable(request, response, chosen):
        return response
    body, tokens = without_tokens(response.content, request.META.get('CSRF_COOKIE'))
    etag = _etag(body)
    entry = {
        'began': getattr(request, 'mutint_began', None) or time.time(),
        'body': body, 'tokens': tokens, 'etag': etag,
        'headers': [(name, value) for name, value in response.headers.items()
                    if name.lower() not in _NOT_KEPT],
    }
    _cache().set(key, entry, chosen['seconds'])
    request.mutint_cache = 'kept'
    response.headers[HEADER] = 'miss'
    if _matches(request, etag):
        unchanged = HttpResponseNotModified()
        unchanged.headers[HEADER] = 'miss'
        return _finish(request, unchanged, etag)
    return _finish(request, response, etag)


def clear():
    """Throw every kept page away."""
    changes.note(force=True)


def connect():
    guard_registry.register_guard(GUARD, view=view, after=after, defaults=DEFAULTS,
                                  priority=guard_registry.PRIORITY_DEFAULT + 5)
