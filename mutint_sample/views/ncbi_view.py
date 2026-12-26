"""One mutation drawn in NCBI's annotation, by NCBI's own Sequence Viewer.

The companion to `browse.py`. That page shows a mutation as *reads* -- the sample's own
pileup against the reference the experiment was called on. This one shows it as a *locus*:
the genes, operons and features NCBI curates around it, which the stored GFF3 gene track
cannot supply because it only carries what breseq's reference happened to annotate.

A **Mutation** is the handle here rather than a MutationCall, which is the one structural
difference from browse. That page needs a sample because it draws that sample's reads; this
one draws no sample data at all, and the Reference Seq cell it is reached from is a property
of the mutation's row rather than of any column. `sample_id` is accepted and used only to keep
the way back pointing at the sample somebody came from.

Nothing is drawn until the contig has been verified against NCBI -- see `mutint_sample.ncbi`. The
whole risk this page carries is that a near-miss accession renders a completely convincing
picture of the wrong gene, so an unverified contig gets an explanation and no viewer.
"""

import json
import logging

from django.http import Http404, HttpResponse, JsonResponse
from django.template import loader
from django.views.decorators.http import require_POST

from mutint_common.util import get_user_context
from mutint_experiment.models import Experiment
from mutint_experiment.permissions import (
    accessible_projects, can_edit_experiment, can_view_project,
)
from mutint_experiment.roles import ROLE_WRITE
from mutint_import import (accessions, import_lock, ncbi_fetch, organism, reference_export,
                           reference_roles, reference_topology)
from mutint_sample import ncbi
from mutint_sample.breseq_report import build_rows, is_mixed
from mutint_sample.locus import buffered_extent, mutation_extent
from mutint_sample.views.common import get_experiment, no_experiment_selected
from mutint_sample.merged_calls import counted_calls
from mutint_sample.models import (DatabaseSequenceLink, ReferenceSequences, Mutation,
                                 MutationCall)

logger = logging.getLogger(__name__)

#: The marker drawn over the mutation's own extent, as RGB without a leading '#'. Red, to
#: read as "this is the thing you came to look at" against NCBI's own blue-gray feature
#: colors rather than blending into them.
MARKER_COLOR = "cc0000"


def ncbi_view(request):
    """The NCBI Sequence Viewer at one mutation's locus."""
    try:
        mutation = (Mutation.objects
                    .select_related("experiment")
                    .get(pk=request.GET.get("mutation_id")))
    except (Mutation.DoesNotExist, ValueError, TypeError):
        raise Http404("No such mutation.")

    experiment = mutation.experiment
    if not _may_view(request.user, experiment):
        return HttpResponse(
            loader.get_template("403.html").render(get_user_context(request.user), request),
            status=403)

    contig = ncbi.contig_entry(experiment, mutation.seq_id)
    record = ncbi.record_for(contig["sha256"]) if contig else None

    context = get_user_context(request.user)
    if experiment is not None:
        context.update(experiment.experiment_context())
    context.update({
        "title": "%s %s:%s" % (experiment.name if experiment is not None else "Mutation",
                               mutation.seq_id, mutation.start_position),
        "template_header": "Reference annotation",
        "mutation": mutation,
        "contig_name": mutation.seq_id or "",
        # For the way back to the sample somebody arrived from, when they arrived from one.
        "sample_id": _sample_id(request),
        # breseq's own row, as browse does, so the page states which mutation it is showing
        # in the same words every other table uses.
        "rows": build_rows([_any_call(mutation)]) if _any_call(mutation) else [],
        "is_mixed": False,
        # Every state the template renders is decided here rather than in the template, so
        # the reasons stay beside the data that determines them.
        "has_reference": contig is not None,
        "record": record,
        "status": record.status if record else DatabaseSequenceLink.UNCHECKED,
        "detail": record.detail if record else "",
        "accession": record.accession if record else "",
        "is_verified": bool(record and record.is_verified),
        "may_check": _may_check(request.user, experiment),
        "sviewer": _sviewer_params(mutation, contig, record),
    })

    template = loader.get_template("ncbi/ncbi_view.html")
    return HttpResponse(template.render(context, request), content_type="text/html")


