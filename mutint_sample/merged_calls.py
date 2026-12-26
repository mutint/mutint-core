"""Several callers' calls of one mutation in one sample, read as one.

Every call is stored; nothing merged ever is. One mutation in one sample can have a
`MutationCall` from each call set, and a page that counted those rows would count the mutation
once per caller. So everything that counts, plots or derives reads **counted calls**: one real
`MutationCall` row per (sample, mutation), chosen in the database.

Because they are ordinary rows of an ordinary queryset, a caller goes on filtering, joining and
counting as if there were one caller. `mutint_sample.util`'s helpers already return them.

- Only **primary** call sets count (`primary_calls`). Two runs of one caller are kept to be
  compared, and counting both would bring back what the newer one dropped.
- **Present** if any caller says so.
- **The frequency is the leading caller's** that gives one -- a person, then breseq, then GATK,
  then the rest (`mutint_sample.callers`) -- and never an average. Of two calls by one caller,
  the higher.
"""

from django.db.models import Case, Exists, F, IntegerField, OuterRef, Subquery, Value, When
from django.db.models.functions import Coalesce
from django.db.models.lookups import Exact as LookupExact

from mutint_sample import callers
from mutint_sample.models import CallSet, MutationCall, UncalledRegion


def _not_primary():
    return Exists(CallSet.objects.filter(sample=OuterRef("sample_id"), name=OuterRef("source"),
                                         is_primary=False))


def primary_calls(queryset):
    """`queryset` without the calls of call sets that do not count.

    A call no call set claims -- a hand-added one, or one stored without a source -- counts.
    """
    return queryset.exclude(_not_primary())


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


def counted_calls(queryset, primary_only=True):
    """One `MutationCall` per (sample, mutation) in `queryset`: the one to show and count.

    A plain queryset, unordered. Apply a frequency filter to the result and not before, or a
    call one caller puts below the cutoff is counted on another's word.
    """
    chosen = ((primary_calls(queryset) if primary_only else queryset)
              .order_by("sample_id", "mutation_id",
                        F("present").desc(nulls_last=True),
                        Case(When(frequency=None, then=Value(1)), default=Value(0),
                             output_field=IntegerField()),
                        _rank(),
                        F("frequency").desc(nulls_last=True),
                        "pk")
              .distinct("sample_id", "mutation_id")
              .values("pk"))
    return MutationCall.objects.filter(pk__in=chosen)


def listed_calls(sample):
    """The calls a page listing one sample's mutations shows: every call by the caller each
    counted call came from.

    Not simply the counted calls, because one caller may list a mutation twice -- an AMP inside
    an identical AMP -- and such a list shows the lines it was given.
    """
    return one_per_mutation(MutationCall.objects.filter(sample=sample))


def one_per_mutation(calls, primary_only=True):
    """`listed_calls` of any queryset of one sample's calls. `primary_only=False` when somebody
    named the call sets they want."""
    shown = set(counted_calls(calls, primary_only).values_list("mutation_id", "source"))
    return MutationCall.objects.filter(pk__in=[
        pk for pk, mutation_id, source in
        (primary_calls(calls) if primary_only else calls).values_list(
            "pk", "mutation_id", "source")
        if (mutation_id, source) in shown])


def calls_by_caller(sample_id, mutation_id):
    """Every counted caller's call of one mutation in one sample, the leading caller first."""
    return list(primary_calls(MutationCall.objects.filter(
                    sample_id=sample_id, mutation_id=mutation_id))
                .annotate(caller_rank=_rank())
                .order_by("caller_rank", F("frequency").desc(nulls_last=True), "pk"))


def uncalled_regions(sample_ids):
    """What the primary breseq run of each sample could not call."""
    return UncalledRegion.objects.filter(sample_id__in=sample_ids).exclude(_not_primary())


def samples_with_results(sample_ids):
    """The ids of the samples some caller was run on, or that carry a call.

    A sample with neither is unknown rather than free of mutations: its caller's results were
    deleted, or never imported.
    """
    sample_ids = list(sample_ids)
    return (set(CallSet.objects.filter(sample_id__in=sample_ids)
                .values_list("sample_id", flat=True))
            | set(MutationCall.objects.filter(sample_id__in=sample_ids).order_by()
                  .values_list("sample_id", flat=True).distinct()))
