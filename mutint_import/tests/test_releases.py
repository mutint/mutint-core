"""Released versions of numbered things: what a release keeps, which versions it moves, and
what the pages of a version and of a withdrawn number say."""

import io
import json
import os
import shutil
import tempfile
import zipfile
from io import StringIO

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings

from mutint_experiment import accessions
from mutint_experiment.models import Experiment, IssuedAccession, Project, ProjectRelease, Release
from mutint_experiment.permissions import grant_project_access, set_primary_owner
from mutint_experiment.roles import ROLE_WRITE
from mutint_experiment.samples import delete_samples
from mutint_import import releases
from mutint_import.breseq_folder import import_samples_into
from mutint_import.tests import breseq_fixture
from mutint_sample.models import Sample

SEQUENCES = [("test_ref", breseq_fixture.SEQUENCE_A)]
NUMBERS = {"project": "TSTP", "experiment": "TSTX", "sample": "TSTS"}
ON = override_settings(MUTINT_ACCESSIONS=NUMBERS, MUTINT_ACCESSION_VERSIONS=True)
CHANGED = ("#=GENOME_DIFF\t1.0\n#=REFSEQ\ttest_ref\n"
           "SNP\t1\t.\ttest_ref\t100\tA\nINS\t2\t.\ttest_ref\t130\tGG\n")


class Base(TestCase):
    def setUp(self):
        self.user = User.objects.create(username="owner", is_active=True)
        self.store = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.store, True)
        for patcher in (override_settings(MUTINT_STORE_DIR=self.store), ON):
            patcher.enable()
            self.addCleanup(patcher.disable)
        self.project = Project.objects.create(name="p", user=self.user, is_public=True)
        set_primary_owner(self.project, self.user)
        self.experiment = self.make("First")

    def make(self, name, samples=("1-500-1-1", "1-1000-1-1")):
        from mutint_experiment.views import _create_experiment

        experiment = _create_experiment(self.project, name, self.user)
        self.load(experiment, {sample: None for sample in samples})
        return experiment

    def load(self, experiment, samples):
        drop = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, drop, True)
        for name, gd_text in samples.items():
            extra = {"gd_text": gd_text} if gd_text else {}
            breseq_fixture.write_sample(drop, name, sequences=SEQUENCES, **extra)
        import_samples_into(experiment, drop, user=self.user)
        experiment.refresh_from_db()

    def sample(self, name, experiment=None):
        return Sample.objects.get(population__experiment=experiment or self.experiment,
                                  source_name=name)

    def refreshed(self, obj):
        obj.refresh_from_db()
        return obj