@require_POST
def ncbi_match(request):
    """Match NCBI records against the experiment's reference, by sequence.

    Takes JSON -- `{"experiment_id": n, "accessions": "NC_000913.3 GCF_000005845.2"}` --
    and is keyed on the experiment rather than on a contig, because the person need not
    know which record is which contig: an assembly accession is every sequence NCBI lists
    for it, and `ncbi.match_records` finds the contigs whose bases those records are. A
    contig that no record matches stays as it was; nothing is written for it.

    Gated on `can_edit_experiment`, not `can_edit_project`: this writes, and a predicate
    handed the project cannot see the lock that lives on the experiment. The resolve sits
    after that gate, or the endpoint is an open relay to NCBI for anybody signed in.
    """
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "Expected a JSON body."}, status=400)
    if not isinstance(payload, dict):
        return JsonResponse({"error": "Expected a JSON object."}, status=400)

    try:
        experiment = Experiment.objects.get(pk=payload.get("experiment_id"))
    except (Experiment.DoesNotExist, ValueError, TypeError):
        raise Http404("No such experiment.")

    if not _may_view(request.user, experiment):
        return JsonResponse({"error": "You do not have access to this experiment."}, status=403)
    if not _may_check(request.user, experiment):
        return JsonResponse(
            {"error": "You need write access to this experiment, and it must not be locked."},
            status=403)

    try:
        tokens = accessions.parse(str(payload.get("accessions") or ""))
    except accessions.AccessionError as error:
        return JsonResponse({"error": str(error)}, status=400)
    if not tokens:
        return JsonResponse({"error": "Enter one or more NCBI accessions."}, status=400)
    # An assembly accession has something to do even when every sequence is already matched:
    # it can say which assembly those matched sequences belong to.
    names_assembly = any(accessions.kind(token) == accessions.ASSEMBLY for token in tokens)
    if not (_has_matchable(ncbi.contig_states(experiment))
            or (names_assembly and _lacks_assembly(experiment))):
        return JsonResponse(
            {"error": "Every sequence that can be checked is already matched."}, status=400)

    try:
        plans = ncbi_fetch.resolve(tokens, check_ceiling=False)
    except ncbi_fetch.FetchError as error:
        return JsonResponse({"error": str(error)}, status=400)
    records = [record for plan in plans for record in plan.records]

    result = ncbi.match_records(experiment, records, user=request.user)
    # After the match, so a contig matched a moment ago counts as well as one matched before.
    result["assemblies"] = []
    for plan in plans:
        if plan.assembly:
            seq_ids = ncbi.record_assembly(experiment, plan.assembly, plan.records,
                                           user=request.user)
            if seq_ids:
                result["assemblies"].append({"accession": plan.assembly["accession"],
                                             "seq_ids": seq_ids})
    organism.fill(experiment, user=request.user)
    result["message"] = _match_message(result)
    return JsonResponse(result)


def _has_matchable(contigs):
    """Some contig could still be matched to a nucleotide record."""
    return any(contig["checkable"] and not contig["is_verified"] for contig in contigs)


def _lacks_assembly(experiment):
    """Some confirmed contig is not yet known to belong to any assembly."""
    in_assembly = {seq_id for assembly in ncbi.assemblies_for(experiment)
                   for seq_id in assembly["seq_ids"]}
    return bool(ncbi.verified_contig_names(experiment) - in_assembly)


def _match_message(result):
    """One sentence saying what the match did, composed here so the page and the mutation
    page cannot word it differently."""
    matched = result["matched"]
    unmatched = result["unmatched"]
    assemblies = result.get("assemblies") or []
    parts = []
    if matched:
        parts.append("Matched %s." % ", ".join(
            "%s to %s" % (hit["seq_id"], hit["accession"]) for hit in matched))
    elif not assemblies:
        parts.append("None of the records is the same length and sequence as an "
                     "unmatched sequence of this reference.")
    for assembly in assemblies:
        parts.append("%s %s part of assembly %s." % (
            ", ".join(assembly["seq_ids"]),
            "is" if len(assembly["seq_ids"]) == 1 else "are", assembly["accession"]))
    if unmatched:
        parts.append("%d sequence%s still unmatched: %s."
                     % (len(unmatched), "" if len(unmatched) == 1 else "s",
                        ", ".join(unmatched)))
    parts.extend(result["errors"])
    return " ".join(parts)


