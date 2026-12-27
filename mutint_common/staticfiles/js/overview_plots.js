/* The Overview's two pictures of what is in the installation, from one list of experiments.
 *
 * `#overview-data` is mutint_dashboard/composition.py's list. Each entry has `taxa`, its
 * phylum, genus, species and strain, null where unknown.
 *
 * - **The ring** draws those four ranks from the centre out. A wedge is as wide as its
 *   experiments' mutations, samples or number. Choosing one lists its experiments beside it;
 *   the centre goes back to all of them.
 * - **The map** is a treemap: a box per project, in it a block per experiment, sized by
 *   mutations and linking to the experiment. One with no mutations has no block; the list
 *   beside the ring still names it.
 *
 * In the ring color is the genus. The seven genera with the most experiments get one each, in
 * that order, and the rest share grey; the outer ranks are tints of their genus. In the map
 * every experiment has its own: an installation is often all one genus, and each block carries
 * its name, so there the color only has to tell a block from its neighbors.
 */
(function () {
    "use strict";

    var NS = "http://www.w3.org/2000/svg";
    var COLORS = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2"];
    var GREY = "#9a9a9a", PHYLUM = "#d4d4d4", INK = "#191919";
    var NONE = "Not specified";
    var FONT = "Helvetica, Arial, sans-serif";
    var measurer = document.createElement("canvas").getContext("2d");

    function el(name, attrs, text) {
        var node = document.createElementNS(NS, name);
        Object.keys(attrs || {}).forEach(function (k) { node.setAttribute(k, attrs[k]); });
        if (text !== undefined) { node.textContent = text; }
        return node;
    }
    function html(name, text, parent) {
        var node = document.createElement(name);
        if (text !== undefined) { node.textContent = text; }
        if (parent) { parent.appendChild(node); }
        return node;
    }
    /* `[text, italic]` pairs into a node, HTML or SVG. */
    function write(node, parts) {
        var svg = node.namespaceURI === NS;
        node.textContent = "";
        parts.forEach(function (part) {
            var piece = svg ? el("tspan", {}, part[0]) : html(part[1] ? "i" : "span", part[0]);
            if (svg && part[1]) { piece.setAttribute("font-style", "italic"); }
            node.appendChild(piece);
        });
        return node;
    }
    function width(text, size) {
        measurer.font = size + "px " + FONT;
        return measurer.measureText(text).width;
    }
    function rgb(hex) { return [1, 3, 5].map(function (i) { return parseInt(hex.substr(i, 2), 16); }); }
    function tint(hex, share) {
        return "#" + rgb(hex).map(function (c) {
            return ("0" + Math.round(c * share + 255 * (1 - share)).toString(16)).slice(-2);
        }).join("");
    }
    function inkOn(hex) {
        var linear = rgb(hex).map(function (c) {
            c /= 255;
            return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
        });
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2] > 0.3 ? INK : "#fff";
    }
    function count(n, word) { return n.toLocaleString() + " " + word.replace(/s$/, "") + (n === 1 ? "" : "s"); }

    function start() {
        var root = document.getElementById("overview-plots");
        if (!root) { return; }
        var experiments = JSON.parse(document.getElementById("overview-data").textContent);
        var size = "mutations", chosen = "";
        /* A project's or an experiment's name, with the organisms on this page in italics: the
           browser's half of mutint_import.organism.italicize_names. */
        var known = {};
        experiments.forEach(function (e) {
            var genus = e.taxa[1], species = (e.taxa[2] || "").split(" ");
            if (!/^[A-Z][a-z]+$/.test(genus || "") || /phage|virus/i.test(e.taxa[2] || "")) { return; }
            known[genus] = true;
            if (species[0] === genus && species.length === 2 && /^[a-z][a-z-]+$/.test(species[1])) {
                known[species.join(" ")] = known[genus.charAt(0) + "\\.\\s?" + species[1]] = true;
            }
        });
        var names = Object.keys(known).sort(function (a, b) { return b.length - a.length; });
        var mention = names.length ? new RegExp("(^|[^\\w-])(" + names.join("|") + ")(?![\\w-])", "g") : null;
        function named(text) {
            var parts = [], from = 0;
            if (mention) {
                text.replace(mention, function (all, before, name, at) {
                    parts.push([text.slice(from, at + before.length), false], [name, true]);
                    from = at + all.length;
                });
            }
            return parts.concat([[text.slice(from), false]]).filter(function (part) { return part[0]; });
        }
        /* A taxon's own name, by its place in the ring: a genus and a species are italic. */
        function taxon(name, depth) {
            if (depth === 1 && /^[A-Z][a-z]+$/.test(name) && name !== NONE) { return [[name, true]]; }
            return depth ? window.mutintOrganismParts(name) : [[name, false]];
        }
        function part(role) { return root.querySelector("[data-role='" + role + "']"); }
        function value(e) { return size === "experiments" ? 1 : e[size]; }
        function genus(e) { return e.taxa[1] || e.taxa[2] || e.taxa[0] || NONE; }

        // --- color -------------------------------------------------------------------
        var tally = {};
        experiments.forEach(function (e) { tally[genus(e)] = (tally[genus(e)] || 0) + 1; });
        var genera = Object.keys(tally).filter(function (g) { return g !== NONE; }).sort(function (a, b) {
            return tally[b] - tally[a] || (a < b ? -1 : 1);
        });
        function colorOf(name) {
            var i = genera.indexOf(name);
            return i >= 0 && i < COLORS.length ? COLORS[i] : GREY;
        }
        function legend() {
            var node = part("legend");
            function entry(color, words, italic) {
                var span = html("span", undefined, node);
                html("i", undefined, span).style.background = color;
                html(italic ? "em" : "span", words, span).style.margin = 0;
            }
            genera.slice(0, COLORS.length).forEach(function (g) { entry(COLORS[genera.indexOf(g)], g, true); });
            var grey = [];
            if (genera.length > COLORS.length) { grey.push("Other genera"); }
            if (tally[NONE]) { grey.push(grey.length ? "not specified" : NONE); }
            if (grey.length) { entry(GREY, grey.join(" or ")); }
        }

        // --- the ring ----------------------------------------------------------------
        /* The tree of named taxa. A rank nobody knows is skipped over, leaving its place in
           the ring empty, so a species always sits in the species ring. */
        function tree() {
            var top = { key: "", children: {}, experiments: experiments };
            experiments.forEach(function (e) {
                var at = top;
                var steps = e.taxa.map(function (name, depth) { return { name: name, depth: depth }; })
                    .filter(function (s) { return s.name; });
                if (!steps.length) { steps = [{ name: NONE, depth: 0 }]; }
                steps.forEach(function (s) {
                    var key = at.key + "/" + s.depth + ":" + s.name;
                    if (!at.children[key]) {
                        at.children[key] = { key: key, name: s.name, depth: s.depth, genus: genus(e),
                                             children: {}, experiments: [] };
                    }
                    at = at.children[key];
                    at.experiments.push(e);
                });
            });
            return top;
        }
        function sum(node) { return node.experiments.reduce(function (n, e) { return n + value(e); }, 0); }

        var R0 = 52, RING = 42, C = 230;
        function point(radius, angle) {
            return (C + radius * Math.sin(angle)).toFixed(2) + " " + (C - radius * Math.cos(angle)).toFixed(2);
        }
        function wedge(r1, r2, a1, a2) {
            // One arc command cannot close a whole circle.
            a2 = Math.min(a2, a1 + 2 * Math.PI - 0.0005);
            var large = a2 - a1 > Math.PI ? 1 : 0;
            return "M" + point(r2, a1) + "A" + r2 + " " + r2 + " 0 " + large + " 1 " + point(r2, a2) +
                   "L" + point(r1, a2) + "A" + r1 + " " + r1 + " 0 " + large + " 0 " + point(r1, a1) + "Z";
        }
        function pressable(node, words, act) {
            node.setAttribute("tabindex", "0");
            node.setAttribute("role", "button");
            node.setAttribute("aria-label", words);
            node.addEventListener("click", act);
            node.addEventListener("keydown", function (event) {
                if (event.key === "Enter" || event.key === " ") { event.preventDefault(); act(); }
            });
        }
        function ring() {
            var node = part("ring"), top = tree(), total = sum(top);
            node.textContent = "";
            var svg = el("svg", { viewBox: "0 0 460 460", "font-family": FONT, role: "group",
                                  "aria-label": "Organisms by " + size });
            var picked = top;
            function choose(key) {
                chosen = key;
                ring();
                var again = part("ring").querySelector("[data-key='" + CSS.escape(key) + "']");
                if (again) { again.focus(); }
            }
            function place(parent, from) {
                Object.keys(parent.children).map(function (k) { return parent.children[k]; })
                    .sort(function (a, b) {
                        return (a.name === NONE) - (b.name === NONE) || sum(b) - sum(a) || (a.name < b.name ? -1 : 1);
                    })
                    .forEach(function (child) {
                        var n = sum(child), to = from + 2 * Math.PI * n / total;
                        if (child.key === chosen) { picked = child; }
                        if (n) {
                            var base = colorOf(child.genus);
                            var fill = child.name === NONE ? tint(GREY, 0.6)
                                : [PHYLUM, base, tint(base, 0.7), tint(base, 0.45)][child.depth];
                            var r1 = R0 + child.depth * RING, r2 = r1 + RING;
                            var words = child.name + ": " + count(n, size) + " (" + (100 * n / total).toFixed(1) + "%)";
                            var path = el("path", { d: wedge(r1, r2, from, to), fill: fill, "data-key": child.key,
                                "class": "overview-wedge" + (child.key === chosen ? " overview-wedge-chosen" : "") });
                            path.appendChild(el("title", {}, words));
                            pressable(path, words, function () { choose(child.key === chosen ? "" : child.key); });
                            svg.appendChild(path);
                            label(svg, child, from, to, (r1 + r2) / 2, inkOn(fill));
                        }
                        place(child, from);
                        from = to;
                    });
            }
            if (total) { place(top, 0); }
            var centre = el("circle", { cx: C, cy: C, r: R0 - 3, fill: "#fff", "class": "overview-wedge", "data-key": "" });
            pressable(centre, "Show every organism", function () { choose(""); });
            svg.appendChild(centre);
            svg.appendChild(el("text", { x: C, y: C - 2, "text-anchor": "middle", "font-size": 20, "font-weight": "bold",
                                         fill: INK, "pointer-events": "none" }, sum(picked).toLocaleString()));
            svg.appendChild(el("text", { x: C, y: C + 15, "text-anchor": "middle", "font-size": 12, fill: "#666",
                                         "pointer-events": "none" }, size));
            node.appendChild(svg);
            list(picked);
        }
        /* A name along the middle of its wedge, where it fits; the tooltip has it anyway. On
           the lower half the baseline runs the other way, so no name is upside down. */
        function label(svg, child, from, to, radius, ink) {
            var text = child.name, words = text.split(" ");
            // A species or strain sits outside its genus, which has said the first word.
            if (child.depth === 2 && words.length > 1) { text = words[0].charAt(0) + ". " + words.slice(1).join(" "); }
            if (child.depth === 3 && words.length > 2) { text = words.slice(2).join(" "); }
            var room = Math.min(to - from, 2 * Math.PI - 0.1) * radius - 12;
            if (width(text, 12) > room) { return; }
            var middle = (from + to) / 2, under = Math.cos(middle) < 0;
            var half = width(text, 12) / 2 / radius + 0.05, r = under ? radius + 4 : radius - 4;
            var a = under ? middle + half : middle - half, b = under ? middle - half : middle + half;
            var id = "ring-label-" + svg.childNodes.length;
            svg.appendChild(el("path", { id: id, fill: "none",
                d: "M" + point(r, a) + "A" + r + " " + r + " 0 " + (half > Math.PI / 2 ? 1 : 0) + " " + (under ? 0 : 1) + " " + point(r, b) }));
            var node = el("text", { "font-size": 12, fill: ink, "text-anchor": "middle", "pointer-events": "none" });
            // The species' label is shortened to "E. coli", and the strain's to what follows it.
            var italic = child.depth === 3 ? [[text, false]] : taxon(child.name, child.depth);
            if (text !== child.name && child.depth === 2) { italic = [[text, italic[0][1]]]; }
            node.appendChild(write(el("textPath", { href: "#" + id, startOffset: "50%" }), italic));
            svg.appendChild(node);
        }
        function list(node) {
            var box = part("list");
            box.textContent = "";
            write(html("h4", "", box), node.name ? taxon(node.name, node.depth) : [["All organisms", false]]);
            // The roles say what the stylesheet's grid layout takes away from a table.
            function cell(tag, role, text, parent) {
                var made = html(tag, text, parent);
                made.setAttribute("role", role);
                return made;
            }
            var table = cell("table", "table", undefined, box);
            table.className = "table table-condensed";
            var head = cell("tr", "row", undefined, cell("thead", "rowgroup", undefined, table));
            ["Experiment", "Organism", "Mutations", "Samples"].forEach(function (w) { cell("th", "columnheader", w, head); });
            var body = cell("tbody", "rowgroup", undefined, table);
            node.experiments.slice().sort(function (a, b) { return value(b) - value(a); }).forEach(function (e) {
                var row = cell("tr", "row", undefined, body);
                var link = write(html("a", "", cell("td", "cell", undefined, row)), named(e.name));
                link.href = e.url;
                link.className = "mutint-experiment-name";
                link.title = e.project;
                write(cell("td", "cell", "", row), e.organism ? window.mutintOrganismParts(e.organism) : [[NONE, false]]);
                cell("td", "cell", e.mutations.toLocaleString(), row);
                cell("td", "cell", e.samples.toLocaleString(), row);
            });
        }

        // --- the map -----------------------------------------------------------------
        /* Squarified treemap (Bruls, Huizing and van Wijk): fill the shorter side a row at a
           time, closing a row when one more item would make its blocks less square. */
        function squarify(items, x, y, w, h) {
            var out = [], total = items.reduce(function (n, i) { return n + i.value; }, 0);
            var scale = w * h / total, rest = items.slice().sort(function (a, b) { return b.value - a.value; });
            function worst(row, side) {
                var area = row.reduce(function (n, i) { return n + i.value * scale; }, 0);
                return Math.max.apply(null, row.map(function (i) {
                    var a = i.value * scale;
                    return Math.max(side * side * a / (area * area), area * area / (side * side * a));
                }));
            }
            while (rest.length) {
                var side = Math.min(w, h), row = [rest.shift()];
                while (rest.length && worst(row.concat(rest[0]), side) <= worst(row, side)) { row.push(rest.shift()); }
                var area = row.reduce(function (n, i) { return n + i.value * scale; }, 0), thick = area / side, along = 0;
                row.forEach(function (i) {
                    var length = i.value * scale / thick;
                    out.push(w >= h ? { item: i, x: x, y: y + along, w: thick, h: length }
                                    : { item: i, x: x + along, y: y, w: length, h: thick });
                    along += length;
                });
                if (w >= h) { x += thick; w -= thick; } else { y += thick; h -= thick; }
            }
            return out;
        }
        /* By age, so an experiment keeps its color as others are added: seven hues, then the
           same seven lighter, then lighter again. */
        var blockColors = {};
        experiments.map(function (e) { return e.id; }).sort(function (a, b) { return a - b; })
            .forEach(function (id, i) {
                blockColors[id] = tint(COLORS[i % COLORS.length], [1, 0.65, 0.4][Math.floor(i / COLORS.length) % 3]);
            });
        function clip(text, size, room) {
            if (width(text, size) <= room) { return text; }
            while (text && width(text + "…", size) > room) { text = text.slice(0, -1); }
            return text.length > 2 ? text + "…" : "";
        }
        var drawn = 0;
        function map() {
            var node = part("map"), W = Math.min(1200, node.clientWidth);
            if (!W || W === drawn) { return; }
            drawn = W;
            node.textContent = "";
            var projects = {}, order = [];
            experiments.filter(function (e) { return e.mutations; }).forEach(function (e) {
                var key = String(e.project_id);
                if (!projects[key]) { order.push(projects[key] = { name: e.project, value: 0, items: [] }); }
                projects[key].value += e.mutations;
                projects[key].items.push({ value: e.mutations, experiment: e });
            });
            if (!order.length) { return; }
            var H = Math.round(Math.max(300, Math.min(520, W * 0.5)));
            var svg = el("svg", { width: W, height: H, viewBox: "0 0 " + W + " " + H, "font-family": FONT,
                                  role: "group", "aria-label": "Experiments by mutations, grouped by project" });
            squarify(order, 0, 0, W, H).forEach(function (box) {
                var x = box.x + 3, y = box.y + 3, w = box.w - 6, h = box.h - 6;
                if (w < 2 || h < 2) { x = box.x; y = box.y; w = box.w; h = box.h; }
                var name = h > 44 ? clip(box.item.name, 13, w - 4) : "";
                if (name) {
                    var heading = el("text", { x: x + 1, y: y + 13, "font-size": 13, "font-weight": "bold",
                                               "class": "overview-map-project" });
                    write(heading, named(name));
                    heading.appendChild(el("title", {}, box.item.name));
                    // Every experiment sits in a project; only a stray one has nowhere to link.
                    var project = box.item.items[0].experiment.project_id;
                    var above = project ? svg.appendChild(el("a", { href: "/project/" + project + "/" })) : svg;
                    above.appendChild(heading);
                    y += 19;
                    h -= 19;
                }
                squarify(box.item.items, x, y, w, h).forEach(function (b) {
                    var e = b.item.experiment, fill = blockColors[e.id], ink = inkOn(fill);
                    var bw = Math.max(1, b.w - 2), bh = Math.max(1, b.h - 2);
                    var link = el("a", { href: e.url, "class": "overview-block" });
                    link.setAttribute("aria-label", e.name + ", " + count(e.mutations, "mutations"));
                    link.appendChild(el("title", {}, e.name + "\nProject: " + e.project + "\n" + (e.organism || NONE) +
                        "\n" + count(e.mutations, "mutations") + ", " + count(e.samples, "samples")));
                    link.appendChild(el("rect", { x: b.x.toFixed(1), y: b.y.toFixed(1), width: bw.toFixed(1),
                                                  height: bh.toFixed(1), rx: 3, fill: fill }));
                    var words = bh > 20 ? clip(e.name, 12, bw - 12) : "";
                    if (words) {
                        link.appendChild(write(el("text", { x: b.x + 6, y: b.y + 16, "font-size": 12, fill: ink }), named(words)));
                        var total = [count(e.mutations, "mutations"), e.mutations.toLocaleString()]
                            .filter(function (t) { return width(t, 12) <= bw - 12; })[0];
                        if (bh > 36 && total) {
                            link.appendChild(el("text", { x: b.x + 6, y: b.y + 31, "font-size": 12, fill: ink },
                                                total));
                        }
                    }
                    svg.appendChild(link);
                });
            });
            node.appendChild(svg);
        }
        var buttons = root.querySelectorAll("[data-size]");
        Array.prototype.forEach.call(buttons, function (button) {
            button.addEventListener("click", function () {
                size = button.getAttribute("data-size");
                Array.prototype.forEach.call(buttons, function (b) {
                    b.classList.toggle("active", b === button);
                    b.setAttribute("aria-pressed", String(b === button));
                });
                ring();
            });
        });
        ring();
        legend();
        map();
        window.addEventListener("resize", map);
    }

    if (document.readyState === "loading") { document.addEventListener("DOMContentLoaded", start); } else { start(); }
}());
