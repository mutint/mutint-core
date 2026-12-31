"""A second factor at sign-in: the `two_factor` guard.

After the password, an account that has enrolled is asked for the six-digit code its
authenticator app shows (TOTP, RFC 6238), or one of its single-use recovery codes. A
guessed, reused or stolen password is then not enough to sign in.

**django-otp keeps the secrets and checks the codes; the pages are MutInt's.** Its
`TOTPDevice` is an account's authenticator and its `StaticDevice` the recovery codes, and
its middleware marks a request's user *verified* once a code has been given this session.
Its apps are always installed, so its tables exist everywhere; with the guard off nothing
reads them and no page here answers.

**Who must enrol is the guard's `require`**: `superusers` (the default), `admins`
(superusers, and anyone who administers or owns a project), `everyone`, or `nobody`.
Anybody may enrol whatever it says. Superusers first because the Update page lets one
change the code the server runs; the setting widens it when a site is ready to.

**The guard is the enforcement, and it is on every request.** A session that has given a
password and no code is signed in as far as Django knows, so `before` stands in front of
every view: an enrolled account that has not been verified is sent to the code page, and a
required account that has not enrolled is sent to enrol, and neither reaches anything else
but those pages and Logout. A request that is not a page load gets a 403 with a sentence.
This covers Django admin, whose own sign-in page never asks for a code.

**A wrong code counts as a failed sign-in** (`lockout.record_failure`), so guessing codes
locks the account as guessing passwords does, and a locked account is signed out. django-otp
also makes each wrong code delay the next attempt on its own.

**A lost phone**: a recovery code signs in, and from the page the codes can be made again or
the authenticator replaced. With no codes left, an administrator resets the account from
the Security page, or `./mutint two_factor --reset <name>` does from the server -- which is
also the way back in for a site's only administrator.
"""

import base64
import logging
from urllib.parse import quote, urlencode

from django.contrib import auth
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from mutint_common import guard_registry, hosted, lockout

logger = logging.getLogger(__name__)

GUARD = 'two_factor'
SUPERUSERS, ADMINS, EVERYONE, NOBODY = 'superusers', 'admins', 'everyone', 'nobody'
DEFAULTS = {'require': SUPERUSERS}

DEVICE_NAME = 'authenticator'
RECOVERY_NAME = 'recovery'
RECOVERY_CODES = 10

#: In the session of an account known to have no authenticator, so that an ordinary
#: reader's every request does not ask the database whether they have since acquired one.
NO_DEVICE_SESSION_KEY = 'mutint_two_factor_none'

EXEMPT_PREFIXES = ('/accounts/two-factor/', '/accounts/logout/', '/static/')


# --- who, and whether ------------------------------------------------------------------------


def config():
    return guard_registry.config(GUARD)


def required_for(user, chosen=None):
    """Whether this account must have a second factor."""
    chosen = config() if chosen is None else chosen
    if chosen is None or not user.is_authenticated:
        return False
    rule = chosen.get('require', SUPERUSERS)
    if rule == EVERYONE:
        return True
    if rule == NOBODY:
        return False
    if user.is_superuser:
        return True
    if rule == ADMINS:
        from mutint_experiment.permissions import ROLE_ADMIN, accessible_projects
        return accessible_projects(user, ROLE_ADMIN).exists()
    return False


def authenticator(user, confirmed=True):
    from django_otp.plugins.otp_totp.models import TOTPDevice
    return TOTPDevice.objects.filter(user=user, confirmed=confirmed).first()


def enrolled(user):
    return authenticator(user) is not None


def is_verified(request):
    check = getattr(request.user, 'is_verified', None)
    return bool(check and check())


def recovery_codes_left(user):
    from django_otp.plugins.otp_static.models import StaticToken
    return StaticToken.objects.filter(device__user=user, device__name=RECOVERY_NAME).count()


def new_recovery_codes(user):
    """Replace the account's recovery codes. Returns the new ones, to be shown once."""
    from django_otp.plugins.otp_static.models import StaticDevice, StaticToken
    StaticDevice.objects.filter(user=user, name=RECOVERY_NAME).delete()
    device = StaticDevice.objects.create(user=user, name=RECOVERY_NAME, confirmed=True)
    codes = [StaticToken.random_token() for _ in range(RECOVERY_CODES)]
    StaticToken.objects.bulk_create([StaticToken(device=device, token=code) for code in codes])
    return codes


def reset(user):
    """Remove an account's second factor entirely: the lost-phone answer. Returns whether
    there was one."""
    from django_otp.plugins.otp_static.models import StaticDevice
    from django_otp.plugins.otp_totp.models import TOTPDevice
    had = TOTPDevice.objects.filter(user=user).delete()[0]
    StaticDevice.objects.filter(user=user).delete()
    return bool(had)


def issuer():
    from mutint_common.context_processors import deployment_name
    return deployment_name() or 'MutInt'


def provisioning(device, site=None):
    """What an authenticator app needs: `(otpauth URL, the key in base32)`."""
    key = base64.b32encode(device.bin_key).decode('ascii').rstrip('=')
    site = site or issuer()
    label = quote('%s:%s' % (site, device.user.get_username()))
    query = urlencode({'secret': key, 'issuer': site, 'algorithm': 'SHA1',
                       'digits': device.digits, 'period': device.step})
    return 'otpauth://totp/%s?%s' % (label, query), key


