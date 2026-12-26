"""One allele, one placement, one key -- alone, and through an import and an export.

Run with ``./mutint test mutint_import.tests.test_allele``.
"""

import io
import random
import shutil
import tempfile

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from genomediff import GenomeDiff

from mutint_common import store
from mutint_dashboard.models import InstallationCounts
from mutint_dashboard.util import rebuild_mutation_counts
from mutint_import import (
    allele, gd_import, reference_rename, reference_store, vcf, vcf_export, vcf_import,
)
from mutint_import.tests import breseq_fixture
from mutint_sample.models import Mutation, MutationCall, ReferenceSequences, Sample
from mutint_sample.views.browse import _locus
from mutint_stats import util as stats_util

#: Stretches of NC_000913.3 where breseq has placed one indel at two positions, by the
#: coordinate of their first base.
WINDOWS = {
    2173351: "GCCGATACCACCCCGCCGTATGTCCCAGCAGCAACGCCGGA",   # gatC
    4296370: "TAAGGCGTTTACCGCATCCGACATCAATGCCTGATGCGACG",
    4180651: "TCGGTGTTTCCGCTGCTGCTGCTGTAGCTGTAGCTGCTGGC",
    3828816: "AAAATACCAAAAGTTATATAAAAAAGTGCATTTATCTCATT",
}


def record(kind, position, **fields):
    return dict({"type": kind, "id": 1, "parent_ids": None, "seq_id": "c",
                 "position": position}, **fields)


def key(entry, sequence, **options):
    return allele.place(entry, sequence, **options)[1]


