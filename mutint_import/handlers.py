"""The import types mutint-core itself provides.

Each is registered with ``mutint_common.import_registry`` from ``ImportConfig.ready()``, exactly
as a plugin would register its own -- so these three have no privileged status beyond running
first by ``priority``.

The functions here are thin: detection and ingest already exist in ``breseq_folder``,
``reference``, and ``gd_import``. This module only gives them the uniform
``(experiment, staged_root, paths, user)`` shape the registry calls.
"""

import logging
import os

from django.db import transaction

from mutint_common import import_progress
from mutint_import.retry import with_retry
from mutint_common.import_registry import (
    KIND_REFERENCE,
    PRIORITY_ARCHIVE,
    PRIORITY_DATA,
    PRIORITY_REFERENCE,
    matches_patterns,
    register_import_handler,
)
from mutint_experiment import paths

logger = logging.getLogger("mutint_import.handlers")

REFERENCE_PATTERNS = [
    ".gbk", ".gb", ".gbff", ".genbank",
    ".gff", ".gff3",
    ".fa", ".fasta", ".fna", ".fas",
]

BRESEQ_PATTERNS = [
    # Everything a sample's *data* contributes lives in data/ -- the .gd beside the reference
    # it was called against. annotated.gd is not read at all now that annotation comes from
    # the stored reference. See mutint_import.breseq_folder.
    #
    # (This said "output/ is not consulted", and that stopped being true: breseq's HTML report
    # is kept now so a reader can see the evidence behind a call. It is claimed by
    # BRESEQ_DIRECTORIES below rather than from here, because no suffix describes it.)
    "data/output.gd",
    # ~10 KB, and the only source of the sample's read/coverage statistics now that they are
    # no longer scraped out of summary.html. Optional: a sample without it still imports.
    "data/summary.json",
    "data/reference.gff3",
    "data/reference.fasta",
    "data/reference.bam",
    "data/reference.bam.bai",
]

# breseq's own HTML report, claimed whole. It cannot be a pattern: breseq chooses the
# filenames inside it and they differ between releases -- 0.50 writes one self-contained
# `evidence.html` with the whole evidence tree zipped inside it, older ones write an
# `evidence/` directory of pages and images -- and "everything under this directory" is not a
# suffix. See `directories` on `register_import_handler`, and `store.sample_report_dir`.
BRESEQ_DIRECTORIES = ["output"]

# replace_annotation takes features, not sequence, so a FASTA has nothing it can use.
# FASTA is included even though a FASTA carries no annotation to install: this type is also
# how an experiment's contigs get renamed, and a rename with no annotation change is a
# legitimate thing to arrive holding. A FASTA whose sequence and names both match is simply a
# no-op, which is the same answer the GenBank of an unchanged genome already gets.
ANNOTATION_PATTERNS = [".gbk", ".gb", ".gbff", ".genbank", ".gff", ".gff3",
                       ".fa", ".fasta", ".fna", ".fas"]

GENOMEDIFF_PATTERNS = [".gd"]
VCF_PATTERNS = [".vcf", ".vcf.gz"]

# The one file that makes a directory a sample. `breseq_folder` owns the definition; this is
# the suffix form of it, for reading sample names back off a list of claimed paths.
GD_RELATIVE_SUFFIX = "data/output.gd"

# Where each type sits in the Import data page's dropdown, which is deliberately not the order they
# run in -- see `menu_order` on `register_import_handler`. Mutations first because that is
# what people come here for; replacing an established genome's annotation last because it is
# the rarest and the hardest to undo.
MENU_GENOMEDIFF = 10
MENU_VCF = 15
MENU_BRESEQ = 20
MENU_ARCHIVE = 25
MENU_REFERENCE = 30
MENU_REPLACE_ANNOTATION = 90

#: What the Import data page uploads for the MutInt Archive tab: the manifest, a zip that
#: may hold one, and everything under the two directories an archive keeps. Deliberately
#: not `.gd` or `.vcf` -- `identify()` names types in priority order, and this handler runs
#: first, so a stray `.gd` on any tab would otherwise be described as looking like an archive.
ARCHIVE_PATTERNS = ["mutint.json", ".zip"]
ARCHIVE_DIRECTORIES = ["samples", "reference"]


# --- breseq result folders ----------------------------------------------------------------

def _under_output(path, prefixes):
    """Whether `path` is inside a breseq sample's own `output/` directory."""
    lowered = path.replace(os.sep, "/").lower()
    return any(lowered.startswith((prefix.replace(os.sep, "/") + "output/").lower())
               for prefix in prefixes)


def breseq_sample_prefixes(staged_root):
    """Path prefixes of every breseq sample directory in the drop."""
    from mutint_import.breseq_folder import find_sample_dirs

    return tuple(os.path.relpath(d, staged_root) + os.sep
                 for d in find_sample_dirs(staged_root))


def inside_a_breseq_sample(path, prefixes):
    """Whether `path` lives inside a breseq sample directory, whoever claims it.

    **Wider than "claimed by the breseq handler", and it has to be.** A breseq run writes more
    into `data/` than the six files that handler names: `annotated.gd`, and since 0.50
    `output.vcf`. Excluding only what breseq *claims* leaves those to be picked up by the
    genomediff and VCF handlers, which import the sample's own mutations a second time as
    phantom samples called `annotated` and `output`.

    Found by importing a real breseq folder. The `.gd` half of it predates the VCF importer;
    adding VCF made it happen on every breseq folder rather than only where an `annotated.gd`
    survived, which is what made it visible.

    The rule is the honest one either way: everything under a breseq sample directory belongs
    to that sample, and it is `breseq_folder`'s business what to read out of it.
    """
    return path.startswith(prefixes)


