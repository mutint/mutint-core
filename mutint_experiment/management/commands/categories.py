"""``./mutint categories``: every experiment's study categories as a spreadsheet, and back."""

import csv

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from mutint_experiment import accessions, categories
from mutint_experiment.models import Experiment, StudyCategory, live

COLUMNS = ["accession", "experiment_id", "project", "experiment", "categories"]


class Command(BaseCommand):
    help = "List the study categories, or export and apply every experiment's as a CSV."

    def add_arguments(self, parser):
        what = parser.add_mutually_exclusive_group(required=True)
        what.add_argument("--list", action="store_true", help="The categories and how many "
                                                              "experiments have each.")
        what.add_argument("--export", action="store_true",
                          help="Print a CSV of every experiment and its categories.")
        what.add_argument("--apply", metavar="CSV",
                          help="Give each experiment named in the CSV exactly the categories in "
                               "its row, separated by semicolons. An experiment is named by "
                               "accession or experiment_id; other columns are ignored.")
        parser.add_argument("--dry-run", action="store_true",
                            help="With --apply, say what would change and change nothing.")

    def handle(self, *args, **options):
        experiments = live(Experiment.objects.all())
        if options["list"]:
            used = {category.pk: category.n for category in categories.counts(experiments)}
            for category in StudyCategory.objects.order_by("name"):
                self.stdout.write("%4d  %s (%s)%s" % (
                    used.get(category.pk, 0), category.name, category.key,
                    "  " + category.field if category.field else ""))
        elif options["export"]:
            writer = csv.writer(self.stdout, lineterminator="\n")
            writer.writerow(COLUMNS)
            for one in (experiments.select_related("project").prefetch_related("categories")
                        .order_by("project__name", "name", "pk")):
                writer.writerow([accessions.shown(one), one.pk,
                                 one.project.name if one.project else "", one.name,
                                 "; ".join(category.name for category in one.categories.all())])
        else:
            self._apply(experiments, options["apply"], options["dry_run"])

    def _apply(self, experiments, path, dry_run):
        try:
            with open(path, encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
        except (OSError, UnicodeDecodeError, csv.Error) as error:
            raise CommandError("Could not read %s: %s" % (path, error))
        if not rows or "categories" not in rows[0]:
            raise CommandError("%s has no rows, or no categories column." % path)

        by_pk = {one.pk: one for one in experiments.prefetch_related("categories")}
        by_accession = {one.accession: one for one in by_pk.values() if one.accession}
        problems, changes, seen = [], [], set()
        for line, row in enumerate(rows, start=2):
            accession = (row.get("accession") or "").strip()
            pk = (row.get("experiment_id") or "").strip()
            named = [found for given, found in (
                (accession, by_accession.get(accession)),
                (pk, by_pk.get(int(pk)) if pk.isdigit() else None)) if given]
            if not named or None in named or len({one.pk for one in named}) > 1:
                problems.append("line %d: no one experiment is %s" % (
                    line, " and ".join(word for word in (accession, pk) if word) or "named"))
                continue
            if named[0].pk in seen:
                problems.append("line %d: %s is in the file twice" % (line, named[0].name))
                continue
            seen.add(named[0].pk)
            wanted, unknown = categories.matching(
                [word for word in (row["categories"] or "").split(";") if word.strip()])
            if unknown:
                problems.append("line %d: no study category %s" % (
                    line, ", ".join(word.strip() for word in unknown)))
            elif {c.pk for c in wanted} != {c.pk for c in named[0].categories.all()}:
                changes.append((named[0], wanted))
        if problems:
            raise CommandError("Nothing was changed.\n" + "\n".join(problems))
        if not dry_run:
            with transaction.atomic():
                for experiment, wanted in changes:
                    experiment.categories.set(wanted)
        self.stdout.write("%s %d of %d experiments." % (
            "Would change" if dry_run else "Changed", len(changes), len(rows)))
