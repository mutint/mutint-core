"""Hosted mode: what changes when an installation is reachable by people other than its owner.

MutInt is written to be one person's program on their own machine, and `./mutint start` is
that: Django's development server on loopback, debug on, signed in without asking. An
installation other people reach needs the opposite on every count, and **`./mutint serve`**
is the command that runs it: a production server, debug off, and the settings below.

**Hosted is a fact about a server, not about a repository**, so it is read from the
environment and never written in a project's `config/settings.py`. The same ALEdb checkout
runs on its operator's laptop under `start` and on its server under `serve`; a setting
committed to it would have to be right for both. `serve` exports `MUTINT_HOSTED=1` before
settings load, and a server's own choices -- its hostnames, how many proxies stand in front
of it, where its backups go -- live in `data/site.env`, which every command reads (see
`load_site_env`) and no update touches.

This module is imported by `base_settings` and by `cli.manage()` before Django is configured,
so nothing at module level may touch `django.conf.settings` or a model.

What hosted mode turns on is `settings_for`; what it refuses to run with is `check_hosted`;
`./mutint security` (`mutint_common/security_audit.py`) reports both.
"""

import os
import secrets
import stat

#: The file a server's own settings live in, under the project's `data/`: `KEY=value` lines,
#: `#` comments. `data/` because it is what an update never touches and a backup of the
#: checkout would want; not `.env` at the root, which a `git status` would report for ever.
SITE_ENV = os.path.join('data', 'site.env')

#: Where `serve` keeps the secret key it generates, mode 600.
SECRET_KEY_FILE = os.path.join('data', 'secret_key')

#: The key every checkout shares, and therefore no secret at all. Fine on loopback.
INSECURE_SECRET_KEY = 'local-dev-only-insecure-key-change-in-production'

LOOPBACK_HOSTS = ('localhost', '127.0.0.1', '[::1]')
LOOPBACK_ADDRESSES = ('127.0.0.1', '::1')

#: Headers a reverse proxy adds. Their presence on a request means it did not come from this
#: machine's own browser, whatever REMOTE_ADDR says.
FORWARDING_HEADERS = ('HTTP_X_FORWARDED_FOR', 'HTTP_FORWARDED', 'HTTP_X_REAL_IP')

#: A month, deliberately not a year: a browser that has seen this header refuses plain HTTP
#: for that long, so the first value an operator ships should be one they can wait out.
DEFAULT_HSTS_SECONDS = 30 * 24 * 60 * 60


def _flag(environ, name, default=False):
    value = environ.get(name)
    if value is None or value == '':
        return default
    return value.strip().lower() in ('1', 'true', 'yes', 'on')


def _number(environ, name, default):
    try:
        return max(0, int(environ.get(name, '')))
    except (TypeError, ValueError):
        return default


def project_root(environ=None):
    """The project being run, from what the entry script exported; None outside it.

    `mutint_common.update.project_root` is the same lines and is not imported: that module is
    loaded by path before the venv exists and this one is imported by settings, and neither
    should depend on how the other is reached.
    """
    tools_dir = (os.environ if environ is None else environ).get('MUTINT_TOOLS_DIR')
    if not tools_dir:
        return None
    return os.path.dirname(os.path.dirname(os.path.abspath(tools_dir)))


# --- data/site.env ---------------------------------------------------------------------------