def detect_breseq_folders(staged_root, paths):
    """Claim every file belonging to a directory that looks like a breseq sample.

    Directory-shaped rather than suffix-shaped, which is why this handler supplies its own
    detect: a sample is a directory containing data/output.gd, and
    the reference and BAM beside it belong to that sample rather than to the reference or
    genomediff handlers.
    """
    from mutint_import.breseq_folder import find_sample_dirs

    sample_dirs = find_sample_dirs(staged_root)
    if not sample_dirs:
        return []
    prefixes = tuple(
        os.path.relpath(d, staged_root) + os.sep for d in sample_dirs)
    return [p for p in paths
            if p.startswith(prefixes)
            and (matches_patterns(p, BRESEQ_PATTERNS) or _under_output(p, prefixes))]


def list_breseq_units(_staged_root, claimed):
    """One unit per sample directory, not per claimed file.

    A sample contributes five claimed paths -- the .gd, the reference pair and the BAM with
    its index -- so the default "one claimed file is one unit" would overstate the work
    fivefold and count nothing anybody is waiting on. The name must match what
    `breseq_folder._import_samples` reports, which is the directory's basename.

    **Derived from what was claimed, not from a second walk of the tree.** A sample *is* a
    directory holding `data/output.gd` and `detect_breseq_folders` has already found them
    all, so re-running `find_sample_dirs` here would traverse the whole staging area a
    second time to reach the same answer -- and the whole announcement is what the Import data page
    waits on before it can draw a single row. Reading it off the claim is both quicker and
    one fewer opinion about which directories are samples.
    """
    names = []
    for path in claimed:
        if not path.replace(os.sep, "/").lower().endswith(GD_RELATIVE_SUFFIX):
            continue
        # "<anything>/<sample>/data/output.gd" -> "<sample>"
        sample_dir = os.path.dirname(os.path.dirname(path))
        names.append(os.path.basename(sample_dir.rstrip(os.sep)))
    return names


def peek_breseq_folders(staged_root, _claimed, _experiment):
    from mutint_import import incoming
    from mutint_import.breseq_folder import find_gd_file, find_sample_dirs

    found, names = [], set()
    for sample_dir in find_sample_dirs(staged_root):
        name = os.path.basename(sample_dir.rstrip(os.sep))
        if name in names:
            continue        # the importer refuses the second folder of a name itself
        names.add(name)
        with open(find_gd_file(sample_dir), "rb") as handle:
            found.append(incoming.Incoming(os.path.relpath(sample_dir, staged_root), name,
                                           incoming.gd_metadata(handle)))
    return found


def handle_breseq_folders(experiment, staged_root, paths, user):
    from mutint_import.breseq_folder import import_samples_into

    return import_samples_into(experiment, staged_root, user=user)


# --- MutInt archives -----------------------------------------------------------------------

def detect_archives(staged_root, paths):
    """Claim every file under a folder holding `mutint.json`, and any zip holding one.

    An archive is a directory-shaped unit that brings its own reference, like a breseq
    folder, and everything in it belongs to it: the reference pair would otherwise go to the
    reference handler and the sample files to genomediff or vcf, each placing samples from a
    filename the manifest already speaks for. Claiming them all here is enough -- `run_import`
    hands a path to the first claimant in priority order, and this handler runs first.
    """
    from mutint_import import archive

    roots = archive.find_archive_roots(paths)
    claimed = [p for p in paths if any(archive.under(root, p) for root in roots)]
    for relative in paths:
        if relative in claimed or not relative.lower().endswith(".zip"):
            continue
        if archive.is_archive_zip(os.path.join(staged_root, relative)):
            claimed.append(relative)
    return claimed


def list_archive_units(staged_root, claimed):
    """One unit per sample file plus one for the reference, per archive.

    Named the way `handle_archives` reports them -- `reference`, then each sample file's
    basename -- which `test_import_progress.AnnouncedNamesTestCase` pins for every handler.
    A zip is announced from its listing, so the names match once it is unpacked.
    """
    names = []
    for root, files in _archive_contents(staged_root, claimed):
        names.append("reference")
        names.extend(os.path.basename(f) for f in files if _is_sample_file(root, f))
    return names


def _archive_contents(staged_root, claimed):
    """`[(root, [paths under it])]` for each archive in the claim, zips listed unopened."""
    from mutint_import import archive

    found = []
    roots = archive.find_archive_roots(claimed)
    for root in roots:
        found.append((root, [p for p in claimed if archive.under(root, p)]))
    for relative in claimed:
        if relative.lower().endswith(".zip") and not any(
                archive.under(root, relative) for root in roots):
            try:
                members = archive.zip_members(os.path.join(staged_root, relative))
            except Exception:
                members = []
            for inner in archive.find_archive_roots(members):
                found.append((relative, [os.path.join(relative, m) for m in members
                                         if archive.under(inner, m)]))
    return found


