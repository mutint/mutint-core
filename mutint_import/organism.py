"""What organism an experiment is of, and where that sits in the tree of life.

`Experiment.organism` is a name -- "Escherichia coli B str. REL606" -- and stays free text,
because a lab strain often has no taxon of its own. Beside it are `tax_id`, the closest taxon
NCBI has, with its rank in `tax_rank`; and `lineage`, `[{"rank", "name", "tax_id"}, ...]` from
domain to strain, every rank of `HIERARCHY` NCBI gives. A person can type the name, or a tax ID, on the Edit page; `fill` supplies
one when nobody has, and never replaces one that is there.

**The name comes from what is already stored**, in this order: the reference's own header (a
GenBank `source` feature, which the stored GFF3 keeps on its `region` rows), the NCBI assembly
the reference was matched to, and a population's `species` and `strain`. The first two usually
carry the tax ID too, and then nothing is matched by name.

**The ranks come from NCBI Taxonomy**, because a GenBank lineage does not say which of its
names is the phylum. The ID or the organism name is all that is sent. It is a job, so no import
or save waits for NCBI, and nothing asks while a page renders. Without an answer the genus and
species are read off the name (`ranks_of`), which is right for a binomial and is only missing
the phylum.
"""

import logging
import os
import re
from urllib.parse import quote, unquote

from asgiref.local import Local
from django.core.signals import request_started
from django.db import transaction
from django.dispatch import receiver
from django.utils.html import escape
from django.utils.safestring import SafeData, mark_safe

from mutint_common import store
from mutint_common.store import REFERENCE_GFF3
from mutint_common.typography import NOT_A_BINOMIAL
from mutint_import import ncbi_fetch
from mutint_sample import ncbi

logger = logging.getLogger(__name__)

TAXONOMY_REPORT = "https://api.ncbi.nlm.nih.gov/datasets/v2/taxonomy/taxon/%s/dataset_report"

TAXON_PAGE = "https://www.ncbi.nlm.nih.gov/datasets/taxonomy/%d/"

#: A tax ID typed in place of a name: `413997`, `taxon:413997`, `txid413997`, `tax ID 413997`.
#: Nine digits, which is past every taxon there is and inside the column.
_TAX_ID = re.compile(r"(?i)^(?:tax(?:on|[ _]?id)?|txid)?[:\s]*(\d{1,9})$")

#: The ranks a lineage may hold above the strain, from the top. NCBI's `classification` keys.
HIERARCHY = ("domain", "realm", "kingdom", "phylum", "class", "order", "family", "genus", "species")

#: What the ring draws, from the centre out.
RANKS = ("phylum", "genus", "species", "strain")

MAX_LENGTH = 300

#: The four columns on `Experiment`, which are set together.
FIELDS = ("organism", "tax_id", "tax_rank", "lineage")


def _with_strain(species, strain):
    """"Escherichia coli" and "REL606" as one name; many records already say both in one."""
    species, strain = (species or "").strip(), (strain or "").strip()
    return species if not strain or strain in species else ("%s %s" % (species, strain)).strip()


def parse_tax_id(text):
    """The tax ID `text` is, or None when it is a name."""
    found = _TAX_ID.match((text or "").strip())
    return int(found.group(1)) if found else None


def _from_reference(experiment):
    """`(name, tax ID)` of the organism on the longest contig that names one, from the stored GFF3's header rows."""
    path = os.path.join(store.experiment_reference_dir(experiment.id), REFERENCE_GFF3)
    best, length = ("", None), 0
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
                    taxon = re.search(r"\btaxon:(\d{1,9})\b", unquote(columns[8]))
                    best = (name, int(taxon.group(1)) if taxon else None)
                    length = int(columns[4])
    except (OSError, ValueError):
        return "", None
    return best


def _from_populations(experiment):
    row = (experiment.population_set.exclude(species__isnull=True).exclude(species="")
           .order_by("pk").values_list("species", "strain").first())
    return _with_strain(*row) if row else ""


