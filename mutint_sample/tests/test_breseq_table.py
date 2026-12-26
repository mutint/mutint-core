"""
The per-sample breseq report page.

What is worth asserting is that the stored annotation round-trips back into
breseq's own markup -- the coloring, the arrows, the underlined codon base --
because that is the whole reason the page exists rather than being another
rendering of the cross-sample table.
"""

import os
import re
import shutil
import tempfile
from datetime import datetime

from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from mutint_experiment.models import Experiment
from mutint_import import annotation, gd_import, reference, reference_store
from mutint_import.tests.test_annotation import _uploaded_as
from mutint_sample.breseq_report import build_rows, gd_entry
from mutint_sample.mutation_matrix import GENE_LIST_COLUMNS
from mutint_sample.models import Mutation, MutationCall, Sample

FIXTURES = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), "mutint_import", "annotate", "tests", "fixtures")
SYNTHETIC_GFF3 = os.path.join(FIXTURES, "synthetic.gff3")
SYNTHETIC_GD = os.path.join(FIXTURES, "synthetic.gd")

PAGE = "/mutations/breseq"


class BreseqTablePageTestCase(TestCase):

    def setUp(self):
        annotation.clear_cache()
        self.addCleanup(annotation.clear_cache)
        self.user = User.objects.create(
            username="tester", first_name="Test", last_name="User", email="t@e.com",
            is_active=True, is_staff=True, is_superuser=True, date_joined=datetime.now())

        self.store = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.store, True)
        patcher = override_settings(MUTINT_STORE_DIR=self.store)
        patcher.enable()
        self.addCleanup(patcher.disable)

        context = gd_import._prepare_experiment("syn project", "syn exp", "tester", False)
        self.experiment = context["experiment"]
        gff3_text, sequences = reference.normalize_reference(SYNTHETIC_GFF3)
        reference_store.establish_or_check(self.experiment, gff3_text, sequences)
        gd_import.import_gd_files(
            [_uploaded_as(SYNTHETIC_GD, "1-1-1-1.gd")],
            project_name="syn project", experiment_name="syn exp", owner_name="tester")

        self.sample = Sample.objects.get()
        self.client.force_login(self.user)

    def get_page(self, **params):
        params.setdefault("experiment_id", self.experiment.id)
        return self.client.get(PAGE, params)

    def content(self, **params):
        return self.get_page(**params).content.decode()

    # --- the page itself ------------------------------------------------------

    def test_it_renders(self):
        response = self.get_page()
        self.assertEqual(200, response.status_code)
        self.assertContains(response, "breseq-table")

    def test_every_mutation_of_the_sample_is_a_row(self):
        rows = build_rows(list(MutationCall.objects.all()))
        self.assertEqual(40, len(rows))
        self.assertTrue(all(row["annotated"] for row in rows))

    def test_it_names_the_columns_for_what_they_hold(self):
        """Type and Reference, not breseq's evidence and seq id.

        Those named the .gd field rather than the column: the first renders
        mutation_type, the second the reference sequence name.
        """
        content = self.content()
        for header in ("Type", "Reference", "Position", "Mutation", "Annotation",
                       "Gene", "Description"):
            self.assertIn(">%s</th>" % header, content)
        for old_name in ("<th>evidence</th>", "<th>seq&nbsp;id</th>", "<th>position</th>"):
            self.assertNotIn(old_name, content)

    def test_every_header_carries_its_column_class(self):
        """This is what lets alignment be stated once and hold for both.

        Without it the headers fall back to Bootstrap's th { text-align: left }
        while the cells beneath align independently -- invisible to any test that
        only checks header text, which is how the two drifted apart.
        """
        content = self.content()
        for column in ("evidence", "seq-id", "position", "mutation", "snp-type", "annotation",
                       "gene", "description"):
            self.assertIn('<th class="breseq-%s" data-column=' % column, content)
            self.assertIn('<td class="breseq-%s" data-column=' % column, content)

    # --- breseq's markup ------------------------------------------------------

    def test_a_nonsense_snp_is_colored_by_effect(self):
        self.assertIn("snp_type_nonsense", self.content())

    def test_the_changed_base_in_a_codon_is_marked(self):
        self.assertIn("mutation_in_codon", self.content())

    def test_gene_names_are_italic_with_a_strand_arrow(self):
        content = self.content()
        self.assertIn("<i>thrA</i>", content)
        self.assertIn("&rarr;", content)

    def test_the_gene_list_toggle_script_is_loaded(self):
        """Rendered, not read off the file: a <script> outside a block is discarded silently.

        Past 15 genes a deletion's Description collapses behind a Show button, and the
        handler for it lives in a shared file precisely because three pages render that
        markup and only this one used to carry the script.
        """
        self.assertIn("js/breseq_table.js", self.content())

    def test_a_deletion_renders_breseq_style(self):
        # Δ1,000 bp, non-breaking, as breseq writes it.
        self.assertIn("&Delta;1,000&nbsp;bp", self.content())

    def test_an_intergenic_mutation_shows_both_flanking_genes(self):
        content = self.content()
        self.assertIn("<i>thrA</i>", content)
        self.assertIn("<i>thrB</i>", content)

    # --- the sample picker ----------------------------------------------------

    def test_the_picker_lists_the_experiment_samples(self):
        response = self.get_page()
        self.assertContains(response, "sample_picker")
        self.assertContains(response, self.sample.label)

    def test_selecting_a_sample(self):
        response = self.get_page(sample_id=self.sample.id)
        self.assertEqual(200, response.status_code)
        self.assertContains(response, self.sample.label)

    def test_an_unknown_sample_falls_back_to_the_first(self):
        response = self.get_page(sample_id=999999)
        self.assertEqual(200, response.status_code)
        self.assertContains(response, "breseq-table")

    def test_a_junk_sample_id_does_not_500(self):
        response = self.get_page(sample_id="not-a-number")
        self.assertEqual(200, response.status_code)

    # --- frequency column -----------------------------------------------------

    def _make_population(self):
        self.sample.is_clonal = False
        self.sample.save()

    def test_a_clonal_sample_has_no_frequency_column(self):
        """Asserted by header count, not by matching markup.

        This was assertNotIn("<th>freq</th>"), which after the headers were
        renamed passed for a population sample too -- green while testing nothing.
        """
        self.assertEqual(8 + len(GENE_LIST_COLUMNS), self.content().count("<th "))
        self.assertNotIn("Freq", self.content())

    def test_a_population_sample_has_one(self):
        self._make_population()
        content = self.content()
        self.assertEqual(9 + len(GENE_LIST_COLUMNS), content.count("<th "))
        self.assertIn('<th class="breseq-freq" data-column="freq">Freq</th>', content)
        self.assertIn("100%", content)

    # --- the empty state ------------------------------------------------------

    def _empty_filter_params(self):
        """Ignore every gene, so the {% empty %} branch renders.

        Through the query string, which is how a reader sets their filter -- it used to write a
        shared `AleExperimentFilter` row, and there is no such row now.
        """
        return {"ignore_genes": ", ".join(
            Mutation.objects.values_list("gene", flat=True).distinct())}

    def test_the_empty_message_spans_exactly_the_columns_rendered(self):
        """The colspan was hardcoded to 8 while a clonal sample has 7 columns,
        because Freq is conditional -- so the message ran past the table.

        Compared against the headers actually rendered rather than against 7 and 8,
        so adding a ninth column fails here instead of silently drifting again. The
        markup still states the count twice; this is the guard.
        """
        for population in (False, True):
            with self.subTest(population=population):
                self.sample.is_clonal = not population
                self.sample.save()
                content = self.content(**self._empty_filter_params())

                self.assertIn("No mutations passed the current filters", content)
                headers = content.count("<th ")
                self.assertIn('colspan="%d"' % headers, content)

    def test_a_polymorphic_call_is_shaded(self):
        self.sample.is_clonal = False
        self.sample.save()
        call = MutationCall.objects.order_by("id").first()
        call.frequency = 0.42
        call.save()

        content = self.content()
        self.assertIn("polymorphism_table_row", content)
        self.assertIn("42.0%", content)

    # --- evidence column ------------------------------------------------------

    def test_evidence_links_to_the_alignment_when_there_is_one(self):
        self.sample.bam_stored = True
        self.sample.save()
        call = MutationCall.objects.order_by("id").first()
        self.assertIn("mutation_call_id=%s" % call.id, self.content())

    def test_evidence_is_plain_text_without_an_alignment(self):
        # A bare .gd import has no reads, so there is nothing to link to.
        self.assertFalse(self.sample.bam_stored)
        self.assertNotIn("mutation_call_id=", self.content())

    # --- rows with no annotation ---------------------------------------------

    def test_a_mutation_with_no_annotation_falls_back_to_the_flat_columns(self):
        mutation = Mutation.objects.get(start_position=130)
        mutation.annotation = None
        mutation.save()

        self.assertIsNone(gd_entry(mutation))
        row = build_rows([MutationCall.objects.get(mutation=mutation)])[0]
        self.assertFalse(row["annotated"])
        self.assertEqual(mutation.sequence_change, row["mutation"])

    def test_the_page_says_how_to_fix_unannotated_rows(self):
        """It says who can fix them, not the command: a page shows no shell command and
        no experiment id. The command is in docs/using/reference-genomes.md."""
        Mutation.objects.update(annotation=None)
        response = self.get_page()
        self.assertEqual(200, response.status_code)
        self.assertContains(response, "re-annotate")
        self.assertNotContains(response, "./mutint")


