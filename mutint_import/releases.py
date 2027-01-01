"""Released versions of what a site numbers: `EVOX000123.2`.

On only where `MUTINT_ACCESSION_VERSIONS` is, and this module is the only writer.

**A release is a kept copy of an experiment's archive**, as `mutint_import.archive` writes it:
the reference, a mutation file per sample and the manifest, and nothing derived from reads. It
is kept under the store for good, so a version can be downloaded as it was published.

- **An experiment's version goes up at every release**, and a release is refused when nothing
  it holds has changed since the last.
- **A sample's goes up only when that sample changed**: its file or what the manifest says of
  it. So `EVOS000456.1` can sit in `EVOX000123.3`.
- **A project's goes up whenever something under it is released or withdrawn.** Its version
  is a list of its experiments and the version each was at, not a second copy.
  `release_project` releases every changed experiment as one project version.

Between releases the pages show the data as it stands, and `changed_since` says whether that
is what the latest version holds. Nothing here changes the data.

**A kept archive is never rewritten, so every layout the writer has produced must stay
readable**: `archive.VERSION` only goes up, the reader keeps reading the older ones, and
`tests/test_archive_formats.py` holds one frozen archive of each. `Release.archive_version`
says which layout each kept file is in.

**The kept files are the record, and the tables are an index of them.** Each kept archive
says in its own manifest (`release`) which version it is, when and why it was released, and
which version each sample was at; each project version is a small JSON beside them. So
`export_to` is a copy of that folder and `adopt` rebuilds every row from one, which is how a
site rebuilt from its archives gets its whole history back.

A `Release` names its experiment by number and not by a foreign key, and its file is under
that number, so both outlive the experiment.
"""

import hashlib
import io
import json
import os
import shutil
import tempfile
import zipfile
from datetime import datetime

from django.db import transaction
from django.utils import timezone

from mutint_common import store
from mutint_experiment import accessions
from mutint_experiment.models import Experiment, ProjectRelease, Release, live
from mutint_import import archive, import_lock

#: Where the kept archives are, under the store's `components/`.
COMPONENT = "mutint_releases"

#: Manifest keys that say when or by what it was written, or which number a thing has. None of
#: them is the data, and each would make two copies of one experiment look different.
_VOLATILE = ("exported_at", "mutint_version", "release", "project")
_NUMBERS = ("accession", "version")


class ReleaseError(Exception):
    """This cannot be released; the message says why."""


def enabled():
    return accessions.versions_enabled()


def _require_enabled():
    if not enabled():
        raise ReleaseError("This site releases no versions (MUTINT_ACCESSION_VERSIONS is off).")


# --- what a version holds -------------------------------------------------------------------


def _sha(value):
    if not isinstance(value, bytes):
        value = json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(value).hexdigest()


def _without_numbers(entry):
    return {key: value for key, value in entry.items() if key not in _NUMBERS}


def _digests(manifest, texts):
    """`(of the whole, {sample file: of that sample})`.

    A sample's is of its manifest entry and of every file that is its own; the whole's is of
    the manifest and of them all. The reference is in by the digests the manifest gives."""
    of_files = {file: _sha(text.encode("utf-8")) for file, text in texts.items()}
    of_samples = {}
    for entry in manifest["samples"]:
        own = sorted({one["file"] for one in archive.calls_of(entry)} | {entry["file"]})
        of_samples[entry["file"]] = _sha(
            [_without_numbers(entry), [(file, of_files.get(file)) for file in own]])
    whole = {key: value for key, value in manifest.items()
             if key not in _VOLATILE and key not in ("samples", "experiment")}
    whole["experiment"] = _without_numbers(manifest["experiment"])
    return _sha([whole, sorted(of_samples.items())]), of_samples


def digest(experiment):
    """Of what a release of `experiment` would hold now."""
    return _digests(*archive.archive_parts(experiment))[0]


def latest(accession):
    return Release.objects.filter(accession=accession).order_by("-version").first()


