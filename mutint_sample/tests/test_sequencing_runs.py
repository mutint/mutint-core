"""Which public sequencing run a sample came from: `SequencingRun`, `SampleRun`, and
`mutint_sample.sequencing_runs`, their only writer.

The rules worth pinning are the ones that fail quietly: a pairing a person entered must
survive an import, a number used by a private project must tell a stranger nothing, and a
record must never change what the sample is *made from*, which a component may download.
"""

import csv
import io
import json
import os
import tempfile
from unittest import mock

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from mutint_experiment.models import Experiment, Population, Project
from mutint_experiment.permissions import grant_project_access, set_primary_owner
from mutint_experiment.roles import ROLE_READ
from mutint_sample import call_sets, inputs, sequencing_runs
from mutint_sample.models import Sample, SampleRun, SequencingRun

NUMBERS = {"project": "TSTP", "experiment": "TSTX", "sample": "TSTS"}


def reads(*names):
    return [inputs.Input(inputs.KIND_READS, name, group) for group, name in enumerate(names, 1)]


class _Fixture(TestCase):
    def setUp(self):
        self.owner = User.objects.create(username="owner", email="o@e.com", is_active=True)
        self.project = Project.objects.create(name="proj", user=self.owner)
        set_primary_owner(self.project, self.owner)
        self.experiment = Experiment.objects.create(name="exp", project=self.project)
        self.population = Population.objects.create(name="1", experiment=self.experiment)
        self.sample = self.make_sample(100)

    def make_sample(self, time_point, population=None):
        return Sample.objects.create(name="c1", population=population or self.population,
                                     time_point=time_point, source_name="s%d" % time_point)

    def runs(self, sample=None):
        return [(pairing.run.accession, pairing.basis)
                for pairing in sequencing_runs.runs_for(Sample.objects.get(
                    pk=(sample or self.sample).pk))]


class NamesTestCase(TestCase):
    def test_a_run_is_read_out_of_a_file_name(self):
        for name, found in (
                ("SRR7892090_R1.fastq.gz", ["SRR7892090"]),          # `\\b` fails on this one
                ("SRR7892090.fastq", ["SRR7892090"]),
                ("ftp.sra.ebi.ac.uk/vol1/fastq/ERR144/004/ERR1440904/ERR1440904_1.fastq.gz",
                 ["ERR1440904"]),
                ("DRR075739_1.fastq DRR075740_1.fastq", ["DRR075739", "DRR075740"]),
                ("sample_A1_F10.fastq", []),
                ("XSRR7892090.fastq", []),                           # part of another word
                ("SRR123.fastq", [])):                               # too short to be a run
            with self.subTest(name):
                self.assertEqual(found, sequencing_runs.runs_in(name))

    def test_each_shape_has_its_column(self):
        for number, column in (("SRR7892090", "accession"), ("ERX1512345", "experiment"),
                               ("SRA1234567", "submission"), ("SAMEA4025148", "biosample"),
                               ("ers1234567", "biosample_alias"), ("PRJEB13385", "study"),
                               ("SRP123456", "study_alias"), ("pykF", None), ("sra", None)):
            with self.subTest(number):
                self.assertEqual(column, sequencing_runs.column_for(number))