class BreseqTablePermissionTestCase(TestCase):
    """The page is scoped through the same helper the rest of /mutations uses."""

    def setUp(self):
        self.store = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.store, True)
        patcher = override_settings(MUTINT_STORE_DIR=self.store)
        patcher.enable()
        self.addCleanup(patcher.disable)
        User.objects.create(username="tester", first_name="Test", last_name="User",
                            email="t@e.com", is_active=True, is_staff=True,
                            date_joined=datetime.now())
        context = gd_import._prepare_experiment("syn project", "syn exp", "tester", False)
        self.experiment = context["experiment"]

    def test_a_stranger_does_not_get_the_page(self):
        stranger = User.objects.create(username="stranger", email="s@e.com",
                                       is_active=True, date_joined=datetime.now())
        self.client.force_login(stranger)
        response = self.client.get(PAGE, {"experiment_id": self.experiment.id})
        self.assertNotContains(response, "breseq-table", status_code=200)

    def test_an_experiment_with_no_samples_says_so(self):
        self.client.force_login(User.objects.get(username="tester"))
        response = self.client.get(PAGE, {"experiment_id": self.experiment.id})
        self.assertContains(response, "no samples")


class ReferencesMenuTestCase(BreseqTablePageTestCase):
    """The References menu, shared with the matrix: the same partial, the same key, over a
    server-rendered table whose rows say which contig they are on."""

    KEY = "mutation_matrix.references.%d"

    def test_every_row_carries_its_reference_as_plain_text(self):
        """`data-seq-id` is what the script hides by. The plain name, not breseq's HTML of it,
        whose hyphens are non-breaking entities."""
        content = self.content()
        rows = re.findall(r'<tr class="[^"]*" data-seq-id="([^"]*)"', content)
        self.assertEqual(len(rows), content.count("<tr class="))
        self.assertEqual({"SYN001"}, set(rows))
        self.assertNotIn("&#8209;", " ".join(rows))

    def test_the_menu_lists_the_samples_references(self):
        content = self.content()
        self.assertIn("data-breseq-references", content)
        self.assertIn('data-role="references"', content)
        self.assertIn('<li data-value="SYN001" class="active">', content)
        self.assertIn('data-role="reference-count">1</span>', content)
        self.assertIn('data-references="all"', content)
        self.assertIn('data-references="none"', content)
        self.assertIn('data-experiment-id="%d"' % self.experiment.id, content)

    def test_the_script_is_loaded(self):
        """Rendered HTML, not the template: a script outside a block is discarded silently."""
        self.assertIn("js/breseq_references.js", self.content())

    def test_a_signed_in_readers_choice_is_embedded(self):
        from mutint_common.preferences import set_preference
        key = self.KEY % self.experiment.id
        set_preference(self.user, key, {"hidden": ["SYN001"]})
        content = self.content()
        self.assertIn('id="breseq-references-prefs"', content)
        self.assertIn(key, content)
        self.assertIn('data-authenticated="1"', content)
        self.assertIn('data-preferences-url="/preferences/"', content)

    def test_nothing_is_embedded_before_a_choice_is_made(self):
        content = self.content()
        self.assertIn('id="breseq-references-prefs"', content)
        self.assertIn(">{}</script>", content)


