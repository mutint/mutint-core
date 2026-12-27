"""Updating in place, tested without a remote.

`mutint_common/update.py` is loaded by the entry script *before* the venv exists, so it
carries the same three constraints `pg.py` does and they are checked the same way: parseable
on 3.9, no Django import, standard library only. Those failures land on the machines that have
*not* updated yet, and never on the machine of whoever wrote the code.

The rest is the half that matters more than the happy path: what it refuses. This module runs
in the development checkouts of this suite, where applying an update would be vandalism, so
every refusal gets a test against a real temporary repository rather than a mock -- `git
status --porcelain` and `rev-list @{upstream}..HEAD` are the things being trusted, and a mock
of them would only assert that the mock was written to agree.
"""

import ast
import json
import os
import shutil
import subprocess
import tempfile
import time

from unittest import mock

from django.test import TestCase

from mutint_common import update

SOURCE_PATH = update.__file__.replace(".pyc", ".py")

#: Everything the standard library gives us. A name outside this set means the module grew a
#: dependency, which is the failure this whole file exists to catch early.
STDLIB = {"json", "os", "re", "subprocess", "datetime", "importlib"}


class LegacyStateFileTestCase(TestCase):
    """`data/upgrade.json` is where an installation's channel lived under the old name."""

    def setUp(self):
        self.base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.base, True)
        os.makedirs(os.path.join(self.base, "data"))

    def test_the_old_file_is_moved_across_on_first_read(self):
        legacy = os.path.join(self.base, update.LEGACY_STATE_NAME)
        with open(legacy, "w") as handle:
            json.dump({"channel": update.MAIN}, handle)

        self.assertEqual(update.MAIN, update.read_state(self.base)["channel"])
        self.assertFalse(os.path.exists(legacy))
        self.assertTrue(os.path.isfile(os.path.join(self.base, update.STATE_NAME)))

    def test_a_new_file_wins_over_a_leftover_old_one(self):
        with open(os.path.join(self.base, update.STATE_NAME), "w") as handle:
            json.dump({"channel": update.STABLE}, handle)
        with open(os.path.join(self.base, update.LEGACY_STATE_NAME), "w") as handle:
            json.dump({"channel": update.MAIN}, handle)
        self.assertEqual(update.STABLE, update.read_state(self.base)["channel"])


