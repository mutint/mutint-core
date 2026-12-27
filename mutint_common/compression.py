"""Gzip for the pages and data MutInt writes, and for nothing it serves from a file.

A Compare page is mostly rows of JSON, and compresses to a tenth or less. Django's middleware
does the work, with its padding against BREACH, the attack on a compressed page that carries a
secret. What this narrows is which responses it sees: text, complete, and not streamed.

**A stored file is never compressed.** The genome browser reads a BAM or a BigWig by byte range
(`mutint_common.fileserve`), and a compressed range is not the bytes it asked for. Those are
streamed, as a job's log is, so leaving streams alone leaves them alone.
"""

from django.middleware.gzip import GZipMiddleware

#: Content types worth compressing, beside `text/*`.
COMPRESSIBLE = frozenset((
    "application/json", "application/javascript", "image/svg+xml"))


def compressible(response):
    kind = response.get("Content-Type", "").split(";")[0].strip().lower()
    return (response.status_code == 200 and not response.streaming
            and not response.has_header("Content-Range")
            and (kind.startswith("text/") or kind in COMPRESSIBLE))


class CompressPagesMiddleware(GZipMiddleware):
    def process_response(self, request, response):
        if not compressible(response):
            return response
        return super().process_response(request, response)
