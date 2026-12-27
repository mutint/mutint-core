"""Naming an experiment's organism, and placing it in the tree of life."""

import gc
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


def answer(genus="Escherichia", species="Escherichia coli", name=REL606, tax_id=413997,
           rank="STRAIN"):
    return {"reports": [{"taxonomy": {
        "tax_id": tax_id, "rank": rank, "current_scientific_name": {"name": name},
        "classification": {
            "domain": {"name": "Bacteria", "id": 2}, "order": {"name": "Enterobacterales", "id": 91347},
            "phylum": {"name": "Pseudomonadota", "id": 1224}, "genus": {"name": genus, "id": 561},
            "species": {"name": species, "id": 562}}}}]}


SPECIES = answer(name="Escherichia coli", tax_id=562, rank="SPECIES")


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

    def install(self, header="  ORGANISM  %s" % REL606, taxon=None):
        with open(os.path.join(FIXTURES, "synthetic.gbk")) as handle:
            lines = [line for line in handle.read().split("\n")
                     if not line.startswith(("SOURCE", "  ORGANISM")) and "/organism=" not in line]
        if taxon:
            at = next(i for i, line in enumerate(lines) if "/mol_type=" in line)
            lines.insert(at, '                     /db_xref="taxon:%d"' % taxon)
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
        self.assertEqual(["Bacteria", "Pseudomonadota", "Enterobacterales", "Escherichia", "Escherichia coli",
                          REL606], self.names())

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
            {"accession": "GCF_1.1", "name": "ASM1", "organism": REL606, "tax_id": 413997}, "NC_1.1")
        self.assertTrue(organism.fill(self.experiment))
        self.assertEqual((REL606, 413997), (self.experiment.organism, self.experiment.tax_id))

    def test_a_population_names_it_last(self):
        Population.objects.create(experiment=self.experiment, name="1",
                                  species="Escherichia coli", strain="REL606")
        self.assertEqual(("Escherichia coli REL606", None), organism.find(self.experiment))

    def test_an_unregistered_strain_is_placed_by_its_species(self):
        self.asked.side_effect = [UNKNOWN, SPECIES]
        found = organism.look_up("Escherichia coli homemade")
        self.assertEqual((562, "species"), (found["tax_id"], found["tax_rank"]))
        self.assertEqual({"rank": "strain", "name": "Escherichia coli homemade", "tax_id": None},
                         found["lineage"][-1])

    def test_the_reference_s_own_tax_id_is_asked_for_rather_than_its_name(self):
        self.install(taxon=413997)
        self.assertEqual((413997, "strain"), (self.experiment.tax_id, self.experiment.tax_rank))
        self.assertEqual([561, 562, 413997],
                         [entry["tax_id"] for entry in self.experiment.lineage[3:]])
        self.assertEqual(1, self.asked.call_count)
        self.assertTrue(self.asked.call_args.args[0].endswith("/413997/dataset_report"))

    def test_a_strain_filed_under_its_species_id_is_still_a_strain(self):
        self.asked.return_value = SPECIES
        found = organism.look_up("Escherichia coli homemade", 562)
        self.assertEqual(("Escherichia coli homemade", None),
                         (found["lineage"][-1]["name"], found["lineage"][-1]["tax_id"]))

    def test_an_id_ncbi_does_not_know_falls_back_to_the_name_and_is_dropped(self):
        self.asked.side_effect = [UNKNOWN, answer()]
        self.assertEqual(413997, organism.look_up(REL606, 999999999)["tax_id"])
        self.asked.side_effect = None
        self.asked.return_value = UNKNOWN
        self.experiment.organism, self.experiment.tax_id = "999999999", 999999999
        self.experiment.save()
        organism.store_lineage(self.experiment)
        self.experiment.refresh_from_db()
        self.assertEqual(("999999999", None), (self.experiment.organism, self.experiment.tax_id))

    def test_what_counts_as_a_tax_id(self):
        for text in ("413997", "taxon:413997", "txid413997", "Tax ID 413997", " taxid: 413997 "):
            self.assertEqual(413997, organism.parse_tax_id(text), text)
        for text in ("", None, "Escherichia coli 413997", "K-12", "12345678901"):
            self.assertIsNone(organism.parse_tax_id(text), text)

    def test_a_taxon_renamed_between_lookups_is_one_name(self):
        def row(name, tax_id):
            return organism.ranks_of("x", [{"rank": "genus", "name": name, "tax_id": tax_id}])
        named = organism.one_name_each([row("Methylobacterium", 7), row("Methylorubrum", 7),
                                        organism.ranks_of("Methylobacterium extorquens", [])])
        self.assertEqual(["Methylorubrum"] * 3, [entry["genus"] for entry in named])

    def test_a_renamed_species_is_not_a_strain(self):
        self.asked.return_value = answer("Methylorubrum", "Methylorubrum extorquens",
                                         name="Methylorubrum extorquens", tax_id=562, rank="SPECIES")
        self.assertEqual(["Bacteria", "Pseudomonadota", "Enterobacterales", "Methylorubrum",
                          "Methylorubrum extorquens"],
                         [entry["name"] for entry in organism.look_up("Methylobacterium extorquens")["lineage"]])

    def test_a_name_ncbi_does_not_know_has_no_lineage(self):
        self.asked.return_value = UNKNOWN
        self.assertIsNone(organism.look_up("Nonesuch bogusii"))

    def test_only_the_name_is_sent(self):
        organism.look_up(REL606)
        url, params, _ = self.asked.call_args.args
        self.assertTrue(url.endswith("/Escherichia%20coli%20B%20str.%20REL606/dataset_report"), url)
        self.assertEqual({}, params)

    def test_ranks_are_read_from_the_name_without_a_lineage(self):
        self.assertEqual([None, "Escherichia", "Escherichia coli", REL606],
                         [organism.ranks_of(REL606, [])[rank][0] for rank in organism.RANKS])
        for nameless in ("", "413997"):
            self.assertEqual({(None, None)}, set(organism.ranks_of(nameless, []).values()))

    def test_the_edit_page_sets_it_and_looks_it_up(self):
        self.client.force_login(self.owner)
        url = "/experiment/%d/" % self.experiment.id
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(url + "update/", {"name": "E", "organism": REL606})
        self.experiment.refresh_from_db()
        self.assertEqual(6, len(self.experiment.lineage))
        self.assertContains(self.client.get(url + "edit/"), 'value="%s"' % REL606)
        self.assertContains(self.client.get("/stats/?experiment_id=%d" % self.experiment.id),
                            'id="experiment-organism"')

        self.assertContains(self.client.get("/stats/?experiment_id=%d" % self.experiment.id),
                            "https://www.ncbi.nlm.nih.gov/datasets/taxonomy/413997/")

        # A caller that says nothing about it changes nothing, and an unchanged one asks nothing.
        self.asked.reset_mock()
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(url + "update/", {"name": "E"})
            self.client.post(url + "update/", {"name": "E", "organism": REL606})
        self.asked.assert_not_called()

    def test_a_typed_tax_id_becomes_the_name(self):
        self.client.force_login(self.owner)
        url = "/experiment/%d/update/" % self.experiment.id
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(url, {"name": "E", "organism": "taxon:413997"})
        self.experiment.refresh_from_db()
        self.assertEqual((REL606, 413997), (self.experiment.organism, self.experiment.tax_id))

        # Another name is another organism, so the ID goes with the old one.
        self.asked.side_effect = ncbi_fetch.FetchError("no network")
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(url, {"name": "E", "organism": "Mine"})
        self.experiment.refresh_from_db()
        self.assertEqual((None, "", []), (self.experiment.tax_id, self.experiment.tax_rank,
                                          self.experiment.lineage))

    def test_it_travels_in_an_archive(self):
        self.install()
        manifest = json.loads(json.dumps(archive.build_manifest(self.experiment)))
        other = Experiment.objects.create(name="F", project=self.experiment.project)
        archive.apply_manifest(other, manifest, {})
        other.refresh_from_db()
        self.assertEqual([getattr(self.experiment, field) for field in organism.FIELDS],
                         [getattr(other, field) for field in organism.FIELDS])
        self.assertEqual(413997, other.tax_id)

        # One written before the field existed says nothing, so it changes nothing.
        del manifest["experiment"]["organism"], manifest["experiment"]["lineage"]
        archive.apply_manifest(other, manifest, {})
        other.refresh_from_db()
        self.assertEqual(REL606, other.organism)

    def test_fill_asks_again_for_a_lineage_without_the_higher_ranks(self):
        self.install(taxon=413997)
        whole = self.experiment.lineage
        self.asked.reset_mock()
        call_command("organisms", fill=True, stdout=io.StringIO())
        self.asked.assert_not_called()
        Experiment.objects.filter(pk=self.experiment.pk).update(
            lineage=[entry for entry in whole if entry["rank"] in organism.RANKS])
        call_command("organisms", fill=True, stdout=io.StringIO())
        self.experiment.refresh_from_db()
        self.assertEqual(whole, self.experiment.lineage)

    def test_a_name_somebody_typed_has_the_installations_organisms_in_italics(self):
        self.install()
        Project.objects.update(name="E. coli & E.coli, Ecoli_x")
        Experiment.objects.update(name="Escherichia coli vs Bacillus", notes="E. coli <b>")
        self.client.force_login(self.owner)
        shown = "<i>E. coli</i> &amp; <i>E.coli</i>, Ecoli_x"
        for url in ("/project/", "/experiment/", "/project/%d/" % self.experiment.project_id):
            self.assertContains(self.client.get(url), shown)
        page = self.client.get("/stats/?experiment_id=%d" % self.experiment.id)
        self.assertContains(page, "<i>Escherichia coli</i> vs Bacillus</span>")
        self.assertContains(page, "<p><i>E. coli</i> &lt;b&gt;</p>")
        self.assertContains(page, "<i>Escherichia coli</i> B str. REL606")
        self.assertContains(page, ": Escherichia coli vs Bacillus experiment overview</title>")

        # The names are read again for each request, so a new organism is not missed.
        gc.collect()
        Experiment.objects.update(organism="Bacillus subtilis", lineage=[])
        self.assertContains(self.client.get("/experiment/"), "Escherichia coli vs <i>Bacillus</i>")

    def test_the_command_lists_and_fills(self):
        self.install()
        Experiment.objects.filter(pk=self.experiment.pk).update(organism="", lineage=[])
        out = io.StringIO()
        call_command("organisms", stdout=out)
        self.assertIn("P / E: not specified", out.getvalue())
        call_command("organisms", fill=True, stdout=out)
        self.assertIn("P / E: %s (taxon 413997 strain)" % REL606, out.getvalue())

        # A name with no ID gets one; `--fill` keeps the name.
        Experiment.objects.filter(pk=self.experiment.pk).update(tax_id=None, tax_rank="")
        call_command("organisms", fill=True, stdout=out)
        self.experiment.refresh_from_db()
        self.assertEqual((REL606, 413997), (self.experiment.organism, self.experiment.tax_id))
