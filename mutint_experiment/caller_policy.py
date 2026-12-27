"""Which callers' results an experiment counts.

Every caller counts until an editor unticks it on the Callers page. **What is stored is the ones
that do not**, so a caller imported later counts from the start, as every other choice of what
to hide in this product works.

It is a fact about the dataset, like the designated ancestor: shared, attributed, and followed
by everything computed or stored. `mutint_sample.merged_calls` applies it. Two things do not
follow it. The ancestor's mutations are subtracted whoever called them (`ancestor.py`), and
Curate and the `.gd`, VCF and archive files deal in what is stored.

A reader can hide more callers for themselves, which is `mutint_filter.view_filter`'s.

`callers.MANUAL` stands for every call no call set claims: those added by hand, and those from
before calls said who made them.
"""

from django.utils import timezone

from mutint_experiment.models import Experiment
from mutint_experiment.permissions import ExperimentLocked


def not_counted(experiment):
    """The unticked callers of an experiment, as a tuple of slugs."""
    return tuple((experiment.caller_policy or {}).get("not_counted") or ())


def not_counted_by_id(experiment_id):
    stored = (Experiment.objects.filter(pk=experiment_id)
              .values_list("caller_policy", flat=True).first())
    return tuple((stored or {}).get("not_counted") or ())


def all_not_counted():
    """`{experiment id: (caller, ...)}` for the experiments that leave some caller out."""
    return {pk: tuple(policy["not_counted"]) for pk, policy in
            Experiment.objects.filter(caller_policy__isnull=False)
            .values_list("pk", "caller_policy") if (policy or {}).get("not_counted")}


def experiments_leaving_out():
    """`{caller: [experiment id, ...]}`: `all_not_counted` the other way round.

    For a query, which then needs one condition per caller left out somewhere rather than one
    per experiment that leaves one out.
    """
    found = {}
    for experiment_id, names in all_not_counted().items():
        for name in names:
            found.setdefault(name, []).append(experiment_id)
    return found


def set_not_counted(experiment, names, user=None):
    """Store which callers do not count; none of them clears the setting. No rebuild.

    Whether anything changed.
    """
    if experiment.is_locked:
        raise ExperimentLocked(experiment.lock_message())
    from mutint_sample.callers import slugs

    names = list(slugs(names))
    if names == sorted(not_counted(experiment)):
        return False
    experiment.caller_policy = {
        "not_counted": names,
        "set_by": user.get_username() if getattr(user, "is_authenticated", False) else "",
        "set_at": timezone.now().isoformat(),
    } if names else None
    experiment.save(update_fields=["caller_policy"])
    return True


def preview(experiment, names):
    """What counting without `names` would do: `{gained, lost, calls, no_results}`.

    `gained` and `lost` are mutations of the experiment, the ancestor's subtracted; `calls` is
    how many mutations counted in each sample come to altogether; `no_results` is the labels of
    the samples that some caller was run on and none that would count.
    """
    from mutint_experiment import paths
    from mutint_experiment.ancestor import exclude_ancestry
    from mutint_sample.merged_calls import primary_calls, without_callers
    from mutint_sample.models import CallSet, MutationCall
    from mutint_sample.util import get_ordered_sample_queryset

    names = set(names)
    samples = {sample.id: sample for sample in get_ordered_sample_queryset(experiment.id)}

    def counted(left_out):
        return set(without_callers(primary_calls(exclude_ancestry(
            MutationCall.objects.filter(sample_id__in=samples, present=True), experiment.id)),
            left_out).order_by().values_list("sample_id", "mutation_id").distinct())

    now, then = counted(set(not_counted(experiment))), counted(names)
    before, after = {pair[1] for pair in now}, {pair[1] for pair in then}
    run = {}
    for sample_id, caller in CallSet.objects.filter(
            **{"sample__" + paths.to_experiment(): experiment}).values_list("sample_id", "caller"):
        run.setdefault(sample_id, set()).add(caller)
    carrying = {pair[0] for pair in then}
    return {"gained": len(after - before), "lost": len(before - after), "calls": len(then),
            "no_results": [samples[pk].label for pk in samples
                           if pk in run and not run[pk] - names and pk not in carrying]}


def sentence(names):
    """What a page says about the callers its experiment leaves out, or ""."""
    from mutint_sample.callers import label_list

    if not names:
        return ""
    if list(names) == ["manual"]:
        return "Mutations added by hand are not counted in this experiment."
    return "Results from %s are not counted in this experiment." % label_list(names)
