"""Confirming that a reference contig really is the NCBI record somebody said it was.

The NCBI Sequence Viewer draws a locus from NCBI's own annotation, addressed by accession.
Nothing in this repo stores an accession -- see `DatabaseSequenceLink`'s docstring for why -- so one
has to be supplied by a person, and the whole value of this module is that a supplied name is
*not* taken at its word.

**There is a second way a contig gets an accession, and it does not come through here.** A
reference imported *from* an accession -- `mutint_import.ncbi_fetch`, the NCBI box on the
Import data page -- knows which record its bases came out of, so `record_downloaded` below
writes the link with no verification at all. That is not an exception to the rule below; it is
the rule met at the other end. Everything else in this file is about a name somebody typed
beside a sequence that arrived from somewhere else.

**This is a verification, not a search.** It never asks NCBI which record holds a sequence; it
asks whether the record already named is made of these bases, and answers yes or no. Two
consequences worth knowing before extending it:

* It cannot discover an accession. A reference called `REL606` or `chromosome` stays unusable
  until somebody states what it is. That is the accepted cost of never guessing.
* The sequence never leaves the deployment. We send an accession and receive a genome, then
  compare locally. A BLAST-style lookup would be the other way round, which for an
  unpublished ALE reference is a different proposition entirely.

The comparison is exact: sha256 of the uppercased bases, against the digest
`mutint_import.reference.sequence_entries` already stored per contig. No local file is opened
and no alignment is performed -- the record either is our sequence or it is not.

**This module is one database's implementation, and the model is not.**
`DatabaseSequenceLink` carries a `database` column because the *idea* -- a verdict keyed on
the bases -- is not NCBI's; everything below is eutils and nothing else. So the lookups here
take a `database` and default it to NCBI's nucleotide database, while `verify` does not take
one at all: it could not honour it. A second database is a sibling of this file, not a branch
inside it.
"""

import hashlib
import logging
import re
import time

import requests
from django.conf import settings
from django.utils import timezone

from mutint_import import reference_roles, reference_topology
from mutint_sample.models import DatabaseSequenceLink, ReferenceSequences

logger = logging.getLogger(__name__)

ESUMMARY_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"
EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"

#: Seconds between consecutive requests to NCBI from one operation, so a loop cannot burst
#: past the keyless 3/second limit. The same value and reasoning as
#: `mutint_import.ncbi_fetch.POLITE_DELAY_SECONDS`, which cannot be imported from here
#: because that module imports this one.
POLITE_DELAY_SECONDS = 0.4

#: Sent on every request. NCBI asks callers to identify their tool, and an unidentified
#: caller is the one most likely to be throttled.
TOOL_NAME = "mutint"


#: Query parameters that identify this deployment rather than the record being asked for, and
#: that must never survive into a message. See `redact`.
_IDENTIFYING = ("api_key", "email")

_IDENTIFYING_IN_URL = re.compile(
    r"(?i)\b(%s)=[^&\s)]*" % "|".join(_IDENTIFYING))


def redact(text):
    """`text` with this deployment's NCBI credentials taken out of it.

    **`requests` puts the whole URL, query string included, into its exception strings**, and
    those strings are not kept private: `verify` writes them into `DatabaseSequenceLink.detail`,
    which is a column, is rendered on `/mutations/reference`, and is printed by
    `./mutint ncbi_accessions --list`. So a DNS failure or a timed-out connection was enough to
    write the operator's API key into a user-visible field and into the log beside it.

    Everything that turns a `requests` exception into words goes through here. It is a
    substitution rather than a check because the key is a value this code was handed and not a
    shape it can recognise -- `api_key=` is what has to go, whatever follows it.
    """
    return _IDENTIFYING_IN_URL.sub(lambda match: "%s=[redacted]" % match.group(1), str(text))


class Unreachable(Exception):
    """NCBI could not be asked. Distinct from any answer it might have given."""


def sequence_digest_stream(lines):
    """sha256 of the bases in FASTA `lines`, one line at a time.

    The streaming twin of `mutint_import.reference.sequence_digest`, so a genome is never held
    in memory whole. It must agree with that function exactly -- two digest implementations
    that can disagree would make every verdict here meaningless while still looking like it
    worked -- so `test_ncbi.py` hashes the same FASTA both ways and asserts equality rather
    than trusting the two to stay in step.

    Header lines are skipped, so a multi-record stream digests as the concatenation of its
    bases. Callers that care about record boundaries must split first; `verify` fetches one
    accession at a time and does not.
    """
    digest = hashlib.sha256()
    total = 0
    for line in lines:
        if isinstance(line, bytes):
            line = line.decode("utf-8", "replace")
        line = line.strip()
        if not line or line.startswith(">"):
            continue
        bases = line.upper()
        digest.update(bases.encode("utf-8"))
        total += len(bases)
    return digest.hexdigest(), total


