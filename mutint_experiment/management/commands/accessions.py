"""``./mutint accessions``: the ledger of permanent numbers, and numbering what has none."""

import csv

from django.core.management.base import BaseCommand, CommandError

from mutint_experiment import accessions
from mutint_experiment.models import IssuedAccession


class Command(BaseCommand):
    help = ("List the accession numbers this site has issued, or number the projects, "
            "experiments and samples that have none.")

    def add_arguments(self, parser):
        what = parser.add_mutually_exclusive_group(required=True)
        what.add_argument("--list", action="store_true", help="Print every number as CSV.")
        what.add_argument("--assign", action="store_true",
                          help="Number everything that has none, oldest first. If numbers are "
                               "to be claimed or reserved for something, do that before this.")
        parser.add_argument("--dry-run", action="store_true",
                            help="With --assign, say how many and change nothing.")

    def handle(self, *args, **options):
        if options["list"]:
            writer = csv.writer(self.stdout, lineterminator="\n")
            writer.writerow(["accession", "kind", "state", "issued_at", "note"])
            for row in IssuedAccession.objects.order_by("kind", "number").iterator():
                writer.writerow([row.accession, row.kind, row.state,
                                 row.issued_at.isoformat(timespec="seconds"), row.note])
            return
        if not accessions.enabled():
            raise CommandError("This site issues no accession numbers (MUTINT_ACCESSIONS is empty).")
        dry_run = options["dry_run"]
        counts = ({kind: len(pks) for kind, pks in accessions.unnumbered().items()} if dry_run
                  else accessions.assign_all())
        self.stdout.write("%s %s." % ("Would number" if dry_run else "Numbered", ", ".join(
            "%d %s%s" % (count, kind, "" if count == 1 else "s") for kind, count in counts.items())))