class ReleaseTestCase(Base):
    def test_the_first_release_is_version_one_of_everything(self):
        made = releases.release(self.experiment, self.user, "First release")
        self.assertEqual((made.version, self.refreshed(self.experiment).version), (1, 1))
        self.assertEqual({one.version for one in Sample.objects.all()}, {1})
        self.assertEqual(self.refreshed(self.project).version, 1)
        held = ProjectRelease.objects.get()
        self.assertEqual(held.experiments, [{"accession": self.experiment.accession,
                                             "version": 1, "name": "First"}])
        self.assertEqual(accessions.display(self.experiment), self.experiment.accession + ".1")

    def test_never_released_is_shown_bare(self):
        self.assertEqual(accessions.display(self.experiment), self.experiment.accession)

    def test_nothing_changed_is_refused(self):
        releases.release(self.experiment, self.user)
        with self.assertRaisesMessage(releases.ReleaseError, "Nothing in First has changed"):
            releases.release(self.experiment, self.user)
        self.assertEqual(Release.objects.count(), 1)
        self.assertIs(releases.changed_since(self.experiment), False)

    def test_only_the_sample_that_changed_goes_up(self):
        releases.release(self.experiment, self.user)
        self.load(self.experiment, {"1-1000-1-1": CHANGED})
        self.assertIs(releases.changed_since(self.experiment), True)
        made = releases.release(self.experiment, self.user, "Fixed calls")
        self.assertEqual(made.version, 2)
        self.assertEqual(self.sample("1-500-1-1").version, 1)
        self.assertEqual(self.sample("1-1000-1-1").version, 2)
        self.assertEqual(self.refreshed(self.project).version, 2)

    def test_a_detail_of_a_sample_is_a_change_to_it(self):
        releases.release(self.experiment, self.user)
        sample = self.sample("1-500-1-1")
        sample.treatment = "glucose"
        sample.save(update_fields=["treatment"])
        releases.release(self.experiment, self.user)
        self.assertEqual(self.sample("1-500-1-1").version, 2)
        self.assertEqual(self.sample("1-1000-1-1").version, 1)

    def test_the_old_version_is_kept_as_it_was(self):
        first = releases.release(self.experiment, self.user)
        with releases.open_release(first) as kept:
            before = kept.read()
        self.load(self.experiment, {"1-1000-1-1": CHANGED})
        second = releases.release(self.experiment, self.user)
        with releases.open_release(first) as kept:
            self.assertEqual(kept.read(), before)
        sample = self.sample("1-1000-1-1")
        old = releases.sample_file(first, sample.accession)[1].decode()
        new = releases.sample_file(second, sample.accession)[1].decode()
        self.assertNotIn("INS\t", old)
        self.assertIn("INS\t", new)

    def test_the_kept_manifest_says_which_version_each_thing_is(self):
        made = releases.release(self.experiment, self.user)
        with zipfile.ZipFile(releases.path_of(made.accession, 1)) as kept:
            manifest = json.loads(kept.read("First/mutint.json"))
        self.assertEqual(manifest["experiment"]["version"], 1)
        self.assertEqual({entry["version"] for entry in manifest["samples"]}, {1})

    def test_a_failure_leaves_no_file_and_no_version(self):
        from unittest import mock

        with mock.patch.object(releases, "_write_project_release", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                releases.release(self.experiment, self.user)
        self.assertFalse(os.path.exists(releases.path_of(self.experiment.accession, 1)))
        self.assertEqual(self.refreshed(self.experiment).version, 0)
        self.assertEqual(self.sample("1-500-1-1").version, 0)

    def test_off_refuses_and_shows_nothing(self):
        with override_settings(MUTINT_ACCESSION_VERSIONS=False):
            with self.assertRaises(releases.ReleaseError):
                releases.release(self.experiment, self.user)
            self.experiment.version = 3
            self.assertEqual(accessions.display(self.experiment), self.experiment.accession)

    def test_the_setting_needs_numbers(self):
        with override_settings(MUTINT_ACCESSIONS={}, MUTINT_ACCESSION_VERSIONS=True):
            self.assertEqual([error.id for error in accessions.check_setting()],
                             ["mutint_experiment.E002"])


class KeptArchiveIsServedTestCase(Base):
    """While the data is what the latest release holds, its kept file is the archive."""

    def setUp(self):
        super().setUp()
        from django.core.cache import caches

        from mutint_common import changes
        caches[changes.CACHE].clear()

    def settle(self):
        from mutint_common.tests.test_page_cache import settle
        settle()

    def kept(self, made):
        with releases.open_release(made) as handle:
            return handle.read()

    def test_never_released_there_is_none(self):
        self.assertIsNone(releases.current(self.experiment))
        self.assertIsNone(releases.current_archive(self.experiment))

    def test_unchanged_it_is_the_kept_file(self):
        made = releases.release(self.experiment, self.user)
        self.assertEqual(releases.current(self.experiment), made)
        self.assertEqual(releases.current_archive(self.experiment), self.kept(made))

    def test_the_comparison_is_made_once_while_nothing_changes(self):
        from unittest import mock

        releases.release(self.experiment, self.user)
        self.settle()
        with mock.patch.object(releases, "changed_since", wraps=releases.changed_since) as asked:
            for _ in range(3):
                self.assertIsNotNone(releases.current(self.experiment))
        self.assertEqual(asked.call_count, 1)

    def test_changed_it_is_built(self):
        releases.release(self.experiment, self.user)
        self.settle()
        self.assertIsNotNone(releases.current(self.experiment))
        self.load(self.experiment, {"1-1000-1-1": CHANGED})
        self.assertIsNone(releases.current(self.experiment))

    def test_a_new_release_is_the_one_served(self):
        releases.release(self.experiment, self.user)
        self.load(self.experiment, {"1-1000-1-1": CHANGED})
        second = releases.release(self.experiment, self.user)
        self.assertEqual(releases.current(self.experiment), second)

    def test_a_file_that_is_gone_is_not_promised(self):
        made = releases.release(self.experiment, self.user)
        os.remove(releases.path_of(made.accession, made.version))
        self.assertIsNone(releases.current(self.experiment))

    def test_where_no_versions_are_released_there_is_none(self):
        releases.release(self.experiment, self.user)
        with override_settings(MUTINT_ACCESSION_VERSIONS=False):
            self.assertIsNone(releases.current(self.experiment))

    def test_the_download_is_the_kept_file(self):
        made = releases.release(self.experiment, self.user)
        self.client.force_login(self.user)
        response = self.client.get("/import/archive/%d/export" % self.experiment.pk)
        self.assertEqual(response.content, self.kept(made))
        self.load(self.experiment, {"1-1000-1-1": CHANGED})
        again = self.client.get("/import/archive/%d/export" % self.experiment.pk)
        self.assertEqual(again.status_code, 200)
        self.assertNotEqual(again.content, self.kept(made))


class ProjectReleaseTestCase(Base):
    def test_several_experiments_are_one_version_of_the_project(self):
        second = self.make("Second", samples=("2-10-1-1",))
        held, made, held_back = releases.release_project(self.project, self.user, "First release")
        self.assertEqual((held.version, len(made), held_back), (1, 2, []))
        self.assertEqual([one["name"] for one in held.experiments], ["First", "Second"])
        self.assertEqual(self.refreshed(second).version, 1)

    def test_only_the_changed_experiment_is_released(self):
        second = self.make("Second", samples=("2-10-1-1",))
        releases.release_project(self.project, self.user)
        self.load(second, {"2-10-1-1": CHANGED})
        held, made, _ = releases.release_project(self.project, self.user)
        self.assertEqual([str(one) for one in made], [second.accession + ".2"])
        self.assertEqual(held.version, 2)
        self.assertEqual({one["name"]: one["version"] for one in held.experiments},
                         {"First": 1, "Second": 2})
        with self.assertRaises(releases.ReleaseError):
            releases.release_project(self.project, self.user)

    def test_an_experiment_with_no_reference_is_held_back_and_named(self):
        from mutint_experiment.views import _create_experiment

        _create_experiment(self.project, "Empty", self.user)
        _, made, held_back = releases.release_project(self.project, self.user)
        self.assertEqual(len(made), 1)
        self.assertEqual([one.name for one, _ in held_back], ["Empty"])

    def test_withdrawing_a_released_experiment_is_a_version_without_it(self):
        second = self.make("Second", samples=("2-10-1-1",))
        releases.release_project(self.project, self.user)
        self.client.force_login(self.user)
        self.assertEqual(self.client.post("/experiment/%d/delete/" % second.pk).status_code, 200)
        held = ProjectRelease.objects.order_by("-version").first()
        self.assertEqual(held.version, 2)
        self.assertEqual([one["name"] for one in held.experiments], ["First"])

    def test_the_download_holds_each_experiments_archive(self):
        self.make("Second", samples=("2-10-1-1",))
        held, _, _ = releases.release_project(self.project, self.user)
        with zipfile.ZipFile(releases.project_archive(held)) as bundle:
            self.assertEqual(len(bundle.namelist()), 2)


class PagesTestCase(Base):
    def setUp(self):
        super().setUp()
        self.first = releases.release(self.experiment, self.user, "First release")
        self.number = self.experiment.accession
        self.project.refresh_from_db()

    def test_a_version_has_a_page_and_a_download(self):
        page = self.client.get("/%s.1" % self.number)
        self.assertContains(page, "First release")
        self.assertContains(page, self.sample("1-500-1-1").accession + ".1")
        download = self.client.get("/%s.1/download" % self.number)
        self.assertEqual(download.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(b"".join(download.streaming_content))) as kept:
            self.assertIn("First/mutint.json", kept.namelist())

    def test_an_old_version_says_it_is_not_the_newest(self):
        self.load(self.experiment, {"1-1000-1-1": CHANGED})
        releases.release(self.experiment, self.user)
        self.assertContains(self.client.get("/%s.1" % self.number), "not the newest version")
        self.assertNotContains(self.client.get("/%s.2" % self.number), "not the newest version")

    def test_a_sample_and_a_project_have_version_pages(self):
        sample = self.sample("1-500-1-1")
        self.assertContains(self.client.get("/%s.1" % sample.accession), self.number + ".1")
        body = self.client.get("/%s.1/download" % sample.accession)
        self.assertIn(b"#=GENOME_DIFF", body.content)
        self.assertContains(self.client.get("/%s.1" % self.project.accession), self.number + ".1")
        self.assertEqual(
            self.client.get("/%s.1/download" % self.project.accession).status_code, 200)

    def test_no_such_version_and_private_are_the_same_404(self):
        self.assertEqual(self.client.get("/%s.7" % self.number).status_code, 404)
        self.project.is_public = False
        self.project.save(update_fields=["is_public"])
        self.assertEqual(self.client.get("/%s.1" % self.number).status_code, 404)
        self.assertEqual(self.client.get("/%s.1/download" % self.number).status_code, 404)

    def test_off_there_is_no_version_page_and_the_bare_number_still_leads(self):
        with override_settings(MUTINT_ACCESSION_VERSIONS=False):
            self.assertEqual(self.client.get("/%s.1" % self.number).status_code, 404)
            self.assertEqual(self.client.get("/%s" % self.number).status_code, 302)
            self.client.force_login(self.user)
            page = self.client.get("/stats/?experiment_id=%d" % self.experiment.pk)
            self.assertNotContains(page, "versions-box")
            self.assertNotContains(page, self.number + ".1")

    def test_the_overview_shows_the_versions_and_the_number(self):
        self.client.force_login(self.user)
        page = self.client.get("/stats/?experiment_id=%d" % self.experiment.pk)
        self.assertContains(page, 'id="versions-box"')
        self.assertContains(page, 'id="versions-release"')
        self.assertContains(page, self.number + ".1")
        self.assertContains(self.client.get("/project/%d/" % self.project.pk),
                            self.project.accession + ".1")

    def test_search_takes_a_versioned_number(self):
        response = self.client.get("/search/", {"gene": self.number.lower() + ".1"})
        self.assertRedirects(response, "/%s.1" % self.number, fetch_redirect_response=False)

    def test_changed_is_asked_after_the_page(self):
        answer = self.client.get("/experiment/%d/versions/" % self.experiment.pk).json()
        self.assertEqual(answer, {"version": 1, "changed": False})
        self.load(self.experiment, {"1-1000-1-1": CHANGED})
        answer = self.client.get("/project/%d/versions/" % self.project.pk).json()
        self.assertEqual(answer["changed"], ["First"])


class ReleasingFromThePageTestCase(Base):
    def test_an_admin_releases_and_a_writer_cannot(self):
        writer = User.objects.create(username="writer", is_active=True)
        grant_project_access(self.project, writer, ROLE_WRITE, granted_by=self.user)
        self.client.force_login(writer)
        url = "/experiment/%d/release/" % self.experiment.pk
        self.assertEqual(self.client.post(url, {"note": "x"}).status_code, 403)
        self.assertEqual(self.client.post("/project/%d/release/" % self.project.pk).status_code, 403)
        self.client.force_login(self.user)
        answer = self.client.post(url, {"note": "First release"})
        self.assertEqual(answer.json()["version"], 1)
        self.assertEqual(Release.objects.get().released_by, self.user)
        self.assertEqual(self.client.post(url).status_code, 400)

    def test_a_locked_experiment_refuses(self):
        from django.utils import timezone

        self.experiment.locked_at = timezone.now()
        self.experiment.save(update_fields=["locked_at"])
        self.client.force_login(self.user)
        response = self.client.post("/experiment/%d/release/" % self.experiment.pk)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Release.objects.count(), 0)

    def test_the_project_button_releases_them_all(self):
        self.make("Second", samples=("2-10-1-1",))
        self.client.force_login(self.user)
        answer = self.client.post("/project/%d/release/" % self.project.pk, {"note": "n"}).json()
        self.assertEqual((answer["version"], len(answer["released"])), (1, 2))


