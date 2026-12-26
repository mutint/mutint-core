"""Genome browser for one mutation in one sample.

Reached from a frequency cell in the mutation table, which is exactly that pair -- so an
`MutationCall` carries both the locus (via `mutation`) and the alignment (via
`sample`), and `?mutation_call_id=` is how every link here is written.

It is not the only way in any more. Clicking a mutation on the Mutations track switches the
page to it, and that track draws every mutation in the *experiment* -- including ones the
sample on screen does not call, which have no MutationCall to name. `_resolve` takes
`?mutation_id=&sample_id=` for those, and `browse_at` is what the click actually calls.

The files themselves come from `mutint_sample.views.alignments`, which serves BAM/BAI and the
reference by primary key with HTTP range support. This view contributes no file access of its
own; it renders the configuration igv.js needs to fetch them.
"""

import logging

from django.http import Http404, HttpResponse, JsonResponse
from django.template import loader
from django.urls import reverse
from django.utils.http import urlencode

from mutint_common.util import get_user_context
from mutint_experiment.permissions import can_view_project
from mutint_sample.breseq_report import build_rows, is_mixed
from mutint_import.annotate.annotator import mutation_interval
from mutint_sample.locus import LOCUS_BUFFER_BASES, format_locus, mutation_extent, parse_locus
from mutint_sample.tracks import MUTATION_TRACK_ID, database_tracks
from mutint_experiment.caller_policy import not_counted
from mutint_sample import agreement, callers
from mutint_sample.merged_calls import calls_by_caller, counting_calls
from mutint_sample.models import (ReferenceSequences, Mutation, MutationCall,
                              Sample)
from mutint_sample.util import get_mutation_call_queryset, get_ordered_sample_queryset
from mutint_experiment import paths

logger = logging.getLogger(__name__)


def _resolve(request):
    """`(sample, mutation, observed)` from either spelling of this page's address.

    Two spellings, because the page is about a mutation *in a sample* and only one of those
    pairs is always a stored row:

    - `?mutation_call_id=` -- an `MutationCall`, and what every link into this page uses.
    - `?mutation_id=&sample_id=` -- a mutation and a sample named separately, which is the
      only way to address a mutation the sample does **not** call. Clicking a feature on the
      Mutations track reaches exactly that: the track draws every mutation in the experiment,
      and the sample whose reads are on screen carries only some of them.

    `observed` is None in that last case, and callers hand `_row_call` an unsaved
    instance rather than growing a second rendering path -- see there.

    The pair is checked to be one experiment's. Two ids arrive from the client and nothing
    else stops a mutation from one experiment being asked for beside a sample from another,
    which would render a row about a locus the reads cannot contain.
    """
    call_id = request.GET.get("mutation_call_id")
    if request.GET.get("locus") and not call_id and not request.GET.get("mutation_id"):
        # The third spelling: a *position* in a sample rather than a mutation in one. What
        # a link from evidence no mutation accounts for needs -- there is no row to name,
        # only where in the reads to look. Mutation and call are both None, and the page
        # draws no row at the top.
        try:
            sample = (Sample.objects
                      .select_related(paths.to_experiment())
                      .get(pk=request.GET.get("sample_id")))
        except (Sample.DoesNotExist, ValueError, TypeError):
            raise Http404("No such sample.")
        return sample, None, None

    if call_id:
        try:
            call = (MutationCall.objects
                        .select_related("mutation", "sample")
                        .get(pk=call_id))
        except (MutationCall.DoesNotExist, ValueError, TypeError):
            raise Http404("No such mutation call.")
        if call.sample is None:
            raise Http404("This mutation is not attached to a sample.")
        return call.sample, call.mutation, call

    try:
        # `experiment` is a property over time_point -> population, not a
        # column, so the chain is named the way `mutint_sample.util` names it.
        sample = (Sample.objects
                 .select_related(paths.to_experiment())
                 .get(pk=request.GET.get("sample_id")))
        mutation = Mutation.objects.get(pk=request.GET.get("mutation_id"))
    except (Sample.DoesNotExist, Mutation.DoesNotExist, ValueError, TypeError):
        raise Http404("No such mutation or sample.")

    # Reached through the calls rather than through `Mutation.experiment`, which
    # may be null -- an unscoped mutation nothing can grant against -- and would refuse
    # a mutation this experiment plainly observes. `get_mutation_call_queryset` is the
    # shared spelling of "observed in this experiment".
    #
    # Deliberately the *raw* queryset, so what is accepted is a superset of what the Mutations
    # track draws: the track subtracts the ancestor, while this page shows an ancestral
    # mutation quite happily when a table links to one. Being stricter here would refuse an
    # address the rest of the product hands out.
    if not get_mutation_call_queryset(
            sample.experiment.id).filter(mutation=mutation).exists():
        raise Http404("That mutation is not in this sample's experiment.")

    return sample, mutation, next(
        (call for call in calls_by_caller(sample.pk, mutation.pk) if call.counts), None)