def request_params(**extra):
    params = {"tool": TOOL_NAME}
    email = getattr(settings, "MUTINT_NCBI_EMAIL", "")
    api_key = getattr(settings, "MUTINT_NCBI_API_KEY", "")
    if email:
        params["email"] = email
    if api_key:
        params["api_key"] = api_key
    params.update(extra)
    return params


def timeout_seconds():
    return getattr(settings, "MUTINT_NCBI_TIMEOUT", 30)


def max_bases():
    return getattr(settings, "MUTINT_NCBI_MAX_BASES", 50_000_000)


def summary(accession):
    """`(accessionversion, slen)` for `accession`, or None when NCBI has no such record.

    Raises `Unreachable` when NCBI could not be asked at all, which is deliberately not the
    same outcome as being told there is no such record.
    """
    try:
        response = requests.get(
            ESUMMARY_URL,
            params=request_params(db="nuccore", id=accession, retmode="json"),
            timeout=timeout_seconds())
    except requests.RequestException as error:
        raise Unreachable(redact(error))

    if response.status_code != 200:
        raise Unreachable("NCBI answered HTTP %s" % response.status_code)

    try:
        payload = response.json()
    except ValueError as error:
        raise Unreachable("NCBI's answer was not JSON (%s)" % redact(error))

    result = (payload or {}).get("result") or {}
    uids = result.get("uids") or []
    if not uids:
        return None

    record = result.get(uids[0]) or {}
    # An unresolvable id can still come back as a record carrying an error string.
    if record.get("error"):
        return None

    versioned = record.get("accessionversion") or accession
    try:
        length = int(record.get("slen"))
    except (TypeError, ValueError):
        raise Unreachable("NCBI reported no length for %s" % versioned)
    return versioned, length


def _fetch_digest(accession, expected_length):
    """`(sha256, base_count)` for NCBI's FASTA of `accession`, streamed rather than buffered."""
    if expected_length > max_bases():
        raise Unreachable(
            "%s is %s bases, past the %s-base ceiling this check will download"
            % (accession, format(expected_length, ",d"), format(max_bases(), ",d")))
    try:
        response = requests.get(
            EFETCH_URL,
            params=request_params(db="nuccore", id=accession, rettype="fasta", retmode="text"),
            timeout=timeout_seconds(),
            stream=True)
    except requests.RequestException as error:
        raise Unreachable(redact(error))

    if response.status_code != 200:
        raise Unreachable("NCBI answered HTTP %s for the sequence" % response.status_code)

    try:
        return sequence_digest_stream(response.iter_lines())
    except requests.RequestException as error:
        raise Unreachable("the download stopped partway (%s)" % redact(error))
    finally:
        response.close()


def verify(sha256, length, accession):
    """Check `accession` against a contig, returning `(status, accession, detail)`.

    Two stages, cheapest first. The summary settles the length for one small request, and a
    length that differs is a definitive no -- so most wrong answers cost no download at all.
    Only a candidate that survives that is worth fetching a genome for.

    The returned accession is NCBI's own versioned form on success, not what was passed in:
    the point of the exercise is to end up holding an identifier that names exactly the
    sequence that matched.

    Never raises. Every way of failing to reach NCBI is ERROR with a sentence, because this
    is called from a request and from a management command, and neither wants a traceback
    for a network that was busy.
    """
    accession = (accession or "").strip()
    if not accession:
        return DatabaseSequenceLink.UNCHECKED, "", ""

    try:
        record = summary(accession)
    except Unreachable as error:
        return DatabaseSequenceLink.ERROR, accession, "Could not reach NCBI: %s" % error

    if record is None:
        return (DatabaseSequenceLink.NOT_FOUND, accession,
                "NCBI has no nucleotide record under %s." % accession)

    versioned, ncbi_length = record
    if ncbi_length != length:
        return (DatabaseSequenceLink.MISMATCH, versioned,
                "%s is %s bases; this contig is %s. They are different sequences."
                % (versioned, format(ncbi_length, ",d"), format(length, ",d")))

    try:
        digest, counted = _fetch_digest(versioned, ncbi_length)
    except Unreachable as error:
        return DatabaseSequenceLink.ERROR, versioned, "Could not reach NCBI: %s" % error

    if counted != length:
        # The summary and the FASTA disagreed, so we cannot say what we compared.
        return (DatabaseSequenceLink.ERROR, versioned,
                "NCBI reported %s bases for %s but sent %s."
                % (format(ncbi_length, ",d"), versioned, format(counted, ",d")))

    if digest != sha256:
        return (DatabaseSequenceLink.MISMATCH, versioned,
                "%s is the same length as this contig but not the same sequence -- most "
                "likely a different strain or assembly." % versioned)

    return (DatabaseSequenceLink.VERIFIED, versioned,
            "%s matches this contig exactly (%s bases)." % (versioned, format(length, ",d")))


