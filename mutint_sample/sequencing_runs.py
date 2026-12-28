"""Which public sequencing run each sample came from.

A `SequencingRun` is one run in the read archives (SRR, ERR or DRR) with what the archive says
of it; a `SampleRun` says a sample came from it, and on what grounds. This module is the only
writer of both.

**Not `Sample.inputs`.** That list means *made from these reads*, and a component may download
and align whatever it names. A pairing a curator inferred from a sample's name does not belong
there. Nor is it `Sample.sequencing`, which is the reference and date its file's header gave.

**MutInt's own pairings follow the inputs.** A sample made from a downloaded run, or whose
read files are named for one, is paired with it by `refresh_from_inputs`, which every writer
of a sample's inputs calls. Those rows are redone whenever the inputs change; a row a person
entered is never touched by it.

**A run is reached only through a sample the reader can open**, so a number used by a private
project is neither found nor counted for anybody else.
"""

import re
from collections import OrderedDict

from django.db import transaction
from django.utils import timezone

from mutint_sample.models import SampleRun, SequencingRun

#: A run named in a file name or an address. Not `\b`: `_` is a word character, so that
#: misses `SRR7892090_R1`.
RUN_IN_TEXT = re.compile(r"(?<![A-Za-z])[SED]RR\d{5,}(?!\d)")

#: Which column a number of each shape is kept in.
SHAPES = (
    ("accession", re.compile(r"^[SED]RR\d{5,}$")),
    ("experiment", re.compile(r"^[SED]RX\d{5,}$")),
    ("submission", re.compile(r"^[SED]RA\d{5,}$")),
    ("biosample", re.compile(r"^SAM(?:N|EA|D)\d{5,}$")),
    ("biosample_alias", re.compile(r"^[SED]RS\d{5,}$")),
    ("study", re.compile(r"^PRJ(?:NA|EB|DB)\d+$")),
    ("study_alias", re.compile(r"^[SED]RP\d{5,}$")),
)

#: The archive's facts about a run, in the order a spreadsheet lists them.
FACTS = ("experiment", "submission", "biosample", "biosample_alias", "study", "study_alias",
         "submitted_name", "reads", "layout")

#: What a person may give as the basis, strongest first.
CHOICES = tuple((key, label) for key, label in SampleRun.BASES if key not in SampleRun.AUTOMATIC)

#: A sample with fewer than this share of its run's reads is marked partial.
PARTIAL_BELOW = 0.9

ARCHIVE_URL = "https://www.ebi.ac.uk/ena/browser/view/%s"

_STRENGTH = {key: rank for rank, (key, _) in enumerate(SampleRun.BASES)}


class RunError(ValueError):
    """A pairing cannot be recorded as asked; the message is for the person who asked."""


def clean(number):
    return (number or "").strip().upper()


def column_for(number):
    """The `SequencingRun` column a number of this shape is kept in, or None."""
    number = clean(number)
    for column, shape in SHAPES:
        if shape.match(number):
            return column
    return None


def is_run(number):
    return column_for(number) == "accession"


def runs_in(text):
    """The run numbers named in a file name or address, once each, in order."""
    return list(OrderedDict.fromkeys(RUN_IN_TEXT.findall(str(text or ""))))


def url_for(number):
    """Where the archive shows this run, sample or study."""
    return ARCHIVE_URL % number if number else None


# --- reading --------------------------------------------------------------------------------


def runs_for(sample):
    """A sample's pairings, strongest basis first. Reads `sample_runs.all()`, so a caller
    listing many samples can prefetch `sample_runs__run`."""
    if sample.pk is None:
        return []
    return sorted(sample.sample_runs.all(),
                  key=lambda one: (_STRENGTH.get(one.basis, 99), one.run.accession))


def is_partial(sample, run):
    """Whether the sample holds under 90% of its run's reads; None where either is unknown.

    breseq counts both reads of a pair and the archive usually counts the pair once, so a
    complete paired sample has about twice the run's count, and for some submissions about
    the same. Under 90% is partial either way.
    """
    have = sample.breseq.get("reads")
    try:
        have = int(have)
    except (TypeError, ValueError):
        return None
    # A stored nought is a sample whose count was never read, not one with no reads.
    if not have or not run.reads:
        return None
    return have < PARTIAL_BELOW * run.reads


