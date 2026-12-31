"""Backups: the database and the file store, on another machine, taken on a schedule.

An installation holds two things nothing else can rebuild: the database, and the file store
(`MUTINT_STORE_DIR`: references, alignments, reports, and where a site releases versions,
the kept archive of each). Before this the only backup was the dump `update.backup` takes
before an update, into `data/backups` on the same disk as the database it protects, and the
store was never copied at all.

`./mutint backup` does three things, and each is useful without the next:

1. **Dumps the database** to `data/backups/mutint-<stamp>.dump`, in `pg_dump`'s custom
   format: one compressed file, restored by `pg_restore` onto any newer PostgreSQL.
2. **Sends it to the remote** with rclone, and removes dumps there that the keep rule has
   let go.
3. **Syncs the store to the remote**, so only files that are new or changed travel. A file
   deleted or changed here is not deleted there: rclone moves the remote's copy into a
   folder named for this run (`--backup-dir`), so a mistake on the server, or somebody who
   has taken the server over, cannot erase what was backed up yesterday by syncing.

**The remote is a name from the machine's own rclone configuration** (`rclone config`), set
as `MUTINT_BACKUP_REMOTE=backup:aledb` in `data/site.env`. No credential is in any setting
of this installation: the key that reaches the other machine belongs to rclone. With no
remote, step 1 still runs and nothing leaves the machine.

**What protects the backups is on the other machine, not here.** This installation pushes,
so whoever controls it can reach what it has pushed. The other machine should take its own
snapshots of the backup folder, which the account used here cannot remove; then an
overwritten or deleted backup is still in an earlier snapshot. `docs/using/backups.md` says
so, and what to do where there are no snapshots.

**What is not sent**: `data/secret_key` and `data/site.env`. A restored site with a new key
signs everybody out once, which is the right outcome if the key went with a lost machine;
`site.env` may hold an NCBI key and is ten lines an operator keeps a copy of.

This module is imported by `base_settings` for `settings_from`, so nothing at module level
may touch `django.conf.settings`.
"""

import datetime
import json
import os
import re
import shutil
import subprocess

BACKUP_DIR = os.path.join('data', 'backups')
STATE_FILE = os.path.join('data', 'backup.json')

#: The shape this module writes and the only shape it prunes. `update.backup`'s dumps are
#: `pre-<ref>-<stamp>.sql` and are that module's to prune; anything else is the operator's.
DUMP_NAME = re.compile(r'^mutint-(\d{8})-(\d{6})\.dump$')

DEFAULT_KEEP = {'daily': 7, 'weekly': 4, 'monthly': 12}

#: Folders of the remote. `changed` holds one folder per run, of the store files that run
#: replaced or removed.
REMOTE_DUMPS = 'db'
REMOTE_STORE = 'store'
REMOTE_CHANGED = 'store-changed'

#: Uploads in flight: half-written, reaped within a day, and of no use to a restore.
STORE_EXCLUDES = ('/staging/**',)

#: Older than this and `./mutint security` warns: two missed nightly runs.
STALE_AFTER = datetime.timedelta(days=2)


class BackupError(Exception):
    """A backup or restore could not be done, and the message says why."""


# --- settings --------------------------------------------------------------------------------


def parse_keep(text):
    """`"7,4,12"` as daily, weekly and monthly counts; the default for anything else."""
    try:
        daily, weekly, monthly = [int(part) for part in str(text).split(',')]
    except (TypeError, ValueError):
        return dict(DEFAULT_KEEP)
    if min(daily, weekly, monthly) < 0 or daily + weekly + monthly == 0:
        return dict(DEFAULT_KEEP)
    return {'daily': daily, 'weekly': weekly, 'monthly': monthly}


def settings_from(environ):
    """The `MUTINT_BACKUP` setting, from `MUTINT_BACKUP_REMOTE` and `MUTINT_BACKUP_KEEP`."""
    return {
        'remote': environ.get('MUTINT_BACKUP_REMOTE', '').strip(),
        'keep': parse_keep(environ.get('MUTINT_BACKUP_KEEP', '')),
    }


