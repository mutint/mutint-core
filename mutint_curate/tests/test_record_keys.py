"""What a GenomeDiff line says beyond its columns, through edits and restores.

`mediated`, `ins_start` and the like are in a mutation's record and not in its key; `before`
and `within` belong to one sample's call. Losing either changes the genome an export applies to.
"""

import json
import os
import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from genomediff import GenomeDiff

from mutint_curate import history
from mutint_curate.models import MutationEditSet
from mutint_curate.tests.base import EditorTestCase
from mutint_import import gd_import, reference, reference_store
from mutint_import.annotate.tests.test_annotator import FIXTURES
from mutint_sample.models import Mutation, MutationCall, Sample

LINES = """#=GENOME_DIFF\t1.0
AMP\t1\t.\tSYN001\t2000\t100\t2\tmediated=IS150\tmediated_strand=1\tbetween=IS1
SNP\t2\t.\tSYN001\t2050\tA\twithin=1:2
MOB\t3\t.\tSYN001\t5000\tIS150\t1\t3\tins_start=AC\tdel_end=2
DEL\t4\t.\tSYN001\t4000\t10\tmediated=IS1
SNP\t5\t.\tSYN001\t4005\tT\tbefore=4
"""


class RecordKeysTestCase(EditorTestCase):

    def setUp(self):
        super().setUp()
        store = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, store, True)
        settings = override_settings(MUTINT_STORE_DIR=store)
        settings.enable()
        self.addCleanup(settings.disable)
        gff3, sequences, _, _ = reference.normalize_references(
            [(os.path.join(FIXTURES, "synthetic.gbk"), "synthetic.gbk")])
        reference_store.establish_or_check(self.experiment, gff3, sequences)
        for time_point in (100, 200):
            gd_import.import_gd_files(
                [SimpleUploadedFile("7-%d-1-1.gd" % time_point, LINES.encode())],
                project_name="P", experiment_name="E", owner_name="owner")
        self.first, self.second = Sample.objects.filter(
            time_point__in=(100, 200)).order_by("time_point")
        self.amp = Mutation.objects.get(mutation_type="AMP")
        self.mob = Mutation.objects.get(mutation_type="MOB")
        self.deletion = Mutation.objects.get(mutation_type="DEL")

    def edit(self, mutation, samples=None, **changes):
        """The page's own round trip: what it opens with, changed, posted back."""
        page = self.client.get("/curate/edit", {
            "experiment_id": self.experiment.id, "mutation_id": mutation.id})
        schema = {entry["name"]: entry for entry in page.context["schema"]["types"]}[
            changes.get("mutation_type", mutation.mutation_type)]
        fields = {**page.context["initial"], **changes}
        payload = {name: fields[name] for name in schema["fields"] + schema["optional"]
                   if name in fields}
        payload.update(experiment_id=self.experiment.id, mutation_id=mutation.id,
                       mutation_type=schema["name"])
        if samples:
            payload["target_sample_ids"] = json.dumps([sample.id for sample in samples])
        return self.client.post("/curate/edit/apply", payload)

    def assertEdited(self, *args, **changes):
        response = self.edit(*args, **changes)
        self.assertEqual(200, response.status_code, response.content)
        return response.json()

    def exported(self, sample):
        text = gd_import.export_gd_text(sample)
        records = GenomeDiff.read(iter(text.splitlines())).mutations
        return {(r.type, r.attributes["position"]): r for r in records}

    def assertLinked(self, sample, within=2000, before=4000):
        """Both links name the line that is really there."""
        records = self.exported(sample)
        self.assertEqual("%s:2" % records["AMP", within].id,
                         records["SNP", 2050].attributes["within"])
        self.assertEqual(str(records["DEL", before].id),
                         str(records["SNP", 4005].attributes["before"]))

    # --- keys -----------------------------------------------------------------------------

    def test_moving_a_mutation_keeps_every_key(self):
        for mutation, position, keys in (
                (self.amp, 2001, {"mediated": "IS150", "mediated_strand": "1", "between": "IS1"}),
                (self.mob, 5001, {"ins_start": "AC", "del_end": "2"}),
                (self.deletion, 4001, {"mediated": "IS1"})):
            with self.subTest(mutation_type=mutation.mutation_type):
                self.assertEdited(mutation, position=position)
                record = self.exported(self.first)[mutation.mutation_type, position]
                self.assertEqual(keys, {k: str(record.attributes.get(k)) for k in keys})

    def test_the_page_names_a_key_it_has_no_input_for(self):
        page = self.client.get("/curate/edit", {
            "experiment_id": self.experiment.id, "mutation_id": self.amp.id})
        self.assertContains(page, "between=IS1")
        self.assertNotContains(page, "<code>mediated=")

    def test_a_key_is_not_carried_onto_another_type(self):
        self.assertEdited(self.deletion, mutation_type="INV")
        self.deletion.refresh_from_db()
        self.assertNotIn("mediated", self.deletion.genome_diff)

    def test_saving_without_a_change_is_refused(self):
        self.assertEqual(400, self.edit(self.mob).status_code)

    def test_changing_only_a_key_and_restoring_it(self):
        self.assertEdited(self.mob, ins_start="GG")
        self.assertEqual("GG", self.exported(self.first)["MOB", 5000].attributes["ins_start"])
        history.restore(self.experiment, self.owner)
        self.assertEqual("AC", self.exported(self.first)["MOB", 5000].attributes["ins_start"])
        self.assertIsNone(history.restore(self.experiment, self.owner))

    def test_changing_only_a_key_in_some_samples_is_refused_out_loud(self):
        """One row holds one set of keys, so this would otherwise report success and do
        nothing."""
        response = self.edit(self.mob, [self.first], ins_start="GG")
        self.assertEqual(400, response.status_code)
        self.assertIn("ins_start", response.json()["errors"])
        self.assertEqual("AC", self.exported(self.first)["MOB", 5000].attributes["ins_start"])

    # --- links ----------------------------------------------------------------------------

    def test_a_link_survives_editing_the_call_that_holds_it(self):
        snps = list(Mutation.objects.filter(start_position__in=(2050, 4005)))
        for samples, bases in (([self.first], {2050: "C", 4005: "A"}),
                               (None, {2050: "T", 4005: "G"})):
            for snp in snps:
                self.assertEdited(snp, samples, new_seq=bases[snp.start_position])
            self.assertLinked(self.first)
            self.assertLinked(self.second)

    def test_a_link_follows_its_target_in_the_samples_that_moved(self):
        self.assertEdited(self.amp, [self.first], position=2001)
        self.assertEdited(self.deletion, [self.first], position=4001)
        self.assertLinked(self.first, within=2001, before=4001)
        self.assertLinked(self.second)

    def test_a_link_comes_back_with_a_restore(self):
        for samples in ([self.first], None):
            with self.subTest(samples=samples):
                before = MutationEditSet.objects.order_by("-pk").first()
                self.assertEdited(self._in(2000), samples, position=2003)
                self.assertEdited(self._in(4000), samples, position=4003)
                self.assertEdited(self._in(2050), samples, new_seq="C")
                history.restore(self.experiment, self.owner, edit_set=before)
                self.assertLinked(self.first)
                self.assertLinked(self.second)

    def _in(self, position):
        return MutationCall.objects.get(
            sample=self.first, mutation__start_position=position).mutation

    def test_a_link_comes_back_when_its_target_was_deleted_and_swept(self):
        history.apply_edits(self.experiment, self.owner, "delete", removals=list(
            MutationCall.objects.filter(mutation=self.deletion)))
        self.assertNotIn("before", self.exported(self.first)["SNP", 4005].attributes)
        self.deletion.delete()
        history.restore(self.experiment, self.owner)
        self.assertLinked(self.first)

    # --- what an edit must not keep ---------------------------------------------------------

    def test_an_edited_call_drops_its_vcf_line_and_a_restored_one_has_it(self):
        """The VCF export writes a stored line verbatim, so on an edited call it would go on
        naming the old change."""
        call = MutationCall.objects.get(sample=self.first, mutation=self.mob)
        call.set_record(MutationCall.COMPONENT, "vcf", {"line": "x"})
        self.assertEdited(self.mob, position=5002)
        self.assertEqual({}, self._call(5002).record("vcf"))
        history.restore(self.experiment, self.owner)
        self.assertEqual({"line": "x"}, self._call(5000).record("vcf"))

    def _call(self, position):
        return MutationCall.objects.get(sample=self.first, mutation__start_position=position)
