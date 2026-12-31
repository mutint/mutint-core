import argparse
import atexit
import errno
import os
import signal
import socket
import subprocess
import sys
import threading
import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.core.management import call_command

from mutint_common import browser
from mutint_update import restart

# Django's autoreloader does not swap code into the running process -- it
# re-executes the whole command line in a loop (see
# django.utils.autoreload.restart_with_reloader), respawning the child every time
# a watched file changes. So everything in handle() runs again on every reload.
#
# Ungated, that meant each touched file re-ran `migrate --run-syncdb` and popped a
# fresh browser window, which reads as the server rebooting rather than reloading.
# RUN_MAIN is set only in the reloader's child, so its absence marks the launch.
RELOADER_CHILD_ENV = 'RUN_MAIN'

#: How long the worker's process group gets between SIGTERM and SIGKILL at shutdown.
#: Short deliberately -- see mutint_jobs/supervisor.py's GRACE_SECONDS, which owns the reason.
#:
#: **It must stay larger than the supervisor's**, because the two nest: our SIGTERM reaches the
#: supervisor, which stops each of its workers under a grace period of its own before exiting.
#: Equal or smaller and we would SIGKILL the group while the supervisor was still being polite,
#: which is the orphaned-breseq case that grace period exists to avoid. Twice it, plus a
#: second: the supervisor spends at most two grace periods (SIGTERM, then SIGKILL).
WORKER_STOP_GRACE_SECONDS = 11

#: The most workers `--workers` or `MUTINT_WORKERS` may ask for. Nothing here needs a hundred,
#: and the number that matters is the cluster's `max_connections` -- initdb's default 100, which
#: `pg.py` does not tune. A guard against a typo rather than a considered maximum.
MAX_WORKERS = 16

#: Loopback only, whatever the port: `start` is one person's own machine.
HOST = '127.0.0.1'
DEFAULT_PORT = 8000

#: How long a launch /update/ asked for waits for the port. The process it replaced was serving
#: on it a moment ago, and its reloader child may still be on the way out.
RESTART_PORT_WAIT_SECONDS = 10


def port_number(text):
    """argparse's type for `--port`."""
    try:
        port = int(text)
    except ValueError:
        port = 0
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError('%r is not a port number (1 to 65535)' % text)
    return port


def port_problem(port, wait=0, host=HOST, verb='start'):
    """Why this port cannot be served on, as a sentence, or None when it can.

    Binds it the way `runserver` will, SO_REUSEADDR included, so the two agree: a connection
    lingering in TIME_WAIT is not a port in use. `wait` is how many seconds to keep trying
    while something else holds it.
    """
    deadline = time.monotonic() + wait
    while True:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind((host, port))
            return None
        except OSError as error:
            in_use = error.errno == errno.EADDRINUSE
            if in_use and time.monotonic() < deadline:
                time.sleep(0.25)
                continue
            other = port + 1 if port < 65535 else DEFAULT_PORT
            reason = ('is already in use, perhaps by another installation' if in_use
                      else 'cannot be used (%s)' % error.strerror)
            return ('Port %d %s. Choose another with --port, for example:\n  %s %s --port %d'
                    % (port, reason, _command_name(), verb, other if in_use else DEFAULT_PORT))


def is_first_launch():
    return os.environ.get(RELOADER_CHILD_ENV) != 'true'


def _entry_script():
    """The `./mutint` (or `./mutint`) script that invoked us, absolutely."""
    return os.path.abspath(sys.argv[0])


def _command_name():
    return './' + os.path.basename(_entry_script())


def _supervisor_script():
    from mutint_jobs import supervisor
    return os.path.abspath(supervisor.__file__)