def _is_sample_file(root, relative):
    from mutint_import.archive import SAMPLES_DIR

    inside = relative[len(root) + 1:] if root else relative
    inside = inside.replace(os.sep, "/")
    parts = inside.split("/")
    return (SAMPLES_DIR in parts[:-1]
            and inside.lower().endswith((".gd", ".vcf", ".vcf.gz")))


def peek_archives(staged_root, claimed, _experiment):
    """Each sample file of each archive, placed where the manifest puts it.

    An archive is asked about only for hand edits it would replace: whose results its files
    are is the manifest's to say. One that cannot be read says nothing here, and the import
    reports why.
    """
    import json
    import zipfile
    from dataclasses import replace

    from mutint_import import archive, incoming, vcf
    from mutint_import import metadata as sample_metadata

    found = []
    for root, files in _archive_contents(staged_root, claimed):
        zipped = (zipfile.ZipFile(os.path.join(staged_root, root))
                  if root.lower().endswith(".zip") else None)

        def opened(relative):
            if zipped is not None:
                return zipped.open(relative[len(root) + 1:].replace(os.sep, "/"))
            return open(os.path.join(staged_root, relative), "rb")

        try:
            with opened(next(f for f in files if os.path.basename(f) == archive.MANIFEST)) as h:
                manifest = archive.check_manifest(json.load(h))
            with sample_metadata.applying(archive.placement_for(manifest)):
                for relative in files:
                    if not _is_sample_file(root, relative):
                        continue
                    filename = os.path.basename(relative)
                    with opened(relative) as handle:
                        inputs = (
                            [incoming.Incoming(relative, filename[:-len(".gd")],
                                               incoming.gd_metadata(handle))]
                            if filename.lower().endswith(".gd")
                            else incoming.vcf_inputs(handle, relative))
                    for one in inputs:
                        row = incoming.placement(one.metadata, one.name, one.aliases)[0]
                        found.append(replace(one, row=row, replaces=True))
        except (archive.ArchiveError, sample_metadata.MetadataError, OSError, KeyError,
                ValueError, StopIteration, vcf.VcfError, zipfile.BadZipFile):
            logger.info("could not look inside %s before importing it", root, exc_info=True)
        finally:
            if zipped is not None:
                zipped.close()
    return found


