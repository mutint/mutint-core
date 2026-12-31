"""Limiting sign-in attempts: the `login_lockout` guard.

Without it a password can be guessed at as fast as the server answers. With it:

- **`tries` failures for one account within `minutes`** (5 in 15) lock that account for
  `minutes` after the last of them;
- **`address_tries` failures from one address within `address_minutes`** (20 in 60) block
  sign-in from that address for as long, whatever name is tried.

A locked account refuses even the right password, and says how long is left. Everything
else about the site still works for everyone: this limits *signing in*, not reading.

**It acts in an authentication backend, so it covers every way in.** The sign-in page and
Django admin's own both call `authenticate()`; `LockoutBackend` is first in
`AUTHENTICATION_BACKENDS` and raises `PermissionDenied` for a locked name or address, which
is how a backend tells Django to stop asking the others. Failures are recorded from the
`user_login_failed` signal, and a second factor's wrong code is recorded by its page through
`record_failure`, so guessing codes locks the same way guessing passwords does.

**Nothing stores a lock.** `SignInFailure` rows are the only state, and "locked" is a
question asked of them: the newest `tries` failures, all inside one window, the last of them
recent. So a lock lifts by itself, unlocking is deleting rows (`unlock`, the Security page,
`./mutint unlock`), and a successful sign-in deletes that account's rows. A failure while
locked is not recorded, or anyone could hold an account locked for ever by retrying.

**The cost is stated rather than hidden**: somebody who knows an account's name can lock it
for fifteen minutes at a time by failing on purpose. That is the trade every lockout makes;
the address limit bounds how many accounts one machine can do it to, and an administrator
unlocks from the Security page.

A name is recorded as typed, lowercased, whether or not the account exists, so the lock
does not reveal which names are real.
"""

import datetime
import logging

from django.contrib.auth.backends import ModelBackend
from django.core.exceptions import PermissionDenied
from django.utils import timezone

from mutint_common import guard_registry, hosted

logger = logging.getLogger(__name__)

GUARD = 'login_lockout'
DEFAULTS = {'tries': 5, 'minutes': 15, 'address_tries': 20, 'address_minutes': 60}

#: Rows older than this serve no rule, whatever the settings: `prune` removes them.
KEEP = datetime.timedelta(days=1)

#: Set on the request by the backend when it refuses, for the sign-in page to say so.
REQUEST_ATTRIBUTE = 'mutint_lockout'


def config():
    return guard_registry.config(GUARD)


def _name(username):
    return (username or '').strip().lower()[:150]


def _until(times, tries, minutes, now):
    """When a lock made by `times` ends, or None when they make none. `times` are failure
    times, newest first."""
    if tries <= 0 or len(times) < tries:
        return None
    newest, oldest = times[0], times[tries - 1]
    window = datetime.timedelta(minutes=minutes)
    if newest - oldest > window:
        return None
    until = newest + window
    return until if until > now else None


def _times(tries, **where):
    from mutint_common.models import SignInFailure
    return list(SignInFailure.objects.filter(**where).order_by('-at')
                .values_list('at', flat=True)[:max(tries, 0)])


def locked_until(username=None, address=None, now=None):
    """When this name or this address may try again, or None when it may now. None when
    the guard is off."""
    chosen = config()
    if chosen is None:
        return None
    now = now or timezone.now()
    found = []
    name = _name(username)
    if name:
        found.append(_until(_times(chosen['tries'], username=name),
                            chosen['tries'], chosen['minutes'], now))
    if address:
        found.append(_until(_times(chosen['address_tries'], address=address),
                            chosen['address_tries'], chosen['address_minutes'], now))
    found = [until for until in found if until]
    return max(found) if found else None


