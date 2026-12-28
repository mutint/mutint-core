"""An experiment as one folder: its reference, one mutation file per sample, and a manifest.

**Export experiment** writes it and the **MutInt Archive** import type reads it, so an
experiment can move from one MutInt to another as a folder drop -- or through `/api/`, which
serves the same zip for a public project. The layout is a drop the other import types could
read on their own, with a manifest beside it saying what they cannot:

    <experiment>/
      mutint.json                the manifest -- see `build_manifest`
      metadata.csv               where each sample sits, the way any drop says it
      reference/reference.gff3   the stored reference, byte for byte
      reference/reference.fasta
      samples/<name>.gd | .vcf   `export_gd_text` / `export_vcf_text` per sample, or
                                 <name>.<source>.gd for each caller of a sample with several

**It carries the mutations and the reference, and nothing derived from reads.** Alignments,
coverage and breseq's HTML report stay where they were made; they are gigabytes, and every
analysis MutInt does reads the mutations. A sample that came from a VCF travels as that VCF,
since the export is verbatim and the `.gd` path would lose its QUAL, FILTER and INFO.

**Version 2 is for samples with several callers' results.** Each of those lists its `calls`: one
file per call set, and one for what was added by hand. An experiment without any is written as
version 1, which an older MutInt reads. A call somebody ignored or kept is in its file like any
other, and the manifest's `reviews` say which those are. A sample whose results were deleted lists none, so that
it does not arrive as one breseq found nothing in.

**The manifest is authoritative on import.** The importer places every sample through the
usual seam -- the archive's own `metadata.csv` is parsed and installed for it, so placement
is one rule -- and then `apply_manifest` writes what no file format carries: the experiment's
name and notes, each population's species and strain, each sample's flags, description and
supplemental groups, the publications, and the designated ancestor, all overwriting the
target's. A lock is not carried, and nothing about the project is: the drop lands in an
experiment somebody already created inside a project they already own.

**Accession numbers are carried and not applied.** An archive loaded where it came from is a
copy, and must not take the original's. `./mutint import --restore-accessions` asks for them,
and brings back the version each thing was at with them, where the site has versions.

Written and read side by side, like `vcf_import` and `vcf_export`, so the two halves cannot
drift apart about what a key means.
"""

import io
import json
import logging
import os
import re
import zipfile
from datetime import datetime, timezone

from django.db import transaction

from mutint_common import store
from mutint_experiment import accessions, caller_policy, paths
from mutint_experiment import categories as study_categories
from mutint_experiment.models import Population
from mutint_import import metadata as sample_metadata
from mutint_import import reference_store
from mutint_import.gd_import import (
    UNSPECIFIED_POPULATION,
    export_gd_text,
)
from mutint_import.vcf_export import VCF_RECORD, export_vcf_text
from mutint_curate import history
from mutint_sample import call_sets, callers, sequencing_runs
from mutint_sample.flags import FLAG_FIELDS
from mutint_sample.models import CallSet, Mutation, MutationCall, ReferenceSequences, Sample

logger = logging.getLogger("mutint_import.archive")

MANIFEST = "mutint.json"
FORMAT = "mutint-archive"
#: The newest layout this reads. `_manifest_and_files` writes 2 only where 1 cannot say it.
#: **It only goes up, and no older layout is ever dropped from the reader**: an exported file
#: and a released version (`mutint_import.releases`) are both kept as written, for good.
#: A new layout brings a frozen archive of itself to `tests/fixtures/archives/`, where
#: `test_archive_formats` imports every one.
VERSION = 2
REFERENCE_DIR = "reference"
SAMPLES_DIR = "samples"

#: The `mutint_core` groups a sample carries across. `vcf` and `genome_diff` are rebuilt by
#: the importer from the files themselves, which is what they describe.
SAMPLE_GROUPS = (Sample.SEQUENCING, Sample.CURATION, Sample.BRESEQ, Sample.INPUTS)


class ArchiveError(Exception):
    """The archive cannot be written or read; the message says why."""


_UNSAFE_IN_NAME = re.compile(r"[\s/\\]+")


def slug(name):
    """A name as a filename: whitespace and path separators become `_`, as
    `reference_export.filename` does for the reference download."""
    return _UNSAFE_IN_NAME.sub("_", (name or "").strip()) or "experiment"


def archive_filename(experiment):
    return slug(experiment.name) + ".zip"


# --- writing --------------------------------------------------------------------------------