def _callers(sample, mutation):
    """What each caller says of the mutation in the sample, where several were run on it or
    several found it: `{found: [{caller, position, frequency, state}], silent, unable,
    not_run}`, else None.

    Each gives its own position, which is where its reads show the gap: an indel in a repeat
    is one mutation wherever in the repeat it is written. `not_run` is the callers run on some
    other sample of the experiment.
    """
    if sample is None or mutation is None:
        return None
    left_out = set(not_counted(sample.experiment))
    run = agreement.callers_run([sample.pk]).get(sample.pk, [])
    calls = [call for call in calls_by_caller(sample.pk, mutation.pk) if call.present]
    if len(set(run) | {call.source for call in calls}) < 2:
        return None
    caller_of = {one.name: one.caller for one in sample.call_sets.all()}
    found = {caller_of.get(call.source, callers.MANUAL) for call in calls}
    able = agreement.able_to_report(run, mutation.mutation_type, mutation.feature_length,
                                    mutation.sequence_change)

    def names(keys):
        return callers.label_list([key for key in keys if key not in left_out])

    return {
        "found": [{
            "caller": callers.label(call.source),
            "position": call.genome_diff.get("position") or mutation.start_position,
            "frequency": None if call.frequency is None else 100 * call.frequency,
            "state": ("ignored" if call.review == MutationCall.IGNORED else
                      "not counted" if not call.counts else ""),
        } for call in calls],
        "silent": names(key for key in run if key in able and key not in found),
        "unable": names(key for key in run if key not in able and key not in found),
        "not_run": names(key for key in agreement.callers_of(sample.experiment)
                         if key not in run and key not in found),
    }


def _row_call(sample, mutation, call):
    """What `build_rows` is handed, which is a MutationCall even when there is none.

    A mutation the sample does not call has no row to show, and an **unsaved**
    `MutationCall` renders correctly with no change to `breseq_report`: `_frequency`
    already answers `("", False)` for a null frequency, so the Freq cell comes out empty, and
    `_ncbi_url` reads `mutation_id` and `sample_id`, which are both set on it.

    Nothing says "not called here" beside it. The Samples menu already answers that -- the
    `*` flags follow the mutation, so the current sample simply appears without one.
    """
    if call is not None:
        return call
    return MutationCall(mutation=mutation, sample=sample)


def browse_url_for(mutation, sample, call):
    """This page's address for a mutation in a sample, in whichever spelling fits.

    The stored-call spelling is preferred where there is one, so a link copied out of
    the address bar is the same one the mutation tables hand out.
    """
    if call is not None and call.pk:
        return "%s?%s" % (reverse("browse_mutation"),
                          urlencode({"mutation_call_id": call.pk}))
    return "%s?%s" % (reverse("browse_mutation"),
                      urlencode({"mutation_id": mutation.pk, "sample_id": sample.pk}))


def browse_mutation(request):
    """igv.js at one mutation's position, starting with the sample that was clicked."""
    sample, mutation, call = _resolve(request)

    experiment = sample.experiment
    if not _may_view(request.user, experiment):
        return HttpResponse(
            loader.get_template("403.html").render(get_user_context(request.user), request),
            status=403)

    if mutation is None:
        # `?locus=`: a position, checked against the reference's own contig names so a
        # mistyped one is a 404 here rather than igv quietly showing nothing.
        contig, start, end = _requested_locus(request, experiment)
        locus = format_locus(contig, start, end)
        title = "%s %s:%d" % (experiment.name, contig, start)
        rows = []
    else:
        contig = mutation.seq_id
        locus = _locus(mutation, call)
        title = "%s %s:%s" % (experiment.name, mutation.seq_id, mutation.start_position)
        # The mutation is described by breseq's own table rather than by a sentence of this
        # page's own, so the row reads exactly as it does on the Samples page. One row, and
        # no evidence link -- its destination is the page you are already on.
        rows = build_rows([_row_call(sample, mutation, call)], refseq_url=_ncbi_url())

    context = get_user_context(request.user)
    context.update(experiment.experiment_context())
    context.update({
        "title": title,
        "template_header": "Alignments",
        "mutation": mutation,
        "mutation_call": call,
        # `sample_name`, which is the key `browse.html` reads. It was `source_name`, which
        # nothing set on the template side -- so the page's heading and its "no alignment is
        # stored for sample X" warning have both been rendering an empty name.
        "sample_name": sample.label,
        # For the way back: the per-sample page, on the sample this browser is showing,
        # rather than the cross-experiment comparison it used to land on.
        "sample_id": sample.id,
        "rows": rows,
        "callers": _callers(sample, mutation),
        # Which samples call it, for the menu's `*` -- and read back by the switch endpoint,
        # so the flags mean the same thing after a click as they did on load.
        "calling": sorted(_samples_calling(mutation)),
        "is_mixed": is_mixed(sample),
        "locus": locus,
        # Each state the template renders is decided here rather than in the template, so the
        # reasons stay next to the data that determines them.
        "has_alignment": bool(sample.bam_stored),
        "reference": _reference_urls(experiment),
        # The mutations themselves, drawn from the database rather than from a file. Until
        # this existed igv was handed `tracks: []` and the only thing the database
        # contributed was the locus string -- so the page drew the reads and the reference
        # but not the calls the reads were opened to look at.
        "db_tracks": database_tracks(experiment.id, contig),
        # Named here rather than written out in the template, so the click handler and the
        # track config cannot come to disagree about which track is the clickable one.
        "mutations_track_id": MUTATION_TRACK_ID,
        # `?samples=mutant` opens with every sample carrying the mutation shown, which is
        # what a link naming a mutation rather than one sample's call means -- the Type cell
        # of the cross-sample table. Anything else opens on the clicked sample alone.
        "samples": _sample_tracks(experiment, mutation, current_id=sample.id,
                                  show_mutant=request.GET.get("samples") == "mutant"),
    })

    template = loader.get_template("browse/browse.html")
    return HttpResponse(template.render(context, request), content_type="text/html")


