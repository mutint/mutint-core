/* A PNG of an SVG a page already exports: `window.mutintSvgToPng(svgText, filename)`.
 *
 * Every figure that offers SVG offers PNG beside it, and the PNG is drawn from the very text
 * the SVG download writes, so the two files cannot disagree. The browser rasterises it: the
 * text becomes an <img>, the <img> is drawn onto a canvas over white, and the canvas is saved.
 *
 * The size rule is mutint-phylogeny's. The longer side is aimed at TARGET_PX, because most of
 * these figures are a few hundred pixels across at actual size -- too small to put in a slide
 * -- and a figure already past it is left at actual size rather than shrunk, since shrinking
 * smears text into grey. One thing is added: a canvas past MAX_SIDE on a side or MAX_AREA in
 * all is scaled down until it fits, because Safari refuses a canvas over about 16.7 million
 * pixels and a whole mutation matrix can be larger. The SVG stays the file for print.
 *
 * White, because a PNG keeps transparency and these figures draw black and grey on nothing.
 * Fonts are whatever the system has, an <img> loading none: the SVG exports name Arial first,
 * which every system has or substitutes.
 */
(function () {
    "use strict";

    var TARGET_PX = 1400;
    var MAX_SIDE = 16000;
    var MAX_AREA = 16000000;

    /* The drawing's size in user units, from `width`/`height` or else the viewBox. */
    function svgSize(text) {
        var doc = new DOMParser().parseFromString(text.replace(/^<\?xml[^>]*>\s*/, ""),
                                                  "image/svg+xml");
        var root = doc.documentElement;
        if (!root || root.nodeName.toLowerCase() !== "svg") { return null; }
        var width = parseFloat(root.getAttribute("width"));
        var height = parseFloat(root.getAttribute("height"));
        if (!(width > 0 && height > 0)) {
            var box = (root.getAttribute("viewBox") || "").split(/[\s,]+/).map(Number);
            if (box.length === 4) { width = box[2]; height = box[3]; }
        }
        return width > 0 && height > 0 ? { width: width, height: height } : null;
    }

    /* The scale for a drawing of this size: up to the target, never down, then down only as
       far as the canvas limits demand. */
    function pngScale(width, height) {
        var scale = Math.max(1, TARGET_PX / Math.max(width, height));
        scale = Math.min(scale, MAX_SIDE / width, MAX_SIDE / height,
                         Math.sqrt(MAX_AREA / (width * height)));
        return scale;
    }

    function save(blob, filename) {
        var link = document.createElement("a");
        link.href = URL.createObjectURL(blob);
        link.download = filename;
        document.body.appendChild(link);
        link.click();
        link.remove();
        setTimeout(function () { URL.revokeObjectURL(link.href); }, 0);
    }

    function svgToPng(text, filename) {
        var size = svgSize(text);
        if (!size) { return Promise.reject(new Error("The drawing has no size.")); }
        var scale = pngScale(size.width, size.height);
        var width = Math.max(1, Math.round(size.width * scale));
        var height = Math.max(1, Math.round(size.height * scale));
        return new Promise(function (resolve, reject) {
            var image = new Image();
            var url = URL.createObjectURL(new Blob([text], { type: "image/svg+xml;charset=utf-8" }));
            image.onload = function () {
                var canvas = document.createElement("canvas");
                canvas.width = width;
                canvas.height = height;
                var context = canvas.getContext("2d");
                context.fillStyle = "#ffffff";
                context.fillRect(0, 0, width, height);
                context.drawImage(image, 0, 0, width, height);
                URL.revokeObjectURL(url);
                canvas.toBlob(function (blob) {
                    if (!blob) { reject(new Error("The browser could not make the PNG.")); return; }
                    save(blob, filename);
                    resolve({ width: width, height: height });
                }, "image/png");
            };
            image.onerror = function () {
                URL.revokeObjectURL(url);
                reject(new Error("The browser could not draw the SVG."));
            };
            image.src = url;
        });
    }

    window.mutintSvgToPng = svgToPng;
    window.mutintSvgToPng.size = svgSize;
    window.mutintSvgToPng.scale = pngScale;
}());
