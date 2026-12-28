/* The Search page: the filters panel, sorting, and the rows that open. */
(function () {
    "use strict";
    var form = document.getElementById("search-form");
    var more = document.getElementById("search-more"), filters = document.getElementById("search-filters");
    more.addEventListener("click", function () {
        filters.hidden = !filters.hidden;
        more.setAttribute("aria-expanded", String(!filters.hidden));
    });
    // Only what was filled in goes in the address, so it can be read and passed on.
    form.addEventListener("submit", function () {
        var empty = Array.prototype.filter.call(form.elements, function (field) { return field.name && !field.value.trim(); });
        empty.forEach(function (field) { field.disabled = true; });
        // Back from the results has to find them working.
        window.setTimeout(function () { empty.forEach(function (field) { field.disabled = false; }); }, 0);
    });

    var table = document.querySelector("table.search-results");
    if (!table) { return; }
    var rows = $(table).DataTable({
        dom: "ft", paging: false, order: [], autoWidth: false,
        columnDefs: [{ targets: 0, orderable: false, searchable: false }],
        language: { search: "Find in these results:" }
    });

    function detail(row, show) {
        var inside = row.querySelector("template");
        if (inside) { show(inside.innerHTML); return; }
        show("Loading&hellip;");
        fetch(row.getAttribute("data-detail")).then(function (answer) {
            if (!answer.ok) { throw new Error("HTTP " + answer.status); }
            return answer.text();
        }).then(show).catch(function () { show("These mutations could not be loaded. Close the row and try again."); });
    }
    $(table).on("click", ".search-open button", function () {
        var tr = this.closest("tr"), row = rows.row(tr);
        var opening = this.getAttribute("aria-expanded") !== "true", button = this;
        this.textContent = opening ? "\u2212" : "+";
        this.setAttribute("aria-expanded", String(opening));
        if (!opening) { row.child.hide(); return; }
        detail(tr, function (html) {
            // Closed again while it loaded.
            if (button.getAttribute("aria-expanded") === "true") { row.child(html).show(); }
        });
    });
})();