def browse_at(request):
    """The page's state for a different mutation, as JSON, without reloading the browser.

    Clicking a feature on the Mutations track switches which mutation this page is about. A
    navigation would do it too, and would rebuild igv and re-fetch the BAM to show a locus
    already on screen -- so the page swaps the parts that changed and leaves igv alone.

    What comes back is rendered by the *same* `build_rows` call and the same template the
    full page uses, so a switched-to row cannot drift from a loaded one; `calling` is the
    same `_samples_calling` the menu's `*` flags were built from.

    A GET, and it writes nothing. `_resolve` and `_may_view` are shared with the page, so
    there is one answer to "does this pair exist" and one to "may you see it".
    """
    sample, mutation, call = _resolve(request)

    if not _may_view(request.user, sample.experiment):
        return JsonResponse({"error": "You do not have access to this experiment."}, status=403)

    rows = build_rows([_row_call(sample, mutation, call)], refseq_url=_ncbi_url())
    table_html = loader.get_template("breseq_table/_mutation_table.html").render(
        {"rows": rows, "is_mixed": is_mixed(sample), "empty_message": ""}, request)
    table_html += loader.get_template("browse/_callers.html").render(
        {"callers": _callers(sample, mutation)}, request)

    return JsonResponse({
        "mutation_id": mutation.pk,
        "mutation_call_id": call.pk if call is not None else None,
        "url": browse_url_for(mutation, sample, call),
        "title": "%s %s:%s" % (sample.experiment.name,
                               mutation.seq_id, mutation.start_position),
        "calling": sorted(_samples_calling(mutation)),
        "table_html": table_html,
    })


def _ncbi_url():
    """Link this row's Reference cell into the NCBI viewer at the same locus.

    The way across from reads to annotation: the pileup answers "what do the data show here"
    and NCBI's viewer answers "what is here", and they are one click apart rather than two
    pages that do not know about each other. No evidence link is passed alongside it, because
    that one's destination is the page you are already on.
    """
    def url_for(call):
        if not call.mutation.seq_id:
            return None
        return "%s?mutation_id=%s&sample_id=%s" % (
            reverse("ncbi_view"), call.mutation_id, call.sample_id)

    return url_for


def _may_view(user, experiment):
    """Same rule as the alignment routes -- deliberately not a second one."""
    project = getattr(experiment, "project", None)
    if project is None:
        return True
    return can_view_project(user, project)


def _locus(mutation, call=None):
    """`contig:start-end` spanning the whole mutation plus a buffer either side.

    Bounded by the mutation's own extent rather than by its start position, so a 50 kb
    deletion opens showing the deletion rather than 200 bp of its left junction.

    `Mutation.seq_id` is the GenomeDiff seq_id, i.e. the contig name -- not to be
    confused with the sample's `seq_id`, which is the reference file's name. It matches
    the FASTA's sequence names because both take the first whitespace-delimited token of the
    header, the same rule samtools uses.
    """
    start, end = mutation_extent(mutation)
    # Where this call's own caller placed it, which is where its reads show the gap: an indel
    # in a repeat is stored at one position whatever each caller wrote.
    if call is not None and call.genome_diff.get("position"):
        start, end = mutation_interval(call.genome_diff)
    return "%s:%d-%d" % (mutation.seq_id,
                         max(1, start - LOCUS_BUFFER_BASES),
                         end + LOCUS_BUFFER_BASES)