class FromInputsTestCase(_Fixture):
    def test_read_files_naming_a_run_pair_the_sample_with_it(self):
        inputs.record_inputs(self.sample, reads("SRR7892090_R1.fastq.gz", "SRR7892090_R2.fastq.gz"))
        self.assertEqual([("SRR7892090", SampleRun.READ_FILES)], self.runs())
        self.assertIsNone(SampleRun.objects.get().recorded_by)

    def test_a_downloaded_run_says_so(self):
        inputs.record_inputs(self.sample, [inputs.Input(inputs.KIND_SRA, "SRR7892090")])
        self.assertEqual([("SRR7892090", SampleRun.DOWNLOADED)], self.runs())

    def test_files_naming_two_runs_give_two_records(self):
        inputs.record_inputs(self.sample, reads("SRR1111111_1.fastq", "SRR2222222_1.fastq"))
        self.assertEqual({"SRR1111111", "SRR2222222"}, {run for run, _ in self.runs()})

    def test_files_naming_none_give_none(self):
        inputs.record_inputs(self.sample, reads("clone_A_R1.fastq"))
        self.assertEqual([], self.runs())
        self.assertEqual(0, SequencingRun.objects.count())

    def test_importing_again_redoes_mutints_own_and_keeps_a_persons(self):
        inputs.record_inputs(self.sample, reads("SRR1111111_1.fastq"))
        sequencing_runs.save_pairings(self.sample, [
            {"run": "SRR1111111", "basis": SampleRun.READ_FILES, "note": ""},
            {"run": "ERR3333333", "basis": SampleRun.NAME, "note": "same clone name"}], self.owner)

        inputs.record_inputs(self.sample, reads("SRR2222222_1.fastq"))

        self.assertEqual([("SRR2222222", SampleRun.READ_FILES), ("ERR3333333", SampleRun.NAME)],
                         self.runs())
        kept = SampleRun.objects.get(run__accession="ERR3333333")
        self.assertEqual((self.owner, "same clone name"), (kept.recorded_by, kept.note))

    def test_a_pairing_somebody_entered_is_kept_when_mutint_finds_it_too(self):
        sequencing_runs.save_pairings(self.sample, [
            {"run": "SRR1111111", "basis": SampleRun.STATED, "note": "table S2"}], self.owner)
        inputs.record_inputs(self.sample, reads("SRR1111111_1.fastq"))
        self.assertEqual([("SRR1111111", SampleRun.STATED)], self.runs())

    def test_a_removed_automatic_pairing_returns_at_the_next_import(self):
        inputs.record_inputs(self.sample, reads("SRR1111111_1.fastq"))
        sequencing_runs.save_pairings(self.sample, [], self.owner)
        self.assertEqual([], self.runs())
        inputs.record_inputs(self.sample, reads("SRR1111111_1.fastq"))
        self.assertEqual([("SRR1111111", SampleRun.READ_FILES)], self.runs())

    def test_the_records_follow_the_leading_result_set(self):
        breseq, _ = call_sets.write_to(self.sample, "breseq")
        gatk, _ = call_sets.write_to(self.sample, "gatk")
        inputs.record_inputs(self.sample, reads("SRR1111111_1.fastq"), call_set=breseq)
        inputs.record_inputs(self.sample, reads("SRR2222222_1.fastq"), call_set=gatk)
        self.assertEqual([("SRR1111111", SampleRun.READ_FILES)], self.runs())

        call_sets.delete(self.experiment, [breseq])

        self.assertEqual([("SRR2222222", SampleRun.READ_FILES)], self.runs())

    def test_a_record_does_not_change_what_the_sample_was_made_from(self):
        """A component may download and align whatever `inputs` names, so a match somebody
        inferred must never appear there."""
        inputs.record_inputs(self.sample, reads("clone_A_R1.fastq"))
        before = list(self.sample.inputs)
        sequencing_runs.save_pairings(self.sample, [
            {"run": "SRR1111111", "basis": SampleRun.NAME, "note": ""}], self.owner)
        self.assertEqual(before, Sample.objects.get(pk=self.sample.pk).inputs)

    def test_one_run_on_two_samples_has_one_row_of_facts(self):
        other = self.make_sample(200)
        inputs.record_inputs(self.sample, reads("DRR075739_1.fastq"))
        inputs.record_inputs(other, reads("DRR075739_1.fastq"))
        self.assertEqual(1, SequencingRun.objects.count())
        self.assertEqual(2, SampleRun.objects.count())

    def test_deleting_the_sample_takes_its_pairings_and_leaves_the_run(self):
        inputs.record_inputs(self.sample, reads("DRR075739_1.fastq"))
        self.sample.delete()
        self.assertEqual((0, 1), (SampleRun.objects.count(), SequencingRun.objects.count()))


class SavePairingsTestCase(_Fixture):
    def test_a_person_cannot_claim_mutints_bases(self):
        for basis in SampleRun.AUTOMATIC:
            with self.subTest(basis), self.assertRaises(sequencing_runs.RunError):
                sequencing_runs.save_pairings(
                    self.sample, [{"run": "SRR1111111", "basis": basis}], self.owner)
        self.assertEqual([], self.runs())

    def test_a_bad_row_changes_nothing_and_every_one_is_named(self):
        sequencing_runs.save_pairings(self.sample, [
            {"run": "SRR1111111", "basis": SampleRun.STATED}], self.owner)
        with self.assertRaises(sequencing_runs.RunError) as raised:
            sequencing_runs.save_pairings(self.sample, [
                {"run": "SRR2222222", "basis": SampleRun.STATED},
                {"run": "PRJEB13385", "basis": SampleRun.STATED},
                {"run": "SRR4444444", "basis": "guess"}], self.owner)
        self.assertIn("PRJEB13385", str(raised.exception))
        self.assertIn("guess", str(raised.exception))
        self.assertEqual([("SRR1111111", SampleRun.STATED)], self.runs())


