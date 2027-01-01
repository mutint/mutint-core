"""`/update/` -- what this installation is made of, and moving it onto a newer version.

The page is an inventory first: one row per component, with its version and the git revision
it is at, linked to that commit on GitHub. That table is `about_registry.get_about_sections()`,
the same inventory `/about` renders as prose -- this is the same facts as something you can
act on.

**It stages; it does not update.** A running process cannot safely replace its own source and
rebuild its own virtualenv, so Install writes a request into `data/update.json` and the next
`./mutint start` applies it before Django is importable. See `mutint_common/update.py`.

**It never blocks on the network.** The page renders from the stored verdict and only the
Check button reaches the remote, which is the posture `mutint_sample/ncbi.py` established: a
page whose load time depends on a third party is one that is down whenever they are. Every
failure comes back as a sentence rather than a traceback, and "could not ask" stays
distinguishable from "nothing newer" -- a reader told they are up to date when nobody managed
to look is worse off than one shown an error.
"""

import json
import logging
import os

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from mutint_common import update
from mutint_common.context_processors import deployment_name
from mutint_update import restart
from mutint_common.about_registry import (
    component_dir, first_party_app_configs, get_about_sections, get_project_section,
)
from mutint_common.logger import user_extra
from mutint_common.management.commands.version import aggregator
from mutint_common.util import get_user_context

logger = logging.getLogger(__name__)


def _enabled():
    """Whether this deployment offers updates at all.

    ALEdb sets it False: it is a private repository whose operator updates by hand. The
    `.gitmodules` trick that keeps a plugin out of a deployment cannot be used here, because
    the account block lives in core's own `base.html` and a plugin has no seam into it -- so
    this is a deployment setting, and the decision lives in the deployment that owns it.
    """
    # The old name is still honoured, and that is not tidiness: ALEdb's whole reason for
    # setting it is that a deployment which updates by hand must not offer the button, and a
    # rename that silently re-enabled it there would be the worst kind of regression.
    if hasattr(settings, "MUTINT_UPDATE_ENABLED"):
        return settings.MUTINT_UPDATE_ENABLED
    return getattr(settings, "MUTINT_UPGRADE_ENABLED", True)


def _forbidden(request):
    return render(request, "403.html", get_user_context(request.user), status=403)