def build_manifest(experiment):
    """What the archive says about the experiment, as the JSON `mutint.json` holds."""
    return _manifest_and_files(experiment)[0]


def _manifest_and_files(experiment):
    """The manifest, and `{file: (sample, sources)}` for the writer.

    Samples are listed with the file each will be written to, so the manifest is the one
    mapping from file to sample and the importer never has to guess at a name; the ancestor
    is named by its file for the same reason. Populations listed are the ones holding
    samples, since a population with none has nothing to place.
    """
    from mutint_bibliome.models import Publication
    from mutint_common.version import __version__

    reference = ReferenceSequences.objects.filter(experiment=experiment).first()
    if reference is None:
        raise ArchiveError("%s has no reference genome, so there is nothing to export the "
                           "mutations against." % (experiment.name,))

    samples = list(Sample.objects
                   .filter(**{paths.to_experiment(): experiment})
                   .select_related("population")
                   .order_by("population__name", "time_point", "name", "pk"))
    entries, files = _entries_and_files(samples)
    ancestor_file = next((entry["file"] for sample, entry in zip(samples, entries)
                          if sample.pk == experiment.ancestor_id), None)
    populations = sorted({sample.population for sample in samples}, key=lambda p: p.name)

    return {
        "format": FORMAT,
        "version": 2 if any("calls" in entry for entry in entries) else 1,
        "mutint_version": __version__,
        "exported_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "experiment": {
            "name": experiment.name,
            "date": experiment.date.isoformat() if experiment.date else None,
            "notes": experiment.notes or "",
            "organism": experiment.organism,
            "tax_id": experiment.tax_id,
            "tax_rank": experiment.tax_rank,
            "lineage": experiment.lineage,
            "categories": [{"key": one.key, "name": one.name} for one in experiment.categories.all()],
            "ancestor": ancestor_file,
            "callers_not_counted": list(caller_policy.not_counted(experiment)),
            **_accession(experiment),
        },
        # The project's number, and its version where the site has them: an import lands in a
        # project somebody already made, and reads this only to put a version back.
        **({"project": _accession(experiment.project)}
           if experiment.project and _accession(experiment.project) else {}),
        "reference": {
            "gff3": "%s/%s" % (REFERENCE_DIR, store.REFERENCE_GFF3),
            "fasta": "%s/%s" % (REFERENCE_DIR, store.REFERENCE_FASTA),
            "gff3_sha256": reference.gff3_sha256,
            "fasta_sha256": reference.fasta_sha256,
            "sequence_sha256": reference.sequence_sha256,
            "seq_ids": list(reference.seq_ids or []),
        },
        "populations": [{
            "name": population.name,
            "description": population.description or "",
            "species": population.species or "",
            "strain": population.strain or "",
        } for population in populations],
        "samples": entries,
        "publications": [{"url": publication.url, "title": publication.title,
                          "details": publication.details}
                         for publication in Publication.objects
                         .filter(experiment=experiment).order_by("pk")],
    }, files


def _accession(obj):
    """Its accession number as a manifest key, where this site shows them and it has one;
    and the version it is at, where the site releases versions. An import ignores both."""
    if not accessions.shown(obj):
        return {}
    released = accessions.versions_enabled() and getattr(obj, "version", 0)
    return {"accession": obj.accession, **({"version": obj.version} if released else {})}


def _sample_entry(sample, file):
    entry = {
        "file": file,
        "format": "vcf" if file.endswith(".vcf") else "gd",
        "source_name": sample.source_name or "",
        "name": sample.name,
        "population": sample.population.name,
        "time_point": sample.time_point,
        "treatment": sample.treatment or "",
        "description": sample.description or "",
        "is_clonal": bool(sample.is_clonal),
        "supplemental_data": {group: sample.record(group)
                              for group in SAMPLE_GROUPS if sample.record(group)},
        **_accession(sample),
    }
    for field in FLAG_FIELDS:
        entry[field] = bool(getattr(sample, field))
    # The public runs it came from, each with what the archive says of the run. Always
    # present, so that an archive written before these were kept is told from one whose
    # sample has none.
    entry["sequencing_runs"] = sequencing_runs.described(sample)
    return entry