def handle_archives(experiment, staged_root, paths, user, options=None):
    """Rehydrate an exported experiment: reference, samples, then the manifest.

    Per archive: read the manifest; install the reference from the archive's stored pair,
    all or nothing -- the samples are defined against it, so a refused reference refuses
    them too; import each sample file through the same `.gd` and VCF importers a plain drop
    uses, under a `metadata.applying` built from the manifest so placement is the one rule;
    then `archive.apply_manifest` writes what the files cannot say. Derived data is rebuilt
    once at the end, after the ancestor is set, since it subtracts that sample.
    """
    import shutil
    import tempfile

    from mutint_common.import_registry import ConfirmationRequired
    from mutint_import import archive, vcf, vcf_import
    from mutint_import import metadata as sample_metadata
    from mutint_import import reference as reference_io
    from mutint_import import reference_store
    from mutint_import.annotation import install_annotation
    from mutint_import.gd_import import (
        _parse_document,
        import_document_as_sample,
        import_warnings,
        prepare_experiment_by_id,
        record_document_header,
        record_document_inputs,
        run_post_processing,
    )

    results = []
    total = 0
    imported_any = False
    scratch = []
    try:
        for root, files in _archive_contents(staged_root, paths):
            base = staged_root
            if root.lower().endswith(".zip"):
                # Unpacked beside nothing the drop owns: a CLI import may be walking a
                # directory the operator keeps, and the staging area is removed anyway.
                target = tempfile.mkdtemp(prefix="mutint-archive-")
                scratch.append(target)
                try:
                    archive.extract_zip(os.path.join(staged_root, root), target)
                except Exception as exc:
                    logger.exception("could not unpack %s", root)
                    for name in list_archive_units(staged_root, [root]):
                        entry = {"file": name, "mutations": 0, "error": str(exc)}
                        results.append(entry)
                        import_progress.begin(name)
                        import_progress.report(entry)
                    continue
                base = target
                members = [os.path.relpath(os.path.join(dirpath, f), target)
                           for dirpath, _d, fs in os.walk(target) for f in fs]
                inner = archive.find_archive_roots(members)[0]
                files = [m for m in members if archive.under(inner, m)]
                root = inner

            sample_files = [f for f in files if _is_sample_file(root, f)]
            unit_names = ["reference"] + [os.path.basename(f) for f in sample_files]

            def refuse_all(message):
                for name in unit_names:
                    entry = {"file": name, "mutations": None if name == "reference" else 0,
                             "error": message}
                    if name == "reference":
                        entry["kind"] = KIND_REFERENCE
                    results.append(entry)
                    import_progress.begin(name)
                    import_progress.report(entry)

            try:
                manifest = archive.read_manifest(
                    os.path.join(base, root, archive.MANIFEST) if root
                    else os.path.join(base, archive.MANIFEST))
            except archive.ArchiveError as error:
                refuse_all(str(error))
                continue
            restoring = bool((options or {}).get("restore_accessions"))
            if restoring:
                refusals = archive.accession_refusals(experiment, manifest)
                if refusals:
                    refuse_all("not imported, because its accession numbers cannot be restored: "
                               + " ".join(refusals))
                    continue

            # The reference, all or nothing, from the stored pair as `copy_reference` does.
            import_progress.begin("reference")
            try:
                folder = os.path.join(base, root) if root else base
                with open(os.path.join(folder, manifest["reference"]["gff3"]),
                          "r", encoding="utf-8") as handle:
                    gff3_text = handle.read()
                with open(os.path.join(folder, manifest["reference"]["fasta"]),
                          "r", encoding="utf-8") as handle:
                    sequences = list(reference_io.parse_fasta(handle))
                if not sequences:
                    raise archive.ArchiveError("the archive's reference FASTA holds no sequence")
                install_annotation(
                    experiment, gff3_text, sequences,
                    allow_rename=bool((options or {}).get("confirm_rename")))
            except reference_store.RenameRequired as ask:
                raise ConfirmationRequired(_rename_payload(experiment, ask.plan, "reference"))
            except reference_store.ReferenceMismatch:
                logger.info("archive reference refused for experiment %s: sequence differs",
                            experiment.id)
                entry = {"file": "reference", "mutations": None, "kind": KIND_REFERENCE,
                         "error": ("the archive's reference genome is not this experiment's, "
                                   "which cannot be changed from here; import it into an "
                                   "experiment with no reference, or one with the same")}
                results.append(entry)
                import_progress.report(entry)
                for name in unit_names[1:]:
                    entry = {"file": name, "mutations": 0,
                             "error": "not imported: the archive's reference was refused"}
                    results.append(entry)
                    import_progress.begin(name)
                    import_progress.report(entry)
                continue
            except Exception as exc:
                logger.exception("archive reference failed for experiment %s", experiment.id)
                entry = {"file": "reference", "mutations": None, "kind": KIND_REFERENCE,
                         "error": str(exc)}
                results.append(entry)
                import_progress.report(entry)
                for name in unit_names[1:]:
                    entry = {"file": name, "mutations": 0,
                             "error": "not imported: the archive's reference was refused"}
                    results.append(entry)
                    import_progress.begin(name)
                    import_progress.report(entry)
                continue
            entry = {"file": "reference", "mutations": None, "kind": KIND_REFERENCE,
                     "error": None}
            results.append(entry)
            import_progress.report(entry)

            context = prepare_experiment_by_id(experiment.id, user=user)
            imported = {}
            by_basename = {os.path.basename(calls["file"]): entry
                           for entry in manifest["samples"]
                           for calls in archive.calls_of(entry)}
            try:
                placement = archive.placement_for(manifest)
            except sample_metadata.MetadataError as error:
                for name in unit_names[1:]:
                    entry = {"file": name, "mutations": 0, "error": str(error)}
                    results.append(entry)
                    import_progress.begin(name)
                    import_progress.report(entry)
                continue

            with sample_metadata.applying(placement):
                for relative in sample_files:
                    filename = os.path.basename(relative)
                    path = os.path.join(base, relative)
                    import_progress.begin(filename)
                    entry_of = by_basename.get(filename)

                    def import_one(path=path, filename=filename):
                        stem = filename
                        for suffix in (".vcf.gz", ".vcf", ".gd"):
                            if stem.lower().endswith(suffix):
                                stem = stem[:-len(suffix)]
                                break
                        with transaction.atomic():
                            if filename.lower().endswith((".vcf", ".vcf.gz")):
                                with open(path, "rb") as handle:
                                    document = vcf.read(handle, filename)
                                count = replaced = 0
                                warnings = []
                                for name in vcf_import.sample_names_for(document, filename):
                                    c, r, problems = vcf_import.import_sample(
                                        document, name, context, experiment,
                                        filename=filename)
                                    count += c
                                    replaced += r
                                    warnings.extend(problems)
                                return count, replaced, warnings
                            with open(path, "rb") as handle:
                                document = _parse_document(handle)
                            document.file_name = filename
                            sample, count, replaced = import_document_as_sample(
                                document, stem, context)
                            record_document_inputs(sample, document, filename)
                            record_document_header(sample, document)
                            return count, replaced, import_warnings(document)

                    try:
                        count, replaced, warnings = with_retry(import_one, describe=filename)
                        entry = {"file": filename, "mutations": count, "error": None,
                                 "warnings": warnings, "replaced": replaced,
                                 "named_by": archive.MANIFEST}
                        total += count
                        imported_any = True
                        if entry_of is not None:
                            sample = archive.find_imported(experiment, entry_of)
                            if sample is not None:
                                imported[entry_of["file"]] = sample
                    except Exception as exc:
                        logger.exception("archive sample import failed for %s", relative)
                        entry = {"file": filename, "mutations": 0, "error": str(exc),
                                 "warnings": []}
                    results.append(entry)
                    import_progress.report(entry)

            try:
                unknown = archive.apply_manifest(experiment, manifest, imported, user)
                if unknown:
                    entry = {"file": archive.MANIFEST, "mutations": None, "kind": KIND_REFERENCE,
                             "error": None, "warnings": [
                                 "This site has no study category %s, so the experiment was not "
                                 "given it. A site administrator can add it." % name
                                 for name in unknown]}
                    results.append(entry)
                    import_progress.report(entry)
                if restoring:
                    archive.restore_accessions(experiment, manifest, imported)
            except Exception as exc:
                logger.exception("archive manifest could not be applied to experiment %s",
                                 experiment.id)
                entry = {"file": archive.MANIFEST, "mutations": None, "kind": KIND_REFERENCE,
                         "error": "the experiment's details could not be applied: %s" % exc}
                results.append(entry)
                import_progress.report(entry)
    finally:
        for target in scratch:
            shutil.rmtree(target, ignore_errors=True)

    if imported_any:
        import_progress.stage("Recomputing derived data\u2026")
        run_post_processing(experiment)

    return {"files": results, "total_mutations": total}