@require_POST
def reference_topology_set(request):
    """Set, or clear, whether one or more contigs of an experiment's reference are circular.

    Takes JSON -- `{"experiment_id": n, "seq_ids": [...], "circular": true|false|null}` --
    over the same checked rows as `reference_roles_set`, for the same reason. A null
    `circular` clears the answer, putting those contigs back on the default the page marks
    *suggested*.

    Unlike a role, topology is also in the stored GFF3, which `set_topology` rewrites; the
    import lock is held for that write, as any writer of the store holds it, and refused
    with a 409 rather than waited for. See `mutint_import.reference_topology`.
    """
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "Expected a JSON body."}, status=400)
    if not isinstance(payload, dict):
        return JsonResponse({"error": "Expected a JSON object."}, status=400)

    try:
        experiment = Experiment.objects.get(pk=payload.get("experiment_id"))
    except (Experiment.DoesNotExist, ValueError, TypeError):
        raise Http404("No such experiment.")

    if not _may_view(request.user, experiment):
        return JsonResponse({"error": "You do not have access to this experiment."}, status=403)
    if not _may_check(request.user, experiment):
        return JsonResponse(
            {"error": "You need write access to this experiment, and it must not be locked."},
            status=403)

    seq_ids = payload.get("seq_ids")
    if not isinstance(seq_ids, list) or not seq_ids:
        return JsonResponse({"error": "Select at least one sequence."}, status=400)
    seq_ids = [str(seq_id) for seq_id in seq_ids]

    try:
        circular = reference_topology.parse(payload.get("circular"))
    except ValueError as error:
        return JsonResponse({"error": str(error)}, status=400)

    try:
        with import_lock.hold():
            changed = reference_topology.set_topology(
                experiment, {seq_id: circular for seq_id in seq_ids})
    except import_lock.ImportInProgress as error:
        return JsonResponse({"error": str(error)}, status=409)
    return JsonResponse({"changed": changed})


@require_POST
def reference_roles_set(request):
    """Set, or clear, the breseq role of one or more contigs of an experiment's reference.

    Takes JSON -- `{"experiment_id": n, "seq_ids": [...], "role": "contig"|null}` -- because
    the control is a bulk one over the checkboxes the page already has, and those carry
    `form="reference-download"`: an input may belong to only one form, so a second `<form>`
    over them is not expressible and the page gathers them in script instead.

    A null `role` clears the override, putting those contigs back on the name-based
    suggestion. That is a real operation rather than a tidy-up: it is how somebody undoes a
    mistake without having to know what the suggestion would have been.

    Gated on `can_edit_experiment`, like `ncbi_match` and for the same reason -- it writes,
    and a predicate handed the project cannot see the lock that lives on the experiment.
    The write is genuinely **shared**: it changes the command line of every future breseq
    run in this experiment, which is as shared as a write gets.

    It asks for no rebuild and no reannotation: see `mutint_import.reference_roles`.
    """
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "Expected a JSON body."}, status=400)
    if not isinstance(payload, dict):
        return JsonResponse({"error": "Expected a JSON object."}, status=400)

    try:
        experiment = Experiment.objects.get(pk=payload.get("experiment_id"))
    except (Experiment.DoesNotExist, ValueError, TypeError):
        raise Http404("No such experiment.")

    if not _may_view(request.user, experiment):
        return JsonResponse({"error": "You do not have access to this experiment."}, status=403)
    if not _may_check(request.user, experiment):
        return JsonResponse(
            {"error": "You need write access to this experiment, and it must not be locked."},
            status=403)

    seq_ids = payload.get("seq_ids")
    if not isinstance(seq_ids, list) or not seq_ids:
        return JsonResponse({"error": "Select at least one sequence."}, status=400)
    seq_ids = [str(seq_id) for seq_id in seq_ids]

    raw_role = payload.get("role")
    if raw_role is None:
        role = None
    else:
        role = reference_roles.normalize_role(raw_role)
        if role is None:
            return JsonResponse(
                {"error": "%s is not a reference role." % raw_role}, status=400)

    changed = reference_roles.set_roles(experiment, {seq_id: role for seq_id in seq_ids})
    return JsonResponse({
        "changed": changed,
        "grouping": reference_roles.describe(experiment),
    })


def _may_view(user, experiment):
    """Same rule as browse and the alignment routes -- deliberately not a second one."""
    project = getattr(experiment, "project", None)
    if project is None:
        return True
    return can_view_project(user, project)


def _may_check(user, experiment):
    """Who may state an accession. Lock-aware, because this writes."""
    if experiment is None:
        return False
    return can_edit_experiment(user, experiment)


def _sample_id(request):
    try:
        return int(request.GET.get("sample_id"))
    except (TypeError, ValueError):
        return None


def _any_call(mutation):
    """One call of this mutation, purely so the row can be rendered.

    The page is about the mutation rather than about a sample, but `build_rows` describes
    calls -- so any of them will render the same mutation columns. Deliberately not
    the sample from `sample_id`: the row must read identically however the page was reached.
    """
    calls = MutationCall.objects.filter(mutation=mutation)
    return (counted_calls(calls).select_related("mutation", "sample").order_by("pk").first()
            or calls.select_related("mutation", "sample").order_by("pk").first())


