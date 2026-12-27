/* window.mutintItalicize(text): `text` as HTML, escaped, with each name the UI sets in
 * italics -- breseq -- wrapped in <i>. The browser's half of mutint_common/typography.py, and
 * the same rule: a word, not part of an identifier or a path. Assign the result to innerHTML
 * where a page would otherwise set textContent. Loaded from base.html.
 */
(function () {
    "use strict";
    var NAMES = ["breseq"];
    var PATTERN = new RegExp("(^|[^\\w/.\\-])(" + NAMES.join("|") + ")(?![\\w\\-/]|\\.\\w)", "g");

    function escapeHtml(text) {
        return String(text).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;").replace(/'/g, "&#x27;");
    }

    window.mutintItalicize = function (text) {
        if (text === null || text === undefined) { return ""; }
        return escapeHtml(text).replace(PATTERN, "$1<i>$2</i>");
    };

    /* An organism's name with its genus, species and subspecies in italics and its strain
       upright, by typography.py's ORGANISM_PATTERN. `mutintOrganismParts` is the same as
       `[text, italic]` pairs, for an SVG. */
    var ORGANISM = /^([A-Z][a-z]+ [a-z][a-z-]{2,}|[A-Z][a-z]+(?= sp\.))(?![\w.])(?:( (?:subsp|var|pv)\. )([a-z-]+))?/;
    window.mutintOrganismParts = function (name) {
        name = String(name || "");
        var match = /phage|virus/i.test(name) ? null : ORGANISM.exec(name);
        if (!match) { return [[name, false]]; }
        return [[match[1], true], [match[2] || "", false], [match[3] || "", true],
                [name.slice(match[0].length), false]].filter(function (part) { return part[0]; });
    };
    window.mutintOrganismHtml = function (name) {
        return window.mutintOrganismParts(name).map(function (part) {
            return part[1] ? "<i>" + escapeHtml(part[0]) + "</i>" : escapeHtml(part[0]);
        }).join("");
    };
}());