def _body(request):
    """The posted JSON object, or None. `mutintPostJson` is what the page uses, because it
    surfaces real status codes -- a 409 arrives carrying the sentence written below rather
    than as a generic failure -- and it sends a JSON body rather than form fields."""
    try:
        body = json.loads((request.body or b"{}").decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return body if isinstance(body, dict) else None


def _rows(base_dir=None):
    """One row per installed component: name, version, revision, link.

    `get_about_sections` keys by *component checkout*, so mutint-core's fifteen apps are one
    row and a plugin is one row, which is the unit somebody updating thinks in.

    **The assembled project heads them.** It has no Django app, so the inventory cannot see
    it, and it is the repository an update is *of* -- the row every other row is pinned by.
    Named by `update.repository_name`, as the list of what an update would move names it, so
    the two cannot call one checkout two things. Standalone mutint-core is its own project
    and already has its row.
    """
    rows = get_about_sections()
    if base_dir is None:
        return rows
    root = os.path.realpath(base_dir)
    for app_config in first_party_app_configs():
        if os.path.realpath(component_dir(app_config)) == root:
            return rows
    project = aggregator()
    return [get_project_section(root, update.repository_name(root),
                                project[2] if project else None)] + rows


def update_page(request):
    """The page. Renders whatever the last check stored; asks nobody anything.

    Named `update_page` rather than `update` because this module imports
    `mutint_common.update`, and a view of that name would rebind it -- every
    `update.read_state` below would then be an attribute lookup on this function. The URL
    is still called `update`.
    """
    if not request.user.is_superuser:
        return _forbidden(request)
    logger.info("update", extra=user_extra(request))

    base_dir = update_root()
    state = update.read_state(base_dir) if base_dir else {"channel": update.STABLE}

    context = get_user_context(request.user)
    context.update({
        "enabled": _enabled() and base_dir is not None,
        "components": _rows(base_dir),
        "channel": state.get("channel", update.STABLE),
        "channels": update.CHANNELS,
        "checked_at": state.get("checked_at"),
        "available": state.get("available"),
        # **Not `error`.** `base.html` renders `<h2>{{ error }}</h2>` unguarded, so a page
        # putting that name in its context gets it as a page heading -- and this one is None
        # whenever no update has failed, which printed the literal word "None" above the
        # component table. The alert this feeds is a different thing from a page-level error
        # anyway: it reports the last *update attempt*, not a problem with the request.
        "update_error": state.get("error"),
        "last_result": state.get("last_result"),
        "last_result_what": _what(state.get("last_result")),
        "requested": state.get("requested"),
        "staged_summary": _staged_summary(state),
        "blockers": update.blockers(base_dir) if base_dir else [],
        # Only where this MutInt can start itself again -- wherever `./mutint start` is what
        # is running, see `restart`. A copy started some other way (a bare `runserver`, a
        # WSGI server) gets Install alone: a Restart button there would offer to stop the
        # server and nothing else.
        "can_restart": restart.armed(),
    })
    return render(request, "update/index.html", context)


def security_page(request):
    """How this installation is protected: `./mutint security`, as a page. Superusers only,
    for the reason Update is -- it describes the machine, not anybody's data."""
    if not request.user.is_superuser:
        return _forbidden(request)
    logger.info("security", extra=user_extra(request))
    from mutint_common import security_audit
    found = security_audit.findings()
    context = get_user_context(request.user)
    context.update({
        "findings": [{"level": level, "title": title, "detail": detail}
                     for level, title, detail in found],
        "worst": security_audit.worst(found),
    })
    context.update(_sign_in_state())
    return render(request, "update/security.html", context)


def traffic_page(request):
    """Who is asking for what: the traffic log's last hours, and what the content policy
    would block. Superusers only: it lists visitors' addresses."""
    if not request.user.is_superuser:
        return _forbidden(request)
    logger.info("traffic", extra=user_extra(request))
    from mutint_common import content_policy, traffic
    try:
        hours = min(max(int(request.GET.get("hours", 24)), 1), 24 * 7)
    except ValueError:
        hours = 24
    context = get_user_context(request.user)
    context.update({
        "hours": hours,
        "hour_choices": [(1, "the last hour"), (24, "the last day"), (168, "the last week")],
        "logging": traffic.config() is not None,
        "traffic": traffic.summary(hours=hours),
        "policy_on": content_policy.config() is not None,
        "policy": content_policy.summary(),
    })
    return render(request, "update/traffic.html", context)


def _sign_in_state():
    """What the Security page can act on: who is locked out, and who has a second factor."""
    from django.contrib.auth import get_user_model

    from mutint_common import lockout, two_factor
    state = {"locked": lockout.locked(), "two_factor_accounts": None}
    if two_factor.config() is not None:
        state["two_factor_accounts"] = [
            {"username": user.get_username(), "superuser": user.is_superuser,
             "on": two_factor.enrolled(user), "required": two_factor.required_for(user)}
            for user in get_user_model().objects.filter(is_active=True).order_by("username")]
    return state


@require_POST
def security_unlock(request):
    """Lift a sign-in lock on an account or an address. Superusers."""
    if not request.user.is_superuser:
        return _forbidden(request)
    from mutint_common import lockout
    kind, name = request.POST.get("kind"), request.POST.get("name", "")
    removed = lockout.unlock(**({"address": name} if kind == "address" else {"username": name}))
    logger.info("security unlock %s %r (%d)", kind, name, removed, extra=user_extra(request))
    return redirect("security")


@require_POST
def security_two_factor_reset(request):
    """Remove an account's second factor, for somebody who lost theirs. Superusers. The
    account sets it up again at its next sign-in where the site requires it."""
    if not request.user.is_superuser:
        return _forbidden(request)
    from django.contrib.auth import get_user_model

    from mutint_common import two_factor
    user = get_user_model().objects.filter(username=request.POST.get("username", "")).first()
    if user is not None:
        two_factor.reset(user)
        logger.info("security two-factor reset %s", user.get_username(),
                    extra=user_extra(request))
    return redirect("security")


def _what(result):
    """What the last update moved to, or tried to, as `summarize` would name it -- or None.

    A release has a name somebody chose and anything else has only a commit, so a branch is
    never named: `main` says which channel was followed and nothing about what is installed.
    `now` is where the checkout ended up; a failed update has only the ref it was asked for,
    which is worth saying when it is a version and not when it is a branch.
    """
    if not result:
        return None
    now = result.get("now")
    if now:
        return ("version %s" if update.TAG_RE.match(now) else "commit %s") % now
    ref = result.get("ref") or ""
    return "version %s" % ref if update.TAG_RE.match(ref) else None


def _staged_summary(state):
    """The sentence about what is staged, in the words the check used for it.

    Install refuses a ref the last check did not offer, so what is staged is normally what
    `available` describes; where it is not -- staged from a shell, or the verdict has since
    been replaced -- the sentence says only what is known.
    """
    requested = state.get("requested")
    if not requested:
        return None
    available = state.get("available") or {}
    if available.get("ref") != requested.get("ref"):
        return "An update is staged."
    return update.summarize(available["ref"], available, available.get("kind", update.BRANCH),
                            deployment_name(), staged=True)


def update_root():
    """The installation to act on, or None when no entry script exported one."""
    return update.project_root()


@require_POST
def update_check(request):
    """Ask the remote what is available. The only thing here that touches the network."""
    if not request.user.is_superuser:
        # Re-checked rather than trusted: the gate on a write endpoint is not the gate on the
        # page that offered it.
        return JsonResponse({"error": "Not permitted."}, status=403)
    if not _enabled():
        return JsonResponse({"error": "Updates are not enabled on this deployment."},
                            status=409)
    base_dir = update_root()
    if base_dir is None:
        return JsonResponse({"error": "Cannot tell which installation this is."}, status=409)

    body = _body(request)
    if body is None:
        return JsonResponse({"error": "The body must be JSON."}, status=400)
    channel = body.get("channel") or None
    if channel is not None and channel not in update.CHANNELS:
        return JsonResponse({"error": "Unknown channel."}, status=400)

    state = update.check(base_dir, channel=channel, name=deployment_name())
    return JsonResponse({
        "channel": state.get("channel"),
        "checked_at": state.get("checked_at"),
        "available": state.get("available"),
        "error": state.get("error"),
    })


@require_POST
def update_install(request):
    """Stage a version to be applied by the next launch."""
    if not request.user.is_superuser:
        return JsonResponse({"error": "Not permitted."}, status=403)
    if not _enabled():
        return JsonResponse({"error": "Updates are not enabled on this deployment."},
                            status=409)
    base_dir = update_root()
    if base_dir is None:
        return JsonResponse({"error": "Cannot tell which installation this is."}, status=409)

    body = _body(request)
    if body is None:
        return JsonResponse({"error": "The body must be JSON."}, status=400)
    ref = (body.get("ref") or "").strip()
    if not ref:
        return JsonResponse({"error": "Nothing to install."}, status=400)

    # Whatever is staged must be something a check actually offered. Otherwise this endpoint
    # takes an arbitrary ref from a form field and hands it to `git checkout` on the next
    # launch, which is a much larger promise than the page is making.
    state = update.read_state(base_dir)
    available = state.get("available") or {}
    if ref != available.get("ref"):
        return JsonResponse(
            {"error": "That version is not the one currently on offer. Check again."},
            status=409)

    problems = update.blockers(base_dir)
    if problems:
        return JsonResponse({"error": " ".join(problems)}, status=409)

    update.request(base_dir, ref, by=request.user.get_username())
    logger.info("update_staged", extra=user_extra(request))
    return JsonResponse({"staged": ref})


@require_POST
def update_restart(request):
    """Stop MutInt and start it again, so a staged update is applied.

    The last step of an update was an instruction -- quit MutInt, start it again -- because
    the page cannot replace the code it is running on. It still cannot: what this does is the
    same quit and the same start, asked for from the page instead of remembered by a person.
    """
    if not request.user.is_superuser:
        # Re-checked rather than trusted: the gate on a write endpoint is not the gate on the
        # page that offered it.
        return JsonResponse({"error": "Not permitted."}, status=403)
    if not _enabled():
        return JsonResponse({"error": "Updates are not enabled on this deployment."},
                            status=409)
    if not restart.armed():
        return JsonResponse(
            {"error": "This copy of MutInt was not started by `./mutint start`, so it "
                      "cannot start itself again: stop it and start it again from where "
                      "it was started."},
            status=409)

    pid = restart.request_restart()
    logger.info("update_restart", extra=user_extra(request))
    # Answered before it happens, because the process writing this is one of the ones about
    # to be stopped -- `restart` waits for that reason.
    return JsonResponse({"restarting": True, "pid": pid})