def releases_of(accession):
    """An experiment's releases, newest first."""
    return list(Release.objects.filter(accession=accession).order_by("-version")
                .select_related("released_by"))


def project_releases_of(accession):
    return list(ProjectRelease.objects.filter(accession=accession).order_by("-version")
                .select_related("released_by"))


def changed_since(experiment):
    """Whether the data differs from the latest release: True, False, or None when there is
    no release, or nothing to compare (no reference)."""
    last = latest(experiment.accession) if experiment.accession else None
    if last is None:
        return None
    try:
        return digest(experiment) != last.digest
    except archive.ArchiveError:
        return None


def current(experiment):
    """The latest release, when the data is known to be exactly what it holds; else None.

    For serving the kept file in place of building the archive again. Knowing costs what
    `changed_since` costs, most of an export, so the answer is remembered in the `pages`
    cache for as long as nothing on the installation changes (`mutint_common.changes`):
    one comparison per experiment per change, however many times its archive is asked for.
    """
    import time

    from django.core.cache import caches

    from mutint_common import changes

    if not enabled() or not experiment.accession:
        return None
    last = latest(experiment.accession)
    if last is None or not os.path.exists(path_of(last.accession, last.version)):
        return None
    cache = caches[changes.CACHE]
    key = "release-current:%s" % experiment.accession
    known = cache.get(key)
    if (known is None or known["version"] != last.version
            or not changes.unchanged_since(known["at"])):
        known = {"version": last.version, "at": time.time(),
                 "same": changed_since(experiment) is False}
        cache.set(key, known, None)
    return last if known["same"] else None


def current_archive(experiment):
    """The bytes of the latest release's kept archive when the data is still what it
    holds, else None: the file as it was released, with nothing built."""
    release = current(experiment)
    kept = open_release(release) if release else None
    if kept is None:
        return None
    with kept:
        return kept.read()


def refusal(experiment):
    """Why `experiment` cannot be released at all, or None. Says nothing of whether it has
    changed, which costs an export to know."""
    if not enabled():
        return "This site releases no versions."
    if experiment.deleted_at or (experiment.project and experiment.project.deleted_at):
        return "%s is in the trash." % experiment.name
    if not experiment.accession:
        return "%s has no accession number." % experiment.name
    return None


# --- where a version is kept ----------------------------------------------------------------


def path_of(accession, version):
    return os.path.join(store.component_dir(COMPONENT, accession), "%d.zip" % int(version))


def project_path_of(accession, version):
    """Where a project version's own record is kept: what its row says, as JSON."""
    return os.path.join(store.component_dir(COMPONENT, accession), "%d.json" % int(version))


def kept_root():
    """The folder every kept version is under: `<store>/components/mutint_releases`."""
    return os.path.dirname(store.component_dir(COMPONENT, "x"))


def kept_bytes(experiment):
    """What an experiment's kept versions take on disk: the storage kind's measure."""
    from mutint_common.storage_registry import directory_bytes

    if not experiment.accession:
        return 0
    return directory_bytes(store.component_dir(COMPONENT, experiment.accession))


def open_release(release):
    """The kept archive as an open file, or None when it is not on disk."""
    try:
        return open(path_of(release.accession, release.version), "rb")
    except OSError:
        return None


def sample_file(release, sample_accession):
    """`(filename, bytes)` of one sample's own file in a release, or None.

    Its first, where it has one per caller: the others are in the experiment's archive."""
    described = next((one for one in release.samples
                      if one.get("accession") == sample_accession), None)
    if described is None or not described.get("files"):
        return None
    try:
        with zipfile.ZipFile(path_of(release.accession, release.version)) as kept:
            name = next((member for member in kept.namelist()
                         if member.endswith("/" + described["files"][0])), None)
            return (os.path.basename(name), kept.read(name)) if name else None
    except (OSError, zipfile.BadZipFile):
        return None


