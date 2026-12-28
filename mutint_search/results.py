"""A search's answer, laid out: by experiment, by mutation, or inside one experiment.

The first two read tuples rather than rows, so a search that finds most of the site still answers.
"""

from collections import defaultdict

from django.db.models import Count

from mutint_experiment import paths
from mutint_experiment.ancestor import exclude_ancestor_samples
from mutint_experiment.models import Experiment
from mutint_sample.breseq_report import describe_mutation
from mutint_sample.models import Mutation, MutationCall, Sample
from mutint_sample.mutation_matrix import sample_page_url

#: The most mutations one list draws. Past this the page says how many there are.
MOST_MUTATIONS = 500
#: The most cells the table of every sample draws; past it a browser stops responding.
MOST_CELLS = 1_000_000
#: The samples named beside a mutation before the rest are a number.
MOST_SAMPLES = 8

_EXPERIMENT = paths.to_experiment_id(paths.FROM_CALL)


class Found:
    """Which mutations are in which samples of which experiments."""

    def __init__(self, calls):
        self.mutations, self.samples = defaultdict(set), defaultdict(set)
        for experiment, mutation, sample in calls.values_list(
                _EXPERIMENT, "mutation_id", "sample_id"):
            self.mutations[experiment].add(mutation)
            self.samples[experiment].add(sample)
        self.mutation_count = sum(map(len, self.mutations.values()))
        self.sample_count = sum(map(len, self.samples.values()))
        self.experiment_count = len(self.samples)

    @property
    def fits_the_table(self):
        return self.mutation_count * self.sample_count <= MOST_CELLS


def by_experiment(found):
    """The experiments with a match, the most samples first."""
    totals = dict(exclude_ancestor_samples(
        Sample.objects.filter(population__experiment__in=list(found.samples)))
        .values_list("population__experiment").annotate(n=Count("pk")))
    rows = list(Experiment.objects.filter(pk__in=list(found.samples))
                .select_related("project").prefetch_related("categories"))
    for row in rows:
        row.found_mutations = len(found.mutations[row.pk])
        row.found_samples = len(found.samples[row.pk])
        row.all_samples = totals.get(row.pk, row.found_samples)
    rows.sort(key=lambda row: (-row.found_samples, -row.found_mutations, row.name.lower(), row.pk))
    return rows


def by_mutation(calls):
    """`(rows, how many there are)`: each mutation once however many experiments have it, the
    most experiments first.

    A mutation is one row per experiment in the database. Two are the same here when they are on
    a reference sequence of the same name and the importer gave them the same allele key, or,
    without keys, the same position, type and change.
    """
    where = defaultdict(lambda: defaultdict(set))
    example = {}
    for experiment, sample, mutation, seq_id, key, position, kind, change in calls.values_list(
            _EXPERIMENT, "sample_id", "mutation_id", "mutation__seq_id", "mutation__allele_key",
            "mutation__start_position", "mutation__mutation_type", "mutation__sequence_change"):
        same = (seq_id, key or (position, kind, change))
        where[same][experiment].add(sample)
        example[same] = min(example.get(same, mutation), mutation)
    order = sorted(where, key=lambda same: (-len(where[same]),
                                            -sum(map(len, where[same].values())), example[same]))
    shown = order[:MOST_MUTATIONS]
    mutations = Mutation.objects.in_bulk([example[same] for same in shown])
    experiments = Experiment.objects.in_bulk({pk for same in shown for pk in where[same]})
    rows = []
    for same in shown:
        row = describe_mutation(mutations[example[same]])
        row["type"] = mutations[example[same]].mutation_type or ""
        row["position_sort"] = mutations[example[same]].start_position
        row["experiments"] = sorted(
            ({"id": pk, "name": experiments[pk].name, "samples": len(samples)}
             for pk, samples in where[same].items()),
            key=lambda one: (-one["samples"], one["name"].lower()))
        row["sample_count"] = sum(one["samples"] for one in row["experiments"])
        rows.append(row)
    return rows, len(order)


def in_experiment(calls):
    """`(rows, how many there are)`: one experiment's matches in genome order, each with the
    samples that have it."""
    having = defaultdict(set)
    for mutation, sample in calls.values_list("mutation_id", "sample_id"):
        having[mutation].add(sample)
    mutations = Mutation.objects.filter(pk__in=list(having)).order_by("seq_id", "start_position", "pk")
    samples = {}
    for sample in (Sample.objects.filter(pk__in={s for found in having.values() for s in found})
                   .select_related("population__experiment")
                   .order_by("population__name", "time_point", "name", "pk")):
        samples[sample.pk] = {"label": sample.label, "url": sample_page_url(sample)}
    order = {pk: n for n, pk in enumerate(samples)}
    rows = []
    for mutation in mutations[:MOST_MUTATIONS]:
        row = describe_mutation(mutation)
        row["type"] = mutation.mutation_type or ""
        found = sorted(having[mutation.pk], key=order.__getitem__)
        row["samples"] = [samples[pk] for pk in found[:MOST_SAMPLES]]
        row["more_samples"] = len(found) - len(row["samples"])
        rows.append(row)
    return rows, len(having)
