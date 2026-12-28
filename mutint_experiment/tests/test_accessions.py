"""Accession numbers: permanent, never reused, and absent from a site that has not asked."""

import io
import re
import threading
from datetime import timedelta

from django.contrib.auth.models import AnonymousUser, User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from mutint_experiment import accessions
from mutint_experiment.accessions import AccessionError
from mutint_experiment.models import Experiment, IssuedAccession, Population, Project
from mutint_experiment.permissions import set_primary_owner
from mutint_sample.models import Sample

NUMBERS = {"project": "TSTP", "experiment": "TSTX", "sample": "TSTS"}
# Versions off, whatever the site running these has: with them on a deleted thing's number
# has a page of its own, which `mutint_import.tests.test_releases` covers.
ON = override_settings(MUTINT_ACCESSIONS=NUMBERS, MUTINT_ACCESSION_VERSIONS=False)


def make(user, name="exp", samples=2, project=None):
    if project is None:
        project = Project.objects.create(name="proj", user=user)
        set_primary_owner(project, user)
    experiment = Experiment.objects.create(name=name, project=project)
    population = Population.objects.create(name="1", experiment=experiment)
    # Made latest first, so that page order and creation order differ.
    for number in range(samples, 0, -1):
        Sample.objects.create(name="c%d" % number, population=population, time_point=number * 100,
                              source_name="s%d" % number)
    return experiment


def held(experiment):
    return list(Sample.objects.filter(population__experiment=experiment).order_by("time_point")
                .values_list("accession", flat=True))


class SettingTestCase(TestCase):

    def test_the_check(self):
        good = [{}, NUMBERS]
        bad = [{"project": "TSTP"}, dict(NUMBERS, sample="TSTX"), dict(NUMBERS, sample="tsts"),
               dict(NUMBERS, sample="T"), dict(NUMBERS, sample="TOOLONGXX"), dict(NUMBERS, other="TSTO"),
               dict(NUMBERS, sample=3), "TSTX"]
        for value, errors in [(v, 0) for v in good] + [(v, 1) for v in bad]:
            with self.subTest(value), override_settings(MUTINT_ACCESSIONS=value,
                                                        MUTINT_ACCESSION_VERSIONS=False):
                self.assertEqual(len(accessions.check_setting()), errors)

    @override_settings(MUTINT_ACCESSIONS={})   # a site that numbers things draws more
    def test_off_issues_nothing_and_refuses_to_be_told_one(self):
        experiment = make(User.objects.create(username="u"))
        accessions.ensure(experiment)
        self.assertIsNone(experiment.accession)
        self.assertEqual(IssuedAccession.objects.count(), 0)
        with self.assertRaises(AccessionError):
            accessions.claim(experiment, "TSTX000001")
        with self.assertRaises(CommandError):
            call_command("accessions", "--assign", stdout=io.StringIO())


@ON
class IssuingTestCase(TestCase):

    def setUp(self):
        self.user = User.objects.create(username="u")
        self.experiment = make(self.user)

    def test_an_experiment_its_project_and_its_samples_in_page_order(self):
        accessions.ensure(self.experiment)
        self.assertEqual(self.experiment.accession, "TSTX000001")
        self.assertEqual(Project.objects.get().accession, "TSTP000001")
        self.assertEqual(held(self.experiment), ["TSTS000001", "TSTS000002"])

    def test_again_changes_nothing_and_a_new_sample_gets_the_next(self):
        accessions.ensure(self.experiment)
        Sample.objects.create(name="new", population=Population.objects.get(), time_point=1)
        accessions.ensure(self.experiment)
        self.assertEqual(held(self.experiment), ["TSTS000003", "TSTS000001", "TSTS000002"])
        self.assertEqual(self.experiment.accession, "TSTX000001")

    def test_ensure_with_nothing_to_do_only_looks(self):
        accessions.ensure(self.experiment)
        with self.assertNumQueries(4):   # samples, project, experiment, and the object read back
            accessions.ensure(self.experiment)

    def test_renaming_and_moving_keep_it(self):
        accessions.ensure(self.experiment)
        self.experiment.name = "other"
        self.experiment.project = Project.objects.create(name="elsewhere", user=self.user)
        self.experiment.save()
        accessions.ensure(self.experiment)
        self.experiment.refresh_from_db()
        self.assertEqual(self.experiment.accession, "TSTX000001")

    def test_a_deleted_number_is_never_used_again(self):
        accessions.ensure(self.experiment)
        Project.objects.update(deleted_at=timezone.now() - timedelta(days=1000))
        call_command("purge_deleted", stdout=io.StringIO())
        self.assertEqual(Sample.objects.count(), 0)
        self.assertEqual(set(IssuedAccession.objects.values_list("state", flat=True)), {"retired"})
        again = make(self.user)
        accessions.ensure(again)
        self.assertEqual(again.accession, "TSTX000002")
        self.assertEqual(held(again), ["TSTS000003", "TSTS000004"])

    def test_past_six_digits(self):
        accessions.reserve("sample", [999999])
        accessions.ensure(self.experiment)
        self.assertEqual(held(self.experiment), ["TSTS1000000", "TSTS1000001"])
        self.assertEqual(accessions.parse("TSTS1000000"), ("sample", 1000000))
        self.assertIsNone(accessions.parse("TSTS0000001"))

    def test_assign_numbers_everything_oldest_first(self):
        second = make(self.user, "second")
        out = io.StringIO()
        call_command("accessions", "--assign", "--dry-run", stdout=out)
        self.assertIn("Would number 2 projects, 2 experiments, 4 samples.", out.getvalue())
        self.assertEqual(IssuedAccession.objects.count(), 0)
        call_command("accessions", "--assign", stdout=io.StringIO())
        second.refresh_from_db()
        self.assertEqual(second.accession, "TSTX000002")
        self.assertEqual(list(Sample.objects.order_by("pk").values_list("accession", flat=True)),
                         ["TSTS00000%d" % n for n in (1, 2, 3, 4)])
        out = io.StringIO()
        call_command("accessions", "--list", stdout=out)
        self.assertEqual(len(out.getvalue().splitlines()), 1 + 8)

    def test_assign_asks_the_database_no_more_for_more_samples(self):
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as few:
            accessions.assign_all()
        make(self.user, "large", samples=60)
        with CaptureQueriesContext(connection) as many:
            accessions.assign_all()
        self.assertEqual(len(few), len(many))