# --- reference genomes --------------------------------------------------------------------

def detect_annotation(staged_root, paths):
    """As detect_reference, but only files that carry annotation."""
    inside_a_sample = set(detect_breseq_folders(staged_root, paths))
    return [p for p in paths
            if p not in inside_a_sample and matches_patterns(p, ANNOTATION_PATTERNS)]


def detect_reference(staged_root, paths):
    """Reference files at the drop root, never ones inside a breseq sample.

    A breseq sample carries data/reference.fasta and data/reference.gff3, which match the
    reference extensions. Those belong to their sample -- the breseq handler hash-checks them
    against the experiment -- so claiming them here would both steal them from that check and
    report them as separate files.
    """
    inside_a_sample = set(detect_breseq_folders(staged_root, paths))
    return [p for p in paths
            if p not in inside_a_sample and matches_patterns(p, REFERENCE_PATTERNS)]


def handle_reference(experiment, staged_root, paths, user, options=None):
    return _ingest_reference(experiment, staged_root, paths, annotation_only=False,
                             options=options)


def handle_replace_annotation(experiment, staged_root, paths, user, options=None):
    """Refresh an established reference's gene annotation, leaving its sequence alone.

    The narrow half of what the retired `/import/reference/` page could do. That page also
    accepted `replace=True`, which overwrote a *different* genome; this deliberately does not.
    Sameness of sequence is the invariant every sample is hash-checked against, so a UI that
    can quietly break it is worse than no UI at all -- `reference_store.establish_or_check`
    still takes `replace=` for a shell operator who genuinely needs it.
    """
    return _ingest_reference(experiment, staged_root, paths, annotation_only=True,
                             options=options)


def _rename_payload(experiment, plan, filename):
    """What the user is being asked to agree to, in their terms.

    The re-import warning is the consequence most likely to be discovered months later:
    `gd_import._check_seq_ids` refuses a `.gd` whose seq_ids are not the reference's, so the
    original breseq folders stop being re-importable the moment their contigs are renamed.
    """
    from mutint_sample.models import Mutation, Sample

    counts = {
        "mutations": Mutation.objects.filter(
            experiment=experiment,
            seq_id__in=list(plan.mapping)).count(),
        "samples": Sample.objects.filter(
            **{paths.to_experiment(): experiment}).count(),
        "alignments": Sample.objects.filter(
            **{paths.to_experiment(): experiment},
            bam_stored=True).count(),
    }
    payload = dict(plan.as_payload(counts), kind="rename", file=filename)
    payload["message"] = (
        "%s %s this experiment's genome under different contig names."
        % (filename, "are" if ", " in filename else "is"))
    payload["warnings"] = [
        "Stored alignments keep their current contig names and go on working -- igv is given "
        "an alias table so reads and coverage still resolve.",
        "Re-importing these samples from their original breseq result folders will be "
        "refused afterwards: their data/output.gd still names the old contigs.",
    ]
    return payload


def _ingest_reference(experiment, staged_root, paths, annotation_only, options=None):
    """Establish (or refresh) the reference from every file the drop carries, at once.

    The files are one reference -- a chromosome in one GenBank, a plasmid in another -- so
    they are merged by `reference.normalize_references` and `establish_or_check` is called
    **once**. Establishing them one at a time was the bug this replaced: the first file
    became the reference and every later one was refused as a different genome.

    All or nothing. A file that cannot be read stops the whole set and nothing is
    established, because a partial reference is a trap: the Reference Sequence tab is gone
    once the experiment has one, and `replace_annotation` refuses a different sequence, so an
    experiment left holding the chromosome alone could not be completed from the page.
    Every file's row therefore carries the same error, whose text names the file at fault.
    The rows stay one per file, since `run_import` announced them by name.
    """
    from mutint_common.import_registry import ConfirmationRequired
    from mutint_import import annotation
    from mutint_import import reference as reference_io
    from mutint_import import reference_store

    if annotation_only and not reference_store.has_reference(experiment):
        refusals = [{"file": p, "mutations": None, "kind": KIND_REFERENCE,
                     "error": ("this experiment has no reference genome yet; set the "
                               "sequence first, then replace its annotation")}
                    for p in paths]
        for entry in refusals:
            import_progress.report(entry)
        return {"files": refusals, "total_mutations": 0}

    for relative in paths:
        import_progress.begin(relative)

    error = None
    warnings = {relative: [] for relative in paths}
    try:
        gff3_text, sequences, duplicates, renames = reference_io.normalize_references(
            [(os.path.join(staged_root, relative), os.path.basename(relative))
             for relative in paths])
        # On the row of the file concerned, by basename -- which is the name
        # normalize_references was given for it.
        notices = ([(duplicate.skipped_file, duplicate) for duplicate in duplicates]
                   + [(rename.file, rename) for rename in renames])
        for file_name, notice in notices:
            for relative in paths:
                if os.path.basename(relative) == file_name:
                    warnings[relative].append(str(notice))
        # Through `install_annotation`, not `establish_or_check` directly: a replaced
        # annotation re-annotates every mutation and rebuilds what derives from them, which a
        # plain replace used to leave stale until `./mutint reannotate`. On a first reference
        # it is `establish_or_check` and nothing more.
        annotation.install_annotation(
            experiment, gff3_text, sequences,
            allow_rename=bool((options or {}).get("confirm_rename")))
    except reference_store.RenameRequired as ask:
        # Not an error and not a per-file result: the same genome arrived under different
        # contig names, and renaming rewrites every mutation in the experiment. It
        # propagates out of run_import as a question about the whole drop.
        raise ConfirmationRequired(_rename_payload(experiment, ask.plan, ", ".join(paths)))
    except reference_store.ReferenceMismatch:
        # Named separately from the blanket handler below: this is the one failure a user
        # can act on, and the hash-vs-hash text establish_or_check raises does not say so.
        logger.info("reference refused for %s: sequence differs", ", ".join(paths))
        if annotation_only:
            error = ("the sequence in this file is not this experiment's reference "
                     "genome; annotation can only be replaced for the same sequence")
        else:
            # Reachable only through auto-detect, dropping a genome beside data into an
            # experiment that already has one: the tab itself is withdrawn by then.
            error = ("the sequence in this file is not this experiment's reference genome, "
                     "which cannot be changed from here")
        if len(paths) > 1:
            error = error.replace("in this file", "in these files")
    except Exception as exc:
        logger.exception("reference import failed for %s", ", ".join(paths))
        error = str(exc)

    results = []
    for relative in paths:
        entry = {"file": relative, "mutations": None, "kind": KIND_REFERENCE,
                 "error": error, "warnings": warnings[relative]}
        results.append(entry)
        import_progress.report(entry)
    return {"files": results, "total_mutations": 0}


