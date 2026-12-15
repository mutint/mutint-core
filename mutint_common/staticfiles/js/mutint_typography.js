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
}());
