"""List each experiment's publications, and look up the ones with no details.

    ./mutint publications          # what each experiment cites
    ./mutint publications --fill   # ask doi.org about the DOIs whose details are missing
"""

import time

from django.core.management.base import BaseCommand

from mutint_bibliome import citation
from mutint_bibliome.publication import publications_for
from mutint_experiment.models import Experiment, live


class Command(BaseCommand):
    help = "List each experiment's publications; --fill looks up missing details at doi.org."

    def add_arguments(self, parser):
        parser.add_argument("--fill", action="store_true",
                            help="Look up the DOIs whose details are missing")

    def handle(self, *args, **options):
        for experiment in live(Experiment.objects.select_related("project")).order_by(
                "project__name", "name"):
            if options["fill"]:
                for publication in citation.missing(experiment):
                    try:
                        citation.fill(publication)
                    except citation.LookupFailed as error:
                        self.stderr.write(str(error))
                    time.sleep(1)
            for publication in publications_for(experiment):
                self.stdout.write("%s / %s: %s  %s" % (
                    experiment.project, experiment.name, publication.short, publication.url))