class ParseabilityTestCase(TestCase):
    """Constraints that hold before Python or Django are available."""

    def test_it_parses_on_python_39(self):
        with open(SOURCE_PATH) as handle:
            source = handle.read()

        ast.parse(source, feature_version=(3, 9))

    def test_it_imports_nothing_from_django(self):
        """Loaded before the venv exists. A Django import would fail on the first command
        anybody ran, not at some later and clearer moment."""
        with open(SOURCE_PATH) as handle:
            tree = ast.parse(handle.read())

        imported = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported += [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.append(node.module)

        self.assertEqual([], [name for name in imported if name.split(".")[0] == "django"])

    def test_it_imports_only_the_standard_library(self):
        """`pg.py` gets away with checking Django alone because it imports four obvious
        modules. This one reaches for git, JSON and timestamps, so the temptation to import
        `requests` -- which *is* installed, just not yet -- is real."""
        with open(SOURCE_PATH) as handle:
            tree = ast.parse(handle.read())

        roots = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                roots.add(node.module.split(".")[0])

        self.assertEqual(set(), roots - STDLIB)


class ReadableTimeTestCase(TestCase):
    """`%cI` carries the *committer's* offset; this column carries the reader's clock.

    The zone is pinned here rather than left to the machine, because that is the whole of
    what these assert -- and because CI runs in UTC and this project is developed four hours
    behind it, so a literal expectation would pass in exactly one of the two places.
    """

    def setUp(self):
        self._tz = os.environ.get("TZ")
        self.addCleanup(self._restore_zone)

    def _restore_zone(self):
        if self._tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._tz
        time.tzset()

    def _in_zone(self, zone, iso):
        os.environ["TZ"] = zone
        time.tzset()
        return update.readable_time(iso)

    def test_it_converts_to_the_hosts_zone(self):
        """11:53 at -04:00 is 15:53 in UTC, and ten minutes to one the next morning in
        Tokyo. The same instant, told by the clock the reader is sitting next to."""
        stamp = "2026-09-07T11:53:23-04:00"

        self.assertEqual("2026-09-07 15:53", self._in_zone("UTC", stamp))
        self.assertEqual("2026-09-08 00:53", self._in_zone("Asia/Tokyo", stamp))

    def test_commits_an_hour_apart_read_an_hour_apart(self):
        """The reason for converting rather than printing the offset alongside. These two
        commits are an hour apart; raw, they both say 11:53 and look simultaneous."""
        first = self._in_zone("UTC", "2026-09-07T11:53:00-04:00")
        second = self._in_zone("UTC", "2026-09-07T11:53:00-05:00")

        self.assertEqual("2026-09-07 15:53", first)
        self.assertEqual("2026-09-07 16:53", second)

    def test_the_offset_is_not_shown(self):
        """Converted, it is noise: it describes where the committer was sitting, and the
        reader has to subtract it to answer the question the column is asked."""
        self.assertNotIn("-04:00", self._in_zone("UTC", "2026-09-07T11:53:23-04:00"))

    def test_anything_that_is_not_a_timestamp_comes_back_as_it_came(self):
        """`%cI` is strict ISO 8601. A git that answered otherwise should show its answer
        rather than a mangling of it."""
        for value in ("", "whenever", "2026-09-07"):
            self.assertEqual(value, update.readable_time(value))


class PruneBackupsTestCase(TestCase):
    """`data/backups/` is the one thing under `data/` that grows on its own.

    Each dump is the whole database and the Development channel can update daily, so
    without a cap the backups outgrow what they are backing up. Nothing else in the suite
    prunes anything here -- `reap_uploads` and `reap_jobs` are about rows, not this.
    """

    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.directory, True)

    def _dump(self, name, age_seconds=0):
        """A file of the shape `backup` writes, `age_seconds` old."""
        path = os.path.join(self.directory, name)
        with open(path, "w") as handle:
            handle.write("-- PostgreSQL database dump\n")
        stamp = time.time() - age_seconds
        os.utime(path, (stamp, stamp))
        return path

    def _remaining(self):
        return sorted(os.listdir(self.directory))

    def test_it_keeps_the_newest_five(self):
        for index in range(8):
            self._dump("pre-main-2026090%d-120000.sql" % index, age_seconds=(8 - index) * 60)

        update._prune_backups(self.directory)

        self.assertEqual(["pre-main-2026090%d-120000.sql" % index for index in range(3, 8)],
                         self._remaining())

    def test_it_leaves_five_or_fewer_alone(self):
        for index in range(5):
            self._dump("pre-main-2026090%d-120000.sql" % index, age_seconds=index * 60)

        self.assertEqual([], update._prune_backups(self.directory))
        self.assertEqual(5, len(self._remaining()))

    def test_it_goes_by_age_rather_than_by_name(self):
        """The name carries the ref as well as the stamp, so sorting by it would run
        `pre-main-*` and `pre-v0.0.2-*` as separate sequences and keep five of each."""
        newest = self._dump("pre-main-20260101-000000.sql", age_seconds=1)
        for index in range(6):
            self._dump("pre-v9.9.9-2026123%d-000000.sql" % index, age_seconds=1000 + index)

        update._prune_backups(self.directory)

        # Alphabetically last and by its stamp the oldest, but it is the newest file here.
        self.assertIn(os.path.basename(newest), self._remaining())
        self.assertEqual(5, len(self._remaining()))

    def test_it_does_not_touch_what_it_did_not_write(self):
        """A dump the operator took by hand and named themselves is theirs."""
        for index in range(7):
            self._dump("pre-main-2026090%d-120000.sql" % index, age_seconds=(7 - index) * 60)
        self._dump("before-the-big-import.sql", age_seconds=99999)
        self._dump("notes.txt", age_seconds=99999)

        update._prune_backups(self.directory)

        remaining = self._remaining()
        self.assertIn("before-the-big-import.sql", remaining)
        self.assertIn("notes.txt", remaining)

    def test_a_directory_that_is_not_there_is_not_an_error(self):
        """It runs after a dump lands, but nothing should turn a missing directory into a
        failed update -- the dump itself is best-effort for the same reason."""
        self.assertEqual([], update._prune_backups(os.path.join(self.directory, "nope")))


class GitPathTestCase(TestCase):
    """`env/tools/bin` first, then PATH -- the order `mutint_common.tools.tool_path` uses."""

    def setUp(self):
        self.base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)

    def _managed(self):
        directory = os.path.join(self.base, "env", "tools", "bin")
        os.makedirs(directory)
        path = os.path.join(directory, "git")
        with open(path, "w") as handle:
            handle.write("#!/bin/sh\n")
        os.chmod(path, 0o755)
        return path

    def test_the_managed_copy_wins(self):
        managed = self._managed()

        self.assertEqual(managed, update.git_path(self.base))

    def test_it_falls_back_to_path(self):
        """Which is what makes an update work on a checkout whose tools were never
        installed, and on a machine that has its own git."""
        found = update.git_path(self.base)

        self.assertIsNotNone(found)
        self.assertNotIn(self.base, found)

    def test_a_non_executable_file_is_not_a_git(self):
        directory = os.path.join(self.base, "env", "tools", "bin")
        os.makedirs(directory)
        open(os.path.join(directory, "git"), "w").close()

        self.assertNotIn(self.base, update.git_path(self.base) or "")


