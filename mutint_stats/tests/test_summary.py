"""The experiment Overview's bar: what the experiment holds, counted by the request."""

from django.contrib.auth.models import User
from django.test import TestCase

from mutint_curate import history
from mutint_curate.models import KIND_DELETE
from mutint_experiment.models import Experiment, Population, Project
from mutint_sample.models import Mutation, MutationCall, Sample


class SummaryTestCase(TestCase):

    def setUp(self):
        self.experiment = Experiment.objects.create(
            name="E", project=Project.objects.create(
                name="P", is_public=True, user=User.objects.create(username="owner")))
        population = Population.objects.create(experiment=self.experiment, name="1")
        self.samples = [Sample.objects.create(population=population, time_point=t, name="1")
                        for t in (100, 200)]
        self.snp = self._mutation("SNP", "nonsynonymous")
        for sample in self.samples:
            self._observe(sample, self.snp)

    def _mutation(self, mutation_type, snp_type=""):
        return Mutation.objects.create(
            experiment=self.experiment, mutation_type=mutation_type, start_position=1,
            sequence_change="A>T", snp_type=snp_type, gene="thrA")

    def _observe(self, sample, mutation, frequency="1.0000"):
        return MutationCall.objects.create(sample=sample, mutation=mutation, present=True,
                                           frequency=frequency)

    def bar(self):
        response = self.client.get("/stats/", {"experiment_id": self.experiment.id})
        segments = response.context["count_bar"]["data"]["bars"][0]["segments"]
        return {key: segment["all"] for key, segment in segments.items()}

    def test_a_mutation_in_two_samples_counts_once(self):
        self.assertEqual({"nonsynonymous": 1}, self.bar())

    def test_it_is_not_filtered(self):
        """The page summarizes what the experiment holds; a frequency cutoff is for reading
        rows."""
        self._observe(self.samples[0], self._mutation("MOB"), frequency="0.0100")
        self.client.post("/filter/set", {"experiment_id": self.experiment.id, "min_freq": "50"})
        self.assertEqual({"nonsynonymous": 1, "mob": 1}, self.bar())

    def test_it_follows_an_edit(self):
        """Nothing is stored, so there is nothing to go stale."""
        history.apply_edits(self.experiment, None, KIND_DELETE,
                            removals=list(self.snp.mutationcall_set.all()))
        self.assertEqual({}, self.bar())
