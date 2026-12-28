"""Search: what each field finds, the three ways it is shown, and that no address reaches past what the
reader can open."""

import shutil
import tempfile
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from mutint_experiment.models import Experiment, Population, Project, StudyCategory
from mutint_import import breseq_folder
from mutint_import.tests import breseq_fixture
from mutint_sample.models import Sample

GD = """#=GENOME_DIFF\t1.0
#=REFSEQ\ttest_ref
SNP\t1\t.\ttest_ref\t100\tA\tgene_name=thrA\tgene_product=aspartokinase\tfrequency=1
"""


class SearchPageTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create(
            username="tester", email="t@e.com", is_active=True, is_staff=True,
            is_superuser=True)
        self.client.force_login(self.user)
        self.drop = tempfile.mkdtemp()
        self.store = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.drop, True)
        self.addCleanup(shutil.rmtree, self.store, True)
        patcher = override_settings(MUTINT_STORE_DIR=self.store)
        patcher.enable()
        self.addCleanup(patcher.disable)
        breseq_fixture.write_sample(self.drop, "1-1-1-1", gd_text=GD)
        breseq_folder.import_breseq_folders(
            self.drop, project_name="P", experiment_name="e", owner_name="tester")

    def _search(self, **params):
        return self.client.get("/search/", params)

    def _found(self, **params):
        """`(samples, experiments)` a search finds."""
        found = self._search(**params).context["found"]
        return found.sample_count, found.experiment_count

    def _second(self, name, gd=GD, project="P2"):
        drop = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, drop, True)
        breseq_fixture.write_sample(drop, "1-1-1-1", gd_text=gd)
        breseq_folder.import_breseq_folders(
            drop, project_name=project, experiment_name=name, owner_name="tester")
        return Experiment.objects.get(name=name)

    def test_the_form_renders_without_a_query(self):
        response = self._search()
        self.assertEqual(200, response.status_code)
        self.assertNotIn("found", response.context)

    def test_every_field_is_optional(self):
        """A shared link carries only what it uses. One missing field used to be an error page."""
        for params, found in (
                ({"gene": "THRA"}, (1, 1)), ({"gene": "thr*"}, (1, 1)), ({"gene": "*rA"}, (1, 1)),
                ({"gene": "nosuchgene, thrA"}, (1, 1)), ({"gene": "thr* -thrA"}, (0, 0)),
                ({"gene": "nosuchgene"}, (0, 0)), ({"mut_type": "snp"}, (1, 1)),
                ({"mut_type": "DEL"}, (0, 0)), ({"ref_seq": "test_ref"}, (1, 1)),
                ({"min_pos": "100", "max_pos": "1,000"}, (1, 1)), ({"min_pos": "101"}, (0, 0)),
                ({"min_freq": "0.5"}, (1, 1)), ({"max_freq": "0.5"}, (0, 0))):
            with self.subTest(params):
                self.assertEqual(found, self._found(**params))

    def test_what_cannot_be_searched_says_why(self):
        for params in ({"min_pos": "9", "max_pos": "2"}, {"min_pos": "x"}, {"min_freq": "x"},
                       {"project": "x"}, {"category": "nope"}):
            with self.subTest(params):
                self.assertContains(self._search(gene="thrA", **params), 'id="search-message"')

    def test_the_three_views(self):
        experiment = Experiment.objects.get()
        self.assertContains(self._search(gene="thrA"),
                            'data-detail="/search/experiment/%d/?gene=thrA"' % experiment.pk)
        response = self._search(gene="thrA", view="mutations")
        self.assertEqual(1, response.context["mutation_total"])
        html = self._search(gene="thrA", view="samples").content.decode()
        self.assertIn("data-mutation-matrix", html)
        # Spans experiments, so the sample says which experiment it is from ...
        self.assertIn("e 1 / 1 / 1-1", html)
        # ... and there is no experiment for the matrix to remember a sample selection for.
        self.assertIn('data-experiment-id=""', html)
        with mock.patch("mutint_search.results.MOST_CELLS", 0):
            self.assertContains(self._search(gene="thrA", view="samples"), "search-too-large")

    def test_an_experiments_row_opens_on_its_mutations_and_samples(self):
        experiment = Experiment.objects.get()
        url = "/search/experiment/%d/" % experiment.pk
        response = self.client.get(url, {"gene": "thrA"})
        self.assertContains(response, "/mutations/breseq?experiment_id=%d" % experiment.pk)
        self.assertEqual(1, response.context["total"])
        self.assertEqual(404, self.client.get(url).status_code)
        self.client.logout()
        self.assertEqual(404, self.client.get(url, {"gene": "thrA"}).status_code)

    def test_one_mutation_in_two_experiments_is_one_line(self):
        self._second("e2", GD + "SNP\t2\t.\ttest_ref\t120\tA\tfrequency=1\n")
        response = self._search(ref_seq="test_ref", view="mutations")
        self.assertEqual([2, 1], [len(row["experiments"]) for row in response.context["mutations"]])
        self.assertEqual(2, response.context["mutation_total"])
        with mock.patch("mutint_search.results.MOST_MUTATIONS", 1):
            response = self._search(ref_seq="test_ref", view="mutations")
        self.assertEqual((1, 2), (len(response.context["mutations"]),
                                  response.context["mutation_total"]))

    def test_an_ancestors_mutations_are_left_out(self):
        experiment = self._second("e2")
        experiment.set_ancestor(Sample.objects.get(population__experiment=experiment), self.user)
        self.assertEqual((1, 1), self._found(gene="thrA"))

    def test_a_label_takes_away_its_own_filter(self):
        project = Project.objects.get()
        response = self._search(gene="thrA", project=project.pk, min_pos="5", max_pos="500")
        self.assertEqual(
            [("Project: P", "gene=thrA&min_pos=5&max_pos=500"),
             ("Position: 5 to 500", "gene=thrA&project=%d" % project.pk)],
            [(one["text"], one["query"]) for one in response.context["active"]])

    def test_a_study_category_narrows_a_search_and_is_one_by_itself(self):
        Experiment.objects.get().categories.add(
            StudyCategory.objects.get(key="long-term-evolution"))
        for params, found in (({"category": "long-term-evolution"}, (1, 1)),
                              ({"category": "bioproduction", "gene": "thrA"}, (0, 0))):
            with self.subTest(params):
                self.assertEqual(found, self._found(**params))

    def test_naming_a_project_the_reader_cannot_open_finds_nothing(self):
        project = Project.objects.get()
        self.client.logout()
        for public, found in ((True, (1, 1)), (False, (0, 0))):
            Project.objects.update(is_public=public)
            for params in ({"project": project.pk}, {}):
                with self.subTest(public=public, params=params):
                    self.assertEqual(found, self._found(gene="thrA", **params))
        # Deleted, it is gone for a superuser too.
        self.client.force_login(self.user)
        Experiment.objects.get().soft_delete(self.user)
        self.assertEqual((0, 0), self._found(gene="thrA"))

    def test_the_menus_name_nothing_private(self):
        Population.objects.update(strain="SECRETSTRAIN")
        self.assertContains(self._search(), "SECRETSTRAIN")
        self.client.logout()
        response = self._search(project=Project.objects.get().pk)
        for private in ("SECRETSTRAIN", "test_ref", ">P<", "Project: P"):
            self.assertNotContains(response, private)
