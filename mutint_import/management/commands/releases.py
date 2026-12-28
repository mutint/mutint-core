"""``./mutint releases``: the released versions of what this site numbers."""

import csv

from django.core.management.base import BaseCommand, CommandError

from mutint_experiment import accessions
from mutint_experiment.models import Experiment, Project, ProjectRelease, Release, live
from mutint_import import releases


class Command(BaseCommand):
    help = ("List the released versions of this site's projects and experiments, or release "
            "one. A released version is a kept copy and cannot be changed.")

    def add_arguments(self, parser):
        what = parser.add_mutually_exclusive_group(required=True)
        what.add_argument("--list", action="store_true", help="Print every version as CSV.")
        what.add_argument("--release", metavar="EXPERIMENT",
                          help="Release a version of one experiment, by id or number.")
        what.add_argument("--project", metavar="PROJECT",
                          help="Release every changed experiment of one project, by id or "
                               "number, as one version of the project.")
        what.add_argument("--all", action="store_true",
                          help="Do that for every project: the first release of a site that "
                               "has just turned versions on.")
        what.add_argument("--export", metavar="FOLDER",
                          help="Copy every kept version into a folder: the whole history, "
                               "for a site being rebuilt.")
        what.add_argument("--import", metavar="FOLDER", dest="adopt", nargs="?", const="",
                          help="Bring kept versions back from such a folder, or with no "
                               "folder from this site's own store. Import the experiments "
                               "first, with --restore-accessions.")
        parser.add_argument("--note", default="", help="What changed, and why.")
        parser.add_argument("--dry-run", action="store_true",
                            help="Say what would be released and change nothing.")

    def handle(self, *args, **options):
        if options["list"]:
            return self._list()
        if not releases.enabled():
            raise CommandError("This site releases no versions (MUTINT_ACCESSION_VERSIONS is "
                               "off, or MUTINT_ACCESSIONS is empty).")
        if options["export"]:
            self.stdout.write("Copied %d files to %s." % (
                releases.export_to(options["export"]), options["export"]))
            return
        if options["adopt"] is not None:
            try:
                found = releases.adopt(options["adopt"] or None)
            except releases.ReleaseError as error:
                raise CommandError(str(error))
            for why in found["skipped"]:
                self.stdout.write("  " + why)
            self.stdout.write("Brought back %d experiment versions and %d project versions." % (
                found["experiment"], found["project"]))
            return
        note, dry_run = options["note"], options["dry_run"]
        if options["release"]:
            return self._experiment(self._find(Experiment, options["release"]), note, dry_run)
        projects = ([self._find(Project, options["project"])] if options["project"]
                    else list(live(Project.objects.all()).order_by("pk")))
        released = sum(self._project(project, note, dry_run) for project in projects)
        self.stdout.write("%s %d experiment%s in %d project%s." % (
            "Would release" if dry_run else "Released", released, "" if released == 1 else "s",
            len(projects), "" if len(projects) == 1 else "s"))

    def _find(self, model, named):
        found = model.objects.filter(
            **({"pk": int(named)} if named.isdigit() else {"accession": named.upper()})).first()
        if found is None:
            raise CommandError("No %s %s." % (model._meta.verbose_name, named))
        return found

    def _list(self):
        writer = csv.writer(self.stdout)
        writer.writerow(["number", "version", "released_at", "name", "holds", "bytes", "archive_format",
                         "note"])
        for one in ProjectRelease.objects.all():
            writer.writerow([one.accession, one.version, one.released_at.isoformat(), one.name,
                             " ".join("%s.%d" % (held["accession"], held["version"])
                                      for held in one.experiments), "", "", one.note])
        for one in Release.objects.all():
            writer.writerow([one.accession, one.version, one.released_at.isoformat(), one.name,
                             "%d samples" % len(one.samples), one.size, one.archive_version,
                             one.note])

    def _experiment(self, experiment, note, dry_run):
        if dry_run:
            reason = releases.refusal(experiment)
            if reason is None and releases.changed_since(experiment) is False:
                reason = "Nothing in %s has changed since version %d." % (
                    experiment.name, experiment.version)
            if reason:
                raise CommandError(reason)
            self.stdout.write("Would release version %d of %s." % (
                experiment.version + 1, experiment.name))
            return
        try:
            made = releases.release(experiment, None, note)
        except releases.ReleaseError as error:
            raise CommandError(str(error))
        self.stdout.write("Released %s (%s)." % (made, experiment.name))

    def _project(self, project, note, dry_run):
        """Release one project's changed experiments; returns how many."""
        if dry_run:
            # Numbers are given by a real release, so one with none yet is ready too.
            ready, held_back = [], []
            for experiment in live(Experiment.objects.filter(project=project)).order_by("name"):
                if not experiment.accession and accessions.enabled():
                    ready.append(experiment)
            more, held_back = releases.changed_in(project)
            ready += more
            held_back = [(one, why) for one, why in held_back if one not in ready]
        else:
            try:
                _, made, held_back = releases.release_project(project, None, note)
            except releases.ReleaseError:
                made, held_back = [], releases.changed_in(project)[1]
            ready = made
        for experiment, why in held_back:
            self.stdout.write("  not %s: %s" % (experiment.name, why))
        if ready:
            self.stdout.write("%s: %d experiment%s." % (
                project.name, len(ready), "" if len(ready) == 1 else "s"))
        return len(ready)