class StateTestCase(TestCase):

    def setUp(self):
        self.base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)

    def test_a_missing_file_reads_as_the_stable_channel(self):
        """A new installation has no state, and must not need one seeded."""
        self.assertEqual(update.STABLE, update.read_state(self.base)["channel"])

    def test_a_corrupt_file_does_not_take_a_launch_down(self):
        """The entry script reads this before Django exists. A half-written file is worth a
        default, not a traceback in front of somebody starting MutInt."""
        os.makedirs(os.path.join(self.base, "data"))
        with open(update.state_path(self.base), "w") as handle:
            handle.write("{not json")

        self.assertEqual(update.STABLE, update.read_state(self.base)["channel"])

    def test_it_round_trips(self):
        update.write_state(self.base, {"channel": update.MAIN, "checked_at": "now"})

        state = update.read_state(self.base)
        self.assertEqual(update.MAIN, state["channel"])
        self.assertEqual("now", state["checked_at"])

    def test_it_creates_the_data_directory(self):
        update.write_state(self.base, {"channel": update.STABLE})

        self.assertTrue(os.path.isfile(update.state_path(self.base)))

    def test_a_request_is_recorded_and_cleared(self):
        update.request(self.base, "v1.2.3", by="admin")
        self.assertEqual("v1.2.3", update.read_state(self.base)["requested"]["ref"])

        update.clear_request(self.base)
        self.assertNotIn("requested", update.read_state(self.base))


class VersionOrderTestCase(TestCase):

    def test_tags_sort_numerically_not_lexically(self):
        """v0.10.0 is newer than v0.9.0, and a string sort says otherwise."""
        tags = ["v0.9.0", "v0.10.0", "v0.2.0"]

        self.assertEqual("v0.10.0", sorted(tags, key=update._version_key)[-1])

    def test_a_shorter_tag_sorts_below_a_longer_one_sharing_its_prefix(self):
        self.assertLess(update._version_key("v1.2"), update._version_key("v1.2.1"))

    def test_only_plain_release_tags_match(self):
        for tag in ("v1", "v1.2", "v1.2.3"):
            self.assertIsNotNone(update.TAG_RE.match(tag), tag)
        for tag in ("v1.2.0-rc1", "testdata-x-v1", "1.2.3", "v1.2.3+g9f8e7d"):
            self.assertIsNone(update.TAG_RE.match(tag), tag)


def _run(base, *args):
    subprocess.run(["git", "-C", base] + list(args), check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class BlockersTestCase(TestCase):
    """What stops an update, against real repositories.

    These are the tests that protect a developer's working tree, so they exercise git itself
    rather than a mock of it -- the whole question is whether `git status --porcelain` says
    what this module thinks it says.
    """

    def setUp(self):
        if shutil.which("git") is None:
            self.skipTest("no git available")
        self.base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)

    def _repo(self):
        _run(self.base, "init", "-q")
        _run(self.base, "config", "user.email", "t@example.com")
        _run(self.base, "config", "user.name", "T")
        with open(os.path.join(self.base, "a.txt"), "w") as handle:
            handle.write("one\n")
        _run(self.base, "add", "a.txt")
        _run(self.base, "commit", "-qm", "one")

    def test_a_tree_with_no_git_says_how_to_adopt_it(self):
        problems = update.blockers(self.base)

        self.assertEqual(1, len(problems))
        self.assertIn("--adopt", problems[0])

    def test_a_repository_with_no_origin_is_refused(self):
        self._repo()

        self.assertTrue(any("origin" in problem for problem in update.blockers(self.base)))

    def test_uncommitted_work_is_refused_and_named(self):
        """The refusal that matters most: this same entry script runs in the development
        checkouts of this suite."""
        self._repo()
        with open(os.path.join(self.base, "a.txt"), "w") as handle:
            handle.write("edited\n")

        problems = update.blockers(self.base)

        self.assertTrue(any("uncommitted" in problem for problem in problems))
        self.assertTrue(any("a.txt" in problem for problem in problems))

    def test_an_untracked_file_does_not_block(self):
        """The difference between this working and not. `data/` and `env/` are gitignored so
        they never appear here, but an export somebody downloaded into the directory does --
        and an installation that stops being updateable the first time a file is saved beside
        it is no installation at all. `git checkout` does not discard an untracked file
        either; it refuses and names it, which `apply` passes on."""
        self._repo()
        _run(self.base, "remote", "add", "origin", "https://example.invalid/x.git")
        with open(os.path.join(self.base, "new.txt"), "w") as handle:
            handle.write("x\n")

        self.assertEqual([], update.blockers(self.base))

    def test_a_staged_file_blocks(self):
        """Tracked and modified, which is somebody working here."""
        self._repo()
        with open(os.path.join(self.base, "b.txt"), "w") as handle:
            handle.write("x\n")
        _run(self.base, "add", "b.txt")

        self.assertTrue(any("uncommitted" in p for p in update.blockers(self.base)))

    def test_the_first_changed_file_keeps_its_whole_name(self):
        """Porcelain's status occupies two columns and a space, so stripping the output --
        rather than each line -- eats the first line's leading space and silently reports
        `.txt` instead of `a.txt`. It did exactly that once."""
        self._repo()
        with open(os.path.join(self.base, "a.txt"), "w") as handle:
            handle.write("edited\n")

        problems = [p for p in update.blockers(self.base) if "uncommitted" in p]

        self.assertIn("(a.txt)", problems[0])

    def test_a_clean_repository_with_an_origin_has_nothing_against_it(self):
        self._repo()
        _run(self.base, "remote", "add", "origin", "https://example.invalid/x.git")

        self.assertEqual([], update.blockers(self.base))


