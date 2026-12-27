/* The Counts page's controls: which lumping to draw, whether to hatch, and the two exports.
 *
 * The page carries both lumpings whole (`#counts-data`, from mutint_stats/counts.py), so
 * switching costs no request; js/count_bars.js draws the chosen one with raw counts.
 *
 * Names are colored as the mutation matrix colors its sample columns -- by population (the
 * palette index of the population in order of first appearance), by treatment, or not -- and
 * that choice is Compare's own key, `mutation_matrix.color.<experiment>`, so it follows the
 * reader between the two pages. Rows come population, then timepoint (the Overview's order),
 * or timepoint, then population; where samples carry treatments, either can be led by the
 * treatment. A light rule separates the groups the order leads with, where some group has
 * several rows. `counts.lump`, `counts.order` and `counts.hatch` are this page's.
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

    /* Two bars no key separates. Samples of one population at one timepoint go by name,
       digits by value: the server pads names to a width, which puts "2-1" before "1-1-b". */
    function compareTied(a, b) {
        if (a.bar.sample !== undefined && a.bar.population === b.bar.population
                && a.bar.time_point === b.bar.time_point) {
            var c = String(a.bar.sample).localeCompare(String(b.bar.sample), "en", { numeric: true });
            if (c) { return c; }
        }
        return a.i - b.i;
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
        choose(orderSelect, prefs.get("counts.order", "population"), "population");

        /* The Order by menu as the template drew it, which is the by-sample menu. Lumped by
           population there are no timepoints to order by, so the menu is rebuilt without them:
           "population" and "treatment, then population", the two timepoint orders folded into
           the ones they would equal. Rebuilt rather than hidden, because Safari ignores
           `hidden` on an <option>. `orderChoice` is the reader's by-sample choice, kept
           across a switch to population and back. */
        var sampleOptions = Array.prototype.map.call(orderSelect.options, function (option) {
            return { value: option.value, text: option.textContent };
        });
        var POPULATION_LABELS = { population: "population", treatment: "treatment, then population" };
        var FOLD = { time: "population", treatment_time: "treatment" };
        var orderChoice = orderSelect.value;
        function effectiveOrder() {
            return lump === "population" ? (FOLD[orderChoice] || orderChoice) : orderChoice;
        }
        function syncOrderMenu() {
            orderSelect.textContent = "";
            sampleOptions.forEach(function (o) {
                var text = lump === "population" ? POPULATION_LABELS[o.value] : o.text;
                if (!text) { return; }
                var option = document.createElement("option");
                option.value = o.value;
                option.textContent = text;
                orderSelect.appendChild(option);
            });
            orderSelect.value = effectiveOrder();
        }

        function colorOf(bar) {
            if (colorSelect.value === "population") { return PALETTE[bar.palette % PALETTE.length]; }
            if (colorSelect.value === "treatment") {
                return bar.treatment_palette === null || bar.treatment_palette === undefined
                    ? NO_TREATMENT : PALETTE[bar.treatment_palette % PALETTE.length];
            }
            return null;
        }
        /* The rows in the chosen order, each with its label color and whether it starts a
           group. The server sends the Overview's order -- population, then timepoint -- so
           every other order is a stable sort on it by the keys it names: a treatment (none
           last), then a timepoint (none last), with the server's order breaking ties, and the
           sample's name last of all. That
           is what makes "timepoint, then population" keep populations in their own order
           within a timepoint. A population's bar has no timepoint, so lumped by population
           the timepoint key ties everywhere and only the treatment orders move anything. */
        var ORDERS = {
            population: { keys: [], group: "population" },
            time: { keys: ["time_point"], group: "time_point" },
            treatment: { keys: ["treatment"], group: "treatment" },
            treatment_time: { keys: ["treatment", "time_point"], group: "treatment" }
        };
        function compareKey(x, y) {
            var xNone = x === null || x === undefined || x === "";
            var yNone = y === null || y === undefined || y === "";
            if (xNone || yNone) { return xNone === yNone ? 0 : (xNone ? 1 : -1); }
            return x < y ? -1 : (x > y ? 1 : 0);
        }
        function bars() {
            var source = lump === "population" ? data.by_population : data.by_sample;
            var order = ORDERS[effectiveOrder()] || ORDERS.population;
            var rows = source.map(function (bar, i) { return { bar: bar, i: i }; });
            rows.sort(function (a, b) {
                for (var k = 0; k < order.keys.length; k++) {
                    var c = compareKey(a.bar[order.keys[k]], b.bar[order.keys[k]]);
                    if (c) { return c; }
                }
                return compareTied(a, b);
            });
            /* Rules between groups only where some group has several rows: with one row
               each -- a population lumped by population, or one sample per population -- a
               rule under every row separates nothing. */
            var counts = {}, repeated = false;
            rows.forEach(function (row) {
                var key = String(row.bar[order.group]);
                if (row.bar[order.group] === null || row.bar[order.group] === undefined) { return; }
                counts[key] = (counts[key] || 0) + 1;
                if (counts[key] > 1) { repeated = true; }
            });
            var previous = null;
            return rows.map(function (row) {
                var bar = row.bar;
                var value = bar[order.group];
                var group = repeated && value !== null && value !== undefined ? String(value) : null;
                var out = { label: bar.label, n: bar.n, segments: bar.segments, color: colorOf(bar),
                            accession: bar.accession, population: bar.population, time_point: bar.time_point, treatment: bar.treatment,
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
            syncOrderMenu();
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
        orderSelect.addEventListener("change", function () {
            orderChoice = orderSelect.value;
            prefs.set("counts.order", orderChoice);
            draw();
        });

        /* A row per bar in the order shown -- by sample its population, time point and
           treatment, by population its treatment -- its N, then each category's count and how
           many of those are predicted to inactivate a gene, in legend order. */
        function exportCsv() {
            var categories = data.bar_categories.slice().reverse();
            var bySample = lump === "sample";
            var header = bySample ? ["Sample", "Population", "Time point", "Treatment", "N"]
                                  : ["Population", "Treatment", "N"];
            categories.forEach(function (c) { header.push(c.name, c.name + " (inactivating)"); });
            var numbered = bars().some(function (bar) { return bar.accession; });
            if (numbered) { header.push("accession"); }
            var lines = [header.map(csvCell).join(",")];
            bars().forEach(function (bar) {
                var row = bySample ? [bar.label, bar.population, bar.time_point, bar.treatment, bar.n]
                                   : [bar.label, bar.treatment, bar.n];
                categories.forEach(function (c) {
                    var seg = bar.segments[c.key] || { all: 0, inactivating: 0 };
                    row.push(seg.all, seg.inactivating);
                });
                if (numbered) { row.push(bar.accession || ""); }
                lines.push(row.map(csvCell).join(","));
            });
            window.mutintCountBars.download("\ufeff" + lines.join("\n") + "\n",
                                            "counts_" + lump + "_" + fileStem + ".csv", "text/csv;charset=utf-8");
        }
        function fileSvg() {
            return window.mutintCountBars.serialize(svg(window.mutintCountBars.FILE_FONT_FAMILY, true));
        }
        function exportSvg() {
            window.mutintCountBars.download(fileSvg(), "counts_" + lump + "_" + fileStem + ".svg",
                                            "image/svg+xml");
        }
        // The SVG file's own text, rasterised (js/svg_png.js), so the two cannot differ.
        function exportPng() {
            window.mutintSvgToPng(fileSvg(), "counts_" + lump + "_" + fileStem + ".png");
        }
        Array.prototype.forEach.call(root.querySelectorAll("[data-counts-export]"), function (button) {
            button.addEventListener("click", function () {
                var kind = button.getAttribute("data-counts-export");
                if (kind === "csv") { exportCsv(); } else if (kind === "png") { exportPng(); } else { exportSvg(); }
            });
        });

        draw();
    }

    // Under node there is no page, only the test of the order.
    if (typeof document === "undefined") {
        module.exports = { compareTied: compareTied };
    } else if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", start);
    } else {
        start();
    }
}());
