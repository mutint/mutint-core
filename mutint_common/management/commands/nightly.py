"""`./mutint nightly`: everything a server should do once a day, as one command for one
timer -- the suite has no scheduler of its own. Each step is tried whatever the others did,
and the command fails if any did, so the timer's own status says whether last night worked.

- expired sessions are deleted (`clearsessions`); nothing else ever removes one
- failed sign-ins more than a day old are forgotten, and request counts whose window is over
- abandoned uploads and queue rows no worker claimed are reaped
- the database is dumped, and sent with the file store to the backup remote
"""

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError


STEPS = (
    ('Expired sessions', ('clearsessions',)),
    ('Old failed sign-ins', ('unlock', '--prune')),
    ('Finished request counts', ('security', '--prune-counts')),
    ('Old traffic logs', ('traffic', '--prune')),
    ('Abandoned uploads', ('reap_uploads',)),
    ('Unclaimed queue rows', ('reap_jobs',)),
    ('Backup', ('backup',)),
)


class Command(BaseCommand):
    help = 'The daily housekeeping of a server: sessions, reaping, and the backup'

    def handle(self, *args, **options):
        failed = []
        for label, argv in STEPS:
            try:
                call_command(*argv, stdout=self.stdout, stderr=self.stderr)
                self.stdout.write('%s: done.' % label)
            except (CommandError, Exception) as error:  # noqa: BLE001 -- each step alone
                failed.append(label)
                self.stderr.write('%s: FAILED: %s' % (label, error))
        if failed:
            raise CommandError('Failed: %s.' % ', '.join(failed))