class ControlTabsTestCase(BreseqTablePageTestCase):
    """The same strip as Compare's, minus Export -- and with the picker first.

    This page shows **one** sample, so its picker is called `Sample` and leads: the tab that
    decides what the page is about belongs before the ones that adjust how it is shown.
    Compare's menu is a multi-select and keeps the plural, and its own order.
    """

    def pane(self, content, key, next_marker):
        start = content.index('id="breseq_table-pane-%s"' % key)
        return content[start:content.index(next_marker, start)]

    def test_six_tabs_in_order(self):
        """Sample, Mutations, References, Columns, Filter, Export -- the same names Compare gives
        the same controls."""
        content = self.content()
        self.assertIn('data-control-tabs="breseq_table"', content)
        self.assertIn('data-prefs-id="breseq-references-prefs"', content)
        self.assertEqual(["samples", "filter", "references", "columns", "match", "export"],
                         re.findall(r'data-toggle="tab" data-tab="(\w+)"', content))
        self.assertIn('href="#breseq_table-pane-references">References</a>', content)
        self.assertIn('href="#breseq_table-pane-columns">Columns</a>', content)
        self.assertIn('href="#breseq_table-pane-match">Filter</a>', content)
        self.assertIn('<li class="active"><a data-toggle="tab" data-tab="filter"', content)

    def test_the_picker_is_singular_here(self):
        """Only one sample can be chosen on this page, and a plural tab would promise a
        multi-select the pane does not offer."""
        content = self.content()

        self.assertIn('data-tab="samples" href="#breseq_table-pane-samples">Sample</a>',
                      content)
        # The tab's own markup only: the sidebar has a Samples entry of its own.
        self.assertNotIn('data-tab="samples" href="#breseq_table-pane-samples">Samples</a>',
                         content)

    def test_each_control_sits_in_its_own_pane(self):
        content = self.content()
        self.assertIn("<b>Showing: </b>",
                      self.pane(content, "filter", 'id="breseq_table-pane-samples"'))
        self.assertIn('id="sample_picker"',
                      self.pane(content, "samples", 'id="breseq_table-pane-references"'))
        self.assertIn("data-breseq-references",
                      self.pane(content, "references", 'id="breseq_table-pane-columns"'))
        self.assertIn("data-breseq-columns",
                      self.pane(content, "columns", 'id="breseq_table-pane-match"'))
        self.assertIn("data-breseq-match", self.pane(content, "match", "<table"))

    def test_a_signed_in_readers_tab_is_embedded(self):
        from mutint_common.preferences import set_preference
        set_preference(self.user, "breseq_table.tab", {"tab": "references"})
        content = self.content()
        self.assertIn('id="breseq-references-prefs"', content)
        self.assertIn("breseq_table.tab", content)

    def test_an_experiment_with_no_samples_offers_only_the_picker(self):
        self.sample.delete()
        content = self.content()
        self.assertEqual(["samples"], re.findall(r'data-toggle="tab" data-tab="(\w+)"', content))
        self.assertIn("This experiment has no samples to show.", content)