class PlacementTestCase(SimpleTestCase):

    def test_every_equivalent_placement_is_one_allele(self):
        """Every way of writing one indel in repetitive sequence, found by applying each
        candidate, gives one key and one placed record, which still gives that sequence."""
        rng = random.Random(7)
        several = 0
        for _ in range(1500):
            sequence = "".join(rng.choice("AC") for _ in range(24))
            size = rng.randint(1, 4)
            if rng.random() < 0.5:
                chosen = record("DEL", rng.randint(1, 24 - size + 1), size=size)
                candidates = [record("DEL", at, size=size) for at in range(1, 24 - size + 2)]
            else:
                chosen = record("INS", rng.randint(0, 24),
                                new_seq="".join(rng.choice("AC") for _ in range(size)))
                edited = vcf.applied_to(sequence, chosen)
                candidates = [record("INS", at, new_seq=edited[at:at + size])
                              for at in range(0, 25)]
            edited = vcf.applied_to(sequence, chosen)
            same = [entry for entry in candidates
                    if vcf.applied_to(sequence, entry) == edited]
            several += len(same) > 1
            placed = [allele.place(entry, sequence) for entry in same]
            self.assertEqual(1, len({key for _, key in placed}), (sequence, same))
            rightmost = max(entry["position"] for entry in same)
            for entry, _ in placed:
                self.assertEqual(rightmost, entry["position"], (sequence, same))
                self.assertEqual(edited, vcf.applied_to(sequence, entry))
        self.assertGreater(several, 700)

    def test_different_sequences_have_different_keys(self):
        rng = random.Random(8)
        sequence = "".join(rng.choice("AC") for _ in range(30))
        by_key = {}
        for _ in range(3000):
            kind = rng.choice(allele.SEQUENCE_TYPES)
            fields = {}
            if kind in ("DEL", "SUB"):
                fields["size"] = rng.randint(1, 4)
            if kind != "DEL":
                fields["new_seq"] = "".join(
                    rng.choice("ACG") for _ in range(1 if kind == "SNP" else rng.randint(1, 4)))
            entry = record(kind, rng.randint(1, 26), **fields)
            edited = vcf.applied_to(sequence, entry)
            if edited == sequence:
                continue
            placed, found = allele.place(entry, sequence)
            self.assertEqual(edited, vcf.applied_to(sequence, placed), entry)
            self.assertEqual(edited, by_key.setdefault(found, edited), found)
        self.assertGreater(len(by_key), 500)

    def test_the_splits_seen_in_experiment_691(self):
        for start, one, other in (
                (2173351, ("DEL", 2173361, {"size": 2}), ("DEL", 2173363, {"size": 2})),
                (4296370, ("INS", 4296380, {"new_seq": "CG"}), ("INS", 4296381, {"new_seq": "GC"})),
                (4180651, ("INS", 4180661, {"new_seq": "GCT"}), ("INS", 4180674, {"new_seq": "CTG"})),
                (3828816, ("INS", 3828826, {"new_seq": "AGTT"}),
                 ("INS", 3828831, {"new_seq": "GTTA"}))):
            sequence = WINDOWS[start]
            here = [record(kind, position - start + 1, **fields)
                    for kind, position, fields in (one, other)]
            with self.subTest(position=one[1]):
                first, second = (allele.place(entry, sequence) for entry in here)
                self.assertEqual(first, second)
                # breseq's own rightmost placement is where both land.
                self.assertEqual(here[1], first[0])

    def test_the_ends_of_a_contig(self):
        self.assertEqual(4, allele.place(record("DEL", 1, size=1), "AAAA")[0]["position"])
        self.assertEqual(4, allele.place(record("INS", 0, new_seq="A"), "AAAA")[0]["position"])
        # Past the end is a record nothing can be read for: keyed, and left where it was.
        placed, found = allele.place(record("DEL", 3, size=9), "AAAA")
        self.assertEqual(3, placed["position"])
        self.assertTrue(found)

    def test_a_substitution_is_reduced_to_what_it_changes(self):
        placed, found = allele.place(record("SUB", 1, size=2, new_seq="A"), "ACGT")
        self.assertEqual(("DEL", 2, 1), (placed["type"], placed["position"], placed["size"]))
        self.assertNotIn("new_seq", placed)
        self.assertEqual(found, key(record("DEL", 2, size=1), "ACGT"))

    def test_a_substitution_trimmed_only_at_its_end_is_stored_trimmed(self):
        placed, found = allele.place(record("SUB", 3, size=5, new_seq="CCCAA"), "TTGGTAACC")
        self.assertEqual((3, 3, "CCC"), (placed["position"], placed["size"], placed["new_seq"]))
        self.assertEqual(found, key(record("SUB", 3, size=3, new_seq="CCC"), "TTGGTAACC"))

    def test_the_repeat_unit_turns_with_the_insertion(self):
        placed, _ = allele.place(record("INS", 2, new_seq="CG", repeat_seq="CG"), "TTCGCA")
        self.assertEqual((5, "GC", "GC"),
                         (placed["position"], placed["new_seq"], placed["repeat_seq"]))

    def test_a_split_insertion_stays_together(self):
        sequence = "GGTTTTCAGG"
        lines = [record("INS", 3, new_seq=base, insert_position=number)
                 for number, base in enumerate("TTC", 1)]
        placed = allele.place_all(lines, lambda seq_id: sequence)
        self.assertEqual([3, 3, 3], [entry["position"] for entry, _ in placed])
        self.assertEqual(3, len({found for _, found in placed}))
        # Alone, `insert_position=1` says nothing: versions differ on writing it.
        self.assertEqual(allele.place_all([record("INS", 3, new_seq="T")], lambda _: sequence)[0][1],
                         allele.place_all(lines[:1], lambda _: sequence)[0][1])
        self.assertEqual(6, allele.place_all(lines[:1], lambda _: sequence)[0][0]["position"])

    def test_a_pinned_record_does_not_move(self):
        for pin in ({"within": "38:2"}, {"no_normalize": 1}, {"mediated": "IS1"},
                    {"between": "IS1"}):
            with self.subTest(pin=pin):
                entry = record("DEL", 1, size=1, **pin)
                self.assertEqual(entry, allele.place(entry, "AAAA")[0])

    def test_inside_another_mutation_is_not_in_the_reference(self):
        amp = record("AMP", 2, size=100, new_copy_number=2)
        nested = dict(amp, within="38:2")
        self.assertNotEqual(key(amp, "A" * 200), key(nested, "A" * 200))
        # The id belongs to one file, the copy to the mutation.
        self.assertEqual(key(nested, None), key(dict(amp, within="7:2"), None))

    def test_a_mechanism_is_not_an_insertion(self):
        sequence = "GGACACTT"
        found = {key(record("INS", 4, new_seq="AC"), sequence),
                 key(record("AMP", 3, size=2, new_copy_number=2), sequence),
                 key(record("MOB", 4, repeat_name="IS1", strand=1, duplication_size=0), sequence)}
        self.assertEqual(3, len(found))

    def test_mobile_elements(self):
        mob = record("MOB", 4, repeat_name="IS186B", strand=1, duplication_size=3)
        self.assertEqual(key(mob, None), key(dict(mob, repeat_name="IS186"), None))
        self.assertEqual(key(mob, None), key(dict(mob, mob_region="c:1-5"), None))
        self.assertEqual(key(mob, None), key(dict(mob, del_end=0), None))
        for change in ({"strand": -1}, {"duplication_size": 4}, {"ins_start": "AC"}):
            self.assertNotEqual(key(mob, None), key(dict(mob, **change), None))

    def test_every_record_has_a_key_that_fits(self):
        """One without would put its whole experiment back on the older matching."""
        long = "ACGT" * 5000
        for entry in (record("INS", 1, new_seq=long), record("INS", "?", new_seq="A"),
                      record("DEL", 1), record("AMP", 1), record("ZZZ", 1, note=long),
                      record("SNP", 1, new_seq="A"),
                      record("CON", 1, size=5, region="%s:1-5" % ("n" * 150)),
                      record("MOB", 1, repeat_name="x" * 90, ins_start=long, within="1:2")):
            for sequence in ("AAAA", None):
                found = key(entry, sequence)
                self.assertTrue(found.startswith("1:"))
                self.assertLessEqual(len(found), 100)

    def test_left_aligned_keeps_a_base_to_anchor_on(self):
        self.assertEqual((2, "A", ""), allele.left_aligned("AAAA", 4, "A", ""))
        self.assertEqual((4, "", "CG"), allele.left_aligned("TTTCGCGA", 8, "", "CG"))


    def test_an_indel_written_at_another_position(self):
        gain = record("INS", 5, new_seq="CG")
        for position, bases in ((3, "CG"), (4, "GC"), (5, "CG"), (6, "GC"), (7, "CG")):
            moved = allele.written_at(gain, "TTTCGCGA", position)
            self.assertEqual((position, bases), (moved["position"], moved["new_seq"]))
            self.assertEqual(key(gain, "TTTCGCGA"), key(moved, "TTTCGCGA"))
        self.assertIsNone(allele.written_at(gain, "TTTCGCGA", 2))
        self.assertIsNone(allele.written_at(gain, "TTTCGCGA", 8))
        loss = record("DEL", 3, size=1)
        self.assertEqual([1, 2, 3, 4], [
            allele.written_at(loss, "AAAAT", position)["position"] for position in range(1, 5)])
        self.assertIsNone(allele.written_at(loss, "AAAAT", 5))
        self.assertIsNone(allele.written_at(loss, "AAAAT", 0))

    def test_a_vcf_line_is_trimmed_leftmost_and_anchored(self):
        for expected, args in (
                ((1, "TG", "T"), ("TGGGA", 4, "G", "")),
                ((1, "T", "TG"), ("TGGGA", 5, "", "G")),
                ((1, "TG", "G"), ("TGGGA", 1, "T", "")),       # nothing before it
                ((2, "G", "C"), ("TGGGA", 1, "TGG", "TCG")),
                ((2, "GG", "CCC"), ("TGGGA", 2, "GG", "CCC")),
                (None, ("TG", 1, "TG", "")),
                (None, ("TGGGA", 1, "T", "T"))):
            self.assertEqual(expected, allele.vcf_alleles(*args), args)


