"""`./mutint traffic`: who has been asking for what. See `mutint_common/traffic.py`."""

from django.core.management.base import BaseCommand

from mutint_common import content_policy, traffic


class Command(BaseCommand):
    help = "Summarise the traffic log's last hours, or delete its old files"
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument('--hours', type=int, default=24,
                            help='How far back to look (default 24)')
        parser.add_argument('--top', type=int, default=20,
                            help='How many addresses and programs to list (default 20)')
        parser.add_argument('--prune', action='store_true',
                            help='Delete log files older than the days kept (nightly does) '
                                 'and report nothing else')

    def handle(self, *args, **options):
        if options['prune']:
            removed = traffic.prune(prefixes=(traffic.PREFIX, content_policy.PREFIX))
            self.stdout.write('Removed %d old log files.' % removed)
            return
        found = traffic.summary(hours=options['hours'], top=options['top'])
        if traffic.config() is None:
            self.stdout.write('The traffic log is off (the `traffic_log` guard); this is what '
                              'was written while it was on.')
        self.stdout.write(
            'Last %d hours: %d requests from %d addresses; %d refused, %d answered from kept '
            'pages, %d server errors.' % (
                found['hours'], found['total'], found['distinct_addresses'],
                found['refused'], found['hits'], found['errors']))
        if not found['total']:
            return
        self.stdout.write('By kind: ' + ', '.join('%s %d' % item for item in found['costs']))
        self.stdout.write('By status: ' + ', '.join('%d %d' % item for item in found['statuses']))
        for title, rows in (('Busiest addresses', found['addresses']),
                            ('Busiest programs', found['agents'])):
            self.stdout.write('')
            self.stdout.write('%s (requests, refused, costly, seconds of work):' % title)
            for row in rows:
                self.stdout.write('  %7d %6d %6d %8.1f  %s' % (
                    row['requests'], row['refused'], row['costly'], row['seconds'],
                    row['name'][:100]))