class MatchTabTestCase(BreseqTablePageTestCase):
    """The Filter tab: the matrix's rules over the columns, on this page's server-rendered
    rows, remembering the matrix's own key so Compare and this page agree."""

    KEY = "mutation_matrix.filter.%d"

    def test_every_row_carries_its_position_as_a_number(self):
        """`data-position` is what the position rule reads: the bare start position, not
        breseq's commified HTML of it."""
        content = self.content()
        positions = re.findall(r'<tr class="[^"]*" data-seq-id="[^"]*" data-position="(\d+)"', content)
        self.assertEqual(len(positions), content.count("<tr class="))
        self.assertEqual(sorted(str(m.start_position) for m in Mutation.objects.all()),
                         sorted(positions))

    def test_the_pane_offers_the_matrix_columns_and_the_contigs(self):
        content = self.content()
        pane = content[content.index('id="breseq_table-pane-match"'):content.index("<table")]
        self.assertIn('data-experiment-id="%d"' % self.experiment.id, pane)
        self.assertIn('data-preferences-url="/preferences/"', pane)
        self.assertIn('<template data-role="match-rule">', pane)
        # The matrix's descriptive columns, not this table's: no Freq, so a rule stored by
        # either page names a column the other offers.
        self.assertIn('<option value="gene" selected>Gene</option>', pane)
        self.assertIn('<option value="position" data-kind="position">Position</option>', pane)
        self.assertNotIn('<option value="freq"', pane)
        length = self.experiment.reference.seq_ids[0]["length"]
        self.assertIn('<option value="SYN001" data-length="%d">SYN001</option>' % length, pane)

    def test_the_script_loads_after_the_references_script(self):
        """breseq_references.js owns hiding the rows; the Filter tab hands it a predicate,
        so it has to be there first."""
        content = self.content()
        self.assertLess(content.index("js/breseq_references.js"), content.index("js/breseq_match.js"))

    def test_a_signed_in_readers_rules_are_embedded(self):
        from mutint_common.preferences import set_preference
        key = self.KEY % self.experiment.id
        set_preference(self.user, key, {"rules": [{"column": "gene", "text": "thr"}]})
        content = self.content()
        self.assertIn(key, content)
        self.assertIn('"text": "thr"', content)