def record_for(sha256, database=DatabaseSequenceLink.NCBI_NUCLEOTIDE):
    """The stored verdict for a contig digest, or None when nobody has checked it."""
    if not sha256:
        return None
    return DatabaseSequenceLink.objects.filter(database=database, sha256=sha256).first()


def records_for(digests, database=DatabaseSequenceLink.NCBI_NUCLEOTIDE):
    """`{sha256: DatabaseSequenceLink}` for many contigs at once.

    One query, because the mutation table asks per row and an experiment's table can run to
    hundreds of them.

    **Keyed by digest alone, which is only unambiguous because the query is scoped.** A digest
    may hold a row per database; `database` is what makes at most one of them reachable here,
    so a caller cannot be handed some other database's verdict under a key that does not say
    so.
    """
    wanted = [digest for digest in digests if digest]
    if not wanted:
        return {}
    return {record.sha256: record
            for record in DatabaseSequenceLink.objects.filter(
                database=database, sha256__in=wanted)}


def check_and_store(sha256, length, accession, user=None,
                    database=DatabaseSequenceLink.NCBI_NUCLEOTIDE):
    """Run `verify` and persist the verdict, returning the `DatabaseSequenceLink` row.

    The row is written whatever the outcome, including the failures: a MISMATCH somebody has
    already paid for should not be re-fetched by the next reader, and an ERROR is worth
    keeping so `--list` can show what went wrong without anybody watching a page at the time.

    `database` reaches the row's key and *not* `verify`, which speaks eutils and could not
    honour another one. Passing something else here would store an NCBI verdict under another
    database's name -- so the parameter exists for the day this file has a sibling, and until
    then only the default is correct.
    """
    status, resolved, detail = verify(sha256, length, accession)
    record, _created = DatabaseSequenceLink.objects.update_or_create(
        database=database,
        sha256=sha256,
        defaults={
            "length": length,
            "accession": resolved,
            "status": status,
            "detail": detail,
            "checked_at": timezone.now(),
            "proposed_by": user if (user is not None and user.is_authenticated) else None,
        })
    if status != DatabaseSequenceLink.VERIFIED:
        logger.info("NCBI check for %s (%s): %s -- %s", accession, sha256[:12], status, detail)
    return record


def record_verified(sha256, length, accession, detail, user=None,
                    database=DatabaseSequenceLink.NCBI_NUCLEOTIDE):
    """Store VERIFIED for a contig digest, with no call to `verify`.

    The write both `record_downloaded` and `match_records` end in: each has already
    established, its own way, that these bases are that record's. A row already here is
    overwritten, MISMATCH and ERROR included -- the key is the digest, so whatever is being
    replaced was a verdict about *this* sequence, and a verdict reached by comparing bases
    supersedes one reached from a typed name.
    """
    record, _created = DatabaseSequenceLink.objects.update_or_create(
        database=database,
        sha256=sha256,
        defaults={
            "length": length,
            "accession": accession,
            "status": DatabaseSequenceLink.VERIFIED,
            "detail": detail,
            "checked_at": timezone.now(),
            "proposed_by": user if (user is not None and user.is_authenticated) else None,
        })
    return record


