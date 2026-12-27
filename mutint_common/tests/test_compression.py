"""What is compressed on its way out, and what must never be."""

import gzip
import os
import tempfile

from django.http import HttpResponse, JsonResponse
from django.test import RequestFactory, SimpleTestCase, TestCase

from mutint_common.compression import CompressPagesMiddleware
from mutint_common.fileserve import serve_file

ROWS = "<tr><td>SNP</td></tr>" * 500


class CompressionTestCase(SimpleTestCase):
    def through(self, response, accept="gzip, deflate"):
        request = RequestFactory().get("/", HTTP_ACCEPT_ENCODING=accept)
        return CompressPagesMiddleware(lambda _request: response)(request)

    def test_a_page_and_json_are_compressed(self):
        page = self.through(HttpResponse(ROWS))
        self.assertEqual("gzip", page["Content-Encoding"])
        self.assertEqual(ROWS, gzip.decompress(page.content).decode())
        self.assertEqual("gzip", self.through(JsonResponse({"rows": ROWS}))["Content-Encoding"])

    def test_a_client_that_did_not_ask_gets_it_plain(self):
        page = self.through(HttpResponse(ROWS), accept="identity")
        self.assertNotIn("Content-Encoding", page)
        self.assertIn("Accept-Encoding", page["Vary"])

    def test_archives_and_errors_are_left_alone(self):
        for response in (HttpResponse(ROWS, content_type="application/zip"),
                         HttpResponse(ROWS, content_type="application/octet-stream"),
                         HttpResponse(ROWS, status=206)):
            self.assertNotIn("Content-Encoding", self.through(response))

    def test_a_stored_file_is_served_as_it_is(self):
        """A genome browser asks for byte ranges of these, whole or in part."""
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "reads.txt")
            with open(path, "w") as handle:
                handle.write(ROWS)
            for headers in ({}, {"HTTP_RANGE": "bytes=0-999"}):
                request = RequestFactory().get("/", HTTP_ACCEPT_ENCODING="gzip", **headers)
                served = CompressPagesMiddleware(
                    lambda r: serve_file(r, path, "reads.txt"))(request)
                self.assertNotIn("Content-Encoding", served)
                self.assertEqual(ROWS.encode()[:1000 if headers else None],
                                 b"".join(served.streaming_content))


class InstalledTestCase(TestCase):
    def test_a_page_comes_back_compressed(self):
        page = self.client.get("/about", follow=True, headers={"accept-encoding": "gzip"})
        self.assertEqual("gzip", page["Content-Encoding"])