def _sviewer_params(mutation, contig, record):
    """The embedding parameters, or None when there is nothing verified to draw.

    Built here rather than in the template so the coordinate arithmetic sits beside the
    interval rule it uses. Both `v=` and `mk=` are 1-based inclusive, as GenomeDiff positions
    are, so no conversion happens anywhere -- an off-by-one here is invisible and would point
    at the neighbouring base.
    """
    if not (record and record.is_verified and contig):
        return None

    start, end = mutation_extent(mutation)
    low, high = buffered_extent(mutation, contig_length=contig["length"])
    label = "%s %s" % (mutation.mutation_type or "mutation", mutation.sequence_change or "")

    return {
        "id": record.accession,
        "view": "%d:%d" % (low, high),
        # position|name|color. The name is sanitised because a sequence change can carry
        # the delimiters this syntax is built from.
        "marker": "%d:%d|%s|%s" % (start, end, _marker_label(label), MARKER_COLOR),
        "start": start,
        "end": end,
    }


def _marker_label(text):
    """A marker name safe to put in NCBI's `mk=` syntax.

    `|` separates the marker's fields and `,` separates markers, so a sequence change
    containing either would silently produce a different marker than intended -- or none.
    The delimiters are written literally into the href rather than percent-encoded, which is
    what makes this sanitising load-bearing rather than belt-and-braces: it is the only thing
    standing between a mutation's own text and NCBI's parameter syntax.
    """
    cleaned = (text or "").strip()
    for character in ("|", ",", "!", ":", "&", "<", ">", '"', "'", "#", "%", "+", "="):
        cleaned = cleaned.replace(character, " ")
    # Underscores rather than spaces: this ends up inside an href written without
    # percent-encoding, and a raw space there is left to the browser to normalize.
    return "_".join(cleaned.split())[:60] or "mutation"


def reference_view(request):
    """What reference genome an experiment is called against, and what NCBI record each
    contig is.

    Nothing in the product showed this before: the Add Data page knew only whether a
    reference existed, as a yes/no, and the contigs, their lengths, the names they used to
    have and whether any of them had been matched to NCBI were visible nowhere at all.

    It is also where an accession is *stated*, and that is the reason this page exists rather
    than the form living only on the mutation page. An accession belongs to the reference,
    not to any one mutation -- and a form reachable only from a link that appears once the
    work is already done is a form nobody can reach the first time.
    """
    context = get_user_context(request.user)
    try:
        experiment = get_experiment(request)
    except Experiment.DoesNotExist:
        return no_experiment_selected(request, context, logger, "reference genome")

    contigs = ncbi.contig_states(experiment)
    context.update(experiment.experiment_context())
    context.update({
        "title": "%s reference" % experiment.name,
        "template_header": "Reference",
        "contigs": contigs,
        "has_reference": bool(contigs),
        "total_length": format(sum(contig["length"] for contig in contigs), ",d"),
        "verified_count": sum(1 for contig in contigs if contig["is_verified"]),
        "may_check": _may_check(request.user, experiment),
        # The match box is offered only while it has something to do: a contig that could
        # still be matched, or a confirmed one whose assembly nobody has named yet. Once
        # neither is true the endpoint refuses, and a box it would refuse is a dead end.
        "has_matchable": _has_matchable(contigs) or _lacks_assembly(experiment),
        # Which of the two the box is for. With every contig matched it can only name the
        # assembly they belong to, and says so rather than asking for a record to match.
        "assembly_only": not _has_matchable(contigs),
        "assemblies": ncbi.assemblies_for(experiment),
        "topologies": [{"key": "circular", "label": reference_topology.LABELS[True]},
                       {"key": "linear", "label": reference_topology.LABELS[False]}],
        # One vocabulary for the Role column's menu and for what the endpoint accepts, so
        # the page cannot offer a role the server would refuse -- the rule the download
        # menu already follows.
        "roles": [{"key": role,
                   "label": reference_roles.ROLE_LABELS[role],
                   "description": reference_roles.ROLE_DESCRIPTIONS[role]}
                  for role in reference_roles.ROLES],
        # The download row's menu is rendered from the table the endpoint dispatches on,
        # so the page cannot offer a format the endpoint would refuse.
        "download_formats": list(reference_export.FORMATS.values()),
        "default_format": reference_export.DEFAULT_FORMAT,
        "can_create_experiment": _may_create_experiment(request.user),
    })

    template = loader.get_template("ncbi/reference.html")
    return HttpResponse(template.render(context, request), content_type="text/html")


def _may_create_experiment(user):
    """Whether this reader has anywhere to create an experiment, for the shortcut button.

    Deliberately **not** `may_check`, which asks about write access to *this* experiment and
    its lock. What the button needs is a project to create under -- an anonymous reader of a
    public project can read this page and would meet a 403 on `/experiment/new/`, and a
    control whose every use the server refuses is a dead end dressed up as an action.
    """
    return bool(user.is_authenticated
                and accessible_projects(user, ROLE_WRITE).exists())