def find(experiment):
    """`(name, tax ID or None)` as the stored data gives them, or `("", None)`."""
    name, tax_id = _from_reference(experiment)
    if not name:
        name, tax_id = next(((assembly["organism"], assembly["tax_id"])
                             for assembly in ncbi.assemblies_for(experiment)
                             if assembly["organism"]), ("", None))
    return (name or _from_populations(experiment))[:MAX_LENGTH], tax_id


def fill(experiment, user=None):
    """Name the organism if nobody has. Returns whether it did.

    Called wherever a reference or a match lands, and **cannot raise**: it is a caption, and
    the import it follows is already done.
    """
    try:
        experiment.refresh_from_db(fields=list(FIELDS))
        if experiment.organism:
            return False
        name, tax_id = find(experiment)
        if not name:
            return False
        name_organism(experiment, name, tax_id=tax_id, user=user)
        return True
    except Exception:
        logger.exception("could not name the organism of experiment %s", experiment.id)
        return False


def name_organism(experiment, name, tax_id=None, user=None):
    """Set the organism and ask, in the background, where it belongs.

    `name` may be a tax ID. It stands as the organism until NCBI has said what it is called.
    """
    experiment.organism = (name or "").strip()[:MAX_LENGTH]
    experiment.tax_id = tax_id or parse_tax_id(experiment.organism)
    experiment.tax_rank = ""
    experiment.lineage = []
    experiment.save(update_fields=list(FIELDS))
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


def _report(asked):
    """NCBI's `taxonomy` record for a name or a tax ID, or {} when it knows no such taxon."""
    payload = ncbi_fetch._datasets_json(
        TAXONOMY_REPORT % quote(str(asked), safe=""), {}, str(asked))
    reports = payload.get("reports") or [{}]
    return reports[0].get("taxonomy") or {}


def look_up(name, tax_id=None):
    """The organism's columns as NCBI has them, or None when it knows neither it nor its species.

    The ID first, which needs no matching; then the whole name; then its first two words, since
    a strain nobody registered is still of a species somebody did. Raises
    `ncbi_fetch.FetchError` when NCBI cannot be asked.
    """
    words = [] if parse_tax_id(name) else name.split()
    for asked in dict.fromkeys(filter(None, (tax_id, " ".join(words), " ".join(words[:2])))):
        taxon = _report(asked)
        ranks = taxon.get("classification") or {}
        lineage = [{"rank": rank, "name": ranks[rank]["name"], "tax_id": ranks[rank].get("id")}
                   for rank in HIERARCHY if (ranks.get(rank) or {}).get("name")]
        if not any(entry["rank"] in RANKS for entry in lineage):
            continue
        found = taxon.get("tax_id")
        matched = (taxon.get("current_scientific_name") or {}).get("name") or ""
        species = ranks.get("species") or {}
        at_species = found == species.get("id")
        # The name says more than the taxon does: a strain NCBI has no taxon for. A binomial
        # never does, or a species renamed since would be a strain of itself.
        if (species and asked != name and len(words) > 2 and name != matched
                and (at_species or name.startswith(matched + " "))):
            lineage.append({"rank": "strain", "name": name, "tax_id": None})
        elif species and not at_species:
            lineage.append({"rank": "strain", "name": matched or name, "tax_id": found})
        rank = (taxon.get("rank") or "").replace("_", " ").lower()
        return {"organism": name if words else matched or name, "tax_id": found,
                "tax_rank": "" if rank == "no rank" else rank, "lineage": lineage}
    return None


def store_lineage(experiment):
    """Look the experiment's organism up and keep the answer. Returns the lineage."""
    name = experiment.organism
    # An ID NCBI does not know is not kept: it would be a link to nothing.
    found = look_up(name, experiment.tax_id) or {
        "organism": name, "tax_id": None, "tax_rank": "", "lineage": []}
    # Only if it is still what was asked about: somebody may have edited it since.
    type(experiment).objects.filter(
        pk=experiment.pk, organism=name, tax_id=experiment.tax_id).update(**found)
    for field, value in found.items():
        setattr(experiment, field, value)
    return experiment.lineage


