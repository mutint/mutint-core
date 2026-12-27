"""The boxes at the top of the experiment overview: Description, Organism and Publication, each
only when there is something to put in it."""

from django.contrib.auth.models import User
from django.test import TestCase

from mutint_bibliome.models import Publication
from mutint_experiment.models import Experiment


class OverviewDescriptionTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create(username="owner", email="o@e.com", is_active=True)
        self.client.force_login(self.user)
        created = self.client.post(
            "/project/create/", {"name": "P", "experiment": "E"}).json()
        self.experiment = Experiment.objects.get(pk=created["experiment_id"])

    def _html(self):
        return self.client.get(
            "/stats?experiment_id=%d" % self.experiment.id, follow=True).content.decode()

    def test_nothing_to_say_means_no_panel(self):
        html = self._html()
        self.assertNotIn('id="experiment-description"', html)
        self.assertNotIn("Publication", html)

    def test_the_description_shows_without_a_publication_line(self):
        self.experiment.notes = "Thirty clones at four temperatures."
        self.experiment.save()
        html = self._html()
        self.assertIn('<div class="titled-box-title">Description</div>', html)
        self.assertIn("Thirty clones at four temperatures.", html)
        self.assertNotIn("Publication", html)

    def test_a_publication_nobody_described_is_its_link(self):
        Publication.objects.create(experiment=self.experiment,
                                   url="https://doi.org/10.1/x", title="10.1/x")
        html = self._html()
        self.assertNotIn('id="experiment-description"', html)
        self.assertIn('<div class="titled-box-title">Publication</div>', html)
        self.assertIn('href="https://doi.org/10.1/x" target="_blank" rel="noopener">10.1/x</a>', html)

    def test_a_described_publication_is_a_citation(self):
        Publication.objects.create(
            experiment=self.experiment, url="https://doi.org/10.1/x", title="10.1/x",
            details={"title": "A <paper>", "authors": [{"family": "One", "given": "Ann B."}],
                     "journal": "Nature", "volume": "5", "pages": "1-9", "year": 2016})
        html = self._html()
        for text in ("A &lt;paper&gt;", "One AB", "<i>Nature</i> 5:1–9 (2016)", "doi:10.1/x"):
            self.assertIn(text, html)

    def test_the_organism_has_its_own_box(self):
        self.experiment.organism = "Escherichia coli"
        self.experiment.save()
        html = self._html()
        self.assertIn('id="experiment-organism"', html)
        self.assertIn('<div class="titled-box-body">Escherichia coli</div>', html)
