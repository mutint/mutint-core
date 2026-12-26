from mutint_dashboard.models import InstallationCounts
from collections import Counter

from mutint_sample.merged_calls import counting_calls
from mutint_sample.models import Mutation, MutationCall
from mutint_sample.views.common import MUTATION_TYPE_LIST, UNANNOTATED
from mutint_experiment.ancestor import (exclude_all_ancestry,
                                       exclude_ancestor_samples)
from mutint_experiment.models import Experiment, Population
from django.db.models import Q
from mutint_experiment import paths


def counts(name):
    """One row's payload, or `{}` if it has never been built.

    Every reader goes through this. It answers a plain dict so no caller has to hold a model
    instance or guard on one -- the two views each carried their own
    `if unique_mutation_counts and mutation_call_counts:` dance around exactly that.
    """
    return (InstallationCounts.objects
            .filter(name=name).values_list("data", flat=True).first()) or {}


#: The join from a MutationCall up to its experiment, as `mutint_sample.util`,
#: `mutint_filter.util` and `mutint_curate.history` all spell it.
_EXPERIMENT_PATH = paths.to_experiment(paths.FROM_CALL)


def _evolved_samples():
    from mutint_sample.models import Sample
    return exclude_ancestor_samples(Sample.objects.all())


def _purely_ancestral(model, sample_path):
    """Rows of `model` whose every sample is a designated ancestor.

    `STARTING_STRAIN_ALE_ID` stood here: three `~Q(ale_id="0")` clauses approximating "do not
    count the ancestor" from an ALE label. This asks the real question instead, and an ALE
    genuinely labeled "0" is counted like any other.

    **It still counts rows, not samples.** An Population or TimePoint carrying no samples at
    all has always been counted here and still is -- dropping those would move the published
    totals for a reason that has nothing to do with ancestors. What is dropped is only a row
    that has samples and whose samples are *all* ancestral, which is the case the ALE-0 rule
    was really reaching for. A flask holding the ancestor alongside other samples still counts.

    Two of the three original clauses were also redundant: the flask and sample counts
    already filtered `population__in=live_ales`, which had excluded ALE 0 once over.
    """
    ancestors = Experiment.objects.filter(ancestor__isnull=False).values("ancestor")
    if not ancestors.exists():
        return model.objects.none()
    return (model.objects.filter(**{"%s__in" % sample_path: ancestors})
            .exclude(**{"%s__in" % sample_path:
                        _evolved_samples().order_by().values("pk")}))


#: Where a sample sits, seen from the one row still counted below that is not the sample
#: itself. The other two *are* samples now -- `Isolate` was folded into `Sample`, and
#: `TimePoint` became a column on it -- so they ask their question directly rather than
#: through `_purely_ancestral`.
_SAMPLE_FROM_POPULATION = paths.down_chain("population")


def rebuild_sample_counts():
    """The `inventory` row: how many populations, time points and samples are live.

    Soft deletion is why `live_populations` filters both `deleted_at` columns. Removing an
    experiment sets its own flag and leaves everything below it in place, and this app's
    managers are deliberately unfiltered -- so these totals used to count every project and
    experiment anybody had ever removed. Both halves are needed: deleting a *project* does
    not stamp its experiments.
    """
    live_populations = Population.objects.filter(
        Q(experiment__deleted_at__isnull=True)
        & Q(experiment__project__deleted_at__isnull=True))

    population_count = live_populations.exclude(
        pk__in=_purely_ancestral(Population, _SAMPLE_FROM_POPULATION)).distinct().count()
    # Distinct (population, time point) pairs, where this counted `TimePoint` rows. It is
    # the same number for the same reason the sample count is: that row existed once per
    # pair, and only the import ever made one. What it cannot do any more is count a time
    # point that no sample sits at -- and such a row was unreachable from every listing
    # anyway, so it was never a number anybody could act on.
    #
    # `_evolved_samples` rather than `_purely_ancestral`: with the row gone, "a time point
    # whose every sample is ancestral" is just a pair no evolved sample holds.
    time_point_count = (_evolved_samples()
                        .filter(**{paths.to_population() + "__in": live_populations})
                        .exclude(**{paths.to_time_point_value() + "__isnull": True})
                        .values(paths.to_population(), paths.to_time_point_value())
                        .distinct().count())
    # The third number counted `Isolate` rows and counts samples now, which is the same
    # number: a sample was one run under one replicate under one isolate, and only the
    # import created any of them. What changes is that "a row whose every sample is
    # ancestral" is simply "an ancestral sample", so this drops out of `_purely_ancestral`
    # and excludes the designated ancestors directly.
    sample_count = (_evolved_samples()
                    .filter(**{paths.to_population() + "__in": live_populations})
                    .distinct().count())

    # One upsert where this was a create-if-empty followed by a blind `.all().update()` --
    # which wrote every row, the table having had no way to say it held only one.
    InstallationCounts.objects.update_or_create(
        name=InstallationCounts.INVENTORY,
        defaults={"data": {"population": population_count,
                           "time_point": time_point_count,
                           "sample": sample_count}})


