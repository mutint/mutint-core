/* Stacked horizontal count bars: how many mutations each row carries, and of which kinds.
 *
 * `window.mutintCountBars.draw(bars, payload, options)` returns an <svg>. Core's Counts page
 * draws one row per sample or per population with it, and mutint-recurrent's Count plots one
 * row per gene. So the categories, their colors and the drawing are one thing in both places.
 *
 * `bars` is `[{label, italic, n, segments: {category: {all, inactivating}}}]`, top-down in the
 * order given. A bar may also carry `color`, the color of its label (a sample's population or
 * treatment, as the mutation matrix colors its columns), and `groupStart`, which draws a light
 * rule above its row to separate it from the group before. `payload` is `mutint_common.glyphs.count_categories_payload()`: its
 * `bar_categories` (stacking order, wide group first) and `bar_groups` decide the colors, the
 * bar heights and the legend. Every kind of mutation but a base substitution makes the thick
 * bar, from the left. Base substitutions continue it as a thinner bar centred on the row, as
 * the LTEE count figure draws them (there upright, here on their side).
 *
 * Options:
 *   axis         `count` (the default) is one scale of raw counts for every row; `percent`
 *                stretches every row to 100% of its own N.
 *   hatch        overlays diagonal lines on the part of each segment predicted to inactivate:
 *                white on a dark fill, black on a light one, so they read on every color.
 *   hatchWords   what the hatching means, in the tooltips and a file's legend.
 *   legend       draws the legend in, under the axis. A downloaded file wants it; on a page
 *                the legend is HTML boxes above the drawing.
 *   plotWidth    the width of the plot itself, in pixels (520).
 *   fontFamily   named on the root, so the node on the page is also the file a reader saves.
 *
 * An element with `data-count-bar="<id of a json_script>"` is drawn by this file on its own,
 * as wide as it is: that is `count_bar.html`, one bar in percent. Its `data-legend` names the
 * legend, which becomes the tooltip, one entry at a time: the segment under the pointer, or
 * the one the arrow keys have reached.
 *
 * `serialize(svg)` is that file's bytes, and `download(text, name, type)` saves them.
 */
