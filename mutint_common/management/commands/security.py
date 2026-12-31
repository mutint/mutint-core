"""`./mutint security`: how this installation is protected. See
`mutint_common/security_audit.py`; exits non-zero when something must be fixed."""

from django.core.management.base import BaseCommand, CommandError

from mutint_common import security_audit

MARKS = {security_audit.OK: 'ok  ', security_audit.NOTE: 'note',
         security_audit.WARN: 'WARN', security_audit.FAIL: 'FAIL'}


class Command(BaseCommand):
    help = 'Report how this installation is protected, and what is not'
    # It reports the problems the hosted checks would refuse over; refusing to run would
    # leave nothing to read them in.
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument('--prune-counts', action='store_true',
                            help="Delete the request limits' counters whose window is over "
                                 '(nightly does) and report nothing else')

    def handle(self, *args, **options):
        if options['prune_counts']:
            from mutint_common import throttle
            self.stdout.write('Removed %d finished request counts.' % throttle.prune())
            return
        found = security_audit.findings()
        for level, title, detail in found:
            self.stdout.write('[%s] %s: %s' % (MARKS[level], title, detail))
        if security_audit.worst(found) == security_audit.FAIL:
            raise CommandError('This installation must not be served to other people as it is.')