class WithdrawnTestCase(Base):
    def test_a_deleted_public_sample_has_a_page(self):
        sample = self.sample("1-500-1-1")
        number = sample.accession
        delete_samples(self.experiment, [sample])
        page = self.client.get("/" + number)
        self.assertEqual(page.status_code, 410)
        self.assertContains(page, "has been withdrawn", status_code=410)
        self.assertContains(page, "First: ", status_code=410)
        self.assertNotContains(page, "withdrawn-form", status_code=410)

    def test_a_private_one_is_a_404_but_for_a_superuser(self):
        self.project.is_public = False
        self.project.save(update_fields=["is_public"])
        sample = self.sample("1-500-1-1")
        number = sample.accession
        delete_samples(self.experiment, [sample])
        self.assertEqual(self.client.get("/" + number).status_code, 404)
        self.client.force_login(User.objects.create(username="root", is_superuser=True))
        self.assertEqual(self.client.get("/" + number).status_code, 410)

    def test_an_experiment_in_the_trash_is_withdrawn_too(self):
        self.experiment.soft_delete(self.user)
        page = self.client.get("/" + self.experiment.accession)
        self.assertContains(page, "has been withdrawn", status_code=410)

    def test_a_superuser_says_why_and_what_replaced_it(self):
        sample, other = self.sample("1-500-1-1"), self.sample("1-1000-1-1")
        number = sample.accession
        delete_samples(self.experiment, [sample])
        url = "/%s/withdrawn/" % number
        self.assertEqual(self.client.post(url, {"note": "x"}).status_code, 403)
        self.client.force_login(User.objects.create(username="root", is_superuser=True))
        self.assertEqual(self.client.post(url, {"replaced_by": "nonsense"}).status_code, 400)
        self.client.post(url, {"note": "Mislabelled.", "replaced_by": other.accession})
        self.client.logout()
        page = self.client.get("/" + number)
        self.assertContains(page, "Mislabelled.", status_code=410)
        self.assertContains(page, other.accession, status_code=410)

    def test_an_unknown_or_reserved_number_is_a_404(self):
        accessions.reserve(accessions.SAMPLE, [900])
        self.assertEqual(self.client.get("/TSTS000900").status_code, 404)
        self.assertEqual(self.client.get("/TSTS000901").status_code, 404)

    def test_the_kept_versions_outlive_the_experiment(self):
        made = releases.release(self.experiment, self.user)
        number = self.experiment.accession
        self.experiment.delete()
        self.assertTrue(os.path.exists(releases.path_of(number, 1)))
        self.assertEqual(Release.objects.get().pk, made.pk)
        self.assertEqual(IssuedAccession.objects.get(accession=number).title, "First")
        self.assertEqual(self.client.get("/%s.1/download" % number).status_code, 404)


