"""The row of numbers at the top of an Overview, drawn by `number_tiles.html`.

They count what the installation's own totals count: the designated ancestor is left out, and
a time point is one per population. No reader's filter applies.
"""

from django.db.models import Count

from mutint_experiment import paths
from mutint_experiment.ancestor import exclude_ancestor_samples
from mutint_sample.models import Sample


def tile(number, word, *, url="", kind="", large=False):
    """One number. `word` is singular; `kind` is `project` or `experiment`, for its color."""
    return {"number": number, "word": word, "url": url, "kind": kind, "large": large}


def _experiment_tile(number, word):
    """A project's and an experiment's tiles are all alike: large, green, and not links."""
    return tile(number, word, kind="experiment", large=True)


def experiment_tiles(experiment, mutations):
    """An experiment's numbers. `mutations` is the N of the bar under them, so the two agree."""
    # One row per place a sample can sit, which is all four numbers from one query.
    places = list(
        exclude_ancestor_samples(
            Sample.objects.filter(**{paths.to_experiment_id(): experiment.id}), experiment.id)
        .order_by()
        .values_list(paths.to_population(), paths.to_time_point_value(),
                     paths.to_sample_treatment())
        .annotate(total=Count("pk")))
    treatments = {treatment for _, _, treatment, _ in places if treatment}
    tiles = [_experiment_tile(len(treatments), "Treatment")] if treatments else []
    return tiles + [
        _experiment_tile(len({population for population, _, _, _ in places}), "Population"),
        _experiment_tile(len({(population, time_point) for population, time_point, _, _ in places
                              if time_point is not None}), "Time point"),
        _experiment_tile(sum(total for _, _, _, total in places), "Sample"),
        _experiment_tile(mutations, "Mutation"),
    ]


def project_tiles(experiments, mutations):
    """A project's numbers, over the live `experiments` queryset its page lists."""
    samples = exclude_ancestor_samples(
        Sample.objects.filter(**{paths.to_experiment() + "__in": experiments}))
    return [
        _experiment_tile(experiments.count(), "Experiment"),
        _experiment_tile(samples.count(), "Sample"),
        _experiment_tile(mutations, "Mutation"),
    ]