def configured():
    from django.conf import settings
    chosen = getattr(settings, 'MUTINT_BACKUP', None) or {}
    return {'remote': chosen.get('remote') or '',
            'keep': chosen.get('keep') or dict(DEFAULT_KEEP)}


# --- which dumps to keep ---------------------------------------------------------------------


def dump_time(name):
    """When a dump was taken, from its name; None for a file that is not one of ours."""
    match = DUMP_NAME.match(name)
    if not match:
        return None
    try:
        return datetime.datetime.strptime(match.group(1) + match.group(2), '%Y%m%d%H%M%S')
    except ValueError:
        return None


def to_keep(names, keep):
    """The dumps among `names` the rule keeps: the newest of each of the last `daily` days
    that have one, of each of the last `weekly` ISO weeks, and of each of the last `monthly`
    months. Counted over the days, weeks and months that *have* a dump, so a server that
    was off for a fortnight does not come back to find its history pruned to nothing.

    Names that are not dumps are never in the answer and never deleted by its callers.
    """
    dated = sorted(((dump_time(name), name) for name in names if dump_time(name)),
                   reverse=True)
    kept = set()
    for count, bucket in ((keep.get('daily', 0), lambda t: t.date()),
                          (keep.get('weekly', 0), lambda t: tuple(t.isocalendar())[:2]),
                          (keep.get('monthly', 0), lambda t: (t.year, t.month))):
        seen = []
        for taken, name in dated:
            key = bucket(taken)
            if key in seen:
                continue
            if len(seen) >= count:
                break
            seen.append(key)
            kept.add(name)
    return kept


# --- state -----------------------------------------------------------------------------------


def read_state(root):
    try:
        with open(os.path.join(root, STATE_FILE), encoding='utf-8') as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _write_state(root, state):
    path = os.path.join(root, STATE_FILE)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    partial = path + '.partial'
    with open(partial, 'w', encoding='utf-8') as handle:
        json.dump(state, handle, indent=2, sort_keys=True)
    os.replace(partial, path)


def status(root, now=None):
    """What `./mutint security` and the Security page say about backups:
    `{'state': 'ok' | 'stale' | 'failed' | 'never' | 'local', 'detail': sentence}`."""
    now = now or datetime.datetime.now()
    state = read_state(root) if root else {}
    remote = configured()['remote']
    last = state.get('last_success')
    try:
        taken = datetime.datetime.fromisoformat(last) if last else None
    except ValueError:
        taken = None
    if state.get('last_error') and (not taken or state.get('last_attempt', '') > (last or '')):
        return {'state': 'failed',
                'detail': 'The last backup failed: %s' % state['last_error']}
    if taken is None:
        return {'state': 'never', 'detail': 'No backup has been taken.'}
    when = taken.strftime('%Y-%m-%d %H:%M')
    if now - taken > STALE_AFTER:
        return {'state': 'stale', 'detail': 'The last backup was %s.' % when}
    if not remote or not state.get('sent'):
        return {'state': 'local',
                'detail': 'Last backup %s, kept on this machine only: no remote is set.' % when}
    return {'state': 'ok', 'detail': 'Last backup %s, sent to %s.' % (when, remote)}


# --- the pieces ------------------------------------------------------------------------------


def _database():
    from django.conf import settings
    return settings.DATABASES['default']


def _pg_binary(root, name):
    """`env/postgres/bin/<name>`, the one that matches the managed server, else PATH's."""
    managed = os.path.join(root, 'env', 'postgres', 'bin', name)
    if os.path.isfile(managed):
        return managed
    found = shutil.which(name)
    if not found:
        raise BackupError('%s was not found: it comes with PostgreSQL.' % name)
    return found


def _pg_args(database, name=None):
    args = []
    if database.get('HOST'):
        args += ['-h', database['HOST']]
    if database.get('PORT'):
        args += ['-p', str(database['PORT'])]
    if database.get('USER'):
        args += ['-U', database['USER']]
    return args + ['-d', name or database['NAME']]


def _pg_env(database):
    env = dict(os.environ)
    if database.get('PASSWORD'):
        env['PGPASSWORD'] = database['PASSWORD']
    return env


