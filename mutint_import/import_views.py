"""The Import data page: one place to put anything into an experiment, one tab per way in.

It was the Import data page, with a dropdown of import types. The dropdown is a strip of tabs now,
from `mutint_common.import_tab_registry`: core registers one per type it ships, and a plugin
registers its own -- which may be a page of its own that wears the same strip, the way
mutint-breseq's Run breseq does. `?tab=` names the tab; without one the first is shown.

The page is scoped to one experiment by primary key, and what you drop on a tab is
classified against that tab's type alone -- so a plugin's import type is reachable here, and
in auto-detect, without this module knowing it exists. It replaced the two-page flow
(`/import/reference/` then `/import/`) and the ordering rule that went with it.
"""

import logging
import re

from django.http import Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_POST

from mutint_common.annotator_registry import (
    AnnotatorOptionsInvalid,
    NoReference,
    clean_selections,
    render_annotator_panels,
    run_annotators,
)
from mutint_common.import_registry import get_import_types, get_import_types_for
from mutint_sample import callers
from mutint_import.annotation_status import status_for
from mutint_common.import_tab_registry import get_import_tabs
from mutint_import.templatetags.import_tabs import remembered_tab
from mutint_common.util import get_user_context
from mutint_experiment.models import Experiment
from mutint_experiment.permissions import can_edit_experiment, experiment_lock_refusal

logger = logging.getLogger("mutint_import.add_views")


#: What a prefilled accession may be made of. Letters, digits, and the punctuation the box
#: itself documents -- `NC_000913.3`, `GCF_000005845.2`, several of them separated by commas,
#: spaces or newlines.
_ACCESSION_PREFILL = re.compile(r"^[A-Za-z0-9._,\s-]+$")

#: Longer than any plausible list of accessions somebody linked to, and short enough that
#: nothing worth reading is lost by refusing it.
_ACCESSION_PREFILL_MAX = 200


def accession_prefill(raw):
    """A `?accession=` value fit to put in the box, or "".

    **Refuse, never repair**, which is the whole rule. Stripping the characters it does not
    like out of `NC_0009<13.3` would leave `NC_000913.3` -- a string that still looks like an
    accession and downloads a genome nobody asked for. An empty box is a visible nothing, and
    the person retypes it.

    The character class is **not** the security control and must not be widened on the grounds
    that something else is. The value is rendered into a `<textarea>` through the template, so
    Django's autoescaping is what makes it safe; this rule is about honesty -- a prefilled box
    should hold something that could be an accession, or nothing at all.
    """
    value = (raw or "").strip()
    if not value or len(value) > _ACCESSION_PREFILL_MAX:
        return ""
    return value if _ACCESSION_PREFILL.match(value) else ""


@ensure_csrf_cookie
def import_view(request):
    """GET renders the drop page for `?experiment_id=<pk>`, on the tab `?tab=` names.

    Always scoped to one experiment; there is no unscoped form of this page. Without a
    usable id it is a 404, and so is a tab nothing registered.

    There is no POST here: uploads go through the chunked session endpoints, which is what
    lets a multi-GB drop work at all.
    """
    experiment_id = request.GET.get("experiment_id")
    try:
        experiment = Experiment.objects.get(pk=experiment_id)
    except (Experiment.DoesNotExist, ValueError, TypeError):
        # There used to be an explanatory page here, reached from an "Add data" sidebar
        # entry. Both are gone: the only way in is an experiment's own Import data button,
        # so arriving without a usable id now means a stale link, not a user who took a
        # wrong turn in the nav.
        raise Http404("No such experiment.")

    if not can_edit_experiment(request.user, experiment):
        return render(request, "403.html", get_user_context(request.user), status=403)

    has_reference = _has_reference(experiment)

    tabs = get_import_tabs(experiment.id)
    type_tabs = [tab for tab in tabs if tab["import_types"]]
    if not type_tabs:
        raise Http404("There is nothing this experiment can import.")
    wanted = request.GET.get("tab")
    if wanted is None:
        # No tab named, so open the one this reader used last -- including a plugin's, which
        # is a page of its own and therefore a redirect rather than a selection. Only ever on
        # a bare visit: a link that names a tab always wins, so nothing a person clicks can be
        # overridden by what they did yesterday.
        remembered = remembered_tab(request.user)
        if remembered and remembered != (type_tabs[0]["key"] if type_tabs else None):
            elsewhere = next((tab for tab in tabs
                              if tab["key"] == remembered and not tab["import_types"]), None)
            if elsewhere is not None:
                return HttpResponseRedirect(elsewhere["url"])
            wanted = remembered
    # **A tab that is no longer on the strip falls back to the first one** rather than 404ing.
    # Reference Sequence and Update Annotation each exist in only one of two states now, so a
    # bookmark or a browser's back button holds a `?tab=` that stops being valid the moment a
    # reference is established -- which is a normal thing to happen, not a broken link. The
    # same fallback covers a remembered tab that has since left the strip.
    active = next((tab for tab in type_tabs if tab["key"] == wanted), type_tabs[0])

    # The tab's first type the experiment can run now; failing that, its first type and
    # why not -- said on the tab rather than by hiding it. The dropdown used to leave a
    # type out; a tab you can see that tells you what it is waiting for is the better way
    # to say the same thing. Reference Sequence is the tab this exists for: `reference`
    # before there is one, `replace_annotation` after.
    by_name = {t["name"]: t for t in get_import_types()}
    offered_names = {t["name"] for t in get_import_types_for(has_reference)}
    names = [name for name in active["import_types"] if name in by_name]
    if not names:
        raise Http404("No such import type.")
    chosen = next((name for name in names if name in offered_names), names[0])
    import_type = by_name[chosen]
    offered = chosen in offered_names
    if offered:
        reason = ""
    elif import_type["only_without_reference"]:
        reason = ("This experiment already has a reference genome. Swapping in a "
                  "different genome is deliberately shell-only.")
    else:
        reason = ("This needs the experiment to have a reference genome first. Drop one "
                  "(GenBank, GFF3 or FASTA) on the Reference Sequence tab, or import a "
                  "Results Folder that includes a reference genome.")

    # The registered reference annotators' panels, on a tab whose handler says it establishes
    # or updates the reference -- a fact about the handler, so a plugin's reference-establishing
    # type gets them without this view naming it. On demand only once there is a reference to
    # run against, which is exactly the Update Annotation moment: `reference` is offered only
    # without one.
    annotator_panels = (render_annotator_panels(experiment, request)
                        if offered and import_type.get("annotators") else [])

    context = get_user_context(request.user)
    context.update(experiment.experiment_context())
    context.update({
        "experiment": experiment,
        "experiment_id": experiment.id,
        "active_tab": active["key"],
        "import_type": import_type,
        "offered": offered,
        "reason": reason,
        "annotator_panels": annotator_panels,
        "annotators_on_demand": bool(annotator_panels) and has_reference,
        # Arrives in the URL, from a page that worked an accession out and handed it over --
        # mutint-refsniff's Identify Reference from Reads is the first. It fills the box and
        # nothing else: the person still presses Import, on the tab where the annotators are.
        "accession_prefill": accession_prefill(request.GET.get("accession")),
        # Also handed to `{% import_tabs %}`, which draws the panel; this copy is for the
        # page's own script, which reads the same answer to decide whether Import is on.
        "annotation_status": status_for(experiment, request.user),
        # The chosen type alone, scoped here rather than in the template so the page and
        # the JSON it classifies a drop with cannot disagree. `/import/types/` stays
        # unscoped -- it has no experiment to scope by, and the handlers enforce their
        # requirements anyway.
        "import_types": [import_type] if offered else [],
        # The unscoped registry as well, for one job only: naming the type a stray file in
        # the drop belongs to. That answer has to be able to name a type this experiment
        # cannot use yet -- "these look like GenomeDiff mutations, which needs a reference
        # first" is the whole point -- and the scoped list by construction cannot.
        "known_callers": callers.named(),
        "all_import_types": get_import_types(),
        "has_reference": has_reference,
    })
    return render(request, "import/import.html", context)