def match_records(experiment, records, user=None,
                  database=DatabaseSequenceLink.NCBI_NUCLEOTIDE, sleep=None):
    """Match NCBI records against whichever of `experiment`'s contigs they turn out to be.

    `records` is `[{"accession", "length"}, ...]` as `mutint_import.ncbi_fetch.resolve`
    returns them -- a nuccore accession is one record, an assembly accession every
    sequence it lists. Nothing in that input claims which contig a record is meant to be,
    which is what distinguishes this from `verify`: there, a wrong answer is a MISMATCH
    worth storing; here, a record that matches nothing is simply unused, and **no row is
    ever written for a contig that matched nothing**.

    Cheapest first, as `verify` does. A record whose length equals no candidate's is
    skipped without a download; one that does is fetched **on its own** -- the digest
    stream merges every record of one efetch, so batching would digest a concatenation --
    and compared to every still-unmatched candidate of that length. Two identical contigs
    are both verified by one fetch. A contig already VERIFIED is not a candidate, so a
    second match costs nothing and changes nothing.

    Returns `{"matched": [{"seq_id", "accession", "detail"}], "unmatched": [seq_id, ...],
    "errors": [sentence, ...]}`, where `unmatched` is every checkable contig still without
    a verified record and `errors` is one line per record NCBI could not be asked about.
    """
    sleep = time.sleep if sleep is None else sleep
    try:
        reference = experiment.reference
    except (ReferenceSequences.DoesNotExist, AttributeError):
        reference = None
    entries = [entry for entry in list(getattr(reference, "seq_ids", None) or [])
               if entry.get("sha256") and entry.get("length") and entry.get("id")]
    verdicts = records_for([entry["sha256"] for entry in entries], database)
    pool = [entry for entry in entries
            if not (verdicts.get(entry["sha256"]) and verdicts[entry["sha256"]].is_verified)]

    matched, errors = [], []
    seen = set()
    fetched = 0
    for record in records:
        accession = (record.get("accession") or "").strip()
        if not accession or accession.lower() in seen:
            continue
        seen.add(accession.lower())
        if not pool:
            break
        try:
            length = int(record.get("length") or 0)
        except (TypeError, ValueError):
            length = 0
        candidates = [entry for entry in pool if entry["length"] == length]
        if not candidates:
            continue
        if fetched:
            sleep(POLITE_DELAY_SECONDS)
        fetched += 1
        try:
            digest, counted = _fetch_digest(accession, length)
        except Unreachable as error:
            errors.append("Could not fetch %s from NCBI: %s" % (accession, error))
            continue
        if counted != length:
            errors.append("NCBI reported %s bases for %s but sent %s."
                          % (format(length, ",d"), accession, format(counted, ",d")))
            continue
        for entry in candidates:
            if entry["sha256"] != digest:
                continue
            detail = ("%s matches this contig exactly (%s bases)."
                      % (accession, format(length, ",d")))
            record_verified(entry["sha256"], entry["length"], accession, detail,
                            user=user, database=database)
            matched.append({"seq_id": entry["id"], "accession": accession,
                            "detail": detail})
            pool.remove(entry)

    return {"matched": matched,
            "unmatched": [entry["id"] for entry in pool],
            "errors": errors}


def record_downloaded(sha256, length, accession, detail, user=None,
                      database=DatabaseSequenceLink.NCBI_NUCLEOTIDE):
    """Link a contig whose bases we *downloaded* to the record they came out of.

    Written VERIFIED, with no call to `verify` and no second download.

    **This does not break the rule that a name is never the evidence; it is the one case that
    satisfies it without having to ask.** Everywhere else an accession is a *claim*: somebody
    typed a name beside a sequence that arrived from somewhere else, and `verify` exists to go
    and find out whether the two are the same thing. Here the sequence *is* what that record
    sent, so the comparison `verify` performs has already happened by construction, and
    re-fetching the genome could only ever agree with itself -- at the cost of downloading
    every imported genome twice.

    What keeps it honest is upstream: `mutint_import.ncbi_fetch` reads the accession off the
    VERSION line of the file it actually wrote rather than from what was asked for, and its
    caller records only digests that reached `ReferenceSequences.seq_ids`. So the row is
    written when, and only when, these exact bases were both sent by that record and stored.

    A row already here is overwritten, MISMATCH and ERROR included. The key is the digest, so
    whatever is being replaced was a verdict about *this* sequence -- and a verdict reached
    from a typed name is exactly what direct provenance supersedes.
    """
    return record_verified(sha256, length, accession, detail, user=user, database=database)