def shown(sample):
    """A sample's runs as a page draws them."""
    rows = []
    for pairing in runs_for(sample):
        run = pairing.run
        rows.append({
            "pairing": pairing, "run": run, "accession": run.accession,
            "url": url_for(run.accession),
            "basis": pairing.basis, "basis_label": pairing.get_basis_display(),
            "inferred": pairing.is_inferred, "automatic": pairing.is_automatic,
            "partial": bool(is_partial(sample, run)),
            "sample_reads": sample.breseq.get("reads") or None,
            "note": pairing.note,
            "others": [{"label": label, "number": number, "url": url_for(number)}
                       for label, number in (("experiment", run.experiment),
                                             ("BioSample", run.biosample or run.biosample_alias),
                                             ("study", run.study or run.study_alias)) if number],
        })
    return rows


def described(sample):
    """A sample's runs as an archive and the API carry them."""
    rows = []
    for pairing in runs_for(sample):
        run = pairing.run
        row = {"run": run.accession, "basis": pairing.basis, "note": pairing.note,
               "inferred": pairing.is_inferred, "partial": is_partial(sample, run)}
        row.update({fact: getattr(run, fact) for fact in FACTS})
        rows.append(row)
    return rows


def studies_of(experiment):
    """What an experiment's Overview says: `{studies, with_run, samples}`, or None when none
    of its samples but the ancestor has a run. `studies` is `[{number, url, samples}]`, most samples first."""
    from mutint_sample.models import Sample

    # The designated ancestor is left out, as the tiles beside this leave it out.
    pairs = (SampleRun.objects.filter(sample__population__experiment=experiment)
             .exclude(sample_id=experiment.ancestor_id)
             .values_list("sample_id", "run__study", "run__study_alias"))
    with_run, by_study = set(), {}
    for sample_id, study, alias in pairs:
        with_run.add(sample_id)
        if study or alias:
            by_study.setdefault(study or alias, set()).add(sample_id)
    if not with_run:
        return None
    return {
        "studies": [{"number": number, "url": url_for(number), "samples": len(samples)}
                    for number, samples in sorted(by_study.items(),
                                                  key=lambda one: (-len(one[1]), one[0]))],
        "with_run": len(with_run),
        "samples": (Sample.objects.filter(population__experiment=experiment)
                    .exclude(pk=experiment.ancestor_id).count()),
    }


def find(number, user=None, experiments=None):
    """The samples recorded as coming from this run, experiment, submission, BioSample or
    study, among experiments `user` can open (or `experiments`, for a caller with its own
    rule). An empty queryset for a number of no such shape, and for one nobody may see."""
    from mutint_sample.models import Sample

    number, column = clean(number), column_for(number)
    if column is None:
        return Sample.objects.none()
    if experiments is None:
        from mutint_experiment.utils import get_all_user_exps
        experiments = get_all_user_exps(user)
    return (Sample.objects
            .filter(**{"sample_runs__run__" + column: number},
                    population__experiment__in=experiments.order_by().values("pk"))
            .select_related("population__experiment")
            .order_by("population__experiment__name", "population__name", "time_point",
                      "name", "pk")
            .distinct())


# --- writing --------------------------------------------------------------------------------


def _run(accession):
    return SequencingRun.objects.get_or_create(accession=accession)[0]


def named_by_inputs(sample):
    """`{run: basis}` for the runs a sample's inputs name: downloaded, or in a file's name."""
    from mutint_sample import inputs

    wanted = OrderedDict()
    for entry in sample.inputs:
        value = str(entry.get("value") or "")
        if entry.get("kind") == inputs.KIND_SRA:
            for accession in runs_in(value.upper()):
                wanted[accession] = SampleRun.DOWNLOADED
        elif entry.get("kind") == inputs.KIND_READS:
            for accession in runs_in(value):
                wanted.setdefault(accession, SampleRun.READ_FILES)
    return wanted


def refresh_from_inputs(sample, dry_run=False):
    """Make MutInt's own pairings for `sample` match what its inputs name.

    `(added, removed)`, as run numbers. A pairing a person entered is left exactly as it is,
    whether or not the inputs name its run.
    """
    if sample.pk is None:
        return [], []
    wanted = named_by_inputs(sample)
    existing = {pairing.run.accession: pairing
                for pairing in SampleRun.objects.filter(sample=sample).select_related("run")}
    removed = [accession for accession, pairing in existing.items()
               if pairing.is_automatic and accession not in wanted]
    added = [accession for accession in wanted if accession not in existing]
    if dry_run or not (added or removed or wanted):
        return added, removed
    with transaction.atomic():
        for accession in removed:
            existing[accession].delete()
        for accession, basis in wanted.items():
            pairing = existing.get(accession)
            if pairing is None:
                SampleRun.objects.create(sample=sample, run=_run(accession), basis=basis,
                                         recorded_at=timezone.now())
            elif pairing.is_automatic and pairing.basis != basis:
                pairing.basis = basis
                pairing.save(update_fields=["basis"])
    return added, removed