# The extent rule and the buffer moved to `mutint_sample.locus` when the NCBI Sequence Viewer
# became a second page drawing the same interval. Kept as a name here because this module's
# tests and readers know it, but there is one implementation.
_extent = mutation_extent


def _reference_urls(experiment):
    """The igv reference config, or None when the experiment has no reference genome."""
    try:
        reference = experiment.reference
    except ReferenceSequences.DoesNotExist:
        return None

    config = {
        "id": str(experiment.id),
        "name": experiment.name,
        # `format` is explicit on every URL below: these routes end in /fasta, /fai, /bam and
        # carry no file extension, and igv.js infers format from the extension.
        "fastaURL": reverse("reference_fasta", args=[experiment.id]),
        "indexURL": reverse("reference_fai", args=[experiment.id]),
        "gff3URL": reverse("reference_gff3", args=[experiment.id]),
        # Only the id and length: the per-sequence hashes seq_ids also carries are identity
        # material, and this dict is rendered into the page for anyone who can see it.
        "seq_ids": [{"id": entry["id"], "length": entry["length"]}
                    for entry in reference.seq_ids],
    }

    # Only when a sequence has actually been renamed. An experiment that never has one gains
    # no extra request, and igv treats a missing aliasURL as "names are already right".
    if any(entry.get("aliases") for entry in reference.seq_ids):
        config["aliasURL"] = reverse("reference_chromalias", args=[experiment.id])
    return config


def _sample_track(sample):
    """One alignment track, or None when this sample has no stored alignment.

    Only the breseq-folder importer stores a BAM, so a bare .gd or legacy CLI import has
    none. `bam_stored` implies both the BAM and its index exist: the importer rejects a BAM
    without a .bai rather than storing it half-usable.
    """
    if not sample.bam_stored:
        return None
    return {
        "id": sample.id,
        "name": sample.label,
        # indexURL must be explicit: the store renames breseq's data/reference.bam.bai to
        # aligned.bam.bai, so igv.js's default "<url>.bai" derivation would be wrong.
        "url": reverse("sample_bam", args=[sample.id]),
        "indexURL": reverse("sample_bai", args=[sample.id]),
        # The coverage BigWig, when one has been derived. Samples imported before coverage
        # existed have none until `./mutint coverage` runs, and the page simply gives them no
        # coverage track.
        "coverageURL": (reverse("sample_bigwig", args=[sample.id])
                        if sample.coverage_stored else None),
    }


def _sample_tracks(experiment, mutation, current_id, show_mutant=False):
    """Every sample in the experiment with an alignment, for the sample menu.

    The sample being viewed is in the list like any other, marked `is_current`: it is shown
    and hidden by the same control as the rest. `is_shown` is what the template checks the
    box by, and so what loads first -- the current sample, plus with `show_mutant` every
    sample carrying the mutation, the "Show mutant samples" preset applied at load.

    Ordered by `get_ordered_sample_queryset` rather than by a query of this view's own, so the
    menu reads in the same A/F/I/R order as the mutation table's columns and the Samples
    page's picker.
    """
    called = _samples_calling(mutation)
    return [dict(_sample_track(sample),
                 has_mutation=sample.id in called,
                 is_current=sample.id == current_id,
                 is_shown=sample.id == current_id or (show_mutant and sample.id in called))
            # `include_ancestor=True`: the browser inspects evidence rather than analyzing
            # it, and the ancestor's own evidence link lands here. Hiding its track would
            # leave `is_current` matching nothing on the very sample that was clicked.
            for sample in get_ordered_sample_queryset(
                experiment.id, include_ancestor=True).filter(bam_stored=True)]


def _requested_locus(request, experiment):
    """`(contig, start, end)` from `?locus=`, refused unless the contig is the reference's.

    A 404 rather than a 400: the address names a place that does not exist in this
    experiment, which is the same answer an unknown mutation gets.
    """
    try:
        contig, start, end = parse_locus(request.GET.get("locus"))
    except ValueError as bad:
        raise Http404(str(bad))
    try:
        known = {entry["id"] for entry in experiment.reference.seq_ids}
    except ReferenceSequences.DoesNotExist:
        known = set()
    if contig not in known:
        raise Http404("%s is not a sequence of this experiment's reference." % contig)
    return contig, start, end


def _samples_calling(mutation):
    """Ids of the samples this mutation is recorded in.

    `present=True` is the mutation table's own rule for a cell being filled
    (the old cross-sample table's cell builder), and it is reused rather than
    restated so the menu's `*` marks exactly the samples whose cells are filled in there. An
    MutationCall row on its own is not enough: one with `present=False` records that the
    mutation was looked for in that sample and found absent, and one with `present` null
    records nothing either way.
    """
    if mutation is None:
        return set()
    return set(counting_calls(MutationCall.objects.filter(mutation=mutation, present=True))
               .values_list("sample_id", flat=True))