@ON
class ClaimingTestCase(TestCase):

    def setUp(self):
        self.user = User.objects.create(username="u")
        self.experiment = make(self.user)

    def refused(self, obj, accession, saying):
        with self.assertRaisesMessage(AccessionError, saying):
            accessions.claim(obj, accession)

    def test_a_claimed_number_is_kept_and_followed(self):
        accessions.claim(self.experiment, "TSTX000050")
        accessions.ensure(self.experiment)
        self.assertEqual(Experiment.objects.get().accession, "TSTX000050")
        other = make(self.user, "other")
        accessions.ensure(other)
        self.assertEqual(other.accession, "TSTX000051")
        accessions.claim(other, "TSTX000051")   # its own: nothing to do

    def test_what_is_refused(self):
        other = make(self.user, "other")
        accessions.ensure(other)
        self.refused(self.experiment, "TSTX000001", "belongs to another experiment")
        self.refused(self.experiment, "TSTS000009", "the number of a sample")
        self.refused(self.experiment, "TSTX9", "not an accession number")
        self.refused(self.experiment, "TSTX000000", "not an accession number")
        self.refused(other, "TSTX000009", "already has the number")
        other.delete()
        self.refused(self.experiment, "TSTX000001", "was deleted")
        accessions.claim(self.experiment, "TSTX000001", revive=True)

    def test_a_reserved_number_waits_for_its_claim(self):
        self.assertEqual(accessions.reserve("experiment", [2, 1], "old site"),
                         ["TSTX000001", "TSTX000002"])
        accessions.reserve("experiment", [1], "again")
        accessions.ensure(self.experiment)
        self.assertEqual(self.experiment.accession, "TSTX000003")
        accessions.claim(make(self.user, "old"), "TSTX000001")
        row = IssuedAccession.objects.get(accession="TSTX000001")
        self.assertEqual((row.state, row.note), ("live", "again"))
        with self.assertRaisesMessage(AccessionError, "Already issued: TSTX000001"):
            accessions.reserve("experiment", [1, 7])
        self.assertFalse(IssuedAccession.objects.filter(number=7).exists())


@ON
class SimultaneousTestCase(TransactionTestCase):

    def test_two_at_once_get_different_numbers(self):
        user = User.objects.create(username="u")
        experiments = [make(user, "e%d" % n) for n in range(2)]
        first_has_issued, errors = threading.Event(), []

        def slow():
            try:
                with transaction.atomic():
                    accessions.ensure(Experiment.objects.get(pk=experiments[0].pk))
                    first_has_issued.set()
                    # Uncommitted, so the other must wait for it rather than read past it.
                    other.join(0.5)
            except Exception as error:
                errors.append(error)
            finally:
                connection.close()

        def quick():
            try:
                first_has_issued.wait(10)
                accessions.ensure(Experiment.objects.get(pk=experiments[1].pk))
            except Exception as error:
                errors.append(error)
            finally:
                connection.close()

        other = threading.Thread(target=quick)
        one = threading.Thread(target=slow)
        one.start()
        other.start()
        one.join()
        other.join()
        self.assertEqual(errors, [])
        self.assertEqual(sorted(Experiment.objects.values_list("accession", flat=True)),
                         ["TSTX000001", "TSTX000002"])
        self.assertEqual(Sample.objects.values("accession").distinct().count(), 4)