def minutes_left(until, now=None):
    seconds = (until - (now or timezone.now())).total_seconds()
    return max(1, int(seconds // 60) + (1 if seconds % 60 else 0))


def record_failure(username, address, now=None):
    """Record one failed attempt. Returns when the name or address is locked until, if this
    made or left it so. Nothing is recorded while the guard is off."""
    if config() is None:
        return None
    from mutint_common.models import SignInFailure
    now = now or timezone.now()
    name = _name(username)
    SignInFailure.objects.create(username=name, address=(address or '')[:64], at=now)
    until = locked_until(name, address, now)
    if until:
        logger.warning('sign-in locked for %r from %s until %s', name, address or 'unknown',
                       until.isoformat(timespec='seconds'))
    return until


def clear(username):
    """Forget an account's failures: it signed in."""
    from mutint_common.models import SignInFailure
    SignInFailure.objects.filter(username=_name(username)).delete()


def unlock(username=None, address=None):
    """Lift a lock by hand. Returns how many rows went."""
    from mutint_common.models import SignInFailure
    rows = SignInFailure.objects.none()
    if username:
        rows = SignInFailure.objects.filter(username=_name(username))
    elif address:
        rows = SignInFailure.objects.filter(address=address)
    return rows.delete()[0]


def prune(now=None):
    from mutint_common.models import SignInFailure
    return SignInFailure.objects.filter(at__lt=(now or timezone.now()) - KEEP).delete()[0]


def locked(now=None):
    """Everything locked now, for the Security page: `[{'kind', 'name', 'until'}]`."""
    chosen = config()
    if chosen is None:
        return []
    from django.db.models import Count

    from mutint_common.models import SignInFailure
    now = now or timezone.now()
    found = []
    for kind, field, tries, minutes in (
            ('account', 'username', chosen['tries'], chosen['minutes']),
            ('address', 'address', chosen['address_tries'], chosen['address_minutes'])):
        since = now - datetime.timedelta(minutes=2 * minutes)
        candidates = (SignInFailure.objects.filter(at__gte=since).exclude(**{field: ''})
                      .values(field).annotate(n=Count('id')).filter(n__gte=tries))
        for row in candidates:
            until = _until(_times(tries, **{field: row[field]}), tries, minutes, now)
            if until:
                found.append({'kind': kind, 'name': row[field], 'until': until})
    return sorted(found, key=lambda item: (item['kind'], item['name']))


class LockoutBackend(ModelBackend):
    """Refuses a locked name or address before any password is checked. Authenticates
    nobody: it returns None, and `ModelBackend` after it does the work.

    It is a `ModelBackend` for everything else, and has to be: a session made without a
    password check -- the test client's `force_login`, the automatic sign-in -- is filed
    under the *first* backend, and one that could not load a user back would leave that
    session anonymous on its next request."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        if config() is None:
            return None
        address = hosted.client_address(request) if request is not None else ''
        until = locked_until(username, address)
        if until is None:
            return None
        if request is not None:
            setattr(request, REQUEST_ATTRIBUTE, minutes_left(until))
        raise PermissionDenied('Too many sign-in attempts.')


def on_login_failed(sender, credentials=None, request=None, **kwargs):
    """`user_login_failed`: count it, unless it failed because it was already locked."""
    if request is not None and getattr(request, REQUEST_ATTRIBUTE, None):
        return
    username = (credentials or {}).get('username')
    address = hosted.client_address(request) if request is not None else ''
    try:
        until = record_failure(username, address)
    except Exception:  # noqa: BLE001 -- a sign-in must not 500 over its own bookkeeping
        logger.exception('could not record a failed sign-in')
        return
    if until and request is not None:
        setattr(request, REQUEST_ATTRIBUTE, minutes_left(until))


def on_logged_in(sender, user=None, request=None, **kwargs):
    if config() is None or user is None:
        return
    try:
        clear(user.get_username())
    except Exception:  # noqa: BLE001
        logger.exception('could not clear failed sign-ins')


def connect():
    from django.contrib.auth.signals import user_logged_in, user_login_failed
    user_login_failed.connect(on_login_failed, dispatch_uid='mutint_common.lockout.failed')
    user_logged_in.connect(on_logged_in, dispatch_uid='mutint_common.lockout.in')
    guard_registry.register_guard(GUARD, priority=guard_registry.PRIORITY_SIGN_IN,
                                  defaults=DEFAULTS)
