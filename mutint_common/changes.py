"""When anything on this installation last changed.

One moment for the whole installation, kept in the `pages` cache (files under
`data/cache`, so every server process, every worker and every command shares it). It is what
lets something be kept and trusted: a cached page, or the knowledge that an experiment is
still what its latest release holds, is good for as long as nothing has changed since it was
made.

**One moment and not one per experiment**, because what a page shows is not confined to its
experiment: a project made private, a category renamed, an account's name. A change anywhere
makes everything kept stale, and it is made again on the next request. A site that is
mostly read pays for that rarely.

**What counts as a change** is a row of any `mutint_*` model saved or deleted, and
`rebuild_registry.request_rebuild`, which every import and every edit of mutations calls
and which covers the bulk writes that send no signal. A model that changes when somebody
merely reads -- a preference remembered, a request counted -- is left out with `ignore`.
Anything else that changes what readers see without saving a row calls `changed()`.

**A change inside a transaction is noted twice**: as it is made, and again when the
transaction commits, since a page made between the two would show the old data and look
newer than the change.

**Writes are spaced a second apart**, so an import saving ten thousand rows writes the
moment a handful of times. `unchanged_since` allows for it: something made within
`SLACK` seconds after the recorded moment is not trusted, because a change in that second
may have gone unrecorded.
"""

import logging
import time

logger = logging.getLogger(__name__)

CACHE = 'pages'
KEY = 'mutint:changed'

#: Least seconds between two writes of the moment by one process.
SPACING = 1.0
#: How long after the recorded moment a thing must have been made to be trusted.
SLACK = SPACING + 0.25

#: `app_label.ModelName` of the models whose rows change without the data changing.
_ignored = {
    'mutint_common.UserPreference',
    'mutint_common.SignInFailure',
    'mutint_common.RequestCount',
}

_written = 0.0
_registered = 0.0


def _cache():
    from django.core.cache import caches
    return caches[CACHE]


def ignore(model):
    """Leave `model` out: its rows are bookkeeping, or one reader's own."""
    _ignored.add(model._meta.label)


def note(force=False):
    """Something changed, now."""
    global _written
    now = time.time()
    if not force and now - _written < SPACING:
        return
    _written = now
    try:
        _cache().set(KEY, now, None)
    except Exception:  # noqa: BLE001 -- a cache that cannot be written must not fail a save
        logger.warning('could not record a change in the %s cache', CACHE, exc_info=True)


def last():
    """The moment of the last change. Unknown reads as now, so nothing kept is trusted."""
    try:
        moment = _cache().get(KEY)
    except Exception:  # noqa: BLE001
        logger.warning('could not read the %s cache', CACHE, exc_info=True)
        return time.time()
    if moment is None:
        moment = time.time()
        note(force=True)
    return moment


def unchanged_since(moment):
    """Whether something made at `moment` (`time.time()` when its making began) still
    holds."""
    return moment > last() + SLACK


def changed(using=None):
    """Something changed, perhaps inside a transaction: note it now, and again when the
    transaction commits."""
    global _registered
    note()
    from django.db import transaction
    try:
        if transaction.get_connection(using).in_atomic_block:
            now = time.time()
            if now - _registered >= SPACING:
                _registered = now
                transaction.on_commit(note, using=using)
    except Exception:  # noqa: BLE001
        logger.debug('could not ask to be told of the commit', exc_info=True)


def _model_changed(sender, **kwargs):
    meta = sender._meta
    if not meta.app_label.startswith('mutint_') or meta.label in _ignored:
        return
    changed(kwargs.get('using'))


def connect():
    from django.db.models.signals import m2m_changed, post_delete, post_save
    for signal in (post_save, post_delete, m2m_changed):
        signal.connect(_model_changed, dispatch_uid='mutint_common.changes')