class PartialTestCase(_Fixture):
    def mark(self, sample_reads, run_reads):
        self.sample.set_record(Sample.COMPONENT, Sample.BRESEQ,
                               {} if sample_reads is None else {"reads": sample_reads})
        return sequencing_runs.is_partial(self.sample, SequencingRun(reads=run_reads))

    def test_under_ninety_percent_is_partial(self):
        self.assertTrue(self.mark(899, 1000))
        self.assertFalse(self.mark(900, 1000))
        self.assertFalse(self.mark(2000, 1000))          # both reads of each pair counted
        self.assertTrue(self.mark(16372, 2752240))       # Ford 2016, sample 1670

    def test_no_mark_when_either_count_is_missing(self):
        self.assertIsNone(self.mark(None, 1000))
        self.assertIsNone(self.mark(0, 1000))            # stored for a count never read
        self.assertIsNone(self.mark(1000, None))


ENA = {
    "SRR1111111": [{"run_accession": "SRR1111111", "sample_accession": "SAMN00000001",
                    "secondary_sample_accession": "SRS0000001",
                    "experiment_accession": "SRX0000001", "study_accession": "PRJNA000001",
                    "secondary_study_accession": "SRP000001",
                    "submission_accession": "SRA0000001", "sample_alias": "clone A",
                    "library_layout": "PAIRED", "read_count": "1000",
                    "fastq_ftp": "", "fastq_md5": "", "fastq_bytes": ""}],
}
ENA["PRJNA000001"] = ENA["SRR1111111"] + [dict(
    ENA["SRR1111111"][0], run_accession="SRR2222222", experiment_accession="SRX0000002",
    read_count="2000", sample_alias="clone B")]


class LookUpTestCase(_Fixture):
    """ENA is faked: no test uses the network."""

    def setUp(self):
        super().setUp()
        inputs.record_inputs(self.sample, reads("SRR1111111_1.fastq", "SRR2222222_1.fastq",
                                                "SRR9999999_1.fastq"))
        self.asked = []
        for target, value in (
                ("mutint_import.sra_fetch._filereport",
                 lambda token: self.asked.append(token) or ENA.get(token, [])),
                ("time.sleep", lambda seconds: None)):
            patcher = mock.patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def look_up(self, *args):
        out = io.StringIO()
        call_command("sequencing", "--look-up", *args, stdout=out)
        return out.getvalue()

    def test_it_fills_blanks_and_asks_by_study_for_the_rest(self):
        out = self.look_up()
        first = SequencingRun.objects.get(accession="SRR1111111")
        self.assertEqual(
            ("SRX0000001", "SRA0000001", "SAMN00000001", "SRS0000001", "PRJNA000001",
             "SRP000001", "clone A", 1000, "PAIRED"),
            tuple(getattr(first, fact) for fact in sequencing_runs.FACTS))
        self.assertEqual(2000, SequencingRun.objects.get(accession="SRR2222222").reads)
        # One request for the run, one for its study, one for the run the archive lacks.
        self.assertEqual(["SRR1111111", "PRJNA000001", "SRR9999999"], self.asked)
        self.assertIn("SRR9999999: the archive does not know it", out)
        self.assertFalse(SequencingRun.objects.filter(looked_up_at__isnull=True).exists())

    def test_it_reports_a_disagreement_and_leaves_it(self):
        SequencingRun.objects.filter(accession="SRR1111111").update(reads=5, study="PRJNA999999")
        out = self.look_up()
        run = SequencingRun.objects.get(accession="SRR1111111")
        self.assertEqual((5, "PRJNA999999"), (run.reads, run.study))
        self.assertIn("SRR1111111: reads is 5 here and 1000 at the archive", out)

    def test_a_dry_run_changes_nothing_and_nothing_is_asked_twice(self):
        self.look_up("--dry-run")
        self.assertFalse(SequencingRun.objects.exclude(biosample="").exists())
        self.assertTrue(SequencingRun.objects.filter(looked_up_at__isnull=True).exists())
        self.look_up()
        self.asked.clear()
        self.look_up()
        self.assertEqual([], self.asked)


