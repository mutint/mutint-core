"""The Overview's circles: one per sample, a row per population, grouped by treatment."""

from django.contrib.auth.models import User
from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext

from mutint_common.preferences import set_preference
from mutint_experiment.models import Experiment, Population, Project
from mutint_sample.models import Mutation, MutationCall, Sample
from mutint_stats.sample_circles import LARGEST, SMALLEST, diameter, sample_circles

from mutint_stats.util import mutation_counts


class DiameterTestCase(SimpleTestCase):

    def test_the_area_follows_the_square_root_of_the_count(self):
        """Sixteen times the mutations is four times the area, so twice the diameter."""
        self.assertEqual(LARGEST, diameter(1600, 1600))
        self.assertEqual(LARGEST / 2, diameter(100, 1600))

    def test_a_few_or_no_mutations_is_still_something_to_point_at(self):
        self.assertEqual(SMALLEST, diameter(1, 1000000))
        self.assertEqual(SMALLEST, diameter(0, 5))
        self.assertEqual(SMALLEST, diameter(0, 0))


class SampleCirclesTestCase(TestCase):

    def setUp(self):
        self.experiment = Experiment.objects.create(name="E", project=Project.objects.create(
            name="P", is_public=True, user=User.objects.create(username="owner")))
        self.one, self.two = (
            Population.objects.create(experiment=self.experiment, name=name) for name in ("A-1", "A-2"))
        self.late = self.sample(self.one, 500, "1", mutations=16)
        self.early = self.sample(self.one, 0, "1", mutations=1)
        self.untimed = self.sample(self.one, None, "9")
        self.other = self.sample(self.two, 500, "1", mutations=2)

    def sample(self, population, time_point, name, mutations=0, **fields):
        sample = Sample.objects.create(population=population, time_point=time_point, name=name, **fields)
        for _ in range(mutations):
            self.call(sample, Mutation.objects.create(
                experiment=self.experiment, mutation_type="SNP", start_position=1, sequence_change="A>T"))
        return sample

    def call(self, sample, mutation):
        MutationCall.objects.create(sample=sample, mutation=mutation, present=True, frequency="1.0000")

    def treat(self, **by_name):
        for name, treatment in by_name.items():
            Sample.objects.filter(pk=getattr(self, name).pk).update(treatment=treatment)

    def layout(self):
        """`[(treatment, [(population, [(time label, [sample ids])])])]`"""
        return [(group["treatment"], [
            (row["population"], [(time["label"], [c["id"] for c in time["samples"]]) for time in row["times"]])
            for row in group["rows"]]) for group in sample_circles(self.experiment)["groups"]]

    def circles(self):
        return {c["id"]: c for group in sample_circles(self.experiment)["groups"]
                for row in group["rows"] for time in row["times"] for c in time["samples"]}

    def test_a_row_per_population_in_time_order_with_the_untimed_last(self):
        self.assertEqual([("", [
            ("A-1", [("0", [self.early.pk]), ("500", [self.late.pk]), ("", [self.untimed.pk])]),
            ("A-2", [("500", [self.other.pk])])])], self.layout())

    def test_without_treatments_the_color_is_the_populations(self):
        circles = self.circles()
        self.assertEqual([0, 0, 1], [circles[s.pk]["palette"] for s in (self.early, self.late, self.other)])

    def test_a_population_split_across_treatments_has_a_row_in_each_and_the_blank_come_last(self):
        self.treat(early="glucose", late="acetate", other="glucose")
        self.assertEqual([
            ("acetate", [("A-1", [("500", [self.late.pk])])]),
            ("glucose", [("A-1", [("0", [self.early.pk])]), ("A-2", [("500", [self.other.pk])])]),
            ("", [("A-1", [("", [self.untimed.pk])])])], self.layout())
        circles = self.circles()
        self.assertEqual([0, 1, 1, "none"], [
            circles[s.pk]["palette"] for s in (self.late, self.early, self.other, self.untimed)])
        html = self.client.get("/stats/", {"experiment_id": self.experiment.id}).content.decode()
        self.assertIn(">acetate</div>", html)
        self.assertIn(">No treatment</div>", html)

    def test_the_ancestor_has_no_circle_and_its_mutations_are_not_counted(self):
        shared = Mutation.objects.filter(mutationcall__sample=self.late).first()
        self.call(self.other, shared)
        self.assertEqual(3, self.circles()[self.other.pk]["mutations"])
        self.experiment.set_ancestor(self.late)
        circles = self.circles()
        self.assertNotIn(self.late.pk, circles)
        self.assertEqual(2, circles[self.other.pk]["mutations"])

    def test_each_circle_links_to_its_mutations_and_says_what_it_is(self):
        Sample.objects.filter(pk=self.late.pk).update(is_hypermutator=True, is_clonal=False)
        html = self.client.get("/stats/", {"experiment_id": self.experiment.id}).content.decode()
        self.assertEqual(4, html.count('<a class="sample-circle '))
        self.assertEqual(1, html.count("sample-circle-empty\""))
        circle = html[html.index("sample_id=%d\"><i" % self.late.pk):]
        circle = circle[:circle.index("</a>")]
        for words in ("16 mutations", "Population A-1, time point 500", "Mixed, Mutator"):
            self.assertIn(words, circle)

    def tubes(self):
        """`[(treatment, [(population, {sample id: its circle})])]`"""
        return [(group["treatment"], [(row["population"], {c["id"]: c for c in row["tube"]})
                                      for row in group["rows"]])
                for group in sample_circles(self.experiment)["groups"]]

    def test_a_tube_holds_its_populations_samples_shaded_by_time_the_largest_first(self):
        (_, [(first, one), (second, two)]), = self.tubes()
        self.assertEqual(["A-1", "A-2"], [first, second])
        self.assertEqual([self.late.pk, self.early.pk, self.untimed.pk], list(one))
        self.assertEqual([self.other.pk], list(two))
        self.assertGreater(one[self.early.pk]["grey"], one[self.late.pk]["grey"])
        self.assertIsNone(one[self.untimed.pk]["grey"])
        self.assertEqual(one[self.late.pk]["grey"], two[self.other.pk]["grey"])

    def test_a_population_split_across_treatments_is_a_tube_in_each(self):
        self.treat(early="glucose", late="acetate", other="glucose")
        self.assertEqual([
            ("acetate", [("A-1", [self.late.pk])]),
            ("glucose", [("A-1", [self.early.pk]), ("A-2", [self.other.pk])]),
            ("", [("A-1", [self.untimed.pk])])],
            [(name, [(population, list(circles)) for population, circles in rows])
             for name, rows in self.tubes()])

    def test_two_callers_of_one_mutation_count_it_once_as_the_samples_page_does(self):
        for call in list(MutationCall.objects.filter(sample=self.late)[:3]):
            MutationCall.objects.create(sample=self.late, mutation=call.mutation, present=True,
                                        frequency="0.5000", source="vcf")
        self.assertEqual(16, self.circles()[self.late.pk]["mutations"])
        self.assertEqual(16, mutation_counts([self.late.pk], self.experiment.id)[self.late.pk])

    def test_the_ancestor_is_in_no_tube(self):
        self.experiment.set_ancestor(self.late)
        self.assertNotIn(self.late.pk, [pk for _, rows in self.tubes() for _, tube in rows for pk in tube])

    def shown(self):
        html = self.client.get("/stats/", {"experiment_id": self.experiment.id}).content.decode()
        self.assertEqual(4, html.count('<a class="tube-sample"'))
        return ([view for view in ("tubes", "tiles") if 'data-samples-pane="%s">' % view in html]
                + ["within" if 'class="sample-circles sample-scale-within"' in html else "across"])

    def test_the_page_opens_on_tiles_across_populations_and_then_as_last_used(self):
        self.assertEqual(["tiles", "across"], self.shown())
        owner = User.objects.get(username="owner")
        self.client.force_login(owner)
        self.assertEqual(["tiles", "across"], self.shown())
        set_preference(owner, "overview.samples_view", "tubes")
        set_preference(owner, "overview.samples_scale", "within")
        self.assertEqual(["tubes", "within"], self.shown())

    def test_sizes_are_relative_to_the_experiment_or_to_the_population(self):
        circles = self.circles()
        late, other = circles[self.late.pk], circles[self.other.pk]
        self.assertEqual([LARGEST, LARGEST], [late["size"], late["size_within"]])
        self.assertLess(other["size"], LARGEST)
        self.assertEqual(LARGEST, other["size_within"])
        (_, [(_, one), (_, two)]), = self.tubes()
        one, two = one[self.late.pk], two[self.other.pk]
        self.assertGreater(one["across"][2], 2 * two["across"][2])
        self.assertGreater(two["within"][2], 2 * two["across"][2])

    def test_more_samples_ask_no_more_queries(self):
        def queries():
            with CaptureQueriesContext(connection) as captured:
                sample_circles(self.experiment)
            return len(captured)
        before = queries()
        for time_point in range(5):
            self.sample(self.two, time_point, "7", mutations=2)
        self.assertEqual(before, queries())

    def test_an_experiment_with_no_samples_says_so(self):
        empty = Experiment.objects.create(name="empty", project=self.experiment.project)
        self.assertContains(self.client.get("/stats/", {"experiment_id": empty.id}), "No samples yet.")
