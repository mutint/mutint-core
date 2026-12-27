"""The Overview's picture of an experiment: a circle per sample, in one of two views.

**Tubes** is an area per population with overlapping circles in it, `sample_tubes.py`. **Tiles**
is a row per population. Both come from one grouping of the samples and one read of their
mutations, and the page holds both, so switching asks the server nothing.

A Tiles circle's **area** follows the square root of the sample's mutation count, so its diameter
follows the fourth root: a mutator with thousands of mutations stays beside samples with ten
without shrinking them to specks.

Either view has two scales. **Across populations** compares every sample in the experiment.
**Within populations** sizes each population's circles against its own largest.

Rows are grouped by treatment, and circles colored by it, when any sample carries one; a
population whose samples differ in treatment has a row in each group. Otherwise the color is
the population's. Both take the palette Compare and Counts use, in the same order.

The designated ancestor has no circle and its mutations are subtracted, as in the numbers above
the picture. No reader's filter applies.
"""

from collections import defaultdict
from itertools import groupby

from mutint_experiment.ancestor import exclude_ancestry
from mutint_experiment.coordinates import format_time_point
from mutint_sample.flags import tags_of
from mutint_sample.merged_calls import counting_calls
from mutint_sample.models import MutationCall
from mutint_sample.mutation_matrix import PALETTE_SIZE, palette_indexes
from mutint_sample.util import get_ordered_sample_queryset
from mutint_stats.sample_tubes import largest_scale, lay_out, shade, side_for, tube

#: Diameters in pixels. A sample with mutations is never smaller than the least, and one with
#: none is drawn hollow at that size.
LARGEST, SMALLEST = 26, 6

#: The width of a circle's cell, as css/overview.css sets it.
CELL = 28


def diameter(mutations, most):
    if mutations <= 0:
        return SMALLEST
    return max(SMALLEST, round(LARGEST * (mutations / most) ** 0.25, 1))


def _time_label(sample):
    """The time point as text, and nothing for a sample without one: 0 is a time point."""
    time_point = format_time_point(sample.time_point)
    return "" if time_point is None else str(time_point)


def _name_width(names):
    """Room for the longest population name, up to a limit past which it is cut short."""
    return min(160, 8 * max((len(str(name)) for name in names), default=0) + 12)


def _row_width(row):
    """About how wide a row's circles draw, so that short rows can sit side by side."""
    return sum(max(CELL * len(time["samples"]), 7 * len(time["label"]) + 6) + 4
                      for time in row["times"])


def _mutations(sample_ids, experiment_id):
    """`{sample id: its mutation ids}`, without the designated ancestor's.

    A set per sample, so several callers' calls of one mutation are one without asking which
    leads, and the counts are those of `mutint_stats.util.mutation_counts`."""
    mutations = defaultdict(set)
    calls = exclude_ancestry(counting_calls(MutationCall.objects.filter(sample_id__in=sample_ids)),
                             experiment_id)
    for sample_id, mutation_id in (calls.values_list("sample_id", "mutation_id")
                                   .iterator(chunk_size=5000)):
        mutations[sample_id].add(mutation_id)
    return mutations


def _draw_tubes(rows, mutations_of, side, ranks):
    """Give each row its `tube`: its circles for the Tubes view, at both scales, the largest
    first so that none hides a smaller."""
    laid_out = []
    for row in rows:
        mutations = [mutations_of.get(c["id"], ()) for c in row["circles"]]
        laid_out.append((row, mutations, lay_out(mutations)))
    shared = min((largest_scale(mutations, circles, side) for _, mutations, circles in laid_out),
                 default=None)
    for row, mutations, circles in laid_out:
        drawn = []
        for circle, within, across in zip(row["circles"], tube(mutations, circles, side),
                                          tube(mutations, circles, side, shared)):
            rank = ranks.get(circle["time_value"])
            drawn.append({"id": circle["id"], "within": within, "across": across,
                          "grey": None if rank is None or not circle["mutations"] else shade(rank, len(ranks))})
        row["tube"] = sorted(drawn, key=lambda c: -c["within"][2])


def sample_circles(experiment):
    samples = list(get_ordered_sample_queryset(experiment.id).select_related("population"))
    mutations_of = _mutations([sample.id for sample in samples], experiment.id)
    counts = {sample_id: len(ids) for sample_id, ids in mutations_of.items()}
    most = max(counts.values(), default=0)
    treatments = sorted({sample.treatment for sample in samples if sample.treatment})
    treatment_palette = {name: i % PALETTE_SIZE for i, name in enumerate(treatments)}
    palettes = palette_indexes([sample.population_id for sample in samples])

    grouped = {name: {} for name in treatments + [""]}
    for sample, palette in zip(samples, palettes):
        if treatments:
            palette = treatment_palette.get(sample.treatment, "none")
        mutations = counts.get(sample.id, 0)
        rows = grouped[sample.treatment or ""]
        rows.setdefault(sample.population_id, []).append({
            "id": sample.id, "label": sample.label, "population": sample.population_name,
            "time_value": sample.time_point, "time_point": _time_label(sample),
            "treatment": sample.treatment, "mutations": mutations, "palette": palette,
            "size": diameter(mutations, most), "tags": [tag.column_heading for tag in tags_of(sample)],
        })

    ranks = {time_point: i for i, time_point in enumerate(
        sorted({sample.time_point for sample in samples if sample.time_point is not None}))}
    side = side_for(sum(len(populations) for populations in grouped.values()))
    groups = []
    for name, populations in grouped.items():
        rows = []
        for circles in populations.values():
            circles.sort(key=lambda c: (c["time_value"] is None, c["time_value"] or 0))
            row_most = max(c["mutations"] for c in circles)
            for circle in circles:
                circle["size_within"] = diameter(circle["mutations"], row_most)
            rows.append({"population": circles[0]["population"], "palette": circles[0]["palette"],
                         "circles": circles, "times": [
                {"label": label, "samples": list(members)}
                for label, members in groupby(circles, key=lambda c: c["time_point"])]})
        if rows:
            groups.append({"treatment": name, "palette": treatment_palette.get(name, "none"),
                           "rows": rows})
    rows = [row for group in groups for row in group["rows"]]
    _draw_tubes(rows, mutations_of, side, ranks)
    name_width = _name_width(row["population"] for row in rows)
    return {
        "groups": groups, "has_treatments": bool(treatments), "most": most,
        "side": side, "several_rows": len(rows) > 1, "several_times": len(ranks) > 1,
        "name_width": name_width,
        "row_width": name_width + 8 + max((_row_width(row) for row in rows), default=0),
    }
