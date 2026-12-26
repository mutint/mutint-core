"""What a drop is about to do to the samples it lands on, worked out before anything is written.

Every results file is one caller's, for one sample. This module answers, from the file's header
and the experiment as it stands, **which sample** (`placement`, `find_sample`) and **which call
set** (`choose`) -- the same functions the import itself uses, so the question asked beforehand
is about what will really happen.

`check` runs it over a whole drop and either refuses it (two files that are the same caller's
results for one sample: the second would replace the first), asks about it (the sample already
has that caller's results; somebody has edited them by hand), or lets it through.

The answers reach the importers through a module-level slot, as `metadata.csv` does and for the
same reason: the handlers' signature is a published contract, and the one function that needs
this is several calls below them.
"""

from contextlib import contextmanager
from dataclasses import dataclass, field

from mutint_experiment import paths
from mutint_import import metadata as sample_metadata
from mutint_import import sample_names
from mutint_sample import call_sets, callers
from mutint_sample.models import CallSet, Sample


@dataclass(frozen=True)
class Incoming:
    """One file or folder that will become one caller's results for one sample."""
    path: str                 # as the drop spells it, for a message
    name: str                 # what the importer will call the sample
    metadata: object          # the file's own header
    is_vcf: bool = False
    aliases: tuple = ()
    row: object = None        # where an archive's manifest puts it
    replaces: bool = False    # an archive's, which takes the place of what is there


@dataclass(frozen=True)
class Answers:
    """What the person importing said, for the whole drop.

    `callers` holds an answer per caller: `{"gatk": {"keep": True, "name": "gatk-4.2",
    "primary": False}}`. A `metadata.csv` row outranks all of it.
    """
    caller: str = ""
    call_set: str = ""
    primary: object = None
    callers: dict = field(default_factory=dict)
    keep_edits: bool = False


@dataclass(frozen=True)
class Choice:
    """The call set one file goes to. `existing` is the set it replaces, or None."""
    caller: str
    name: str
    version: str
    primary: object
    existing: object
    asked_for: bool           # somebody named the set, so there is nothing to ask


_answers = Answers()


@contextmanager
def applying(answers):
    """Use `answers` for every import inside the block."""
    global _answers
    previous = _answers
    _answers = answers
    try:
        yield answers
    finally:
        _answers = previous


def answers():
    return _answers


def answers_from(options):
    """`Answers` from a request's or a command's options."""
    options = options or {}
    given = options.get("call_sets") or {}
    chosen = {}
    for caller, answer in (given.get("callers") or {}).items():
        if isinstance(answer, dict):
            chosen[callers.slug(caller)] = {
                "keep": bool(answer.get("keep")),
                "name": str(answer.get("name") or ""),
                "primary": bool(answer.get("primary"))}
    return Answers(caller=str(options.get("caller") or ""),
                   call_set=str(options.get("call_set") or ""),
                   primary=True if options.get("primary") else None,
                   callers=chosen,
                   keep_edits=bool(given.get("keep_edits") or options.get("keep_edits")))


# --- which sample -----------------------------------------------------------------------------


def placement(metadata, name, aliases=()):
    """`(row, identity, placed by)` for one input: three sources, and the first that answers wins.

    A metadata.csv row for the input, the file's own header, then the filename. See
    `mutint_import/metadata.py` for why this is decided before the row exists.
    """
    identity = sample_names.parse_sample_identity(name)
    # `aliases` are other names a metadata.csv row may have used for this input -- a VCF's
    # filename, where the sample is named by its column. Asked after the name itself.
    for candidate in (name,) + tuple(aliases):
        row = sample_metadata.row_for(candidate)
        if row is not None:
            return row, identity, sample_metadata.BY_CSV
    row = sample_metadata.coordinate_from_headers(
        metadata or {}, where="%s's header" % name,
        filename_identity=identity, filename_stem=name)
    return row, identity, (sample_metadata.BY_FILENAME if row is None
                           else sample_metadata.BY_HEADER)


def known_as(experiment, name):
    """The sample an earlier import of `name` landed on, or None.

    By the sample's own source name, then by a call set's: a second caller's file has a name
    of its own, which the sample does not take.
    """
    mine = Sample.objects.filter(**{paths.to_experiment(): experiment})
    found = mine.filter(source_name=name).first()
    if found is not None:
        return found
    call_set = CallSet.objects.filter(**{
        "sample__in": mine,
        "supplemental_data__%s__%s__source_name" % (CallSet.COMPONENT, CallSet.SAMPLE): name,
    }).order_by("pk").first()
    return call_set.sample if call_set is not None else None