class CommandTestCase(_Fixture):
    def run_command(self, *args):
        out = io.StringIO()
        call_command("sequencing", *args, stdout=out)
        return out.getvalue()

    def write(self, rows, columns=("sample_id", "run", "basis", "note", "biosample")):
        handle = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, newline="")
        self.addCleanup(os.unlink, handle.name)
        writer = csv.writer(handle)
        writer.writerow(columns)
        writer.writerows(rows)
        handle.close()
        return handle.name

    def test_from_reads_fills_in_what_an_import_would_have(self):
        self.sample.set_record(Sample.COMPONENT, Sample.INPUTS, {"items": [
            {"kind": "reads", "value": "SRR1111111_1.fastq", "group": 1, "mate": None}]})
        self.assertIn("Would add 1 pairing to 1 run, on 1 sample",
                      self.run_command("--from-reads", "--dry-run"))
        self.assertEqual([], self.runs())
        self.assertIn("Added 1 pairing", self.run_command("--from-reads"))
        self.assertEqual([("SRR1111111", SampleRun.READ_FILES)], self.runs())
        self.assertIn("Added 0 pairings", self.run_command("--from-reads"))

    def test_apply_records_rows_and_skips_samples_with_no_run(self):
        other = self.make_sample(200)
        path = self.write([[self.sample.pk, "srr1111111", "name", "by clone name", "SAMN00000001"],
                           [other.pk, "", "", "", ""]])
        self.assertIn("Would have added 1", self.run_command("--apply", path, "--dry-run"))
        self.assertEqual([], self.runs())
        self.run_command("--apply", path)
        self.assertEqual([("SRR1111111", SampleRun.NAME)], self.runs())
        self.assertEqual("SAMN00000001", SequencingRun.objects.get().biosample)
        self.assertEqual([], self.runs(other))

    def test_a_bad_row_changes_nothing(self):
        path = self.write([[self.sample.pk, "SRR1111111", "stated", "", ""],
                           [999999, "SRR2222222", "stated", "", ""],
                           [self.sample.pk, "SRR3333333", "read_files", "", ""]])
        with self.assertRaises(CommandError) as raised:
            self.run_command("--apply", path)
        self.assertIn("line 3", str(raised.exception))
        self.assertIn("line 4", str(raised.exception))
        self.assertEqual([], self.runs())

    def test_a_sample_is_never_named_by_name_alone(self):
        path = self.write([["c1", "SRR1111111", "stated"]], columns=("sample", "run", "basis"))
        with self.assertRaises(CommandError):
            self.run_command("--apply", path)

    def test_export_lists_every_sample_and_reads_back(self):
        other = self.make_sample(200)
        sequencing_runs.save_pairings(self.sample, [
            {"run": "SRR1111111", "basis": SampleRun.STATED, "note": "table S2"}], self.owner)
        text = self.run_command("--export")
        rows = list(csv.DictReader(io.StringIO(text)))
        self.assertEqual({str(self.sample.pk): "SRR1111111", str(other.pk): ""},
                         {row["sample_id"]: row["run"] for row in rows})
        SampleRun.objects.all().delete()
        handle = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False)
        self.addCleanup(os.unlink, handle.name)
        handle.write(text)
        handle.close()
        self.run_command("--apply", handle.name)
        self.assertEqual([("SRR1111111", SampleRun.STATED)], self.runs())


@override_settings(MUTINT_ACCESSIONS=NUMBERS)
class CommandWithAccessionsTestCase(CommandTestCase):
    """The same, on a site that issues its own numbers; and a row may name its sample by one."""

    def test_a_row_may_name_its_sample_by_accession(self):
        from mutint_experiment import accessions
        accessions.ensure(self.experiment)
        number = Sample.objects.get(pk=self.sample.pk).accession
        path = self.write([[number, "SRR1111111", "stated"]],
                          columns=("sample_accession", "run", "basis"))
        self.run_command("--apply", path)
        self.assertEqual([("SRR1111111", SampleRun.STATED)], self.runs())


