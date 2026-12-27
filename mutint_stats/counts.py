"""The Counts page's derivation: how many mutations each sample, or each population, carries,
and of which kinds.

`experiment_counts(experiment, view_filter)` returns two lists of bars in the shape
`js/count_bars.js` draws, one per lumping, plus the categories the page colors them by:

- **by sample**, every present call in the sample counts once;
- **by population**, the *distinct* mutations across the population's samples, so a mutation
  carried at five time points counts once.

Each bar is `{label, n, segments: {category: {all, inactivating}}}` plus what the page colors
and orders it by: `population`, `treatment`, `time_point`, and the palette indexes the
mutation matrix gives the same sample (`palette`, by population in order of first appearance;
`treatment_palette`, by treatment in sorted order, None for no treatment). The bars come in the
order the Overview lists samples and populations; a population takes its first sample's
treatment. A sample or population that carries nothing
keeps its bar with N = 0, because an empty row is an answer too.

What counts is what the Mutations page shows the reader:

- the experiment's designated ancestor is subtracted, and its sample has no bar
  (`calls_for_samples`, `get_ordered_sample_queryset`);
- the reader's own filter applies: the frequency cutoff in SQL, ignored genes through
  `gene_is_filtered`.

A mutation's category is the count plots' (`mutint_common.glyphs.bar_category`, read off its
glyph). It is **inactivating** when breseq predicts it inactivates any gene
(`genes_inactivated` is non-empty). mutint-recurrent asks the narrower question of one gene,
because its bars are genes.

Computed on each request and stored nowhere: it reads three or four columns per call as
tuples, the pattern the Overview's counts use.
"""

from collections import Counter

from mutint_common.glyphs import (
    bar_category, category_plural, count_categories_payload, count_legend, glyph_for, size_change,
)
from mutint_filter.util import filtered_mutation_call_queryset, gene_is_filtered
from mutint_sample.models import Mutation
from mutint_sample.mutation_matrix import PALETTE_SIZE, palette_indexes
from mutint_sample.util import calls_for_samples, get_ordered_sample_queryset


def _empty_bar(label, sample, palette, treatment_palette, time_point=None):
    return {"label": label, "n": 0, "segments": {},
            "population": str(sample.population_name), "treatment": sample.treatment or "",
            "time_point": time_point, "palette": palette,
            "treatment_palette": treatment_palette.get(sample.treatment)}


def _add(bar, kind):
    category, inactivating = kind
    segment = bar["segments"].setdefault(category, {"all": 0, "inactivating": 0})
    segment["all"] += 1
    if inactivating:
        segment["inactivating"] += 1
    bar["n"] += 1


def mutation_kinds(mutation_ids):
    """`{mutation id: (category, inactivating)}` for these mutations."""
    kinds = {}
    # The GenomeDiff record by its path in `supplemental_data`, which is what the
    # `Mutation.genome_diff` property reads; only `size` and `new_seq` matter here.
    record_path = "supplemental_data__%s__%s" % (Mutation.COMPONENT, Mutation.GENOME_DIFF)
    rows = Mutation.objects.filter(id__in=mutation_ids).values_list(
        "id", "mutation_type", "snp_type", "mutation_category", record_path, "annotation")
    for mutation_id, mutation_type, snp_type, category, record, annotation in rows.iterator(chunk_size=2000):
        glyph = glyph_for(mutation_type, snp_type, category, size_change(record))
        inactivating = bool((annotation or {}).get("genes_inactivated"))
        kinds[mutation_id] = (bar_category(glyph, mutation_type), inactivating)
    return kinds


