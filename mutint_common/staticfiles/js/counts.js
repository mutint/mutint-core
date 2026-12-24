/* The Counts page's controls: which lumping to draw, whether to hatch, and the two exports.
 *
 * The page carries both lumpings whole (`#counts-data`, from mutint_stats/counts.py), so
 * switching costs no request; js/count_bars.js draws the chosen one with raw counts.
 *
 * Names are colored as the mutation matrix colors its sample columns -- by population (the
 * palette index of the population in order of first appearance), by treatment, or not -- and
 * that choice is Compare's own key, `mutation_matrix.color.<experiment>`, so it follows the
 * reader between the two pages. Rows come in the Overview's order (population, then time
 * point) or, where samples carry treatments, by treatment first; a light rule separates the
 * groups the order makes (populations only where some population has several samples). `counts.lump`, `counts.order` and `counts.hatch` are this page's.
 */
(function () {
    "use strict";

    // The mutation matrix's eight sample colors (breseq_table.css, .sample-palette-N), and its
    // grey for a sample with no treatment.
    var PALETTE = ["#337ab7", "#b35c00", "#2a8a3e", "#8e44ad", "#c0392b", "#0e8a8a", "#a0762b", "#5d6d7e"];
    var NO_TREATMENT = "#9aa1a8";

    function csvCell(value) {
        var text = String(value === null || value === undefined ? "" : value);
        return /[",\n]/.test(text) ? '"' + text.replace(/"/g, '""') + '"' : text;
    }

    function start() {
        var root = document.getElementById("counts-page");
        if (!root || !window.mutintCountBars) { return; }
        var data = window.mutintPreferences.embedded("counts-data");
        var prefs = window.mutintPreferences({
            authenticated: root.getAttribute("data-authenticated") === "1",
            url: root.getAttribute("data-preferences-url"),
            embedded: window.mutintPreferences.embedded("counts-prefs")
        });
        var fileStem = root.getAttribute("data-file-stem") || "counts";
        var plot = root.querySelector("[data-role='counts-plot']");
        var empty = root.querySelector("[data-role='counts-empty']");
        var hatchBox = root.querySelector("[data-role='counts-hatch']");
        var hatchLegend = root.querySelector("[data-legend='hatch']");

        var colorSelect = root.querySelector("[data-role='counts-color']");
        var orderSelect = root.querySelector("[data-role='counts-order']");
        var colorKey = "mutation_matrix.color." + root.getAttribute("data-experiment-id");

        var lump = prefs.get("counts.lump", "sample") === "population" ? "population" : "sample";
        hatchBox.checked = prefs.get("counts.hatch", false) === true;
        function choose(select, stored, fallback) {
            var ok = Array.prototype.some.call(select.options, function (o) { return o.value === stored; });
            select.value = ok ? stored : fallback;
        }
        choose(colorSelect, prefs.get(colorKey, "population"), "population");
        if (orderSelect) { choose(orderSelect, prefs.get("counts.order", "population"), "population"); }

        function colorOf(bar) {
            if (colorSelect.value === "population") { return PALETTE[bar.palette % PALETTE.length]; }
            if (colorSelect.value === "treatment") {
                return bar.treatment_palette === null || bar.treatment_palette === undefined
                    ? NO_TREATMENT : PALETTE[bar.treatment_palette % PALETTE.length];
            }
            return null;
        }
        /* The rows in the chosen order, each with its label color and whether it starts a
           group: a population (by sample, in population order), or a treatment. The server's
           order is the Overview's, so ordering by treatment is a stable sort on it, samples
           without a treatment last. */
        function bars() {
            var source = lump === "population" ? data.by_population : data.by_sample;
            var byTreatment = orderSelect && orderSelect.value === "treatment";
            var rows = source.map(function (bar, i) { return { bar: bar, i: i }; });
            if (byTreatment) {
                rows.sort(function (a, b) {
                    var ta = a.bar.treatment, tb = b.bar.treatment;
                    if (ta !== tb) {
                        if (!ta) { return 1; }
                        if (!tb) { return -1; }
                        return ta < tb ? -1 : 1;
                    }
                    return a.i - b.i;
                });
            }
            // Population rules only where some population has several samples: with one sample
            // each, a rule under every row separates nothing.
            var seen = {}, repeated = false;
            data.by_sample.forEach(function (bar) {
                if (seen[bar.population]) { repeated = true; }
                seen[bar.population] = true;
            });
            var previous = null;
            return rows.map(function (row) {
                var bar = row.bar;
                var group = byTreatment ? bar.treatment
                    : (lump === "sample" && repeated ? bar.population : null);
                var out = { label: bar.label, n: bar.n, segments: bar.segments, color: colorOf(bar),
                            population: bar.population, time_point: bar.time_point, treatment: bar.treatment,
                            groupStart: group !== null && previous !== null && group !== previous };
                previous = group;
                return out;
            });
        }
        function svg(fontFamily, withLegend) {
            return window.mutintCountBars.draw(bars(), data, {
                axis: "count", hatch: hatchBox.checked, fontFamily: fontFamily, legend: !!withLegend });
        }
        function draw() {
            Array.prototype.forEach.call(root.querySelectorAll("[data-lump]"), function (button) {
                button.classList.toggle("active", button.getAttribute("data-lump") === lump);
            });
            hatchLegend.hidden = !hatchBox.checked;
            plot.textContent = "";
            if (bars().length) { plot.appendChild(svg()); }
            empty.hidden = bars().length > 0;
        }

        Array.prototype.forEach.call(root.querySelectorAll("[data-lump]"), function (button) {
            button.addEventListener("click", function () {
                lump = button.getAttribute("data-lump");
                prefs.set("counts.lump", lump);
                draw();
            });
        });
        hatchBox.addEventListener("change", function () {
            prefs.set("counts.hatch", hatchBox.checked);
            draw();
        });
        colorSelect.addEventListener("change", function () {
            prefs.set(colorKey, colorSelect.value);
            draw();
        });
        if (orderSelect) {
            orderSelect.addEventListener("change", function () {
                prefs.set("counts.order", orderSelect.value);
                draw();
            });
        }

        /* A row per bar in the order shown -- by sample its population, time point and
           treatment, by population its treatment -- its N, then each category's count and how
           many of those are predicted to inactivate a gene, in legend order. */
        function exportCsv() {
            var categories = data.bar_categories.slice().reverse();
            var bySample = lump === "sample";
            var header = bySample ? ["Sample", "Population", "Time point", "Treatment", "N"]
                                  : ["Population", "Treatment", "N"];
            categories.forEach(function (c) { header.push(c.words, c.words + " (inactivating)"); });
            var lines = [header.map(csvCell).join(",")];
            bars().forEach(function (bar) {
                var row = bySample ? [bar.label, bar.population, bar.time_point, bar.treatment, bar.n]
                                   : [bar.label, bar.treatment, bar.n];
                categories.forEach(function (c) {
                    var seg = bar.segments[c.key] || { all: 0, inactivating: 0 };
                    row.push(seg.all, seg.inactivating);
                });
                lines.push(row.map(csvCell).join(","));
            });
            window.mutintCountBars.download("\ufeff" + lines.join("\n") + "\n",
                                            "counts_" + lump + "_" + fileStem + ".csv", "text/csv;charset=utf-8");
        }
        function exportSvg() {
            var node = svg(window.mutintCountBars.FILE_FONT_FAMILY, true);
            window.mutintCountBars.download(window.mutintCountBars.serialize(node),
                                            "counts_" + lump + "_" + fileStem + ".svg", "image/svg+xml");
        }
        Array.prototype.forEach.call(root.querySelectorAll("[data-counts-export]"), function (button) {
            button.addEventListener("click", function () {
                if (button.getAttribute("data-counts-export") === "csv") { exportCsv(); } else { exportSvg(); }
            });
        });

        draw();
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", start);
    } else {
        start();
    }
}());
