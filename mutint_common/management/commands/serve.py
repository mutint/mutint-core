"""`./mutint serve`: run this installation for other people.

`start` is one person's own machine: Django's development server on loopback, debug on, a
browser opened, an `admin` / `admin` account made and signed in. This is the same
installation as a site -- a production server (gunicorn), debug off, hosted mode's settings
(`mutint_common/hosted.py`), no account invented and no browser. What the two share they
share by this command subclassing that one: the migration guard, the migrate, the worker pool
under its deadman supervisor, and the restart `/update/` asks for.

**It listens on loopback, for a reverse proxy on the same machine to forward to.** The proxy
ends TLS and absorbs slow connections, which a Python process cannot afford to; `--host` is
for a server whose proxy is elsewhere. `docs/using/hosting.md` has the proxy's configuration
and the systemd unit.

**The process tree is `start`'s with gunicorn where the reloader's child was.** This process
is what the entry script became: it owns the cluster, arms the restart and holds the
deadman pipe. gunicorn's master is its child and the requests are served by the master's
workers, so a view asking for a restart cannot find this process by walking up one level
as it can under `runserver` -- `MUTINT_SERVER_PID` in the environment names it.
"""

import os
import subprocess
import sys

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError

from mutint_common import hosted
from mutint_common.management.commands import start
from mutint_update import restart

#: Seconds a request may take before gunicorn kills the worker serving it. Long enough for
#: an archive of a large experiment; the limit exists so that a request which never
#: finishes costs one worker for two minutes and not for ever.
REQUEST_TIMEOUT_SECONDS = 120

#: How long gunicorn's workers get to finish what they are serving when asked to stop.
GRACEFUL_SECONDS = 20

#: Threads per web process. Most requests wait on the database, so threads are what let a
#: slow download share a process with a page load.
THREADS = 4

#: A web process is replaced after this many requests, give or take, so a leak is bounded.
MAX_REQUESTS = 2000

MAX_WEB_PROCESSES = 8


def default_web_processes():
    """One per core, between two and four: enough that a slow request does not hold the
    site, few enough to fit beside the background workers on the same machine."""
    return max(2, min(4, os.cpu_count() or 2))


def gunicorn_argv(host, port, processes, project_dir):
    """The server's command line. `-m gunicorn` under this interpreter, so it is the venv's
    own; `--pythonpath` because the `config` package is found beside the entry script, which
    is on this process's path only because the script was run from there."""
    return [
        sys.executable, '-m', 'gunicorn', 'config.wsgi:application',
        '--bind', '%s:%d' % (host, port),
        '--workers', str(processes),
        '--worker-class', 'gthread',
        '--threads', str(THREADS),
        '--timeout', str(REQUEST_TIMEOUT_SECONDS),
        '--graceful-timeout', str(GRACEFUL_SECONDS),
        '--max-requests', str(MAX_REQUESTS),
        '--max-requests-jitter', str(MAX_REQUESTS // 10),
        '--access-logfile', '-',
        # gunicorn 25 and later open a control socket at ~/.gunicorn/gunicorn.ctl by default:
        # one path for every installation run by this account, and a second way to stop the
        # server that this command does not know about.
        '--no-control-socket',
        '--pythonpath', project_dir,
        '--chdir', project_dir,
    ]


def _stop(process):
    """Stop gunicorn and wait for it: SIGTERM is its graceful shutdown. Never raises."""
    try:
        if process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=GRACEFUL_SECONDS + 5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass


class Command(start.Command):
    help = 'Run this installation for other people: a production server in hosted mode'

    def add_arguments(self, parser):
        super().add_arguments(parser)
        parser.add_argument(
            '--host', default=start.HOST,
            help='The address to listen on (default: %(default)s, for a reverse proxy on '
                 'this machine).')
        parser.add_argument(
            '--web-processes', type=int, default=None,
            help='How many server processes to run (default: one per core, 2 to 4).')

    def handle(self, *args, **options):
        if not hosted.is_hosted():
            # `cli.manage()` exports MUTINT_HOSTED before settings load; reaching here
            # without it means this was run some other way, and would serve unhardened.
            raise CommandError('`serve` must be run through the entry script (./%s serve).'
                               % os.path.basename(start._entry_script()))

        host = options.get('host') or start.HOST
        port = options.get('port') or start.DEFAULT_PORT
        processes = options.get('web_processes') or default_web_processes()
        processes = max(1, min(MAX_WEB_PROCESSES, processes))

        restarted = start._asked_for_this_restart()
        problem = start.port_problem(
            port, wait=start.RESTART_PORT_WAIT_SECONDS if restarted else 0,
            host=host, verb='serve')
        if problem:
            raise CommandError(problem)

        from django.db import connection

        from mutint_common import migration_guard
        refusal = migration_guard.check(connection)
        if refusal:
            raise CommandError(refusal)
        call_command('migrate', '--run-syncdb')
        call_command('collectstatic', '--noinput', verbosity=0)
        # Rows of sessions that have expired; nothing else ever removes one.
        call_command('clearsessions')

        # Before anything is spawned, so every child inherits it. See the module docstring.
        os.environ[restart.SERVER_PID_ENV] = str(os.getpid())
        # How many requests can be served at once, for the `work_limits` guard, which
        # keeps half of them free of costly pages.
        os.environ['MUTINT_WEB_THREADS'] = str(processes * THREADS)
        # Before the workers, for the reason `start` gives: atexit is LIFO.
        restart.arm()
        worker = self._start_worker(options.get('no_worker'), options.get('workers'))

        self._banner(host, port, processes, worker)
        # Under systemd stdout is a pipe and block-buffered; gunicorn writes to the same
        # journal unbuffered, and would otherwise appear above the banner that precedes it.
        self.stdout.flush()

        project_dir = os.path.dirname(start._entry_script())
        process = subprocess.Popen(gunicorn_argv(host, port, processes, project_dir))
        try:
            code = process.wait()
        finally:
            # Ctrl-C, SIGTERM and the restart signal all arrive here as an exception in
            # `wait`; the workers' hook and the restart's run from atexit after this.
            _stop(process)
        if code:
            raise CommandError('The server stopped (status %s).' % code)

    def _banner(self, host, port, processes, worker):
        write = self.stdout.write
        names = hosted.public_hosts(settings.ALLOWED_HOSTS)
        write('\nServing %s on %s:%d (%d processes, %d threads each).'
              % (', '.join(names), host, port, processes, THREADS))
        if settings.MUTINT_HTTPS:
            write('  Expecting HTTPS from %d reverse prox%s in front; plain HTTP is redirected.'
                  % (settings.MUTINT_TRUSTED_PROXIES,
                     'y' if settings.MUTINT_TRUSTED_PROXIES == 1 else 'ies'))
        else:
            write('  MUTINT_HTTPS is off: sign-in and sessions travel unencrypted.')
        if worker is not None:
            write('  %d background worker%s running.' % (worker[1], '' if worker[1] == 1 else 's'))
        else:
            write('  No background worker: queued work will not run.')

        from django.contrib.auth import get_user_model
        if not get_user_model().objects.filter(is_superuser=True, is_active=True).exists():
            write('  There is no administrator account. Make one with:\n    %s createsuperuser'
                  % start._command_name())
        write('  `%s security` reports how this installation is protected.\n'
              % start._command_name())