class AdoptTestCase(TestCase):
    """Turning a tree with no history into a checkout, without touching a file.

    The case is somebody who unpacked GitHub's source archive, or copied an installation
    without its `.git`. Both are recoverable and neither should cost the data sitting in the
    directory.
    """

    def setUp(self):
        if shutil.which("git") is None:
            self.skipTest("no git available")
        self.origin = tempfile.mkdtemp()
        self.base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.origin, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)

        _run(self.origin, "init", "-q")
        _run(self.origin, "config", "user.email", "t@example.com")
        _run(self.origin, "config", "user.name", "T")
        with open(os.path.join(self.origin, "code.txt"), "w") as handle:
            handle.write("released\n")
        _run(self.origin, "add", "-A")
        _run(self.origin, "commit", "-qm", "one")
        _run(self.origin, "tag", "-a", "v1.0.0", "-m", "v1.0.0")

    def _unpack(self, contents="released\n"):
        """A tree holding the tag's files and no history, as an archive gives you."""
        with open(os.path.join(self.base, "code.txt"), "w") as handle:
            handle.write(contents)

    def test_a_matching_tree_becomes_a_checkout(self):
        self._unpack()

        result = update.adopt(self.base, self.origin, "v1.0.0")

        self.assertTrue(result["ok"])
        self.assertEqual("v1.0.0", update.current_ref(self.base))
        self.assertEqual([], update.blockers(self.base))

    def test_data_beside_it_is_untouched(self):
        """The whole point: adoption must not cost somebody their database."""
        self._unpack()
        os.makedirs(os.path.join(self.base, "data", "store"))
        precious = os.path.join(self.base, "data", "store", "keep.txt")
        with open(precious, "w") as handle:
            handle.write("irreplaceable\n")

        update.adopt(self.base, self.origin, "v1.0.0")

        self.assertEqual("irreplaceable\n", open(precious).read())

    def test_untracked_files_do_not_stop_it(self):
        """An export somebody downloaded into the directory is not a reason to refuse."""
        self._unpack()
        with open(os.path.join(self.base, "notes.txt"), "w") as handle:
            handle.write("mine\n")

        self.assertTrue(update.adopt(self.base, self.origin, "v1.0.0")["ok"])

    def test_a_tree_that_is_not_that_release_is_refused_intact(self):
        """A **mixed** reset is what makes this check real: nothing is written, so the difference
        still exists to be reported. A forced checkout would have destroyed it first and
        reported success."""
        self._unpack(contents="something else\n")

        with self.assertRaises(update.UpdateError) as caught:
            update.adopt(self.base, self.origin, "v1.0.0")

        self.assertIn("does not match", str(caught.exception))
        self.assertIn("code.txt", str(caught.exception))
        self.assertEqual("something else\n",
                         open(os.path.join(self.base, "code.txt")).read())

    def test_an_existing_checkout_is_not_adopted(self):
        self._unpack()
        update.adopt(self.base, self.origin, "v1.0.0")

        with self.assertRaises(update.UpdateError):
            update.adopt(self.base, self.origin, "v1.0.0")


