"""``./mutint delete_calls`` -- the Callers page's Delete, from the shell."""

from django.core.management import BaseCommand, CommandError

from mutint_experiment.models import Experiment
from mutint_import import import_lock
from mutint_sample import call_sets, callers


class Command(BaseCommand):

    help = ("Delete one caller's calls from an experiment, and the mutations nobody else "
            "called. Reads, coverage and reports stay, and so do mutations added by hand.")

    def add_arguments(self, parser):
        parser.add_argument('--experiment-id', type=int, required=True)
        which = parser.add_mutually_exclusive_group(required=True)
        which.add_argument('--caller', type=str,
                           help='Every call set of this caller, e.g. gatk.')
        which.add_argument('--call-set', type=str,
                           help='The call set of this name, e.g. breseq-0.40.0.')
        parser.add_argument('--sample', type=str, action='append', default=None,
                            help='Only this sample, by source name, label or id. Repeatable.')
        parser.add_argument('--dry-run', action='store_true',
                            help='Say what would be deleted and delete nothing.')

    def handle(self, *args, **options):
        from mutint_common.rebuild_registry import run_rebuilds
        from mutint_sample.util import get_ordered_sample_queryset

        experiment = Experiment.objects.filter(pk=options['experiment_id']).first()
        if experiment is None:
            raise CommandError("There is no experiment %d." % options['experiment_id'])
        if experiment.is_locked:
            raise CommandError(experiment.lock_message())

        sample_ids = None
        if options['sample']:
            sample_ids = []
            samples = list(get_ordered_sample_queryset(experiment.pk, include_ancestor=True))
            for wanted in options['sample']:
                found = [sample.pk for sample in samples
                         if wanted in (sample.source_name, sample.label, str(sample.pk))]
                if len(found) != 1:
                    raise CommandError("%d samples are called %r." % (len(found), wanted))
                sample_ids += found

        chosen = list(call_sets.select(experiment, caller=options['caller'],
                                       name=options['call_set'], sample_ids=sample_ids))
        if not chosen:
            held = sorted(set(call_sets.select(experiment).values_list("name", flat=True)))
            raise CommandError("Nothing matches. This experiment has: %s."
                               % (", ".join(held) or "no results"))
        if options['dry_run']:
            counts = call_sets.deletion_counts(experiment, chosen)
        else:
            try:
                with import_lock.hold(holder="deleting calls"):
                    counts = call_sets.delete(experiment, chosen)
            except import_lock.ImportInProgress as error:
                raise CommandError(str(error))
            run_rebuilds(experiment.pk)
        self.stdout.write(
            "%s %d call(s) by %s in %d sample(s), and %d mutation(s) nobody else called. "
            "%d of the calls had been edited by hand." % (
                "Would delete" if options['dry_run'] else "Deleted", counts["calls"],
                ", ".join(sorted({callers.label(one.caller) for one in chosen})),
                counts["samples"], counts["mutations"], counts["edited"]))