def parse_site_env(text):
    """`KEY=value` lines as a dict. Blank lines and `#` comments are skipped, `export ` is
    allowed in front, and one pair of matching quotes round a value is removed -- so the file
    can also be given to systemd as an `EnvironmentFile` or sourced by a shell."""
    values = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        if line.startswith('export '):
            line = line[len('export '):].lstrip()
        key, _, value = line.partition('=')
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'':
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def load_site_env(root=None, environ=None):
    """Read `data/site.env` into the environment, without replacing what is already set.

    Called by `cli.manage()` before settings are imported, so a line there reaches every
    command -- `serve`, `backup`, a worker -- the same way. The real environment wins, so a
    systemd `Environment=` or a one-off `MUTINT_HTTPS=0 ./mutint serve` still overrides the
    file. Returns the names it set. Never raises: a file that cannot be read is no file.

    **The database variables are read too early for this.** `MUTINT_DB_HOST` and its
    siblings are consulted by the entry script, before the venv exists; they must be in the
    real environment.
    """
    environ = os.environ if environ is None else environ
    root = root or project_root(environ)
    if not root:
        return []
    try:
        with open(os.path.join(root, SITE_ENV), encoding='utf-8') as handle:
            values = parse_site_env(handle.read())
    except (OSError, UnicodeDecodeError):
        return []
    added = []
    for key, value in values.items():
        if key not in environ:
            environ[key] = value
            added.append(key)
    return added


# --- the secret key --------------------------------------------------------------------------


def read_secret_key(root):
    """The key in `data/secret_key`, or None when there is no usable one."""
    if not root:
        return None
    try:
        with open(os.path.join(root, SECRET_KEY_FILE), encoding='ascii') as handle:
            key = handle.read().strip()
    except (OSError, UnicodeDecodeError):
        return None
    return key if len(key) >= 50 else None


def ensure_secret_key(root):
    """The installation's own secret key, generated on first use. Returns it, or None when
    it could not be written.

    `O_EXCL`, so two processes starting together cannot each write one and sign sessions the
    other refuses; the loser reads the winner's. Mode 600 from the first byte.
    """
    key = read_secret_key(root)
    if key or not root:
        return key
    path = os.path.join(root, SECRET_KEY_FILE)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                             stat.S_IRUSR | stat.S_IWUSR)
    except FileExistsError:
        return read_secret_key(root)
    except OSError:
        return None
    with os.fdopen(descriptor, 'w', encoding='ascii') as handle:
        handle.write(secrets.token_urlsafe(64) + '\n')
    return read_secret_key(root)


def secret_key(environ=None, root=None):
    """`DJANGO_SECRET_KEY`, else the installation's own file, else the shared development
    key -- which `check_hosted` refuses to serve with."""
    environ = os.environ if environ is None else environ
    return (environ.get('DJANGO_SECRET_KEY')
            or read_secret_key(root or project_root(environ))
            or INSECURE_SECRET_KEY)


# --- settings --------------------------------------------------------------------------------


def hosts(environ=None):
    """The names this installation answers to, from `MUTINT_HOSTS` (comma-separated) and the
    older single `DJANGO_SERVER_HOST`. Loopback is always among them."""
    environ = os.environ if environ is None else environ
    named = [name.strip() for name in environ.get('MUTINT_HOSTS', '').split(',')]
    named.append(environ.get('DJANGO_SERVER_HOST', '').strip())
    result = []
    for name in named + ['localhost', '127.0.0.1']:
        if name and name not in result:
            result.append(name)
    return result


def public_hosts(allowed_hosts):
    """The entries of ALLOWED_HOSTS a stranger could type."""
    return [name for name in allowed_hosts if name not in LOOPBACK_HOSTS]