class ApplyStagedTestCase(TestCase):
    """The entry script's hook. Its contract is that it never takes a launch down."""

    def setUp(self):
        self.base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)

    def test_no_request_is_a_no_op(self):
        self.assertIsNone(update.apply_staged(self.base))

    def test_a_failing_update_is_recorded_rather_than_raised(self):
        """A launch that refuses to start because an update failed leaves somebody with no
        MutInt at all, which is strictly worse than an old one plus a message."""
        update.request(self.base, "v9.9.9")

        result = update.apply_staged(self.base)

        self.assertFalse(result["ok"])
        self.assertIn("adopt", result["detail"])

    def test_the_request_is_cleared_even_when_it_failed(self):
        """Left in place, every launch from here on would retry the same failing update."""
        update.request(self.base, "v9.9.9")
        update.apply_staged(self.base)

        state = update.read_state(self.base)
        self.assertNotIn("requested", state)
        self.assertFalse(state["last_result"]["ok"])


class PartWayTestCase(TestCase):
    """An update whose components cannot all be fetched leaves the version it started from.

    Against real repositories, and with the failure that really happened: an installation cloned
    from a folder, and an update that adds a component. git refuses to clone a submodule from a
    folder unless it is told otherwise.
    """

    def setUp(self):
        if shutil.which("git") is None:
            self.skipTest("no git available")
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        self.source, self.child, self.late, self.base = (
            os.path.join(root, name) for name in ("super", "child", "late", "installed"))
        for path in (self.source, self.child, self.late):
            os.makedirs(path)
            _run(path, "init", "-q", "-b", "main")
            _run(path, "config", "user.email", "t@example.com")
            _run(path, "config", "user.name", "T")
            _run(path, "commit", "-q", "--allow-empty", "-m", "first")
        self._add(self.child, "child")
        _run(root, "-c", "protocol.file.allow=always", "clone", "-q", "--recurse-submodules",
             self.source, self.base)
        self.before = self._state()

        _run(self.child, "commit", "-q", "--allow-empty", "-m", "second")
        _run(os.path.join(self.source, "child"), "pull", "-q", "origin", "main")
        self._add(self.late, "late")

    def _add(self, path, name):
        _run(self.source, "-c", "protocol.file.allow=always", "submodule", "add", "-q", path, name)
        _run(self.source, "commit", "-qam", "add " + name)

    def _state(self):
        return (update._git(self.base, "symbolic-ref", "-q", "HEAD", check=False),
                update._git(self.base, "rev-parse", "HEAD"),
                update._git(os.path.join(self.base, "child"), "rev-parse", "HEAD"))

    def test_the_old_version_is_put_back_and_can_update_again(self):
        with self.assertRaises(update.UpdateError) as failed:
            update.apply(self.base, "main", take_backup=False)

        self.assertIn("The version you had is still installed.", str(failed.exception))
        self.assertIn("git remote set-url origin", str(failed.exception))
        self.assertEqual(self.before, self._state())
        self.assertEqual([], update.blockers(self.base))

        # Once the component can be fetched, the same update goes through.
        with mock.patch.dict(os.environ, {"GIT_ALLOW_PROTOCOL": "file"}):
            self.assertTrue(update.apply(self.base, "main", take_backup=False)["ok"])
        self.assertTrue(os.path.exists(os.path.join(self.base, "late", ".git")))
        self.assertNotEqual(self.before[2], self._state()[2])

    def test_a_detached_installation_goes_back_to_its_commit(self):
        _run(self.base, "checkout", "-q", "--detach")
        before = self._state()
        with self.assertRaises(update.UpdateError):
            update.apply(self.base, "main", take_backup=False)
        self.assertEqual(before, self._state())

    def test_it_says_so_when_the_old_version_cannot_be_put_back(self):
        with mock.patch.object(update, "_put_back", side_effect=update.UpdateError("disk full")):
            with self.assertRaises(update.UpdateError) as failed:
                update.apply(self.base, "main", take_backup=False)
        self.assertIn("mixture", str(failed.exception))
        self.assertIn("git checkout main", str(failed.exception))
        self.assertIn("disk full", str(failed.exception))

    def test_a_failure_git_explains_itself_is_passed_on(self):
        self.assertEqual("no such host", update._explain("no such host"))


