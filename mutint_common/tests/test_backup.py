"""Backups: which dumps are kept, what is sent where, and what a failure leaves behind.
See mutint_common/backup.py. Nothing here runs pg_dump or rclone."""

import datetime
import os
import tempfile
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings

from mutint_common import backup


def _name(year, month, day, hour=3):
    return 'mutint-%04d%02d%02d-%02d0000.dump' % (year, month, day, hour)


class KeepRuleTestCase(SimpleTestCase):

    def test_the_keep_setting(self):
        self.assertEqual({'daily': 3, 'weekly': 2, 'monthly': 1}, backup.parse_keep('3,2,1'))
        for bad in ('', 'x', '1,2', '0,0,0', '-1,2,3'):
            self.assertEqual(backup.DEFAULT_KEEP, backup.parse_keep(bad))

    def test_daily_weekly_and_monthly(self):
        start = datetime.date(2026, 1, 1)
        names = [_name(*(start + datetime.timedelta(days=n)).timetuple()[:3])
                 for n in range(120)]
        kept = backup.to_keep(names, {'daily': 7, 'weekly': 4, 'monthly': 12})
        newest = sorted(names)[-7:]
        self.assertTrue(set(newest) <= kept)
        # One a month for January to April, the newest of each.
        for month, last in ((1, 31), (2, 28), (3, 31)):
            self.assertIn(_name(2026, month, last), kept)
        self.assertLess(len(kept), 16)
        self.assertNotIn(_name(2026, 1, 15), kept)

    def test_the_newest_of_a_day_is_the_one_kept(self):
        names = [_name(2026, 5, 1, 3), _name(2026, 5, 1, 9)]
        self.assertEqual({_name(2026, 5, 1, 9)},
                         backup.to_keep(names, {'daily': 1, 'weekly': 0, 'monthly': 0}))

    def test_a_gap_does_not_prune_history(self):
        """Counted over the days that have a dump, not the calendar."""
        names = [_name(2026, 1, day) for day in (1, 2, 3)]
        self.assertEqual(set(names),
                         backup.to_keep(names, {'daily': 3, 'weekly': 0, 'monthly': 0}))

    def test_other_files_are_never_named(self):
        names = ['pre-main-20260101-030000.sql', 'mine.dump', _name(2026, 1, 1)]
        self.assertEqual({_name(2026, 1, 1)}, backup.to_keep(names, backup.DEFAULT_KEEP))


class RunTestCase(SimpleTestCase):

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.now = datetime.datetime(2026, 6, 1, 3, 0, 0)

    def _dump(self, root, now=None):
        directory = os.path.join(root, backup.BACKUP_DIR)
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, 'mutint-%s.dump' % backup.stamp(now))
        with open(path, 'w') as handle:
            handle.write('dump')
        return path

    @override_settings(MUTINT_BACKUP={'remote': '', 'keep': backup.DEFAULT_KEEP})
    def test_with_no_remote_it_dumps_and_says_nothing_left(self):
        with mock.patch.object(backup, 'dump', self._dump), \
                mock.patch.object(backup, 'send') as send:
            result = backup.run(self.root, now=self.now)
        send.assert_not_called()
        self.assertFalse(result['sent'])
        self.assertTrue(os.path.isfile(result['dump']))
        self.assertEqual('local', backup.status(self.root, now=self.now)['state'])

    @override_settings(MUTINT_BACKUP={'remote': 'backup:aledb', 'keep': backup.DEFAULT_KEEP})
    def test_with_a_remote_it_sends_and_records_it(self):
        with mock.patch.object(backup, 'dump', self._dump), \
                mock.patch.object(backup, 'send', return_value=['Sent.']) as send:
            backup.run(self.root, now=self.now)
        self.assertEqual('backup:aledb', send.call_args[0][2])
        state = backup.status(self.root, now=self.now)
        self.assertEqual('ok', state['state'])
        self.assertIn('backup:aledb', state['detail'])
        later = self.now + datetime.timedelta(days=3)
        self.assertEqual('stale', backup.status(self.root, now=later)['state'])

    @override_settings(MUTINT_BACKUP={'remote': 'backup:aledb', 'keep': backup.DEFAULT_KEEP})
    def test_a_failure_is_recorded_and_raised(self):
        with mock.patch.object(backup, 'dump', self._dump), \
                mock.patch.object(backup, 'send', side_effect=backup.BackupError('no route')):
            with self.assertRaises(backup.BackupError):
                backup.run(self.root, now=self.now)
        state = backup.status(self.root, now=self.now)
        self.assertEqual('failed', state['state'])
        self.assertIn('no route', state['detail'])

    @override_settings(MUTINT_BACKUP={'remote': 'backup:aledb', 'keep': backup.DEFAULT_KEEP})
    def test_a_dry_run_writes_nothing(self):
        with mock.patch.object(backup, 'dump') as dump, mock.patch.object(backup, 'send') as send:
            backup.run(self.root, dry_run=True, now=self.now)
        dump.assert_not_called()
        send.assert_not_called()
        self.assertEqual('never', backup.status(self.root, now=self.now)['state'])

    @override_settings(MUTINT_BACKUP={'remote': '', 'keep': {'daily': 1, 'weekly': 0,
                                                             'monthly': 0}})
    def test_old_dumps_here_are_pruned_and_other_files_left(self):
        directory = os.path.join(self.root, backup.BACKUP_DIR)
        os.makedirs(directory)
        for name in (_name(2026, 5, 1), 'pre-main-20260501-030000.sql', 'mine.dump'):
            open(os.path.join(directory, name), 'w').close()
        with mock.patch.object(backup, 'dump', self._dump):
            backup.run(self.root, now=self.now)
        self.assertEqual(['mine.dump', 'mutint-20260601-030000.dump',
                          'pre-main-20260501-030000.sql'], sorted(os.listdir(directory)))