class PagesTestCase(_Fixture):
    def setUp(self):
        super().setUp()
        self.reader = User.objects.create(username="reader", email="r@e.com", is_active=True)
        grant_project_access(self.project, self.reader, ROLE_READ)
        self.stranger = User.objects.create(username="stranger", email="s@e.com", is_active=True)
        self.url = "/sample/%d/runs/" % self.sample.pk

    def post(self, rows):
        return self.client.post(self.url, {"rows": json.dumps(rows)})

    def test_an_editor_saves_and_everyone_else_is_refused(self):
        rows = [{"run": "SRR1111111", "basis": SampleRun.NAME, "note": "clone name"}]
        self.assertEqual(403, self.post(rows).status_code)                # signed out
        for user in (self.reader, self.stranger):
            self.client.force_login(user)
            self.assertEqual(403, self.post(rows).status_code)
        self.assertEqual([], self.runs())

        self.client.force_login(self.owner)
        self.assertEqual(200, self.post(rows).status_code)
        self.assertEqual([("SRR1111111", SampleRun.NAME)], self.runs())
        self.assertEqual(self.owner, SampleRun.objects.get().recorded_by)

    def test_a_locked_experiment_refuses_its_owner(self):
        self.experiment.lock(self.owner)
        self.client.force_login(self.owner)
        self.assertEqual(403, self.post([{"run": "SRR1111111", "basis": SampleRun.NAME}]).status_code)
        self.assertEqual([], self.runs())

    def test_a_bad_row_is_a_400_naming_it(self):
        self.client.force_login(self.owner)
        response = self.post([{"run": "pykF", "basis": SampleRun.NAME}])
        self.assertEqual(400, response.status_code)
        self.assertIn("PYKF is not a run number", response.json()["error"])

    def test_the_sample_page_marks_inferred_and_partial_for_a_reader(self):
        self.sample.set_record(Sample.COMPONENT, Sample.BRESEQ, {"reads": 100})
        sequencing_runs.save_pairings(self.sample, [
            {"run": "SRR1111111", "basis": SampleRun.NAME, "note": ""}], self.owner)
        SequencingRun.objects.update(reads=1000, study="PRJNA000001")
        self.client.force_login(self.reader)
        page = self.client.get("/mutations/breseq?experiment_id=%d&sample_id=%d"
                               % (self.experiment.pk, self.sample.pk)).content.decode()
        for words in ("SRR1111111", ">inferred<", ">partial<", "PRJNA000001"):
            self.assertIn(words, page)

    def test_the_overview_lists_studies_only_where_there_are_runs(self):
        self.client.force_login(self.reader)
        address = "/stats/?experiment_id=%d" % self.experiment.pk
        self.assertNotIn("experiment-sequencing", self.client.get(address).content.decode())
        inputs.record_inputs(self.sample, reads("SRR1111111_1.fastq"))
        self.make_sample(200)
        SequencingRun.objects.update(study="PRJNA000001")
        page = self.client.get(address).content.decode()
        self.assertIn("PRJNA000001", page)
        self.assertIn("1 of 2 samples has a public run recorded", page)


class SearchTestCase(_Fixture):
    def setUp(self):
        super().setUp()
        inputs.record_inputs(self.sample, reads("SRR1111111_1.fastq"))
        SequencingRun.objects.update(study="PRJNA000001", biosample="SAMN00000001",
                                     experiment="SRX0000001", submission="SRA0000001")
        self.stranger = User.objects.create(username="stranger", email="s@e.com", is_active=True)

    def test_any_of_a_runs_numbers_goes_to_its_sample(self):
        self.client.force_login(self.owner)
        for number in ("SRR1111111", "srx0000001", "SRA0000001", "SAMN00000001", "PRJNA000001"):
            with self.subTest(number):
                response = self.client.get("/search/", {"gene": number})
                self.assertEqual(302, response.status_code)
                self.assertIn("sample_id=%d" % self.sample.pk, response["Location"])

    def test_several_samples_are_listed(self):
        other = self.make_sample(200)
        inputs.record_inputs(other, reads("SRR2222222_1.fastq"))
        SequencingRun.objects.update(study="PRJNA000001")
        self.client.force_login(self.owner)
        page = self.client.get("/search/", {"gene": "PRJNA000001"}).content.decode()
        self.assertIn("search-run-samples", page)
        for sample in (self.sample, other):
            self.assertIn("sample_id=%d" % sample.pk, page)

    def test_a_private_samples_run_tells_a_stranger_nothing(self):
        for user in (None, self.stranger):
            if user:
                self.client.force_login(user)
            response = self.client.get("/search/", {"gene": "SRR1111111"})
            self.assertEqual(200, response.status_code)
            self.assertNotIn("sample_id=%d" % self.sample.pk, response.content.decode())
            self.assertNotIn("search-run-samples", response.content.decode())
        self.assertEqual([], list(sequencing_runs.find("SRR1111111", self.stranger)))

    def test_a_trashed_experiment_is_not_found(self):
        self.experiment.soft_delete(self.owner)
        self.assertEqual([], list(sequencing_runs.find("SRR1111111", self.owner)))


@override_settings(MUTINT_ACCESSIONS=NUMBERS)
class SearchWithAccessionsTestCase(SearchTestCase):
    """The same, on a site that issues its own numbers."""