def check_pairing(sample, accession, basis, existing=None):
    """Why this pairing cannot be recorded, or None.

    `downloaded` and `read_files` are MutInt's to give: allowed only where the sample's
    inputs do name the run.
    """
    if not is_run(accession):
        return "%s is not a run number (SRR, ERR or DRR and digits)." % (accession or "Nothing")
    if basis not in _STRENGTH:
        return "%r is not a basis. Use one of: %s." % (basis, ", ".join(_STRENGTH))
    if basis in SampleRun.AUTOMATIC:
        if existing is not None and existing.basis == basis:
            return None
        if named_by_inputs(sample).get(accession) != basis:
            return ("%s is not what this sample's reads say (%s is for MutInt to record)."
                    % (accession, basis))
    return None


def pair(sample, accession, basis, note="", user=None):
    """Record that `sample` came from run `accession`. `"added"`, `"changed"` or None for no
    change. The caller has run `check_pairing`."""
    note = (note or "").strip()
    pairing = SampleRun.objects.filter(sample=sample, run__accession=accession).first()
    automatic = basis in SampleRun.AUTOMATIC
    if pairing is None:
        SampleRun.objects.create(sample=sample, run=_run(accession), basis=basis, note=note,
                                 recorded_by=None if automatic and not note else user,
                                 recorded_at=timezone.now())
        return "added"
    if pairing.basis == basis and pairing.note == note:
        return None
    pairing.basis, pairing.note = basis, note
    pairing.recorded_by, pairing.recorded_at = user, timezone.now()
    pairing.save(update_fields=["basis", "note", "recorded_by", "recorded_at"])
    return "changed"


def save_pairings(sample, rows, user):
    """Make a sample's pairings exactly `rows`, each `{run, basis, note}`: what Edit sample
    posts. `RunError` naming every bad row, and then nothing is changed."""
    existing = {pairing.run.accession: pairing
                for pairing in SampleRun.objects.filter(sample=sample).select_related("run")}
    wanted, problems = OrderedDict(), []
    for row in rows:
        accession = clean(row.get("run"))
        basis = (row.get("basis") or "").strip()
        if not accession and not (row.get("note") or "").strip():
            continue
        problem = check_pairing(sample, accession, basis, existing.get(accession))
        if problem is None and accession in wanted:
            problem = "%s is listed twice." % accession
        if problem:
            problems.append(problem)
        else:
            wanted[accession] = (basis, row.get("note") or "")
    if problems:
        raise RunError("\n".join(problems))
    with transaction.atomic():
        for accession, pairing in existing.items():
            if accession not in wanted:
                pairing.delete()
        for accession, (basis, note) in wanted.items():
            pair(sample, accession, basis, note, user)


def fill_run(run, facts, looked_up=False, dry_run=False):
    """Fill a run's blank facts from `facts`, changing nothing it already says.

    `(filled, disagreements)`: the columns filled, and `[(column, have, given)]` where the run
    already said something else.
    """
    filled, disagreements = [], []
    for fact in FACTS:
        given = facts.get(fact)
        if fact == "reads":
            try:
                given = int(given) if given not in (None, "") else None
            except (TypeError, ValueError):
                given = None
        else:
            given = str(given or "").strip()
            given = given.upper() if fact != "submitted_name" else given[:300]
        if given in (None, ""):
            continue
        have = getattr(run, fact)
        if have in (None, ""):
            setattr(run, fact, given)
            filled.append(fact)
        elif have != given:
            disagreements.append((fact, have, given))
    if looked_up:
        run.looked_up_at = timezone.now()
    if not dry_run and (filled or looked_up):
        run.save(update_fields=filled + (["looked_up_at"] if looked_up else []))
    return filled, disagreements


def facts_from(archive_run):
    """A `mutint_import.sra.Run`, as the facts kept about it."""
    return {
        "experiment": archive_run.experiment_accession,
        "submission": archive_run.submission_accession,
        "biosample": archive_run.sample_accession,
        "biosample_alias": archive_run.secondary_sample_accession,
        "study": archive_run.study_accession,
        "study_alias": archive_run.secondary_study_accession,
        "submitted_name": archive_run.alias,
        "reads": archive_run.read_count,
        "layout": archive_run.layout,
    }


def apply_described(sample, rows, user=None):
    """Record what an archive says of a sample's runs: each pairing, and its run's facts
    where this site has none. A row that cannot be recorded here is skipped."""
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        accession, basis = clean(row.get("run")), row.get("basis") or ""
        existing = SampleRun.objects.filter(sample=sample, run__accession=accession).first()
        if check_pairing(sample, accession, basis, existing) is not None:
            continue
        if existing is None:
            pair(sample, accession, basis, row.get("note") or "", user)
        fill_run(_run(accession), row)
