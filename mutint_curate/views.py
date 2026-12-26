"""Editing a sample's mutations: three pages, three write endpoints.

The shape is the one `mutint_experiment/sample_views.py` established and which everything added
to this codebase since has followed -- a GET page that checks permission itself and renders
`403.html` with a status, plus a `@require_POST` JSON endpoint that checks again, because the
button being hidden is not a permission check.

Two things here differ from the mutation tables next door, and both are deliberate.

**The listings are unfiltered.** `breseq_table` runs its rows through
`mutint_filter.util.filter_mutation_calls`; these pages do not. Filtering is a display
concern, and a mutation excluded by a gene or frequency filter must still be visible to
whoever is curating -- otherwise it cannot be deleted, and it reappears the moment somebody
widens the filter.

**The write endpoints take a list, not one id.** `/experiment/`'s bulk delete fires one
request per row, which is fine for the dozen experiments on that page and wrong for the several
hundred mutations on this one. One POST is also what makes a batch a single edit set, which is
the whole point: "I removed these eleven calls" is one decision and reads as one line of
history.
"""

import json
import logging

from django.db.models import F, Q
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_POST

import mutint_sample.views.common as seq_common
from mutint_common.logger import user_extra
from mutint_common.util import get_user_context
from mutint_experiment.models import Experiment
from mutint_experiment.ordering import sample_sort_key
from mutint_experiment.permissions import (
    can_add_experiment_filter, experiment_lock_refusal,
)
from mutint_import import annotation
from mutint_import import identity as mutation_rows
from mutint_curate import history, record_builder, validation
from mutint_curate.models import (
    KIND_ADD, KIND_COPY, KIND_DELETE, KIND_EDIT, MutationEditSet,
)
from mutint_sample.breseq_report import build_rows, describe_mutation, frequency_text, is_mixed
from mutint_experiment.caller_policy import not_counted, sentence
from mutint_sample import agreement, callers
from mutint_sample.merged_calls import counted_calls, listed_calls, primary_calls
from mutint_sample.models import CallSet, Mutation, MutationCall
# `include_ancestor=True` on every call below: the editor curates rather than reads, so
# it must show the designated ancestor, which every reading page hides. It is also why
# `history.calls_for` uses the raw call queryset -- this app shows what is
# stored, and ancestral rows are stored.
from mutint_sample.util import get_ordered_sample_dict
from mutint_experiment import paths

logger = logging.getLogger(__name__)

REQUEST_SAMPLE_ID = "sample_id"
REQUEST_SOURCE_SAMPLE_ID = "source_sample_id"

#: `?sample_id=all` -- the whole experiment at once rather than one sample. A sentinel in the
#: same parameter, not a parameter of its own, so the sample picker stays one control with one
#: link per entry and there is no state in which both are set and disagree.
ALL_SAMPLES = "all"

#: The two tabs over one listing. Editing and deleting are different decisions about the same
#: rows, and they were one page with a checkbox column *and* a per-row link -- so the next
#: thing you clicked might have meant either. The mode decides which column the listing grows
#: and which button sits above it; everything else about the page is identical, which is why
#: this is a parameter rather than a second template.
MODE_EDIT = "edit"
MODE_DELETE = "delete"

_REFUSED = "You do not have permission to edit this experiment's mutations."


