"""The Overview's mutation totals, which count the installation rather than a view of it.

A filter is one reader's view of one experiment, and a shared table cannot be keyed by reader,
so these pin that no filter reaches here, and that every live mutation is in exactly one
category of the bar.
"""

from django.test import TestCase

from mutint_dashboard.models import InstallationCounts
from mutint_dashboard.util import counts
from mutint_dashboard.util import rebuild_mutation_counts
from mutint_experiment.models import (
    Experiment, Population,
)
from mutint_sample.models import Mutation, MutationCall, Sample


class MutationCountsTestCase(TestCase):

    def setUp(self):
        self.experiment = Experiment.objects.create(
)
        self.sample = self._sample(population=1)
        self.other_sample = self._sample(population=2)

    def _sample(self, population):
        population_row = Population.objects.create(experiment=self.experiment, name=population)
        return Sample.objects.create(
            population=population_row, time_point=100, name=1, is_clonal=True)

    def _mutation(self, mutation_type="SNP", position=100, snp_type="", gene="thrA",
                  protein_change=""):
        """`snp_type` is what decides the bucket. `protein_change` is still a column and still
        the table's "Details" cell, so it stays available to the one test that proves it no
        longer decides anything."""
        return Mutation.objects.create(
            experiment=self.experiment, mutation_type=mutation_type, start_position=position,
            sequence_change="A>T", snp_type=snp_type, protein_change=protein_change, gene=gene)

    def _observe(self, sample, mutation, frequency="1.0000"):
        return MutationCall.objects.create(
            sample=sample, mutation=mutation,
            present=True, frequency=frequency)

    def _filter(self, **fields):
        """The reader's filter, as a value rather than a stored row.

        This used to call `ensure_default_experiment_filter` and then `update()` an
        `AleExperimentFilter`, because an experiment created through the UI had no row until
        something rebuilt one. There is no row: a filter is a value the caller passes in.
        """
        from mutint_filter.view_filter import ViewFilter

        return ViewFilter.parse(min_freq=fields.get("min_cutoff"),
                                max_freq=fields.get("max_cutoff"),
                                genes=fields.get("ignored_genes"))

    def _counts(self):
        rebuild_mutation_counts()
        return counts(InstallationCounts.MUTATION_CALLS), counts(InstallationCounts.UNIQUE_MUTATIONS)

    # ---- observed vs unique ----------------------------------------------------------
    def test_observed_counts_every_call_and_unique_counts_the_mutation_once(self):
        shared = self._mutation()
        self._observe(self.sample, shared)
        self._observe(self.other_sample, shared)

        calls, unique = self._counts()

        self.assertEqual(2, calls["total"])
        self.assertEqual(1, unique["total"])
        self.assertEqual(2, calls["type"]["SNP"])
        self.assertEqual(1, unique["type"]["SNP"])

    # ---- the filter does not reach here ----------------------------------------------
    def test_a_frequency_cutoff_does_not_change_the_totals(self):
        """The clearest case: a call below an experiment's floor is hidden from every
        table in that experiment and is still something the installation holds."""
        self._observe(self.sample, self._mutation(position=100), frequency="0.0100")
        self._observe(self.sample, self._mutation(position=200))
        self._filter(min_cutoff=50)

        calls, unique = self._counts()

        self.assertEqual(2, calls["total"], "the dashboard applied a frequency cutoff")
        self.assertEqual(2, unique["total"])

    def test_an_ignored_gene_does_not_change_the_totals(self):
        self._observe(self.sample, self._mutation(position=100, gene="rrlA"))
        self._observe(self.sample, self._mutation(position=200, gene="thrA"))
        self._filter(ignored_genes="rrlA")

        calls, _ = self._counts()

        self.assertEqual(2, calls["total"], "the dashboard applied a gene filter")

    def test_no_reader_can_change_these_totals(self):
        """Two tests stood here pinning that a filter change did *not* mark these counts stale
        while a mutation change did -- `mutation_counts` declared `inputs={INPUT_MUTATIONS}`
        because it is the most expensive rebuild registered and a filter save marked every
        experiment at once.

        There is no filter save. A filter belongs to whoever is reading and lives in their
        session, so it cannot mark anything for anybody, and the declaration that protected
        against it went with the vocabulary it was written in. What is left to assert is the
        stronger, structural fact: `rebuild_mutation_counts` takes no request, so it has no way
        to reach a reader's filter even if it wanted to.
        """
        import inspect

        from mutint_common.rebuild_registry import is_stale, request_rebuild, run_rebuilds

        self.assertEqual([], list(inspect.signature(rebuild_mutation_counts).parameters))

        run_rebuilds(force=True)
        self.assertFalse(is_stale("mutation_counts"))

        request_rebuild(reason="test")

        self.assertTrue(is_stale("mutation_counts"),
                        "a mutation change must still mark what counts mutations")

    # ---- the bar ---------------------------------------------------------------------
    def _everything(self):
        """One of each shape the categories tell apart, with a type nobody knows."""
        shapes = [("SNP", "nonsense"), ("SNP", "synonymous|nonsynonymous"), ("SNP", None),
                  ("DEL", ""), ("INS", ""), ("SUB", ""), ("MOB", ""), ("CON", ""), ("INT", ""),
                  ("INV", ""), ("XYZ", "")]
        for index, (mutation_type, snp_type) in enumerate(shapes):
            mutation = self._mutation(mutation_type, position=1000 + index, snp_type=snp_type)
            self._observe(self.sample, mutation)
            self._observe(self.other_sample, mutation)
        return len(shapes)

    def test_every_mutation_is_in_one_category_and_one_type(self):
        made = self._everything()
        calls, unique = self._counts()

        self.assertEqual((2 * made, made), (calls["total"], unique["total"]))
        for part in ("type", "category", "experiment"):
            self.assertEqual(made, sum(unique[part].values()), part)
        self.assertEqual(1, unique["category"]["nonsense"])
        self.assertEqual({str(self.experiment.id): made}, unique["experiment"])

    def test_both_overviews_count_the_same_mutations(self):
        """One installation holding one project holding one experiment."""
        from django.contrib.auth.models import User
        from mutint_experiment.models import Project

        made = self._everything()
        user = User.objects.create(username="v", is_active=True)
        project = Project.objects.create(name="P", is_public=True, user=user)
        self.experiment.project = project
        self.experiment.save()
        rebuild_mutation_counts()
        self.client.force_login(user)

        bar = self.client.get("/stats/?experiment_id=%d" % self.experiment.id,
                              follow=True).context["count_bar"]
        self.assertEqual(made, bar["n"])
        listed = [entry["n"] for box in bar["legend"] for entry in box["entries"]]
        self.assertEqual(made, sum(listed), "the legend is the bar as text")
        funnel = self.client.get("/overview").context["count_funnel"]
        self.assertEqual(made, funnel["n"])
        self.assertEqual({entry["key"]: entry["n"] for box in bar["legend"]
                          for entry in box["entries"] if entry["n"]},
                         {row["key"]: row["n"] for row in funnel["rows"]})

    def test_the_ancestor_and_deleted_experiments_are_left_out(self):
        ancestral, evolved = self._mutation(position=1), self._mutation(position=2)
        self._observe(self.sample, ancestral)
        self._observe(self.other_sample, ancestral)
        self._observe(self.other_sample, evolved)
        self.experiment.ancestor = self.sample
        self.experiment.save()
        self.assertEqual(1, sum(self._counts()[1]["category"].values()))

        self.experiment.soft_delete(None)
        self.assertEqual(({}, {}), tuple(self._counts()[1][k] for k in ("category", "experiment")))

    def test_the_migration_makes_the_next_view_recount(self):
        from importlib import import_module

        from django.apps import apps

        self._observe(self.sample, self._mutation())
        self.client.get("/overview")
        InstallationCounts.objects.filter(name=InstallationCounts.UNIQUE_MUTATIONS).update(
            data={"total": 1, "type": {"SNP": 1}, "functional_change": {}})
        import_module("mutint_dashboard.migrations.0002_recount_mutations").recount(apps, None)

        self.assertEqual(1, self.client.get("/overview").context["count_funnel"]["n"])

    def test_the_page_with_nothing_in_it(self):
        self.assertContains(self.client.get("/overview"), "No mutations yet")
