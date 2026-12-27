"""Which glyph a mutation is drawn as, and what mutint-recurrent's three shades mean.

The glyph is the mutation's *type*, read from the columns the annotator promotes rather than
from any display string: `mutation_type` (breseq's three letters), `snp_type` (the functional
class of a base substitution) and `mutation_category` (which already applies breseq's 50 bp
large/small cutoff).

Every name here is a `<symbol id="glyph-<name>">` in `templates/glyphs/sprite.html`, which a
page includes once and draws from with `<use href="#glyph-<name>">`; `GLYPHS` is the legend's
order and the test that every glyph has a symbol. The symbols carry no paint of their own, so
the page decides the fill. Two components draw them: mutint-recurrent's table and gene plots,
and mutint-genome's rings. The rule and the sprite were mutint-recurrent's until the second
user appeared; plugins do not import each other, so they live here.

`SHADES` is mutint-recurrent's: its three words say what a mutation does to a gene, which
that plugin decides per gene. They are kept beside the glyphs because the two legends are
drawn together there.
"""


from mutint_sample.functional_change import functional_change_bucket

CIRCLE = "circle"                 # synonymous base substitution
SQUARE = "square"                 # nonsynonymous base substitution
TOMBSTONE = "tombstone"           # nonsense base substitution
DIAMOND_DOWN = "diamond-down"     # intergenic base substitution
DIAMOND = "diamond"               # base substitution in a non-coding gene or a pseudogene
TRIANGLE = "triangle"             # small (<= 50 bp) deletion: narrows upward
TRIANGLE_DOWN = "triangle-down"   # small (<= 50 bp) insertion: widens upward
BOWTIE = "bowtie"                 # mobile element insertion
TRAPEZOID = "trapezoid"           # large (> 50 bp) deletion: narrows upward, as the triangle does
TRAPEZOID_DOWN = "trapezoid-down" # large (> 50 bp) insertion or amplification: widens upward
PARALLELOGRAM = "parallelogram"   # gene conversion, integration, or length-keeping SUB
BARBELL = "barbell"               # inversion: two triangles pointing outward from a bar

#: Every glyph with the words the legend shows beside it, in legend order.
GLYPHS = (
    (CIRCLE, "Synonymous base substitution"),
    (SQUARE, "Nonsynonymous base substitution"),
    (TOMBSTONE, "Nonsense base substitution"),
    (DIAMOND_DOWN, "Intergenic base substitution"),
    (DIAMOND, "Base substitution in an RNA gene or pseudogene"),
    (TRIANGLE, "Small deletion (≤ 50 bp)"),
    (TRIANGLE_DOWN, "Small insertion (≤ 50 bp)"),
    (BOWTIE, "Mobile element insertion"),
    (TRAPEZOID, "Large deletion (> 50 bp)"),
    (TRAPEZOID_DOWN, "Large insertion or amplification (> 50 bp)"),
    (PARALLELOGRAM, "Gene conversion, integration, or multibase substitution"),
    (BARBELL, "Inversion"),
)

#: The three shades, in legend order, with what each says about the gene.
SOLID = "solid"
OUTLINE = "outline"
GRAY = "gray"
SHADES = (
    (SOLID, "Predicted to inactivate the gene"),
    (OUTLINE, "No inactivation predicted"),
    (GRAY, "In the promoter"),
)

_SNP_GLYPHS = {
    "synonymous": CIRCLE,
    "nonsynonymous": SQUARE,
    "nonsense": TOMBSTONE,
    "intergenic": DIAMOND_DOWN,
    "noncoding": DIAMOND,
    "pseudogene": DIAMOND,
}


def glyph_for(mutation_type, snp_type, mutation_category, size_change=0):
    """The glyph for one mutation.

    `size_change` is the net change in length and is read only for a SUB, which breseq
    classifies by its replaced span: a SUB that lengthens the genome is drawn as an
    insertion, one that shortens it as a deletion, and one that replaces like with like -- of
    any span: breseq sizes a SUB by its net change, so `mutation_category` calls every
    length-keeping one small -- takes the parallelogram, lumped with gene conversion and integration: they are rare, and the
    square must never draw one, being a nonsynonymous *base* substitution, which only a SNP
    can be. A SNP with no functional class -- imported before the reference was there -- is
    drawn as a square, there being nothing better to say.

    A deletion's shapes narrow upward at both sizes (triangle, trapezoid) and an
    insertion's widen upward (inverted triangle, inverted trapezoid), so size changes the
    shape's top and never its direction.
    """
    large = mutation_category in ("large_deletion", "large_insertion",
                                  "large_amplification", "large_substitution")
    if mutation_type == "SNP":
        return _SNP_GLYPHS.get(functional_change_bucket(snp_type), SQUARE)
    if mutation_type == "DEL":
        return TRAPEZOID if large else TRIANGLE
    if mutation_type in ("INS", "AMP"):
        return TRAPEZOID_DOWN if large else TRIANGLE_DOWN
    if mutation_type == "SUB":
        if size_change > 0:
            return TRAPEZOID_DOWN if large else TRIANGLE_DOWN
        if size_change < 0:
            return TRAPEZOID if large else TRIANGLE
        return PARALLELOGRAM
    if mutation_type == "MOB":
        return BOWTIE
    if mutation_type in ("CON", "INT"):
        return PARALLELOGRAM
    if mutation_type == "INV":
        return BARBELL
    return SQUARE


