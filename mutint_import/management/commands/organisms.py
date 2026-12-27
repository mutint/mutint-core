"""List each experiment's organism, and fill in the ones nobody has named.

    ./mutint organisms          # what each experiment has
    ./mutint organisms --fill   # name the blanks from the stored data, and ask NCBI for missing
                                # tax IDs and ranks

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
                            help="Name the blanks from stored data and look up missing tax IDs and ranks")

    def handle(self, *args, **options):
        unnamed = 0
        for experiment in live(Experiment.objects.select_related("project")).order_by(
                "project__name", "name"):
            if options["fill"]:
                self._fill(experiment)
            unnamed += not experiment.organism
            self.stdout.write("%s / %s: %s%s" % (
                experiment.project, experiment.name, experiment.organism or "not specified",
                " (taxon %s)" % " ".join(filter(None, (str(experiment.tax_id), experiment.tax_rank)))
                if experiment.tax_id else ""))
        if unnamed:
            self.stdout.write("%d not specified. Name them on their Edit pages." % unnamed)

    def _fill(self, experiment):
        if experiment.organism and experiment.tax_id and organism.has_hierarchy(
                experiment.lineage):
            return
        name, tax_id = organism.find(experiment)
        if not experiment.organism:
            experiment.organism = name
        if not experiment.organism:
            return
        # The stored ID is of the stored name, so it says nothing about another one.
        if tax_id and experiment.organism == name:
            experiment.tax_id = tax_id
        experiment.save(update_fields=["organism", "tax_id"])
        try:
            organism.store_lineage(experiment)
        except ncbi_fetch.FetchError as error:
            self.stderr.write(str(error))
        time.sleep(ncbi_fetch.POLITE_DELAY_SECONDS)
