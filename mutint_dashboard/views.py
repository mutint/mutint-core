import logging
import time

from django.shortcuts import render

from mutint_common.logger import join_extras, user_extra
from mutint_common.rebuild_registry import ensure_fresh
from mutint_common.storage_registry import (
    UNATTRIBUTED_REBUILD, bytes_by_kind, database_bytes, ensure_measured,
    stale_experiment_ids,
)
from mutint_common.util import get_user_context
from mutint_dashboard.composition import composition, organism_count
from mutint_dashboard.models import InstallationCounts
from mutint_dashboard.util import counts
from mutint_experiment import categories
from mutint_experiment.models import Experiment, Project, live
from mutint_experiment.utils import get_all_user_exps
from mutint_sample.views.common import MUTATION_TYPE_LABELS, MUTATION_TYPE_LIST
from mutint_stats.counts import count_funnel
from mutint_stats.tiles import tile

logger = logging.getLogger(__name__)


def overview(request):
    """The installation's Overview: how much there is, and what kinds of mutation.

    The totals are the installation's, whoever is reading.
    """
    start_time = time.time()
    # The lazy half of the rebuild contract: marking the totals stale is cheap and recounting
    # them is not, so the first view after a change pays once. Cannot raise.
    ensure_fresh('sample_counts')
    ensure_fresh('mutation_counts')

    unique = counts(InstallationCounts.UNIQUE_MUTATIONS)
    context = get_user_context(request.user)
    context.update({
        "tiles": installation_tiles(unique.get("total", 0)),
        "composition": composition(request.user),
        "category_bars": category_bars(request.user),
        "count_funnel": count_funnel(unique.get("category") or {}),
    })
    response = render(request, "dashboard/overview.html", context)
    logger.info("overview performance", extra=join_extras(
        user_extra(request), {"time taken": time.time() - start_time}))
    return response


def category_bars(user):
    """The study categories of the experiments this reader can open, the most used first: each
    with `n` and the `width` of its bar against the longest."""
    bars = sorted(categories.counts(get_all_user_exps(user)), key=lambda one: (-one.n, one.name))
    for one in bars:
        one.width = round(100 * one.n / bars[0].n, 1)
    return bars


def storage(request):
    """Manage > Storage: what the store holds across the installation. Superusers only, the
    gate its menu entry has."""
    context = get_user_context(request.user)
    if not request.user.is_superuser:
        return render(request, "403.html", context, status=403)
    context.update(storage_context())
    return render(request, "dashboard/storage.html", context)


def installation_tiles(mutations, with_organisms=True):
    count = get_general_count_dict()
    organisms = with_organisms and organism_count()
    return [
        tile(count["project"], "Project", url="/project/", kind="project", large=True),
        tile(count["experiment"], "Experiment", url="/experiment/", kind="experiment",
             large=True),
        *([tile(organisms, "Organism", large=True)] if organisms else []),
        tile(count["population"], "Population"),
        tile(count["time_point"], "Time point"),
        tile(count["sample"], "Sample"),
        tile(mutations, "Mutation"),
    ]


def type_rows(calls, unique):
    """`(label, total, unique)` per mutation type, for a deployment's splash page.

    `mutint_home` hands it to `home/splash.html`, which core does not ship; nothing in core
    renders it.
    """
    calls, unique = calls.get("type") or {}, unique.get("type") or {}
    return [(MUTATION_TYPE_LABELS[token], calls.get(token, 0), unique.get(token, 0))
            for token in MUTATION_TYPE_LIST]


def get_general_count_dict():
    count_dict = dict()
    # `live()`, not `.count()`. Deletion here is soft, so the unfiltered managers still
    # carry every project and experiment anybody has ever removed -- and this page was
    # counting them.
    count_dict['experiment'] = live(Experiment.objects).count()
    count_dict['project'] = live(Project.objects).count()

    inventory = counts(InstallationCounts.INVENTORY)
    for thing in ('population', 'time_point', 'sample'):
        count_dict[thing] = inventory.get(thing, 0)
    return count_dict


def storage_context():
    """The Storage page: what the store holds, and how much of it is accounted for.

    Measures every live experiment whose sizes are stale before summing, as an experiment's
    Edit page measures one -- this page is an inventory of the installation, and a total that
    silently leaves out the experiments imported since the last view is not one. The first
    view after this feature ships therefore walks every experiment once;
    `./mutint rebuild --all --only storage` pays that from a shell instead.

    Three numbers beside the total, each answering a different "where did the rest go":
    per kind, so a deployment knows whether it is the BAMs or the reports; awaiting purge,
    the sizes of soft-deleted experiments that `purge_deleted` will free; and unattributed,
    the bytes nothing in the database points at (see `rebuild_storage_unattributed`). And
    the database itself, which is the other thing a deployment's disk is holding.
    """
    from django.db.models import Q, Sum

    from mutint_common.models import StorageUsage

    live_experiments = live(Experiment.objects.all())
    live_ids = list(live_experiments.values_list("id", flat=True))
    unmeasured = 0
    for experiment_id in stale_experiment_ids(live_ids):
        if not ensure_measured(experiment_id):
            unmeasured += 1
    ensure_fresh(UNATTRIBUTED_REBUILD)

    kinds = bytes_by_kind(live_experiments)
    awaiting_purge = (StorageUsage.objects
                      .filter(Q(experiment__deleted_at__isnull=False)
                              | Q(experiment__project__deleted_at__isnull=False))
                      .aggregate(total=Sum("bytes"))["total"]) or 0
    unattributed = counts(InstallationCounts.STORAGE_UNATTRIBUTED)
    return {
        "storage_kinds": kinds,
        "storage_total": sum(size for _, _, size in kinds),
        "storage_awaiting_purge": awaiting_purge,
        "storage_unattributed": unattributed.get("total", 0),
        "storage_unmeasured": unmeasured,
        "storage_database": database_bytes(),
    }