class CommandTestCase(Base):
    def run_command(self, *args):
        out = StringIO()
        call_command("releases", *args, stdout=out)
        return out.getvalue()

    def test_all_releases_every_project_once(self):
        self.make("Second", samples=("2-10-1-1",))
        self.assertIn("Would release 2 experiments in 1 project", self.run_command("--all", "--dry-run"))
        self.assertEqual(Release.objects.count(), 0)
        self.assertIn("Released 2 experiments", self.run_command("--all", "--note", "First release"))
        self.assertEqual(ProjectRelease.objects.count(), 1)
        self.assertIn("Released 0 experiments", self.run_command("--all"))
        listed = self.run_command("--list")
        self.assertIn(self.experiment.accession + ",1,", listed)

    def test_one_experiment_by_number(self):
        self.assertIn("Released", self.run_command("--release", self.experiment.accession))
        from django.core.management.base import CommandError

        with self.assertRaises(CommandError):
            self.run_command("--release", str(self.experiment.pk))


class RebuildTestCase(Base):
    """A site rebuilt from its archives: the numbers, the versions and every past version."""

    def test_the_history_comes_back_from_the_kept_files(self):
        first = releases.release(self.experiment, self.user, "First release")
        self.load(self.experiment, {"1-1000-1-1": CHANGED})
        releases.release(self.experiment, self.user, "Fixed calls")
        before = [(one.accession, one.version, one.note, one.digest, one.samples, one.released_at)
                  for one in Release.objects.order_by("version")]
        projects = [(one.version, one.experiments) for one in ProjectRelease.objects.order_by("version")]
        folder = os.path.join(tempfile.mkdtemp(), "history")
        self.addCleanup(shutil.rmtree, os.path.dirname(folder), True)
        self.assertEqual(releases.export_to(folder), 4)      # two archives, two project records

        # The database is lost, and so is the store.
        Release.objects.all().delete()
        ProjectRelease.objects.all().delete()
        shutil.rmtree(releases.kept_root())
        Sample.objects.update(version=0)
        Experiment.objects.update(version=0)
        Project.objects.update(version=0)

        found = releases.adopt(folder)
        self.assertEqual((found["experiment"], found["project"], found["skipped"]), (2, 2, []))
        self.assertEqual(before, [(one.accession, one.version, one.note, one.digest, one.samples,
                                   one.released_at) for one in Release.objects.order_by("version")])
        self.assertEqual(projects, [(one.version, one.experiments)
                                    for one in ProjectRelease.objects.order_by("version")])
        self.assertEqual(Release.objects.get(version=1).released_by, self.user)
        self.assertEqual(self.refreshed(self.experiment).version, 2)
        self.assertEqual(self.refreshed(self.project).version, 2)
        self.assertEqual(self.sample("1-1000-1-1").version, 2)
        self.assertEqual(self.sample("1-500-1-1").version, 1)
        self.assertEqual(self.client.get("/%s.1/download" % first.accession).status_code, 200)
        # And nothing has changed, so there is nothing to release.
        self.assertIs(releases.changed_since(self.refreshed(self.experiment)), False)
        self.assertEqual(releases.adopt(folder)["experiment"], 0)

    def test_an_archive_restores_the_versions_with_the_numbers(self):
        from mutint_common.import_registry import run_import
        from mutint_import import archive

        releases.release(self.experiment, self.user)
        self.load(self.experiment, {"1-1000-1-1": CHANGED})
        releases.release(self.experiment, self.user)
        self.experiment = Experiment.objects.get(pk=self.experiment.pk)     # its project too
        number, payload = self.experiment.accession, archive.archive_bytes(self.experiment)
        numbers = {one.source_name: (one.accession, one.version) for one in Sample.objects.all()}
        self.experiment.delete()
        Project.objects.update(version=0)

        drop = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, drop, True)
        with open(os.path.join(drop, "First.zip"), "wb") as out:
            out.write(payload)
        target = Experiment.objects.create(name="rebuilt", project=self.project)   # no number yet
        run_import(target, drop, self.user, options={"restore_accessions": True})
        target.refresh_from_db()
        self.assertEqual((target.accession, target.version), (number, 2))
        self.assertEqual(numbers, {one.source_name: (one.accession, one.version)
                                   for one in Sample.objects.filter(population__experiment=target)})
        self.assertEqual(self.refreshed(self.project).version, 2)

    def test_without_the_files_the_number_still_says_its_version(self):
        self.experiment.version = 3
        self.experiment.save(update_fields=["version"])
        self.client.force_login(self.user)
        page = self.client.get("/stats/?experiment_id=%d" % self.experiment.pk)
        self.assertContains(page, "This is version 3")
        self.assertEqual(releases.release(self.experiment, self.user).version, 4)

    def test_the_command_exports_and_imports(self):
        releases.release(self.experiment, self.user)
        folder = os.path.join(tempfile.mkdtemp(), "history")
        self.addCleanup(shutil.rmtree, os.path.dirname(folder), True)
        out = StringIO()
        call_command("releases", "--export", folder, stdout=out)
        Release.objects.all().delete()
        call_command("releases", "--import", stdout=out)       # from the store it still has
        self.assertIn("Brought back 1 experiment versions", out.getvalue())
        self.assertEqual(Release.objects.count(), 1)