def sample_releases(sample_accession):
    """`[(release, version)]` for each release in which this sample's version went up, newest
    first: the versions of the sample."""
    found = {}
    for release in (Release.objects.filter(samples__contains=[{"accession": sample_accession}])
                    .order_by("version")):
        described = next(one for one in release.samples
                         if one.get("accession") == sample_accession)
        found.setdefault((release.accession, described["version"]), release)
    return sorted(((release, version) for (_, version), release in found.items()),
                  key=lambda pair: -pair[1])


def project_archive(project_release):
    """One zip of every experiment's kept archive in a project version, as a spooled file."""
    spooled = tempfile.SpooledTemporaryFile(max_size=32 * 1024 * 1024)
    with zipfile.ZipFile(spooled, "w", zipfile.ZIP_STORED) as bundle:
        for one in project_release.experiments:
            kept = path_of(one["accession"], one["version"])
            if os.path.exists(kept):
                bundle.write(kept, "%s.%d/%s.%d.zip" % (
                    project_release.accession, project_release.version,
                    one["accession"], one["version"]))
    spooled.seek(0)
    return spooled


# --- releasing ------------------------------------------------------------------------------


def _write_project_release(project, user, note, written):
    """One more version of `project`, listing its live released experiments."""
    if project is None or not project.accession:
        return None
    project.version += 1
    project.save(update_fields=["version"])
    held = [{"accession": one.accession, "version": one.version, "name": one.name}
            for one in live(Experiment.objects.filter(project=project))
            .exclude(accession__isnull=True).filter(version__gt=0).order_by("accession")]
    made = ProjectRelease.objects.create(
        accession=project.accession, version=project.version, released_by=user,
        note=note or "", name=project.name, experiments=held)
    made.refresh_from_db(fields=["released_at"])      # as the database keeps it
    kept = project_path_of(made.accession, made.version)
    store.ensure_dir(os.path.dirname(kept))
    with open(kept, "w", encoding="utf-8") as out:
        json.dump({"accession": made.accession, "version": made.version, "name": made.name,
                   "note": made.note, "released_at": made.released_at.isoformat(),
                   "released_by": user.username if user else "", "experiments": held},
                  out, indent=2, ensure_ascii=False)
    written.append(kept)
    return made


def _release(experiment, user, note, written):
    """Release `experiment` inside the caller's transaction and lock. `written` collects the
    files made, for the caller to remove if the transaction fails."""
    from mutint_sample.models import Sample

    reason = refusal(experiment)
    if reason:
        raise ReleaseError(reason)
    try:
        manifest, texts = archive.archive_parts(experiment)
    except archive.ArchiveError as error:
        raise ReleaseError(str(error))
    whole, of_samples = _digests(manifest, texts)
    last = latest(experiment.accession)
    if last is not None and last.digest == whole:
        raise ReleaseError("Nothing in %s has changed since version %d."
                           % (experiment.name, last.version))

    before = {one["accession"]: one for one in (last.samples if last else [])}
    samples = {one.accession: one for one in
               Sample.objects.filter(population__experiment=experiment)
               .exclude(accession__isnull=True)}
    described, bumped = [], []
    for entry in manifest["samples"]:
        sample = samples.get(entry.get("accession"))
        if sample is None:
            raise ReleaseError("%s has a sample with no accession number." % experiment.name)
        was = before.get(sample.accession)
        if was is None or was["digest"] != of_samples[entry["file"]] or not sample.version:
            sample.version += 1
            bumped.append(sample)
        entry["version"] = sample.version
        described.append({
            "accession": sample.accession, "version": sample.version, "name": sample.label,
            "files": sorted({one["file"] for one in archive.calls_of(entry)
                             if one["file"] in texts}),
            "digest": of_samples[entry["file"]]})
    Sample.objects.bulk_update(bumped, ["version"], batch_size=1000)

    experiment.version += 1
    experiment.save(update_fields=["version"])
    manifest["experiment"]["version"] = experiment.version
    project = (experiment.project.accession or "") if experiment.project else ""
    # What the row will say, in the file itself: the file is what is kept for good.
    when = timezone.now()
    manifest["release"] = {
        "note": note or "", "released_at": when.isoformat(),
        "released_by": user.username if user else "", "digest": whole, "project": project,
        "samples": described}

    buffer = io.BytesIO()
    archive.write_parts(experiment, manifest, texts, buffer)
    kept = path_of(experiment.accession, experiment.version)
    store.ensure_dir(os.path.dirname(kept))
    with open(kept, "wb") as out:
        out.write(buffer.getvalue())
    written.append(kept)

    made = Release.objects.create(
        accession=experiment.accession, version=experiment.version, released_by=user,
        note=note or "", digest=whole, name=experiment.name, project=project,
        size=len(buffer.getvalue()), archive_version=manifest["version"], samples=described)
    # The time the file says, so that a row rebuilt from the file is the same row.
    Release.objects.filter(pk=made.pk).update(released_at=when)
    made.released_at = when
    return made


