import re
from mutint_common.constants import SAMPLE_TYPE_CLONAL, SAMPLE_TYPE_MIXED
from mutint_sample.models import UncalledRegion
import logging

from django.db.models import F, Sum


logger = logging.getLogger(__name__)


def count_per_population(sample_queryset):
    """`[(population name, time points, samples), ...]` for the Overview's table.

    It was `get_ale_flask_isolate_count_list`, and it counted samples per flask per ALE --
    which is what it still does, under the names those three things have now. The third
    number was called an isolate count and was always a count of samples.
    """
    per_population = {}
    for sample in sample_queryset:
        time_points = per_population.setdefault(sample.population_name, {})
        time_points[sample.time_point] = time_points.get(sample.time_point, 0) + 1

    return [(name, len(time_points), sum(time_points.values()))
            for name, time_points in per_population.items()]



def uncalled_bases_per_sample(sample_ids):
    """``{sample_id: bases}`` -- how much of the genome could not be called, per sample.

    Summed in the database rather than in Python: one row per region and one aggregate,
    where the count it replaced was already a single query and it would be a shame to trade
    that for a loop.

    **Bounds are inclusive**, hence the `+ 1`: `_is_uncovered` in mutint-phylogeny asks
    `start <= position <= end`, so a region from 100 to 100 is one base and not zero. This
    also assumes a sample's regions do not overlap, which is what breseq's MC evidence
    gives -- overlapping ones would have their shared bases counted twice, and on a page
    that renders this as a percentage that can read as more than 100%.
    """
    return dict(
        UncalledRegion.objects
        .filter(sample_id__in=sample_ids)
        .values_list("sample_id")
        .annotate(total=Sum(F("end") - F("start") + 1)))


def _reference_length(experiment_id):
    """Total bases in the experiment's reference, or 0 if there is no usable figure.

    `ReferenceSequences.total_length` defaults to 0, and an experiment can have no
    reference row at all -- so this is "unknown" as often as it is a number, which is why
    `_percent_of` answers None rather than dividing.
    """
    if experiment_id is None:
        return 0
    from mutint_sample.models import ReferenceSequences

    return (ReferenceSequences.objects
            .filter(experiment_id=experiment_id)
            .values_list("total_length", flat=True).first() or 0)


def _percent_of(bases, reference_length):
    """The share of the reference these bases are, or None when that cannot be said.

    None rather than 0: an experiment whose reference length is unknown has *no* answer
    here, and printing "0.0%" beside a real base count would be a claim that the genome is
    entirely called.
    """
    if not reference_length:
        return None
    return 100.0 * bases / reference_length

def get_sample_info_list(samples):
    """One dict per sample for the Overview's per-sample table.

    **Keyed by name, and this used to be an eleven-member tuple the template indexed.**
    `mutint_metadata.get_sample_info_list` was converted away from exactly that shape after
    two of its values drifted onto the wrong column, and this one was one insertion away
    from the same thing: adding the uncalled-bases percentage in the middle moved the
    mutation count from `.9` to `.10`, in a template that says neither name.

    Seven of those eleven members went with the conversion -- species, strain, the
    population's description, the sample type, two media fields and the carbon source. The
    template read `.0`, `.1` and `.9` and nothing else, so each of the seven was traversed
    off the sample on every request and rendered nowhere.

    **Two counts, two queries, however many samples there are.** Both used to be per-sample:
    the missing-coverage list was a queryset built in this loop, and the mutation count was
    `{{ ...0.mutations.count }}` in the template. Neither was evaluated here, so both fired
    during template rendering -- after the view's "stats performance" log had already been
    written, which is why that number never showed them. For an experiment with N samples the
    Overview issued 2N queries nobody was counting.

    `Count('id')` on MutationCall rather than a `distinct` count of mutations, because that
    is what `sample.mutations.count()` did: the M2M goes through MutationCall, so its count
    is of join rows, and MutationCall has no unique constraint on
    (sample, mutation). Counting distinct mutations would quietly differ for a
    sample that observed one twice.

    They are two queries rather than two annotations on one, for the standard reason: two
    joined aggregates on the same row multiply each other's counts.

    **The mutation count subtracts the designated ancestor**, because the Overview totals
    above it do. These two numbers sit on one page: a per-sample column counting ancestral
    rows beside a summary that excluded them would not add up, and the reader has no way to
    tell which of the two is answering their question.
    """
    from django.db.models import Count
    from mutint_experiment.ancestor import exclude_ancestry
    from mutint_sample.models import MutationCall

    samples = list(samples)
    sample_ids = [sample.id for sample in samples]
    experiment_id = (samples[0].experiment.id
                     if samples else None)

    uncalled_bases = uncalled_bases_per_sample(sample_ids)
    reference_length = _reference_length(experiment_id)
    mutation_counts = dict(
        exclude_ancestry(
            MutationCall.objects.filter(sample_id__in=sample_ids),
            experiment_id)
        .values_list('sample_id')
        .annotate(total=Count('id')))

    rows = []
    for sample in samples:
        bases = uncalled_bases.get(sample.id, 0)
        rows.append({
            "sample": sample,
            "mutation_count": mutation_counts.get(sample.id, 0),
            "uncalled_bases": bases,
            # None when the reference length is unknown -- see `_percent_of`.
            "uncalled_percent": _percent_of(bases, reference_length),
        })
    return rows