def import_types_view(request):
    """The registry, as JSON. Lets the page classify a drop before uploading anything."""
    return JsonResponse({"types": get_import_types()})


def _has_reference(experiment):
    from mutint_import.reference_store import has_reference

    return has_reference(experiment)


@require_POST
def annotate_view(request):
    """Run the ticked reference annotators against the experiment's stored reference.

    The **Run annotators** button on the Update Annotation tab: nothing is uploaded, so there
    is no session -- the body is `{experiment_id, annotators}` with the same `annotators`
    shape the finalize path takes. Gated like a finalize: `can_edit_experiment`, since what an
    annotator installs is a shared annotation, with the lock's own sentence when that is the
    reason. Holds the import lock while they run, the way `finalize_upload` does -- an
    annotator that runs inline re-annotates every mutation and rebuilds derived data, which is
    an import-class write -- and answers 409 rather than waiting, for the same reason.
    """
    import json

    from mutint_import import import_lock
    from mutint_import.import_lock import ImportInProgress

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}") or {}
    except ValueError:
        payload = {}

    try:
        experiment = Experiment.objects.get(pk=payload.get("experiment_id"))
    except (Experiment.DoesNotExist, ValueError, TypeError):
        return JsonResponse({"error": "Unknown experiment."}, status=404)
    if not can_edit_experiment(request.user, experiment):
        return JsonResponse(
            {"error": experiment_lock_refusal(experiment)
                      or "You cannot add data to this experiment."}, status=403)

    try:
        selections = clean_selections(payload.get("annotators") or {})
    except AnnotatorOptionsInvalid as refusal:
        return JsonResponse({"error": str(refusal)}, status=400)
    if not selections:
        return JsonResponse({"error": "Tick at least one annotator to run."}, status=400)

    try:
        import_lock.acquire()
    except ImportInProgress as busy:
        return JsonResponse({"error": str(busy)}, status=409)
    try:
        rows = run_annotators(experiment, selections, request.user)
    except NoReference as refusal:
        return JsonResponse({"error": str(refusal)}, status=409)
    finally:
        import_lock.release()

    return JsonResponse({"experiment_id": experiment.id, "experiment": experiment.name,
                         "annotators": rows})



def annotator_status_view(request):
    """`GET /import/annotators/status?experiment_id=<pk>` -- what the panel polls.

    Gated exactly as `annotate_view` is, on `can_edit_experiment` with the lock's own
    sentence, and for the same reason: this explains a control that only somebody who can
    import is shown, and a reader who cannot import never sees the page it sits on.

    `no-store`, for the reason `job_log_tail` gives -- a polled URL a proxy may cache is a
    panel that freezes for one reader and for nobody else, which is the shape of bug that gets
    blamed on the queue.
    """
    try:
        experiment = Experiment.objects.get(pk=request.GET.get("experiment_id"))
    except (Experiment.DoesNotExist, ValueError, TypeError):
        return JsonResponse({"error": "Unknown experiment."}, status=404)
    if not can_edit_experiment(request.user, experiment):
        return JsonResponse(
            {"error": experiment_lock_refusal(experiment)
                      or "You cannot add data to this experiment."}, status=403)

    response = JsonResponse(status_for(experiment, request.user))
    response["Cache-Control"] = "no-store"
    return response