def experiment_counts(experiment, view_filter=None):
    samples = list(get_ordered_sample_queryset(experiment.id).select_related("population"))
    sample_ids = [sample.id for sample in samples]

    calls, ignored_genes = filtered_mutation_call_queryset(
        calls_for_samples(sample_ids, experiment.id, view_filter).filter(present=True),
        view_filter=view_filter)
    pairs = set()
    for sample_id, mutation_id, gene in calls.values_list(
            "sample_id", "mutation_id", "mutation__gene").iterator(chunk_size=2000):
        if ignored_genes and gene_is_filtered(gene, ignored_genes):
            continue
        pairs.add((sample_id, mutation_id))

    kinds = mutation_kinds({mutation_id for _, mutation_id in pairs})
    by_sample_ids = {}
    for sample_id, mutation_id in pairs:
        by_sample_ids.setdefault(sample_id, set()).add(mutation_id)

    palettes = palette_indexes([sample.population_id for sample in samples])
    # Treatments take the same eight colors in sorted order, as the matrix gives them.
    treatments = sorted({sample.treatment for sample in samples if sample.treatment})
    treatment_palette = {treatment: i % PALETTE_SIZE for i, treatment in enumerate(treatments)}

    by_sample, by_population, population_mutations = [], [], {}
    for sample, palette in zip(samples, palettes):
        bar = _empty_bar(sample.label, sample, palette, treatment_palette, sample.time_point)
        mutations = by_sample_ids.get(sample.id, set())
        for mutation_id in sorted(mutations):
            _add(bar, kinds[mutation_id])
        by_sample.append(bar)
        name = str(sample.population_name)
        if name not in population_mutations:
            population_mutations[name] = set()
            by_population.append(_empty_bar(name, sample, palette, treatment_palette))
        population_mutations[name] |= mutations

    for bar in by_population:
        for mutation_id in sorted(population_mutations[bar["label"]]):
            _add(bar, kinds[mutation_id])

    return {"by_sample": by_sample, "by_population": by_population,
            "has_treatments": bool(treatments), **count_categories_payload()}


# --- one bar for a whole set of mutations ---------------------------------------------------

_RECORD = "supplemental_data__%s__%s" % (Mutation.COMPONENT, Mutation.GENOME_DIFF)


def categorized(mutations):
    """`(experiment id, category)` for each row of a `Mutation` queryset.

    The categories are the Counts page's. Two keys of the GenomeDiff record rather than all of
    it, and no annotation: this runs over every mutation in the installation, and a bar with
    no hatching has no use for either.
    """
    rows = mutations.order_by().values_list(
        "experiment_id", "mutation_type", "snp_type", "mutation_category",
        _RECORD + "__size", _RECORD + "__new_seq")
    for experiment_id, mutation_type, snp_type, category, size, new_seq in rows.iterator(
            chunk_size=2000):
        glyph = glyph_for(mutation_type, snp_type, category,
                          size_change({"size": size, "new_seq": new_seq}))
        yield experiment_id, bar_category(glyph, mutation_type)


def category_counts(calls):
    """`{category: distinct mutations}` behind a queryset of calls."""
    mutations = Mutation.objects.filter(pk__in=calls.order_by().values("mutation_id"))
    return dict(Counter(category for _, category in categorized(mutations)))


def count_bar(counts):
    """What `count_bar.html` draws from `{category: n}`: one bar stretched to 100%.

    The legend carries each category's number and share, so it is also the bar as text, and
    lists only the categories that are there.
    """
    total = sum(counts.values())
    payload = count_categories_payload()
    words = {entry["words"]: entry["key"] for entry in payload["bar_categories"]}
    names = {entry["words"]: entry["name"] for entry in payload["bar_categories"]}
    legend = []
    for box in count_legend():
        entries = [dict(entry, key=words[entry["words"]], name=names[entry["words"]],
                        n=counts[words[entry["words"]]],
                        percent=100.0 * counts[words[entry["words"]]] / total)
                   for entry in box["entries"] if counts.get(words[entry["words"]])]
        if entries:
            legend.append({"title": box["title"], "entries": entries})
    return {"n": total, "legend": legend,
            "data": {"bars": [{"label": "", "n": total,
                               "segments": {key: {"all": n, "inactivating": 0}
                                            for key, n in counts.items()}}],
                     **payload}}


def count_funnel(counts):
    """What `count_funnel.html` draws from `{category: n}`: the total, and a centered bar per
    category, the most common first, as wide as its share of the total. Categories with none
    are left out.
    """
    rows = [dict(entry, n=counts[entry["key"]],
                 name=category_plural(entry["key"], entry["name"]))
            for entry in count_categories_payload()["bar_categories"] if counts.get(entry["key"])]
    rows.sort(key=lambda row: -row["n"])
    total = sum(row["n"] for row in rows)
    return {"n": total, "rows": [dict(row, width=100.0 * row["n"] / total) for row in rows]}