def _run(argv, env=None, what=None):
    completed = subprocess.run(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if completed.returncode != 0:
        words = completed.stderr.decode('utf-8', 'replace').strip().splitlines()
        raise BackupError('%s failed: %s' % (what or os.path.basename(argv[0]),
                                             words[-1] if words else 'no message'))
    return completed.stdout.decode('utf-8', 'replace')


def _rclone():
    from mutint_common.tools import tool_path
    path = tool_path('rclone')
    if not path:
        raise BackupError('rclone is not installed: run the entry script\'s `install`.')
    return path


def _remote(remote, *parts):
    return '/'.join([remote.rstrip('/')] + list(parts))


def stamp(now=None):
    return (now or datetime.datetime.now()).strftime('%Y%m%d-%H%M%S')


def dump(root, now=None):
    """Dump the database into `data/backups`, returning the path. A dump that fails leaves
    no file behind."""
    database = _database()
    directory = os.path.join(root, BACKUP_DIR)
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, 'mutint-%s.dump' % stamp(now))
    try:
        _run([_pg_binary(root, 'pg_dump'), '--format=custom', '--no-owner', '--file', path]
             + _pg_args(database), env=_pg_env(database), what='pg_dump')
    except BackupError:
        if os.path.exists(path):
            os.remove(path)
        raise
    return path


def prune_local(root, keep):
    """Delete the dumps in `data/backups` the rule has let go. Returns their names."""
    directory = os.path.join(root, BACKUP_DIR)
    try:
        names = [name for name in os.listdir(directory) if dump_time(name)]
    except OSError:
        return []
    removed = []
    for name in sorted(set(names) - to_keep(names, keep)):
        try:
            os.remove(os.path.join(directory, name))
            removed.append(name)
        except OSError:
            pass
    return removed


def remote_dumps(remote):
    listing = _run([_rclone(), 'lsf', '--files-only', _remote(remote, REMOTE_DUMPS)],
                   what='Listing the remote')
    return [name.strip() for name in listing.splitlines() if dump_time(name.strip())]


def send(root, path, remote, keep, when, dry_run=False):
    """Send one dump and the store to the remote. Returns what it did, as sentences."""
    from django.conf import settings
    rclone = _rclone()
    flags = ['--dry-run'] if dry_run else []
    done = []

    _run([rclone, 'copy', path, _remote(remote, REMOTE_DUMPS)] + flags,
         what='Sending the database dump')
    done.append('Sent %s to %s.' % (os.path.basename(path), _remote(remote, REMOTE_DUMPS)))

    store = settings.MUTINT_STORE_DIR
    if os.path.isdir(store):
        argv = [rclone, 'sync', store, _remote(remote, REMOTE_STORE),
                '--backup-dir', _remote(remote, REMOTE_CHANGED, when)] + flags
        for pattern in STORE_EXCLUDES:
            argv += ['--exclude', pattern]
        _run(argv, what='Sending the file store')
        done.append('Synced the file store to %s.' % _remote(remote, REMOTE_STORE))

    try:
        names = remote_dumps(remote)
    except BackupError:
        names = []                       # a remote that cannot be listed is not pruned
    for name in sorted(set(names) - to_keep(names, keep)):
        if not dry_run:
            _run([rclone, 'deletefile', _remote(remote, REMOTE_DUMPS, name)],
                 what='Pruning the remote')
        done.append('Removed %s from the remote.' % name)
    return done


def run(root, send_it=True, dry_run=False, now=None):
    """Take a backup. Returns `{'dump': path, 'sent': bool, 'done': [sentences]}`.

    Raises `BackupError` on failure, having recorded it: the state file is what the Security
    page reads, and a nightly run nobody is watching must leave its failure somewhere.
    """
    now = now or datetime.datetime.now()
    chosen = configured()
    remote = chosen['remote'] if send_it else ''
    attempt = now.isoformat(timespec='seconds')
    state = read_state(root)
    done = []
    try:
        if dry_run:
            path = os.path.join(root, BACKUP_DIR, 'mutint-%s.dump' % stamp(now))
            done.append('Would dump the database to %s.' % path)
        else:
            path = dump(root, now)
            done.append('Dumped the database to %s (%s).' % (path, _size(path)))
        if remote and not dry_run:
            done += send(root, path, remote, chosen['keep'], stamp(now))
        elif remote:
            done.append('Would send it and the file store to %s.' % remote)
        else:
            done.append('No remote is set (MUTINT_BACKUP_REMOTE), so nothing left this machine.')
        if not dry_run:
            for name in prune_local(root, chosen['keep']):
                done.append('Removed %s from this machine.' % name)
    except BackupError as error:
        if not dry_run:
            state.update({'last_attempt': attempt, 'last_error': str(error)})
            _write_state(root, state)
        raise
    if not dry_run:
        state.update({'last_attempt': attempt, 'last_success': attempt, 'last_error': None,
                      'dump': os.path.basename(path), 'sent': bool(remote),
                      'remote': remote or None})
        _write_state(root, state)
    return {'dump': path, 'sent': bool(remote), 'done': done}