# --- bare GenomeDiff files ----------------------------------------------------------------

def detect_genomediff(staged_root, paths):
    """Only .gd files that are not part of a breseq sample.

    Without this the breseq folder's own data/output.gd would be claimed twice. The
    registry hands each file to the first handler that claims it, and breseq folders run at the
    same priority, so this exclusion has to be explicit rather than relying on ordering.

    Excluded by *directory*, not by what breseq claims: `data/annotated.gd` sits beside
    `output.gd` and no breseq pattern names it, so a claim-based exclusion imported it as a
    phantom sample called `annotated`. See `inside_a_breseq_sample`.
    """
    prefixes = breseq_sample_prefixes(staged_root)
    return [p for p in paths
            if not inside_a_breseq_sample(p, prefixes)
            and matches_patterns(p, GENOMEDIFF_PATTERNS)]


def peek_genomediff(staged_root, claimed, _experiment):
    from mutint_import import incoming

    found = []
    for relative in claimed:
        filename = os.path.basename(relative)
        name = filename[:-3] if filename.lower().endswith(".gd") else filename
        with open(os.path.join(staged_root, relative), "rb") as handle:
            found.append(incoming.Incoming(relative, name, incoming.gd_metadata(handle)))
    return found


def handle_genomediff(experiment, staged_root, paths, user):
    from mutint_import.gd_import import (
        _parse_document,
        import_document_as_sample,
        import_warnings,
        record_document_header,
        record_document_inputs,
    )
    from mutint_import.gd_import import prepare_experiment_by_id
    from mutint_import.reference_store import has_reference

    context = prepare_experiment_by_id(experiment.id, user=user)

    if not has_reference(experiment):
        # A .gd carries no reference, so it cannot establish the one every sample shares.
        # In a mixed drop the reference handler has already run (lower priority), so reaching
        # here means none was supplied.
        refusals = [{"file": os.path.basename(p), "mutations": 0,
                     "error": ("this experiment has no reference genome; add one "
                               "(GenBank, GFF3 or FASTA) before importing .gd files")}
                    for p in paths]
        for entry in refusals:
            import_progress.report(entry)
        return {"files": refusals, "total_mutations": 0}

    results = []
    total = 0
    for relative in paths:
        filename = os.path.basename(relative)
        sample_name = filename[:-3] if filename.lower().endswith(".gd") else filename
        import_progress.begin(filename)

        def import_one(relative=relative, sample_name=sample_name):
            with transaction.atomic():
                with open(os.path.join(staged_root, relative), "rb") as handle:
                    document = _parse_document(handle)
                document.file_name = os.path.basename(relative)
                sample, count, replaced = import_document_as_sample(
                    document, sample_name, context)
                # What it was made from and what its header said, refreshed on every
                # import -- neither runs through `get_or_create(defaults=...)`.
                record_document_inputs(sample, document, filename)
                record_document_header(sample, document)
                return count, replaced, import_warnings(document)

        try:
            # Retried only for lock contention, and safe to retry because the transaction
            # above rolls back whole and re-import is idempotent. See mutint_import.retry.
            count, replaced, warnings = with_retry(import_one, describe=filename)
            entry = {"file": filename, "mutations": count, "error": None,
                     "warnings": warnings,
                     "replaced": replaced,
                     "named_by": context.get("placements", {}).get(sample_name)}
            total += count
        except Exception as exc:
            logger.exception("genomediff import failed for %s", relative)
            entry = {"file": filename, "mutations": 0, "error": str(exc)}
        results.append(entry)
        import_progress.report(entry)

    if total:
        # Recompute what the new mutations changed: the experiment filter, the plugin
        # rebuilds (fixation, convergence), static stats and the dashboard.
        #
        # This was missing, so **no .gd imported through the web ever triggered any of
        # it** -- Fixed Mutations and Converged Mutations stayed empty however good the
        # data was, and the stats were whatever the last CLI upload left behind. The CLI
        # path (`gd_import.import_genomediffs`) and the breseq-folder handler both do this;
        # only this one did not, which is why the gap was invisible.
        #
        # Once, after all files, not once per file: the rebuilds are whole-experiment and
        # fixation compares an ALE's last two flasks, which is not knowable until every
        # sample is in. A drop that also carried breseq folders runs it a second time from
        # that handler -- idempotent, and cheaper than teaching the two to coordinate.
        from mutint_import.gd_import import run_post_processing

        import_progress.stage("Recomputing derived data…")
        run_post_processing(experiment)

    return {"files": results, "total_mutations": total}