def _run(work):
    """Run `work(written)` under the import lock and in one transaction, removing whatever
    files it wrote if it fails."""
    _require_enabled()
    written = []
    try:
        with import_lock.hold():
            with transaction.atomic():
                return work(written)
    except import_lock.ImportInProgress as busy:
        raise ReleaseError(str(busy))
    except Exception:
        for kept in written:
            try:
                os.remove(kept)
            except OSError:
                pass
        raise


def _remeasure(experiments, reason):
    from mutint_common.storage_registry import request_remeasure

    for experiment in experiments:
        request_remeasure(experiment.id, reason)


def release(experiment, user=None, note=""):
    """Release a version of `experiment`, and with it one of its project. Returns the
    `Release`; raises `ReleaseError` where it cannot be, or where nothing changed."""
    accessions.ensure(experiment)

    def work(written):
        made = _release(experiment, user, note, written)
        _write_project_release(experiment.project, user, note, written)
        return made

    made = _run(work)
    _remeasure([experiment], "version released")
    return made


def changed_in(project):
    """`(to release, [(experiment, why not)])` for a project: the live experiments whose data
    no release holds, and the ones that cannot be released."""
    ready, held_back = [], []
    for experiment in live(Experiment.objects.filter(project=project)).order_by("name"):
        reason = refusal(experiment)
        if reason is None:
            try:
                now, last = digest(experiment), latest(experiment.accession)
                if last is not None and last.digest == now:
                    continue
            except archive.ArchiveError as error:
                reason = str(error)
        if reason:
            held_back.append((experiment, reason))
        else:
            ready.append(experiment)
    return ready, held_back


def release_project(project, user=None, note=""):
    """Release every changed experiment of `project` as one version of the project.

    Returns `(project release, [experiment releases], [(experiment, why not)])`. Raises
    `ReleaseError` when no experiment has anything to release."""
    _require_enabled()
    for experiment in live(Experiment.objects.filter(project=project)):
        accessions.ensure(experiment)
    project.refresh_from_db()
    ready, held_back = changed_in(project)
    if not ready:
        raise ReleaseError("Nothing in %s has changed since its last version." % project.name)

    def work(written):
        made = [_release(experiment, user, note, written) for experiment in ready]
        return _write_project_release(project, user, note, written), made

    project_release, made = _run(work)
    _remeasure(ready, "version released")
    return project_release, made, held_back


def note_experiment_withdrawn(experiment, user=None, note=""):
    """A released experiment went to the trash: its project has a version without it."""
    if not enabled() or not experiment.version or experiment.project is None:
        return None
    with transaction.atomic():
        project = experiment.project
        project.refresh_from_db(fields=["version"])
        return _write_project_release(
            project, user, note or "%s withdrawn." % experiment.accession, [])


# --- carrying the history to another database ----------------------------------------------


def export_to(folder):
    """Copy every kept version into `folder`: the whole history, as `adopt` reads it back.
    Returns how many files."""
    root = kept_root()
    if not os.path.isdir(root):
        return 0
    shutil.copytree(root, folder, dirs_exist_ok=True)
    return sum(len(names) for _, _, names in os.walk(folder))


