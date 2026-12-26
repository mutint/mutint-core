"""The Callers page: whose results each sample holds, and where they are deleted or switched.

Samples down, callers across. A cell lists that caller's call sets on that sample -- one, unless
somebody kept two runs -- each with its number of calls, its version and the file it came from.
Mutations added by hand have a column too, counted only: they are nobody's results, and the
Curate page is where they are deleted.

**Counts** in a caller's heading is whether every page counts it (`caller_policy`): nothing is
deleted by unticking it, and ticking it again brings it all back.

The other two writes are `mutint_sample.call_sets`'. Deleting asks first, with the counts the same
endpoint gives for `preview`, because it is not in the edit history and so cannot be undone
there. It takes the import lock: an import decides what it replaces before it writes.
"""

import logging
from collections import Counter

from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_POST

from mutint_common.logger import user_extra
from mutint_common.util import get_user_context
from mutint_experiment import caller_policy
from mutint_experiment.models import Experiment
from mutint_experiment.permissions import (
    can_edit_experiment, can_edit_project, experiment_lock_refusal,
)
from mutint_import import import_lock
from mutint_sample import call_sets, callers
from mutint_sample.models import CallSet, MutationCall
from mutint_sample.util import get_ordered_sample_queryset

logger = logging.getLogger(__name__)


def caller_table(experiment):
    """`(columns, rows)`: a column per caller, a row per sample, a cell per pair."""
    samples = list(get_ordered_sample_queryset(experiment.id, include_ancestor=True))
    ids = [sample.id for sample in samples]
    counts = Counter()
    for sample_id, source in (MutationCall.objects.filter(sample_id__in=ids).order_by()
                              .values_list("sample_id", "source").iterator(chunk_size=5000)):
        counts[sample_id, source] += 1

    by_cell, names, keys, claimed = {}, {}, set(), set()
    for call_set in CallSet.objects.filter(sample_id__in=ids).order_by("-is_primary", "pk"):
        by_cell.setdefault((call_set.sample_id, call_set.caller), []).append(call_set)
        names.setdefault(call_set.caller, set()).add(call_set.sample_id)
        keys.add(call_set.caller)
        claimed.add((call_set.sample_id, call_set.name))
    by_hand = Counter()
    for (sample_id, source), n in counts.items():
        if (sample_id, source) not in claimed:
            by_hand[sample_id] += n

    order = sorted(keys, key=lambda key: (callers.rank(key), key))
    columns = [{"caller": key, "label": callers.label(key), "samples": len(names[key])}
               for key in order]
    rows = []
    for sample in samples:
        cells = []
        for key in order:
            sets = by_cell.get((sample.id, key), [])
            cells.append([{"set": one, "calls": counts[sample.id, one.name],
                           "several": len(sets) > 1} for one in sets])
        rows.append({"sample": sample, "cells": cells, "by_hand": by_hand[sample.id]})
    return columns, rows, sum(by_hand.values())


def experiment_callers(request, pk):
    """The page, for editors: everything on it is about changing what the experiment holds."""
    experiment = get_object_or_404(Experiment, pk=pk)
    context = get_user_context(request.user)
    if not can_edit_project(request.user, experiment.project):
        return render(request, "403.html", context, status=403)
    columns, rows, by_hand = caller_table(experiment)
    left_out = caller_policy.not_counted(experiment)
    for column in columns:
        column["counts"] = column["caller"] not in left_out
    policy = experiment.caller_policy or {}
    context.update(experiment.experiment_context())
    context.update({
        "experiment": experiment,
        "columns": columns,
        "rows": rows,
        "by_hand": by_hand,
        "by_hand_counts": callers.MANUAL not in left_out,
        # With one source of mutations there is nothing to choose between -- unless it was
        # unticked while there was another, when it has to be possible to tick it again.
        "choosing": len(columns) + bool(by_hand) > 1 or bool(left_out),
        "not_counted": caller_policy.sentence(left_out),
        "not_counted_by": policy.get("set_by"),
        "not_counted_at": parse_datetime(policy["set_at"]) if policy.get("set_at") else None,
        "no_results": caller_policy.preview(experiment, left_out)["no_results"] if left_out else [],
        "can_edit": can_edit_experiment(request.user, experiment),
        "lock_refusal": experiment_lock_refusal(experiment),
        "title": "%s callers" % experiment.name,
        "template_header": "Callers",
    })
    return render(request, "experiment/callers.html", context)


def _refusal(request, experiment):
    if can_edit_experiment(request.user, experiment):
        return None
    return JsonResponse(
        {"error": (experiment_lock_refusal(experiment)
                   or "You do not have permission to change this experiment.")}, status=403)


@require_POST
def experiment_callers_delete(request, pk):
    """Delete call sets: `call_set_id` for one, or `caller` for all of that caller's.

    With `preview` it writes nothing and answers the counts: `{samples, calls, mutations,
    edited}`. 404 for one this experiment does not have, 409 while an import is running.
    """
    experiment = get_object_or_404(Experiment, pk=pk)
    refusal = _refusal(request, experiment)
    if refusal is not None:
        return refusal

    chosen = call_sets.select(experiment, caller=request.POST.get("caller") or None)
    raw = request.POST.get("call_set_id")
    if raw:
        chosen = chosen.filter(pk=raw) if raw.isdigit() else chosen.none()
    elif not request.POST.get("caller"):
        return JsonResponse({"error": "Say which results to delete."}, status=400)
    chosen = list(chosen)
    if not chosen:
        return JsonResponse({"error": "This experiment has no such results."}, status=404)
    if request.POST.get("preview"):
        return JsonResponse(call_sets.deletion_counts(experiment, chosen))

    from mutint_curate.history import rebuild_after_edit
    try:
        with import_lock.hold(holder="deleting calls"):
            counts = call_sets.delete(experiment, chosen)
    except import_lock.ImportInProgress as error:
        return JsonResponse({"error": str(error)}, status=409)
    rebuild_after_edit(experiment)
    logger.info("calls deleted", extra=user_extra(request))
    return JsonResponse(counts)


@require_POST
def experiment_callers_count(request, pk):
    """Set which callers do not count: `not_counted`, their slugs separated by commas.

    With `preview` it writes nothing and answers what would change (`caller_policy.preview`).
    """
    experiment = get_object_or_404(Experiment, pk=pk)
    refusal = _refusal(request, experiment)
    if refusal is not None:
        return refusal
    names = callers.slugs(request.POST.get("not_counted"))
    if request.POST.get("preview"):
        return JsonResponse(caller_policy.preview(experiment, names))

    from mutint_curate.history import rebuild_after_edit
    if caller_policy.set_not_counted(experiment, names, request.user):
        rebuild_after_edit(experiment)
        logger.info("counted callers changed", extra=user_extra(request))
    return JsonResponse({"not_counted": list(caller_policy.not_counted(experiment))})


@require_POST
def experiment_callers_use(request, pk):
    """Count this call set (`call_set_id`) instead of the caller's other one on its sample."""
    experiment = get_object_or_404(Experiment, pk=pk)
    refusal = _refusal(request, experiment)
    if refusal is not None:
        return refusal
    raw = request.POST.get("call_set_id") or ""
    call_set = call_sets.select(experiment).filter(pk=raw).first() if raw.isdigit() else None
    if call_set is None:
        return JsonResponse({"error": "This experiment has no such results."}, status=404)

    from mutint_curate.history import rebuild_after_edit
    call_sets.use(experiment, call_set)
    rebuild_after_edit(experiment)
    logger.info("primary call set changed", extra=user_extra(request))
    return JsonResponse({"call_set_id": call_set.pk})