def _size(path):
    size = float(os.path.getsize(path))
    for unit in ('bytes', 'KB', 'MB', 'GB'):
        if size < 1024 or unit == 'GB':
            return ('%d %s' if unit == 'bytes' else '%.1f %s') % (size, unit)
        size /= 1024


# --- restoring -------------------------------------------------------------------------------


def available(root, remote=None):
    """The dumps that can be restored, newest first, as `(name, where)`: on the remote
    where one is set and can be listed, else on this machine."""
    found = {}
    try:
        for name in os.listdir(os.path.join(root, BACKUP_DIR)):
            if dump_time(name):
                found[name] = 'here'
    except OSError:
        pass
    if remote:
        for name in remote_dumps(remote):
            found[name] = 'remote' if name not in found else 'here and remote'
    return sorted(found.items(), reverse=True)


def other_connections(root):
    """How many other sessions are using the database: a running site or worker."""
    database = _database()
    answer = _run([_pg_binary(root, 'psql'), '-At', '-c',
                   "SELECT count(*) FROM pg_stat_activity WHERE datname = '%s' "
                   "AND pid <> pg_backend_pid()" % database['NAME'].replace("'", "''")]
                  + _pg_args(database, 'postgres'), env=_pg_env(database), what='psql')
    try:
        return int(answer.strip())
    except ValueError:
        return 0


def restore(root, name, remote=None, with_store=True):
    """Replace this installation's database, and its store, with a backup's.

    The database is dropped and created afresh and the dump restored into it, so nothing of
    what was there survives: a table a newer version added would otherwise outlive a dump
    that does not know it and break the next migrate. The store is *copied* from the
    remote, over what is here; files here that the backup does not have are left alone.

    Returns sentences. The caller has asked for confirmation and closed its own connection.
    """
    database = _database()
    directory = os.path.join(root, BACKUP_DIR)
    path = os.path.join(directory, name)
    done = []
    if not os.path.isfile(path):
        if not remote:
            raise BackupError('%s is not in %s, and no remote is set to fetch it from.'
                              % (name, directory))
        os.makedirs(directory, exist_ok=True)
        _run([_rclone(), 'copy', _remote(remote, REMOTE_DUMPS, name), directory],
             what='Fetching the dump')
        if not os.path.isfile(path):
            raise BackupError('%s is not on the remote.' % name)
        done.append('Fetched %s from %s.' % (name, remote))

    env = _pg_env(database)
    maintenance = _pg_args(database, 'postgres')[:-2]
    _run([_pg_binary(root, 'dropdb'), '--if-exists', '--force'] + maintenance
         + [database['NAME']], env=env, what='Dropping the database')
    _run([_pg_binary(root, 'createdb')] + maintenance + [database['NAME']], env=env,
         what='Creating the database')
    _run([_pg_binary(root, 'pg_restore'), '--no-owner', '--exit-on-error']
         + _pg_args(database) + [path], env=env, what='pg_restore')
    done.append('Restored the database from %s.' % name)

    if with_store and remote:
        from django.conf import settings
        store = settings.MUTINT_STORE_DIR
        os.makedirs(store, exist_ok=True)
        _run([_rclone(), 'copy', _remote(remote, REMOTE_STORE), store],
             what='Fetching the file store')
        done.append('Copied the file store from %s.' % _remote(remote, REMOTE_STORE))
    elif with_store:
        done.append('No remote is set, so the file store was left as it is.')
    return done
