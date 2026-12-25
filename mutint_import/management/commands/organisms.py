"""List each experiment's organism, and fill in the ones nobody has named.

    ./mutint organisms          # what each experiment has
    ./mutint organisms --fill   # name the blanks from the stored data, and ask NCBI for ranks

`--fill` never replaces a name that is there. Where the stored data gives none, type one on the
experiment's Edit page.
"""

import time

from django.core.management.base import BaseCommand

from mutint_experiment.models import Experiment, live
from mutint_import import ncbi_fetch, organism


class Command(BaseCommand):
    help = "List each experiment's organism; --fill names the blanks."

    def add_arguments(self, parser):
        parser.add_argument("--fill", action="store_true",
                            help="Name the blanks from stored data and look up missing ranks")

    def handle(self, *args, **options):
        unnamed = 0
        for experiment in live(Experiment.objects.select_related("project")).order_by(
                "project__name", "name"):
            if options["fill"]:
                self._fill(experiment)
            unnamed += not experiment.organism
            ranks = organism.ranks_of(experiment.organism, experiment.lineage)
            self.stdout.write("%s / %s: %s%s" % (
                experiment.project, experiment.name, experiment.organism or "not specified",
                " (%s)" % ranks["phylum"] if ranks["phylum"] else ""))
        if unnamed:
            self.stdout.write("%d not specified. Name them on their Edit pages." % unnamed)

    def _fill(self, experiment):
        if not experiment.organism:
            experiment.organism = organism.find(experiment)
            if not experiment.organism:
                return
            experiment.save(update_fields=["organism"])
        if experiment.lineage:
            return
        try:
            organism.store_lineage(experiment)
        except ncbi_fetch.FetchError as error:
            self.stderr.write(str(error))
        time.sleep(ncbi_fetch.POLITE_DELAY_SECONDS)