class EditorError(Exception):
    """A refusal the user is meant to read, mirroring `samples.SampleEditError`.

    `errors` maps a field name to the complaint about that field, so the add form can put each
    message beside the input it belongs to. The delete and copy endpoints have one thing to
    say and leave it empty; `message` is always self-sufficient, so a caller with only one
    place to put text loses nothing by ignoring the map.
    """

    def __init__(self, message, status=400, errors=None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.errors = errors or {}


# --- shared plumbing ------------------------------------------------------------------------


def _selected_sample(request, sample_dict, param=REQUEST_SAMPLE_ID):
    """The requested sample, or the experiment's first one."""
    requested = request.GET.get(param)
    if requested:
        try:
            sample_id = int(requested)
        except (TypeError, ValueError):
            sample_id = None
        if sample_id in sample_dict:
            return sample_dict[sample_id]
    for sample in sample_dict.values():
        return sample
    return None


def _rows_for(sample, experiment=None):
    """One sample's mutations as breseq-style rows, one per mutation however many callers
    found it, carrying the call id. With `experiment`, each says what every caller said
    (`agreement.for_rows`).

    `build_rows` is mutint_sample's, shared with the Samples page and the genome browser, so the
    editor's table reads identically to the one people already know. It is rendered from this
    app's own template rather than by including `breseq_table/_mutation_table.html`, which is
    shared between those two and must not grow a third caller's checkbox column.
    """
    calls = list(listed_calls(sample, everything=True).select_related("mutation"))
    calls.sort(key=lambda o: (o.mutation.seq_id or "", o.mutation.start_position))
    rows = build_rows(calls)
    return rows if experiment is None else agreement.for_rows(experiment, sample, rows)


def _sources_in(samples):
    """`[{name, label}]` of the callers whose calls these samples hold, when there are several:
    what a delete may be narrowed to."""
    names = set(primary_calls(MutationCall.objects.filter(sample__in=[s.pk for s in samples]),
                              ignored=True).order_by().values_list("source", flat=True).distinct())
    names.discard(None)
    if len(names) < 2:
        return []
    return [{"name": name, "label": callers.label(name)}
            for name in sorted(names, key=lambda name: (callers.rank(name), name))]


def _with_other_callers(experiment, calls):
    """`calls`, and what every other caller says of the same mutations in the same samples.

    A row names one call and stands for all of them. Only sets that count: a run kept for
    comparison is deleted as a whole, on the Callers page.
    """
    wanted = {(call.sample_id, call.mutation_id): call.source for call in calls}
    others = primary_calls(history.calls_for(experiment).filter(
        sample_id__in={sample_id for sample_id, _ in wanted},
        mutation_id__in={mutation_id for _, mutation_id in wanted}), ignored=True)
    have = {call.pk for call in calls}
    return list(calls) + [
        call for call in others if call.pk not in have
        and wanted.get((call.sample_id, call.mutation_id), call.source) != call.source]


def _cell_for(call):
    """One call as a grid cell.

    `label` is the frequency where there is one, because that is what the read-only tables put
    in the same place, and a tick where there is not -- a call with no frequency is
    still an assertion that the mutation is there.
    """
    if call.review == MutationCall.IGNORED:
        state, label = "ignored", "ignored"
    elif call.present is False:
        state, label = "absent", "\u2013"
    elif call.present:
        state = "present"
        label = ("%.2f" % float(call.frequency)
                 if call.frequency is not None else "\u2713")
    else:
        state, label = "unknown", "?"
    return {"id": call.id, "label": label, "state": state}


#: How many mutations the grid lays out at once. Not a display preference -- a real
#: experiment here is 5,076 mutations across 51 samples, and rendering all of it produced a
#: **32.8 MB** page (measured; the server built it in 1.6s, so the cost is entirely what the
#: browser is then handed). The per-sample mode has no such ceiling because it is one column.
GRID_ROW_LIMIT = 250


def _grid_mutations(experiment, sample_dict, query):
    """The mutations a grid should lay out, narrowed by the search box.

    Narrowing happens here rather than in DataTables because the point is to not *render* the
    rest: a client-side search still ships every row. Position is matched exactly when the
    query is a number, since a substring match on a coordinate is never what anybody means.

    **Only mutations something in `sample_dict` observes.** A `Mutation` is never deleted here
    -- its id is stored as a bare integer in mutint-converge, in mutint-phylogeny's JSON and in
    every exported CSV -- so removing a mutation's last call leaves the row behind, and
    a grid keyed on `Mutation.objects.filter(experiment=...)` went on rendering it with
    every cell empty. That is what "the page does not update when I delete" was: the page
    reloads, and the row is genuinely still there.

    Restricted to the *shown* samples rather than to the experiment, because
    `get_ordered_sample_dict` applies the experiment's sample tag filters -- a mutation observed
    only in a hidden sample is an all-empty row for the same reason.

    This is not the filtering the editor forbids. A mutation no sample observes is stored in no
    sample: there is no cell on its row to select and nothing on it to delete. It is not being
    hidden, it is not there.
    """
    calls_here = (primary_calls(history.calls_for(experiment), ignored=True)
                     .filter(sample_id__in=list(sample_dict))
                     .values("mutation_id"))
    mutations = Mutation.objects.filter(experiment=experiment,
                                        id__in=calls_here)
    query = (query or "").strip()
    if query:
        terms = (Q(gene__icontains=query) | Q(seq_id__icontains=query)
                 | Q(mutation_type__iexact=query) | Q(sequence_change__icontains=query))
        if query.isdigit():
            terms = terms | Q(start_position=int(query))
        mutations = mutations.filter(terms)
    # nulls_first, because seq_id is nullable and the two backends disagree about
    # where a NULL goes -- SQLite first, PostgreSQL last. This listing reaches the page, so
    # inheriting the backend's opinion means the editor's rows reorder on deployment with
    # nothing to say why. Same rule as mutint_experiment.ordering.sample_order().
    return mutations.order_by(F("seq_id").asc(nulls_first=True), "start_position", "pk")


def _grid_for(experiment, sample_dict, query=None):
    """Every call of the matching mutations, as mutations down and samples across.

    Returns `(rows, by_mutation, by_sample, total, shown)`. The two maps are what the page's
    row and column selectors read: `deferRender` means a cell on an undrawn page has no DOM,
    so "select this whole sample" cannot be done by walking `<td>`s without silently missing
    everything not currently on screen.

    **The maps cover only the rendered rows**, deliberately. They could just as easily cover
    the whole experiment, and then a column selector would put calls into the selection
    that the person cannot see and did not know about -- on a page whose next button deletes
    them.

    Built here rather than through the mutation matrix, for the reasons `_rows_for` gives
    about `breseq_table/_mutation_table.html` and two more of its own. That builder renders a
    cell as an `<a>` into the genome browser, which would fight a click that means "select";
    and `get_table_body` filters through `filter_mutation_calls`, while this page must show
    what is stored -- a mutation hidden by a gene or frequency filter has to stay deletable.
    """
    matching = _grid_mutations(experiment, sample_dict, query)
    total = matching.count()
    page = list(matching[:GRID_ROW_LIMIT])

    column_of = {sample_id: position for position, sample_id in enumerate(sample_dict)}
    rows = {mutation.id: {"mutation": mutation, "cells": [None] * len(column_of)}
            for mutation in page}

    by_mutation = {}
    by_sample = {}
    stored = MutationCall.objects.filter(mutation_id__in=list(rows),
                                         sample_id__in=list(sample_dict))
    # One caller's calls for each cell, the one whose frequency the other tables show.
    shown = set(counted_calls(stored, everything=True).values_list("sample_id", "mutation_id", "source"))
    calls = (history.calls_for(experiment)
                .filter(mutation_id__in=list(rows))
                .order_by("pk"))
    for entry in calls:
        if (entry.sample_id, entry.mutation_id, entry.source) not in shown:
            continue
        position = column_of.get(entry.sample_id)
        if position is None:
            # A sample the picker is not showing -- `get_ordered_sample_dict` applies the
            # experiment's sample tag filters. Its calls are not selectable here
            # because they are not on the page; they are untouched, not hidden.
            continue
        rows[entry.mutation_id]["cells"][position] = _cell_for(entry)
        by_mutation.setdefault(entry.mutation_id, []).append(entry.id)
        by_sample.setdefault(entry.sample_id, []).append(entry.id)

    ordered = [rows[mutation.id] for mutation in page]
    # The column headers double as selectors, so each carries how much it would select. A
    # sample with nothing among the rendered rows renders as plain text instead of a link:
    # measured in a browser, an experiment's mutations are often concentrated in a subset of
    # its samples, and a control that looks live and silently does nothing reads as broken.
    columns = [{"sample": sample, "count": len(by_sample.get(sample_id, ()))}
               for sample_id, sample in sample_dict.items()]
    return ordered, columns, by_mutation, by_sample, total, len(ordered)


def _page_context(request, experiment):
    context = get_user_context(request.user)
    context.update(experiment.experiment_context())
    context.update({
        "can_edit": can_add_experiment_filter(request.user, experiment),
    })
    return context


class _NotForYou(Exception):
    """The caller may not see this experiment. Carries the response to render instead."""

    def __init__(self, response):
        super().__init__("refused")
        self.response = response


def _experiment_for_page(request, context):
    """The experiment a page is scoped to, or a refusal to render instead.

    `seq_common.get_experiment` signals two different things and neither is an exception
    type of its own: `Experiment.DoesNotExist` for "no experiment selected", which is how
    these pages open and is not an error, and a bare `ValueError` for "you may not view this".
    The pages next door catch the second with a blanket `except Exception` and render
    `500.html`, which tells a reader the site broke when in fact they were refused. Here it is
    `403.html` with a 403, matching every other page in this codebase that checks its own
    permission.
    """
    try:
        return seq_common.get_experiment(request)
    except Experiment.DoesNotExist:
        raise _NotForYou(seq_common.no_experiment_selected(
            request, context, logger, "mutation editor"))
    except ValueError:
        raise _NotForYou(render(request, "403.html", context, status=403))


def _experiment_for_write(request):
    """The experiment a POST names, refusing if the caller may not edit it.

    Reads `experiment_id` from the POST body rather than the query string: these endpoints are
    reached by `mutintPost`, which sends FormData, and a write that took its scope from the URL
    would be one redirect away from acting on the wrong experiment.
    """
    raw = request.POST.get("experiment_id")
    try:
        experiment = Experiment.objects.get(pk=raw)
    except (Experiment.DoesNotExist, ValueError, TypeError):
        raise EditorError("No such experiment.", status=404)
    if not can_add_experiment_filter(request.user, experiment):
        # "you may not edit this" and "nobody may edit this at the moment" are different
        # answers, and the second one is actionable -- it names the reason and says who can
        # lift it. Falling back to the generic refusal when the lock is not why.
        raise EditorError(experiment_lock_refusal(experiment) or _REFUSED, status=403)
    return experiment


def _int_list(request, field):
    """A JSON array of ids from the POST body.

    `mutintPost` stringifies every FormData value, so a list has to arrive as one JSON string --
    the same convention `experiment_samples_update` uses and for the same reason: flat keys
    need a hand-written parser in which a typo drops a value silently instead of erroring.
    """
    raw = request.POST.get(field) or "[]"
    try:
        values = json.loads(raw)
    except ValueError:
        raise EditorError("Malformed request: %s was not valid JSON." % field)
    if not isinstance(values, list):
        raise EditorError("Malformed request: %s was not a list." % field)
    try:
        return [int(value) for value in values]
    except (TypeError, ValueError):
        raise EditorError("Malformed request: %s held something that is not an id." % field)


def _text_list(request, field):
    """A JSON array of names from the POST body, empty when it is not there."""
    try:
        values = json.loads(request.POST.get(field) or "[]")
    except ValueError:
        values = None
    if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
        raise EditorError("Malformed request: %s was not a list of names." % field)
    return values


def _error_response(error):
    # `errors` rides alongside the summary, which is what `mutintPost` hands the client as
    # `err.body.errors` -- the shape `experiment_samples.html` already reads to outline the
    # rows it was refused on.
    return JsonResponse({"error": error.message, "errors": error.errors},
                        status=error.status)


# --- pages ----------------------------------------------------------------------------------


@ensure_csrf_cookie
def curate(request):
    """The Edit tab: this experiment's mutations, each with a link to change it.

    `^$` rather than `^edit$` because this is where the sidebar's "Curate" link lands.
    """
    return _listing(request, MODE_EDIT)


@ensure_csrf_cookie
def mutation_delete(request):
    """The Delete tab: the same listing, selectable, with Delete selected."""
    return _listing(request, MODE_DELETE)


def _listing(request, mode):
    """Mutations, one sample or the whole experiment, in whichever mode the tab asked for.

    The two modes exist because the questions are different. One sample reads like breseq's
    own report and is where somebody checks a single run; all samples is where the same bad
    call is removed from the twelve samples that carry it, which was twelve page loads before
    even though `mutation_delete` has always taken a list spanning any of them.

    Per-sample stays the default. The grid is the more useful view of a large experiment and
    also the more expensive one, and arriving at a page that has to lay out every mutation
    against every sample is not what somebody following a link from a sample expects.

    Both modes render the same template and the same rows. What differs is one column -- an
    `edit` link or a selection checkbox -- and the button above the table. Building the rows
    twice, in two views over two templates, would be two places for the "listings here are
    unfiltered" rule to drift apart.
    """
    context = get_user_context(request.user)
    try:
        experiment = _experiment_for_page(request, context)
        sample_dict = get_ordered_sample_dict(experiment.id, include_ancestor=True)
        all_samples = request.GET.get(REQUEST_SAMPLE_ID) == ALL_SAMPLES
        sample = None if all_samples else _selected_sample(request, sample_dict)
        callers_here = [choice["key"] for choice in agreement.choices(experiment.id)]
        several = bool(callers_here)

        context = _page_context(request, experiment)
        context.update({
            "sample_list": list(sample_dict.values()),
            "all_samples": all_samples,
            "all_samples_value": ALL_SAMPLES,
            "selected_sample": sample,
            "selected_sample_id": sample.id if sample is not None else None,
            "is_mixed": is_mixed(sample),
            "rows": (_rows_for(sample, experiment if several else None)
                     if sample is not None else []),
            "several_callers": several,
            "callers_json": json.dumps(agreement.described(callers_here)),
            "not_counted": sentence(not_counted(experiment)),
            "recent_edits": _recent_edits(experiment),
            "mode": mode,
            "is_delete_mode": mode == MODE_DELETE,
            "delete_sources": _sources_in(
                sample_dict.values() if all_samples else [sample] if sample else [])
            if mode == MODE_DELETE else [],
            "title": ("Delete %s mutations" if mode == MODE_DELETE
                      else "Curate %s mutations") % experiment.name,
            "template_header": ("Delete Mutations" if mode == MODE_DELETE
                                else "Curate"),
        })
        if all_samples:
            query = request.GET.get("q", "")
            grid_rows, grid_columns, by_mutation, by_sample, total, shown = _grid_for(
                experiment, sample_dict, query)
            context.update({
                "grid_rows": grid_rows,
                "grid_columns": grid_columns,
                "by_mutation": by_mutation,
                "by_sample": by_sample,
                "grid_query": query,
                "grid_total": total,
                "grid_shown": shown,
                "grid_truncated": total > shown,
                "grid_limit": GRID_ROW_LIMIT,
            })
        return render(request, "curate/mutations.html", context)
    except _NotForYou as refusal:
        return refusal.response


@ensure_csrf_cookie
def mutation_add(request):
    """Add a mutation nothing in this experiment carries yet."""
    context = get_user_context(request.user)
    try:
        experiment = _experiment_for_page(request, context)
        sample_dict = get_ordered_sample_dict(experiment.id, include_ancestor=True)
        reference_row = _reference_row(experiment)

        context = _page_context(request, experiment)
        context.update({
            "targets": list(sample_dict.values()),
            # `?sample_id=` opens with that one sample ticked -- a link from one sample's
            # page means "add it here" -- and anything else opens with none, as before.
            "selected_ids": _preselected_target(request, sample_dict),
            "schema": validation.form_schema(),
            # The contigs a position can be on. Offered as a dropdown when they are known,
            # because a mistyped contig name is refused by an exact match with no near-miss
            # handling -- `LoadedReferenceSequences.add` matches names exactly, on purpose.
            "seq_ids": sorted(validation.contig_lengths(reference_row)),
            "has_reference": reference_row is not None,
            "title": "Add a mutation to %s" % experiment.name,
            "template_header": "Add Mutation",
        })
        return render(request, "curate/add.html", context)
    except _NotForYou as refusal:
        return refusal.response


@ensure_csrf_cookie
def mutation_edit(request):
    """Edit one mutation, in every sample that carries it or in a chosen few.

    The samples offered are exactly the ones carrying it -- there is nothing to change in a
    sample that does not. Which of them start highlighted is `_initial_selection`.
    """
    context = get_user_context(request.user)
    try:
        experiment = _experiment_for_page(request, context)
        mutation = _mutation_for_page(request, experiment)

        context = _page_context(request, experiment)
        reference_row = _reference_row(experiment)
        carrying = _carrying_samples(experiment, mutation)
        context.update({
            "mutation": mutation,
            "schema": validation.form_schema(),
            "initial": _initial_fields(mutation),
            "carried": record_builder.carried_keys(mutation, mutation.mutation_type),
            "targets": carrying,
            "selected_ids": _initial_selection(request, carrying),
            "sample_count": len(carrying),
            "seq_ids": sorted(validation.contig_lengths(reference_row)),
            "has_reference": reference_row is not None,
            "title": "Edit a mutation",
            "template_header": "Edit Mutation",
        })
        return render(request, "curate/edit.html", context)
    except _NotForYou as refusal:
        return refusal.response


def _preselected_target(request, sample_dict):
    """The one sample `?sample_id=` names, as a list for `selected_ids`, or none."""
    try:
        chosen = int(request.GET.get(REQUEST_SAMPLE_ID))
    except (TypeError, ValueError):
        return []
    return [chosen] if chosen in sample_dict else []


def _initial_selection(request, carrying):
    """Which of the carrying samples start highlighted: the one linked from, or all of them.

    A `change` link on a sample's own mutation table carries `?sample_id=`, and the page opens
    on that sample alone -- correcting a call you are looking at, in the sample you are
    looking at it in, is what somebody following that link means. The grid's link carries
    none, because its row spans every sample and there is no one sample that was clicked; the
    whole set stays the default there, and `?sample_id=all` lands on it too rather than on
    nothing, since `int("all")` is not a sample.
    """
    ids = [sample.id for sample in carrying]
    try:
        chosen = int(request.GET.get(REQUEST_SAMPLE_ID))
    except (TypeError, ValueError):
        return ids
    return [chosen] if chosen in ids else ids


def _carrying_samples(experiment, mutation):
    """The experiment's samples that observe `mutation`, in the usual sample order.

    Ordered through `get_ordered_sample_dict` rather than by whatever the calls come
    back in, so the list reads the same way as every other list of samples on the site.
    """
    observing = set(history.calls_for(experiment)
                    .filter(mutation=mutation)
                    .values_list("sample_id", flat=True))
    return [sample for sample in get_ordered_sample_dict(experiment.id, include_ancestor=True).values()
            if sample.id in observing]


def _mutation_for_page(request, experiment):
    """The mutation named by `?mutation_id=`, scoped through the experiment.

    Scoped rather than fetched by pk alone, for the reason `mutation_delete` scopes its ids:
    a mutation belongs to one experiment's reference genome, and a hand-typed pk from another
    must not resolve here.
    """
    try:
        return Mutation.objects.get(experiment=experiment,
                                    pk=request.GET.get("mutation_id"))
    except (Mutation.DoesNotExist, ValueError, TypeError):
        raise _NotForYou(render(request, "404.html", get_user_context(request.user),
                                status=404))


def _initial_fields(mutation):
    """What the form opens with: the mutation's stored record, minus its bookkeeping.

    Straight from the stored GenomeDiff record -- so the form is
    populated by the same keys `validation.validate_record` will read back, and a field the
    add form knows nothing about cannot appear.
    """
    data = dict(mutation.genome_diff)
    for key in history.RECORD_BOOKKEEPING:
        data.pop(key, None)
    return {name: ("" if value is None else value) for name, value in data.items()}


def _reference_row(experiment):
    """The experiment's `ReferenceSequences`, or None. Reads no files."""
    from mutint_sample.models import ReferenceSequences

    return ReferenceSequences.objects.filter(experiment=experiment).first()


@ensure_csrf_cookie
def mutation_copy(request):
    """Copy mutations from one sample of this experiment onto others."""
    context = get_user_context(request.user)
    try:
        experiment = _experiment_for_page(request, context)
        sample_dict = get_ordered_sample_dict(experiment.id, include_ancestor=True)
        source = _selected_sample(request, sample_dict, REQUEST_SOURCE_SAMPLE_ID)
        rows = _rows_for(source) if source is not None else []

        context = _page_context(request, experiment)
        context.update({
            "sample_list": list(sample_dict.values()),
            "source_sample": source,
            "source_sample_id": source.id if source is not None else None,
            "targets": [sample for sample in sample_dict.values()
                        if source is None or sample.id != source.id],
            "rows": rows,
            # `?mutation_id=` -- Compare's Curate menu -- opens the page with that mutation
            # already selected, when the source sample carries it. Anything else selects
            # nothing, as a page opened from the toolbar does.
            "preselect_mutation_id": _preselected(request, rows),
            "title": "Copy mutations in %s" % experiment.name,
            "template_header": "Copy Mutations",
        })
        return render(request, "curate/copy.html", context)
    except _NotForYou as refusal:
        return refusal.response


def _preselected(request, rows):
    """The `?mutation_id=` to start selected, if it is one of these rows; None otherwise."""
    try:
        wanted = int(request.GET.get("mutation_id"))
    except (TypeError, ValueError):
        return None
    return wanted if any(row["mutation_id"] == wanted for row in rows) else None


#: What the Disagreements tab can list, and how many at once.
SHOW_DISAGREE, SHOW_IGNORED, SHOW_KEPT = "disagree", "ignored", "kept"
DISAGREEMENT_LIMIT = 1000


@ensure_csrf_cookie
def mutation_disagreements(request):
    """Every mutation the callers run on a sample disagree about there, to settle in bulk.

    `show` lists instead what was ignored or kept, which is where either is taken back. Narrowed
    by `caller` (one that found it), `type` and `sample_id`. The designated ancestor's mutations
    are not here: they count nowhere.
    """
    context = get_user_context(request.user)
    try:
        experiment = _experiment_for_page(request, context)
        sample_dict = get_ordered_sample_dict(experiment.id)
        show = request.GET.get("show")
        show = show if show in (SHOW_IGNORED, SHOW_KEPT) else SHOW_DISAGREE
        caller, kind = request.GET.get("caller") or "", request.GET.get("type") or ""
        sample = sample_dict.get(int(request.GET["sample_id"])) if (
            request.GET.get("sample_id") or "").isdigit() else None

        def wanted(row):
            if show == SHOW_DISAGREE:
                return row.verdict.disagree
            review = MutationCall.IGNORED if show == SHOW_IGNORED else MutationCall.KEPT
            return any(word.review == review for word in row.words)

        listed = [row for row in agreement.rows(experiment, sample_dict) if wanted(row)]
        kinds = sorted({row.mutation_type for row in listed})
        listed = [row for row in listed
                  if (not kind or row.mutation_type == kind)
                  and (sample is None or row.sample_id == sample.id)
                  and (not caller or any(word.caller == caller for word in row.words))]
        mutations = Mutation.objects.in_bulk({row.mutation_id for row in listed})
        place = {sample_id: index for index, sample_id in enumerate(sample_dict)}
        listed.sort(key=lambda row: (mutations[row.mutation_id].seq_id or "",
                                     mutations[row.mutation_id].start_position,
                                     row.mutation_id, place[row.sample_id]))
        total, listed = len(listed), listed[:DISAGREEMENT_LIMIT]
        keys = [choice["key"] for choice in agreement.choices(experiment.id)]
        described = {}
        rows = []
        for row in listed:
            if row.mutation_id not in described:
                described[row.mutation_id] = describe_mutation(mutations[row.mutation_id])
            rows.append({
                "sample": sample_dict[row.sample_id], "mutation_id": row.mutation_id,
                "mutation_type": row.mutation_type, "what": described[row.mutation_id],
                "found": ",".join(sorted({word.caller for word in row.words})),
                "cells": [_disagreement_cell(row, key) for key in keys]})

        context = _page_context(request, experiment)
        context.update({
            "rows": rows, "total": total, "limit": DISAGREEMENT_LIMIT, "show": show,
            "callers": agreement.described(keys), "caller": caller, "kinds": kinds,
            "kind": kind, "sample_list": list(sample_dict.values()), "selected_sample": sample,
            "not_counted": sentence(not_counted(experiment)),
            "title": "Caller disagreements in %s" % experiment.name,
            "template_header": "Disagreements",
        })
        return render(request, "curate/disagreements.html", context)
    except _NotForYou as refusal:
        return refusal.response


def _disagreement_cell(row, key):
    """What one caller says of a row: `{text, state}`."""
    said = [word for word in row.words if word.caller == key and word.present is True]
    if said:
        highest = max(said, key=lambda word: word.frequency or 0)
        return {"text": frequency_text(highest.frequency)[0] or "\u2713",
                "state": highest.review or "found"}
    if key in row.verdict.missed:
        return {"text": "not found", "state": "missed"}
    return {"text": "", "state": ""}


def mutation_history(request):
    """Every recorded change to this experiment's mutations, newest first."""
    context = get_user_context(request.user)
    try:
        experiment = _experiment_for_page(request, context)
        context = _page_context(request, experiment)
        context.update({
            "edit_sets": _edit_sets(experiment),
            "title": "Mutation history for %s" % experiment.name,
            "template_header": "Mutation History",
        })
        return render(request, "curate/history.html", context)
    except _NotForYou as refusal:
        return refusal.response


def _edit_sets(experiment, limit=None):
    queryset = (MutationEditSet.objects
                .filter(experiment=experiment)
                .select_related("created_by")
                .prefetch_related(paths.to_population("edits__" + paths.FROM_EDIT)))
    if limit is not None:
        queryset = queryset[:limit]
    return [_edit_set_context(edit_set) for edit_set in queryset]


def _recent_edits(experiment):
    return _edit_sets(experiment, limit=5)


def _edit_set_context(edit_set):
    """One history row: who, when, and a per-sample tally rather than every row.

    A batch copy across twenty samples is hundreds of MutationEdit rows, and a page that
    listed each of them would bury the one thing a person is looking for -- which samples moved
    and by how much. The rows themselves are still there to expand into.
    """
    added = removed = 0
    samples = {}
    for edit in edit_set.edits.select_related(
            paths.to_population(paths.FROM_EDIT)).all():
        # A deleted sample sorts last: it has no coordinate, and keeping the rows nobody can
        # act on together at the end beats interleaving them.
        order = (0, sample_sort_key(edit.sample)) if edit.sample_id else (1, ())
        label = edit.sample.label if edit.sample_id else "(deleted sample)"
        tally = samples.setdefault(
            label, {"label": label, "added": 0, "removed": 0, "order": order})
        if edit.operation == "add":
            added += 1
            tally["added"] += 1
        else:
            removed += 1
            tally["removed"] += 1
    return {
        "edit_set": edit_set,
        "added": added,
        "removed": removed,
        # By coordinate, not by label. Sorting on `label` is a lexicographic
        # sort over text, which puts `A1 F10 I1` above `A1 F2 I1` -- the exact thing
        # `mutint_experiment.ordering` exists to prevent, and it read as correct here because
        # single-digit flasks are the common case. It also sorted by the *isolate description*
        # wherever one is set, since that is what `label` returns.
        "samples": sorted(samples.values(), key=lambda entry: entry["order"]),
    }


# --- writes ---------------------------------------------------------------------------------


@require_POST
def mutation_delete_apply(request):
    """Remove selected mutations from the samples they are selected in.

    A selected call stands for every caller's of that mutation in that sample, since a page
    shows them as one row; `sources` (a JSON list) narrows it to those callers'.
    """
    try:
        experiment = _experiment_for_write(request)
        call_ids = _int_list(request, "call_ids")
        if not call_ids:
            raise EditorError("Select at least one mutation to delete.")

        # Scoped through the experiment, not taken on trust: an id from another experiment
        # simply does not match, so a hand-built POST cannot reach across projects.
        removals = list(history.calls_for(experiment)
                        .filter(pk__in=call_ids))
        if not removals:
            raise EditorError("Those mutations are not in this experiment.", status=404)
        removals = _with_other_callers(experiment, removals)
        sources = _text_list(request, "sources")
        note = ""
        if sources:
            removals = [call for call in removals if call.source in sources]
            if not removals:
                raise EditorError("%s did not call any of those mutations."
                                  % " or ".join(callers.label(name) for name in sources))
            note = " as called by %s" % ", ".join(callers.label(name) for name in sources)

        edit_set = history.apply_edits(
            experiment, request.user, KIND_DELETE, removals=removals,
            note="Deleted %d mutation(s)%s." % (
                len({(call.sample_id, call.mutation_id) for call in removals}), note))
    except EditorError as error:
        return _error_response(error)

    history.rebuild_after_edit(experiment)
    logger.info("mutations deleted", extra=user_extra(request))
    return JsonResponse({"experiment_id": experiment.id,
                         "removed": len(removals),
                         "edit_set_id": edit_set.pk if edit_set else None})


@require_POST
def mutation_copy_apply(request):
    """Copy chosen mutations from one sample onto one or more others.

    **A copied call is a hand-added one**, whoever called the original: its caller was not run
    on this sample, or did not find it there.

    A target that already carries the mutation, by anybody's word, is skipped rather than given a second
    call of it: "make sure this call is on these samples too" is what the button means,
    and duplicating a row would quietly double that sample's count of it.

    A copied call keeps the source's frequency unless `frequency` is posted, which sets
    every copy's -- Compare's "Copy to ancestor" posts 1, because an ancestor is the clone
    everything started from and a mutation in it is fixed, whatever share of the population
    it reached in the sample it was copied from.
    """
    try:
        experiment = _experiment_for_write(request)
        mutation_ids = _int_list(request, "mutation_ids")
        target_ids = _int_list(request, "target_sample_ids")
        if not mutation_ids:
            raise EditorError("Select at least one mutation to copy.")
        if not target_ids:
            raise EditorError("Select at least one sample to copy to.")

        frequency = _frequency(request) if request.POST.get("frequency", "").strip() else None
        source_id = request.POST.get(REQUEST_SOURCE_SAMPLE_ID)
        sources = list(counted_calls(history.calls_for(experiment).filter(
            sample_id=source_id, mutation_id__in=mutation_ids),
            everything=True).select_related("mutation"))
        if not sources:
            raise EditorError("Those mutations are not in the source sample.", status=404)

        targets = {sample.id: sample for sample in
                   get_ordered_sample_dict(experiment.id, include_ancestor=True).values()
                   if sample.id in set(target_ids)}
        if not targets:
            raise EditorError("Those samples are not in this experiment.", status=404)

        additions, already = _plan_copy(experiment, sources, targets, frequency=frequency)
        edit_set = history.apply_edits(
            experiment, request.user, KIND_COPY, additions=additions,
            note="Copied %d mutation(s) to %d sample(s)." % (len(sources), len(targets)))
    except EditorError as error:
        return _error_response(error)

    if edit_set is not None:
        history.rebuild_after_edit(experiment)
    logger.info("mutations copied", extra=user_extra(request))
    return JsonResponse({"experiment_id": experiment.id,
                         "added": len(additions),
                         "already": already,
                         "edit_set_id": edit_set.pk if edit_set else None})


def _calls_to_review(experiment, items):
    """The calls named by `items`, `[{sample_id, mutation_id, caller}]`; without a caller,
    every caller's."""
    wanted = {}
    for item in items:
        try:
            pair = int(item["sample_id"]), int(item["mutation_id"])
        except (TypeError, ValueError, KeyError):
            raise EditorError("Malformed request: items must name a sample and a mutation.")
        wanted.setdefault(pair, set()).add(item.get("caller") or None)
    calls = primary_calls(history.calls_for(experiment).filter(
        sample_id__in={sample_id for sample_id, _ in wanted},
        mutation_id__in={mutation_id for _, mutation_id in wanted}), ignored=True)
    caller_of = {(sample_id, name): caller for sample_id, name, caller in
                 CallSet.objects.filter(sample_id__in={sample_id for sample_id, _ in wanted})
                 .values_list("sample_id", "name", "caller")}
    found = []
    for call in calls.order_by("pk"):
        names = wanted.get((call.sample_id, call.mutation_id), ())
        if None in names or caller_of.get(
                (call.sample_id, call.source), callers.MANUAL) in names:
            found.append(call)
    return found


@require_POST
def mutation_review_apply(request):
    """Settle what callers disagree about: ignore one caller's call, keep the mutation as it is,
    or take either back.

    `items` is a JSON list of `{sample_id, mutation_id, caller}`, and `review` one of
    `ignored`, `kept` or empty. Keeping is of the mutation rather than of one caller's call, so
    it is recorded on the call that counts. The answer says what every caller now says of each,
    in the matrix's own form, so a table can be brought up to date where it stands.
    """
    try:
        experiment = _experiment_for_write(request)
        review = request.POST.get("review") or None
        if review not in (None, MutationCall.IGNORED, MutationCall.KEPT):
            raise EditorError("Malformed request: review must be ignored, kept or empty.")
        try:
            items = json.loads(request.POST.get("items") or "[]")
        except ValueError:
            items = None
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise EditorError("Malformed request: items was not a list.")
        if not items:
            raise EditorError("Select at least one mutation.")
        if review == MutationCall.IGNORED and not all(item.get("caller") for item in items):
            raise EditorError("Say whose call to ignore.")
        calls = _calls_to_review(experiment, items)
        if not calls:
            raise EditorError("Those calls are not in this experiment.", status=404)
        if review == MutationCall.KEPT:
            calls = list(counted_calls(MutationCall.objects.filter(
                pk__in=[call.pk for call in calls])).select_related("mutation"))
        edit_set = history.review_calls(
            experiment, request.user, calls, review, note=_review_note(calls, review))
    except EditorError as error:
        return _error_response(error)

    if edit_set is not None:
        history.rebuild_after_edit(experiment)
    logger.info("calls reviewed", extra=user_extra(request))
    samples = {call.sample_id for call in calls}
    left_out = not_counted(experiment)
    said = agreement.said(samples, {call.mutation_id for call in calls},
                          {sample_id: left_out for sample_id in samples})
    return JsonResponse({
        "experiment_id": experiment.id,
        "changed": edit_set.edits.count() // 2 if edit_set else 0,
        "edit_set_id": edit_set.pk if edit_set else None,
        "said": [{"sample_id": sample_id, "mutation_id": mutation_id,
                  "callers": said.get((sample_id, mutation_id), [])}
                 for sample_id, mutation_id in sorted(
                     {(call.sample_id, call.mutation_id) for call in calls})]})


def _review_note(calls, review):
    names = ", ".join(sorted({callers.label(call.source) for call in calls}))
    samples = len({call.sample_id for call in calls})
    what = "%d call(s) by %s in %d sample(s)" % (len(calls), names, samples)
    if review == MutationCall.IGNORED:
        return "Ignored %s." % what
    if review == MutationCall.KEPT:
        return "Kept %d mutation(s) that callers disagree about in %d sample(s)." % (
            len(calls), samples)
    return "Took back what was decided about %s." % what


def _carried(experiment, targets):
    """`{(sample id, mutation key)}` for what the target samples carry, whoever called it. A
    sample whose every call of a mutation is ignored does not carry it."""
    return {(sample_id, key) for (sample_id, key, _source), entries in
            history.live_state(experiment, sample_ids=list(targets)).items()
            if any(entry["snapshot"].get("review") != MutationCall.IGNORED for entry in entries)}


def _plan_copy(experiment, sources, targets, frequency=None):
    """Additions for copying each source call onto each target that lacks it, at the source
    call's frequency or at `frequency` when one is given.

    Returns `(additions, already)` -- the targets that were skipped at least once, by name. A
    count would say how many calls were not copied, which is not a number anybody can
    act on; the samples are, and they are what the page reports.
    """
    existing = _carried(experiment, targets)
    additions = []
    skipped = set()
    for call in sources:
        identity = history.mutation_identity(call.mutation)
        snapshot = dict(history.moved_snapshot(call), source=callers.MANUAL, review=None)
        if frequency is not None:
            snapshot["frequency"] = frequency
        for target_id in targets:
            key = (target_id, history.key_from_identity(identity))
            if key in existing:
                skipped.add(target_id)
                continue
            additions.append({
                "sample_id": target_id,
                "identity": identity,
                "snapshot": snapshot,
                "mutation": call.mutation,
                "call": None,
                "source_sample_id": call.sample_id,
            })
            # Keep the map current so copying two source rows that collapse to the same key
            # onto one target adds it once rather than twice.
            existing.add(key)
    return additions, [sample.label for target_id, sample in targets.items()
                       if target_id in skipped]


@require_POST
def mutation_add_apply(request):
    """Create one mutation and observe it in every selected sample.

    The mutation itself is minted by `history.apply_edits` through `_resolve_mutation`, which
    looks for it the way the importer does -- so adding a call another
    sample already carries links the existing row instead of forking it.
    """
    try:
        experiment = _experiment_for_write(request)
        target_ids = _int_list(request, "target_sample_ids")
        if not target_ids:
            raise EditorError("Select at least one sample to add it to.")

        mutation_type = (request.POST.get("mutation_type") or "").strip().upper()
        frequency = _frequency(request)

        reference_row = _reference_row(experiment)
        attributes, errors = validation.validate_record(
            request.POST, mutation_type,
            reference_row=reference_row,
            # A callable, not a value: loading parses the whole genome, and most types are
            # decided without ever reading a base.
            load_references=lambda: annotation.reference_sequences_for(experiment))
        if errors:
            raise EditorError("That mutation cannot be added as entered.", errors=errors)

        targets = {sample.id: sample for sample in
                   get_ordered_sample_dict(experiment.id, include_ancestor=True).values()
                   if sample.id in set(target_ids)}
        if not targets:
            raise EditorError("Those samples are not in this experiment.", status=404)

        genome_diff, allele_key = mutation_rows.place(
            experiment, record_builder.build_genome_diff(mutation_type, attributes))
        mutation_type = genome_diff["type"]
        annotated_record, _ = record_builder.annotate(genome_diff, experiment)
        identity = record_builder.build_identity(
            mutation_type, genome_diff, annotated_record, allele_key)
        _refuse_other_details(experiment, mutation_type, identity)
        call = record_builder.build_call(frequency)

        additions, already = _plan_add(experiment, identity, call, targets)
        edit_set = history.apply_edits(
            experiment, request.user, KIND_ADD, additions=additions,
            note="Added %s at %s:%s to %d sample(s)." % (
                mutation_type, genome_diff.get("seq_id"), genome_diff.get("position"),
                len(additions)))
    except EditorError as error:
        return _error_response(error)

    if edit_set is not None:
        # The promoted annotation columns are not part of the identity, so the row `apply_edits`
        # minted has them null until this runs -- and would render through the unannotated
        # fallback. Same call `gd_import` makes after its own lookup.
        mutation = edit_set.edits.first().mutation
        record_builder.apply_annotation(mutation, annotated_record)
        history.rebuild_after_edit(experiment)
    else:
        # Every chosen sample already carried it, so nothing was written -- but the row the
        # form described exists, and a caller linking something to "the mutation this added"
        # (a plugin resolving evidence against it) wants its id either way.
        mutation = mutation_rows.find(experiment, identity)

    logger.info("mutation added", extra=user_extra(request))
    return JsonResponse({"experiment_id": experiment.id,
                         "added": len(additions),
                         "already": already,
                         "mutation_id": mutation.pk if mutation is not None else None,
                         "edit_set_id": edit_set.pk if edit_set else None})


def _frequency(request):
    """The one frequency every selected sample's call gets."""
    raw = (request.POST.get("frequency") or "").strip()
    if not raw:
        return 1.0
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise EditorError("That mutation cannot be added as entered.",
                          errors={"frequency": "Must be a number between 0 and 1."})
    if not 0 < value <= 1:
        raise EditorError("That mutation cannot be added as entered.",
                          errors={"frequency": "Must be above 0 and at most 1. To say a sample does not "
                                               "have a mutation, remove it or ignore the call."})
    return value


def _plan_add(experiment, identity, call, targets):
    """One addition per target that does not already carry this mutation.

    Returns `(additions, already)`, the second being the skipped samples by name -- which is
    what somebody can act on, where a count of them is not.
    """
    existing = _carried(experiment, targets)
    key_part = history.key_from_identity(identity)

    additions = []
    already = []
    for target_id, sample in targets.items():
        if (target_id, key_part) in existing:
            already.append(sample.label)
            continue
        additions.append({
            "sample_id": target_id,
            "identity": identity,
            "snapshot": call,
            "mutation": None,          # -- minted by _resolve_mutation from the identity
            "call": None,
            "source_sample_id": None,  # -- nothing was copied; this is a new assertion
        })
    return additions, already


@require_POST
def mutation_edit_apply(request):
    """Edit a mutation, in every sample that carries it or in the ones chosen.

    Which of two paths runs is decided by two independent questions: does the whole set move,
    and do the new values already name a mutation this experiment has?

    - **The whole set, onto values nothing else holds.** `apply_mutation_edit` moves the row
      itself and its primary key never changes. Worth keeping wherever it can be kept:
      mutation ids are stored as bare integers, with no foreign key, in mutint-phylogeny's
      `branch_mutations` and in every exported CSV, and nothing refreshes them.
    - **Anything else.** The chosen calls move *off* their mutation and onto a
      different one -- the row already holding the new values, or a new row -- and the mutation
      they came off keeps whichever samples were not chosen. Correcting a call in three of
      eleven samples leaves two mutations behind, which is the point of being able to.

    A whole-set change onto values another mutation already has takes the second path too, and
    leaves the row it emptied in place rather than deleting it. That is the posture delete
    takes with a `Mutation` as well, and it is what lets a restore hand the calls back
    to the same primary key.
    """
    try:
        experiment = _experiment_for_write(request)
        mutation = _mutation_for_write(request, experiment)

        mutation_type = (request.POST.get("mutation_type") or "").strip().upper()
        reference_row = _reference_row(experiment)
        attributes, errors = validation.validate_record(
            request.POST, mutation_type,
            reference_row=reference_row,
            load_references=lambda: annotation.reference_sequences_for(experiment))
        if errors:
            raise EditorError("That mutation cannot be changed as entered.", errors=errors)

        genome_diff, allele_key = mutation_rows.place(
            experiment,
            record_builder.build_genome_diff(
                mutation_type,
                {**record_builder.carried_keys(mutation, mutation_type), **attributes}),
            unplaced_like=mutation)
        mutation_type = genome_diff["type"]
        annotated_record, _ = record_builder.annotate(genome_diff, experiment)
        identity = record_builder.build_identity(
            mutation_type, genome_diff, annotated_record, allele_key)

        _refuse_unchanged(mutation, identity)

        carrying = list(history.calls_for(experiment).filter(mutation=mutation))
        if not carrying:
            raise EditorError("No sample carries that mutation, so there is nothing to "
                              "change.", status=404)
        chosen = _chosen_calls(request, carrying)
        note = "Changed %s at %s:%s to %s at %s:%s in %d of %d sample(s)." % (
            mutation.mutation_type, mutation.seq_id, mutation.start_position,
            mutation_type, genome_diff.get("seq_id"), genome_diff.get("position"),
            len({call.sample_id for call in chosen}),
            len({call.sample_id for call in carrying}))

        if len(chosen) == len(carrying) and _existing_mutation(
                experiment, mutation, identity) is None:
            edit_set = history.apply_mutation_edit(
                experiment, request.user, mutation, identity, note=note)
            # The promoted annotation columns are not part of the identity, so
            # `apply_mutation_edit` left them describing the mutation as it was. Same call the
            # add path makes.
            record_builder.apply_annotation(mutation, annotated_record)
            landed_on, already = mutation, []
        else:
            _refuse_other_details(experiment, mutation_type, identity, editing=mutation)
            landed_on, created = history.mutation_for_identity(experiment, identity)
            edit_set, already = _move_calls(
                experiment, request.user, landed_on, identity, chosen, note)
            if created:
                record_builder.apply_annotation(landed_on, annotated_record)
            # `mutation` itself is deliberately not re-annotated on this path: it has not
            # changed. Its remaining samples still observe the call it always was.
    except EditorError as error:
        return _error_response(error)

    if edit_set is not None:
        history.rebuild_after_edit(experiment)
    logger.info("mutation changed", extra=user_extra(request))
    return JsonResponse({"experiment_id": experiment.id,
                         "mutation_id": landed_on.pk,
                         "samples": len({call.sample_id for call in chosen}),
                         "already": already,
                         "edit_set_id": edit_set.pk if edit_set else None})


def _chosen_calls(request, carrying):
    """The calls to change, named by `target_sample_ids` out of the ones carrying it.

    An absent or empty list means every carrying sample. That is what the page posted before
    it could pick a subset, so the endpoint's old contract still holds and a caller that does
    not care about samples need not learn about them.
    """
    wanted = _int_list(request, "target_sample_ids")
    if not wanted:
        return list(carrying)

    wanted = set(wanted)
    if wanted - {call.sample_id for call in carrying}:
        # Scoped to the samples carrying it for the reason `_mutation_for_page` scopes the
        # mutation to the experiment: a hand-typed id must not reach past what the page
        # offered. There is also nothing to change in a sample that does not carry it.
        raise EditorError("Those samples do not carry this mutation.", status=404)
    return [call for call in carrying
            if call.sample_id in wanted]


def _move_calls(experiment, user, target, identity, chosen, note):
    """Move `chosen` off the mutation they observe and onto `target`, as one edit set.

    Returns `(edit_set, already)` -- the samples that already carried `target`, by name.

    Such a sample gets the removal and no addition: afterwards it observes the mutation once
    rather than twice, keeping the frequency and read counts it already had rather than the
    ones it was carrying under the old call. That is the same choice `_plan_add` and
    `_plan_copy` make about a target that already has what is being put on it, and it is the
    one part of the result a person cannot read off the page, so it is named back to them.
    """
    sample_ids = [call.sample_id for call in chosen]
    present = history.live_state(experiment, sample_ids=sample_ids)
    names = {sample.id: sample.label
             for sample in get_ordered_sample_dict(experiment.id, include_ancestor=True).values()}

    additions = []
    already = []
    for call in chosen:
        snapshot = history.moved_snapshot(call)
        key = (call.sample_id, history.key_from_identity(identity),
               snapshot.get("source"))
        if present.get(key):
            already.append(call.sample_id)
            continue
        additions.append({
            "sample_id": call.sample_id,
            "identity": identity,
            "snapshot": snapshot,
            "mutation": target,
            "call": None,
            # Nothing was copied from a sibling: this is the sample's own call,
            # carried across to what it is now a call of.
            "source_sample_id": None,
        })

    edit_set = history.apply_edits(experiment, user, KIND_EDIT,
                                       removals=chosen, additions=additions, note=note,
                                       moves=[(call.sample_id, call.mutation_id, target.pk)
                                              for call in chosen])
    # Named in sample order, which is the order `names` is in, rather than in whatever order
    # the calls came back in.
    already = set(already)
    return edit_set, [name for sample_id, name in names.items() if sample_id in already]


def _mutation_for_write(request, experiment):
    try:
        return Mutation.objects.get(experiment=experiment,
                                    pk=request.POST.get("mutation_id"))
    except (Mutation.DoesNotExist, ValueError, TypeError):
        raise EditorError("That mutation is not in this experiment.", status=404)


def _refuse_unchanged(mutation, identity):
    """A change that changes nothing is refused rather than logged.

    Both halves matter: the key decides what the mutation *is*, and the stored
    record can move without them -- a MOB's `strand`, say -- which is a real change to what
    `to_gd_line()` writes even though the identity is the same.

    It compares the **record**, not the whole `supplemental_data` container. The question is
    whether this mutation changed; another component's key moving is not that, and reading
    the container would make an unrelated write look like an edit.
    """
    if (history.mutation_key(mutation) == history.key_from_identity(identity)
            and history.record_details(mutation.genome_diff)
                == history.record_details(history.genome_diff_from(identity))):
        raise EditorError("Those are the values it already has.")


def _refuse_other_details(experiment, mutation_type, identity, editing=None):
    """Refuse to put calls on a row that has these values but other optional keys.

    An AMP's `mediated` or a MOB's `ins_start` is in the record and not in the key, so
    the lookup would answer with the row already here and what was typed would be lost
    without a word. A row nothing observes any more simply takes the new record.

    `no_normalize` is no difference on another row: it only decided the position, and that is
    where the row is. On the row being edited (`editing`) it is the change that was asked for.
    """
    row = mutation_rows.find(experiment, identity)
    if row is None:
        return
    held = history.record_details(row.genome_diff)
    wanted = history.record_details(history.genome_diff_from(identity))
    differing = [field for field in validation.optional_field_names(mutation_type)
                 if held.get(field) != wanted.get(field)]
    if not differing:
        return
    if not row.mutationcall_set.exists():
        history.rewrite_record(row, identity)
        return
    if editing is None or row.pk != editing.pk:
        differing = [field for field in differing if field != "no_normalize"]
        if not differing:
            return
    raise EditorError(
        "This experiment already has this %s with different optional details, and one mutation "
        "holds one set of them. Edit it in every sample that carries it to change them."
        % mutation_type,
        errors={field: "It has %s." % (held.get(field) or "none") for field in differing})


def _existing_mutation(experiment, mutation, identity):
    """The row this experiment already has holding `identity`, or None.

    Only the branch above needs this, and only to answer "is there anything to join".
    `mutation` is excluded because a row is not something to join *itself* -- though `_refuse_unchanged` has
    already ruled that out by the time this runs.
    """
    row = mutation_rows.find(experiment, identity)
    return None if row is None or row.pk == mutation.pk else row


@require_POST
def mutation_restore(request):
    """Put the experiment, or chosen samples of it, back to an earlier point."""
    try:
        experiment = _experiment_for_write(request)

        raw = (request.POST.get("edit_set_id") or "").strip()
        edit_set = None
        if raw:
            edit_set = MutationEditSet.objects.filter(
                pk=raw, experiment=experiment).first()
            if edit_set is None:
                raise EditorError("That point is not in this experiment's history.",
                                  status=404)

        sample_ids = _int_list(request, "sample_ids") or None
        skipped = []
        edit = history.restore(experiment, request.user, edit_set, sample_ids,
                               skipped=skipped)
    except EditorError as error:
        return _error_response(error)

    logger.info("mutations restored", extra=user_extra(request))
    return JsonResponse({"experiment_id": experiment.id,
                         "edit_set_id": edit.pk if edit else None,
                         "changed": edit is not None,
                         "skipped": history.skipped_note(skipped) if skipped else ""})