def has_hierarchy(lineage):
    """Whether a lineage has the ranks the ring does not draw. One without was stored before they
    were kept, and `./mutint organisms --fill` asks for it again."""
    return any(entry["rank"] not in RANKS for entry in lineage or ())


def taxon_url(tax_id):
    return TAXON_PAGE % tax_id if tax_id else ""


def ranks_of(organism, lineage):
    """`{rank: (name, tax ID) or (None, None)}`, from the lineage or else from the name itself."""
    ranks = dict.fromkeys(HIERARCHY + ("strain",), (None, None))
    ranks.update({entry["rank"]: (entry["name"], entry.get("tax_id")) for entry in lineage or ()
                  if entry.get("rank") in ranks})
    words = [] if parse_tax_id(organism) else (organism or "").split()
    if words and not lineage:
        ranks["genus"] = (words[0], None)
        if len(words) > 1:
            ranks["species"] = (" ".join(words[:2]), None)
        if len(words) > 2:
            ranks["strain"] = (organism, None)
    return ranks


def one_name_each(ranks):
    """The same rows with each taxon under one name, so the ring draws it as one wedge.

    `ranks` is a list of `ranks_of`. NCBI renames taxa, so two experiments looked up at
    different times can carry one ID under two names: the later row's is used. A name with no
    ID joins the taxon of that name, which is what places an experiment NCBI was never asked
    about, and takes its phylum and the other ranks above genus from another of its genus.
    """
    ids, names, above = {}, {}, {}
    higher = HIERARCHY[:HIERARCHY.index("genus")]
    for row in ranks:
        for rank, (name, tax_id) in row.items():
            if tax_id:
                ids[rank, name] = tax_id
                names[tax_id] = name
        above.setdefault(row["genus"][0], {}).update(
            {rank: row[rank] for rank in higher if row[rank][0]})
    named = []
    for row in ranks:
        row = dict(row)
        if row["genus"][0]:
            row.update({rank: taxon for rank, taxon in above[row["genus"][0]].items()
                        if not row[rank][0]})
        named.append({rank: names.get(tax_id or ids.get((rank, name)), name)
                      for rank, (name, tax_id) in row.items()})
    return named


def names_in_prose(organism, lineage):
    """How prose may name an organism, for setting in italics: `Escherichia coli`, `E. coli` and
    `Escherichia`, longest first. None for a virus, whose name is not a binomial."""
    ranks = ranks_of(organism, lineage)
    genus, species = ranks["genus"][0] or "", ranks["species"][0] or ""
    if not re.fullmatch(r"[A-Z][a-z]+", genus) or NOT_A_BINOMIAL.search(species):
        return []
    if re.fullmatch(genus + r" [a-z][a-z-]+", species):
        return [species, "%s. %s" % (genus[0], species.split()[1]), genus]
    return [genus]


def wrap_names(html, names):
    """`html`, already escaped, with each of `names` in `<i>`. "E.coli" is "E. coli" too."""
    if not names:
        return html
    pattern = "|".join(re.escape(name).replace(r"\.\ ", r"\.\s?")
                       for name in sorted(names, key=len, reverse=True))
    return re.sub(r"(?<![\w-])(%s)(?![\w-])" % pattern, r"<i>\1</i>", html)


#: The names `italicize_names` looks for, read once a request.
_known = Local()


@receiver(request_started)
def _forget_names(**kwargs):
    _known.names = None


def italicize_names(text):
    """Somebody's own text, escaped, with the organisms this installation has experiments on in
    italics wherever it names one. Only those: a guess would slant ordinary words."""
    from mutint_experiment.models import Experiment, live

    if isinstance(text, SafeData):
        return text
    if getattr(_known, "names", None) is None:
        _known.names = {name for organism, lineage in live(Experiment.objects).exclude(
                            organism="").values_list("organism", "lineage")
                        for name in names_in_prose(organism, lineage)}
    return mark_safe(wrap_names(str(escape(text or "")), _known.names))