#: Where a person reads about an assembly. NCBI's Assembly database moved under Datasets, and
#: this is the page its old links now land on.
ASSEMBLY_PAGE_URL = "https://www.ncbi.nlm.nih.gov/datasets/genome/%s/"


def assembly_url(accession):
    """NCBI's page for an assembly accession."""
    from urllib.parse import quote

    return ASSEMBLY_PAGE_URL % quote(accession, safe="")


def record_assembly_member(sha256, length, assembly, member, user=None):
    """Record that the contig with these bases is one of the sequences `assembly` lists.

    `assembly` is `{"accession", "name", "organism", "tax_id"}` as `ncbi_fetch` resolved it; `member` is
    the nucleotide record the contig is confirmed as, which is what the claim rests on. Only
    ever called for a contig whose bases already are that record -- downloaded as part of the
    assembly, or matched to one of its records -- so this is VERIFIED for the same reason the
    nucleotide row is.

    A row already here is overwritten, as `record_verified` does: the same bases are in a
    `GCF_` and its paired `GCA_`, only one row can exist per digest, and the assembly somebody
    named most recently is the one they meant.
    """
    record, _created = DatabaseSequenceLink.objects.update_or_create(
        database=DatabaseSequenceLink.NCBI_ASSEMBLY,
        sha256=sha256,
        defaults={
            "length": length,
            "accession": assembly["accession"],
            "status": DatabaseSequenceLink.VERIFIED,
            "detail": "One of the sequences of assembly %s, as its record %s."
                      % (assembly["accession"], member),
            "checked_at": timezone.now(),
            "proposed_by": user if (user is not None and user.is_authenticated) else None,
            "record_info": {"name": assembly.get("name") or "",
                            "organism": assembly.get("organism") or "",
                            "tax_id": assembly.get("tax_id")},
        })
    return record


def record_assembly(experiment, assembly, records, user=None):
    """Record `assembly` against every contig of `experiment` already confirmed as one of
    `records`, its member sequences as `ncbi_fetch.resolve` listed them. Returns the contig
    names recorded.

    **Membership is read off the nucleotide links, not decided here.** A contig is one of the
    assembly's sequences exactly when its bases are already confirmed as one of the records the
    assembly lists -- by a match a moment ago, or by any earlier one -- so this compares
    accessions between two things NCBI said and downloads nothing. A record's
    `other_accession` counts too: a contig confirmed as `U00096.3` is the `NC_000913.3` a
    `GCF_` lists.
    """
    if experiment is None or not assembly:
        return []
    try:
        reference = experiment.reference
    except (ReferenceSequences.DoesNotExist, AttributeError):
        return []

    members = {}
    for record in records:
        for key in ("accession", "other_accession"):
            accession = (record.get(key) or "").strip()
            if accession:
                members[accession.upper()] = accession
    entries = [entry for entry in (reference.seq_ids or [])
               if entry.get("sha256") and entry.get("id")]
    links = records_for([entry["sha256"] for entry in entries])

    recorded = []
    for entry in entries:
        link = links.get(entry["sha256"])
        if not (link and link.is_verified and link.accession.upper() in members):
            continue
        record_assembly_member(entry["sha256"], entry.get("length") or link.length,
                               assembly, link.accession, user=user)
        recorded.append(entry["id"])
    return recorded


def assemblies_for(experiment):
    """The assemblies `experiment`'s contigs are confirmed members of, for the Reference page.

    `[{"accession", "name", "organism", "tax_id", "url", "seq_ids", "count", "total"}, ...]` in the order
    their first contig appears. One query, and nothing asked of NCBI: the name and organism
    were stored when the accession was resolved.
    """
    if experiment is None:
        return []
    try:
        reference = experiment.reference
    except (ReferenceSequences.DoesNotExist, AttributeError):
        return []

    entries = list(reference.seq_ids or [])
    links = records_for([entry.get("sha256") for entry in entries],
                        DatabaseSequenceLink.NCBI_ASSEMBLY)
    assemblies = {}
    for entry in entries:
        link = links.get(entry.get("sha256"))
        if not (link and link.is_verified and link.accession):
            continue
        info = link.record_info or {}
        assembly = assemblies.setdefault(link.accession, {
            "accession": link.accession,
            "name": info.get("name") or "",
            "organism": info.get("organism") or "",
            "tax_id": info.get("tax_id"),
            "url": assembly_url(link.accession),
            "seq_ids": [],
            "total": len(entries),
        })
        assembly["seq_ids"].append(entry.get("id") or "")
    for assembly in assemblies.values():
        assembly["count"] = len(assembly["seq_ids"])
    return list(assemblies.values())


