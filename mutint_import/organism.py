"""What organism an experiment is of, and where that sits in the tree of life.

`Experiment.organism` is a name -- "Escherichia coli B str. REL606" -- and
`Experiment.lineage` is `[{"rank", "name"}, ...]` from phylum to strain. A person can type the
name on the Edit page; `fill` supplies it when nobody has, and never replaces one that is there.

**The name comes from what is already stored**, in this order: the reference's own header (a
GenBank ORGANISM line, which the stored GFF3 keeps on its `region` rows), the NCBI assembly the
reference was matched to, and a population's `species` and `strain`.

**The ranks come from NCBI Taxonomy**, because a GenBank lineage does not say which of its
names is the phylum. The organism name is all that is sent. It is a job, so no import or save
waits for NCBI, and nothing asks while a page renders. Without an answer the genus and species
are read off the name (`ranks_of`), which is right for a binomial and is only missing the phylum.
"""

import logging
import os
from urllib.parse import quote, unquote

from django.db import transaction

from mutint_common import store
from mutint_common.store import REFERENCE_GFF3
from mutint_import import ncbi_fetch
from mutint_sample import ncbi

logger = logging.getLogger(__name__)

TAXONOMY_REPORT = "https://api.ncbi.nlm.nih.gov/datasets/v2/taxonomy/taxon/%s/dataset_report"

#: What the ring draws, from the centre out.
RANKS = ("phylum", "genus", "species", "strain")

MAX_LENGTH = 300


def _with_strain(species, strain):
    """"Escherichia coli" and "REL606" as one name; many records already say both in one."""
    species, strain = (species or "").strip(), (strain or "").strip()
    return species if not strain or strain in species else ("%s %s" % (species, strain)).strip()


def _from_reference(experiment):
    """The organism on the longest contig that names one, from the stored GFF3's header rows."""
    path = os.path.join(store.experiment_reference_dir(experiment.id), REFERENCE_GFF3)
    best, length = "", 0
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if line.startswith("#"):
                    if line.startswith("##FASTA"):
                        break
                    continue
                columns = line.rstrip("\n").split("\t")
                # The region rows come first, so this never reads the features or the bases.
                if len(columns) < 9 or columns[2] != "region":
                    break
                fields = dict(pair.split("=", 1) for pair in columns[8].split(";") if "=" in pair)
                name = _with_strain(unquote(fields.get("organism", "").split(",")[0]),
                                    unquote(fields.get("strain", "").split(",")[0]))
                if name and int(columns[4]) > length:
                    best, length = name, int(columns[4])
    except (OSError, ValueError):
        return ""
    return best


def _from_populations(experiment):
    row = (experiment.population_set.exclude(species__isnull=True).exclude(species="")
           .order_by("pk").values_list("species", "strain").first())
    return _with_strain(*row) if row else ""


def find(experiment):
    """The name the stored data gives this experiment's organism, or ""."""
    name = _from_reference(experiment)
    if not name:
        name = next((assembly["organism"] for assembly in ncbi.assemblies_for(experiment)
                     if assembly["organism"]), "")
    return (name or _from_populations(experiment))[:MAX_LENGTH]


def fill(experiment, user=None):
    """Name the organism if nobody has. Returns whether it did.

    Called wherever a reference or a match lands, and **cannot raise**: it is a caption, and
    the import it follows is already done.
    """
    try:
        experiment.refresh_from_db(fields=["organism", "lineage"])
        if experiment.organism:
            return False
        name = find(experiment)
        if not name:
            return False
        name_organism(experiment, name, user=user)
        return True
    except Exception:
        logger.exception("could not name the organism of experiment %s", experiment.id)
        return False


def name_organism(experiment, name, user=None):
    """Set the organism and ask, in the background, for its ranks."""
    experiment.organism = (name or "").strip()[:MAX_LENGTH]
    experiment.lineage = []
    experiment.save(update_fields=["organism", "lineage"])
    if experiment.organism:
        transaction.on_commit(lambda: _enqueue(experiment, user))


def _enqueue(experiment, user):
    from mutint_import import tasks
    from mutint_jobs import jobs

    try:
        jobs.enqueue(tasks.look_up_lineage, experiment.id, user=user, component="mutint-core",
                     experiment=experiment,
                     label="Look up %s in NCBI Taxonomy" % experiment.organism)
    except Exception:
        logger.exception("could not queue the lineage of experiment %s", experiment.id)


def look_up(name):
    """`lineage` for an organism name, or [] when NCBI knows neither it nor its species.

    The whole name first, then its first two words: a strain nobody registered is still of a
    species somebody did. Raises `ncbi_fetch.FetchError` when NCBI cannot be asked.
    """
    words = name.split()
    for asked in dict.fromkeys((name, " ".join(words[:2]))):
        payload = ncbi_fetch._datasets_json(TAXONOMY_REPORT % quote(asked, safe=""), {}, asked)
        reports = payload.get("reports") or [{}]
        ranks = (reports[0].get("taxonomy") or {}).get("classification") or {}
        found = {rank: (ranks.get(rank) or {}).get("name") for rank in RANKS[:3]}
        if found["genus"] or found["species"]:
            # More than a binomial: a species NCBI has since renamed differs from `name`
            # without being a strain of itself.
            found["strain"] = name if len(words) > 2 and name != found["species"] else None
            return [{"rank": rank, "name": found[rank]} for rank in RANKS if found.get(rank)]
    return []


def store_lineage(experiment):
    """Look the experiment's organism up and keep the answer. Returns the lineage."""
    name = experiment.organism
    lineage = look_up(name) if name else []
    # Only if it is still the name that was asked about: somebody may have edited it since.
    type(experiment).objects.filter(pk=experiment.pk, organism=name).update(lineage=lineage)
    experiment.lineage = lineage
    return lineage


def ranks_of(organism, lineage):
    """`{rank: name or None}` for the ring, from the lineage or else from the name itself."""
    ranks = dict.fromkeys(RANKS)
    ranks.update({entry["rank"]: entry["name"] for entry in lineage or ()
                  if entry.get("rank") in ranks})
    words = (organism or "").split()
    if words and not (ranks["genus"] or ranks["species"]):
        ranks["genus"] = words[0]
        if len(words) > 1:
            ranks["species"] = " ".join(words[:2])
        if len(words) > 2:
            ranks["strain"] = organism
    return ranks