def find_sample(experiment, row, identity, name):
    """`(sample or None, a key that is equal for two inputs landing on one sample)`."""
    from mutint_import.gd_import import UNSPECIFIED_POPULATION

    mine = Sample.objects.filter(**{paths.to_experiment(): experiment})
    if row is not None:
        coordinate = (row.population or UNSPECIFIED_POPULATION, row.time_point, row.sample)
        sample = mine.filter(source_name=name).first()
    elif identity is not None:
        coordinate = (identity.population, identity.time_point,
                      sample_names.sample_label(identity.name, identity.replicate))
        sample = None
    else:
        sample = known_as(experiment, name)
        return sample, (sample.pk if sample is not None else ("name", name))
    if sample is None:
        sample = mine.filter(population__name=coordinate[0], time_point=coordinate[1],
                             name=coordinate[2]).first()
    return sample, (sample.pk if sample is not None else coordinate)


# --- which call set -------------------------------------------------------------------------


def choose(sample, metadata, is_vcf=False, row=None):
    """The `Choice` of call set for one file on `sample`, which may be None for a new one.

    The caller is what the metadata.csv row says, then what the person importing said, then
    what the file's header names, then `breseq` for a `.gd` and `vcf` for a VCF. The set is one
    somebody named, or the caller's own, which it replaces.
    """
    given = answers()
    held = call_sets.sets_of(sample) if sample is not None else []
    by_name = {call_set.name: call_set for call_set in held}

    found, version = callers.from_headers(metadata, is_vcf)
    said = (row.caller if row is not None else None) or given.caller
    if (callers.slug(said) if said else found) == callers.MANUAL:
        # Hand-added mutations, which are nobody's results: there is no set to choose.
        return Choice(callers.MANUAL, callers.MANUAL, "", None, None, True)
    caller = call_sets.clean_name(said, "caller") if said else found
    if caller != found:
        version = ""

    wanted = (row.call_set if row is not None else None) or given.call_set
    if not wanted and not said:
        # A set somebody named, in a file MutInt exported.
        wanted = callers.call_set_in(metadata)
    primary = row.primary if row is not None and row.primary is not None else given.primary
    if wanted:
        name = call_sets.clean_name(wanted)
        existing = by_name.get(name)
        if existing is not None and caller is None:
            caller = existing.caller
        caller = caller or _default_caller(is_vcf)
        if existing is not None and existing.caller != caller:
            raise call_sets.CallSetError(
                "%s already holds a call set %r from %s, so it cannot take %s's results. "
                "Give them another name." % (sample.label, name, callers.label(existing.caller),
                                             callers.label(caller)))
        return Choice(caller, name, version, primary, existing, True)

    caller = caller or _default_caller(is_vcf)
    call_sets.clean_name(caller, "caller")
    mine = [call_set for call_set in held if call_set.caller == caller]
    existing = next((call_set for call_set in mine if call_set.name == caller), None) or next(
        (call_set for call_set in mine if call_set.is_primary), None)
    if existing is None and is_vcf and caller != callers.VCF:
        existing = _same_vcf(by_name.get(callers.VCF), metadata)
    answer = given.callers.get(caller) or {}
    if existing is not None and answer.get("keep"):
        name = (call_sets.clean_name(answer["name"]) if answer.get("name")
                else call_sets.spare_name(caller, version, by_name))
        return Choice(caller, name, version, answer.get("primary") or None,
                      by_name.get(name), False)
    if existing is not None:
        return Choice(caller, existing.name, version, primary, existing, False)
    name = caller if caller not in by_name else call_sets.spare_name(caller, version, by_name)
    return Choice(caller, name, version, primary, None, False)


def _default_caller(is_vcf):
    return callers.VCF if is_vcf else callers.BRESEQ


def _same_vcf(call_set, metadata):
    """The sample's `vcf` set, if this file is from the program that wrote it.

    A VCF imported before its caller was recognized is held as `vcf`, and importing it again
    must replace it rather than add a second caller.
    """
    if call_set is None:
        return None
    header = call_set.record("vcf").get("header") or []
    source = next((line.partition("=")[2].strip() for line in header
                   if line.lower().startswith("##source=")), None)
    return call_set if source and source == (metadata or {}).get("COMMAND") else None


# --- the whole drop -------------------------------------------------------------------------