class RestartNoteTestCase(TestCase):
    """One launch telling the next not to open a browser.

    `start.py` opens one on every launch, which is right for a double-clicked icon and wrong
    for a restart asked for from `/update/`: that person is already looking at MutInt in a
    window which is polling for the server to come back, and `open` would navigate it to the
    site root -- so the page that said it would reload took them somewhere else instead.
    """

    def setUp(self):
        self.base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)

    def test_no_note_by_default(self):
        self.assertFalse(update.take_restart_note(self.base))

    def test_a_note_is_read_once(self):
        """It describes one launch, so the second launch must not inherit it."""
        update.note_restart(self.base)

        self.assertTrue(update.take_restart_note(self.base))
        self.assertFalse(update.take_restart_note(self.base))

    def test_it_leaves_the_rest_of_the_state_alone(self):
        """It shares the file with `requested` and the channel, and a restart happens while an
        update is staged -- taking the note must not be how that gets lost."""
        update.write_state(self.base, {"channel": update.MAIN,
                                        "requested": {"ref": "v1.2.3"}})
        update.note_restart(self.base)
        update.take_restart_note(self.base)

        state = update.read_state(self.base)
        self.assertEqual(update.MAIN, state["channel"])
        self.assertEqual("v1.2.3", state["requested"]["ref"])


class VoidVerdictTestCase(TestCase):
    """What a check found is a comparison -- *this ref is newer than the one you are on* -- so
    moving the checkout voids it.

    Left in place it was worse than stale: `/update/` renders its Install button from
    `available`, so after an update the page went on describing a version this installation
    now *was*, and offering to install it again, past every reload.
    """

    def setUp(self):
        if shutil.which("git") is None:
            self.skipTest("no git available")
        self.origin = tempfile.mkdtemp()
        self.parent = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.origin, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.parent, ignore_errors=True)

        _run(self.origin, "init", "-q")
        _run(self.origin, "config", "user.email", "t@example.com")
        _run(self.origin, "config", "user.name", "T")
        with open(os.path.join(self.origin, "code.txt"), "w") as handle:
            handle.write("one\n")
        _run(self.origin, "add", "-A")
        _run(self.origin, "commit", "-qm", "one")
        _run(self.origin, "tag", "-a", "v1.0.0", "-m", "v1.0.0")

        subprocess.run(["git", "clone", "-q", self.origin, "install"], cwd=self.parent,
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.base = os.path.join(self.parent, "install")
        _run(self.base, "checkout", "-q", "--detach", "v1.0.0")

        # A newer release for it to move onto.
        with open(os.path.join(self.origin, "code.txt"), "w") as handle:
            handle.write("two\n")
        _run(self.origin, "commit", "-aqm", "two")
        _run(self.origin, "tag", "-a", "v1.1.0", "-m", "v1.1.0")

    def _offer(self, ref="v1.1.0"):
        """The state a check leaves behind."""
        state = update.read_state(self.base)
        state["checked_at"] = "2026-09-09T12:00:00Z"
        state["available"] = {"ref": ref, "kind": "tag", "summary": "%s is available." % ref}
        update.write_state(self.base, state)

    def test_a_successful_update_forgets_what_was_on_offer(self):
        self._offer()
        update.request(self.base, "v1.1.0")

        result = update.apply_staged(self.base)

        self.assertTrue(result["ok"], result)
        self.assertEqual("v1.1.0", update.current_ref(self.base))
        state = update.read_state(self.base)
        self.assertNotIn("available", state)
        self.assertTrue(state["last_result"]["ok"])

    def test_it_does_not_then_claim_to_be_up_to_date(self):
        """The page falls back to *Up to date as of <time>* on a timestamp with no `available`,
        and that check ran against the previous version. **Not checked yet** is what is true."""
        self._offer()
        update.request(self.base, "v1.1.0")

        update.apply_staged(self.base)

        self.assertNotIn("checked_at", update.read_state(self.base))

    def test_a_failed_update_keeps_the_offer(self):
        """The checkout did not move, so the version it was offered is still on offer. This is
        what makes the rule a consequence of moving rather than of pressing Install."""
        self._offer(ref="v9.9.9")
        update.request(self.base, "v9.9.9")

        result = update.apply_staged(self.base)

        self.assertFalse(result["ok"])
        state = update.read_state(self.base)
        self.assertEqual("v9.9.9", state["available"]["ref"])
        self.assertEqual("2026-09-09T12:00:00Z", state["checked_at"])

    def test_the_chosen_channel_survives_it(self):
        """It forgets a verdict, not the operator's settings -- `channel` is how a deployment
        says it follows `main`, and throwing it away would silently move it back to `stable`."""
        update.write_state(self.base, {"channel": update.MAIN,
                                        "available": {"ref": "main"},
                                        "checked_at": "2026-09-09T12:00:00Z"})

        state = update.void_verdict(self.base)

        self.assertEqual(update.MAIN, state["channel"])
        self.assertNotIn("available", state)


class CheckTestCase(TestCase):

    def setUp(self):
        self.base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)

    def test_it_records_why_it_could_not_check(self):
        """"Could not ask" and "nothing newer" must not look alike to the page -- a reader
        told they are up to date when nobody managed to look is worse than an error."""
        state = update.check(self.base)

        self.assertIsNone(state["available"])
        self.assertIn("error", state)

    def test_a_check_forgets_what_the_last_update_did(self):
        """The page's "Updated to" banner is drawn from `last_result`; left past a check, the
        next update only rewords it and nothing shows that update happening."""
        update.write_state(self.base, {"last_result": {"ref": "main", "ok": True,
                                                       "now": "abc12345"}})
        update.check(self.base)

        self.assertNotIn("last_result", update.read_state(self.base))

    def test_it_stores_the_channel_it_was_given(self):
        state = update.check(self.base, channel=update.MAIN)

        self.assertEqual(update.MAIN, state["channel"])
        self.assertEqual(update.MAIN, update.read_state(self.base)["channel"])


