"""`./mutint unlock`: who is locked out of signing in, and letting them back in.

    ./mutint unlock                 # list what is locked now
    ./mutint unlock alice           # forget alice's failed sign-ins
    ./mutint unlock --address 203.0.113.9
    ./mutint unlock --all
    ./mutint unlock --prune         # forget failures more than a day old (nightly does)

For the administrator who is the one locked out: the Security page needs a sign-in, and
this needs only the server. See mutint_common/lockout.py.
"""

from django.core.management.base import BaseCommand

from mutint_common import lockout


class Command(BaseCommand):
    help = 'List sign-in locks, or lift one'

    def add_arguments(self, parser):
        parser.add_argument('usernames', nargs='*')
        parser.add_argument('--address', action='append', default=[])
        parser.add_argument('--all', action='store_true')
        parser.add_argument('--prune', action='store_true')

    def handle(self, *args, **options):
        from mutint_common.models import SignInFailure
        if options['prune']:
            self.stdout.write('Forgot %d old failed sign-ins.' % lockout.prune())
            return
        if options['all']:
            self.stdout.write('Forgot %d failed sign-ins.' % SignInFailure.objects.all().delete()[0])
            return
        if not options['usernames'] and not options['address']:
            if lockout.config() is None:
                self.stdout.write('Sign-in attempts are not limited here: the login_lockout '
                                  'guard is off.')
                return
            found = lockout.locked()
            if not found:
                self.stdout.write('Nothing is locked.')
            for row in found:
                self.stdout.write('%s %s, until %s' % (
                    row['kind'], row['name'], row['until'].isoformat(timespec='minutes')))
            return
        for name in options['usernames']:
            self.stdout.write('%s: forgot %d failed sign-ins.' % (name, lockout.unlock(username=name)))
        for address in options['address']:
            self.stdout.write('%s: forgot %d failed sign-ins.' % (
                address, lockout.unlock(address=address)))