def size_change(record):
    """The net change in length a GenomeDiff record makes: its `new_seq` less its `size`.

    `glyph_for` reads it for a SUB alone. `record` is `Mutation.genome_diff`; 0 when the record
    is missing or unreadable, which draws the SUB as the parallelogram.
    """
    try:
        return len(str(record.get("new_seq") or "")) - int(record.get("size") or 0)
    except (TypeError, ValueError, AttributeError):
        return 0


#: The count plots' two bar widths: base substitutions are the narrow bar beside (or on)
#: the wide bar every other kind of mutation makes, as the LTEE count figure draws them.
#: mutint-recurrent's Count plots and core's Counts page both draw with these; they were
#: recurrent's until the Counts page needed them, and plugins do not import each other.
NARROW, WIDE = "narrow", "wide"
BAR_GROUPS = ((NARROW, "Base substitutions"), (WIDE, "Other mutations"))

#: The count plots' categories, `(key, words, group, color)`, in stacking order from the
#: start of the bar -- the wide group first -- and so in reverse legend order. The colors are
#: Okabe-Ito's eight plus grey and white, so the ten stay apart under the common colour-vision
#: deficiencies; the hues follow that figure, with deletion black and small indel grey.
#: White goes to the rarest category, inversions and conversions; every segment's outline is
#: what draws it. The words are read under their group's heading in a legend; anywhere a
#: category stands alone it goes by `category_name`.
BAR_CATEGORIES = (
    ("mob", "Mobile element insertion", WIDE, "#CC79A7"),
    ("indel", "Indel or multibase substitution (≤ 50 bp)", WIDE, "#999999"),
    ("large_deletion", "Deletion (> 50 bp)", WIDE, "#000000"),
    ("large_insertion", "Insertion or amplification (> 50 bp)", WIDE, "#56B4E9"),
    ("structural", "Other structural mutation", WIDE, "#FFFFFF"),
    ("nonsense", "Nonsense", NARROW, "#D55E00"),
    ("nonsynonymous", "Nonsynonymous", NARROW, "#0072B2"),
    ("synonymous", "Synonymous", NARROW, "#009E73"),
    ("noncoding", "RNA gene or pseudogene", NARROW, "#F0E442"),
    ("intergenic", "Intergenic", NARROW, "#E69F00"),
)

_GLYPH_CATEGORIES = {
    TOMBSTONE: "nonsense",
    SQUARE: "nonsynonymous",
    CIRCLE: "synonymous",
    DIAMOND: "noncoding",
    DIAMOND_DOWN: "intergenic",
    TRAPEZOID: "large_deletion",
    TRIANGLE: "indel",
    TRIANGLE_DOWN: "indel",
    BOWTIE: "mob",
    TRAPEZOID_DOWN: "large_insertion",
    PARALLELOGRAM: "structural",
    BARBELL: "structural",
}


def bar_category(glyph, mutation_type=""):
    """The count plots' category for a mutation, read off its glyph.

    The glyph already decides a base substitution's class and an indel's size, so this is a
    table. One exception: a SUB replacing like with like is drawn as the parallelogram, with
    gene conversions, but is a multibase substitution here, in the indel category. breseq
    sizes a SUB by its net change in length, so a length-keeping one is always small; a SUB
    that changes the length has already taken an insertion's or a deletion's glyph."""
    if mutation_type == "SUB" and glyph == PARALLELOGRAM:
        return "indel"
    return _GLYPH_CATEGORIES.get(glyph, "structural")


#: The wide categories' names in the plural, which adding an s to the end would not make.
_PLURALS = {
    "mob": "Mobile element insertions",
    "indel": "Indels or multibase substitutions (≤ 50 bp)",
    "large_deletion": "Deletions (> 50 bp)",
    "large_insertion": "Insertions or amplifications (> 50 bp)",
    "structural": "Other structural mutations",
}


def category_plural(key, name):
    """A category's `category_name` where it labels a number of them."""
    return _PLURALS.get(key) or name + "s"


def category_name(words, group):
    """A category's name where no legend heading says it is a base substitution."""
    return words + " base substitution" if group == NARROW else words


def count_categories_payload():
    """The categories and their two groups as a page's script reads them: `bar_categories`
    in stacking order, each with its `words` for a legend and its `name` for anywhere else;
    `bar_groups` narrow first. Handed to `js/count_bars.js` with the bars,
    so a page's colors and legend cannot drift from this table."""
    return {
        "bar_categories": [{"key": key, "words": words, "name": category_name(words, group),
                            "group": group, "color": color}
                           for key, words, group, color in BAR_CATEGORIES],
        "bar_groups": [{"key": key, "words": words} for key, words in BAR_GROUPS],
    }


def count_legend():
    """The count plots' legend boxes: one per bar group, narrow (base substitutions) first,
    each listing its categories in the reverse of stacking order, as the bar reads."""
    return [{"title": words,
             "entries": [{"words": w, "color": color}
                         for _, w, g, color in reversed(BAR_CATEGORIES) if g == key]}
            for key, words in BAR_GROUPS]
