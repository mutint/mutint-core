"""Naming an experiment's organism, and placing it in the tree of life."""

import io
import json
import os
import shutil
import tempfile
from unittest import mock

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings

from mutint_experiment.models import Experiment, Population, Project
from mutint_import import annotation, archive, ncbi_fetch, organism, reference
from mutint_import.annotate.tests.test_annotator import FIXTURES
from mutint_sample import ncbi
from mutint_sample.models import ReferenceSequences

REL606 = "Escherichia coli B str. REL606"


def answer(genus="Escherichia", species="Escherichia coli"):
    return {"reports": [{"taxonomy": {"rank": "STRAIN", "classification": {
        "phylum": {"name": "Pseudomonadota", "id": 1224}, "genus": {"name": genus, "id": 1},
        "species": {"name": species, "id": 2}}}}]}


UNKNOWN = {"reports": [{"query": ["x"], "errors": [{"reason": "not a recognized name"}]}]}


class OrganismTestCase(TestCase):

    def setUp(self):
        store = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, store, True)
        settings = override_settings(MUTINT_STORE_DIR=store)
        settings.enable()
        self.addCleanup(settings.disable)
        self.owner = User.objects.create(username="owner", is_active=True)
        self.experiment = Experiment.objects.create(
            name="E", project=Project.objects.create(name="P", user=self.owner))
        patcher = mock.patch.object(ncbi_fetch, "_datasets_json", return_value=answer())
        self.asked = patcher.start()
        self.addCleanup(patcher.stop)

    def install(self, header="  ORGANISM  %s" % REL606):
        with open(os.path.join(FIXTURES, "synthetic.gbk")) as handle:
            lines = [line for line in handle.read().split("\n")
                     if not line.startswith(("SOURCE", "  ORGANISM")) and "/organism=" not in line]
        at = next(i for i, line in enumerate(lines) if line.startswith("FEATURES"))
        if header:
            lines[at:at] = ["SOURCE      x", header, "            Bacteria; Pseudomonadota."]
        path = os.path.join(tempfile.mkdtemp(), "r.gbk")
        self.addCleanup(shutil.rmtree, os.path.dirname(path), True)
        with open(path, "w") as handle:
            handle.write("\n".join(lines))
        gff3, sequences, _, _ = reference.normalize_references([(path, "r.gbk")])
        with self.captureOnCommitCallbacks(execute=True):
            annotation.install_annotation(self.experiment, gff3, sequences)
        self.experiment.refresh_from_db()

    def names(self):
        return [entry["name"] for entry in self.experiment.lineage]

    def test_a_genbank_reference_names_it_and_ncbi_places_it(self):
        self.install()
        self.assertEqual(REL606, self.experiment.organism)
        self.assertEqual(["Pseudomonadota", "Escherichia", "Escherichia coli", REL606], self.names())

    def test_a_name_somebody_typed_is_kept(self):
        Experiment.objects.filter(pk=self.experiment.pk).update(organism="Mine")
        self.install()
        self.assertEqual("Mine", self.experiment.organism)
        self.asked.assert_not_called()

    def test_ncbi_being_unreachable_costs_only_the_ranks(self):
        self.asked.side_effect = ncbi_fetch.FetchError("no network")
        self.install()
        self.assertEqual((REL606, []), (self.experiment.organism, self.experiment.lineage))

    def test_a_matched_assembly_names_it_when_the_file_does_not(self):
        self.install(header=None)
        self.assertEqual("", self.experiment.organism)
        entry = ReferenceSequences.objects.get(experiment=self.experiment).seq_ids[0]
        ncbi.record_assembly_member(
            entry["sha256"], entry["length"],
            {"accession": "GCF_1.1", "name": "ASM1", "organism": REL606}, "NC_1.1")
        self.assertTrue(organism.fill(self.experiment))
        self.assertEqual(REL606, self.experiment.organism)

    def test_a_population_names_it_last(self):
        Population.objects.create(experiment=self.experiment, name="1",
                                  species="Escherichia coli", strain="REL606")
        self.assertEqual("Escherichia coli REL606", organism.find(self.experiment))

    def test_an_unregistered_strain_is_placed_by_its_species(self):
        self.asked.side_effect = [UNKNOWN, answer()]
        self.assertEqual(["Pseudomonadota", "Escherichia", "Escherichia coli",
                          "Escherichia coli homemade"],
                         [entry["name"] for entry in organism.look_up("Escherichia coli homemade")])

    def test_a_renamed_species_is_not_a_strain(self):
        self.asked.return_value = answer("Methylorubrum", "Methylorubrum extorquens")
        self.assertEqual(["Pseudomonadota", "Methylorubrum", "Methylorubrum extorquens"],
                         [entry["name"] for entry in organism.look_up("Methylobacterium extorquens")])

    def test_a_name_ncbi_does_not_know_has_no_lineage(self):
        self.asked.return_value = UNKNOWN
        self.assertEqual([], organism.look_up("Nonesuch bogusii"))

    def test_only_the_name_is_sent(self):
        organism.look_up(REL606)
        url, params, _ = self.asked.call_args.args
        self.assertTrue(url.endswith("/Escherichia%20coli%20B%20str.%20REL606/dataset_report"), url)
        self.assertEqual({}, params)

    def test_ranks_are_read_from_the_name_without_a_lineage(self):
        self.assertEqual({"phylum": None, "genus": "Escherichia", "species": "Escherichia coli",
                          "strain": REL606}, organism.ranks_of(REL606, []))
        self.assertEqual([None] * 4, list(organism.ranks_of("", []).values()))

    def test_the_edit_page_sets_it_and_looks_it_up(self):
        self.client.force_login(self.owner)
        url = "/experiment/%d/" % self.experiment.id
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(url + "update/", {"name": "E", "organism": REL606})
        self.experiment.refresh_from_db()
        self.assertEqual(4, len(self.experiment.lineage))
        self.assertContains(self.client.get(url + "edit/"), 'value="%s"' % REL606)
        self.assertContains(self.client.get("/stats/?experiment_id=%d" % self.experiment.id),
                            'id="experiment-organism"')

        # A caller that says nothing about it changes nothing, and an unchanged one asks nothing.
        self.asked.reset_mock()
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(url + "update/", {"name": "E"})
            self.client.post(url + "update/", {"name": "E", "organism": REL606})
        self.asked.assert_not_called()

    def test_it_travels_in_an_archive(self):
        self.install()
        manifest = json.loads(json.dumps(archive.build_manifest(self.experiment)))
        other = Experiment.objects.create(name="F", project=self.experiment.project)
        archive.apply_manifest(other, manifest, {})
        other.refresh_from_db()
        self.assertEqual((self.experiment.organism, self.experiment.lineage),
                         (other.organism, other.lineage))

        # One written before the field existed says nothing, so it changes nothing.
        del manifest["experiment"]["organism"], manifest["experiment"]["lineage"]
        archive.apply_manifest(other, manifest, {})
        other.refresh_from_db()
        self.assertEqual(REL606, other.organism)

    def test_the_command_lists_and_fills(self):
        self.install()
        Experiment.objects.filter(pk=self.experiment.pk).update(organism="", lineage=[])
        out = io.StringIO()
        call_command("organisms", stdout=out)
        self.assertIn("P / E: not specified", out.getvalue())
        call_command("organisms", fill=True, stdout=out)
        self.assertIn("P / E: %s (Pseudomonadota)" % REL606, out.getvalue())
