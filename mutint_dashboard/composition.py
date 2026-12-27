"""What the Overview says of organisms: how many, and the ring and map.

The ring and map draw one entry per experiment the reader can open. Both name experiments, so unlike the totals above them they are the reader's own list. The
mutation counts are the stored ones (`rebuild_mutation_counts`); samples are counted here, one
query, leaving out the designated ancestors as the Samples total does.
"""

from collections import Counter

from django.db.models import Count

from mutint_common.organism_image_registry import image_for
from mutint_dashboard.models import InstallationCounts
from mutint_dashboard.util import counts
from mutint_experiment import paths
from mutint_experiment.ancestor import exclude_ancestor_samples
from mutint_experiment.models import Experiment, live
from mutint_experiment.utils import get_all_user_exps
from mutint_import.organism import RANKS, one_name_each, ranks_of
from mutint_sample.models import Sample


def organism_count():
    """How many species the installation's experiments are of, whoever is reading.

    Two strains are one organism; an experiment placed no closer than a genus counts as it.
    """
    return taxon_counts()["species"]


#: The ranks counted for a splash: one of them, and several.
RANK_WORDS = {"phylum": ("phylum", "phyla"), "class": ("class", "classes"),
              "order": ("order", "orders"), "family": ("family", "families"),
              "genus": ("genus", "genera"), "species": ("species", "species")}


def taxon_counts():
    """`{rank: n}` for the ranks of `RANK_WORDS`: how many the installation's experiments are of.

    A number names nothing, so unlike the ring this counts experiments the reader cannot open.
    A class, order or family is 0, not known, while any placed experiment has none: its lineage
    predates the ranks the ring does not draw, and a partial count would read as the whole one.
    """
    named = list(live(Experiment.objects).exclude(organism="")
                 .order_by("pk").values_list("organism", "lineage"))
    ranks = one_name_each([ranks_of(organism, lineage) for organism, lineage in named])
    distinct = {name: len({rank[name] for rank in ranks} - {None}) for name in RANK_WORDS}
    for name in ("class", "order", "family"):
        if any(rank["phylum"] and not rank[name] for rank in ranks):
            distinct[name] = 0
    distinct["species"] = len({rank["species"] or rank["genus"] or organism
                               for (organism, _), rank in zip(named, ranks)})
    return distinct


def taxon_ranks():
    """`[{"word", "n"}]` from phylum to species, less any rank not known."""
    return [{"word": RANK_WORDS[rank][n != 1], "n": n} for rank, n in taxon_counts().items() if n]


def pictured_organisms(user, limit=18):
    """Pictures for a grid, of the species with the most experiments first.

    A picture says what an experiment is of, so only the experiments this reader can open count.
    Each picture appears once, though two species may share a stand-in.
    """
    experiments = list(get_all_user_exps(user).exclude(organism="").order_by("pk"))
    ranks = one_name_each([ranks_of(experiment.organism, experiment.lineage)
                           for experiment in experiments])
    names = [rank["species"] or rank["genus"] or experiment.organism
             for experiment, rank in zip(experiments, ranks)]
    first = {}
    for name, experiment in zip(names, experiments):
        first.setdefault(name, experiment)
    found, drawn = [], set()
    for name, _ in Counter(names).most_common():
        picture = image_for(first[name].organism, first[name].lineage)
        if picture and picture["path"] not in drawn:
            drawn.add(picture["path"])
            found.append(picture)
    return found[:limit]


def composition(user):
    experiments = list(get_all_user_exps(user).select_related("project")
                       .order_by("project__name", "name", "pk"))
    mutations = counts(InstallationCounts.UNIQUE_MUTATIONS).get("experiment") or {}
    path = paths.to_experiment_id()
    samples = dict(exclude_ancestor_samples(Sample.objects.filter(
        **{path + "__in": [experiment.id for experiment in experiments]}))
        .order_by().values_list(path).annotate(total=Count("pk")))

    ranks = one_name_each([ranks_of(experiment.organism, experiment.lineage)
                           for experiment in experiments])
    return [{
        "id": experiment.id,
        "name": experiment.name,
        "url": "/stats/?experiment_id=%d" % experiment.id,
        "project": experiment.project.name if experiment.project else "",
        "project_id": experiment.project_id,
        "organism": experiment.organism,
        "taxa": [rank[name] for name in RANKS],
        "mutations": mutations.get(str(experiment.id), 0),
        "samples": samples.get(experiment.id, 0),
    } for experiment, rank in zip(experiments, ranks)]
