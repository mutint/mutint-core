"""
Base settings factory for mutint-core-based projects.

Standalone use (mutint-core running on its own) — config/defaults.py delegates here.

Submodule use — assembled project's config/settings.py:

    import os, sys
    BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    MUTINT_CORE_DIR = os.path.join(BASE_DIR, 'mutint-core')
    sys.path.append(MUTINT_CORE_DIR)

    from mutint_common.base_settings import get_base_settings
    globals().update(get_base_settings(BASE_DIR, mutint_core_dir=MUTINT_CORE_DIR))

    INSTALLED_APPS += ['myapp']
    ROOT_URLCONF = 'config.urls'
    WSGI_APPLICATION = 'config.wsgi.application'
"""
import os
import sys

from django.contrib import messages
from django.core.exceptions import ImproperlyConfigured

#: Ceiling on the *computed* default only, not on a number somebody asked for. Memory rather
#: than cores: a worker can be holding a whole breseq run, and that is what runs out first.
DEFAULT_WORKER_CAP = 4


def default_workers():
    """How many background workers to run when nobody has said. See `MUTINT_WORKERS` below.

    A value that is not a number falls back rather than raising. Every other integer here is
    read the same way and would raise, which is right for them: this one is plausibly typed at
    a shell, and settings that refuse to load take the whole server down before anything can
    say why.
    """
    asked = os.environ.get('MUTINT_WORKERS')
    if asked:
        try:
            return max(0, int(asked))
        except ValueError:
            pass
    return max(1, min(DEFAULT_WORKER_CAP, (os.cpu_count() or 1) // 2))


def get_base_settings(base_dir, mutint_core_dir=None):
    """
    Return a dict of base Django settings for an mutint-core-based project.

    Args:
        base_dir:       Root of the assembled project (or mutint-core itself when standalone).
                        Everything the project owns hangs off it: STATIC_ROOT, the default
                        MUTINT_STORE_DIR, and the templates/ and staticfiles/ dirs that lead
                        their search paths. Not the database -- that is named from the
                        checkout's own directory, in mutint_common.pg.
        mutint_core_dir: Path to the mutint-core checkout. Defaults to base_dir (correct for
                        standalone use). Used for STATICFILES_DIRS so mutint_common's static
                        assets are always found when running as a submodule.
    """
    if mutint_core_dir is None:
        mutint_core_dir = base_dir

    # A deployment drops its own templates and static assets here to override
    # mutint-core's -- see the MUTINT_BRANDING and landing-page notes below. An
    # assembled project reaches this function through mutint-core's config/defaults.py,
    # which passes the mutint-core directory as base_dir, so it must re-point both of
    # these at its own root after calling us.
    project_templates = os.path.join(base_dir, 'templates')
    project_staticfiles = os.path.join(base_dir, 'staticfiles')

    debug = os.environ.get('DEBUG', '0') == '1'

    # Hosted mode -- an installation other people reach -- is read from the environment,
    # which `./mutint serve` and `data/site.env` set. See mutint_common/hosted.py.
    from mutint_common import hosted as _hosted
    hosted_settings = _hosted.settings_for()
    allowed_hosts = _hosted.hosts()

    settings = {
        'DEBUG': debug,

        'GOOGLE_ANALYTICS_TAG': os.environ.get('GOOGLE_ANALYTICS_TAG', ''),

        # The deployment's own identity. Empty by default, and an empty value renders
        # nothing -- mutint-core carries no deployment branding of its own. Separate from
        # mutint_common.version, which is the platform's version.
        #
        #   name             shown in the sidebar brand, and in every error page's <title>
        #   version          shown beside the name, unless brand_logo replaces both
        #   logo             a static path, drawn in the *page header*, floated right
        #   brand_logo       a static path, drawn as the *sidebar brand* in place of the
        #                    name and version -- a wordmark usually says both already
        #   brand_logo_alt   its alt text; falls back to `name`
        #   url              where the brand links; defaults to /overview
        #   powered_by_ALEdb False drops the "Powered by ALEdb" line under the brand; it is
        #                    shown when the key is absent
        #
        # Two of these have a template behind them rather than only a value:
        # `branding/brand.html` for the brand itself and `branding/head.html` for icons and
        # anything else a deployment injects into <head>. Both are overridden by writing a
        # file at the same path in the project's templates dir, exactly as
        # `branding/footer.html` and `home/splash.html` are. The keys above are the common
        # case; the templates are for what the keys cannot express.
        'MUTINT_BRANDING': {},

        # Permanent public numbers for projects, experiments and samples, shown beside their
        # names: `{'project': 'ABCP', 'experiment': 'ABCX', 'sample': 'ABCS'}`, each a prefix.
        # Empty issues none and shows none. See mutint_experiment/accessions.py.
        'MUTINT_ACCESSIONS': {},

        # Versions of those numbers: `EVOX000123.2`. On, a project admin releases a version of
        # an experiment, a copy of which is kept for good and can be downloaded as it was. Off,
        # the default, no page, export or API payload has a trace of versions. Needs
        # MUTINT_ACCESSIONS. See mutint_import/releases.py.
        'MUTINT_ACCESSION_VERSIONS': False,

        # Managed store that mutint-core owns and operates: uploaded .gd, BAM/BAI, and the
        # per-experiment reference. Every path under here is derived from a database
        # primary key,
        # so no client-supplied path ever reaches the filesystem.
        # data/store, beside data/db where the entry script keeps the cluster: everything a
        # checkout would lose is under one directory, and env/ holds only what can be
        # rebuilt. (It was mutint_store/ at the root.)
        'MUTINT_STORE_DIR': os.environ.get(
            'MUTINT_STORE_DIR', os.path.join(base_dir, 'data', 'store')),
        # External tools a component declared in its tools.txt, installed there by the
        # entry script. Read from the environment because only the entry script knows the
        # project root: base_dir here is mutint-core's own directory under an assembled
        # project, the same reason templates/ and staticfiles/ have to be re-pointed.
        # None when nothing exported it, and mutint_common.tools then falls back to PATH.
        'MUTINT_TOOLS_DIR': os.environ.get('MUTINT_TOOLS_DIR'),

        # How many `db_worker` processes `./mutint start` runs. Scaled to the machine because
        # the failure it answers is a queue that does not drain: one worker means a breseq run
        # blocks every coverage build behind it for hours, on a laptop with cores to spare.
        #
        # Half the cores, so PostgreSQL, runserver and whatever a task shells out to still have
        # somewhere to run. The cap is memory rather than cores -- a worker can be holding a
        # whole breseq run -- and it also bounds how many workers can be parked at once on the
        # single import lock, which is the real ceiling on what a pool buys here.
        #
        # **This is a pool, not supervision**: nothing restarts a worker that dies. A deployment
        # does not use `start` at all and runs its own under systemd or a container policy.
        #
        # `start.py` clamps this again and re-reads the environment: an assembled project can
        # assign the setting straight into its own settings dict and never pass through here.
        'MUTINT_WORKERS': default_workers(),

        # Whether an anonymous page load from this machine is signed in as the admin, while
        # the admin is the only account. True is right for anything installed from the
        # public repository; a hosted deployment sets it False, as ALEdb does. The rule
        # itself -- one user, a superuser, loopback, GET only -- is mutint_common.auto_login.
        'MUTINT_AUTO_LOGIN': True,

        # `MUTINT_UPDATE_ENABLED` -- whether /update/ offers to move this installation onto a
        # newer version -- is deliberately *not* defaulted here. Absent means True, which is
        # right for anything installed from a public repository; ALEdb sets it False in its
        # own settings, being private and updated by hand. It cannot be a `.gitmodules`
        # omission the way mutint-breseq is: the link lives in core's own account block, and
        # a plugin has no seam into that. Not defaulted because `mutint_update.views` falls
        # back to the setting's old name, `MUTINT_UPGRADE_ENABLED`, only when the new one is
        # absent -- a default here would make that fallback unreachable, and a deployment
        # that turned the feature off under the old name would find it back on.
        # Chunked uploads staged but never finalized are reaped after this many hours.
        'MUTINT_UPLOAD_SESSION_TTL_HOURS': int(
            os.environ.get('MUTINT_UPLOAD_SESSION_TTL_HOURS', '24')),
        # NCBI E-utilities, used by mutint_sample.ncbi to confirm that a reference contig
        # really is the accession somebody said it was. All optional: with none of them set
        # the check still works, just politely slower and anonymously.
        #
        # NCBI asks callers to identify themselves and rate-limits to 3 requests/second, or
        # 10 with a key. Nothing here is a secret in the credential sense -- the key only
        # raises a rate limit -- but it comes from the environment like everything else.
        'MUTINT_NCBI_EMAIL': os.environ.get('MUTINT_NCBI_EMAIL', ''),
        'MUTINT_NCBI_API_KEY': os.environ.get('MUTINT_NCBI_API_KEY', ''),
        # Seconds. Deliberately short: this runs from a management command and from a button,
        # and a check that hangs is worse than one that says it could not reach NCBI.
        'MUTINT_NCBI_TIMEOUT': float(os.environ.get('MUTINT_NCBI_TIMEOUT', '30')),
        # Refuse to stream a record larger than this rather than pulling a human chromosome
        # through a verification that was designed around bacterial genomes.
        'MUTINT_NCBI_MAX_BASES': int(os.environ.get('MUTINT_NCBI_MAX_BASES', str(50_000_000))),
        # Reads fetched from the SRA by accession, through ENA's mirror -- see
        # mutint_import.sra_fetch. ENA needs no key. The two caps are what stop a pasted
        # BioProject from becoming a day of downloads and a hundred breseq runs; a study that
        # genuinely is that big is what raising them is for.
        'MUTINT_SRA_MAX_RUNS': int(os.environ.get('MUTINT_SRA_MAX_RUNS', '50')),
        'MUTINT_SRA_MAX_BYTES': int(
            os.environ.get('MUTINT_SRA_MAX_BYTES', str(20_000_000_000))),
        # Seconds of *silence*, not of transfer: a requests timeout bounds each socket read,
        # so this turns a stalled mirror into a sentence rather than a worker held for ever.
        'MUTINT_SRA_TIMEOUT': float(os.environ.get('MUTINT_SRA_TIMEOUT', '60')),

        # `MUTINT_HOSTS`, comma-separated, and the older single DJANGO_SERVER_HOST; loopback
        # always. A hosted installation with no public name refuses to start.
        'ALLOWED_HOSTS': allowed_hosts,
        'SESSION_EXPIRE_AT_BROWSER_CLOSE': True,
        'SESSION_COOKIE_AGE': 604800,
        'SESSION_SAVE_EVERY_REQUEST': True,

        'CSRF_TRUSTED_ORIGINS': (
            ['http://127.0.0.1:8000', 'http://localhost:8000']
            + _hosted.trusted_origins(allowed_hosts, hosted_settings['MUTINT_HTTPS'])),

        # A page of this site may frame another page of it -- breseq's report is shown that
        # way -- and no other site may frame either.
        'X_FRAME_OPTIONS': 'SAMEORIGIN',

        # A bare `test` in an assembled project discovers nothing: its code lives in
        # submodule directories whose names contain hyphens, so they are not importable
        # packages. The runner substitutes the installed first-party apps instead.
        'TEST_RUNNER': 'mutint_common.test_runner.MutintTestRunner',

        'INSTALLED_APPS': [
            'django.contrib.admin',
            'django.contrib.auth',
            'django.contrib.contenttypes',
            'django.contrib.sessions',
            'django.contrib.messages',
            'django.contrib.staticfiles',
            # For `intcomma` alone: the Overview prints uncalled bases, which run to
            # millions on a real genome and are unreadable without separators.
            'django.contrib.humanize',
            # The second factor at sign-in: an account's authenticator secret and its
            # recovery codes. Always installed, so the tables exist; read only while the
            # `two_factor` guard is on. See mutint_common/two_factor.py.
            'django_otp',
            'django_otp.plugins.otp_totp',
            'django_otp.plugins.otp_static',
            # django_tables2, django_filters, bootstrap3 and bootstrap4 were all here and are
            # gone. Not one of them was used: no template loaded a bootstrap tag library, the
            # single `{% load render_table %}` never called the tag, and django_filters' two
            # FilterSet classes were imported by nothing. Four installed apps that had to be
            # re-verified against every framework upgrade in exchange for nothing.
            # The queue behind django.tasks. Django ships the API and no runner --
            # its own backends run tasks inline or not at all, and DEP 0014 keeps a
            # worker process out of core deliberately. See mutint_import/tasks.py.
            'django_tasks_db',
            # Order is load-bearing: sidebar entries render in INSTALLED_APPS
            # order (see mutint_common/nav_registry.py). To move a nav entry,
            # move its app here. Apps contributing no nav follow.
            # mutint_about registers in END_SECTION, which base.html renders after the
            # experiment section, so About sits at the foot of the sidebar under the
            # selected experiment's pages. Its position here no longer decides that.
            'mutint_dashboard',       # nav: none (the sidebar's brand links to it)
            'mutint_search',          # nav: Search
            # Import leads the experiment section: Import and Reference are how an
            # experiment is set up, Samples and Mutations are what it holds. It registers
            # nothing in MAIN_SECTION, so Projects and Experiments are unmoved.
            'mutint_import',          # nav: Import, Reference
            'mutint_experiment',      # nav: Projects, Experiments, Samples (Groups is an account entry)
            'mutint_sample',          # nav: Mutations
            'mutint_filter',          # nav: none (installed for its template tags)
            'mutint_curate',          # nav: Curate
            'mutint_stats',           # nav: Counts (Overview is the header button bar's)
            # nav: none. /jobs/ is reached from the sidebar's account block, which is written
            # into base.html rather than registered -- nav_registry cannot express "only when
            # signed in". See mutint_jobs/apps.py.
            'mutint_jobs',
            'mutint_accounts',
            'mutint_export',
            'mutint_common',
            'mutint_bibliome',
            'mutint_home',
            'mutint_about',           # nav: About, in END_SECTION (the foot)
            # nav: none. /update/ is reached from the sidebar's account block, which is
            # written into base.html rather than registered -- nav_registry cannot express
            # "superusers only". See mutint_update/apps.py.
            'mutint_update',
        ],

        # PostgreSQL, and only PostgreSQL. The SQLite backend, its BEGIN IMMEDIATE
        # setting and its WAL pragmas are all gone: two supported backends means two
        # configurations, and with no CI at the time only one of them was ever being run.
        # (There is CI now -- see .github/workflows/tests.yml -- which does not revive the
        # argument for a second backend, it only removes the excuse.)
        #
        # Every value comes from the environment, exported by the entry script before it
        # re-execs -- settings cannot work any of it out, because an assembled project
        # reaches get_base_settings() through mutint-core's config/defaults.py, which passes
        # the *mutint-core* directory as base_dir. Same trap templates/ and staticfiles/ work
        # around, and the reason MUTINT_TOOLS_DIR is exported too.
        #
        # An unset MUTINT_DB_HOST means the entry script manages a local cluster under env/;
        # setting it yourself means it manages nothing and connects where you say. That one
        # variable is the whole of the deployment escape hatch. See mutint_common/pg.py.
        'DATABASES': {
            'default': {
                'ENGINE': 'django.db.backends.postgresql',
                'NAME': os.environ.get('MUTINT_DB_NAME', 'mutint'),
                'USER': os.environ.get('MUTINT_DB_USER', 'mutint'),
                'PASSWORD': os.environ.get('MUTINT_DB_PASSWORD', ''),
                # libpq reads a HOST beginning with "/" as a directory holding a unix socket,
                # which is the only thing the managed cluster listens on.
                'HOST': os.environ.get('MUTINT_DB_HOST', ''),
                'PORT': os.environ.get('MUTINT_DB_PORT', ''),
            },
        },

        # Where enqueued work goes. The call sites use django.tasks' own @task/.enqueue(),
        # so swapping this for Redis, RQ or Celery later is a settings change and touches no
        # code. Overridden to Django's ImmediateBackend for the test suite, in test_runner.
        'TASKS': {
            'default': {'BACKEND': 'django_tasks_db.DatabaseBackend'},
        },

        'CACHES': {
            'default': {
                'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            },
            # Kept pages, and the moment anything last changed: files, so that every
            # server process, worker and command shares them, and a restart keeps them.
            # Not backed up; deleting the folder costs only making the pages again. See
            # mutint_common/page_cache.py and changes.py.
            'pages': {
                'BACKEND': 'django.core.cache.backends.filebased.FileBasedCache',
                'LOCATION': os.path.join(_hosted.project_root() or base_dir, 'data', 'cache'),
                'OPTIONS': {'MAX_ENTRIES': 2000},
            },
        },

        # Where the traffic log and the content policy's reports are written, a file a day.
        'MUTINT_LOG_DIR': os.path.join(_hosted.project_root() or base_dir, 'data', 'logs'),

        'MIDDLEWARE': [
            # First, so that it compresses what every other one has finished with.
            'mutint_common.compression.CompressPagesMiddleware',
            'django.middleware.common.CommonMiddleware',
            # Django's, plus an opt-out a view can set. SESSION_SAVE_EVERY_REQUEST
            # writes a session row on every request, and the Import data page's progress poll
            # must not write at all: a writing poll queues behind the import it is
            # reporting on. See mutint_common.session_middleware.
            'mutint_common.session_middleware.SkipSaveSessionMiddleware',
            'django.middleware.csrf.CsrfViewMiddleware',
            'django.contrib.auth.middleware.AuthenticationMiddleware',
            # Signs an anonymous loopback page load in as the one admin a local install
            # has, while it is the only account; MUTINT_AUTO_LOGIN below turns it off.
            # After AuthenticationMiddleware, which it reads, and before anything a
            # deployment appends (settings_private adds LoginRequiredMiddleware at the
            # end, so this still runs first there). See mutint_common.auto_login.
            'mutint_common.auto_login.AutoLoginMiddleware',
            # Marks request.user verified once a second-factor code has been given this
            # session. After AuthenticationMiddleware, as django-otp asks, and after the
            # automatic sign-in, so that it sees the user that made.
            'django_otp.middleware.OTPMiddleware',
            # The protections a hosted installation switches on: sign-in limits, the second
            # factor, crawler rules. After the user is known; none runs unless MUTINT_GUARDS
            # or hosted mode turns it on. See mutint_common/guard_registry.py.
            'mutint_common.guard_registry.GuardMiddleware',
            'django.contrib.messages.middleware.MessageMiddleware',
        ],

        # Just the model backend. django-guardian's ObjectPermissionBackend sat here to
        # answer `user.has_perm('view_project', project)`; access is an explicit
        # `ProjectAccess` row now and `mutint_experiment/permissions.py` reads it directly,
        # so there is no per-object permission for an auth backend to resolve.
        # The lockout backend is first so that it can refuse a locked name before any
        # password is checked; it authenticates nobody and is inert while its guard is off.
        'AUTHENTICATION_BACKENDS': (
            'mutint_common.lockout.LockoutBackend',
            'django.contrib.auth.backends.ModelBackend',
        ),

        'LOGIN_URL': '/accounts/login/',
        'LOGIN_REDIRECT_URL': 'experiments_view',
        'LOGOUT_REDIRECT_URL': 'experiments_view',

        'USE_X_FORWARDED_PORT': os.environ.get('USE_X_FORWARDED_PORT', '0') == '1',

        'TIME_ZONE': 'America/Los_Angeles',
        'LANGUAGE_CODE': 'en-us',
        'USE_I18N': True,
        'USE_TZ': True,


        'STATIC_ROOT': os.path.join(base_dir, 'static'),
        'STATIC_URL': '/static/',
        # The project's own staticfiles/ comes first so a deployment can supply its
        # own logo. Deliberately not named static/ -- that is STATIC_ROOT, and Django
        # refuses a STATICFILES_DIRS entry equal to it. Listed only when it exists,
        # or a project without one trips staticfiles.W004 on every check.
        'STATICFILES_DIRS': (
            ([project_staticfiles] if os.path.isdir(project_staticfiles) else [])
            + [os.path.join(mutint_core_dir, 'mutint_common', 'staticfiles')]
        ),
        'STATICFILES_FINDERS': (
            'django.contrib.staticfiles.finders.FileSystemFinder',
            'django.contrib.staticfiles.finders.AppDirectoriesFinder',
        ),

        # BigAutoField, taken at the one moment it is free: every table is being created
        # from scratch, so there is no ALTER on every table and every foreign key to pay
        # for. Mutation ids are stored as bare integers in exported CSVs and in
        # mutint-phylogeny's branch_mutations, and widening the column changes none of
        # those values -- only how many of them there can eventually be.
        'DEFAULT_AUTO_FIELD': 'django.db.models.BigAutoField',

        # DJANGO_SECRET_KEY, else the key `serve` generated in data/secret_key, else the
        # one every checkout shares -- which a hosted installation refuses to start with.
        'SECRET_KEY': _hosted.secret_key(),

        'TEMPLATES': [
            {
                'BACKEND': 'django.template.backends.django.DjangoTemplates',
                'DIRS': [project_templates],
                'APP_DIRS': True,
                'OPTIONS': {
                    'context_processors': [
                        'django.contrib.auth.context_processors.auth',
                        'django.template.context_processors.debug',
                        'django.template.context_processors.request',
                        'django.template.context_processors.i18n',
                        'django.template.context_processors.static',
                        'django.template.context_processors.tz',
                        'django.contrib.messages.context_processors.messages',
                        'mutint_common.context_processors.global_settings',
                        'mutint_common.context_processors.plugin_exports',
                        'mutint_common.context_processors.nav_items',
                        'mutint_common.context_processors.branding',
                        'mutint_common.context_processors.request_vocabulary',
                    ],
                    # `|italicize` everywhere, plugins included: breseq is set in italics
                    # wherever a page names it, and a filter every template had to load
                    # would be one more thing a new template forgets.
                    'builtins': ['mutint_common.templatetags.typography',
                                 'mutint_common.templatetags.accession'],
                    'debug': debug,
                },
            },
        ],

        'DEFAULT_EXCEPTION_REPORTER_FILTER': 'django.views.debug.SafeExceptionReporterFilter',

        'LOGGING': {
            'version': 1,
            'disable_existing_loggers': False,
            'filters': {
                'require_debug_false': {'()': 'django.utils.log.RequireDebugFalse'},
                'require_debug_true': {'()': 'django.utils.log.RequireDebugTrue'},
            },
            'formatters': {
                'simple': {
                    'format': '{levelname} {asctime} {name}:{lineno} - {message}',
                    'style': '{',
                },
            },
            'handlers': {
                'console': {
                    'formatter': 'simple',
                    'class': 'logging.StreamHandler',
                    'level': 'DEBUG',
                    'filters': ['require_debug_true'],
                },
            },
            'loggers': {
                '': {'handlers': ['console'], 'level': 'DEBUG', 'propagate': True},
                'django': {'level': 'ERROR', 'handlers': ['console'], 'propagate': False},
            },
        },

        'AUTH_PASSWORD_VALIDATORS': [
            {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
            {
                'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
                'OPTIONS': {'min_length': 9},
            },
            {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
            {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
        ],

        'MESSAGE_TAGS': {messages.ERROR: 'danger'},
    }

    # Tests create and drop `test_<NAME>` on whatever server is configured. That used to be
    # harmless: the branch here swapped in SQLite, and Django substitutes an in-memory
    # database whatever NAME says. On PostgreSQL it is a real server, possibly a deployment's,
    # and the old branch cannot protect anything because there is nothing to swap to.
    #
    # So the guard is stated instead of implied. MUTINT_DB_MANAGED is set only by the entry
    # script, and only for a cluster it manages under env/ -- so running the suite against
    # somebody else's server has to be asked for in as many words.
    if 'test' in sys.argv:
        if (os.environ.get('MUTINT_DB_MANAGED') != '1'
                and os.environ.get('MUTINT_ALLOW_REMOTE_TESTS') != '1'):
            raise ImproperlyConfigured(
                "Refusing to run tests against a database this checkout does not manage: "
                "they create and drop test_%s on it. Run them through ./mutint (or "
                "./aledb), which starts a local cluster under env/. Set "
                "MUTINT_ALLOW_REMOTE_TESTS=1 if you really mean this server."
                % settings['DATABASES']['default']['NAME'])

    # Laid over last, so hosted mode decides what it exists to decide. The security
    # middleware pair is installed either way; whitenoise only when hosted.
    settings.update(hosted_settings)
    # The console handler above speaks only while DEBUG is on, so a served site logged
    # nothing: not a 500's traceback, not a refused sign-in. Hosted, warnings and errors go
    # to stderr, which is the journal under systemd.
    if hosted_settings['MUTINT_HOSTED']:
        logging_config = settings['LOGGING']
        logging_config['handlers']['hosted'] = {
            'formatter': 'simple', 'class': 'logging.StreamHandler', 'level': 'WARNING'}
        for name in ('', 'django'):
            logging_config['loggers'][name]['handlers'].append('hosted')
    settings['MIDDLEWARE'] = _hosted.add_middleware(
        settings['MIDDLEWARE'], hosted_settings['MUTINT_HOSTED'])

    # Where `./mutint backup` sends the database and the store: an rclone remote, named in
    # data/site.env, and how many dumps to keep there. No remote means dumps stay in
    # data/backups and nothing leaves the machine. See mutint_common/backup.py.
    # Which guards run. Absent means "on when hosted"; `MUTINT_GUARDS_OFF=a,b` in the
    # environment turns those off. A project adds to this dict to configure one.
    from mutint_common import guard_registry as _guards
    settings['MUTINT_GUARDS'] = _guards.off_from_environment(os.environ)
    # Django admin, on unless a server says MUTINT_ADMIN=0.
    settings['MUTINT_ADMIN'] = os.environ.get('MUTINT_ADMIN', '1').strip().lower() not in (
        '0', 'false', 'no', 'off')

    from mutint_common import backup as _backup
    settings['MUTINT_BACKUP'] = _backup.settings_from(os.environ)

    return settings
