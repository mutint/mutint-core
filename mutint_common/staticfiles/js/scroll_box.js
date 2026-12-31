/* A table that scrolls in a box of its own under a header that stays put.

   Every such box -- the list tables, the Samples table, the mutation matrix, and any box a
   plugin marks `mutint-scroll-box` -- is sized here, by one rule: it ends where its content
   column ends, so what is under it (the column's padding, a deployment's footer) keeps a
   constant distance from the bottom of the window, and it is never shorter than MINIMUM,
   past which the page scrolls instead.

   It also tells the stylesheet how tall the box's header is (`--mutint-head-height`), which
   is where the vertical scrollbar starts: see `.mutint-scroll-box` in common.css.

   `window.mutintScrollBoxes.size()` sizes them again, for a page that has just shown a box
   that was hidden. Otherwise nothing has to call it: it runs when the window or the page's
   content changes size and when a DataTable draws. */
(function () {
    "use strict";

    var SELECTOR = ".mutint-scroll-box, .mutint-scroll-table, .sb-scroll, .mutation-matrix-scroll";
    var MINIMUM = 240;

    function sizeBox(box) {
        if (!box.getClientRects().length) { return; }  // hidden: sized when it is shown
        var root = document.documentElement;
        var column = box.closest("#mutint-content") || document.body;
        var rect = box.getBoundingClientRect();
        // Measured on the content column, never on the document: `scrollHeight` is never
        // less than the window, so after the window grew the space below the box would
        // read as something to leave room for, and the box could shrink and never grow back.
        var below = Math.max(0, column.getBoundingClientRect().bottom - rect.bottom);
        var height = Math.max(MINIMUM, Math.floor(root.clientHeight - (rect.top + window.pageYOffset) - below));
        if (box.style.maxHeight !== height + "px") { box.style.maxHeight = height + "px"; }
        var head = box.querySelector("thead");
        var headHeight = (head ? Math.ceil(head.getBoundingClientRect().height) : 0) + "px";
        if (box.style.getPropertyValue("--mutint-head-height") !== headHeight) {
            box.style.setProperty("--mutint-head-height", headHeight);
        }
    }

    function size() {
        Array.prototype.forEach.call(document.querySelectorAll(SELECTOR), sizeBox);
    }

    window.mutintScrollBoxes = { size: size };

    document.addEventListener("DOMContentLoaded", function () {
        size();
        if (window.ResizeObserver) {
            // Whatever moves a box's top or changes what is under it -- a logo that loaded
            // late, a line that wrapped, an error that appeared -- changes the body's size.
            new ResizeObserver(size).observe(document.body);
        }
        if (window.jQuery) { window.jQuery(document).on("init.dt draw.dt", size); }
    });
    window.addEventListener("load", size);
    window.addEventListener("resize", size);
})();