def qr_svg(url):
    import qrcode
    import qrcode.image.svg
    image = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, box_size=8)
    return image.to_string(encoding='unicode')


def _clean(code):
    return ''.join((code or '').split()).replace('-', '')


# --- the guard -------------------------------------------------------------------------------


def before(request, chosen):
    user = getattr(request, 'user', None)
    if user is None or not user.is_authenticated:
        return None
    if request.path_info.startswith(EXEMPT_PREFIXES) or is_verified(request):
        return None
    if request.session.get(NO_DEVICE_SESSION_KEY) and not required_for(user, chosen):
        return None
    if enrolled(user):
        return _send(request, 'accounts:two_factor_verify',
                     'Finish signing in: this account needs its authenticator code.')
    if required_for(user, chosen):
        return _send(request, 'accounts:two_factor_setup',
                     'This account must set up two-factor sign-in first.')
    request.session[NO_DEVICE_SESSION_KEY] = True
    return None


def _send(request, url_name, sentence):
    if request.method in ('GET', 'HEAD') and 'json' not in request.headers.get('Accept', ''):
        return redirect('%s?next=%s' % (reverse(url_name), quote(request.get_full_path())))
    return JsonResponse({'error': sentence}, status=403)


def _next(request):
    target = request.POST.get('next') or request.GET.get('next') or '/'
    if url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()},
                                       require_https=request.is_secure()):
        return target
    return '/'


# --- the pages -------------------------------------------------------------------------------


def _page(view):
    """A page of this module: the guard on, and somebody signed in."""
    def wrapped(request, *args, **kwargs):
        if config() is None:
            raise Http404()
        if not request.user.is_authenticated:
            return redirect('%s?next=%s' % (reverse('accounts:login'),
                                            quote(request.get_full_path())))
        return view(request, *args, **kwargs)
    wrapped.__name__ = view.__name__
    wrapped.__doc__ = view.__doc__
    return wrapped


def _context(request, **more):
    from mutint_common.util import get_user_context
    context = get_user_context(request.user)
    context.update(more)
    return context


@_page
def status(request):
    """The account's own page: whether it is on, and what can be done about it."""
    user = request.user
    on = enrolled(user)
    if on and not is_verified(request):
        return redirect('accounts:two_factor_verify')
    return render(request, 'accounts/two_factor.html', _context(
        request, on=on, required=required_for(user),
        codes_left=recovery_codes_left(user) if on else 0))


@_page
def setup(request):
    """Enrol: show the code to scan, and confirm with one code from the app."""
    from django_otp.plugins.otp_totp.models import TOTPDevice
    import django_otp
    user = request.user
    if enrolled(user):
        return redirect('accounts:two_factor')
    device = authenticator(user, confirmed=False)
    if device is None:
        device = TOTPDevice.objects.create(user=user, name=DEVICE_NAME, confirmed=False)
    wrong = False
    if request.method == 'POST':
        if device.verify_token(_clean(request.POST.get('code'))):
            device.confirmed = True
            device.save()
            codes = new_recovery_codes(user)
            django_otp.login(request, device)
            request.session.pop(NO_DEVICE_SESSION_KEY, None)
            logger.info('two-factor sign-in set up for %s', user.get_username())
            return render(request, 'accounts/two_factor_codes.html', _context(
                request, codes=codes, first=True, next=_next(request)))
        wrong = True
    url, key = provisioning(device)
    return render(request, 'accounts/two_factor_setup.html', _context(
        request, qr=qr_svg(url), key=' '.join(key[i:i + 4] for i in range(0, len(key), 4)),
        wrong=wrong, required=required_for(user), next=_next(request)))


@_page
def verify(request):
    """The second step of signing in: the authenticator's code, or a recovery code."""
    import django_otp
    user = request.user
    if is_verified(request) or not enrolled(user):
        return redirect(_next(request))
    wrong = False
    if request.method == 'POST':
        device = django_otp.match_token(user, _clean(request.POST.get('code')))
        if device is not None:
            django_otp.login(request, device)
            lockout.clear(user.get_username())
            return redirect(_next(request))
        wrong = True
        until = lockout.record_failure(user.get_username(), hosted.client_address(request))
        if until:
            auth.logout(request)
            return redirect('accounts:login')
    return render(request, 'accounts/two_factor_verify.html', _context(
        request, wrong=wrong, next=_next(request)))


@_page
@require_POST
def recovery(request):
    """Make the recovery codes again; the old ones stop working."""
    if not (enrolled(request.user) and is_verified(request)):
        return redirect('accounts:two_factor')
    codes = new_recovery_codes(request.user)
    return render(request, 'accounts/two_factor_codes.html', _context(
        request, codes=codes, first=False, next=reverse('accounts:two_factor')))


@_page
@require_POST
def disable(request):
    """Turn it off for this account. Refused where the site requires it."""
    user = request.user
    if not (enrolled(user) and is_verified(request)):
        return redirect('accounts:two_factor')
    if not required_for(user):
        reset(user)
        logger.info('two-factor sign-in turned off by %s', user.get_username())
    return redirect('accounts:two_factor')


def connect():
    guard_registry.register_guard(GUARD, before=before,
                                  priority=guard_registry.PRIORITY_SIGN_IN + 1,
                                  defaults=DEFAULTS)
