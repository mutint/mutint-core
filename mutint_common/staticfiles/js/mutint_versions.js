// The Versions box of a project's or an experiment's page (versions/_box.html): says whether
// the data has changed since the newest version, and releases one. The page loads sweetalert.
(function () {
    "use strict";
    document.addEventListener("DOMContentLoaded", function () {
        var box = document.getElementById("versions-box");
        if (!box) { return; }
        var project = box.dataset.kind === "project";
        var base = "/" + box.dataset.kind + "/" + box.dataset.pk + "/";
        var state = document.getElementById("versions-state");
        var button = document.getElementById("versions-release");
        var error = document.getElementById("versions-error");
        var listed = "";

        function say(text) { state.textContent = text; state.hidden = !text; }

        fetch(base + "versions/", { credentials: "same-origin" })
            .then(function (response) { return response.ok ? response.json() : null; })
            .then(function (found) {
                if (!found) { return; }
                if (project) {
                    listed = found.changed.join(", ");
                    say(found.changed.length
                        ? "Not in any version yet: " + listed + "."
                        : (found.version ? "Nothing has changed since version " + found.version + "." : ""));
                    if (button && !found.changed.length) { button.disabled = true; }
                } else if (found.changed === true) {
                    say("Changed since version " + found.version + ".");
                } else if (found.changed === false) {
                    say("Nothing has changed since version " + found.version + ".");
                    if (button) { button.disabled = true; }
                }
            });

        if (!button) { return; }
        button.addEventListener("click", function () {
            error.textContent = "";
            swal({
                title: project ? "Release a version of this project?" : "Release a version?",
                text: (project && listed ? "This releases: " + listed + ". " : "") +
                      "A released version is kept for good and cannot be changed. Say what changed:",
                content: { element: "input", attributes: { placeholder: "What changed, and why" } },
                buttons: ["Cancel", "Release"]
            }).then(function (note) {
                if (note === null) { return; }
                var body = new URLSearchParams();
                body.set("note", note || "");
                button.disabled = true;
                fetch(base + "release/", {
                    method: "POST", credentials: "same-origin", body: body,
                    headers: { "X-CSRFToken": window.mutintCsrfHeader() }
                }).then(function (response) {
                    return response.json().then(function (answer) {
                        if (response.ok) { window.location.reload(); return; }
                        button.disabled = false;
                        error.textContent = answer.error || "The version could not be released.";
                    });
                });
            });
        });
    });
}());