def _when(text):
    try:
        return datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def _kept_manifest(path):
    with zipfile.ZipFile(path) as kept:
        name = next(member for member in kept.namelist()
                    if member.endswith("/" + archive.MANIFEST))
        return json.loads(kept.read(name))


def adopt(folder=None):
    """Make the rows for every kept version that has none, from the files themselves.

    `folder` is one `export_to` wrote; its files are copied into the store first. None reads
    the store's own, for a database rebuilt beside a store that was kept. The versions of the
    live projects, experiments and samples are raised to the newest adopted, never lowered.
    Returns `{"experiment": n, "project": n, "skipped": [why, ...]}`."""
    from django.contrib.auth.models import User
    from mutint_experiment.models import Project
    from mutint_sample.models import Sample

    _require_enabled()
    root = kept_root()
    if folder is not None and os.path.abspath(folder) != os.path.abspath(root):
        if not os.path.isdir(folder):
            raise ReleaseError("%s is not a folder." % folder)
        shutil.copytree(folder, root, dirs_exist_ok=True)
    made, skipped = {accessions.EXPERIMENT: 0, accessions.PROJECT: 0}, []
    users = {}

    def who(username):
        if username not in users:
            users[username] = User.objects.filter(username=username).first() if username else None
        return users[username]

    for number in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        parsed = accessions.parse(number)
        for name in sorted(os.listdir(os.path.join(root, number))) if parsed else []:
            stem, _, extension = name.partition(".")
            path = os.path.join(root, number, name)
            wanted = {"zip": accessions.EXPERIMENT, "json": accessions.PROJECT}.get(extension)
            if not stem.isdigit() or wanted != parsed[0]:
                skipped.append("%s/%s is not a kept version." % (number, name))
                continue
            version = int(stem)
            model = Release if wanted == accessions.EXPERIMENT else ProjectRelease
            if model.objects.filter(accession=number, version=version).exists():
                continue
            try:
                if wanted == accessions.EXPERIMENT:
                    manifest = _kept_manifest(path)
                    said = manifest.get("release") or {}
                    row = Release.objects.create(
                        accession=number, version=version, note=said.get("note", ""),
                        released_by=who(said.get("released_by")),
                        digest=said.get("digest", ""), name=manifest["experiment"]["name"],
                        project=said.get("project", ""), size=os.path.getsize(path),
                        archive_version=manifest["version"], samples=said.get("samples") or [])
                    when = _when(said.get("released_at")) or _when(manifest.get("exported_at"))
                else:
                    with open(path, encoding="utf-8") as kept:
                        said = json.load(kept)
                    row = ProjectRelease.objects.create(
                        accession=number, version=version, note=said.get("note", ""),
                        released_by=who(said.get("released_by")), name=said.get("name", ""),
                        experiments=said.get("experiments") or [])
                    when = _when(said.get("released_at"))
            except Exception as error:    # one unreadable file must not stop the rest
                skipped.append("%s/%s could not be read: %s" % (number, name, error))
                continue
            if when is not None:
                model.objects.filter(pk=row.pk).update(released_at=when)
            made[wanted] += 1

    # The numbers a page shows: never below the newest version there is a record of.
    for model, rows in ((Experiment, Release), (Project, ProjectRelease)):
        newest = {}
        for number, version in rows.objects.values_list("accession", "version"):
            newest[number] = max(version, newest.get(number, 0))
        for obj in model.objects.filter(accession__in=newest):
            if obj.version < newest[obj.accession]:
                model.objects.filter(pk=obj.pk).update(version=newest[obj.accession])
    newest = {}
    for described in Release.objects.values_list("samples", flat=True):
        for one in described:
            newest[one["accession"]] = max(one["version"], newest.get(one["accession"], 0))
    behind = [sample for sample in Sample.objects.filter(accession__in=newest)
              if sample.version < newest[sample.accession]]
    for sample in behind:
        sample.version = newest[sample.accession]
    Sample.objects.bulk_update(behind, ["version"], batch_size=1000)
    return {"experiment": made[accessions.EXPERIMENT], "project": made[accessions.PROJECT],
            "skipped": skipped}
