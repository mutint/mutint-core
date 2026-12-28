"""Search: mutations across every experiment the reader can open.

Three views of one answer. **By experiment** and **by mutation** say who has seen what and stay
readable however much is found; **every sample** is the mutation matrix, drawn only when asked for.
"""

import logging
import time

from django.http import Http404
from django.shortcuts import redirect, render

from mutint_common.logger import join_extras, user_extra
from mutint_common.util import get_user_context
from mutint_experiment import accessions, categories
from mutint_experiment.models import Population
from mutint_filter.util import filter_mutation_calls
from mutint_sample import sequencing_runs
from mutint_sample.models import Mutation
from mutint_sample.mutation_matrix import build_matrix
from mutint_sample.util import samples_in_calls
from mutint_search import results
from mutint_search.query import MUTATION_TYPES, Search, SearchError

logger = logging.getLogger(__name__)

#: How many samples of one study or submission are listed.
MOST_RUN_SAMPLES = 500

VIEWS = (("experiments", "By experiment"), ("mutations", "By mutation"), ("samples", "Every sample"))


def search(request):
    # An accession number names one thing, so typing it goes there.
    number, version = accessions.split(request.GET.get("gene"))
    named = accessions.find(number, request.user)
    if named is not None:
        # A version typed with it goes to that version's page, which is a 404 of its own
        # where there is no such version.
        if version is not None and accessions.versions_enabled():
            return redirect("/%s.%d" % (named.accession, version))
        return redirect(accessions.address(named))

    # So does a public sequencing run, experiment, submission, BioSample or study, when a
    # sample this reader can open is recorded as coming from it: one goes there, several are
    # listed. A number nobody here may see is searched for as a gene, like any other word, so
    # asking tells a stranger nothing.
    from_run = list(sequencing_runs.find(request.GET.get("gene"), request.user)[:MOST_RUN_SAMPLES + 1])
    if len(from_run) == 1:
        return redirect(accessions.address(from_run[0]))

    asked = Search(request.GET, request.user)
    view = request.GET.get("view")
    view = view if view in dict(VIEWS) else VIEWS[0][0]
    context = get_user_context(request.user)
    context.update(_menus(asked.experiments))
    context.update({"values": asked.values, "active": asked.active(), "view": view,
                    "query": asked.query(), "views": VIEWS, "searched": bool(asked),
                    "accessions_enabled": accessions.enabled()})
    if from_run:
        context.update({"run_number": sequencing_runs.clean(request.GET.get("gene")),
                        "run_samples": from_run[:MOST_RUN_SAMPLES],
                        "run_more": len(from_run) > MOST_RUN_SAMPLES})
    elif asked:
        started = time.time()
        try:
            context.update(_answer(asked, view))
        except SearchError as error:
            context["message"] = str(error)
        logger.info("search performance", extra=join_extras(
            user_extra(request), {"parameters": asked.values, "view": view,
                                  "time taken": time.time() - started}))
    return render(request, "search/search.html", context)


def search_experiment(request, pk):
    """One experiment's matches, as the piece of page its row in the list opens."""
    asked = Search(request.GET, request.user)
    if not asked or not asked.experiments.filter(pk=pk).exists():
        raise Http404("Nothing to show.")
    try:
        rows, total = results.in_experiment(asked.calls(experiment_id=pk))
    except SearchError as error:
        raise Http404(str(error))
    return render(request, "search/_experiment.html", {"rows": rows, "total": total})


def _menus(experiments):
    """The form's choices, all from experiments this reader can open."""
    ids = experiments.order_by().values("pk")
    return {
        "projects": sorted({(one.project_id, one.project.name)
                            for one in experiments.select_related("project")},
                           key=lambda one: one[1].lower()),
        "study_categories": categories.counts(experiments),
        "mutation_types": MUTATION_TYPES,
        "ref_seqs": sorted(name for name in Mutation.objects.filter(experiment__in=ids)
                           .values_list("seq_id", flat=True).order_by().distinct() if name),
        "strains": sorted(name for name in Population.objects.filter(experiment__in=ids)
                          .values_list("strain", flat=True).order_by().distinct() if name),
    }


def _answer(asked, view):
    calls = asked.calls()
    found = results.Found(calls)
    answer = {"found": found, "most_mutations": results.MOST_MUTATIONS}
    if view == "experiments":
        answer["experiments"] = results.by_experiment(found)
        answer["show_categories"] = any(one.categories.all() for one in answer["experiments"])
    elif view == "mutations":
        answer["mutations"], answer["mutation_total"] = results.by_mutation(calls)
    elif found.fits_the_table:
        drawn = filter_mutation_calls(calls, across_samples=True)
        # Samples from many experiments, so their labels carry the experiment's name, and there
        # is no one experiment for the matrix to remember a sample selection against.
        answer["matrix"] = build_matrix(drawn, samples_in_calls(drawn), labels="qualified",
                                        csv_title="search_results")
    return answer
