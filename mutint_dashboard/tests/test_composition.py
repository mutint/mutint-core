"""What the Overview's ring and map are drawn from: the reader's own experiments."""

from django.contrib.auth.models import AnonymousUser, User
from django.test import TestCase

from mutint_dashboard.composition import composition
from mutint_dashboard.util import rebuild_mutation_counts
from mutint_experiment.models import Experiment, Population, Project
from mutint_sample.models import Mutation, MutationCall, Sample


class CompositionTestCase(TestCase):

    def setUp(self):
        self.owner = User.objects.create(username="owner", is_active=True)
        public = Project.objects.create(name="Open", user=self.owner, is_public=True)
        private = Project.objects.create(name="Closed", user=self.owner, is_public=False)
        self.shown = self._experiment("shown", public, 2, organism="Escherichia coli B",
                                      lineage=[{"rank": "phylum", "name": "Pseudomonadota"},
                                               {"rank": "genus", "name": "Escherichia"},
                                               {"rank": "species", "name": "Escherichia coli"}])
        self.hidden = self._experiment("secret-name", private, 3, organism="Escherichia albertii")

    def _experiment(self, name, project, mutations, **fields):
        experiment = Experiment.objects.create(name=name, project=project, **fields)
        sample = Sample.objects.create(
            population=Population.objects.create(experiment=experiment, name="1"),
            time_point=1, name="1")
        for position in range(mutations):
            MutationCall.objects.create(sample=sample, present=True, mutation=Mutation.objects.create(
                experiment=experiment, mutation_type="SNP", start_position=position,
                sequence_change="A>T"))
        return experiment

    def by_name(self, user):
        rebuild_mutation_counts()
        return {entry["name"]: entry for entry in composition(user)}

    def test_a_private_experiment_never_reaches_somebody_who_cannot_open_it(self):
        self.assertEqual(["shown"], list(self.by_name(AnonymousUser())))
        page = self.client.get("/dashboard")
        self.assertNotContains(page, "secret-name")
        self.assertNotContains(page, "albertii")
        self.assertContains(page, "1 you can open")
        self.assertEqual(5, page.context["count_bar"]["n"], "the bar is the whole installation")

        self.client.force_login(self.owner)
        self.assertContains(self.client.get("/dashboard"), "secret-name")

    def test_the_counts_add_up(self):
        entries = self.by_name(self.owner)
        self.assertEqual({"shown": 2, "secret-name": 3},
                         {name: entry["mutations"] for name, entry in entries.items()})
        self.assertEqual([1, 1], [entry["samples"] for entry in entries.values()])

    def test_the_ancestor_is_not_a_sample(self):
        self.shown.ancestor = Sample.objects.get(population__experiment=self.shown)
        self.shown.save()
        self.assertEqual((0, 0), tuple(self.by_name(self.owner)["shown"][k]
                                       for k in ("samples", "mutations")))

    def test_a_deleted_experiment_is_absent(self):
        self.shown.soft_delete(self.owner)
        self.assertEqual(["secret-name"], list(self.by_name(self.owner)))

    def test_an_unplaced_genus_takes_the_phylum_of_a_placed_one(self):
        self.assertEqual(["Pseudomonadota", "Escherichia", "Escherichia albertii", None],
                         self.by_name(self.owner)["secret-name"]["taxa"])

    def test_with_nothing_to_draw_there_is_no_section(self):
        for experiment in Experiment.objects.all():
            experiment.soft_delete(self.owner)
        self.assertNotContains(self.client.get("/dashboard"), 'id="overview-plots"')
