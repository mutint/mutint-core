"""The Description panel at the top of the experiment overview.

It shows the experiment's own words (the `notes` column) and its publications, each only
when there is something to show, and nothing at all when there is neither. It was headed
Notes and always said "Publication: None" for an experiment with no paper.
"""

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
        self.assertIn('<div class="panel-heading">Description</div>', html)
        self.assertIn("Thirty clones at four temperatures.", html)
        self.assertNotIn("Publication", html)

    def test_a_publication_alone_shows_the_panel(self):
        Publication.objects.create(experiment=self.experiment,
                                   url="https://doi.org/10.1/x", title="A paper")
        html = self._html()
        self.assertIn('id="experiment-description"', html)
        self.assertIn('Publication: <a href="https://doi.org/10.1/x">A paper</a>', html)
