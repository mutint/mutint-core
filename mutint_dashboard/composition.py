"""What the Overview's ring and map draw: one entry per experiment the reader can open.

Both name experiments, so unlike the totals above them they are the reader's own list. The
mutation counts are the stored ones (`rebuild_mutation_counts`); samples are counted here, one
query, leaving out the designated ancestors as the Samples total does.
"""

from django.db.models import Count

from mutint_dashboard.models import InstallationCounts
from mutint_dashboard.util import counts
from mutint_experiment import paths
from mutint_experiment.ancestor import exclude_ancestor_samples
from mutint_experiment.utils import get_all_user_exps
from mutint_import.organism import RANKS, ranks_of
from mutint_sample.models import Sample


def composition(user):
    experiments = list(get_all_user_exps(user).select_related("project")
                       .order_by("project__name", "name", "pk"))
    mutations = counts(InstallationCounts.UNIQUE_MUTATIONS).get("experiment") or {}
    path = paths.to_experiment_id()
    samples = dict(exclude_ancestor_samples(Sample.objects.filter(
        **{path + "__in": [experiment.id for experiment in experiments]}))
        .order_by().values_list(path).annotate(total=Count("pk")))

    ranks = [ranks_of(experiment.organism, experiment.lineage) for experiment in experiments]
    # A name NCBI was never asked about takes the phylum of another experiment of its genus.
    phyla = {rank["genus"]: rank["phylum"] for rank in ranks if rank["genus"] and rank["phylum"]}
    return [{
        "id": experiment.id,
        "name": experiment.name,
        "url": "/stats/?experiment_id=%d" % experiment.id,
        "project": experiment.project.name if experiment.project else "",
        "project_id": experiment.project_id,
        "organism": experiment.organism,
        "taxa": [rank[name] or (phyla.get(rank["genus"]) if name == "phylum" else None)
                 for name in RANKS],
        "mutations": mutations.get(str(experiment.id), 0),
        "samples": samples.get(experiment.id, 0),
    } for experiment, rank in zip(experiments, ranks)]
