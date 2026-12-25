"""Editing in an experiment that matches mutations by allele key.

The contig is chosen for its repeats: `DEL 11 2` and `DEL 13 2` are one deletion, and an
insertion can be split over several lines at one position.
"""

import io
import json
import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from mutint_curate import history
from mutint_curate.models import MutationEdit, MutationEditSet
from mutint_curate.tests.base import EditorTestCase
from mutint_import import gd_import, reference_store, vcf, vcf_export, vcf_import
from mutint_import.tests import breseq_fixture
from mutint_sample.models import Mutation, MutationCall, Sample

CONTIG = "GCCGATACCACCCCGCCGTATGTCCCAGCAGCAACGCCGGAGGTTTTCAGG"


class AlleleKeyTestCase(EditorTestCase):

    def setUp(self):
        super().setUp()
        # The base fixture's rows have no key, which would keep the experiment off keys.
        MutationCall.objects.all().delete()
        Mutation.objects.all().delete()
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        settings = override_settings(MUTINT_STORE_DIR=directory)
        settings.enable()
        self.addCleanup(settings.disable)
        sequences = [("c", CONTIG)]
        reference_store.establish_or_check(
            self.experiment, breseq_fixture.gff3_text(sequences), sequences)

    def load(self, time_point, *lines):
        body = "#=GENOME_DIFF\t1.0\n" + "".join(
            "\t".join(str(field) for field in line) + "\n" for line in lines)
        gd_import.import_gd_files(
            [SimpleUploadedFile("7-%d-1-1.gd" % time_point, body.encode())],
            project_name="P", experiment_name="E", owner_name="owner")
        return Sample.objects.get(time_point=time_point, population__name="7")

    def post(self, what, **fields):
        return self.client.post("/curate/%s/apply" % what,
                                dict({"experiment_id": self.experiment.id, "seq_id": "c"},
                                     **fields))

    def restore(self, edit_set=None):
        response = self.client.post("/curate/restore", {
            "experiment_id": self.experiment.id,
            "edit_set_id": edit_set.pk if edit_set else ""})
        self.assertEqual(200, response.status_code, response.content)

    def test_adding_at_another_equivalent_position_finds_the_row(self):
        self.load(100, ("DEL", 1, ".", "c", 13, 2))
        mutation = Mutation.objects.get()
        response = self.post("add", mutation_type="DEL", position=11, size=2,
                             target_sample_ids=json.dumps([self.sample_b.id]))
        self.assertEqual(200, response.status_code, response.content)
        self.assertEqual(mutation.pk, response.json()["mutation_id"])
        self.assertEqual(1, Mutation.objects.count())

    def test_a_typed_indel_is_placed_as_an_imported_one_is(self):
        self.post("add", mutation_type="DEL", position=11, size=2,
                  target_sample_ids=json.dumps([self.sample_b.id]))
        typed = Mutation.objects.get()
        self.assertEqual((13, 14), (typed.start_position, typed.end_position))
        self.load(100, ("DEL", 1, ".", "c", 11, 2))
        self.assertEqual(typed, Mutation.objects.get())

    def test_a_typed_indel_can_be_kept_where_it_is(self):
        self.load(100, ("DEL", 1, ".", "c", 13, 2))
        response = self.post("add", mutation_type="DEL", position=11, size=2, no_normalize=1,
                             target_sample_ids=json.dumps([self.sample_b.id]))
        self.assertEqual(200, response.status_code, response.content)
        self.assertEqual({11, 13},
                         set(Mutation.objects.values_list("start_position", flat=True)))
        self.assertIn("no_normalize=1", gd_import.export_gd_text(self.sample_b))

    def test_the_mark_does_not_keep_a_sample_off_the_row_at_its_position(self):
        self.load(100, ("DEL", 1, ".", "c", 13, 2, "no_normalize=1"))
        response = self.post("add", mutation_type="DEL", position=11, size=2,
                             target_sample_ids=json.dumps([self.sample_b.id]))
        self.assertEqual(200, response.status_code, response.content)
        self.assertEqual(2, Mutation.objects.get().mutationcall_set.count())

    def test_one_samples_deletion_split_off_and_joined_again(self):
        first = self.load(100, ("DEL", 1, ".", "c", 13, 2))
        self.load(200, ("DEL", 1, ".", "c", 13, 2))
        shared = Mutation.objects.get()
        response = self.post("edit", mutation_id=shared.pk, mutation_type="DEL", position=11,
                             size=2, no_normalize=1, target_sample_ids=json.dumps([first.id]))
        self.assertEqual(200, response.status_code, response.content)
        split = MutationCall.objects.get(sample=first).mutation
        self.assertEqual((11, 1), (split.start_position, split.genome_diff["no_normalize"]))
        self.assertEqual(1, shared.mutationcall_set.count())

        response = self.post("edit", mutation_id=split.pk, mutation_type="DEL", position=11,
                             size=2, no_normalize="", target_sample_ids=json.dumps([first.id]))
        self.assertEqual(200, response.status_code, response.content)
        self.assertEqual(shared, MutationCall.objects.get(sample=first).mutation)

    def test_an_edited_vcf_call_is_exported_as_vcf_spells_it(self):
        document = vcf.read(io.BytesIO(
            b"##fileformat=VCFv4.2\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n"
            b"c\t20\t.\tA\tG\t50\tPASS\t.\n"), "7-9-1-1.vcf")
        vcf_import.import_sample(
            document, "7-9-1-1", gd_import.prepare_experiment_by_id(self.experiment.id),
            self.experiment)
        sample = Sample.objects.get(time_point=9)
        for fields, expected in (
                ({"mutation_type": "DEL", "position": 11, "size": 2}, ["10", "ACC", "A"]),
                # Kept where it is in the database; here the line moves and INFO says so.
                ({"mutation_type": "DEL", "position": 12, "size": 2, "no_normalize": 1},
                 ["10", "ACC", "A"]),
                ({"mutation_type": "INS", "position": 46, "new_seq": "T"}, ["43", "G", "GT"]),
                ({"mutation_type": "DEL", "position": 1, "size": 1}, ["1", "GC", "C"])):
            with self.subTest(fields):
                response = self.post(
                    "edit", mutation_id=MutationCall.objects.get(sample=sample).mutation_id,
                    target_sample_ids=json.dumps([sample.id]), **fields)
                self.assertEqual(200, response.status_code, response.content)
                [row] = [line.split("\t") for line
                         in vcf_export.export_vcf_text(sample).splitlines() if line[0] != "#"]
                self.assertEqual(expected, [row[1], row[3], row[4]])

    def test_moving_to_an_equivalent_position_is_no_change(self):
        self.load(100, ("DEL", 1, ".", "c", 13, 2))
        response = self.post("edit", mutation_id=Mutation.objects.get().pk,
                             mutation_type="DEL", position=11, size=2)
        self.assertEqual(400, response.status_code)
        self.assertIn("already has", response.content.decode())

    def test_an_edit_moves_the_key_and_a_restore_moves_it_back(self):
        sample = self.load(100, ("DEL", 1, ".", "c", 11, 2))
        mutation = Mutation.objects.get()
        was = mutation.allele_key
        response = self.post("edit", mutation_id=mutation.pk, mutation_type="DEL",
                             position=20, size=2)
        self.assertEqual(200, response.status_code, response.content)
        mutation.refresh_from_db()
        self.assertNotEqual(was, mutation.allele_key)
        # What the caller wrote describes the mutation as it was, so it does not follow.
        self.assertIn("\tc\t%d\t2" % mutation.start_position, gd_import.export_gd_text(sample))

        self.restore()
        call = MutationCall.objects.get(sample=sample)
        self.assertEqual((was, 13), (call.mutation.allele_key, call.mutation.start_position))
        self.assertIn("\tc\t11\t2", gd_import.export_gd_text(sample))

    def test_two_rows_alike_in_every_column_stay_apart(self):
        """The first two lines of a split insertion insert one T at one place each."""
        sample = self.load(100, *[("INS", n, ".", "c", 43, base, "insert_position=%d" % n)
                                  for n, base in enumerate("TTC", 1)])
        keys = set(Mutation.objects.values_list("allele_key", flat=True))
        self.assertEqual(3, len(keys))
        second = Mutation.objects.get(supplemental_data__mutint_core__genome_diff__insert_position=2)
        call = MutationCall.objects.get(mutation=second)
        self.assertEqual(200, self.post(
            "delete", call_ids=json.dumps([call.pk])).status_code)
        self.assertEqual(2, MutationCall.objects.filter(sample=sample).count())
        # Gone altogether, as a sweep would leave it, and still put back as itself.
        MutationEdit.objects.update(mutation=None)
        second.delete()
        self.restore()
        self.assertEqual(keys, set(MutationCall.objects.filter(sample=sample).values_list(
            "mutation__allele_key", flat=True)))

    def test_a_piece_left_in_place_stays_there_through_an_edit(self):
        self.load(100, *[("INS", n, ".", "c", 43, base, "insert_position=%d" % n)
                         for n, base in enumerate("TTC", 1)])
        first = Mutation.objects.get(supplemental_data__mutint_core__genome_diff__insert_position=1)
        self.assertEqual(43, first.start_position)
        response = self.post("edit", mutation_id=first.pk, mutation_type="INS", position=43,
                             new_seq="T")
        self.assertEqual(400, response.status_code, response.content)

    def test_restoring_a_log_written_before_keys(self):
        """The experiment was emptied and imported again since: what is put back has a key,
        or the experiment would stop using them."""
        sample = self.load(100, ("DEL", 1, ".", "c", 11, 2), ("SNP", 2, ".", "c", 3, "A"))
        call = MutationCall.objects.get(sample=sample, mutation__mutation_type="DEL")
        self.post("delete", call_ids=json.dumps([call.pk]))
        for edit in MutationEdit.objects.all():
            identity = edit.mutation_identity
            del identity["allele_key"]
            identity["start_position"] = 11
            identity["supplemental_data"]["mutint_core"]["genome_diff"]["position"] = 11
            edit.save()
        key = call.mutation.allele_key
        self.restore()
        self.assertEqual(1, MutationCall.objects.filter(
            sample=sample, mutation__allele_key=key).count())
        self.assertFalse(Mutation.objects.filter(allele_key=None).exists())

    def test_a_logged_identity_with_no_record_still_gets_a_key(self):
        self.load(100, ("SNP", 1, ".", "c", 3, "A"))
        identity = {"mutation_type": "SNP", "seq_id": "c", "start_position": 3,
                    "feature_length": None, "sequence_change": "A", "gene": ""}
        self.assertEqual(Mutation.objects.get().allele_key,
                         history.keyed_identity(self.experiment, identity)["allele_key"])

    def test_copying_onto_a_sample_that_has_it(self):
        source = self.load(100, ("DEL", 1, ".", "c", 11, 2))
        target = self.load(200, ("DEL", 1, ".", "c", 13, 2))
        response = self.post(
            "copy", source_sample_id=source.pk,
            mutation_ids=json.dumps([Mutation.objects.get().pk]),
            target_sample_ids=json.dumps([target.pk, self.sample_b.pk]))
        self.assertEqual(1, response.json()["added"], response.content)
        self.assertEqual(1, MutationEditSet.objects.count())