(function () {
    "use strict";

    var NS = "http://www.w3.org/2000/svg";
    var FONT = 13, SMALL = 12;
    var ROW = 28, WIDE_H = 18, NARROW_H = 10;
    var DEFAULT_PLOT_W = 520;
    var STROKE = "#222", GRID = "#e3e3e3";
    var SWATCH = 14;
    var FONT_FAMILY = "Helvetica, Arial, sans-serif";
    // Arial first in a file: Illustrator substitutes for Helvetica and draws the result badly.
    var FILE_FONT_FAMILY = "Arial, Helvetica, sans-serif";
    var XML_DECLARATION = '<?xml version="1.0" encoding="UTF-8"?>\n';
    var DEFAULT_HATCH_WORDS = "Predicted to inactivate a gene";

    var measurer = document.createElement("canvas").getContext("2d");
    function textWidth(text, size, style) {
        measurer.font = (style ? style + " " : "") + (size || FONT) + "px " + FONT_FAMILY;
        return measurer.measureText(text).width;
    }

    function el(name, attrs, text) {
        var node = document.createElementNS(NS, name);
        Object.keys(attrs || {}).forEach(function (key) { node.setAttribute(key, attrs[key]); });
        if (text !== undefined) { node.textContent = text; }
        return node;
    }

    function fmt(value) { return String(Math.round(value * 100) / 100); }

    /* Whether a fill is light enough that white hatching would vanish on it. */
    function isLight(hex) {
        var h = hex.replace("#", "");
        var r = parseInt(h.substr(0, 2), 16), g = parseInt(h.substr(2, 2), 16), b = parseInt(h.substr(4, 2), 16);
        return (0.299 * r + 0.587 * g + 0.114 * b) > 140;
    }

    /* Tick values for a count axis: about five steps of 1, 2 or 5 times a power of ten,
       ending at or above the largest count. */
    function countTicks(max) {
        max = Math.max(1, max);
        var raw = max / 5, power = Math.pow(10, Math.floor(Math.log(raw) / Math.LN10));
        var step = [1, 2, 5, 10].map(function (m) { return m * power; })
            .filter(function (s) { return s >= raw; })[0];
        step = Math.max(1, step);
        var top = Math.ceil(max / step) * step, ticks = [];
        for (var v = 0; v <= top + step / 2; v += step) { ticks.push(v); }
        return ticks;
    }

    function hatchPatterns(defs) {
        [["mcb-hatch-light", "#fff"], ["mcb-hatch-dark", "#000"]].forEach(function (pair) {
            var p = el("pattern", { id: pair[0], patternUnits: "userSpaceOnUse", width: 6, height: 6,
                                    patternTransform: "rotate(45)" });
            p.appendChild(el("line", { x1: 0, y1: 0, x2: 0, y2: 6, stroke: pair[1], "stroke-width": 2 }));
            defs.appendChild(p);
        });
    }
    function hatchFor(color) { return "url(#" + (isLight(color) ? "mcb-hatch-dark" : "mcb-hatch-light") + ")"; }

    function draw(bars, payload, options) {
        options = options || {};
        var PLOT_W = options.plotWidth || DEFAULT_PLOT_W;
        var percent = options.axis === "percent";
        var hatchWords = options.hatchWords || DEFAULT_HATCH_WORDS;
        var categories = payload.bar_categories || [];

        var maxN = bars.reduce(function (most, bar) { return Math.max(most, bar.n); }, 0);
        var ticks = percent ? [0, 25, 50, 75, 100] : countTicks(maxN);
        var top = ticks[ticks.length - 1];
        var tickLabels = ticks.map(function (t) { return percent ? t + "%" : String(t); });

        var labelW = bars.reduce(function (most, bar) {
            return Math.max(most, textWidth(bar.label, FONT, bar.italic ? "italic" : ""));
        }, 0);
        var nW = bars.reduce(function (most, bar) { return Math.max(most, textWidth(String(bar.n))); },
                             textWidth("N", FONT + 1, "italic"));
        var plotX = Math.ceil(12 + labelW + 10);
        var plotY = 26;                              // under the italic N heading
        var plotH = Math.max(1, bars.length) * ROW;
        var nX = plotX + PLOT_W + 12;                // the N column, left-aligned
        var axisY = plotY + plotH;
        var axisBottom = axisY + 6 + 18 + 22;        // ticks, their labels, the axis words

        // The legend: the narrow group first, each group in the reverse of stacking order, only
        // the categories some row has. Drawn in only for a file, each group a column, side by
        // side under the axis.
        var present = {};
        bars.forEach(function (bar) {
            Object.keys(bar.segments).forEach(function (k) { if (bar.segments[k].all) { present[k] = true; } });
        });
        var columns = !options.legend ? [] : (payload.bar_groups || []).map(function (group) {
            var entries = categories.filter(function (c) { return c.group === group.key && present[c.key]; }).reverse();
            return entries.length ? [{ heading: group.words }].concat(entries.map(function (c) { return { category: c }; })) : null;
        }).filter(Boolean);
        if (options.legend && options.hatch) { columns.push([{ hatchKey: true }]); }
        var LINE = 22;
        var placed = [], cx = 12, tallest = 0, below = axisBottom + 12;
        columns.forEach(function (column) {
            placed.push([column, cx, below]);
            var w = column.reduce(function (most, line) {
                if (line.heading) { return Math.max(most, textWidth(line.heading, FONT + 1, "bold")); }
                var words = line.category ? line.category.words : hatchWords;
                return Math.max(most, 16 + SWATCH + 8 + textWidth(words, SMALL));
            }, 0);
            cx += w + 30;
            tallest = Math.max(tallest, column.length * LINE);
        });

        var width = Math.ceil(Math.max(nX + nW + 12, cx));
        var height = Math.ceil(columns.length ? below + tallest + 10 : axisBottom + 6);

        var svg = el("svg", { xmlns: NS, width: width, height: height, viewBox: "0 0 " + width + " " + height,
                              "class": "mutint-count-bars", "font-family": options.fontFamily || FONT_FAMILY });
        var defs = el("defs");
        hatchPatterns(defs);
        svg.appendChild(defs);
        svg.appendChild(el("rect", { width: width, height: height, fill: "#fff" }));

        function x(value) { return plotX + (value / top) * PLOT_W; }

        // Gridlines and the x axis: ticks, their labels and what the axis counts.
        ticks.forEach(function (t, i) {
            var tx = x(t);
            if (i > 0 && i < ticks.length - 1) {
                svg.appendChild(el("line", { x1: fmt(tx), x2: fmt(tx), y1: plotY, y2: axisY, stroke: GRID, "stroke-width": 1 }));
            }
            svg.appendChild(el("line", { x1: fmt(tx), x2: fmt(tx), y1: axisY, y2: axisY + 6, stroke: "#000", "stroke-width": 1.5 }));
            svg.appendChild(el("text", { x: fmt(tx), y: axisY + 6 + 9, "font-size": FONT, "text-anchor": "middle",
                                         dy: "0.35em", fill: "#000" }, tickLabels[i]));
        });
        svg.appendChild(el("text", { x: fmt(plotX + PLOT_W / 2), y: axisY + 6 + 18 + 12, "font-size": FONT + 1,
                                     "text-anchor": "middle", dy: "0.35em", fill: "#000" },
                           percent ? "Mutations (% of N)" : "Mutations"));

        if (bars.length) {
            svg.appendChild(el("text", { x: nX, y: plotY - 10, "font-size": FONT + 1, "font-style": "italic",
                                         dy: "0.35em", fill: "#000" }, "N"));
        }

        bars.forEach(function (bar, i) {
            var cy = plotY + i * ROW + ROW / 2;
            if (bar.groupStart && i > 0) {
                svg.appendChild(el("line", { x1: 12, x2: plotX + PLOT_W, y1: plotY + i * ROW, y2: plotY + i * ROW,
                                             stroke: "#c8ccd0", "stroke-width": 1 }));
            }
            svg.appendChild(el("text", { x: plotX - 10, y: fmt(cy), "font-size": FONT, "text-anchor": "end",
                                         "font-style": bar.italic ? "italic" : "normal", dy: "0.35em",
                                         fill: bar.color || "#000", "font-weight": bar.color ? "bold" : "normal" },
                               bar.label));
            svg.appendChild(el("text", { x: nX, y: fmt(cy), "font-size": FONT, dy: "0.35em", fill: "#000" },
                               String(bar.n)));

            var scale = percent ? (bar.n ? 100 / bar.n : 0) : 1;
            var base = 0;
            categories.forEach(function (c) {
                var seg = bar.segments[c.key];
                if (!seg || !seg.all) { return; }
                var h = c.group === "narrow" ? NARROW_H : WIDE_H;
                var y = cy - h / 2;
                var lo = base, hi = base + seg.all * scale;
                base = hi;
                var share = bar.n ? Math.round(1000 * seg.all / bar.n) / 10 : 0;
                var tip = bar.label + ": " + c.words + ", " + seg.all + " of " + bar.n + " (" + share + "%)"
                    + (seg.inactivating ? "; " + seg.inactivating + " " + hatchWords.charAt(0).toLowerCase()
                       + hatchWords.slice(1) : "");
                var g = el("g", { "data-category": c.key });
                g.appendChild(el("title", {}, tip));
                g.appendChild(el("rect", { x: fmt(x(lo)), y: fmt(y), width: fmt(x(hi) - x(lo)), height: h,
                                           fill: c.color, stroke: "none" }));
                // The inactivating part sits at the start of its segment.
                if (options.hatch && seg.inactivating) {
                    var mid = lo + seg.inactivating * scale;
                    g.appendChild(el("rect", { x: fmt(x(lo)), y: fmt(y), width: fmt(x(mid) - x(lo)), height: h,
                                               fill: hatchFor(c.color), stroke: "none" }));
                    if (seg.inactivating < seg.all) {
                        g.appendChild(el("line", { x1: fmt(x(mid)), x2: fmt(x(mid)), y1: fmt(y), y2: fmt(y + h),
                                                   stroke: STROKE, "stroke-width": 0.75 }));
                    }
                }
                g.appendChild(el("rect", { x: fmt(x(lo)), y: fmt(y), width: fmt(x(hi) - x(lo)), height: h,
                                           fill: "none", stroke: STROKE, "stroke-width": 1 }));
                svg.appendChild(g);
            });
        });

        // The frame, drawn last so its edges sit on top of the bars.
        svg.appendChild(el("rect", { x: plotX, y: plotY, width: PLOT_W, height: plotH,
                                     fill: "none", stroke: "#000", "stroke-width": 1.5 }));

        placed.forEach(function (entry) {
            var legendX = entry[1], ly = entry[2];
            entry[0].forEach(function (line) {
                if (line.heading) {
                    svg.appendChild(el("text", { x: legendX, y: fmt(ly + LINE / 2), "font-size": FONT + 1, "font-weight": "bold",
                                                 dy: "0.35em", fill: "#000" }, line.heading));
                } else {
                    var sx = legendX + 16, sy = ly + (LINE - SWATCH) / 2;
                    if (line.category) {
                        svg.appendChild(el("rect", { x: sx, y: fmt(sy), width: SWATCH, height: SWATCH,
                                                     fill: line.category.color, stroke: STROKE, "stroke-width": 1 }));
                    } else {
                        svg.appendChild(el("rect", { x: sx, y: fmt(sy), width: SWATCH, height: SWATCH, fill: "#fff" }));
                        svg.appendChild(el("rect", { x: sx, y: fmt(sy), width: SWATCH, height: SWATCH,
                                                     fill: "url(#mcb-hatch-dark)", stroke: STROKE, "stroke-width": 1 }));
                    }
                    svg.appendChild(el("text", { x: sx + SWATCH + 8, y: fmt(ly + LINE / 2), "font-size": SMALL,
                                                 dy: "0.35em", fill: "#000" },
                                       line.category ? line.category.words : hatchWords));
                }
                ly += LINE;
            });
        });
        return svg;
    }

    /* The file's bytes: an XML declaration naming UTF-8 ahead of the markup, without which
       Illustrator reads characters such as ≤ as boxes. */
    function serialize(node) {
        return XML_DECLARATION + new XMLSerializer().serializeToString(node);
    }

    function download(text, name, type) {
        var blob = new Blob([text], { type: type });
        var url = URL.createObjectURL(blob);
        var a = document.createElement("a");
        a.href = url;
        a.download = name;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
    }

    window.mutintCountBars = { draw: draw, serialize: serialize, download: download,
                               FILE_FONT_FAMILY: FILE_FONT_FAMILY };

    function mount(node) {
        var data = JSON.parse(document.getElementById(node.getAttribute("data-count-bar")).textContent);
        var drawn = 0;
        function render() {
            var room = node.clientWidth;
            if (!room || room === drawn) { return; }
            drawn = room;
            // What the drawing needs beside the plot: its left margin and the N column.
            var beside = 22 + 24 + Math.max(textWidth(String(data.bars[0].n)), textWidth("N", FONT + 1, "italic"));
            node.textContent = "";
            node.appendChild(draw(data.bars, data, { axis: "percent",
                plotWidth: Math.max(200, Math.min(1000, Math.floor(room - beside - 2))) }));
        }
        render();
        window.addEventListener("resize", render);
        var legend = document.getElementById(node.getAttribute("data-legend") || "");
        if (legend) { tooltip(node, legend); }
    }

    function tooltip(node, legend) {
        var REACH = 4, at = -1;
        legend.classList.add("count-bar-tip");
        node.setAttribute("tabindex", "0");
        function segments() { return Array.prototype.slice.call(node.querySelectorAll("g[data-category]")); }
        function show(index) {
            var list = segments(), segment = list[index];
            at = index;
            if (!segment) { hide(); return; }
            // The browser's own tooltip would come up over this one.
            list.forEach(function (g) { var t = g.querySelector("title"); if (t) { t.remove(); } });
            Array.prototype.forEach.call(legend.querySelectorAll("[data-category]"), function (entry) {
                entry.classList.toggle("count-bar-here",
                    entry.getAttribute("data-category") === segment.getAttribute("data-category"));
            });
            legend.classList.add("count-bar-tip-open");
            // Under the middle of its segment, and never past either edge.
            var box = segment.getBoundingClientRect(), left = node.getBoundingClientRect().left;
            var middle = (box.left + box.right) / 2 - left - legend.offsetWidth / 2;
            legend.style.left = Math.max(0, Math.min(node.clientWidth - legend.offsetWidth, middle)) + "px";
        }
        function hide() {
            at = -1;
            legend.classList.remove("count-bar-tip-open");
            legend.style.left = "";
        }
        /* The segment at the pointer. One too thin to point at is reached from a few pixels
           either side, ahead of the wide one it sits against. */
        function under(event) {
            var found = -1, nearest = Infinity;
            segments().forEach(function (g, i) {
                var box = g.getBoundingClientRect(), x = event.clientX;
                if (event.clientY < box.top - REACH || event.clientY > box.bottom + REACH) { return; }
                var away = Math.abs(x - (box.left + box.right) / 2);
                if (box.width < 2 * REACH && away <= REACH) {
                    if (away < nearest) { nearest = away; found = i; }
                } else if (nearest === Infinity && x >= box.left && x <= box.right) {
                    found = i;
                }
            });
            return found;
        }
        node.addEventListener("mousemove", function (event) { show(under(event)); });
        node.addEventListener("mouseleave", hide);
        node.addEventListener("focus", function () { if (at < 0) { show(0); } });
        node.addEventListener("blur", hide);
        node.addEventListener("keydown", function (event) {
            var step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
            if (event.key === "Escape") { hide(); }
            if (!step) { return; }
            event.preventDefault();
            show(Math.max(0, Math.min(segments().length - 1, at + step)));
        });
    }
    function mountAll() {
        Array.prototype.forEach.call(document.querySelectorAll("[data-count-bar]"), mount);
    }
    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", mountAll);
    } else {
        mountAll();
    }
}());
