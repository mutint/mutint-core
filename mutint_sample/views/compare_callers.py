"""Two sets of one sample's results side by side: what is in both, and in only one.

Any two of the sample's sources (`call_sets.source_choices`): two callers, two runs of one
caller, or the mutations added by hand. It compares what is stored, so a set that does not
count is compared like any other; ignored calls are among it and say so. The ancestor's
mutations are left out unless the reader has asked to see them.
"""

from django.http import HttpResponseForbidden, HttpResponseNotFound
from django.shortcuts import get_object_or_404, render

from mutint_experiment.ancestor import ancestral_mutation_ids, ancestral_shown
from mutint_experiment.permissions import can_view_project
from mutint_sample import call_sets
from mutint_sample.agreement import APART
from mutint_sample.breseq_report import describe_mutation, frequency_text
from mutint_sample.models import Mutation, MutationCall, Sample


def _calls(sample, name):
    """`{mutation id: (frequency, ignored)}` of one source, the highest frequency where it
    lists a mutation twice."""
    calls = MutationCall.objects.filter(sample=sample, present=True)
    known = [call_set.name for call_set in call_sets.sets_of(sample)]
    calls = (calls.filter(source=name) if name in known
             else calls.filter(pk__in=call_sets.by_hand(sample, known).values("pk")))
    found = {}
    for mutation_id, frequency, review in calls.values_list("mutation_id", "frequency", "review"):
        if mutation_id not in found or (frequency or 0) > (found[mutation_id][0] or 0):
            found[mutation_id] = (frequency, review == MutationCall.IGNORED)
    return found


def _text(call):
    if call is None:
        return ""
    return (frequency_text(call[0])[0] or "\u2713") + (" (ignored)" if call[1] else "")


def compare_callers(request):
    raw = request.GET.get("sample_id") or ""
    sample = get_object_or_404(Sample, pk=raw if raw.isdigit() else None)
    experiment = sample.experiment
    if not can_view_project(request.user, experiment.project):
        return HttpResponseForbidden("You may not view this sample.")
    choices = {choice["name"]: choice for choice in call_sets.source_choices(sample)}
    first, second = (choices.get(request.GET.get(key)) for key in ("first", "second"))
    if first is None or second is None:
        return HttpResponseNotFound("This sample has no such results.")

    one, two = _calls(sample, first["name"]), _calls(sample, second["name"])
    ids = set(one) | set(two)
    if sample.id != experiment.ancestor_id and not ancestral_shown(request, experiment.id):
        ids -= ancestral_mutation_ids(experiment.id)
    mutations = sorted(Mutation.objects.filter(pk__in=ids),
                       key=lambda m: (m.seq_id or "", m.start_position, m.pk))

    def row(mutation):
        a, b = one.get(mutation.pk), two.get(mutation.pk)
        return {"what": describe_mutation(mutation), "mutation_type": mutation.mutation_type,
                "first": _text(a), "second": _text(b),
                "apart": bool(a and b and a[0] is not None and b[0] is not None
                              and abs(a[0] - b[0]) > APART + 1e-9)}

    both = [m for m in mutations if m.pk in one and m.pk in two]
    parts = [{"title": "In both", "first": True, "second": True, "rows": [row(m) for m in both]}]
    if first["name"] != second["name"]:
        parts += [
            {"title": "Only %s" % first["label"], "first": True, "second": False,
             "rows": [row(m) for m in mutations if m.pk not in two]},
            {"title": "Only %s" % second["label"], "first": False, "second": True,
             "rows": [row(m) for m in mutations if m.pk not in one]}]
    return render(request, "breseq_table/_compare_callers.html",
                  {"first": first, "second": second, "parts": parts})
