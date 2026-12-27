"""The Counts page: an experiment's mutations by kind, per sample or per population."""

import json
import os
import shutil
import subprocess
import unittest

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase

import mutint_common
from mutint_common.glyphs import BAR_CATEGORIES
from mutint_experiment.models import Experiment, Population
from mutint_filter.view_filter import ViewFilter
from mutint_sample.models import Mutation, MutationCall, Sample
from mutint_stats.counts import count_funnel, experiment_counts


class CountsFixture(TestCase):
    """Two populations. Population 1 has two time points sharing one SNP; population 2 has one
    sample. A further sample is the designated ancestor."""

    def setUp(self):
        self.user = User.objects.create(username="owner", email="o@e.com", is_active=True)
        self.client.force_login(self.user)
        created = self.client.post(
            "/project/create/", {"name": "P", "experiment": "E"}).json()
        self.experiment = Experiment.objects.get(pk=created["experiment_id"])

        self.early = self._sample(1, 100)
        self.late = self._sample(1, 200)
        self.other = self._sample(2, 100)
        self.ancestor = self._sample(0, 0)

        self.shared = self._mutation("SNP", "nonsynonymous", gene="thrA", position=10)
        self.nonsense = self._mutation("SNP", "nonsense", gene="thrB", position=20,
                                       inactivates=["thrB"])
        self.deletion = self._mutation("DEL", "", gene="thrC", position=30, size=200,
                                       category="large_deletion", inactivates=["thrC"])
        self.mob = self._mutation("MOB", "", gene="lacZ", position=40)
        self.ancestral = self._mutation("SNP", "synonymous", gene="araA", position=50)

        self._observe(self.early, self.shared)
        self._observe(self.late, self.shared)
        self._observe(self.late, self.nonsense, frequency=0.3)
        self._observe(self.other, self.deletion)
        self._observe(self.other, self.mob)
        for sample in (self.early, self.late, self.other, self.ancestor):
            self._observe(sample, self.ancestral)
        self.experiment.ancestor = self.ancestor
        self.experiment.save()

    def _sample(self, population, time_point):
        row, _ = Population.objects.get_or_create(experiment=self.experiment, name=population)
        return Sample.objects.create(
            population=row, time_point=time_point, name="1", is_clonal=True,
            source_name="%d-%d-1-1" % (population, time_point))

    def _mutation(self, mutation_type, snp_type, gene, position, size=1, category="",
                  inactivates=()):
        return Mutation.objects.create(
            experiment=self.experiment, mutation_type=mutation_type, start_position=position,
            sequence_change="%s@%d" % (mutation_type, position), snp_type=snp_type, gene=gene,
            mutation_category=category,
            supplemental_data=Mutation.genome_diff_container({"size": size}),
            annotation={"genes_inactivated": list(inactivates)} if inactivates else {})

    def _observe(self, sample, mutation, frequency=1.0):
        MutationCall.objects.create(sample=sample, mutation=mutation, present=True,
                                    frequency=frequency)

    def counts(self, view_filter=None):
        return experiment_counts(self.experiment, view_filter)


class CountingTestCase(CountsFixture):
    def bar(self, bars, label):
        return next(bar for bar in bars if bar["label"] == label)

    def test_each_sample_counts_its_own_calls_with_the_ancestor_subtracted(self):
        data = self.counts()
        self.assertEqual([self.early.label, self.late.label, self.other.label],
                         [bar["label"] for bar in data["by_sample"]])
        self.assertEqual([1, 2, 2], [bar["n"] for bar in data["by_sample"]])

    def test_a_population_counts_a_mutation_at_several_time_points_once(self):
        data = self.counts()
        self.assertEqual(["1", "2"], [bar["label"] for bar in data["by_population"]])
        one = self.bar(data["by_population"], "1")
        self.assertEqual(2, one["n"])
        self.assertEqual({"nonsynonymous": {"all": 1, "inactivating": 0},
                          "nonsense": {"all": 1, "inactivating": 1}}, one["segments"])

    def test_categories_come_from_the_glyph_and_inactivating_from_the_annotation(self):
        other = self.bar(self.counts()["by_sample"], self.other.label)
        self.assertEqual({"large_deletion": {"all": 1, "inactivating": 1},
                          "mob": {"all": 1, "inactivating": 0}}, other["segments"])

    def test_a_substitution_is_sized_from_its_stored_record(self):
        # Net +80 bases: only reading the record's `size` and `new_seq` makes this a large
        # insertion rather than a length-keeping substitution.
        sub = Mutation.objects.create(
            experiment=self.experiment, mutation_type="SUB", start_position=60,
            sequence_change="SUB@60", gene="thrD", mutation_category="large_substitution",
            supplemental_data=Mutation.genome_diff_container({"size": 2, "new_seq": "A" * 82}))
        self._observe(self.early, sub)
        early = self.bar(self.counts()["by_sample"], self.early.label)
        self.assertEqual(1, early["segments"]["large_insertion"]["all"])

    def test_the_readers_frequency_cutoff_applies(self):
        late = self.bar(self.counts(ViewFilter.parse(min_freq=50))["by_sample"], self.late.label)
        self.assertEqual(1, late["n"])
        self.assertNotIn("nonsense", late["segments"])

    def test_an_ignored_gene_drops_its_mutation(self):
        other = self.bar(self.counts(ViewFilter.parse(genes="lacZ"))["by_sample"], self.other.label)
        self.assertEqual(1, other["n"])
        self.assertNotIn("mob", other["segments"])

    def test_a_sample_with_nothing_keeps_its_bar(self):
        MutationCall.objects.filter(sample=self.early).delete()
        early = self.bar(self.counts()["by_sample"], self.early.label)
        self.assertEqual(0, early["n"])
        self.assertEqual({}, early["segments"])

    def test_each_bar_carries_what_it_is_colored_and_ordered_by(self):
        self.late.treatment = "42C"
        self.late.save()
        self.other.treatment = "37C"
        self.other.save()
        data = self.counts()
        early, late, other = data["by_sample"]
        self.assertEqual(("1", 200.0), (late["population"], late["time_point"]))
        self.assertEqual([0, 0, 1], [b["palette"] for b in data["by_sample"]])
        # Sorted treatments: 37C first. No treatment has no palette.
        self.assertEqual([None, 1, 0], [b["treatment_palette"] for b in data["by_sample"]])
        self.assertTrue(data["has_treatments"])
        self.assertEqual(["1", "2"], [b["population"] for b in data["by_population"]])
        self.assertEqual([0, 1], [b["palette"] for b in data["by_population"]])

    def test_the_payload_carries_the_categories(self):
        data = self.counts()
        self.assertEqual(["narrow", "wide"], [g["key"] for g in data["bar_groups"]])
        self.assertEqual("mob", data["bar_categories"][0]["key"])


