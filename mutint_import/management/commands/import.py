"""``./mutint import`` -- the shell's half of the Import data page.

The module is named for a keyword, which Python's `import` statement cannot spell. Django
loads commands through `importlib.import_module` on a string, so this is fine; nothing may
`from mutint_import.management.commands import import` it, and nothing needs to.
"""

from django.core.management import BaseCommand, CommandError

from mutint_experiment import accessions
from mutint_import.experiments import import_paths, require_paths, resolve_experiment
from mutint_import.metadata import MetadataError
from mutint_sample.call_sets import CallSetError


class Command(BaseCommand):

    help = ("Import breseq folders, .gd files and reference genomes into an experiment, "
            "the same way the Import data page does.")

    def add_arguments(self, parser):
        parser.add_argument('path(s)', nargs='+', type=str,
                            help='Path(s) to import: folders, .gd and VCF files, reference '
                                 'files, or an experiment archive. A folder is walked the '
                                 'way a dropped one is; files named directly are imported '
                                 'together, as one drop.')
        parser.add_argument('--experiment-id', type=int,
                            help='Primary key of an existing experiment to add to. This is '
                                 'what the Import data page uses, and two experiments may share a '
                                 'name -- prefer it when the experiment exists.')
        parser.add_argument('--project', type=str,
                            help='Project name, created if it does not exist.')
        parser.add_argument('--experiment', type=str,
                            help='Experiment name within that project, created if it does '
                                 'not exist.')
        parser.add_argument('--owner', type=str,
                            help='Username or full name of the user who owns a newly '
                                 'created project. Required with --project; defaults to '
                                 'the project owner with --experiment-id.')
        parser.add_argument('--public', action='store_true',
                            help='Make a newly created project public.')
        parser.add_argument('--caller', type=str,
                            help='The program that made these calls (gatk, cnvnator, ...), '
                                 'for files whose headers do not say. By default a .gd is '
                                 'breseq\'s and a VCF that names no caller is "vcf".')
        parser.add_argument('--call-set', type=str,
                            help='Keep these results under this name beside the ones the '
                                 'sample has from the same caller, e.g. breseq-0.40.0. '
                                 'Without it they replace them.')
        parser.add_argument('--primary', action='store_true',
                            help='Count these results instead of the caller\'s others.')
        parser.add_argument('--keep-edits', action='store_true',
                            help='Make hand edits again on the new results instead of '
                                 'losing them with the old.')

        parser.add_argument('--restore-accessions', action='store_true',
                            help='Give an experiment archive\'s experiment and samples the '
                                 'accession numbers they had where it was written, instead of '
                                 'new ones. Refused where any of them is taken.')

    def handle(self, *args, **options):
        if options.get('restore_accessions') and not accessions.enabled():
            raise CommandError('This site issues no accession numbers.')
        try:
            # Before the experiment is resolved, which may create it.
            require_paths(options['path(s)'])
            experiment, user = resolve_experiment(
                experiment_id=options.get('experiment_id'),
                project_name=options.get('project'),
                experiment_name=options.get('experiment'),
                owner=options.get('owner'),
                is_public=options.get('public', False))
        except ValueError as error:
            raise CommandError(str(error))

        try:
            import_paths(options['path(s)'], experiment, user, options={
                name: options.get(name)
                for name in ('caller', 'call_set', 'primary', 'keep_edits',
                             'restore_accessions')})
        except (MetadataError, CallSetError) as error:
            raise CommandError(str(error))