def settings_for(environ=None):
    """The settings hosted mode decides, as a dict `base_settings` lays over its own.

    Unhosted this is `MUTINT_HOSTED = False`, the proxy count and nothing else: a desktop
    install runs exactly as it did.

    - **`MUTINT_HTTPS`** (default on when hosted) is every setting that assumes TLS: the
      redirect, HSTS, secure cookies. `MUTINT_HTTPS=0` is for a server on a private network
      with no certificate, and for trying `serve` on a laptop; `./mutint security` says so.
    - **`MUTINT_TRUSTED_PROXIES`** is how many reverse proxies stand between a visitor and
      this process: 1 when hosted (Caddy or nginx on the same machine), 0 otherwise. It
      decides which entry of `X-Forwarded-For` is the visitor (see `client_address`), and
      above zero it trusts `X-Forwarded-Proto` for whether the request arrived over TLS.
      Too low and every visitor is the proxy; too high and a visitor chooses their own
      address.
    """
    environ = os.environ if environ is None else environ
    hosted = _flag(environ, 'MUTINT_HOSTED')
    proxies = _number(environ, 'MUTINT_TRUSTED_PROXIES', 1 if hosted else 0)
    chosen = {
        'MUTINT_HOSTED': hosted,
        'MUTINT_TRUSTED_PROXIES': proxies,
        'MUTINT_HTTPS': False,
    }
    if not hosted:
        return chosen

    https = _flag(environ, 'MUTINT_HTTPS', default=True)
    chosen.update({
        'MUTINT_HTTPS': https,
        # A laptop's convenience, and behind a proxy on the same machine every visitor's
        # REMOTE_ADDR is loopback. `auto_login.enabled` refuses for itself as well; this is
        # for anything that reads the setting.
        'MUTINT_AUTO_LOGIN': False,
        'SESSION_COOKIE_HTTPONLY': True,
        'SESSION_COOKIE_SAMESITE': 'Lax',
        'CSRF_COOKIE_SAMESITE': 'Lax',
        # Argon2 first: new passwords and each account's next sign-in use it; the PBKDF2
        # entries stay so that existing hashes still verify, and are upgraded as they do.
        'PASSWORD_HASHERS': [
            'django.contrib.auth.hashers.Argon2PasswordHasher',
            'django.contrib.auth.hashers.PBKDF2PasswordHasher',
            'django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher',
            'django.contrib.auth.hashers.ScryptPasswordHasher',
        ],
        # Served by the application itself, so a server with no proxy rule for /static/
        # still has its stylesheets. An hour, not a year: most assets carry `?v=`, but not
        # every one, and an unversioned URL cached for a year outlives an update.
        'WHITENOISE_MAX_AGE': 3600,
    })
    if https:
        chosen.update({
            'SECURE_SSL_REDIRECT': True,
            'SECURE_HSTS_SECONDS': _number(environ, 'MUTINT_HSTS_SECONDS',
                                           DEFAULT_HSTS_SECONDS),
            'SESSION_COOKIE_SECURE': True,
            'CSRF_COOKIE_SECURE': True,
        })
    if proxies:
        chosen['SECURE_PROXY_SSL_HEADER'] = ('HTTP_X_FORWARDED_PROTO', 'https')
    return chosen


def trusted_origins(allowed_hosts, https):
    """`CSRF_TRUSTED_ORIGINS` for the public names, in the scheme they are served over.
    `.example.org`, ALLOWED_HOSTS' spelling of a domain and its subdomains, is both."""
    scheme = 'https' if https else 'http'
    origins = []
    for name in public_hosts(allowed_hosts):
        if name == '*':
            continue
        if name.startswith('.'):
            origins += ['%s://%s' % (scheme, name[1:]), '%s://*%s' % (scheme, name)]
        else:
            origins.append('%s://%s' % (scheme, name))
    return origins


def add_middleware(middleware, hosted):
    """`middleware` with the security pair in place, and whitenoise when hosted.

    `SecurityMiddleware` and the clickjacking header are on for everyone: unhosted they send
    `nosniff`, a referrer policy and `X-Frame-Options`, which cost a desktop install nothing.
    Whitenoise goes directly after `SecurityMiddleware`, as its documentation asks, and only
    when hosted -- under `start` Django's own static handler is what serves.
    """
    security = 'django.middleware.security.SecurityMiddleware'
    clickjacking = 'django.middleware.clickjacking.XFrameOptionsMiddleware'
    whitenoise = 'whitenoise.middleware.WhiteNoiseMiddleware'
    result = [name for name in middleware
              if name not in (security, clickjacking, whitenoise)]
    # After the compressor, which must stay outermost to compress what the rest return.
    at = 1 if result and result[0].endswith('CompressPagesMiddleware') else 0
    result[at:at] = [security] + ([whitenoise] if hosted else [])
    result.append(clickjacking)
    return result