class SummarizeTestCase(TestCase):
    """The sentence the update page shows.

    One sentence, naming what is offered and when it was made. A pure function over what
    `describe` managed to find out, so every field is optional -- a fetch that failed must
    leave the answer poorer rather than turn "there is a new version" into an error.

    What is in the parentheses depends on the channel, and the deployment's name is passed in
    because this module imports nothing from Django. Everything about *components* belongs to
    the list the page draws underneath, not here.
    """

    def test_it_names_the_commit_on_the_development_channel(self):
        sentence = update.summarize("main", {
            "sha": "def67890", "date": "2026-09-07T11:53:23-04:00"}, update.BRANCH, "MutInt")

        self.assertEqual(
            "A new version of MutInt is available (commit def67890) committed on %s."
            % update.readable_time("2026-09-07T11:53:23-04:00"), sentence)

    def test_a_staged_version_is_described_in_the_same_words(self):
        """The banner that says to restart must not fall back to naming a branch."""
        sentence = update.summarize("main", {
            "sha": "def67890", "date": "2026-09-07T11:53:23-04:00"}, update.BRANCH, "MutInt",
            staged=True)

        self.assertEqual(
            "A new version of MutInt (commit def67890) committed on %s is staged."
            % update.readable_time("2026-09-07T11:53:23-04:00"), sentence)

    def test_it_names_the_version_on_the_stable_channel(self):
        """A release has a name somebody chose, and calling it a commit would bury the version
        number that is the whole point of the channel."""
        sentence = update.summarize("v0.0.2", {
            "sha": "def67890", "date": "2026-09-07T11:53:23-04:00"}, update.TAG, "MutInt")

        self.assertIn("(version v0.0.2)", sentence)
        # "committed on" is still there and should be; what must not be is the word standing
        # in for the version somebody released.
        self.assertNotIn("(commit", sentence)

    def test_an_unbranded_checkout_invents_no_name(self):
        """Standalone mutint-core is unbranded, and a name it has not been given is not one to
        make up."""
        self.assertEqual("A new version is available (commit def67890).",
                         update.summarize("main", {"sha": "def67890"}))

    def test_the_bare_case_falls_back_to_the_ref(self):
        """`describe` answers nothing when the fetch failed, and the version is still
        available and still installable."""
        self.assertEqual("A new version is available (commit main).",
                         update.summarize("main", {}))

    def test_it_says_nothing_about_components(self):
        """They are the list under it. The sentence used to name every one of them while the
        page printed them again as bullets directly beneath."""
        sentence = update.summarize("main", {
            "sha": "def67890", "component_total": 6, "components": [
                {"name": "mutint-core", "from": "1111aaaa", "to": "2222bbbb",
                 "change": "moved"}]}, update.BRANCH, "MutInt")

        self.assertNotIn("mutint-core", sentence)
        self.assertNotIn("component", sentence)

    def test_a_timestamp_of_another_shape_is_shown_as_it_came(self):
        """Rather than sliced into nonsense by a rule written for `%cI`."""
        self.assertIn("whenever", update.summarize("main", {"date": "whenever"}))