def verified_contig_names(experiment, database=DatabaseSequenceLink.NCBI_NUCLEOTIDE):
    """The contig names of `experiment` confirmed to be a record in `database`, as a set.

    Empty when the experiment has no reference, when nothing has been checked, or when a
    check failed -- all of which mean the same thing to a caller: do not offer a link to
    NCBI's coordinate space for this contig.

    Two queries at most, whatever the size of the table.
    """
    if experiment is None:
        return frozenset()
    try:
        reference = experiment.reference
    except (ReferenceSequences.DoesNotExist, AttributeError):
        return frozenset()

    by_digest = {entry["sha256"]: entry["id"]
                 for entry in (reference.seq_ids or [])
                 if entry.get("sha256") and entry.get("id")}
    if not by_digest:
        return frozenset()

    return frozenset(by_digest[digest]
                     for digest, record in records_for(by_digest, database).items()
                     if record.is_verified)


def contig_entry(experiment, seq_id):
    """The `seq_ids` entry for one contig as `{id, length, sha256, aliases}`, or None.

    The digest is the whole reason this lookup exists -- it is what a verdict is keyed on --
    and it must not be rendered: `browse._reference_urls` strips it from the config it hands
    the page, calling it identity material, and every caller here has the same duty.

    A reference established before per-sequence hashing has no digest, so there is nothing to
    verify against and this answers None rather than offering a check that could not conclude.
    """
    if experiment is None or not seq_id:
        return None
    try:
        reference = experiment.reference
    except (ReferenceSequences.DoesNotExist, AttributeError):
        return None

    for entry in reference.seq_ids or []:
        if entry.get("id") != seq_id:
            continue
        if not entry.get("sha256") or not entry.get("length"):
            return None
        return {"id": entry["id"], "length": entry["length"],
                "sha256": entry["sha256"], "aliases": list(entry.get("aliases") or [])}
    return None


def contig_states(experiment, database=DatabaseSequenceLink.NCBI_NUCLEOTIDE):
    """Every contig of `experiment`'s reference with its verdict, for the Reference page.

    One query for the verdicts however many contigs there are. `sha256` is deliberately not
    in what comes back: this feeds a template, and the digest is identity material.

    `checkable` says whether an accession could be recorded for this contig at all --
    false for one whose reference predates per-sequence hashing, where there is nothing to
    compare a record against.
    """
    if experiment is None:
        return []
    try:
        reference = experiment.reference
    except (ReferenceSequences.DoesNotExist, AttributeError):
        return []

    entries = list(reference.seq_ids or [])
    verdicts = records_for([entry.get("sha256") for entry in entries], database)

    states = []
    for entry in entries:
        record = verdicts.get(entry.get("sha256"))
        states.append({
            "id": entry.get("id") or "",
            "length": entry.get("length") or 0,
            # Formatted here rather than in the template because Django has no comma filter
            # without contrib.humanize, and the cross-sample table already formats its
            # Position column this way. A genome length is unreadable without it.
            "length_display": format(entry.get("length") or 0, ",d"),
            "aliases": list(entry.get("aliases") or []),
            # Which breseq reference option this contig is passed under, and whether that
            # is an answer somebody gave or the name-based suggestion. Assembled here
            # rather than in the view so the page and the endpoint that writes it cannot
            # form two opinions about what a contig's role currently is.
            "role": reference_roles.entry_role(entry),
            "role_label": reference_roles.ROLE_LABELS[reference_roles.entry_role(entry)],
            "role_guessed": reference_roles.entry_is_guessed(entry),
            # Circular or linear, and whether that is what the file or a person said or
            # the default an entry with no answer takes. Same shape as the role.
            "circular": reference_topology.entry_circular(entry),
            "topology_label": reference_topology.label_for(
                reference_topology.entry_circular(entry)),
            "topology_guessed": reference_topology.entry_is_guessed(entry),
            "checkable": bool(entry.get("sha256") and entry.get("length")),
            "record": record,
            "status": record.status if record else DatabaseSequenceLink.UNCHECKED,
            "accession": record.accession if record else "",
            "detail": record.detail if record else "",
            "is_verified": bool(record and record.is_verified),
        })
    return states