# --- at request time -------------------------------------------------------------------------


def is_hosted():
    from django.conf import settings
    return bool(getattr(settings, 'MUTINT_HOSTED', False))


def was_forwarded(request):
    """Whether a proxy handed this request on."""
    return any(request.META.get(header) for header in FORWARDING_HEADERS)


def client_address(request):
    """The visitor's address, as far as it can be trusted.

    With no trusted proxy it is the socket's peer. With N, it is the Nth entry from the right
    of `X-Forwarded-For`: each proxy appends the address it received the request from, so
    the rightmost N are written by proxies this installation trusts and everything to their
    left is whatever the visitor chose to send. A header shorter than N means the request
    did not come through the proxies at all, and the peer is the answer.
    """
    from django.conf import settings
    peer = request.META.get('REMOTE_ADDR') or ''
    proxies = int(getattr(settings, 'MUTINT_TRUSTED_PROXIES', 0) or 0)
    if proxies <= 0:
        return peer
    forwarded = [part.strip() for part in
                 request.META.get('HTTP_X_FORWARDED_FOR', '').split(',') if part.strip()]
    if len(forwarded) < proxies:
        return peer
    return forwarded[-proxies]


def is_local_request(request):
    """Whether this request is this machine's own browser talking to it directly: a loopback
    peer, and no proxy in between."""
    return (request.META.get('REMOTE_ADDR') in LOOPBACK_ADDRESSES
            and not was_forwarded(request))


_warned_exposed = False


def warn_if_exposed(request):
    """Say so, once a process, when an installation that is not in hosted mode is reached
    from somewhere other than this machine's own browser. A warning and never a refusal:
    a lab's private network is a legitimate place to run `start`, and the person who put it
    on a public address without reading anything is who this is for."""
    global _warned_exposed
    if _warned_exposed or is_local_request(request) or is_hosted():
        return
    _warned_exposed = True
    import logging
    import sys
    message = ("This MutInt is being reached from another machine (%s) and is not in hosted "
               "mode: debug pages are on and nothing limits sign-in attempts. Run it with "
               "`serve` to be reachable by other people; `security` says what would change."
               % (client_address(request) or 'unknown address'))
    logging.getLogger(__name__).warning(message)
    sys.stderr.write('\nWARNING: %s\n\n' % message)


# --- the checks ------------------------------------------------------------------------------


def problems(settings):
    """Why this configuration must not be served to other people, as `(id, sentence)` pairs.
    Empty unhosted. `check_hosted` and `./mutint security` both read it."""
    if not getattr(settings, 'MUTINT_HOSTED', False):
        return []
    found = []
    if getattr(settings, 'DEBUG', False):
        found.append(('mutint_common.E010',
                      "DEBUG is on. An error page would show this installation's code, "
                      "settings and queries to whoever caused it. Unset DEBUG."))
    if getattr(settings, 'SECRET_KEY', '') == INSECURE_SECRET_KEY:
        found.append(('mutint_common.E011',
                      "The secret key is the one every checkout shares, so anyone can forge "
                      "a session. `serve` generates one in %s; otherwise set "
                      "DJANGO_SECRET_KEY." % SECRET_KEY_FILE))
    allowed = list(getattr(settings, 'ALLOWED_HOSTS', []))
    if '*' in allowed:
        found.append(('mutint_common.E012',
                      "ALLOWED_HOSTS accepts any name. Name this site's own in MUTINT_HOSTS."))
    elif not public_hosts(allowed):
        found.append(('mutint_common.E012',
                      "No public hostname is set, so every request but loopback's would be "
                      "refused. Put MUTINT_HOSTS=your.site.name in %s." % SITE_ENV))
    return found


def check_hosted(app_configs=None, **kwargs):
    """The system check: an Error for each of `problems`, so `serve` refuses to start."""
    from django.conf import settings
    from django.core.checks import Error
    return [Error(sentence, id=identifier) for identifier, sentence in problems(settings)]
