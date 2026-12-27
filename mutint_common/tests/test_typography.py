"""breseq in italics: the rule, its escaping, and the builtin filter."""

import pathlib
import re

from django.template import Context, Template
from django.test import SimpleTestCase
from django.utils.safestring import mark_safe

from mutint_common.typography import ORGANISM_PATTERN, italicize, italicize_organism

STATIC_JS = (pathlib.Path(__file__).resolve().parents[1]
             / "staticfiles" / "js" / "mutint_typography.js")


class ItalicizeTestCase(SimpleTestCase):
    def test_the_name_is_wrapped(self):
        self.assertEqual("Run <i>breseq</i>", italicize("Run breseq"))
        self.assertEqual("<i>breseq</i> report", italicize("breseq report"))

    def test_a_sentence_may_end_on_it(self):
        self.assertEqual("passed to <i>breseq</i>.", italicize("passed to breseq."))

    def test_a_possessive_is_wrapped_and_escaped(self):
        self.assertEqual("<i>breseq</i>&#x27;s own report", italicize("breseq's own report"))

    def test_identifiers_and_paths_are_not_names(self):
        for text in ("breseq_table", "breseq-report", "/mutations/breseq", "breseq.css",
                     "mutint-breseq", "mutint_breseq"):
            self.assertEqual(text, italicize(text), text)

    def test_text_is_escaped_before_it_is_wrapped(self):
        """Run on what a tool or a person wrote, so the markup has to be ours alone."""
        self.assertEqual("&lt;b&gt;<i>breseq</i>&lt;/b&gt;", italicize("<b>breseq</b>"))

    def test_safe_text_is_left_alone(self):
        """Composed markup: a name inside one of its attributes must not grow a tag."""
        html = mark_safe('<a title="breseq report">x</a>')
        self.assertIs(html, italicize(html))

    def test_none_is_empty(self):
        self.assertEqual("", italicize(None))


class FilterTestCase(SimpleTestCase):
    def test_the_filter_needs_no_load(self):
        """A builtin, so a plugin's template uses it with nothing to remember."""
        rendered = Template("{{ label|italicize }}").render(Context({"label": "Run breseq"}))
        self.assertEqual("Run <i>breseq</i>", rendered)


class OrganismTestCase(SimpleTestCase):
    def test_italic_as_far_as_the_species(self):
        for name, marked in (
                ("Escherichia coli", "<i>Escherichia coli</i>"),
                ("Escherichia coli B str. REL606", "<i>Escherichia coli</i> B str. REL606"),
                ("Lactococcus cremoris subsp. cremoris MG1363",
                 "<i>Lactococcus cremoris</i> subsp. <i>cremoris</i> MG1363"),
                ("Synechocystis sp. PCC 6803", "<i>Synechocystis</i> sp. PCC 6803"),
                ("Escherichia phage T7", "Escherichia phage T7"),
                ("Mine & yours", "Mine &amp; yours"), ("413997", "413997"), ("", "")):
            self.assertEqual(marked, italicize_organism(name))


class BrowserHalfTestCase(SimpleTestCase):
    def test_the_script_has_the_organism_pattern(self):
        self.assertIn("/%s/" % ORGANISM_PATTERN.pattern, STATIC_JS.read_text())

    def test_the_script_names_the_same_names(self):
        """Two copies of one rule: the list of names is what is checked between them."""
        from mutint_common.typography import ITALIC_NAMES
        names = re.search(r"var NAMES = \[([^\]]*)\]", STATIC_JS.read_text()).group(1)
        self.assertEqual(list(ITALIC_NAMES), re.findall(r'"([^"]+)"', names))
