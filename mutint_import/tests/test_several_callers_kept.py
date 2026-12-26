"""Hand edits across a re-import, indels of different sizes in one repeat, every page's answer
with a second caller, and the migration that gave existing samples call sets."""

import importlib
import json

from django.test import TestCase

from mutint_curate.models import MutationEditSet
from mutint_dashboard.models import InstallationCounts
from mutint_dashboard.util import rebuild_mutation_counts
from mutint_experiment.shared_ancestor import shared_mutation_payload
from mutint_import import gd_import, reference_store
from mutint_import.tests import breseq_fixture
from mutint_import.tests.test_call_sets import (
    BRESEQ, GATK, NAME, OTHER, SEQUENCE, CallSetTestCase,
)
from mutint_sample.models import CallSet, Mutation, MutationCall, Sample, UncalledRegion
from mutint_sample.tests.second_caller import SecondCallerMixin
from mutint_stats.counts import experiment_counts
from mutint_stats.util import get_sample_info_list

# The third base at 120, which neither the reference nor BRESEQ has there.
THIRD = next(base for base in "ACGT" if base not in (SEQUENCE[119], OTHER[SEQUENCE[119]]))


class _Case(CallSetTestCase):
    """`CallSetTestCase`'s fixture without its tests."""


for _name in [name for name in dir(CallSetTestCase) if name.startswith("test_")]:
    setattr(_Case, _name, None)


class HandEditsTestCase(_Case):

    def call(self, position, source="breseq"):
        return MutationCall.objects.get(source=source, mutation__start_position=position)

    def delete(self, position):
        response = self.client.post("/curate/delete/apply", {
            "experiment_id": self.experiment.pk,
            "call_ids": json.dumps([self.call(position).pk])})
        self.assertEqual(200, response.status_code, response.content)

    def change(self, position, base):
        mutation = self.call(position).mutation
        response = self.client.post("/curate/edit/apply", {
            "experiment_id": self.experiment.pk, "mutation_id": mutation.pk,
            "target_sample_ids": json.dumps([self.sample().pk]), "mutation_type": "SNP",
            "seq_id": "test_ref", "position": position, "new_seq": base})
        self.assertEqual(200, response.status_code, response.content)

    def bases(self):
        return sorted((call.source, call.mutation.start_position,
                       call.mutation.genome_diff["new_seq"])
                      for call in MutationCall.objects.select_related("mutation"))

    def test_deleted_and_changed_are_lost_by_default(self):
        self.drop({NAME: BRESEQ})
        before = self.bases()
        self.delete(100)
        self.change(120, THIRD)
        self.assertNotEqual(before, self.bases())
        self.drop({NAME: BRESEQ})
        self.assertEqual(before, self.bases())

    def test_deleted_and_changed_are_made_again_however_often(self):
        self.drop({NAME: BRESEQ})
        self.delete(100)
        self.change(120, THIRD)
        edited = self.bases()
        self.assertEqual([("breseq", 120, THIRD)], edited)
        for _again in range(3):
            self.drop({NAME: BRESEQ}, keep_edits=True)
            self.assertEqual(edited, self.bases())

    def test_keeping_edits_is_one_edit_that_can_be_undone(self):
        self.drop({NAME: BRESEQ})
        self.delete(100)
        sets = MutationEditSet.objects.count()
        self.drop({NAME: BRESEQ}, keep_edits=True)
        self.assertEqual(sets + 1, MutationEditSet.objects.count())
        self.client.post("/curate/restore", {
            "experiment_id": self.experiment.pk,
            "edit_set_id": MutationEditSet.objects.order_by("-pk")[1].pk})
        # Back to just before the edits were made again: the results as imported.
        self.assertEqual([100, 120], [position for _s, position, _b in self.bases()])

    def test_a_change_with_nothing_to_apply_to_is_reported(self):
        self.drop({NAME: BRESEQ})
        self.change(120, THIRD)
        without = "\n".join(line for line in BRESEQ.splitlines() if "\t120\t" not in line) + "\n"
        summary = self.drop({NAME: without}, keep_edits=True)
        self.assertIn("neither version", json.dumps(summary["files"]))
        self.assertEqual([100], [position for _s, position, _b in self.bases()])

    def test_editing_one_callers_call_survives_the_other_being_imported(self):
        self.drop({NAME: BRESEQ})
        self.drop({NAME: GATK})
        self.change(120, THIRD)
        edited = self.bases()
        self.drop({NAME: GATK})
        self.assertEqual(edited, self.bases())


