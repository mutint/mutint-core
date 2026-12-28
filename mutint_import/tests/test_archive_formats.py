"""Every archive format ever written must stay readable.

A released version is a kept archive (`mutint_import.releases`), and so is a file somebody
exported years ago: neither is ever rewritten. So the reader has to go on reading every
layout the writer has produced. `fixtures/archives/v<N>.zip` is one archive of each layout,
**written by the code of its day and never regenerated**, and each must still import.

Changing the layout means: raise `archive.VERSION`, teach the reader both, and add the new
layout's `v<N>.zip` here. The old files stay. A test fails until there is one per version.
"""

import os
import shutil
import tempfile

from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from mutint_common.import_registry import run_import
from mutint_experiment.models import Project
from mutint_experiment.permissions import set_primary_owner
from mutint_import import archive
from mutint_sample.models import CallSet, MutationCall, Sample

FROZEN = os.path.join(os.path.dirname(__file__), "fixtures", "archives")

#: What each frozen archive holds: `(samples, call sets, present calls)`.
HOLDS = {1: (2, 2, 4), 2: (2, 4, 8)}


def frozen(version):
    return os.path.join(FROZEN, "v%d.zip" % version)


class FrozenArchiveTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create(username="tester", is_active=True)
        self.store = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.store, True)
        patcher = override_settings(MUTINT_STORE_DIR=self.store)
        patcher.enable()
        self.addCleanup(patcher.disable)
        self.project = Project.objects.create(name="p", user=self.user)
        set_primary_owner(self.project, self.user)

    def test_there_is_a_frozen_archive_of_every_version(self):
        for version in range(1, archive.VERSION + 1):
            with self.subTest(version=version):
                self.assertTrue(os.path.exists(frozen(version)),
                                "No frozen archive of layout %d: add fixtures/archives/v%d.zip, "
                                "written by the code that introduced it." % (version, version))
                self.assertIn(version, HOLDS)

    def test_each_one_says_which_version_it_is(self):
        for version in HOLDS:
            with self.subTest(version=version):
                folder = tempfile.mkdtemp()
                self.addCleanup(shutil.rmtree, folder, True)
                archive.extract_zip(frozen(version), folder)
                [root] = archive.find_archive_roots(
                    os.path.relpath(os.path.join(at, name), folder)
                    for at, _, names in os.walk(folder) for name in names)
                manifest = archive.read_manifest(
                    os.path.join(folder, root, archive.MANIFEST))
                self.assertEqual(version, manifest["version"])

    def test_every_frozen_archive_still_imports(self):
        from mutint_experiment.views import _create_experiment

        for version, (samples, sets, calls) in HOLDS.items():
            with self.subTest(version=version):
                drop = tempfile.mkdtemp()
                self.addCleanup(shutil.rmtree, drop, True)
                shutil.copy(frozen(version), os.path.join(drop, "frozen.zip"))
                target = _create_experiment(self.project, "from v%d" % version, self.user)
                summary = run_import(target, drop, self.user)
                self.assertFalse([one for one in summary["files"] if one.get("error")])
                target.refresh_from_db()
                self.assertEqual("Frozen", target.name)
                mine = Sample.objects.filter(population__experiment=target)
                self.assertEqual(samples, mine.count())
                self.assertEqual(sets, CallSet.objects.filter(sample__in=mine).count())
                self.assertEqual(calls, MutationCall.objects.filter(
                    sample__in=mine, present=True).count())
                self.assertEqual("glucose", mine.get(source_name="1-500-1-1").treatment)