@ON
class PagesTestCase(TestCase):

    def setUp(self):
        self.user = User.objects.create_user("u", password="pw")
        self.experiment = make(self.user)
        accessions.ensure(self.experiment)
        self.project = self.experiment.project
        self.sample = Sample.objects.get(time_point=100)
        self.client.force_login(self.user)
        self.pages = {
            "/project/": ("TSTP000001",),
            "/project/%d/" % self.project.pk: ("TSTP000001", "TSTX000001"),
            "/experiment/": ("TSTX000001",),
            "/stats/?experiment_id=%d" % self.experiment.pk: ("TSTP000001", "TSTX000001"),
            "/experiment/%d/samples/" % self.experiment.pk: ("TSTX000001", "TSTS000001", "TSTS000002"),
            "/mutations/breseq?experiment_id=%d&sample_id=%d" % (self.experiment.pk, self.sample.pk):
                ("TSTX000001", "TSTS000001"),
            "/counts/?experiment_id=%d" % self.experiment.pk: ("TSTX000001", "TSTS000001"),
            "/experiment/%d/samples/metadata.csv" % self.experiment.pk: ("TSTS000001",),
            "/export/experiment_index?project_id=null&experiment_ids=%d" % self.experiment.pk:
                ("TSTX000001",),
        }

    def body(self, url):
        answer = self.client.get(url, follow=True)
        self.assertEqual(answer.status_code, 200, url)
        return answer.content.decode()

    def test_each_page_shows_them(self):
        for url, wanted in self.pages.items():
            text = self.body(url)
            for accession in wanted:
                with self.subTest(url=url, accession=accession):
                    self.assertIn(accession, text)

    def test_off_no_page_says_a_word(self):
        with override_settings(MUTINT_ACCESSIONS={}):
            for url in self.pages:
                with self.subTest(url):
                    text = self.body(url)
                    self.assertNotIn("TST", text)
                    self.assertNotIn("mutint-accession", text)
                    self.assertNotIn(">Accession<", text)
            self.assertNotIn("accession number", self.body("/search/"))

    def test_the_tables_have_an_accession_column_first(self):
        for url in list(self.pages)[:3] + ["/experiment/%d/samples/" % self.experiment.pk]:
            with self.subTest(url):
                text = self.body(url)
                headings = [h for h in re.findall(r"<th[^>]*>([^<]*)</th>", text) if h.strip()]
                self.assertEqual(headings[0], "Accession")
                if "samples" not in url:   # and the rows still open in order of name
                    self.assertIn("order: [[2, 'asc']]", text)

    def test_one_without_a_number_shows_normally(self):
        waiting = make(self.user, "waiting", project=self.project)
        self.assertIn("waiting", self.body("/stats/?experiment_id=%d" % waiting.pk))
        self.assertNotIn("None", self.body("/experiment/%d/samples/metadata.csv" % waiting.pk))

    def test_the_spreadsheet_goes_back_in_and_renumbers_nothing(self):
        from mutint_import import metadata
        text = self.body("/experiment/%d/samples/metadata.csv" % self.experiment.pk)
        self.assertTrue(text.splitlines()[0].endswith(",accession"))
        row = metadata.parse(text.encode()).lookup("s1")
        self.assertEqual(row.sample, "c1")

    def test_the_address_of_each(self):
        for accession, target in (
                ("TSTP000001", "/project/%d/" % self.project.pk),
                ("tstx000001", "/stats/?experiment_id=%d" % self.experiment.pk),
                ("TSTS000001", "/mutations/breseq?experiment_id=%d&sample_id=%d"
                 % (self.experiment.pk, self.sample.pk))):
            with self.subTest(accession):
                self.assertRedirects(self.client.get("/" + accession), target,
                                     fetch_redirect_response=False)
                self.assertRedirects(self.client.get("/search/", {"gene": accession}), target,
                                     fetch_redirect_response=False)

    def test_private_deleted_and_unknown_are_one_answer(self):
        self.client.logout()
        unknown = self.client.get("/TSTX000099")
        private = self.client.get("/TSTX000001")
        self.assertEqual((unknown.status_code, private.status_code), (404, 404))
        self.assertEqual(unknown.content.decode().replace("TSTX000099", ""),
                         private.content.decode().replace("TSTX000001", ""))
        self.assertIsNone(accessions.find("TSTS000001", AnonymousUser()))
        Project.objects.update(is_public=True)
        self.assertEqual(self.client.get("/TSTX000001").status_code, 302)
        Experiment.objects.update(deleted_at=timezone.now())
        self.assertEqual(self.client.get("/TSTX000001").status_code, 404)
        self.assertEqual(self.client.get("/TSTS000001").status_code, 404)
        with override_settings(MUTINT_ACCESSIONS={}):
            self.assertEqual(self.client.get("/TSTP000001").status_code, 404)

    def test_what_the_site_makes_is_numbered(self):
        self.client.post("/project/create/", {"name": "made", "experiment": "first"})
        self.client.post("/experiment/create/", {"name": "second", "project": self.project.pk})
        self.assertEqual(Project.objects.count(), 2)
        self.assertEqual(Experiment.objects.count(), 3)
        self.assertEqual(accessions.unnumbered(), {"project": [], "experiment": [], "sample": []})
