"""Which glyph each kind of mutation gets, and that every glyph has a symbol to draw."""

import os
import re

from django.test import SimpleTestCase

from mutint_common import glyphs
from mutint_common.glyphs import BAR_CATEGORIES, bar_category, glyph_for, size_change


class GlyphTestCase(SimpleTestCase):
    def test_base_substitutions_by_functional_class(self):
        self.assertEqual(glyphs.CIRCLE, glyph_for("SNP", "synonymous", "snp_synonymous"))
        self.assertEqual(glyphs.SQUARE, glyph_for("SNP", "nonsynonymous", "snp_nonsynonymous"))
        self.assertEqual(glyphs.TOMBSTONE, glyph_for("SNP", "nonsense", "snp_nonsense"))
        self.assertEqual(glyphs.DIAMOND_DOWN, glyph_for("SNP", "intergenic", "snp_intergenic"))
        self.assertEqual(glyphs.DIAMOND, glyph_for("SNP", "noncoding", "snp_noncoding"))
        self.assertEqual(glyphs.DIAMOND, glyph_for("SNP", "pseudogene", "snp_pseudogene"))

    def test_a_compound_class_takes_the_most_severe(self):
        self.assertEqual(glyphs.TOMBSTONE,
                         glyph_for("SNP", "synonymous|nonsense", "snp_synonymous|nonsense"))

    def test_an_unannotated_snp_is_a_square(self):
        self.assertEqual(glyphs.SQUARE, glyph_for("SNP", "", ""))

    def test_indels_by_size(self):
        self.assertEqual(glyphs.TRIANGLE, glyph_for("DEL", "", "small_indel"))
        self.assertEqual(glyphs.TRAPEZOID, glyph_for("DEL", "", "large_deletion"))
        self.assertEqual(glyphs.TRIANGLE_DOWN, glyph_for("INS", "", "small_indel"))
        self.assertEqual(glyphs.TRAPEZOID_DOWN, glyph_for("INS", "", "large_insertion"))
        self.assertEqual(glyphs.TRIANGLE_DOWN, glyph_for("AMP", "", "small_indel"))
        self.assertEqual(glyphs.TRAPEZOID_DOWN, glyph_for("AMP", "", "large_amplification"))

    def test_the_other_types(self):
        self.assertEqual(glyphs.BOWTIE, glyph_for("MOB", "", "mobile_element_insertion"))
        self.assertEqual(glyphs.PARALLELOGRAM, glyph_for("CON", "", "gene_conversion"))
        self.assertEqual(glyphs.PARALLELOGRAM, glyph_for("INT", "", "integration"))
        self.assertEqual(glyphs.BARBELL, glyph_for("INV", "", "inversion"))

    def test_a_substitution_is_drawn_by_its_net_change(self):
        self.assertEqual(glyphs.PARALLELOGRAM, glyph_for("SUB", "", "small_indel", 0))
        self.assertEqual(glyphs.TRIANGLE_DOWN, glyph_for("SUB", "", "small_indel", 3))
        self.assertEqual(glyphs.TRIANGLE, glyph_for("SUB", "", "small_indel", -3))
        self.assertEqual(glyphs.TRAPEZOID_DOWN, glyph_for("SUB", "", "large_substitution", 80))
        self.assertEqual(glyphs.TRAPEZOID, glyph_for("SUB", "", "large_substitution", -80))

    def test_every_glyph_has_a_symbol_in_the_sprite(self):
        path = os.path.join(os.path.dirname(os.path.dirname(__file__)),
                            "templates", "glyphs", "sprite.html")
        with open(path, encoding="utf-8") as handle:
            symbols = set(re.findall(r'<symbol id="glyph-([a-z-]+)"', handle.read()))
        self.assertEqual({name for name, _ in glyphs.GLYPHS}, symbols)

    def test_size_change_reads_the_record(self):
        self.assertEqual(2, size_change({"new_seq": "ACG", "size": 1}))
        self.assertEqual(-3, size_change({"size": 3}))
        self.assertEqual(0, size_change({}))
        self.assertEqual(0, size_change(None))
        self.assertEqual(0, size_change({"size": "lots"}))


class BarCategoryTestCase(SimpleTestCase):
    def test_the_categories_are_ten_distinct_colors_wide_group_first(self):
        colors = [color.upper() for _, _, _, color in BAR_CATEGORIES]
        self.assertEqual(len(colors), len(set(colors)))
        groups = [group for _, _, group, _ in BAR_CATEGORIES]
        self.assertEqual(sorted(groups, key=lambda g: g != glyphs.WIDE), groups)

    def test_the_legend_lists_the_narrow_group_first_top_down(self):
        # Under the legend's heading a base substitution's name is short; alone, it says what it is.
        names = {c["key"]: c["name"] for c in glyphs.count_categories_payload()["bar_categories"]}
        self.assertEqual("Nonsense base substitution", names["nonsense"])
        self.assertEqual("Deletion (> 50 bp)", names["large_deletion"])
        legend = glyphs.count_legend()
        self.assertEqual(["Base substitutions", "Other mutations"], [b["title"] for b in legend])
        self.assertEqual("Intergenic", legend[0]["entries"][0]["words"])
        self.assertEqual("Mobile element insertion", legend[1]["entries"][-1]["words"])

    def test_every_glyph_has_a_category_of_its_own(self):
        # A glyph core adds later must be given a category here, not fall through.
        from mutint_common.glyphs import _GLYPH_CATEGORIES
        keys = {key for key, _, _, _ in BAR_CATEGORIES}
        for glyph, _ in glyphs.GLYPHS:
            self.assertIn(glyph, _GLYPH_CATEGORIES)
            self.assertIn(bar_category(glyph), keys)

    def test_a_like_for_like_substitution_is_a_multibase_substitution_not_a_base_substitution(self):
        self.assertEqual("indel", bar_category(glyphs.PARALLELOGRAM, "SUB"))
        self.assertEqual("structural", bar_category(glyphs.PARALLELOGRAM, "CON"))
        self.assertEqual("nonsynonymous", bar_category(glyphs.SQUARE, "SNP"))

    def test_a_substitution_that_changes_the_length_counts_as_the_indel_it_amounts_to(self):
        self.assertEqual("indel", bar_category(glyphs.TRIANGLE, "SUB"))
        self.assertEqual("indel", bar_category(glyphs.TRIANGLE_DOWN, "SUB"))
        self.assertEqual("large_deletion", bar_category(glyphs.TRAPEZOID, "SUB"))
        self.assertEqual("large_insertion", bar_category(glyphs.TRAPEZOID_DOWN, "SUB"))
        self.assertEqual("large_insertion", bar_category(glyphs.TRAPEZOID_DOWN, "AMP"))
        self.assertEqual("structural", bar_category(glyphs.BARBELL, "INV"))