def _entries_and_files(samples):
    """The manifest's sample entries, and `{file: (sample, sources)}`, no two files alike.

    One file per sample, `samples/<stem>.<ext>`, or `<stem>.<source>.<ext>` for each source of
    a sample several callers were run on, the leading one's first.

    The stem is the sample's `source_name` -- what a re-import matches on -- which nothing
    makes unique: two multi-sample VCFs can both have a column called `S1`. A collision
    takes a `-2`, `-3` suffix, and the manifest is what maps the file back to the sample.
    """
    taken = set()
    entries, files = [], {}
    reviewed = {}
    for call in (MutationCall.objects.filter(sample__in=samples, review__isnull=False)
                 .select_related("mutation").order_by("pk")):
        reviewed.setdefault(call.sample_id, []).append(call)

    def add(sample, sources, stem, suffix, extension):
        candidate, counter = stem, 1
        while (candidate + suffix + extension).lower() in taken:
            counter += 1
            candidate = "%s-%d" % (stem, counter)
        taken.add((candidate + suffix + extension).lower())
        file = "%s/%s%s%s" % (SAMPLES_DIR, candidate, suffix, extension)
        files[file] = (sample, sources)
        return file

    for sample in samples:
        stem = slug(sample.source_name or "sample_%d" % sample.pk)
        sets = {call_set.name: call_set for call_set in call_sets.sets_of(sample)}
        sources = call_sets.sources_of(sample)
        if len(sets) < 2:
            entry = _sample_entry(sample, add(
                sample, None, stem, "", ".vcf" if sample.record(VCF_RECORD) else ".gd"))
            if not sources:
                entry["calls"] = []
            _add_reviews(entry, reviewed.get(sample.pk, ()))
            entries.append(entry)
            continue
        calls = []
        for name in sources:
            call_set = sets.get(name)
            extension = (".vcf" if call_set is not None and call_set.record(VCF_RECORD)
                         else ".gd")
            calls.append({
                "name": name,
                "caller": call_set.caller if call_set is not None else name,
                "version": call_set.version if call_set is not None else "",
                "primary": call_set.is_primary if call_set is not None else True,
                "source_name": (call_set.record(CallSet.SAMPLE).get("source_name") or ""
                                if call_set is not None else ""),
                "file": add(sample, [name], stem, "." + name, extension),
                "format": extension[1:]})
            _add_reviews(calls[-1], [
                call for call in reviewed.get(sample.pk, ())
                if (call.source if call.source in sets else callers.MANUAL) == name])
        entries.append(dict(_sample_entry(sample, calls[0]["file"]), calls=calls))
    return entries, files


def _add_reviews(entry, calls):
    """Say which of a file's mutations somebody ignored or kept, as enough of each mutation to
    find it again."""
    if calls:
        entry["reviews"] = [dict(
            {field: getattr(call.mutation, field)
             for field in history.MUTATION_KEY_FIELDS + ("allele_key",)},
            record=call.mutation.genome_diff, review=call.review) for call in calls]


def _apply_reviews(sample, experiment, entry, user):
    """Ignore and keep what the file's own MutInt did, as an edit that can be undone."""
    wanted = {}
    for one in entry.get("reviews") or []:
        if not isinstance(one, dict) or one.get("review") not in (
                MutationCall.IGNORED, MutationCall.KEPT):
            continue
        identity = dict(one, supplemental_data={
            Mutation.COMPONENT: {Mutation.GENOME_DIFF: one.get("record") or {}}})
        wanted[history.key_from_identity(
            history.keyed_identity(experiment, identity))] = one["review"]
    if not wanted:
        return
    calls = MutationCall.objects.filter(sample=sample).select_related("mutation")
    if entry.get("caller") == callers.MANUAL:
        calls = calls.filter(source=callers.MANUAL)
    elif entry.get("name") and entry.get("caller"):
        calls = calls.filter(source=entry["name"])
    for review in (MutationCall.IGNORED, MutationCall.KEPT):
        history.review_calls(
            experiment, user,
            [call for call in calls if wanted.get(history.mutation_key(call.mutation)) == review],
            review, note="%s where the archive came from."
                         % dict(MutationCall.REVIEWS)[review])


def metadata_csv(manifest):
    """The archive's `metadata.csv`, from the manifest's samples.

    Written so the other import types could place these files without the manifest, and
    read back by the archive importer itself so placement is `metadata.parse` in both
    directions. Population and time point go together or not at all, as that parser
    requires; an unplaced sample has neither. A sample with several callers' results has a row
    for each file, saying whose it is.
    """
    return sample_metadata.write(
        {"sample": entry["name"],
         "population": entry["population"],
         "time_point": entry.get("time_point"),
         "is_clonal": entry.get("is_clonal", True),
         "treatment": entry.get("treatment") or "",
         "description": entry.get("description") or "",
         "flags": {field: bool(entry.get(field)) for field in FLAG_FIELDS},
         "caller": calls.get("caller"),
         "call_set": calls.get("name"),
         "primary": calls.get("primary", True),
         "data": os.path.basename(calls["file"])}
        for entry in manifest["samples"] for calls in calls_of(entry))


