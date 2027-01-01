"""Guards: the protections a hosted installation switches on, one at a time.

A guard is something that looks at every request before its view runs and may answer in the
view's place -- "you are locked out", "finish signing in first" -- or that adds to every
response on its way out. Limiting sign-in attempts, a second factor at sign-in and the rules
for crawlers are guards; rate limits will be. They are separate things an installation may
want some of and not others, so each registers itself here and a setting says which run.

An app registers from `AppConfig.ready()`, as with every other registry:

```python
from mutint_common.guard_registry import register_guard

register_guard('login_lockout', before=refuse_the_locked_out, defaults={'tries': 5})
```

- `before(request, config)` runs before the view, after the session and the user are known.
  It returns a response to answer with, or None to carry on.
- `view(request, config)` runs once the view is known and before it is called, so it can
  read `request.mutint_cost`. It may answer in the view's place too. A guard that budgets
  by cost acts here; one that needs only the visitor acts in `before`.
- `after(request, response, config)` runs on the way out and returns the response.
- `config` is the guard's settings: its registered `defaults` with the installation's own
  values laid over them.

Both are optional. A guard that acts somewhere else -- the sign-in lockout refuses from an
authentication backend, where a wrong password is known to be one -- registers neither and
asks `config(name)` there, so it is still switched and configured here like the rest.

**Which guards run is `MUTINT_GUARDS`**, a dict keyed by guard name:

| value | meaning |
|---|---|
| absent | on when the installation is hosted (`./mutint serve`), off otherwise |
| `False` | off |
| `True` | on, with the guard's defaults |
| a dict | on, with these values over the defaults |

So a desktop installation runs none, a site runs all of them, and each is one line to
change. `MUTINT_GUARDS_OFF=crawlers,two_factor` in `data/site.env` sets those to `False`
without touching a settings file. A guard that is off costs one dictionary lookup a request.

**A guard must not assume it is the only thing standing between a visitor and a view.**
It is a net under the permission checks every view makes for itself, not a replacement for
one, and a guard that raises is logged and skipped rather than taking the site down: a
protection that fails must fail open to the page it protects still checking its own access,
not closed to a site nobody can reach.

**`@costly` marks a view as expensive**, for guards that budget by cost:

```python
from mutint_common.guard_registry import costly

@costly
def compare(request): ...

@costly('download')
def archive(request): ...
```

The kinds are `costly` (a page that takes real work to build: a mutation table, a plot),
`download` (a file built or sent on request), `api` (an answer meant for a program) and
`free` (never counted: a chunk of an upload, which arrives by the hundred). Anything
unmarked is `ordinary`.

It changes nothing about the view; `cost_of(view)` reads the mark back, and the middleware
puts it on the request as `request.mutint_cost` before any guard runs. A plugin marks its own
views, so core never names them.
"""

import functools
import logging
import time

logger = logging.getLogger(__name__)

SETTING = 'MUTINT_GUARDS'

#: Run order, lowest first. Sign-in guards go first: nothing should be spent on a request
#: that is about to be refused.
PRIORITY_SIGN_IN = 10
PRIORITY_DEFAULT = 50
PRIORITY_RESPONSE = 90

#: Kinds of cost a view may declare.
COST_ORDINARY = 'ordinary'
COST_COSTLY = 'costly'
COST_DOWNLOAD = 'download'
COST_API = 'api'
COST_FREE = 'free'
COSTS = (COST_ORDINARY, COST_COSTLY, COST_DOWNLOAD, COST_API, COST_FREE)

_guards = {}


class Guard:
    def __init__(self, name, before, after, priority, defaults, view=None):
        self.name = name
        self.view = view
        self.before = before
        self.after = after
        self.priority = priority
        self.defaults = dict(defaults or {})


def register_guard(name, before=None, after=None, priority=PRIORITY_DEFAULT, defaults=None,
                   view=None):
    """Register a guard under `name`, the key an installation switches it by.

    Registering twice under one name replaces the first, so an app whose `ready()` runs
    again -- the test runner does this -- does not run its guard twice.
    """
    _guards[name] = Guard(name, before, after, priority, defaults, view=view)
    return name


def registered():
    """Every registered guard, in run order, on or off."""
    return sorted(_guards.values(), key=lambda guard: (guard.priority, guard.name))


def config(name):
    """The settings of guard `name` when it is on, else None.

    None for a name nothing registered, too: a guard that is not installed is off.
    """
    guard = _guards.get(name)
    if guard is None:
        return None
    from django.conf import settings
    chosen = (getattr(settings, SETTING, None) or {}).get(name)
    if chosen is None:
        chosen = bool(getattr(settings, 'MUTINT_HOSTED', False))
    if chosen is False:
        return None
    merged = dict(guard.defaults)
    if isinstance(chosen, dict):
        merged.update(chosen)
    return merged


def enabled(name):
    return config(name) is not None


def active():
    """`(guard, config)` for each guard that is on, in run order."""
    found = []
    for guard in registered():
        chosen = config(guard.name)
        if chosen is not None:
            found.append((guard, chosen))
    return found


def off_from_environment(environ):
    """The `MUTINT_GUARDS` a server's `MUTINT_GUARDS_OFF` asks for: each name `False`."""
    names = [name.strip() for name in environ.get('MUTINT_GUARDS_OFF', '').split(',')]
    return {name: False for name in names if name}


def costly(view=None, kind=COST_COSTLY):
    """Mark a view as costly. `@costly`, or `@costly('download')` for a file."""
    if isinstance(view, str):
        view, kind = None, view
    if kind not in COSTS:
        raise ValueError('%r is not a kind of cost: %s.' % (kind, ', '.join(COSTS)))
    if view is None:
        return functools.partial(costly, kind=kind)
    view.mutint_cost = kind
    return view


def cost_of(view):
    """What a view declared, through any decorators that kept `__wrapped__`."""
    while view is not None:
        kind = getattr(view, 'mutint_cost', None)
        if kind:
            return kind
        view = getattr(view, '__wrapped__', None)
    return COST_ORDINARY


class GuardMiddleware:
    """Runs the guards that are on. After `AuthenticationMiddleware`, which they read."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        running = active()
        request.mutint_cost = COST_ORDINARY
        #: When this request arrived: what a kept page is dated by, and a traffic line timed from.
        request.mutint_began = time.time()
        for guard, chosen in running:
            if guard.before is None:
                continue
            try:
                answer = guard.before(request, chosen)
            except Exception:  # noqa: BLE001 -- see the module docstring: fail open
                logger.exception('guard %s failed before the view', guard.name)
                continue
            if answer is not None:
                return self._finish(request, answer, running)
        return self._finish(request, self.get_response(request), running)

    def process_view(self, request, view_func, view_args, view_kwargs):
        request.mutint_cost = cost_of(view_func)
        for guard, chosen in active():
            if guard.view is None:
                continue
            try:
                answer = guard.view(request, chosen)
            except Exception:  # noqa: BLE001 -- fail open, as in __call__
                logger.exception('guard %s failed at the view', guard.name)
                continue
            if answer is not None:
                # Django runs the response middleware over this, so `_finish` still runs.
                return answer
        return None

    @staticmethod
    def _finish(request, response, running):
        for guard, chosen in running:
            if guard.after is None:
                continue
            try:
                response = guard.after(request, response, chosen) or response
            except Exception:  # noqa: BLE001
                logger.exception('guard %s failed after the view', guard.name)
        return response
