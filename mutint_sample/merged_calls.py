"""Several callers' calls of one mutation in one sample, read as one.

Every call is stored; nothing merged ever is. One mutation in one sample can have a
`MutationCall` from each call set, and a page that counted those rows would count the mutation
once per caller. So everything that counts, plots or derives reads **counted calls**: one real
`MutationCall` row per (sample, mutation), chosen in the database.

Because they are ordinary rows of an ordinary queryset, a caller goes on filtering, joining and
counting as if there were one caller. `mutint_sample.util`'s helpers already return them.

- Only **primary** call sets count (`primary_calls`). Two runs of one caller are kept to be
  compared, and counting both would bring back what the newer one dropped.
- A call somebody **ignored** counts nowhere (`MutationCall.review`).
- Nor does one by a **caller that is not counted**, by the experiment
  (`mutint_experiment.caller_policy`) or by the reader (`ViewFilter.hide_callers`).
- **Present** if any caller left says so.
- **The frequency is the leading caller's** that gives one, among those left -- a person, then
  breseq, then GATK, then the rest (`mutint_sample.callers`) -- and never an average. Of two
  calls by one caller, the higher.

`everything=True` is for the pages that edit what is stored: no caller is left out, and an
ignored call stands for its mutation where nothing else does.
"""

from django.db.models import Case, Exists, F, IntegerField, OuterRef, Q, Subquery, Value, When
from django.db.models.functions import Coalesce
from django.db.models.lookups import Exact as LookupExact

from mutint_experiment import paths
from mutint_sample import callers
from mutint_sample.models import CallSet, MutationCall, UncalledRegion


def _not_primary():
    return Exists(CallSet.objects.filter(sample=OuterRef("sample_id"), name=OuterRef("source"),
                                         is_primary=False))


def primary_calls(queryset, ignored=False):
    """`queryset` without the calls of call sets that do not count, or that were ignored.

    A call no call set claims -- a hand-added one, or one stored without a source -- counts.
    Says nothing of which *callers* count: see `counting_calls`.
    """
    queryset = queryset.exclude(_not_primary())
    return queryset if ignored else queryset.exclude(review=MutationCall.IGNORED)


def _by(names):
    """Whether a row was called by one of `names`, `callers.MANUAL` being whatever no call set
    claims."""
    names = set(names)
    own = CallSet.objects.filter(sample=OuterRef("sample_id"), name=OuterRef("source"))
    found = Q(Exists(own.filter(caller__in=names - {callers.MANUAL})))
    if callers.MANUAL in names:
        found |= ~Q(Exists(own))
    return found


def without_callers(queryset, names):
    return queryset.exclude(_by(names)) if names else queryset


def counting_calls(queryset, view_filter=None):
    """Every caller's calls that count, so possibly several of one mutation in one sample.

    For asking which mutations or samples there are, where it makes no difference which caller
    leads; `counted_calls` for one row each.
    """
    from mutint_experiment.caller_policy import experiments_leaving_out

    queryset = primary_calls(queryset)
    for name, experiment_ids in experiments_leaving_out().items():
        queryset = queryset.exclude(
            _by([name]), **{paths.to_experiment_id(paths.FROM_CALL) + "__in": experiment_ids})
    return without_callers(queryset, getattr(view_filter, "hide_callers", ()))


def _rank():
    """The precedence of a row's caller: its call set's, or the one `source` spells where no
    set claims it."""
    caller = Coalesce(
        Subquery(CallSet.objects.filter(sample=OuterRef("sample_id"), name=OuterRef("source"))
                 .values("caller")[:1]),
        F("source"))
    return Case(*[When(LookupExact(caller, Value(known.key)), then=Value(known.rank))
                  for known in callers.CALLERS],
                default=Value(callers.OTHER_RANK), output_field=IntegerField())


def _rows(queryset, view_filter=None, everything=False):
    return primary_calls(queryset, ignored=True) if everything else (
        counting_calls(queryset, view_filter))


def counted_calls(queryset, view_filter=None, everything=False):
    """One `MutationCall` per (sample, mutation) in `queryset`: the one to show and count.

    A plain queryset, unordered. `view_filter` is the reader's, for the callers it hides; apply
    its frequency range to the result and not before, or a call one caller puts below the
    cutoff is counted on another's word.
    """
    return _leading(_rows(queryset, view_filter, everything))


def _leading(calls):
    chosen = (calls
              .order_by("sample_id", "mutation_id",
                        Case(When(review=MutationCall.IGNORED, then=Value(1)),
                             default=Value(0), output_field=IntegerField()),
                        F("present").desc(nulls_last=True),
                        Case(When(frequency=None, then=Value(1)), default=Value(0),
                             output_field=IntegerField()),
                        _rank(),
                        F("frequency").desc(nulls_last=True),
                        "pk")
              .distinct("sample_id", "mutation_id")
              .values("pk"))
    return MutationCall.objects.filter(pk__in=chosen)


def listed_calls(sample, view_filter=None, everything=False):
    """The calls a page listing one sample's mutations shows: every call by the caller each
    counted call came from.

    Not simply the counted calls, because one caller may list a mutation twice -- an AMP inside
    an identical AMP -- and such a list shows the lines it was given.
    """
    return one_per_mutation(_rows(MutationCall.objects.filter(sample=sample),
                                  view_filter, everything))


def one_per_mutation(calls):
    """The calls of one sample in `calls`, less those another caller leads."""
    shown = set(_leading(calls).values_list("mutation_id", "source"))
    return MutationCall.objects.filter(pk__in=[
        pk for pk, mutation_id, source in calls.values_list("pk", "mutation_id", "source")
        if (mutation_id, source) in shown])


def calls_by_caller(sample_id, mutation_id):
    """Every caller's call of one mutation in one sample, the one that counts first.

    Each has `counts`, false for one ignored or by a caller that is not counted.
    """
    stored = MutationCall.objects.filter(sample_id=sample_id, mutation_id=mutation_id)
    counting = set(counting_calls(stored).values_list("pk", flat=True))
    calls = list(primary_calls(stored, ignored=True)
                 .annotate(caller_rank=_rank())
                 .order_by("caller_rank", F("frequency").desc(nulls_last=True), "pk"))
    for call in calls:
        call.counts = call.pk in counting
    return sorted(calls, key=lambda call: not call.counts)


def uncalled_regions(sample_ids):
    """What the primary breseq run of each sample could not call.

    Whether or not breseq is counted: they describe the sample's reads.
    """
    return UncalledRegion.objects.filter(sample_id__in=sample_ids).exclude(_not_primary())


def samples_with_results(sample_ids):
    """The ids of the samples a caller that counts was run on, or that carry a call that counts.

    A sample with neither is unknown rather than free of mutations: its caller's results were
    deleted, never imported, or are left out.
    """
    from mutint_experiment.caller_policy import experiments_leaving_out

    sample_ids = list(sample_ids)
    run = CallSet.objects.filter(sample_id__in=sample_ids)
    for name, experiment_ids in experiments_leaving_out().items():
        run = run.exclude(caller=name,
                          **{"sample__" + paths.to_experiment_id() + "__in": experiment_ids})
    return (set(run.values_list("sample_id", flat=True))
            | set(counting_calls(MutationCall.objects.filter(sample_id__in=sample_ids)).order_by()
                  .values_list("sample_id", flat=True).distinct()))