def live_calls():
    """Every call the installation still has that counts, ancestors subtracted.

    One mutation in one sample can appear more than once, a row per caller that found it.
    Which of them leads makes no difference to a count of distinct pairs, so this skips the
    work of choosing (`merged_calls.counted_calls`) over every call in the installation.

    **The Overview applies no filter, deliberately.** It is an inventory of what the
    installation holds, and a frequency cutoff or ignored-gene list is one person's view of one
    experiment: a shared table cannot be keyed by reader. The designated ancestors *are*
    subtracted, because an ancestor is a fact about the dataset, and counting the starting line
    as evolution inflates the number this page exists to report. One exclusion covers every
    experiment -- see `exclude_all_ancestry` for why that is safe.
    """
    return exclude_all_ancestry(counting_calls(MutationCall.objects.filter(
        **{"%s__deleted_at__isnull" % _EXPERIMENT_PATH: True,
           "%s__project__deleted_at__isnull" % _EXPERIMENT_PATH: True})))


def rebuild_mutation_counts():
    """The `mutation_calls` and `unique_mutations` rows.

    A mutation counts once per sample, however many callers found it there.

    Tuples rather than model instances: counting needs two columns, and a `MutationCall` built
    whole is joined across six tables and carries two JSONFields.

    `type` is keyed by the vocabulary token and an unknown type is bucketed, so the types add
    up to the total. `category` is what the page's bar draws, and `experiment` is each
    experiment's share: a `Mutation` belongs to one experiment, so those add up as well.
    """
    from mutint_stats.counts import categorized

    call_types = Counter({mut_type: 0 for mut_type in MUTATION_TYPE_LIST})
    unique_types = Counter(call_types)
    seen = set()
    call_total = 0
    for _sample_id, mutation_id, mutation_type in live_calls().order_by().values_list(
            "sample_id", "mutation_id", "mutation__mutation_type").distinct().iterator(
                chunk_size=2000):
        call_total += 1
        bucket = _mutation_type_bucket(mutation_type)
        call_types[bucket] += 1
        if mutation_id not in seen:
            seen.add(mutation_id)
            unique_types[bucket] += 1

    categories, experiments = Counter(), Counter()
    for experiment_id, category in categorized(
            Mutation.objects.filter(pk__in=live_calls().values("mutation_id"))):
        categories[category] += 1
        experiments[str(experiment_id)] += 1

    for name, data in (
            (InstallationCounts.MUTATION_CALLS, {"total": call_total, "type": call_types}),
            (InstallationCounts.UNIQUE_MUTATIONS,
             {"total": len(seen), "type": unique_types,
              "category": categories, "experiment": experiments})):
        InstallationCounts.objects.update_or_create(name=name, defaults={"data": data})


def _mutation_type_bucket(mutation_type):
    """The type, or UNANNOTATED for one outside the vocabulary."""
    if mutation_type in MUTATION_TYPE_LIST:
        return mutation_type
    return UNANNOTATED


def rebuild_storage_unattributed():
    """The `storage_unattributed` row: bytes in the store that no row owns.

    The per-experiment sizes (`mutint_common.storage_registry`) count the filesystem indexed
    by the database, so a directory nothing points at is invisible to them by construction --
    and there are three ways one arises: a drop abandoned in `staging/` before the reaper
    runs, and the sample and experiment directories `./mutint delete` leaves behind, since it
    hard-deletes rows and touches no file. This is the line that makes them visible, and the
    dashboard's total the whole store rather than the part that is accounted for.

    Soft-deleted experiments are *not* orphans -- their rows exist and their sizes are
    attributed, under "awaiting purge" -- so both listings are set-differenced against every
    primary key, not the live ones. Tolerates a store that does not exist yet.
    """
    import os

    from mutint_common import store
    from mutint_common.storage_registry import directory_bytes
    from mutint_sample.models import Sample

    def orphan_bytes(subdir, known_ids):
        root = os.path.join(store.store_root(), subdir)
        total = 0
        try:
            names = os.listdir(root)
        except OSError:
            return 0
        for name in names:
            if name.isdigit() and int(name) in known_ids:
                continue
            total += directory_bytes(os.path.join(root, name))
        return total

    staging = directory_bytes(os.path.join(store.store_root(), "staging"))
    orphan_samples = orphan_bytes(
        "samples", set(Sample.objects.values_list("id", flat=True)))
    orphan_experiments = orphan_bytes(
        "experiments", set(Experiment.objects.values_list("id", flat=True)))
    InstallationCounts.objects.update_or_create(
        name=InstallationCounts.STORAGE_UNATTRIBUTED,
        defaults={"data": {"staging": staging,
                           "orphan_samples": orphan_samples,
                           "orphan_experiments": orphan_experiments,
                           "total": staging + orphan_samples + orphan_experiments}})