class IndelSizesTestCase(_Case):
    """A 1 bp deletion at 30% and a 2 bp one at 70% in one repeat are two mutations."""

    #: A run of six A's at 101..106, and a repeated base at the end of CAGTCC, 201..206.
    REFERENCE = "ACGT" * 25 + "AAAAAA" + "GT" + "ACGT" * 23 + "CAGTCC" + "GACT" * 25

    def new_experiment(self, name, reference=True):
        experiment = super().new_experiment(name, reference=False)
        sequences = [("test_ref", self.REFERENCE)]
        reference_store.establish_or_check(
            experiment, breseq_fixture.gff3_text(sequences), sequences)
        return experiment

    def test_they_stay_two_through_a_second_caller_and_every_file(self):
        run = 100
        lines = ("DEL\t1\t.\ttest_ref\t%d\t1\tfrequency=0.3\n"
                 "DEL\t2\t.\ttest_ref\t%d\t2\tfrequency=0.7\n" % (run + 1, run + 1))
        head = "#=GENOME_DIFF\t1.0\n"
        self.drop({NAME: head + lines})
        self.drop({NAME: head + "#=CALLER\tgatk\n" + lines.replace("0.3", "0.2")})
        want = [(1, 0.3), (2, 0.7)]

        def sizes(sample):
            from mutint_sample.util import calls_for_samples
            return sorted((call.mutation.genome_diff["size"], call.frequency) for call in
                          calls_for_samples([sample.pk], sample.experiment.pk))
        self.assertEqual(2, Mutation.objects.count())
        self.assertEqual(want, sizes(self.sample()))

        other = self.new_experiment("two")
        self.drop({"b/" + NAME: gd_import.export_gd_text(self.sample(), ["breseq"]),
                   "g/" + NAME: gd_import.export_gd_text(self.sample(), ["gatk"])}, other)
        self.assertEqual(want, sizes(self.sample(other)))

    def test_six_lines_of_one_file_stay_six_mutations(self):
        """breseq before 1.0 wrote a 6 bp deletion as six 1 bp ones."""
        lines = "".join("DEL\t%d\t.\ttest_ref\t%d\t1\n" % (n, 200 + n) for n in range(1, 7))
        self.drop({NAME: "#=GENOME_DIFF\t1.0\n" + lines})
        want = sorted(MutationCall.objects.values_list("mutation__start_position", flat=True))
        self.assertEqual(6, len(set(want)))
        other = self.new_experiment("two")
        self.drop({NAME: gd_import.export_gd_text(self.sample())}, other)
        self.assertEqual(want, sorted(MutationCall.objects.filter(
            sample=self.sample(other)).values_list("mutation__start_position", flat=True)))


class PagesTestCase(SecondCallerMixin, _Case):
    """Core's own readers; each plugin runs the same test on its answer."""

    def setUp(self):
        super().setUp()
        self.drop({"Ara-1_500gen_c1.gd": BRESEQ, "Ara-1_900gen_c1.gd": BRESEQ})

    def counted_answers(self):
        """Without what lists or subtracts whatever is stored: Curate, and the page an ancestor
        is built on."""
        answers = self.answers()
        del answers[7], answers[1:3]
        return answers

    def answers(self):
        one = Sample.objects.order_by("time_point")[1]
        page = self.client.get("/mutations/breseq", {
            "experiment_id": self.experiment.pk, "sample_id": one.pk})
        curate = self.client.get("/curate/", {
            "experiment_id": self.experiment.pk, "sample_id": one.pk})
        grid = self.client.get("/curate/", {
            "experiment_id": self.experiment.pk, "sample_id": "all"})
        search = self.client.get("/search/", {"gene": "thrA"})
        exported = self.client.get("/export/", {"experiment_id": self.experiment.pk})
        rebuild_mutation_counts()
        return [
            [(row["call_id"], str(row.get("freq"))) for row in page.context["rows"]],
            [(row["call_id"], str(row.get("freq"))) for row in curate.context["rows"]],
            [grid.context["by_sample"], grid.context["by_mutation"]],
            search.status_code, exported.status_code,
            get_sample_info_list(list(Sample.objects.order_by("pk"))),
            experiment_counts(self.experiment),
            shared_mutation_payload(self.experiment),
            {row.name: row.data for row in InstallationCounts.objects.all()},
        ]


class MigrationTestCase(_Case):

    def test_existing_samples_get_the_call_sets_their_calls_came_from(self):
        self.drop({"Ara-1_500gen_c1.gd": BRESEQ, "Ara-1_600gen_c1.gd": BRESEQ,
                   "Ara-1_700gen_c1.gd": BRESEQ, "Ara-1_800gen_c1.gd": BRESEQ})
        mixed, empty, unknown, bare = Sample.objects.order_by("time_point")
        MutationCall.objects.filter(sample=mixed, mutation__start_position=120).update(
            source="manual")
        MutationCall.objects.filter(sample=empty).delete()
        MutationCall.objects.filter(sample=unknown).update(source=None)
        MutationCall.objects.filter(sample=bare).delete()
        UncalledRegion.objects.filter(sample=bare).delete()
        Sample.objects.filter(pk=bare.pk).update(source_name=None, supplemental_data={})
        CallSet.objects.all().delete()
        UncalledRegion.objects.update(source=None)

        from django.apps import apps
        importlib.import_module(
            "mutint_sample.migrations.0007_call_sets").record_call_sets(apps, None)

        held = {sample.pk: list(CallSet.objects.filter(sample=sample).values_list(
            "name", "caller", "is_primary")) for sample in (mixed, empty, unknown, bare)}
        self.assertEqual([("breseq", "breseq", True)], held[mixed.pk])
        self.assertEqual([("breseq", "breseq", True)], held[empty.pk], "imported, found nothing")
        self.assertEqual([], held[unknown.pk])
        self.assertEqual([], held[bare.pk])
        self.assertEqual({"breseq"}, set(UncalledRegion.objects.values_list("source", flat=True)))
        self.assertTrue(CallSet.objects.get(sample=mixed).record("genome_diff"))


del CallSetTestCase, TestCase