class CountsPageTestCase(CountsFixture):
    def html(self, **params):
        return self.client.get("/counts/", {"experiment_id": self.experiment.id, **params})

    def test_the_page_renders_with_its_scripts_legend_and_filter(self):
        response = self.html()
        self.assertEqual(200, response.status_code)
        html = response.content.decode()
        self.assertIn('id="counts-data"', html)
        self.assertIn("js/count_bars.js", html)
        self.assertIn("js/counts.js", html)
        self.assertIn('data-counts-export="png"', html)
        self.assertIn("js/svg_png.js", html)
        self.assertIn("<legend>Base substitutions</legend>", html)
        self.assertIn('data-lump="population"', html)
        self.assertNotIn('data-count-axis', html)

    def test_the_treatment_orders_and_coloring_need_a_treatment(self):
        html = self.html().content.decode()
        self.assertIn('data-role="counts-color"', html)
        self.assertIn('<option value="population">population, then timepoint</option>', html)
        self.assertIn('<option value="time">timepoint, then population</option>', html)
        self.assertNotIn('value="treatment_time"', html)
        self.assertNotIn('<option value="treatment">treatment</option>', html)
        self.other.treatment = "37C"
        self.other.save()
        html = self.html().content.decode()
        self.assertIn('<option value="treatment">treatment, then population, then timepoint</option>',
                      html)
        self.assertIn('<option value="treatment_time">treatment, then timepoint, then population'
                      '</option>', html)
        self.assertIn('<option value="treatment">treatment</option>', html)

    def test_the_sidebar_carries_the_entry(self):
        html = self.html().content.decode()
        self.assertIn('href="/counts/?experiment_id=%d"' % self.experiment.id, html)

    def test_the_filter_in_the_address_is_applied(self):
        html = self.html(min_freq="50").content.decode()
        self.assertIn("50", html)
        response = self.html(min_freq="50")
        data = response.context["data"]
        late = next(bar for bar in data["by_sample"] if bar["label"] == self.late.label)
        self.assertEqual(1, late["n"])

    def test_a_reader_without_access_is_refused(self):
        self.client.logout()
        stranger = User.objects.create(username="stranger", email="s@e.com", is_active=True)
        self.client.force_login(stranger)
        self.assertEqual(403, self.html().status_code)

    def test_without_an_experiment_the_page_says_so(self):
        html = self.client.get("/counts/").content.decode()
        self.assertIn("Select an experiment to see its mutation counts.", html)


class CountFunnelTestCase(SimpleTestCase):
    def test_most_common_first_and_scaled_to_the_total(self):
        funnel = count_funnel({"nonsense": 5, "mob": 25, "synonymous": 10, "structural": 0})
        self.assertEqual(40, funnel["n"])
        self.assertEqual([("mob", 25, 62.5), ("synonymous", 10, 25), ("nonsense", 5, 12.5)],
                         [(row["key"], row["n"], row["width"]) for row in funnel["rows"]])

    def test_a_bar_names_its_category_in_the_plural(self):
        funnel = count_funnel({key: 1 for key, *_ in BAR_CATEGORIES})
        names = {row["key"]: row["name"] for row in funnel["rows"]}
        self.assertEqual("Nonsense base substitutions", names["nonsense"])
        self.assertEqual("Insertions or amplifications (> 50 bp)", names["large_insertion"])
        for name in names.values():
            self.assertRegex(name, r"s( \(|$)")

    def test_nothing_counted_is_no_bars(self):
        self.assertEqual({"n": 0, "rows": []}, count_funnel({}))


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TiedBarsTestCase(SimpleTestCase):
    SCRIPT = os.path.join(os.path.dirname(os.path.abspath(mutint_common.__file__)),
                          "staticfiles", "js", "counts.js")

    def test_samples_that_tie_go_by_name(self):
        """And nothing else moves: other bars keep the order the server gave."""
        given = [("2", 5, "B"), ("1", 5, "2-1"), ("1", 5, "10-1"), ("1", 5, "1-1-b"),
                 ("1", 5, "1-1"), ("1", 9, "A")]
        rows = [{"i": i, "bar": {"population": population, "time_point": time, "sample": name}}
                for i, (population, time, name) in enumerate(given)]
        program = """
            const m = require(process.argv[1]);
            const rows = JSON.parse(require("fs").readFileSync(0, "utf8"));
            console.log(JSON.stringify(rows.sort(m.compareTied).map(r => r.bar.sample)));"""
        answer = subprocess.run(["node", "-e", program, self.SCRIPT], check=True, text=True,
                                capture_output=True, input=json.dumps(rows))
        self.assertEqual(["B", "1-1", "1-1-b", "2-1", "10-1", "A"], json.loads(answer.stdout))
