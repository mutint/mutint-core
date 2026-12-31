"""`./mutint two_factor`: who has a second factor, and removing one that was lost.

    ./mutint two_factor                  # every account, and whether it is set up
    ./mutint two_factor --reset alice    # remove alice's; she sets it up again at sign-in

The reset is the way back in for somebody with no phone and no recovery codes, and for a
site's only administrator it is the only one. See mutint_common/two_factor.py.
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from mutint_common import two_factor


class Command(BaseCommand):
    help = "List accounts' two-factor sign-in, or reset one"

    def add_arguments(self, parser):
        parser.add_argument('--reset', metavar='USERNAME', action='append', default=[])

    def handle(self, *args, **options):
        User = get_user_model()
        for name in options['reset']:
            user = User.objects.filter(username=name).first()
            if user is None:
                raise CommandError('There is no account named %s.' % name)
            had = two_factor.reset(user)
            self.stdout.write('%s: %s' % (name, 'two-factor sign-in removed.' if had
                                          else 'had none set up.'))
        if options['reset']:
            return
        chosen = two_factor.config()
        if chosen is None:
            self.stdout.write('The two_factor guard is off: nobody is asked for a code.')
        else:
            self.stdout.write('Required for: %s.' % chosen.get('require'))
        for user in User.objects.filter(is_active=True).order_by('username'):
            state = 'on' if two_factor.enrolled(user) else (
                'required, not set up' if two_factor.required_for(user, chosen) else 'off')
            self.stdout.write('  %-24s %s' % (user.get_username(), state))
