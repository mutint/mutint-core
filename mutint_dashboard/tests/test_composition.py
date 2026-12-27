"""What the Overview's ring and map are drawn from: the reader's own experiments."""

from unittest import mock

from django.contrib.auth.models import AnonymousUser, User
from django.test import TestCase

from mutint_dashboard import composition as composition_module
from mutint_dashboard.composition import (composition, organism_count, pictured_organisms,
                                          taxon_counts, taxon_ranks)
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

    def test_the_old_address_redirects(self):
        for old in ("/dashboard", "/dashboard/"):
            self.assertRedirects(self.client.get(old), "/overview", status_code=301)

    def test_a_private_experiment_never_reaches_somebody_who_cannot_open_it(self):
        self.assertEqual(["shown"], list(self.by_name(AnonymousUser())))
        page = self.client.get("/overview")
        self.assertNotContains(page, "secret-name")
        self.assertNotContains(page, "albertii")
        self.assertEqual(5, page.context["count_funnel"]["n"], "the funnel is the whole installation")

        self.client.force_login(self.owner)
        self.assertContains(self.client.get("/overview"), "secret-name")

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

    def test_organisms_are_species_across_the_installation(self):
        coli = {"rank": "species", "name": "Escherichia coli", "tax_id": 562}
        project = self.shown.project
        self._experiment("k12", project, 0, organism="Escherichia coli K-12", lineage=[coli])
        self._experiment("renamed", project, 0, organism="Escherichia coli",
                         lineage=[dict(coli, name="Escherichia colorum")])
        self._experiment("unnamed", project, 0)
        # E. coli under two names and three strains, and the private E. albertii.
        self.assertEqual(2, organism_count())
        self.assertIn(("Organism", 2), [(tile["word"], tile["number"]) for tile in
                                        self.client.get("/overview").context["tiles"]])
        self.hidden.soft_delete(self.owner)
        self.assertEqual(1, organism_count())

    def test_the_pictures_are_of_what_the_reader_can_open_and_the_counts_of_everything(self):
        for name in ("k12", "b"):
            self._experiment(name, self.shown.project, 0, organism="Bacillus subtilis " + name)
        with mock.patch.object(composition_module, "image_for",
                               lambda organism, lineage: {"path": organism.split()[1]}):
            stranger = [each["path"] for each in pictured_organisms(AnonymousUser())]
            owner = [each["path"] for each in pictured_organisms(self.owner)]
        self.assertEqual(["subtilis", "coli"], stranger)
        self.assertEqual(["subtilis", "coli", "albertii"], owner)
        self.assertEqual({"phylum": 1, "class": 0, "order": 0, "family": 0, "genus": 2, "species": 3},
                         taxon_counts())

        # A lineage with the higher ranks places the others of its genus too.
        self.shown.lineage = [{"rank": "order", "name": "Enterobacterales"}] + self.shown.lineage
        self.shown.save()
        self.assertEqual(1, taxon_counts()["order"])

        self.assertEqual([("phylum", 1), ("order", 1), ("genera", 2), ("species", 3)],
                         [(row["word"], row["n"]) for row in taxon_ranks()])

    def test_no_organism_named_is_no_tile(self):
        Experiment.objects.update(organism="", lineage=[])
        self.assertNotIn("Organism", [tile["word"] for tile in
                                      self.client.get("/overview").context["tiles"]])

    def test_with_nothing_to_draw_there_is_no_section(self):
        for experiment in Experiment.objects.all():
            experiment.soft_delete(self.owner)
        self.assertNotContains(self.client.get("/overview"), 'id="overview-plots"')