def _spawn_worker(count):
    """Start `count` background workers under one deadman supervisor.

    Returns (process, write_fd) -- **one** process and **one** fd however many workers were
    asked for. The pool is N children of that single supervisor, for the reason its own module
    docstring gives: the shutdown order (workers, then group, then cluster) is a global
    invariant that N supervisors would turn into a per-process one. Everything below this line
    is therefore singular on purpose, and a change that made it plural would be the bug.

    Answers None when a worker should not be started, and says why -- see the gates below.

    **The whole point is that the queue actually drains.** Before this, `./mutint start` printed
    a line asking you to run `db_worker` in another terminal, and the observable result was
    four coverage tasks sitting at READY in two dev databases with nothing that would ever
    clear them. A line printed once at startup is not a thing anybody reads on the day it
    matters.

    The refusal this replaces named two real hazards and was right about both:

    - *"runserver re-executes this whole command line on every code change, so a spawned one
      becomes an orphan-management problem."* True, and `is_first_launch()` -- the RUN_MAIN
      gate this module already had for `migrate` -- is the answer. We are the reloader's
      parent; it re-executes only the child, so nothing here runs twice.
    - *"a background worker that dies silently is worse than one you can see."* Also true, and
      not answered by process management at all. Three things answer it: the child's output is
      inherited rather than captured, `_watch_worker` says so when it exits, and `/jobs/` says
      so when work has been waiting with nobody taking it.
    """
    read_fd, write_fd = os.pipe()
    argv = [sys.executable, _supervisor_script(), str(read_fd), _entry_script()]

    # Our own process group, so the supervisor can also clear up the *runserver child* if we
    # are killed outright. `restart_with_reloader` runs it with `subprocess.run`, so it is an
    # ordinary child in this group -- and `kill -9` here orphans it holding the port, which
    # is what makes the next `./mutint start` fail with "That port is already in use". That has
    # always been true and is not this feature's doing, but a deadman that leaves the most
    # annoying orphan of the three behind is only half a deadman.
    #
    # **Passed only when we are the group leader**, and the supervisor checks it again. With
    # job control -- any interactive shell -- the shell puts `./mutint start` in a group of its
    # own, so the group is exactly us and our children. Without it (a script, `sh -c`) we
    # inherit the shell's group, and signalling that would kill the shell. Leadership is the
    # precise test for the difference; when we are not the leader the supervisor is told
    # nothing and the orphan survives, exactly as it does today.
    argv += ["--parent", str(os.getpid())]
    if os.getpgrp() == os.getpid():
        argv += ["--group", str(os.getpgrp())]

    # Passed always, not only when it differs from the supervisor's own default: an explicit
    # number beats two defaults that have to be kept in agreement.
    argv += ["--workers", str(count)]

    # The cluster half of the deadman, armed only when we own the cluster. We can answer that
    # directly: `os.execv` preserved the pid, so this process *is* the owner the entry script
    # recorded. An unowned cluster -- `./mutint db start`, which exists so a server outlives one
    # command -- must be left alone, so we pass nothing and the supervisor touches nothing.
    if os.environ.get('MUTINT_DB_MANAGED') == '1':
        base_dir = os.path.dirname(_entry_script())
        try:
            from mutint_common import pg
            if pg.Cluster(base_dir).owned_by_me():
                argv += ["--pg-dir", base_dir]
        except Exception:
            pass

    # `--no-reload` explicitly, because its default is `settings.DEBUG` and this is a dev
    # server. `db_worker`'s own help says why not: "tasks may not be stopped cleanly". Django's
    # reloader exits from the main thread while the worker loop is a daemon thread, so a saved
    # file guillotines the task in flight -- for a breseq run that leaves a stranded row *and*
    # an orphaned breseq process group nothing will ever signal, because runner.py deliberately
    # put it in a session of its own. The cost of not reloading is that the worker runs the
    # code as of launch, which the banner says out loud.
    #
    # `start_new_session` keeps the terminal's Ctrl-C away from it, so our shutdown hook is the
    # single stopper rather than racing db_worker's own SIGINT handler -- which would otherwise
    # be shutting down gracefully, holding the database open, while the cluster is stopped
    # underneath it.
    #
    # stdout and stderr are deliberately NOT passed: inherited, so the worker's log lines land
    # in this terminal. Capturing them is exactly what "dies silently" means.
    process = subprocess.Popen(argv, pass_fds=(read_fd,), start_new_session=True)
    os.close(read_fd)
    return process, write_fd


