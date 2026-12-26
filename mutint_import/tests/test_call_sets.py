"""One sample, several callers: importing, exporting, deleting and moving their results."""

import io
import os
import shutil
import tempfile

from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from mutint_common.import_registry import ConfirmationRequired, run_import
from mutint_experiment.models import Project
from mutint_experiment.permissions import set_primary_owner
from mutint_import import archive, gd_import, reference_store, vcf_export
from mutint_import.tests import breseq_fixture
from mutint_sample import call_sets, merged_calls
from mutint_sample.call_sets import CallSetError
from mutint_sample.models import CallSet, Mutation, MutationCall, Sample, UncalledRegion
from mutint_sample.util import calls_for_samples
from mutint_stats.util import get_sample_info_list

SEQUENCE = breseq_fixture.SEQUENCE_A
SEQUENCES = [("test_ref", SEQUENCE)]
OTHER = {"A": "C", "C": "G", "G": "T", "T": "A"}

BRESEQ = ("#=GENOME_DIFF\t1.0\n#=PROGRAM\tbreseq 0.39.0\n#=TITLE\tb\n#=COMMAND\tbreseq -p\n"
          "SNP\t1\t.\ttest_ref\t100\t%s\tfrequency=0.4\n"
          "SNP\t2\t.\ttest_ref\t120\t%s\n"
          "MC\t3\t.\ttest_ref\t10\t19\t0\t0\n" % (OTHER[SEQUENCE[99]], OTHER[SEQUENCE[119]]))
GATK = ("#=GENOME_DIFF\t1.0\n#=CALLER\tgatk\n#=TITLE\tg\n"
        "SNP\t1\t.\ttest_ref\t100\t%s\tfrequency=0.9\n"
        "SNP\t2\t.\ttest_ref\t140\t%s\n" % (OTHER[SEQUENCE[99]], OTHER[SEQUENCE[139]]))
BY_HAND = ("#=GENOME_DIFF\t1.0\n#=CALLER\tmanual\n"
           "SNP\t1\t.\ttest_ref\t100\t%s\nSNP\t2\t.\ttest_ref\t160\t%s\n"
           % (OTHER[SEQUENCE[99]], OTHER[SEQUENCE[159]]))
NAME = "Ara-1_500gen_c1.gd"


