"""What protects this installation, as a list a person can read.

`./mutint security` prints it and the Security page (`/security/`, superusers) shows it.
Each finding is `(level, title, detail)`: `ok`, `note` (worth knowing, nothing to do),
`warn` (do something) or `fail` (do not serve other people like this). On an installation
that is not hosted the same list reads as what `serve` would change, which is the answer to
"is it safe to put this on the network" before anybody does.

It reports and changes nothing. What refuses to start is `hosted.check_hosted`; this is the
longer list, including things that are a judgement rather than an error.
"""

import os

from django.conf import settings

from mutint_common import backup, hosted

OK, NOTE, WARN, FAIL = 'ok', 'note', 'warn', 'fail'

#: Django's own deployment checks this list already covers in its own words, or that do not
#: apply: W008/W004/W012/W016 are the HTTPS group reported together below, W009/W018/W020
#: are the three `hosted.problems` names.
_COVERED = {'security.W004', 'security.W008', 'security.W009', 'security.W012',
            'security.W016', 'security.W018', 'security.W020', 'security.W021'}


def _accounts():
    """Findings about the accounts themselves. The database may not be there."""
    from django.contrib.auth import get_user_model
    User = get_user_model()
    found = []
    try:
        supers = list(User.objects.filter(is_superuser=True, is_active=True))
        default = [user.username for user in supers
                   if user.username == 'admin' and user.check_password('admin')]
        total = User.objects.count()
    except Exception as error:  # noqa: BLE001 -- an audit must not fail on what it audits
        return [(NOTE, 'Accounts', 'Could not be read: %s' % error)]
    hosted_now = hosted.is_hosted()
    if default:
        found.append((FAIL if hosted_now else NOTE, 'Default password',
                      'The account `admin` still has the password `admin`, which `start` '
                      'gave it. Change it before anyone else can reach this installation.'))
    if not supers:
        found.append((WARN if hosted_now else NOTE, 'Administrators',
                      'There is no administrator account: make one with `createsuperuser`.'))
    else:
        found.append((OK, 'Administrators',
                      '%d of %d accounts: %s.' % (
                          len(supers), total, ', '.join(sorted(u.username for u in supers)))))
    return found


def _deployment_checks():
    """Django's own `check --deploy` findings that this list does not already state."""
    from django.core import checks
    found = []
    try:
        messages = checks.run_checks(tags=[checks.Tags.security],
                                     include_deployment_checks=True)
    except Exception:  # noqa: BLE001
        return found
    for message in messages:
        if message.id in _COVERED or (message.id or '').startswith('mutint_common.'):
            continue
        found.append((WARN, 'Django check %s' % message.id, str(message.msg)))
    return found


def findings():
    """The whole list, most serious kinds first within the order written here."""
    hosted_now = hosted.is_hosted()
    serious = FAIL if hosted_now else NOTE
    found = []

    if hosted_now:
        found.append((OK, 'Hosted mode', 'On: this installation is run for other people.'))
    else:
        found.append((NOTE, 'Hosted mode',
                      'Off: a local installation, for the person at this machine. Run it '
                      'with `serve` before other people can reach it; the entries below say '
                      'what that changes.'))

    # `serve` names itself in the environment its server inherits; the reloader's child is
    # `start`. From a shell neither is set and there is no server to describe.
    if os.environ.get('MUTINT_SERVER_PID'):
        found.append((OK, 'Server', 'gunicorn, a production server.'))
    elif os.environ.get('RUN_MAIN') == 'true':
        found.append((serious, 'Server', "Django's development server, which is not built "
                                         'to face a network.'))

    if settings.DEBUG:
        found.append((serious, 'Debug pages',
                      'On: an error shows code, settings and queries to whoever caused it.'))
    else:
        found.append((OK, 'Debug pages', 'Off.'))

    if settings.SECRET_KEY == hosted.INSECURE_SECRET_KEY:
        found.append((serious, 'Secret key',
                      'The one every checkout shares, so a session can be forged.'))
    else:
        found.append((OK, 'Secret key', "This installation's own."))

    names = hosted.public_hosts(settings.ALLOWED_HOSTS)
    if '*' in settings.ALLOWED_HOSTS:
        found.append((serious, 'Hostnames', 'Any name is accepted (ALLOWED_HOSTS is *).'))
    elif names:
        found.append((OK, 'Hostnames', 'Answers to %s.' % ', '.join(names)))
    else:
        found.append((serious if hosted_now else NOTE, 'Hostnames',
                      'Answers to this machine only. Set MUTINT_HOSTS in %s.'
                      % hosted.SITE_ENV))

    if getattr(settings, 'MUTINT_HTTPS', False):
        found.append((OK, 'HTTPS',
                      'Required: plain HTTP is redirected, cookies are sent over HTTPS only, '
                      'and browsers are told to insist for %d days.'
                      % (getattr(settings, 'SECURE_HSTS_SECONDS', 0) // 86400)))
    else:
        found.append((WARN if hosted_now else NOTE, 'HTTPS',
                      'Not required: passwords and sessions travel unencrypted.'))

    proxies = getattr(settings, 'MUTINT_TRUSTED_PROXIES', 0)
    found.append((NOTE, 'Reverse proxies',
                  '%d trusted (MUTINT_TRUSTED_PROXIES): %s' % (
                      proxies,
                      "a visitor's address is read from the proxy's header." if proxies
                      else 'a visitor is whoever connects.')))

    from mutint_common import auto_login
    if auto_login.enabled():
        found.append((NOTE, 'Automatic sign-in',
                      'On: a page loaded from this machine is signed in as the only '
                      'account, while there is only one. Hosted mode turns it off.'))
    else:
        found.append((OK, 'Automatic sign-in', 'Off.'))

    found += _accounts()

    found.append((WARN if hosted_now else NOTE, 'Sign-in attempts',
                  'Not limited: nothing slows or blocks repeated wrong passwords yet.'))
    found.append((WARN if hosted_now else NOTE, 'Request limits',
                  'None: nothing limits how often a visitor or a crawler may ask for a '
                  'costly page.'))

    root = hosted.project_root()
    state = backup.status(root)
    level = {'ok': OK, 'local': WARN if hosted_now else NOTE, 'never': WARN if hosted_now else NOTE,
             'stale': WARN, 'failed': WARN}[state['state']]
    found.append((level, 'Backups', state['detail']))

    if getattr(settings, 'MUTINT_UPDATE_ENABLED', True):
        found.append((NOTE, 'Updates',
                      'An administrator can update this installation from the Update page.'))

    if hosted_now:
        found += _deployment_checks()
    return found


def worst(found):
    for level in (FAIL, WARN, NOTE):
        if any(item[0] == level for item in found):
            return level
    return OK
