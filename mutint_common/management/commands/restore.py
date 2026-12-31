"""`./mutint restore`: replace this installation's database and file store with a backup's.

Destructive, so it is spelled out and asked for twice: `--yes`, and it refuses while
anything else is connected to the database -- a running site or worker would be serving
rows that are about to be dropped. Stop the site first."""

from django.core.management.base import BaseCommand, CommandError
from django.db import connections

from mutint_common import backup
from mutint_common.management.commands.backup import project_root


class Command(BaseCommand):
    help = "Replace this installation's database and file store with a backup's"
    # The database this would check is the one about to be replaced, and on a fresh
    # machine it is empty: system checks that read it have nothing true to say.
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument('name', nargs='?',
                            help='The dump to restore, as `backup --list` names it '
                                 '(default: the newest).')
        parser.add_argument('--yes', action='store_true',
                            help='Required: everything in the database is replaced.')
        parser.add_argument('--no-store', action='store_true',
                            help='Restore the database and leave the file store alone.')

    def handle(self, *args, **options):
        root = project_root()
        remote = backup.configured()['remote']
        try:
            name = options['name']
            if not name:
                found = backup.available(root, remote)
                if not found:
                    raise CommandError('There is no backup to restore.')
                name = found[0][0]
            if not backup.dump_time(name):
                raise CommandError('%s is not a backup this command made.' % name)
            if not options['yes']:
                raise CommandError(
                    'This replaces the whole database with %s%s. Run it again with --yes.'
                    % (name, '' if options['no_store'] else ' and copies the file store '
                                                              'over what is here'))
            connections.close_all()
            others = backup.other_connections(root)
            if others:
                raise CommandError(
                    'The database is in use (%d other connection%s): stop the site and its '
                    'workers first.' % (others, '' if others == 1 else 's'))
            done = backup.restore(root, name, remote=remote,
                                  with_store=not options['no_store'])
        except backup.BackupError as error:
            raise CommandError(str(error))
        for sentence in done:
            self.stdout.write(sentence)
        self.stdout.write('Start the site again: starting it migrates the restored database '
                          'to this version.')