class CallSetTestCase(TestCase):

    def setUp(self):
        self.user = User.objects.create(username="tester", email="t@e.com", is_active=True)
        self.client.force_login(self.user)
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        settings = override_settings(MUTINT_STORE_DIR=directory)
        settings.enable()
        self.addCleanup(settings.disable)
        self.project = Project.objects.create(name="p", user=self.user)
        set_primary_owner(self.project, self.user)
        self.experiment = self.new_experiment("one")

    def new_experiment(self, name, reference=True):
        from mutint_experiment.views import _create_experiment
        experiment = _create_experiment(self.project, name, self.user)
        if reference:
            reference_store.establish_or_check(
                experiment, breseq_fixture.gff3_text(SEQUENCES), SEQUENCES)
        return experiment

    def drop(self, files, experiment=None, **options):
        """Import `{path: text or bytes}` as one drop."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        for path, text in files.items():
            path = os.path.join(folder, path)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as handle:
                handle.write(text if isinstance(text, bytes) else text.encode())
        summary = run_import(experiment or self.experiment, folder, self.user, options=options)
        self.assertEqual([], [one["error"] for one in summary["files"] if one["error"]])
        return summary

    def sample(self, experiment=None):
        return Sample.objects.get(population__experiment=experiment or self.experiment)

    def state(self, sample):
        """Everything an import decides, by value, so two samples can be compared."""
        return {
            "calls": sorted((call.source, call.mutation.start_position, str(call.frequency))
                            for call in MutationCall.objects.filter(sample=sample)
                            .select_related("mutation")),
            "sets": sorted(CallSet.objects.filter(sample=sample)
                           .values_list("name", "caller", "version", "is_primary")),
            "regions": sorted(UncalledRegion.objects.filter(sample=sample)
                              .values_list("source", "start", "end")),
            "details": (sample.source_name, sample.is_clonal, sample.sequencing, sample.inputs,
                        sample.record("genome_diff")),
        }

    def positions(self, *sources, sample=None):
        """Where the mutations of an exported `.gd` are, which gdtools would apply in turn."""
        text = gd_import.export_gd_text(sample or self.sample(), list(sources) or None)
        return [int(line.split("\t")[4]) for line in text.splitlines()
                if not line.startswith("#")]

    # --- importing ---------------------------------------------------------------------------

    def test_either_order_ends_the_same(self):
        self.drop({NAME: BRESEQ})
        self.drop({NAME: GATK})
        other = self.new_experiment("two")
        self.drop({NAME: GATK}, other)
        self.drop({NAME: BRESEQ}, other)
        first, second = self.state(self.sample()), self.state(self.sample(other))
        self.assertEqual(first, second)
        self.assertEqual([("breseq", "breseq", "0.39.0", True), ("gatk", "gatk", "", True)],
                         first["sets"])
        self.assertFalse(self.sample().is_clonal, "breseq's -p, whichever came first")
        self.assertEqual([("breseq", 10, 19)], first["regions"])

    def test_importing_one_again_leaves_the_other_alone(self):
        self.drop({NAME: BRESEQ})
        self.drop({NAME: GATK})
        before = self.state(self.sample())
        mutations = set(Mutation.objects.values_list("pk", flat=True))
        for text in (GATK, BRESEQ):
            self.drop({NAME: text})
            self.assertEqual(before, self.state(self.sample()))
        self.assertEqual(mutations, set(Mutation.objects.values_list("pk", flat=True)))

    def test_a_shared_mutation_is_one_row_counted_once(self):
        self.drop({NAME: BRESEQ})
        self.drop({NAME: GATK})
        sample = self.sample()
        self.assertEqual(3, Mutation.objects.count())
        self.assertEqual(4, MutationCall.objects.count())
        counted = calls_for_samples([sample.pk], self.experiment.pk)
        self.assertEqual(3, counted.count())
        shared = counted.get(mutation__start_position=100)
        self.assertEqual(("breseq", 0.4), (shared.source, shared.frequency))
        self.assertEqual(3, get_sample_info_list([sample])[0]["mutation_count"])

    def test_one_callers_file_twice_in_a_drop_is_refused_naming_both(self):
        with self.assertRaises(CallSetError) as refused:
            self.drop({"a/" + NAME: GATK, "b/" + NAME: GATK})
        self.assertIn("a/" + NAME, str(refused.exception))
        self.assertIn("b/" + NAME, str(refused.exception))
        self.assertEqual(0, Sample.objects.count())

    def test_repeating_a_caller_asks_and_both_answers_are_honored(self):
        self.drop({NAME: BRESEQ})
        with self.assertRaises(ConfirmationRequired):
            self.drop({NAME: BRESEQ}, ask=True)
        self.drop({NAME: BRESEQ}, ask=True, call_sets={
            "callers": {"breseq": {"keep": True, "name": "breseq-old"}}})
        sample = self.sample()
        self.assertEqual({"breseq": True, "breseq-old": False},
                         dict(sample.call_sets.values_list("name", "is_primary")))
        self.assertEqual(2, merged_calls.counted_calls(
            MutationCall.objects.filter(sample=sample)).count())
        self.assertEqual({"breseq"}, set(
            merged_calls.uncalled_regions([sample.pk]).values_list("source", flat=True)))
        call_sets.use(self.experiment, sample.call_sets.get(name="breseq-old"))
        self.assertEqual({"breseq-old"}, set(
            calls_for_samples([sample.pk], self.experiment.pk).values_list("source", flat=True)))

    # --- one file per source, or one for all of them --------------------------------------------

    def all_three(self):
        self.drop({NAME: BRESEQ})
        self.drop({NAME: GATK})
        self.drop({NAME: BY_HAND})
        return self.sample()

    def test_each_source_exports_its_own_file(self):
        sample = self.all_three()
        self.assertEqual(["breseq", "gatk", "manual"], call_sets.sources_of(sample))
        self.assertEqual([100, 120], self.positions("breseq"))
        self.assertEqual([100, 140], self.positions("gatk"))
        self.assertEqual([100, 160], self.positions("manual"))
        self.assertIn("#=CALLER\tmanual", gd_import.export_gd_text(sample, ["manual"]))
        self.assertIn("#=CALLER\tgatk", gd_import.export_gd_text(sample, ["gatk"]))
        self.assertNotIn("#=CALLER", gd_import.export_gd_text(sample, ["breseq"]))

    def test_several_sources_merge_with_each_mutation_once(self):
        sample = self.all_three()
        self.assertEqual([100, 120, 140, 160], self.positions())
        self.assertEqual([100, 120, 140], self.positions("breseq", "gatk"))
        text = gd_import.export_gd_text(sample, ["breseq", "gatk"])
        self.assertIn("#=CALLER\tmerged", text)
        self.assertIn("#=MERGED_FROM\tbreseq,gatk", text)
        self.assertIn("frequency=0.4", text)
        self.assertNotIn("frequency=0.9", text)
        self.assertIn("##caller=merged", vcf_export.export_vcf_text(sample))

    def test_the_download_takes_sources_and_refuses_an_unknown_one(self):
        sample = self.all_three()
        url = "/import/gd/%d/export" % sample.pk
        found = self.client.get(url, {"source": "gatk"})
        self.assertIn('filename="Ara-1_500gen_c1.gatk.gd"', found["Content-Disposition"])
        self.assertEqual(404, self.client.get(url, {"source": "lofreq"}).status_code)
        self.assertIn(b"merged", self.client.get(url, {"source": ["gatk", "manual"]}).content)

    def test_one_caller_and_a_person_stay_one_file(self):
        self.drop({NAME: BRESEQ})
        self.drop({NAME: BY_HAND})
        text = gd_import.export_gd_text(self.sample())
        self.assertEqual([100, 120, 160], self.positions())
        self.assertNotIn("#=CALLER", text)

    def test_the_exported_files_import_back_in_one_drop(self):
        sample = self.all_three()
        files = {"%s/%s" % (source, NAME): gd_import.export_gd_text(sample, [source])
                 for source in call_sets.sources_of(sample)}
        other = self.new_experiment("two")
        self.drop(files, other)
        self.drop(files, other)
        self.assertEqual(self.state(sample)["calls"], self.state(self.sample(other))["calls"])
        self.assertEqual(self.state(sample)["regions"] and [], self.state(
            self.sample(other))["regions"], "an export carries no evidence")

    def test_hand_added_mutations_are_replaced_or_added_to(self):
        self.all_three()
        again = "\n".join(line for line in BY_HAND.splitlines() if "\t160\t" not in line) + (
            "\nSNP\t2\t.\ttest_ref\t150\t%s\n" % OTHER[SEQUENCE[149]])
        self.drop({NAME: again}, keep_edits=True)
        self.assertEqual([100, 150, 160], self.positions("manual"))
        self.drop({NAME: again})
        self.assertEqual([100, 150], self.positions("manual"))

    # --- deleting ------------------------------------------------------------------------------

    def test_deleting_a_caller_is_as_if_it_was_never_imported(self):
        self.drop({NAME: BRESEQ})
        before = self.state(self.sample())
        self.drop({NAME: GATK})
        counts = call_sets.delete(self.experiment,
                                  call_sets.select(self.experiment, caller="gatk"))
        self.assertEqual({"samples": 1, "calls": 2, "mutations": 1, "edited": 0}, counts)
        self.assertEqual(before, self.state(self.sample()))
        self.assertEqual(2, Mutation.objects.count())

    def test_deleting_breseq_leaves_gatk_leading(self):
        self.drop({NAME: BRESEQ})
        self.drop({NAME: GATK})
        call_sets.delete(self.experiment, call_sets.select(self.experiment, caller="breseq"))
        sample = self.sample()
        self.assertEqual("gatk", call_sets.lead_of(sample).name)
        self.assertEqual([], self.state(sample)["regions"])
        self.assertIn(["TITLE", "g"], sample.record("genome_diff")["header"])
        self.assertTrue(sample.is_clonal)

    # --- archives --------------------------------------------------------------------------------

    def test_an_archive_carries_every_caller(self):
        sample = self.all_three()
        manifest = archive.build_manifest(self.experiment)
        self.assertEqual(2, manifest["version"])
        self.assertEqual(["breseq", "gatk", "manual"],
                         [calls["name"] for calls in manifest["samples"][0]["calls"]])
        other = self.new_experiment("two", reference=False)
        payload = archive.archive_bytes(self.experiment)
        for _again in range(2):
            self.drop({"one.zip": payload}, other, ask=True, call_sets={})
            mine, theirs = self.state(sample), self.state(self.sample(other))
            for key in ("calls", "sets"):
                self.assertEqual(mine[key], theirs[key])
            self.assertEqual(mine["details"][:4], theirs["details"][:4])

    def test_an_archive_of_one_caller_is_version_one(self):
        self.drop({NAME: BRESEQ})
        manifest = archive.build_manifest(self.experiment)
        self.assertEqual(1, manifest["version"])
        self.assertNotIn("calls", manifest["samples"][0])
        self.assertNotIn("caller", archive.metadata_csv(manifest).splitlines()[0])

    def test_deleted_results_do_not_arrive_as_finding_nothing(self):
        self.drop({NAME: BRESEQ})
        call_sets.delete(self.experiment, call_sets.select(self.experiment, caller="breseq"))
        other = self.new_experiment("two", reference=False)
        self.drop({"one.zip": archive.archive_bytes(self.experiment)}, other)
        self.assertEqual(set(), merged_calls.samples_with_results([self.sample(other).pk]))

    # --- the pages -------------------------------------------------------------------------------

    def test_the_callers_page_previews_deletes_and_switches(self):
        self.drop({NAME: BRESEQ})
        self.drop({NAME: GATK})
        self.drop({NAME: BRESEQ}, call_sets={"callers": {"breseq": {"keep": True,
                                                                    "name": "second"}}})
        base = "/experiment/%d/callers/" % self.experiment.pk
        page = self.client.get(base).content.decode()
        self.assertIn("Use this one", page)
        self.assertIn("version 0.39.0", page)

        preview = self.client.post(base + "delete/", {"caller": "gatk", "preview": "1"}).json()
        self.assertEqual((2, 1), (preview["calls"], preview["mutations"]))
        self.assertTrue(CallSet.objects.filter(caller="gatk").exists())
        self.client.post(base + "delete/", {"caller": "gatk"})
        self.assertFalse(CallSet.objects.filter(caller="gatk").exists())

        second = CallSet.objects.get(name="second")
        self.client.post(base + "use/", {"call_set_id": second.pk})
        second.refresh_from_db()
        self.assertTrue(second.is_primary)
        self.client.post(base + "delete/", {"call_set_id": second.pk})
        self.assertTrue(CallSet.objects.get(name="breseq").is_primary)

    def test_the_callers_page_refuses_readers_locks_and_other_experiments(self):
        self.drop({NAME: BRESEQ})
        base = "/experiment/%d/callers/" % self.experiment.pk
        other = self.new_experiment("two")
        elsewhere = CallSet.objects.get()
        self.assertEqual(404, self.client.post(
            "/experiment/%d/callers/delete/" % other.pk,
            {"call_set_id": elsewhere.pk}).status_code)
        self.assertEqual(400, self.client.post(base + "delete/").status_code)
        self.client.post("/experiment/%d/lock/" % self.experiment.pk, {"locked": "true"})
        self.assertEqual(403, self.client.post(base + "delete/", {"caller": "breseq"}).status_code)
        self.client.force_login(User.objects.create(username="r", is_active=True))
        self.assertEqual(403, self.client.get(base).status_code)
        self.assertEqual(1, CallSet.objects.count())

    def test_delete_calls_from_the_shell(self):
        from django.core.management import CommandError, call_command
        self.drop({NAME: BRESEQ})
        self.drop({NAME: GATK})
        out = io.StringIO()
        call_command("delete_calls", experiment_id=self.experiment.pk, caller="gatk",
                     dry_run=True, stdout=out)
        self.assertIn("Would delete 2 call(s) by GATK", out.getvalue())
        self.assertEqual(2, CallSet.objects.count())
        call_command("delete_calls", experiment_id=self.experiment.pk, call_set="gatk",
                     sample=["Ara-1_500gen_c1"], stdout=out)
        self.assertEqual(1, CallSet.objects.count())
        with self.assertRaises(CommandError):
            call_command("delete_calls", experiment_id=self.experiment.pk, caller="lofreq")

    def test_curate_shows_a_mutation_once_and_deletes_it_for_everybody(self):
        import json
        sample = self.all_three()
        url = "/curate/delete?experiment_id=%d&sample_id=" % self.experiment.pk
        page = self.client.get(url + str(sample.pk))
        self.assertEqual(4, len(page.context["rows"]))
        self.assertEqual(["manual", "breseq", "gatk"],
                         [one["name"] for one in page.context["delete_sources"]])
        self.assertEqual(4, len(self.client.get(url + "all").context["by_sample"][sample.pk]))

        shared = next(row for row in page.context["rows"] if "100" in str(row["position"]))
        ids = {"experiment_id": self.experiment.pk, "call_ids": json.dumps([shared["call_id"]])}
        self.client.post("/curate/delete/apply", dict(ids, sources='["gatk"]'))
        self.assertEqual([100, 140, 160][1:2], self.positions("gatk"))
        self.assertEqual([100, 120], self.positions("breseq"))
        self.client.post("/curate/delete/apply", ids)
        self.assertEqual([120, 140, 160], self.positions())

    def test_a_restore_does_not_bring_back_a_deleted_callers_call(self):
        import json
        self.drop({NAME: BRESEQ})
        self.drop({NAME: GATK})
        call = MutationCall.objects.get(source="gatk", mutation__start_position=140)
        self.client.post("/curate/delete/apply", {
            "experiment_id": self.experiment.pk, "call_ids": json.dumps([call.pk])})
        call_sets.delete(self.experiment, call_sets.select(self.experiment, caller="gatk"))
        answer = self.client.post("/curate/restore", {
            "experiment_id": self.experiment.pk, "edit_set_id": ""}).json()
        self.assertFalse(answer["changed"])
        self.assertIn("GATK", answer["skipped"])
        self.assertEqual({"breseq"}, set(MutationCall.objects.values_list("source", flat=True)))

    def test_the_sample_page_offers_a_choice_of_sources_only_with_several(self):
        self.drop({NAME: BRESEQ})
        url = "/mutations/breseq?experiment_id=%d" % self.experiment.pk
        self.assertNotIn('name="source"', self.client.get(url).content.decode())
        self.drop({NAME: GATK})
        page = self.client.get(url)
        self.assertIn('name="source"', page.content.decode())
        self.assertEqual(3, len(page.context["rows"]))
