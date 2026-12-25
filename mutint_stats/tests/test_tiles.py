"""The numbers that open an experiment's Overview and a project's page."""

from django.contrib.auth.models import User
from django.test import TestCase

from mutint_experiment.models import Experiment, Population, Project
from mutint_sample.models import Mutation, MutationCall, Sample


class TilesTestCase(TestCase):

    def setUp(self):
        self.user = User.objects.create(username="owner", is_active=True)
        self.client.force_login(self.user)
        self.project = Project.objects.create(name="P", user=self.user, is_public=True)
        self.experiment = Experiment.objects.create(name="E", project=self.project)
        one, two = (Population.objects.create(experiment=self.experiment, name=name)
                    for name in "12")
        # Both populations at time 100, and two samples at one of those places.
        self.first = self._sample(one, 100, "1", treatment="glucose")
        self._sample(one, 100, "2", treatment="glucose")
        self._sample(two, 100, "1", treatment="")
        ancestor = self._sample(
            Population.objects.create(experiment=self.experiment, name="0"), 0, "1",
            treatment="none")
        self._call(self.first, 1)
        self._call(self.first, 2)
        self._call(ancestor, 3)
        self.experiment.ancestor = ancestor
        self.experiment.save()

    def _sample(self, population, time_point, name, **fields):
        return Sample.objects.create(population=population, time_point=time_point, name=name,
                                     **fields)

    def _call(self, sample, position):
        MutationCall.objects.create(sample=sample, present=True, mutation=Mutation.objects.create(
            experiment=sample.population.experiment, mutation_type="SNP",
            start_position=position, sequence_change="A>T"))

    def tiles(self, url):
        response = self.client.get(url, follow=True)
        self.assertEqual(200, response.status_code)
        tiles = [(tile["word"], tile["number"]) for tile in response.context["tiles"]]
        self.assertEqual(response.context["count_bar"]["n"], dict(tiles)["Mutation"])
        return tiles

    def test_an_experiment_leaves_its_ancestor_out(self):
        self.assertEqual(
            [("Treatment", 1), ("Population", 2), ("Time point", 2), ("Sample", 3),
             ("Mutation", 2)],
            self.tiles("/stats/?experiment_id=%d" % self.experiment.id))

    def test_the_tiles_describe_the_whole_experiment_whatever_is_picked(self):
        url = "/stats/?experiment_id=%d" % self.experiment.id
        self.assertEqual(self.tiles(url), self.tiles(url + "&population=2"))

    def test_no_treatment_is_no_tile_and_nothing_at_all_still_renders(self):
        empty = Experiment.objects.create(name="empty", project=self.project)
        self.assertEqual(
            [("Population", 0), ("Time point", 0), ("Sample", 0), ("Mutation", 0)],
            self.tiles("/stats/?experiment_id=%d" % empty.id))

    def test_a_project_counts_its_live_experiments(self):
        gone = Experiment.objects.create(name="gone", project=self.project)
        self._call(self._sample(Population.objects.create(experiment=gone, name="1"), 1, "1"), 9)
        gone.soft_delete(self.user)
        self.assertEqual([("Experiment", 1), ("Sample", 3), ("Mutation", 2)],
                         self.tiles("/project/%d/" % self.project.id))

    def test_an_empty_project_renders(self):
        empty = Project.objects.create(name="empty", user=self.user)
        self.assertEqual([("Experiment", 0), ("Sample", 0), ("Mutation", 0)],
                         self.tiles("/project/%d/" % empty.id))