class ColumnsMenuTestCase(BreseqTablePageTestCase):
    """The Display tab's Columns menu, and the gene lists behind it: rendered on
    every row, hidden until the reader asks, and only on this page."""

    KEY = "breseq_table.columns"

    def test_the_menu_offers_every_column_with_breseqs_own_shown(self):
        content = self.content()
        self.assertIn("data-breseq-columns", content)
        self.assertIn('<li data-value="description" class="active">', content)
        self.assertIn('<li data-value="type" class="active">', content)
        self.assertIn('<li data-value="snp_type" class="active">', content)
        for column in GENE_LIST_COLUMNS:
            self.assertIn('<li data-value="%s">' % column.key, content)
        self.assertNotIn('<li data-value="freq"', content, "a clonal sample has no Freq")

    def test_a_mixed_samples_menu_offers_freq(self):
        self.sample.is_clonal = False
        self.sample.save()
        self.assertIn('<li data-value="freq" class="active">', self.content())

    def test_the_gene_list_columns_render_hidden(self):
        content = self.content()
        for column in GENE_LIST_COLUMNS:
            self.assertIn('<th class="breseq-gene-list" data-column="%s" hidden>%s</th>'
                          % (column.key, column.title), content)
        rows = content.count('<tr class="')
        self.assertEqual(rows * len(GENE_LIST_COLUMNS),
                         content.count('<td class="breseq-gene-list" data-column="'))
        self.assertEqual(rows * len(GENE_LIST_COLUMNS),
                         len(re.findall(r'<td class="breseq-gene-list" data-column="\w+" hidden>',
                                        content)))

    def test_the_cells_carry_what_the_annotator_decided(self):
        """The synthetic fixture's nonsense SNP inactivates thrA, a synonymous one only
        overlaps it, and an intergenic one sits in thrB's promoter -- gdtools' own answers,
        which test_annotator pins against the same fixture."""
        content = self.content()
        self.assertIn('data-column="genes_inactivated" hidden><i>thrA</i></td>', content)
        self.assertIn('data-column="genes_overlapping" hidden><i>thrA</i></td>', content)
        self.assertIn('data-column="genes_promoter" hidden><i>thrB</i></td>', content)
        self.assertIn('data-column="locus_tags_inactivated" hidden>b0001</td>', content)
        self.assertIn('data-column="single_gene_affected" hidden><i>thrA</i></td>', content)
        self.assertIn('data-column="single_locus_tag_affected" hidden>b0001</td>', content)

    def test_the_script_is_loaded(self):
        self.assertIn("js/breseq_columns.js", self.content())

    def test_a_signed_in_readers_choice_is_embedded(self):
        from mutint_common.preferences import set_preference
        set_preference(self.user, self.KEY, {"hidden": [], "shown": ["genes_inactivated"]})
        content = self.content()
        self.assertIn(self.KEY, content)
        self.assertIn('"shown": ["genes_inactivated"]', content)

    def test_the_other_pages_rendering_these_rows_get_no_gene_lists(self):
        """The genome browser and the curate listings render the same partial and pass no
        `gene_list_columns`, so their columns -- and curate's column indices -- are as they
        were."""
        from django.template import loader
        rows = build_rows(list(MutationCall.objects.all()))
        html = loader.get_template("breseq_table/_mutation_table.html").render(
            {"rows": rows, "empty_message": "Nothing."})
        self.assertNotIn("breseq-gene-list", html)
        self.assertEqual(8, html.count("<th "))
