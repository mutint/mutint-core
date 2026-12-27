import re
from mutint_common.constants import SAMPLE_TYPE_CLONAL, SAMPLE_TYPE_MIXED
from mutint_sample.merged_calls import counted_calls, uncalled_regions
import logging

from django.db.models import F, Sum


logger = logging.getLogger(__name__)


def uncalled_bases_per_sample(sample_ids):
    """``{sample_id: bases}`` -- how much of the genome could not be called, per sample, by
    the breseq run that counts.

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
        uncalled_regions(sample_ids)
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

def mutation_counts(sample_ids, experiment_id):
    """`{sample id: mutations}`, without the designated ancestor's.

    **Mutations, not calls.** A sample holds a call of one mutation from every caller that
    found it, and carries that mutation once (`counted_calls`).
    """
    from django.db.models import Count
    from mutint_experiment.ancestor import exclude_ancestry
    from mutint_sample.models import MutationCall

    return dict(
        exclude_ancestry(
            counted_calls(MutationCall.objects.filter(sample_id__in=sample_ids)),
            experiment_id)
        .values_list('sample_id')
        .annotate(total=Count('mutation_id')))


def get_sample_info_list(samples):
    """One dict per sample for the Samples page: its mutations and its uncalled bases.

    **Two counts, two queries, however many samples there are**, and two rather than two
    annotations on one: two joined aggregates on the same row multiply each other's counts.
    """
    samples = list(samples)
    sample_ids = [sample.id for sample in samples]
    experiment_id = (samples[0].experiment.id
                     if samples else None)

    uncalled_bases = uncalled_bases_per_sample(sample_ids)
    reference_length = _reference_length(experiment_id)
    mutations = mutation_counts(sample_ids, experiment_id)

    rows = []
    for sample in samples:
        bases = uncalled_bases.get(sample.id, 0)
        rows.append({
            "sample": sample,
            "mutation_count": mutations.get(sample.id, 0),
            "uncalled_bases": bases,
            # None when the reference length is unknown -- see `_percent_of`.
            "uncalled_percent": _percent_of(bases, reference_length),
        })
    return rows
