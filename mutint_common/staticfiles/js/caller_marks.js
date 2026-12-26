/* Where callers disagree: the mark in a table's cell, its tooltip, and the Ignore/Keep menu.
 *
 * What counts as a disagreement is mutint_sample/agreement.py's, and `verdict` is a port of its
 * `compare`: the matrix hides callers without a round trip, so the answer has to be worked out
 * again in the browser. tests/test_agreement.py runs both on the same cases.
 *
 * A *word* is what one caller reported about one mutation in one sample, as `agreement.said`
 * sends it: `[caller, text, frequency, polymorphic, state]`, the leading caller first, where
 * `state` is "" (counts), "k" (counts, and somebody kept it), "i" (ignored) or "x" (a caller
 * the experiment does not count).
 */
(function () {
    "use strict";

    var APART = 0.1;

    function counts(word, hidden) {
        return word[4] !== "i" && word[4] !== "x" && !(hidden || {})[word[0]];
    }

    /* The word to show: the first that counts, as `counted_calls` picks a row. Null for none. */
    function leading(words, hidden) {
        for (var i = 0; i < words.length; i++) { if (counts(words[i], hidden)) { return words[i]; } }
        return null;
    }

    /* `run`: the callers that count and were run on the sample. `able`: those that could have
       reported this mutation. */
    function verdict(run, words, able, hidden) {
        hidden = hidden || {};
        var found = [], ignored = {}, highest = {}, kept = false;
        words.forEach(function (word) {
            if (word[4] === "x" || hidden[word[0]]) { return; }
            if (word[4] === "i") { ignored[word[0]] = true; return; }
            if (word[4] === "k") { kept = true; }
            if (found.indexOf(word[0]) < 0) { found.push(word[0]); }
            if (word[2] !== null) { highest[word[0]] = Math.max(word[2], highest[word[0]] || 0); }
        });
        var values = Object.keys(highest).map(function (key) { return highest[key]; });
        var apart = values.length > 0 &&
            Math.max.apply(null, values) - Math.min.apply(null, values) > APART + 1e-9;
        var missed = run.filter(function (key) {
            return !hidden[key] && able.indexOf(key) >= 0 && found.indexOf(key) < 0 && !ignored[key];
        });
        var settled = kept || found.indexOf("manual") >= 0;
        return { found: found, missed: missed, apart: apart, settled: settled,
                 disagree: found.length > 0 && !settled && (missed.length > 0 || apart) };
    }

    function byKey(callers) {
        var out = {};
        callers.forEach(function (one) { out[one.key] = one; });
        return out;
    }

    function markOf(answer, callers) {
        if (!answer.disagree) { return ""; }
        var known = byKey(callers);
        // In the order the callers lead, which is the order they are listed in.
        var found = callers.filter(function (one) { return answer.found.indexOf(one.key) >= 0; });
        return (answer.missed.length ? found.map(function (one) { return known[one.key].mark; }).join("") : "") +
            (answer.apart ? "\u2260" : "");
    }

    /* What a cell's tooltip says of each caller, one to a line. */
    function lines(run, words, able, hidden, callers) {
        hidden = hidden || {};
        var out = [];
        callers.forEach(function (one) {
            var mine = words.filter(function (word) { return word[0] === one.key; });
            mine.forEach(function (word) {
                out.push(one.label + ": " + (word[1] || "found it") +
                         (word[4] === "i" ? " (ignored)" : word[4] === "x" ? " (not counted)" :
                          hidden[one.key] ? " (hidden)" : word[4] === "k" ? " (kept)" : ""));
            });
            if (mine.length || one.key === "manual" || one.counts === false) { return; }
            if (run.indexOf(one.key) < 0) { out.push(one.label + ": not run"); return; }
            out.push(one.label + ": " + (able.indexOf(one.key) >= 0 ? "did not find it"
                                                                   : "does not report this kind"));
        });
        return out;
    }

    /* What the letters mean, for the callers a table has. */
    function key(callers) {
        return "Letters beside a number are the callers that found a mutation another could have: " +
            callers.filter(function (one) { return one.key !== "manual"; })
                .map(function (one) { return one.mark + " " + one.label; }).join(", ") +
            ". \u2260 is callers whose frequencies differ by more than 10%.";
    }

    var open = null;
    function close() {
        if (!open) { return; }
        open.remove();
        open = null;
        document.removeEventListener("mousedown", outside, true);
        document.removeEventListener("keydown", escape, true);
        window.removeEventListener("scroll", close, true);
    }
    function outside(event) { if (open && !open.contains(event.target)) { close(); } }
    function escape(event) { if (event.key === "Escape") { close(); } }

    /* The menu at `anchor`: each caller's word with Ignore or Stop ignoring, then Keep or Stop
       keeping. `options` is `{words, callers, url, experimentId, sampleId, mutationId, onDone}`,
       and `onDone` is given what every caller now says. */
    function menu(anchor, options) {
        close();
        var known = byKey(options.callers), box = document.createElement("div");
        box.className = "caller-menu";
        box.setAttribute("role", "menu");
        var error = document.createElement("div");
        error.className = "text-danger";
        function act(review, caller) {
            var item = { sample_id: options.sampleId, mutation_id: options.mutationId };
            if (caller) { item.caller = caller; }
            Array.prototype.forEach.call(box.querySelectorAll("button"), function (b) { b.disabled = true; });
            window.mutintPost(options.url, {
                experiment_id: options.experimentId, review: review, items: JSON.stringify([item])
            }).then(function (body) {
                close();
                options.onDone(body.said.length ? body.said[0].callers : []);
            }).catch(function (failure) {
                error.textContent = failure.message;
                Array.prototype.forEach.call(box.querySelectorAll("button"), function (b) { b.disabled = false; });
            });
        }
        function row(text, label, title, run) {
            var div = document.createElement("div");
            var span = document.createElement("span");
            span.textContent = text;
            div.appendChild(span);
            var button = document.createElement("button");
            button.type = "button";
            button.className = "btn btn-default btn-xs";
            button.textContent = label;
            button.title = title;
            button.addEventListener("click", run);
            div.appendChild(button);
            box.appendChild(div);
        }
        var named = {}, kept = false;
        options.words.forEach(function (word) {
            if (word[4] === "k") { kept = true; }
            if (named[word[0]]) { return; }
            named[word[0]] = true;
            var name = known[word[0]] ? known[word[0]].label : word[0];
            var ignored = word[4] === "i";
            row(name + " " + (word[1] || "found it"), ignored ? "Stop ignoring" : "Ignore",
                ignored ? "Count this call again"
                        : "Count this mutation in this sample as if " + name + " had not reported it",
                function () { act(ignored ? "" : "ignored", word[0]); });
        });
        row(kept ? "Kept as it is" : "Right as it is", kept ? "Stop keeping" : "Keep",
            kept ? "Mark the disagreement again" : "Accept this mutation in this sample and clear the mark",
            function () { act(kept ? "" : "kept"); });
        box.appendChild(error);
        document.body.appendChild(box);
        var r = anchor.getBoundingClientRect();
        box.style.left = Math.max(4, Math.min(r.left, window.innerWidth - box.offsetWidth - 8)) + "px";
        box.style.top = (r.bottom + box.offsetHeight + 8 > window.innerHeight && r.top > box.offsetHeight + 4
            ? r.top - box.offsetHeight - 2 : r.bottom + 2) + "px";
        open = box;
        document.addEventListener("mousedown", outside, true);
        document.addEventListener("keydown", escape, true);
        window.addEventListener("scroll", close, true);
        var first = box.querySelector("button");
        if (first) { first.focus({ preventScroll: true }); }
    }

    var api = { verdict: verdict, leading: leading, markOf: markOf, lines: lines, key: key,
                counts: counts, menu: menu };
    if (typeof window !== "undefined") { window.mutintCallerMarks = api; }
    if (typeof module !== "undefined" && module.exports) { module.exports = api; }
}());
