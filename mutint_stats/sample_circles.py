"""The Overview's picture of an experiment: a circle per sample, a row per population.

A circle's **area** follows the square root of the sample's mutation count, so its diameter
follows the fourth root: a mutator with thousands of mutations stays beside samples with ten
without shrinking them to specks. Sizes are relative to the experiment's own largest.

Rows are grouped by treatment, and circles colored by it, when any sample carries one; a
population whose samples differ in treatment has a row in each group. Otherwise the color is
the population's. Both take the palette Compare and Counts use, in the same order.

The designated ancestor has no circle and its mutations are subtracted, as in the numbers above
the picture. No reader's filter applies.
"""

from itertools import groupby

from mutint_experiment.coordinates import format_time_point
from mutint_sample.flags import tags_of
from mutint_sample.mutation_matrix import PALETTE_SIZE, palette_indexes
from mutint_sample.util import get_ordered_sample_queryset
from mutint_stats.util import mutation_counts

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


def sample_circles(experiment):
    samples = list(get_ordered_sample_queryset(experiment.id).select_related("population"))
    counts = mutation_counts([sample.id for sample in samples], experiment.id)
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

    groups = []
    for name, populations in grouped.items():
        rows = []
        for circles in populations.values():
            circles.sort(key=lambda c: (c["time_value"] is None, c["time_value"] or 0))
            rows.append({"population": circles[0]["population"], "times": [
                {"label": label, "samples": list(members)}
                for label, members in groupby(circles, key=lambda c: c["time_point"])]})
        if rows:
            groups.append({"treatment": name, "palette": treatment_palette.get(name, "none"),
                           "rows": rows})
    rows = [row for group in groups for row in group["rows"]]
    name_width = _name_width(row["population"] for row in rows)
    return {
        "groups": groups, "has_treatments": bool(treatments), "most": most,
        "name_width": name_width,
        "row_width": name_width + 8 + max((_row_width(row) for row in rows), default=0),
    }