class ComponentChangesTestCase(TestCase):
    """Which components an update would move, read out of the target commit's own tree.

    Against a real repository with a real submodule: the question is entirely about what
    `git ls-tree` prints for a gitlink, which no mock of it would establish.
    """

    def setUp(self):
        if shutil.which("git") is None:
            self.skipTest("no git available")
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.base = os.path.join(self.root, "super")
        self.child = os.path.join(self.root, "child")

        for path in (self.base, self.child):
            os.makedirs(path)
            _run(path, "init", "-q", "-b", "main")
            _run(path, "config", "user.email", "t@example.com")
            _run(path, "config", "user.name", "T")

        self._commit(self.child, "a.txt", "one")
        # Local file transport, as every submodule in this suite is added.
        _run(self.base, "-c", "protocol.file.allow=always",
             "submodule", "add", "-q", self.child, "child")
        _run(self.base, "commit", "-qm", "add child")

    def _commit(self, path, name, text):
        with open(os.path.join(path, name), "w") as handle:
            handle.write(text + "\n")
        _run(path, "add", name)
        _run(path, "commit", "-qm", text)

    def test_the_project_itself_is_reported_with_both_shas(self):
        """The repository the update is *of*. Every bullet named a submodule, so the one whose
        commit pins all the others was the only revision the page did not show."""
        here = update._git(self.base, "rev-parse", "--short=8", "HEAD").strip()
        self._commit(self.base, "b.txt", "later")
        there = update._git(self.base, "rev-parse", "--short=8", "HEAD").strip()
        # Back to where the installation would be: `from` is read off HEAD, so HEAD has to be
        # the older commit for there to be a move at all.
        _run(self.base, "checkout", "-q", here)

        entry = update._project_change(self.base, there)

        self.assertEqual("super", entry["name"])
        self.assertEqual(here, entry["from"])
        self.assertEqual(there, entry["to"])
        self.assertEqual("moved", entry["change"])

    def test_the_project_is_absent_when_it_would_not_move(self):
        """Nothing to say, rather than a bullet pointing a commit at itself."""
        here = update._git(self.base, "rev-parse", "--short=8", "HEAD").strip()
        self.assertIsNone(update._project_change(self.base, here))

    def test_the_project_carries_the_count_it_was_given(self):
        """`describe` already ran `rev-list HEAD..target`; counting it twice would be two git
        calls answering one question."""
        self._commit(self.base, "b.txt", "one more")
        there = update._git(self.base, "rev-parse", "--short=8", "HEAD").strip()
        _run(self.base, "checkout", "-q", "HEAD~1")

        self.assertEqual(2, update._project_change(self.base, there, 2)["commits"])

    def test_a_component_that_moved_is_reported_with_both_shas(self):
        before = update._tree_components(self.base, "HEAD")["child"]
        self._commit(self.child, "a.txt", "two")
        _run(os.path.join(self.base, "child"), "fetch", "-q", "origin")
        _run(os.path.join(self.base, "child"), "checkout", "-q", "origin/main")
        _run(self.base, "commit", "-qam", "bump child")
        after = update._tree_components(self.base, "HEAD")["child"]

        changes = update.component_changes(self.base, "HEAD~1")

        self.assertEqual(1, len(changes))
        self.assertEqual("child", changes[0]["name"])
        self.assertEqual("moved", changes[0]["change"])
        self.assertEqual(after[:8], changes[0]["from"])
        self.assertEqual(before[:8], changes[0]["to"])

    def test_a_component_the_target_does_not_have_is_removed(self):
        changes = update.component_changes(self.base, "HEAD~1")

        self.assertEqual([{"name": "child", "from": update._tree_components(
            self.base, "HEAD")["child"][:8], "to": None, "change": "removed"}], changes)

    def test_nothing_changed_is_an_empty_list_rather_than_a_claim(self):
        self.assertEqual([], update.component_changes(self.base, "HEAD"))

    def test_a_checkout_with_no_submodules_has_no_components(self):
        """Standalone mutint-core. The sentence then says nothing about components at all."""
        self.assertEqual({}, update._tree_components(self.child, "HEAD"))

    def test_an_annotated_tag_is_described_by_the_commit_it_points_at(self):
        """`rev-parse v0.0.1` answers the *tag object*, which appears in no log and is not
        what an update moves to; `show -s` on one prints its header rather than a date."""
        _run(self.base, "tag", "-a", "v1.0.0", "-m", "release")
        _run(self.base, "remote", "add", "origin", self.child)

        described = update.describe(self.base, "v1.0.0", "tag")

        commit = update._git(self.base, "rev-parse", "--short=8", "HEAD").strip()
        self.assertEqual(commit, described["sha"])
        self.assertNotIn("tag", (described.get("date") or ""))
        self.assertRegex(described["date"], r"^\d{4}-\d{2}-\d{2}T")