def calls_of(entry):
    """A manifest sample's files: its `calls`, or the one file standing for them."""
    return entry.get("calls") or [{"file": entry["file"]}]


def archive_parts(experiment):
    """`(manifest, {file: text})`: everything an archive holds but the reference's two files.

    Apart from `write_parts` so that a release can read what it is about to keep, and say
    which version each thing is at, before anything is written."""
    manifest, files = _manifest_and_files(experiment)
    if reference_store.stored_reference(experiment.id) is None:
        raise ArchiveError("%s's reference files could not be read from the store."
                           % (experiment.name,))
    texts = {}
    for file, (sample, sources) in files.items():
        write = export_vcf_text if file.endswith(".vcf") else export_gd_text
        texts[file] = write(sample, sources, ignored=True)
    return manifest, texts


def write_parts(experiment, manifest, texts, fileobj):
    """Write `archive_parts`' answer as a zip to `fileobj`."""
    root = slug(experiment.name)
    with zipfile.ZipFile(fileobj, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("%s/%s" % (root, MANIFEST),
                         json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
        archive.writestr("%s/%s" % (root, sample_metadata.FILENAME), metadata_csv(manifest))
        for filename in (store.REFERENCE_GFF3, store.REFERENCE_FASTA):
            archive.write(store.experiment_reference_path(experiment.id, filename),
                          "%s/%s/%s" % (root, REFERENCE_DIR, filename))
        for file, text in texts.items():
            archive.writestr("%s/%s" % (root, file), text)


def write_archive(experiment, fileobj):
    """Write the experiment's archive as a zip to `fileobj`; returns the manifest."""
    manifest, texts = archive_parts(experiment)
    write_parts(experiment, manifest, texts, fileobj)
    return manifest


def archive_bytes(experiment):
    buffer = io.BytesIO()
    write_archive(experiment, buffer)
    return buffer.getvalue()


# --- reading --------------------------------------------------------------------------------


def find_archive_roots(paths_in_drop):
    """The directories, relative to the drop, holding a `mutint.json` -- `""` for the drop
    itself. A dropped folder keeps its top directory, so the manifest is usually one level
    down; a drop of the folder's *contents* puts it at the root."""
    roots = set()
    for relative in paths_in_drop:
        if os.path.basename(relative) == MANIFEST:
            roots.add(os.path.dirname(relative))
    return sorted(roots)


def under(root, relative):
    if root == "":
        return True
    return relative.startswith(root + os.sep) or relative.startswith(root + "/")


def is_archive_zip(path):
    """Whether a zip on disk holds a `mutint.json` anywhere inside it."""
    if not zipfile.is_zipfile(path):
        return False
    try:
        with zipfile.ZipFile(path) as archive:
            return any(os.path.basename(name) == MANIFEST for name in archive.namelist())
    except (OSError, zipfile.BadZipFile):
        return False


def extract_zip(path, target):
    """Unpack an archive zip into `target`, refusing any member that would land outside it."""
    target = os.path.realpath(target)
    with zipfile.ZipFile(path) as archive:
        for member in archive.infolist():
            destination = os.path.realpath(os.path.join(target, member.filename))
            if destination != target and not destination.startswith(target + os.sep):
                raise ArchiveError("%s contains a path outside the archive: %s"
                                   % (os.path.basename(path), member.filename))
        archive.extractall(target)


def zip_members(path):
    """The files inside an archive zip, relative to the zip, as the drop would list them."""
    with zipfile.ZipFile(path) as archive:
        return sorted(info.filename for info in archive.infolist() if not info.is_dir())


def read_manifest(path):
    """The manifest, checked for the shape this reader knows; `ArchiveError` otherwise."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            manifest = json.load(handle)
    except (OSError, ValueError) as error:
        raise ArchiveError("%s could not be read: %s" % (MANIFEST, error))
    return check_manifest(manifest)


def check_manifest(manifest):
    """A parsed manifest, or `ArchiveError` where it is not one this reader knows."""
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise ArchiveError("%s is not a MutInt archive manifest." % (MANIFEST,))
    version = manifest.get("version")
    if not isinstance(version, int) or version > VERSION:
        raise ArchiveError(
            "%s was written by a newer MutInt (archive version %s; this one reads up to %d)."
            % (MANIFEST, version, VERSION))
    for key, kind in (("experiment", dict), ("reference", dict), ("samples", list)):
        if not isinstance(manifest.get(key), kind):
            raise ArchiveError("%s has no %r section." % (MANIFEST, key))
    for entry in manifest["samples"]:
        for key in ("file", "name", "population"):
            if not isinstance(entry, dict) or not entry.get(key):
                raise ArchiveError("%s lists a sample without a %r." % (MANIFEST, key))
        for calls in entry.get("calls") or []:
            for key in ("file", "name", "caller"):
                if not isinstance(calls, dict) or not calls.get(key):
                    raise ArchiveError("%s lists results without a %r." % (MANIFEST, key))
    manifest.setdefault("populations", [])
    manifest.setdefault("publications", [])
    return manifest


def placement_for(manifest):
    """The manifest's samples as the `metadata.Metadata` the import seam reads.

    Through `metadata.parse` on the same CSV text the archive carries, so the archive's
    `metadata.csv` and the placement the importer applies are one thing -- and so a manifest
    naming an impossible coordinate is refused with the parser's own sentence.
    """
    return sample_metadata.parse(metadata_csv(manifest), source=MANIFEST)


def find_imported(experiment, entry):
    """The sample a manifest entry landed as, by the coordinate it was placed at."""
    placed = entry.get("time_point") is not None
    return (Sample.objects
            .filter(population__experiment=experiment,
                    population__name=entry["population"] if placed else UNSPECIFIED_POPULATION,
                    time_point=entry["time_point"] if placed else None,
                    name=entry["name"])
            .select_related("population")
            .first())


def _apply_calls(sample, entry):
    """What the manifest says of a sample's call sets that their files do not."""
    if entry.get("calls") == []:
        # Its results were deleted. The empty file standing in for them is not a caller
        # having looked and found nothing.
        CallSet.objects.filter(sample=sample).exclude(
            name__in=MutationCall.objects.filter(sample=sample, source__isnull=False)
            .values("source")).delete()
        return
    lead = call_sets.lead_of(sample)
    for calls in entry.get("calls") or []:
        call_set = CallSet.objects.filter(sample=sample, name=calls["name"]).first()
        if call_set is None:
            continue
        call_set.version = str(calls.get("version") or call_set.version)[:50]
        call_set.save(update_fields=["version"])
        if calls.get("source_name"):
            call_sets.keep_details(sample, call_set, {"source_name": calls["source_name"]})
    if lead is not None:
        # The sample shows its leading set's details, so the two are kept alike.
        lead.refresh_from_db()
        call_sets.keep_details(
            sample, lead, {"source_name": sample.source_name, "is_clonal": sample.is_clonal},
            {group: sample.record(group) for group in (Sample.SEQUENCING, Sample.INPUTS)})


def accession_refusals(experiment, manifest):
    """Why the archive's accession numbers cannot be given back to `experiment`: sentences,
    none when they can. Asked before anything is imported, because a sample left without its
    old number would be given a new one for good."""
    numbered = [(accessions.EXPERIMENT, manifest["experiment"].get("accession"), experiment)]
    numbered += [(accessions.SAMPLE, entry.get("accession"), find_imported(experiment, entry))
                 for entry in manifest["samples"]]
    numbered = [one for one in numbered if one[1]]
    if not numbered:
        return ["The archive carries no accession numbers."]
    given = [accession for _, accession, _ in numbered]
    twice = sorted({accession for accession in given if given.count(accession) > 1})
    return ["The archive gives %s to more than one thing." % accession for accession in twice] + [
        reason for reason in (accessions.refusal(kind, accession, obj, revive=True)
                              for kind, accession, obj in numbered) if reason]


@transaction.atomic
def restore_accessions(experiment, manifest, imported):
    """Give the experiment and its samples the numbers they had where the archive was written."""
    versions = accessions.versions_enabled()

    def restore(obj, described):
        if not described.get("accession"):
            return
        accessions.claim(obj, described["accession"], revive=True)
        # The version it was at, never lowering one it has here.
        if versions and isinstance(described.get("version"), int) and described["version"] > obj.version:
            obj.version = described["version"]
            obj.save(update_fields=["version"])

    restore(experiment, manifest["experiment"])
    for entry in manifest["samples"]:
        sample = imported.get(entry["file"])
        if sample is not None:
            restore(sample, entry)
    # The project's version too, where the experiment has landed in the project it left.
    # Its number is not claimed here: nothing else about a project is carried either.
    described, project = manifest.get("project") or {}, experiment.project
    if versions and project is not None:
        project.refresh_from_db(fields=["accession", "version"])
    if (versions and project is not None and project.accession
            and project.accession == described.get("accession")
            and isinstance(described.get("version"), int) and described["version"] > project.version):
        project.version = described["version"]
        project.save(update_fields=["version"])


@transaction.atomic
def apply_manifest(experiment, manifest, imported, user=None):
    """Write onto `experiment` everything the manifest says that the files could not.

    `imported` maps each manifest file to the `Sample` it became; a file that failed to
    import is absent and its entry is skipped. Every field the manifest carries replaces the
    target's: the archive is a copy of an experiment, and a copy that kept half of what it
    found would be neither. The ancestor is set last, by file, and cleared when the manifest
    says there is none -- and left alone when it says nothing, which an older manifest may.

    Returns the names of any study categories this site does not have. An import never adds to
    that list, which is the site administrators'.
    """
    from mutint_bibliome import citation
    from mutint_bibliome.models import Publication

    described = manifest["experiment"]
    if described.get("name"):
        experiment.name = described["name"]
    if "notes" in described:
        experiment.notes = described.get("notes") or ""
    if described.get("organism"):
        experiment.organism = str(described["organism"])[:300]
        experiment.tax_id = described.get("tax_id") or None
        experiment.tax_rank = str(described.get("tax_rank") or "")[:30]
        experiment.lineage = described.get("lineage") or []
    experiment.save(update_fields=["name", "notes", "organism", "tax_id", "tax_rank", "lineage"])

    unknown = []
    if "categories" in described:
        found, unknown = study_categories.matching(
            (one.get("key"), one.get("name")) for one in described["categories"] or [])
        experiment.categories.set(found)

    for described_population in manifest.get("populations") or []:
        if not described_population.get("name"):
            continue
        population, _ = Population.objects.get_or_create(
            experiment=experiment, name=described_population["name"])
        population.description = described_population.get("description") or ""
        population.species = described_population.get("species") or ""
        population.strain = described_population.get("strain") or ""
        population.save(update_fields=["description", "species", "strain"])

    for entry in manifest["samples"]:
        sample = imported.get(entry["file"])
        if sample is None:
            continue
        sample.source_name = entry.get("source_name") or sample.source_name
        sample.description = (entry.get("description") or "")[:300]
        # Only when the manifest has the key: an archive written before the column existed
        # has not said the sample had no treatment.
        if "treatment" in entry:
            sample.treatment = (entry.get("treatment") or "")[:100]
        sample.is_clonal = bool(entry.get("is_clonal", sample.is_clonal))
        for field in FLAG_FIELDS:
            if field in entry:
                setattr(sample, field, bool(entry[field]))
        groups = entry.get("supplemental_data") or {}
        for group in SAMPLE_GROUPS:
            if group in groups:
                sample.set_record(Sample.COMPONENT, group, groups[group], save=False)
        sample.save()
        _apply_calls(sample, entry)
        # MutInt's own pairings follow the inputs just written; the rest are the archive's to
        # say, and an archive that says nothing leaves them as they are.
        sequencing_runs.refresh_from_inputs(sample)
        if "sequencing_runs" in entry:
            sequencing_runs.apply_described(sample, entry["sequencing_runs"], user)
        for described_calls in [entry] + list(entry.get("calls") or []):
            _apply_reviews(sample, experiment, described_calls, user)

    if "callers_not_counted" in described:
        caller_policy.set_not_counted(experiment, described["callers_not_counted"], user)

    if "publications" in manifest:
        Publication.objects.filter(experiment=experiment).delete()
        for publication in manifest["publications"]:
            if publication.get("url") or publication.get("title"):
                Publication.objects.create(
                    experiment=experiment, url=publication.get("url") or "",
                    title=publication.get("title") or "",
                    details=citation.checked(publication.get("details")))
        # An archive written before the details were kept has only the DOIs.
        citation.request_details(experiment, user)

    if "ancestor" in described:
        ancestor = imported.get(described["ancestor"]) if described["ancestor"] else None
        if ancestor is not None:
            experiment.set_ancestor(ancestor, user)
        elif not described["ancestor"]:
            experiment.clear_ancestor()
    return unknown