#: The windows end to end, so one contig holds them all.
CONTIG = "".join(WINDOWS.values())


def at(position):
    """Where a genome position falls on `CONTIG`."""
    offset = 0
    for start, bases in WINDOWS.items():
        if start <= position < start + len(bases):
            return offset + position - start + 1
        offset += len(bases)
    raise ValueError(position)


class ImportTestCase(TestCase):

    def setUp(self):
        self.user = User.objects.create(username="tester", email="t@e.com", is_active=True)
        self.client.force_login(self.user)
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        settings = override_settings(MUTINT_STORE_DIR=directory)
        settings.enable()
        self.addCleanup(settings.disable)
        self.experiment = gd_import._prepare_experiment("P", "E", "tester", False)["experiment"]
        self.establish()

    def establish(self, name="c"):
        sequences = [(name, CONTIG)]
        reference_store.establish_or_check(
            self.experiment, breseq_fixture.gff3_text(sequences), sequences)
        return sequences

    def load(self, time_point, *lines, require_reference=True):
        body = "#=GENOME_DIFF\t1.0\n" + "".join(
            "\t".join(str(field) for field in line) + "\n" for line in lines)
        gd_import.import_gd_files(
            [SimpleUploadedFile("1-%d-1-1.gd" % time_point, body.encode())],
            project_name="P", experiment_name="E", owner_name="tester",
            require_reference=require_reference)
        return Sample.objects.get(time_point=time_point)

    def deletions(self):
        """The *gatC* deletion as two samples wrote it."""
        return (self.load(1, ("DEL", 1, ".", "c", at(2173361), 2)),
                self.load(2, ("DEL", 1, ".", "c", at(2173363), 2)))

    def lines(self, sample):
        text = gd_import.export_gd_text(sample)
        return [line.split("\t") for line in text.splitlines() if not line.startswith("#")]

    def test_one_deletion_placed_twice_is_one_row(self):
        first, second = self.deletions()
        mutation = Mutation.objects.get()
        self.assertEqual(at(2173363), mutation.start_position)
        self.assertEqual(at(2173364), mutation.end_position)
        self.assertEqual({first.pk, second.pk},
                         set(mutation.mutationcall_set.values_list("sample_id", flat=True)))

    def notes(self, time_point, *lines):
        body = "#=GENOME_DIFF\t1.0\n" + "".join(
            "\t".join(str(field) for field in line) + "\n" for line in lines)
        return gd_import.import_gd_files(
            [SimpleUploadedFile("1-%d-1-1.gd" % time_point, body.encode())],
            project_name="P", experiment_name="E", owner_name="tester")["files"][0]["warnings"]

    def test_a_marked_indel_is_a_mutation_of_its_own(self):
        left = ("DEL", 1, ".", "c", at(2173361), 2)
        right = ("DEL", 1, ".", "c", at(2173363), 2)
        self.load(1, left + ("no_normalize=1",))
        self.assertEqual([], self.notes(2, right))
        self.assertEqual({at(2173361), at(2173363)},
                         set(Mutation.objects.values_list("start_position", flat=True)))
        # The mark says where it stays, not that it is another mutation.
        self.load(3, right + ("no_normalize=1",))
        self.assertEqual(2, Mutation.objects.count())

    def test_the_report_names_what_was_joined(self):
        left = ("DEL", 1, ".", "c", at(2173361), 2)
        right = ("DEL", 1, ".", "c", at(2173363), 2)
        self.assertEqual([], self.notes(1, left), "nothing to join yet")
        joined = "DEL c:%d (same as %d)" % (at(2173361), at(2173363))
        self.assertIn(joined, self.notes(2, right)[0], "the one a mark would move")
        self.assertEqual([], self.notes(3, right), "said once")
        self.assertIn(joined, self.notes(4, left)[0])
        # Following the advice does what it says.
        self.assertEqual([], self.notes(4, left + ("no_normalize=1",)))
        self.assertEqual(2, Mutation.objects.count())

    def test_one_file_writing_it_at_two_positions_has_nothing_to_report(self):
        """They stay two mutations, so nothing was joined."""
        self.assertEqual([], self.notes(1, ("DEL", 1, ".", "c", at(2173361), 2),
                                        ("DEL", 2, ".", "c", at(2173363), 2)))
        self.assertEqual([at(2173361), at(2173363)],
                         sorted(Mutation.objects.values_list("start_position", flat=True)))

    def test_each_sample_exports_what_its_caller_wrote(self):
        first, second = self.deletions()
        self.assertEqual([str(at(2173361))], [line[4] for line in self.lines(first)])
        self.assertEqual([str(at(2173363))], [line[4] for line in self.lines(second)])

    def test_the_pileup_opens_where_the_caller_put_it(self):
        first, _second = self.deletions()
        call = MutationCall.objects.get(sample=first)
        self.assertTrue(_locus(call.mutation, call).endswith("-%d" % (at(2173362) + 200)))
        self.assertTrue(_locus(call.mutation).endswith("-%d" % (at(2173364) + 200)))

    def test_one_file_writing_it_twice(self):
        """Two calls of one mutation: exported as two lines gdtools will read, and counted as
        the one mutation the sample carries."""
        sample = self.load(1, ("DEL", 1, ".", "c", at(2173363), 2, "frequency=0.1"),
                           ("DEL", 2, ".", "c", at(2173363), 2, "frequency=0.2"),
                           ("SNP", 3, ".", "c", 5, "T", "before=2"))
        self.assertEqual(2, Mutation.objects.count())
        self.assertEqual(3, MutationCall.objects.count())
        lines = self.lines(sample)
        ids = [line[1] for line in lines]
        self.assertEqual(3, len(set(ids)))
        snp = next(line for line in lines if line[0] == "SNP")
        self.assertIn(snp[6].split("=")[1], ids)
        self.assertEqual(["frequency=0.1", "frequency=0.2"],
                         [line[6] for line in lines if line[0] == "DEL"])

        self.assertEqual(2, stats_util.get_sample_info_list([sample])[0]["mutation_count"])
        rebuild_mutation_counts()
        totals = InstallationCounts.objects.get(name=InstallationCounts.MUTATION_CALLS).data
        self.assertEqual((2, 1), (totals["total"], totals["type"]["DEL"]))

    def test_the_pieces_of_an_insertion_are_rows_of_their_own(self):
        self.load(1, *[("INS", n, ".", "c", 13, base, "insert_position=%d" % n)
                       for n, base in enumerate("TTC", 1)])
        self.assertEqual(3, Mutation.objects.count())
        self.assertEqual({13}, set(Mutation.objects.values_list("start_position", flat=True)))

    def test_without_a_reference_the_columns_decide(self):
        ReferenceSequences.objects.all().delete()
        shutil.rmtree(store.experiment_reference_dir(self.experiment.pk), True)
        self.load(1, ("DEL", 1, ".", "c", at(2173361), 2), require_reference=False)
        self.load(2, ("DEL", 1, ".", "c", at(2173363), 2), require_reference=False)
        self.assertEqual([None, None], list(Mutation.objects.values_list("allele_key", flat=True)))

    def test_an_experiment_loaded_before_keys_keeps_matching_as_it_did(self):
        first, _ = self.deletions()
        # As it was stored then: at the position its file gave, with no key.
        mutation = Mutation.objects.get()
        Mutation.objects.filter(pk=mutation.pk).update(
            allele_key=None, start_position=at(2173361))
        self.load(2, ("DEL", 1, ".", "c", at(2173363), 2))
        self.assertEqual({at(2173361): None, at(2173363): None},
                         dict(Mutation.objects.values_list("start_position", "allele_key")))
        self.load(2, ("DEL", 1, ".", "c", at(2173361), 2))
        self.assertEqual(2, mutation.mutationcall_set.count())

        # Emptied, it starts again on keys, and the rows left behind do not hold it back.
        MutationCall.objects.all().delete()
        self.deletions()
        self.assertEqual(1, Mutation.objects.exclude(allele_key=None).count())
        self.assertEqual(0, MutationCall.objects.filter(mutation__allele_key=None).count())

    def test_a_rename_reaches_the_callers_own_record(self):
        sample = self.load(1, ("DEL", 1, ".", "c", at(2173361), 2),
                           ("CON", 2, ".", "c", 40, 5, "c:1-5"))
        before = dict(Mutation.objects.values_list("mutation_type", "allele_key"))
        reference = ReferenceSequences.objects.get()
        sequences = [("renamed", CONTIG)]
        reference_rename.apply_rename(
            self.experiment, reference, reference_rename.plan_rename(reference, sequences))
        self.assertNotIn("c", [field for line in self.lines(sample) for field in line])
        self.assertIn("renamed:1-5", gd_import.export_gd_text(sample))

        after = dict(Mutation.objects.values_list("mutation_type", "allele_key"))
        self.assertEqual(before["DEL"], after["DEL"])
        # The same conversion under the new name is found, not stored again.
        reference_store.establish_or_check(
            self.experiment, breseq_fixture.gff3_text(sequences), sequences)
        self.load(2, ("CON", 2, ".", "renamed", 40, 5, "renamed:1-5"))
        self.assertEqual(2, Mutation.objects.count())

    def test_a_vcf_is_written_left_aligned_and_in_order(self):
        sample = self.load(1, ("INS", 1, ".", "c", at(4180674), "CTG"),
                           ("SNP", 2, ".", "c", at(4180668), "A"))
        rows = [line.split("\t") for line in vcf_export.export_vcf_text(sample).splitlines()
                if not line.startswith("#")]
        # The window reads ...CCGCTGCTGCTGCTGTA: the repeat starts after that C.
        self.assertEqual([(at(4180661), "C", "CGCT"), (at(4180668), CONTIG[at(4180668) - 1], "A")],
                         [(int(row[1]), row[3], row[4]) for row in rows])

    def test_a_vcf_indel_is_stored_and_exported_as_breseq_places_it(self):
        # REF and ALT spelled as VCF does: leftmost, with a base to anchor on.
        start, _, _ = allele.left_aligned(CONTIG, at(2173363), CONTIG[at(2173363) - 1:][:2], "")
        ref = CONTIG[start - 2:start + 1]
        line = "\t".join(["c", str(start - 1), ".", ref, ref[0], ".", "PASS", "."])
        document = vcf.read(io.BytesIO((
            "##fileformat=VCFv4.2\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n"
            + line + "\n").encode()), "1-2-1-1.vcf")
        vcf_import.import_sample(
            document, "1-2-1-1", gd_import.prepare_experiment_by_id(self.experiment.pk),
            self.experiment)
        sample = Sample.objects.get(time_point=2)
        self.assertLess(start, at(2173363))
        self.assertEqual(at(2173363), Mutation.objects.get().start_position)
        self.assertEqual([str(at(2173363))], [entry[4] for entry in self.lines(sample)])
        self.assertIn(line, vcf_export.export_vcf_text(sample), "the VCF is still its own")

    def test_a_split_kept_by_hand_survives_a_vcf(self):
        """The line is where VCF puts it; `NO_NORMALIZE` carries where a person did."""
        kept = at(2173362)
        self.load(1, ("DEL", 1, ".", "c", at(2173363), 2))
        sample = self.load(2, ("DEL", 1, ".", "c", kept, 2, "no_normalize=1"))
        self.assertEqual(2, Mutation.objects.count())
        text = vcf_export.export_vcf_text(sample)
        [row] = [line.split("\t") for line in text.splitlines() if line[0] != "#"]
        self.assertLess(int(row[1]) + 1, kept)
        self.assertIn("NO_NORMALIZE=%d" % kept, row[7])
        self.assertEqual(1, text.count("##INFO=<ID=NO_NORMALIZE,"))

        def again(body):
            document = vcf.read(io.BytesIO(body.encode()), "v.vcf")
            [name] = document.sample_names
            _count, _replaced, problems = vcf_import.import_sample(
                document, name, gd_import.prepare_experiment_by_id(self.experiment.pk),
                self.experiment)
            return problems, [
                (call.mutation.start_position, call.mutation.genome_diff.get("no_normalize"))
                for call in MutationCall.objects.filter(sample=sample)]
        self.assertEqual(([], [(kept, 1)]), again(text))
        self.assertEqual(2, Mutation.objects.count())
        self.assertEqual(text, vcf_export.export_vcf_text(sample), "and out again unchanged")

        # Marked by hand, with no position: kept where the line says.
        self.assertEqual(([], [(int(row[1]) + 1, 1)]),
                         again(text.replace("NO_NORMALIZE=%d" % kept, "NO_NORMALIZE")))
        # A position it cannot be at is said, and the mutation is not lost.
        problems, found = again(text.replace("NO_NORMALIZE=%d" % kept, "NO_NORMALIZE=5"))
        self.assertIn("NO_NORMALIZE=5", problems[0])
        self.assertEqual([(at(2173363), None)], found)

    def test_a_round_trip_keeps_every_line(self):
        lines = [("INS", 1, ".", "c", at(4296380), "CG"), ("DEL", 2, ".", "c", at(2173361), 2)]
        text = gd_import.export_gd_text(self.load(1, *lines))
        found = {(entry.type, entry.position) for entry in GenomeDiff.read(
            io.StringIO(text)).mutations}
        self.assertEqual({("INS", at(4296380)), ("DEL", at(2173361))}, found)