def detect_vcf(staged_root, paths):
    """Only .vcf files that are not part of a breseq sample, mirroring detect_genomediff.

    breseq 0.50 writes `data/output.vcf` beside its `.gd`, so without the directory exclusion
    every breseq folder imported its own mutations twice -- once properly, and once as a
    sample named `output`. See `inside_a_breseq_sample`.
    """
    prefixes = breseq_sample_prefixes(staged_root)
    return [p for p in paths
            if not inside_a_breseq_sample(p, prefixes)
            and matches_patterns(p, VCF_PATTERNS)]


def list_vcf_units(staged_root, claimed):
    """One unit per sample the drop will produce, which is not one per file.

    A twelve-column VCF is twelve samples' worth of work, and a progress bar counting files
    would sit at 0/1 for the length of it. The announced name must equal the `file` key of the
    eventual result -- `test_import_progress.AnnouncedNamesTestCase` pins that -- so this reads
    each file's header to find out what the samples are called, and `handle_vcf` reports under
    exactly the same names.
    """
    from mutint_import import vcf, vcf_import

    names = []
    for relative in claimed:
        filename = os.path.basename(relative)
        try:
            with open(os.path.join(staged_root, relative), "rb") as handle:
                document = vcf.read(handle, filename)
        except Exception:
            # Unreadable here is reported by the handler, which is the one place that should
            # say so. Announce the file itself so the row exists to carry the error.
            names.append(filename)
            continue
        names.extend(vcf_import.sample_names_for(document, filename))
    return names


def peek_vcf(staged_root, claimed, _experiment):
    from mutint_import import incoming, vcf

    found = []
    for relative in claimed:
        try:
            with open(os.path.join(staged_root, relative), "rb") as handle:
                found.extend(incoming.vcf_inputs(handle, relative))
        except (vcf.VcfError, OSError, EOFError):
            continue        # the handler reports it, on the file's own line
    return found


def handle_vcf(experiment, staged_root, paths, user):
    """Import variant calls, one MutInt sample per VCF sample column."""
    from mutint_import import vcf, vcf_import
    from mutint_import.gd_import import prepare_experiment_by_id, run_post_processing
    from mutint_import.reference_store import has_reference

    context = prepare_experiment_by_id(experiment.id, user=user)

    if not has_reference(experiment):
        # A VCF carries no reference, and the reference is also what the REF check and MOB
        # inference read -- so this is refused for two reasons rather than one.
        refusals = [{"file": os.path.basename(p), "mutations": 0,
                     "error": ("this experiment has no reference genome; add one "
                               "(GenBank, GFF3 or FASTA) before importing VCF files")}
                    for p in paths]
        for entry in refusals:
            import_progress.report(entry)
        return {"files": refusals, "total_mutations": 0}

    results = []
    total = 0
    for relative in paths:
        filename = os.path.basename(relative)
        try:
            with open(os.path.join(staged_root, relative), "rb") as handle:
                document = vcf.read(handle, filename)
        except Exception as exc:
            logger.exception("could not read %s", relative)
            entry = {"file": filename, "mutations": 0, "error": str(exc)}
            results.append(entry)
            import_progress.begin(filename)
            import_progress.report(entry)
            continue

        for sample_name in vcf_import.sample_names_for(document, filename):
            import_progress.begin(sample_name)

            def import_one(sample_name=sample_name):
                with transaction.atomic():
                    return vcf_import.import_sample(
                        document, sample_name, context, experiment, filename=filename)

            try:
                count, replaced, problems = with_retry(import_one, describe=sample_name)
                entry = {"file": sample_name, "mutations": count, "error": None,
                         "warnings": problems, "replaced": replaced,
                         "named_by": context.get("placements", {}).get(sample_name)}
                total += count
            except Exception as exc:
                logger.exception("vcf import failed for %s in %s", sample_name, relative)
                entry = {"file": sample_name, "mutations": 0, "error": str(exc),
                         "warnings": []}
            results.append(entry)
            import_progress.report(entry)

    if total:
        import_progress.stage("Recomputing derived data\u2026")
        run_post_processing(experiment)

    return {"files": results, "total_mutations": total}


