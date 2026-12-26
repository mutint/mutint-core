/* The Callers column of a server-rendered table (breseq_table/_callers_cell.html): a click opens
 * the Ignore and Keep menu of caller_marks.js, and a change reloads the page, because it may
 * change which row shows, its frequency, or whether it is there at all. The table carries
 * `data-callers`, `data-review-url` and `data-experiment-id`.
 */
document.addEventListener("click", function (event) {
    "use strict";
    var button = event.target.closest("button.caller-cell");
    var table = button && button.closest("table[data-review-url]");
    if (!table) { return; }
    // The Delete tab selects a row by a click, and this is not one.
    event.stopPropagation();
    window.mutintCallerMarks.menu(button, {
        words: JSON.parse(button.getAttribute("data-words")),
        callers: JSON.parse(table.getAttribute("data-callers")),
        url: table.getAttribute("data-review-url"),
        experimentId: table.getAttribute("data-experiment-id"),
        sampleId: parseInt(button.getAttribute("data-sample-id"), 10),
        mutationId: parseInt(button.getAttribute("data-mutation-id"), 10),
        onDone: function () { window.location.reload(); }
    });
});