def check(experiment, inputs, ask=False, answered=False, notify=None):
    """Look at every input before any is imported.

    Raises `CallSetError` for two that are one caller's results for one sample, and, when
    `ask`, `ConfirmationRequired` for what somebody should decide. Otherwise passes the same
    facts to `notify` as sentences and lets the drop go ahead with the defaults.
    """
    from mutint_common.import_registry import ConfirmationRequired
    from mutint_curate import history

    taken, repeated, versions = {}, {}, {}
    edits = {"samples": set(), "added": 0, "changed": 0, "deleted": 0,
             "reviewed": 0}
    inputs = list(inputs)
    landing = []
    for one in inputs:
        try:
            row, identity, _by = ((one.row, None, None) if one.row is not None
                                  else placement(one.metadata, one.name, one.aliases))
        except sample_metadata.MetadataError:
            continue        # the import says it, on that input's own line
        sample, key = find_sample(experiment, row, identity, one.name)
        landing.append((one, sample, key, choose(sample, one.metadata, one.is_vcf, row)))

    # Samples whose hand-added mutations this drop brings, and so has an answer for.
    by_hand = {key for _one, _sample, key, choice in landing if choice.caller == callers.MANUAL}
    for one, sample, key, choice in landing:
        other = taken.setdefault((key, choice.name), one.path)
        if other != one.path:
            where = sample.label if sample is not None else (
                key[1] if key[0] == "name" else "/".join(
                    "" if part is None else str(part) for part in key))
            raise call_sets.CallSetError(
                "%s and %s are both %s results for sample %s, and the second would replace "
                "the first. Import one of them, or give each its own call_set in a "
                "metadata.csv." % (other, one.path, callers.label(choice.caller), where))

        if choice.caller == callers.MANUAL and sample is not None:
            added = history.added_by_hand(sample).count()
            if added:
                edits["samples"].add(sample.pk)
                edits["added"] += added
        if choice.existing is None:
            continue
        if not choice.asked_for and not one.replaces:
            repeated.setdefault(choice.caller, set()).add(sample.pk)
            versions.setdefault(choice.caller, []).append(
                call_sets.spare_name(choice.caller, choice.version,
                                     {s.name for s in call_sets.sets_of(sample)}))
        mine = history.hand_edits(experiment, choice.existing)
        lead = call_sets.lead_of(sample)
        added = (history.added_by_hand(sample).count()
                 if lead is not None and lead.pk == choice.existing.pk
                 and key not in by_hand else 0)
        if mine or added:
            edits["samples"].add(sample.pk)
            edits["added"] += added + sum(1 for e in mine if e.was is None)
            edits["reviewed"] += sum(1 for e in mine if e.was and e.snapshot.get("review"))
            edits["changed"] += sum(1 for e in mine if e.was and e.now
                                    and not e.snapshot.get("review"))
            edits["deleted"] += sum(1 for e in mine if e.now is None)

    hand = dict(edits, samples=len(edits["samples"])) if edits["samples"] else None
    if not repeated and not hand:
        return
    if ask and not answered:
        raise ConfirmationRequired({
            "kind": "call_sets",
            "message": "Some samples already have results from these callers.",
            "callers": [{"caller": caller, "label": callers.label(caller),
                         "samples": len(repeated[caller]),
                         "suggested": max(set(versions[caller]), key=versions[caller].count)}
                        for caller in sorted(repeated)],
            "hand_edits": hand,
        })
    if hand and notify is not None:
        notify("%d sample(s) have hand edits that these results replace: %s. %s" % (
            hand["samples"], describe_edits(hand),
            "They are kept (--keep-edits)." if answers().keep_edits
            else "They are lost; --keep-edits keeps them."))


def describe_edits(hand):
    words = {"reviewed": "ignored or kept"}
    return ", ".join("%d %s" % (hand[key], words.get(key, key))
                     for key in ("added", "changed", "deleted", "reviewed") if hand[key])


# --- reading a header without the file ----------------------------------------------------------


def gd_metadata(handle):
    """The `#=` header of an open `.gd`, which is all of it this reads."""
    from genomediff import GenomeDiff

    lines = []
    for raw in handle:
        line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        if line.strip() and not line.startswith("#"):
            break
        if line.startswith("#="):
            lines.append(line)
    return GenomeDiff.read(iter(lines)).metadata


def vcf_inputs(handle, path):
    """One `Incoming` per sample column of an open VCF, from its header."""
    import gzip
    import os

    from mutint_import import vcf, vcf_import

    filename = os.path.basename(path)
    if handle.peek(2)[:2] == b"\x1f\x8b":
        handle = gzip.open(handle)
    head = []
    for raw in handle:
        if raw.strip() and not raw.startswith(b"#"):
            break
        head.append(raw)
    document = vcf.read(_Bytes(b"".join(head)), filename)
    names = vcf_import.sample_names_for(document, filename)
    return [Incoming(path, name, vcf_import.metadata_for(document, name), is_vcf=True,
                     aliases=vcf_import.aliases_for(document, filename))
            for name in names]


class _Bytes:
    def __init__(self, data):
        self._data = data

    def read(self):
        return self._data
