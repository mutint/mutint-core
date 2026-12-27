"""The row of numbers at the top of an Overview, drawn by `number_tiles.html`.

They count what the installation's own totals count: the designated ancestor is left out, and
a time point is one per population. No reader's filter applies.
"""

from django.db.models import Count

from mutint_experiment import paths
from mutint_experiment.ancestor import exclude_ancestor_samples
from mutint_sample.models import Sample
from mutint_sample.util import get_evolved_call_queryset


def tile(number, word, *, url="", kind="", large=False):
    """One number. `word` is singular; `kind` is `project` or `experiment`, for its color."""
    return {"number": number, "word": word, "url": url, "kind": kind, "large": large}


def _plain_tile(number, word):
    """An experiment's tiles are all alike: large, black, and not links."""
    return tile(number, word, large=True)


def _evolved_mutations(experiment):
    """How many distinct mutations its samples carry."""
    return (get_evolved_call_queryset(experiment.id)
            .order_by().values("mutation_id").distinct().count())


def experiment_tiles(experiment):
    """An experiment's numbers."""
    # One row per place a sample can sit, which is all four numbers from one query.
    places = list(
        exclude_ancestor_samples(
            Sample.objects.filter(**{paths.to_experiment_id(): experiment.id}), experiment.id)
        .order_by()
        .values_list(paths.to_population(), paths.to_time_point_value(),
                     paths.to_sample_treatment())
        .annotate(total=Count("pk")))
    treatments = {treatment for _, _, treatment, _ in places if treatment}
    tiles = [_plain_tile(len(treatments), "Treatment")] if treatments else []
    return tiles + [
        _plain_tile(len({population for population, _, _, _ in places}), "Population"),
        _plain_tile(len({(population, time_point) for population, time_point, _, _ in places
                              if time_point is not None}), "Time point"),
        _plain_tile(sum(total for _, _, _, total in places), "Sample"),
        _plain_tile(_evolved_mutations(experiment), "Mutation"),
    ]
