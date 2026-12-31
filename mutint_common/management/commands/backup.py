"""`./mutint backup`: dump the database, and send it and the file store to the backup
remote. See `mutint_common/backup.py` for what is sent, what is kept and why."""

from django.core.management.base import BaseCommand, CommandError

from mutint_common import backup, hosted


def project_root():
    root = hosted.project_root()
    if not root:
        raise CommandError('Run this through the entry script, which knows which '
                           'installation this is.')
    return root


class Command(BaseCommand):
    help = 'Dump the database and send it, with the file store, to the backup remote'

    def add_arguments(self, parser):
        parser.add_argument('--local', action='store_true',
                            help='Dump into data/backups and send nothing.')
        parser.add_argument('-n', '--dry-run', action='store_true',
                            help='Say what would be done without doing it.')
        parser.add_argument('--list', action='store_true',
                            help='List the backups that could be restored.')

    def handle(self, *args, **options):
        root = project_root()
        if options['list']:
            try:
                found = backup.available(root, backup.configured()['remote'])
            except backup.BackupError as error:
                raise CommandError(str(error))
            for name, where in found:
                self.stdout.write('%s  (%s)' % (name, where))
            if not found:
                self.stdout.write('No backups.')
            return
        try:
            result = backup.run(root, send_it=not options['local'], dry_run=options['dry_run'])
        except backup.BackupError as error:
            raise CommandError(str(error))
        for sentence in result['done']:
            self.stdout.write(sentence)