def register_core_import_handlers():
    register_import_handler(
        name="mutint_archive",
        label="MutInt Archive (a folder or zip from Export experiment)",
        patterns=ARCHIVE_PATTERNS,
        directories=ARCHIVE_DIRECTORIES,
        # Before the reference handler, so in pass one it claims the archive's reference
        # pair and sample files before either could be routed on its suffix.
        priority=PRIORITY_ARCHIVE,
        detect=detect_archives,
        handle=handle_archives,
        list_units=list_archive_units,
        peek=peek_archives,
        accepts_options=True,
        # It establishes or updates the reference, so the annotator panels apply.
        annotators=True,
        menu_order=MENU_ARCHIVE,
        description="An experiment exported from MutInt: the reference genome, every "
                    "sample's mutations, and the experiment's own details, which replace "
                    "this experiment's. Drop the unzipped folder or the zip itself.")
    register_import_handler(
        name="reference",
        annotators=True,
        label="Reference genome (GenBank / GFF3 / FASTA)",
        patterns=REFERENCE_PATTERNS,
        priority=PRIORITY_REFERENCE,
        detect=detect_reference,
        handle=handle_reference,
        accepts_options=True,
        # A reference is the one thing an experiment needs that is usually already published,
        # so it is the one import type where naming a record beats finding a file.
        accepts_accessions=True,
        menu_order=MENU_REFERENCE,
        # Establishing a reference is a one-time act. Once the experiment has one,
        # offering this again invites the two things it will not do: replacing the
        # annotation (that is replace_annotation) and swapping in a different genome
        # (deliberately shell-only). Auto-detect still routes a reference dropped
        # alongside data, which is how a first drop establishes one.
        only_without_reference=True,
        description="Sets the nucleotide sequence and feature annotations every sample in the "
                    "experiment defines its mutations against. Multiple files uploaded at "
                    "the same time will be combined (e.g., for a chromosome and a plasmid). "
                    "Once you set the reference sequence, you will not be able to change the "
                    "nucleotide sequences but you can upload updated feature annotations.")
    register_import_handler(
        name="replace_annotation",
        annotators=True,
        label="Replace annotation or rename contigs (GenBank / GFF3 / FASTA)",
        patterns=ANNOTATION_PATTERNS,
        # Deliberately one step behind `reference`, which claims the same files: in
        # auto-detect the lower priority takes them all and this one claims nothing, so it is
        # reachable only by being named explicitly. That is what makes it a special option
        # rather than a second thing that fires whenever a GenBank is dropped.
        priority=PRIORITY_REFERENCE + 1,
        detect=detect_annotation,
        handle=handle_replace_annotation,
        accepts_options=True,
        # The same question at the other moment: a newer annotation of the genome already
        # established is exactly the thing NCBI has and this checkout does not.
        accepts_accessions=True,
        requires_reference=True,
        # Last, deliberately. It rewrites the genome every sample in the experiment is
        # checked against, and is the rarest and least reversible thing on the menu.
        menu_order=MENU_REPLACE_ANNOTATION,
        description="The nucleotide sequences in the files you upload must match existing "
                    "reference sequences. When they do, they will be used to update their "
                    "sequence identifiers and feature annotations.")
    register_import_handler(
        name="breseq_folder",
        label="Data folders (e.g., folders containing breseq output)",
        patterns=BRESEQ_PATTERNS,
        directories=BRESEQ_DIRECTORIES,
        priority=PRIORITY_DATA,
        detect=detect_breseq_folders,
        handle=handle_breseq_folders,
        list_units=list_breseq_units,
        peek=peek_breseq_folders,
        menu_order=MENU_BRESEQ,
        description="Upload one or more output folders containing *.gd, *.vcf, *.bam, *.gbk, "
                    "*.gff, and/or *.fasta files.<br>"
                    "For <i>breseq</i> output folders, references, mutations, read "
                    "alignments, and HTML files are imported.")
    register_import_handler(
        name="genomediff",
        label="Mutations in GenomeDiff format (*.gd)",
        patterns=GENOMEDIFF_PATTERNS,
        priority=PRIORITY_DATA + 10,
        detect=detect_genomediff,
        handle=handle_genomediff,
        # Reports a bare filename, not the path it was dropped under, so the announcement
        # has to say the same thing -- see `list_units` on `register_import_handler`.
        list_units=lambda _root, claimed: [os.path.basename(p) for p in claimed],
        peek=peek_genomediff,
        names_callers=True,
        # First in the menu. It runs last -- a .gd is hash-checked against a reference that
        # has to exist by then -- but it is the commonest thing anybody opens this page to
        # do, and it sat at the bottom for no reason other than that ordering.
        menu_order=MENU_GENOMEDIFF,
        # Absent until there is a reference. A bare .gd is a thing people will arrive
        # holding, so the answer they need -- get a reference in first -- is the page's
        # banner, which says exactly that and names .gd as the case it does not cover.
        # An entry you can see and cannot pick is a worse way to say the same thing.
        requires_reference=True,
        description='<a href="https://breseq.barricklab.org/latest/genomediff-file-format/" '
                    'target="_blank" rel="noopener">Format specification</a>')
    register_import_handler(
        name="vcf",
        label="Mutations in Variant Call Format (*.vcf)",
        patterns=VCF_PATTERNS,
        # Beside genomediff: both are mutations against a reference that must already exist,
        # and neither can run before the reference handler.
        priority=PRIORITY_DATA + 10,
        detect=detect_vcf,
        handle=handle_vcf,
        list_units=list_vcf_units,
        peek=peek_vcf,
        names_callers=True,
        menu_order=MENU_VCF,
        requires_reference=True,
        description='<a href="https://samtools.github.io/hts-specs/" target="_blank" '
                    'rel="noopener">Format specification</a>')