class SendTestCase(SimpleTestCase):

    def test_the_store_is_synced_with_its_changes_kept_aside(self):
        store = tempfile.mkdtemp()
        calls = []

        def run(argv, env=None, what=None):
            calls.append(argv)
            return _name(2020, 1, 1) + '\n' + _name(2026, 6, 1) + '\nnotes.txt\n'

        keep = {'daily': 1, 'weekly': 0, 'monthly': 0}
        with override_settings(MUTINT_STORE_DIR=store), \
                mock.patch.object(backup, '_run', run), \
                mock.patch.object(backup, '_rclone', return_value='rclone'):
            done = backup.send('/srv/x', '/srv/x/data/backups/' + _name(2026, 6, 1),
                               'backup:aledb/', keep, '20260601-030000')
        copy, sync, listing, delete = calls
        self.assertEqual(['rclone', 'copy', '/srv/x/data/backups/' + _name(2026, 6, 1),
                          'backup:aledb/db'], copy)
        self.assertEqual(['rclone', 'sync', store, 'backup:aledb/store', '--backup-dir',
                          'backup:aledb/store-changed/20260601-030000',
                          '--exclude', '/staging/**'], sync)
        # Only a dump of ours that the rule let go is deleted there; notes.txt is not ours.
        self.assertEqual(['rclone', 'deletefile', 'backup:aledb/db/' + _name(2020, 1, 1)],
                         delete)
        self.assertEqual(3, len(done))


class CommandTestCase(SimpleTestCase):

    def test_restore_wants_yes_and_a_dump_of_ours(self):
        root = tempfile.mkdtemp()
        with mock.patch('mutint_common.management.commands.restore.project_root',
                        return_value=root):
            with self.assertRaisesMessage(CommandError, 'not a backup this command made'):
                call_command('restore', 'pre-main-20260101-030000.sql', '--yes')
            with self.assertRaisesMessage(CommandError, '--yes'):
                call_command('restore', _name(2026, 6, 1))
            with self.assertRaisesMessage(CommandError, 'no backup to restore'):
                call_command('restore', '--yes')

    def test_restore_refuses_while_the_database_is_in_use(self):
        root = tempfile.mkdtemp()
        with mock.patch('mutint_common.management.commands.restore.project_root',
                        return_value=root), \
                mock.patch.object(backup, 'other_connections', return_value=2), \
                mock.patch.object(backup, 'restore') as restore, \
                mock.patch('mutint_common.management.commands.restore.connections'):
            with self.assertRaisesMessage(CommandError, 'in use'):
                call_command('restore', _name(2026, 6, 1), '--yes')
        restore.assert_not_called()

    def test_nightly_runs_every_step_and_fails_if_one_did(self):
        ran = []

        def fake(name, *args, **kwargs):
            ran.append(name)
            if name == 'reap_uploads':
                raise CommandError('disk')

        with mock.patch('mutint_common.management.commands.nightly.call_command', fake):
            with self.assertRaisesMessage(CommandError, 'Abandoned uploads'):
                call_command('nightly', stdout=StringIO(), stderr=StringIO())
        self.assertEqual(['clearsessions', 'unlock', 'security', 'traffic', 'reap_uploads', 'reap_jobs', 'backup'], ran)