def _stop_worker(process, stopping):
    """Signal the supervisor's whole process group. Silent, and never raises.

    `killpg`, not `process.kill()`: the supervisor has every worker as a child in its group, and
    signalling only the leader leaves them running with no parent -- the orphan the old refusal
    was worried about. Same reasoning as mutint-breseq's runner.py.

    **This takes no count and must not grow one.** `start_new_session` made the supervisor a
    group leader and each worker inherits that pgid, so one `killpg` reaches the whole pool in
    one syscall however large it is.
    """
    stopping.set()
    try:
        if process.poll() is not None:
            return
        os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        try:
            process.wait(timeout=WORKER_STOP_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass


def _watch_worker(process, stopping, write):
    """Say so, loudly, when no worker is left.

    Without this a worker that dies three seconds in leaves a terminal that looks entirely
    normal for the next six hours -- which is the state this feature exists to fix,
    reintroduced one level down. The `stopping` flag is what keeps it quiet when *we* are the
    ones ending it, or every Ctrl-C would print it.

    What we watch is the supervisor, which outlives any one worker: with a pool it reports each
    death itself and exits only when the last one has gone. So this fires exactly when the
    sentence below is true, rather than when the pool has merely shrunk.
    """
    code = process.wait()
    if stopping.is_set():
        return
    write("\nThe background workers have stopped (status %s). Queued work will not run until\n"
          "you restart, or run `%s db_worker` in another terminal.\n"
          % (code, os.path.basename(_entry_script())))


def _asked_for_this_restart():
    """Whether /update/'s Restart button is what started this launch.

    Cannot raise: an installation whose `data/` is unreadable should still start, and the cost
    of answering no is a browser window somebody did not need.
    """
    try:
        from mutint_common import update
        root = update.project_root()
        # No root means nothing exported one, which under the entry script cannot happen --
        # and guessing `dirname(sys.argv[0])` would read, and clear, the state file of whatever
        # checkout the process happens to be standing in. Under the test runner that is this
        # repository's own.
        if not root:
            return False
        return update.take_restart_note(root)
    except Exception:
        return False


class Command(BaseCommand):
    help = 'Run migrations, create default admin user, and start the development server'

    def add_arguments(self, parser):
        parser.add_argument(
            '--port', type=port_number, default=DEFAULT_PORT,
            help='The port to serve on, at %s (default: %%(default)s). Give each installation '
                 'its own to run several at once.' % HOST)
        parser.add_argument(
            '--no-worker', action='store_true',
            help='Do not start a background worker alongside the server.')
        parser.add_argument(
            '--workers', type=int, default=None,
            help='How many background workers to start (default: the MUTINT_WORKERS setting). '
                 'Zero is the same as --no-worker.')

    def handle(self, *args, **options):
        # Neither the reloader's child nor a restart needs telling the port again: both re-run
        # this command line, `--port` included.
        port = options.get('port') or DEFAULT_PORT
        url = 'http://%s:%d' % (HOST, port)

        if is_first_launch():
            # Before anything is migrated or spawned: `runserver` would find a taken port only
            # after both, and after the banner and the browser had announced a server that is
            # somebody else's. Not in the reloader's child, whose port is this process's own.
            restarted = _asked_for_this_restart()
            problem = port_problem(port, wait=RESTART_PORT_WAIT_SECONDS if restarted else 0)
            if problem:
                raise CommandError(problem)

            # Before the worker, and not merely tidier: `db_worker`'s loop opens with
            # `DBTaskResult.objects.ready()`, and on a fresh checkout that table does not exist
            # until this runs. A missing relation raises ProgrammingError, which the worker
            # loop does not catch -- it catches OperationalError only -- so a worker started
            # first dies in its first second, on precisely the clone-and-run path this suite is
            # built around. It is also the reason the spawn lives here rather than in the entry
            # script, which has no `migrate` to be after.
            # Before migrating, never after: a database that remembers migrations this
            # checkout no longer ships cannot be migrated forward, and `migrate` would
            # discover that several steps later as a relation-already-exists error naming
            # nothing that explains it. Nobody is standing by when this runs, which is
            # exactly why it has to say so itself. See mutint_common/migration_guard.py.
            from django.db import connection

            from mutint_common import migration_guard
            refusal = migration_guard.check(connection)
            if refusal:
                raise CommandError(refusal)

            call_command('migrate', '--run-syncdb')

            from django.contrib.auth.models import User
            if not User.objects.filter(username='admin').exists():
                User.objects.create_superuser('admin', 'admin@example.com', 'admin')
                self.stdout.write('Created superuser: admin / admin')
            else:
                self.stdout.write('Superuser already exists')

            # Whether the browser about to open lands signed in: the one admin, on this
            # machine, while it is the only account. See mutint_common.auto_login.
            from mutint_common import auto_login
            auto_user = auto_login.lone_admin() if auto_login.enabled() else None

            # **Before the worker, and the order is load-bearing.** `arm()` registers the
            # atexit hook that execs a fresh `./mutint start` over this process when /update/
            # asks for a restart; atexit is LIFO, so registering it before the worker hook
            # means workers stop first and the exec happens before the entry script's cluster
            # hook -- the cluster stays up, under the same owning pid, for the launch that
            # follows. See mutint_update/restart.py.
            restart.arm()

            worker = self._start_worker(options.get('no_worker'), options.get('workers'))

            # **Not on a restart asked for from the page.** Opening a browser is right for
            # somebody who double-clicked an icon, and wrong here: they are already looking at
            # MutInt in a window that is polling for the server to come back, and `open`
            # navigates it to the site root instead -- so pressing Restart on /update/ took
            # them away from the page that said it would reload. See `update.note_restart`.
            no_browser = False
            if not restarted:
                # Which command, and whether there is one, is `mutint_common.browser`'s:
                # `open` here is a Mac's, and under WSL the browser to open is Windows'.
                if browser.browser_command(url) is None:
                    no_browser = True
                else:
                    threading.Timer(1.0, lambda: browser.open_browser(url)).start()

            self.stdout.write(f'\nStarting MutInt at {url}')
            if no_browser:
                self.stdout.write('  No way to open a browser was found on this machine: '
                                  'open that address yourself.')
            if auto_user is not None:
                self.stdout.write(
                    f'  Signed in automatically as {auto_user.username} (the only account).\n'
                    '  Password: admin / admin, for after you log out. Create a second user\n'
                    '  in Django admin to require a password.')
                self.stdout.write(f'  Admin interface: {url}/admin/')
            else:
                self.stdout.write(f'  Admin interface: {url}/admin/  (login: admin / admin)')
            if worker is not None:
                process, count = worker
                if count == 1:
                    self.stdout.write(
                        '  Background worker running (supervisor pid %d): coverage and other\n'
                        '  queued work is derived as it arrives. It runs the code as of now --\n'
                        '  restart to pick up changes to a task. Run more with --workers N or\n'
                        '  the MUTINT_WORKERS setting; none with --no-worker.\n' % process.pid)
                else:
                    # The pid is the supervisor's, and is labelled so: it is not any one
                    # worker's, and it is the number that lets somebody signal the whole pool.
                    self.stdout.write(
                        '  %d background workers running (supervisor pid %d): coverage and other\n'
                        '  queued work is derived as it arrives. They run the code as of now --\n'
                        '  restart to pick up changes to a task. Change how many with\n'
                        '  --workers N or the MUTINT_WORKERS setting; none with --no-worker.\n'
                        % (count, process.pid))
            else:
                # Kept for the case where we did not start one. The symptom of not knowing is a
                # sample that imports perfectly and quietly has no coverage track.
                self.stdout.write(
                    '  No background worker. Queued work will not run until you start one:\n'
                    '  `./mutint db_worker` in another terminal, or `./mutint coverage`.\n')

        call_command('runserver', '%s:%d' % (HOST, port))

    def _worker_count(self, no_worker, asked):
        """How many workers to run: `--no-worker` > `--workers N` > MUTINT_WORKERS > 1.

        **`--no-worker --workers 4` is not an error.** The realistic way to hit it is a shell
        alias carrying one and an environment carrying the other, and a dev server that refuses
        to start over a redundant flag is the wrong trade -- the same posture as the three gates
        below. Nor is a value that is not a number: settings are clamped where they are read,
        because an assembled project can assign MUTINT_WORKERS straight into its own settings
        dict without passing through `base_settings.default_workers`.
        """
        if no_worker:
            return 0
        if asked is None:
            asked = getattr(settings, 'MUTINT_WORKERS', 1)
        try:
            count = int(asked)
        except (TypeError, ValueError):
            self.stdout.write(
                '  MUTINT_WORKERS is not a number (%r); starting one background worker.'
                % (asked,))
            return 1
        if count > MAX_WORKERS:
            self.stdout.write(
                '  Starting %d background workers rather than %d: more than that is a typo\n'
                '  more often than an intention, and the cluster runs at PostgreSQL\'s default\n'
                '  connection limit.' % (MAX_WORKERS, count))
            return MAX_WORKERS
        return max(0, count)

    def _start_worker(self, no_worker, asked=None):
        """Spawn the workers if we should, and arrange for them to die with us.

        Returns `(supervisor process, count)`, or None.

        Three gates, and each refuses quietly with a sentence rather than failing the command:
        a dev server that will not start because a worker could not is the wrong trade.
        """
        count = self._worker_count(no_worker, asked)
        if not count:
            return None
        # Asked through mutint_jobs, which is already the one place in mutint-core that knows
        # which backend is configured. Under ImmediateBackend there is no queue to drain, and
        # `db_worker` would fail its own `valid_backend_name` and die with an argparse error on
        # every launch.
        from mutint_jobs import queue
        if not queue.uses_database_backend():
            self.stdout.write(
                '  Not starting a background worker: TASKS is not the database backend.')
            return None

        try:
            process, _write_fd = _spawn_worker(count)
        except OSError as error:
            self.stdout.write('  Could not start a background worker: %s' % error)
            return None

        # `_write_fd` is deliberately never closed and never stored anywhere that could close
        # it: it is the deadman. Its only copy lives in this process, so the kernel closing it
        # when we die -- however we die, `kill -9` included -- is what tells the supervisor to
        # stop the worker. See mutint_jobs/supervisor.py.
        stopping = threading.Event()

        # Registered here, which puts it *after* the entry script's cluster hook and therefore
        # -- atexit being LIFO -- makes it run *first*. That order is load-bearing: stopping
        # PostgreSQL under a live worker drops its connection mid-task, and `run_task`'s
        # handler then tries to record the failure in the database that has just gone away, so
        # every Ctrl-C would end in a traceback with no apparent cause. It falls out of where
        # the two are registered, so a reorganisation that moves either one breaks it silently.
        atexit.register(_stop_worker, process, stopping)
        threading.Thread(target=_watch_worker, args=(process, stopping, self.stdout.write),
                         daemon=True).start()
        return process, count
