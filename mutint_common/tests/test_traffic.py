"""The traffic log and the content policy's reports: lines in day files."""

import datetime
import json
import os
import shutil
import tempfile

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings

from mutint_common import content_policy, traffic

PASSWORD = "correct horse battery"
OFF = {"login_lockout": False, "two_factor": False, "crawlers": False, "throttle": False,
       "work_limits": False, "page_cache": False, "traffic_log": False,
       "content_policy": False}
LOGGING = dict(OFF, traffic_log=True)
POLICY = dict(OFF, content_policy=True)
UTC = datetime.timezone.utc


class Base(TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        patcher = override_settings(MUTINT_LOG_DIR=self.folder)
        patcher.enable()
        self.addCleanup(patcher.disable)
        self.today = datetime.datetime.now(UTC).date()

    def lines(self, prefix=traffic.PREFIX):
        path = os.path.join(self.folder, "%s%s.log" % (prefix, self.today.isoformat()))
        if not os.path.exists(path):
            return []
        with open(path) as handle:
            return handle.read().splitlines()


@override_settings(MUTINT_GUARDS=LOGGING)
class TrafficLogTestCase(Base):
    def test_a_request_is_a_line(self):
        self.client.get("/project/?a=1", HTTP_USER_AGENT='Probe "Bot" 1.0')
        (line,) = self.lines()
        entry = traffic.parse(line)
        self.assertEqual((entry["address"], entry["status"], entry["cost"], entry["method"],
                          entry["path"], entry["user"], entry["cache"]),
                         ("127.0.0.1", 200, "ordinary", "GET", "/project/?a=1", "-", "-"))
        self.assertEqual(entry["agent"], "Probe  Bot  1.0")
        self.assertEqual(line.split(" ")[1], "127.0.0.1")

    def test_it_says_who_and_what_it_cost(self):
        user = User.objects.create_user("owner", "o@e.com", PASSWORD)
        self.client.force_login(user)
        self.client.get("/counts/")
        entry = traffic.parse(self.lines()[-1])
        self.assertEqual((entry["user"], entry["cost"]), (str(user.pk), "costly"))

    def test_a_path_cannot_break_a_line(self):
        self.client.get("/project/", {"q": 'a b"c\n' + "x" * 400})
        (line,) = self.lines()
        self.assertIsNotNone(traffic.parse(line))
        self.assertLessEqual(len(traffic.parse(line)["path"]), traffic.PATH_LENGTH)

    def test_a_kept_page_says_so(self):
        from django.core.cache import caches

        from mutint_common import changes
        from mutint_common.tests.test_page_cache import settle
        caches[changes.CACHE].clear()
        settle()
        with override_settings(MUTINT_GUARDS=dict(LOGGING, page_cache=True)):
            self.client.get("/project/")
            self.client.get("/project/")
        self.assertEqual([traffic.parse(line)["cache"] for line in self.lines()],
                         ["kept", "hit"])

    @override_settings(MUTINT_GUARDS=OFF)
    def test_off_nothing_is_written(self):
        self.client.get("/project/")
        self.assertEqual(self.lines(), [])


class SummaryTestCase(Base):
    def write(self, when, address, status=200, cost="ordinary", ms=10, agent="Firefox",
              cache="-"):
        path = traffic.path_for(when.date(), self.folder)
        with open(path, "a") as handle:
            handle.write('%s %s %d %s %dms GET /x u=- c=%s "%s"\n' % (
                when.strftime("%Y-%m-%dT%H:%M:%SZ"), address, status, cost, ms, cache, agent))

    def test_the_busiest_come_first_and_refusals_are_counted(self):
        now = datetime.datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
        for _ in range(5):
            self.write(now - datetime.timedelta(minutes=5), "203.0.113.9", cost="costly",
                       ms=1000, agent="BadBot")
        self.write(now - datetime.timedelta(minutes=4), "203.0.113.9", status=429, agent="BadBot")
        self.write(now - datetime.timedelta(minutes=3), "198.51.100.2", cache="hit")
        self.write(now - datetime.timedelta(minutes=2), "198.51.100.2", status=500)
        self.write(now - datetime.timedelta(hours=30), "192.0.2.1")
        found = traffic.summary(hours=24, now=now, folder=self.folder)
        self.assertEqual((found["total"], found["refused"], found["hits"], found["errors"],
                          found["distinct_addresses"]), (8, 1, 1, 1, 2))
        first = found["addresses"][0]
        self.assertEqual((first["name"], first["requests"], first["refused"], first["costly"],
                          first["seconds"], first["agent"]),
                         ("203.0.113.9", 6, 1, 5, 5.0, "BadBot"))
        self.assertEqual(found["agents"][0]["name"], "BadBot")
        self.assertEqual(dict(found["statuses"]), {200: 6, 429: 1, 500: 1})

    def test_it_reads_across_midnight(self):
        now = datetime.datetime(2026, 12, 31, 0, 30, tzinfo=UTC)
        self.write(now - datetime.timedelta(hours=1), "203.0.113.9")
        self.write(now - datetime.timedelta(minutes=1), "203.0.113.9")
        self.assertEqual(traffic.summary(hours=2, now=now, folder=self.folder)["total"], 2)

    def test_a_line_that_is_not_one_is_passed_over(self):
        now = datetime.datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
        with open(traffic.path_for(now.date(), self.folder), "w") as handle:
            handle.write("nonsense\n\n")
        self.write(now, "203.0.113.9")
        self.assertEqual(traffic.summary(now=now, folder=self.folder)["total"], 1)

    def test_no_files_is_nothing(self):
        self.assertEqual(traffic.summary(folder=self.folder)["total"], 0)

    def test_old_files_are_deleted_and_nothing_else(self):
        today = datetime.date(2026, 12, 31)
        names = ["traffic-2026-11-01.log", "traffic-2026-12-30.log", "csp-2026-10-01.log",
                 "traffic-notadate.log", "other.log"]
        for name in names:
            open(os.path.join(self.folder, name), "w").close()
        removed = traffic.prune(days=30, today=today, folder=self.folder,
                                prefixes=(traffic.PREFIX, content_policy.PREFIX))
        self.assertEqual(removed, 2)
        self.assertEqual(sorted(os.listdir(self.folder)),
                         ["other.log", "traffic-2026-12-30.log", "traffic-notadate.log"])

    def test_the_command_prunes_and_summarises(self):
        import io
        out = io.StringIO()
        call_command("traffic", "--prune", stdout=out)
        self.assertIn("Removed 0 old log files", out.getvalue())
        self.write(datetime.datetime.now(UTC), "203.0.113.9", agent="BadBot")
        out = io.StringIO()
        call_command("traffic", stdout=out)
        self.assertIn("1 requests from 1 addresses", out.getvalue())
        self.assertIn("203.0.113.9", out.getvalue())


class TrafficPageTestCase(Base):
    def test_only_a_superuser_sees_it(self):
        self.assertEqual(self.client.get("/security/traffic/").status_code, 403)
        self.client.force_login(User.objects.create_user("reader", "r@e.com", PASSWORD))
        self.assertEqual(self.client.get("/security/traffic/").status_code, 403)

    def test_it_lists_the_busiest_and_the_reports(self):
        self.client.force_login(User.objects.create_superuser("root", "r@e.com", PASSWORD))
        with open(traffic.path_for(self.today, self.folder), "a") as handle:
            handle.write('%s 203.0.113.9 429 costly 3ms GET /x u=- c=- "BadBot"\n'
                         % datetime.datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
        content_policy.record([{"page": "https://x.test/about", "directive": "script-src-elem",
                                "blocked": "inline", "source": "", "line": 3}])
        page = self.client.get("/security/traffic/")
        self.assertContains(page, 'id="traffic-off"')
        self.assertContains(page, "203.0.113.9")
        self.assertContains(page, "BadBot")
        self.assertContains(page, "script-src-elem")
        self.assertContains(page, "/about")
        self.assertContains(self.client.get("/security/traffic/?hours=nonsense"), "203.0.113.9")


@override_settings(MUTINT_GUARDS=POLICY)
class ContentPolicyTestCase(Base):
    REPORT = {"csp-report": {"document-uri": "https://x.test/compare/?ale_experiment_id=4",
                             "effective-directive": "script-src-elem",
                             "blocked-uri": "inline", "line-number": 12,
                             "original-policy": "x" * 500}}

    def post(self, body, **extra):
        return self.client.post("/security/csp-report", data=body,
                                content_type="application/csp-report", **extra)

    def test_a_page_carries_the_policy_report_only(self):
        response = self.client.get("/project/")
        value = response.headers[content_policy.REPORT_ONLY]
        self.assertIn("default-src 'self'", value)
        self.assertIn("report-uri /security/csp-report", value)
        self.assertNotIn(content_policy.ENFORCED, response.headers)

    def test_enforced_when_asked(self):
        with override_settings(MUTINT_GUARDS=dict(POLICY, content_policy={"enforce": True})):
            response = self.client.get("/project/")
        self.assertIn("default-src 'self'", response.headers[content_policy.ENFORCED])
        self.assertNotIn(content_policy.REPORT_ONLY, response.headers)

    def test_a_setting_changes_one_rule(self):
        chosen = {"policy": dict(content_policy.DEFAULTS["policy"],
                                 **{"script-src": ["'self'", "https://www.googletagmanager.com"]})}
        with override_settings(MUTINT_GUARDS=dict(POLICY, content_policy=chosen)):
            value = self.client.get("/project/").headers[content_policy.REPORT_ONLY]
        self.assertIn("script-src 'self' https://www.googletagmanager.com", value)

    def test_only_html_carries_it(self):
        from django.http import JsonResponse
        answer = content_policy.after(None, JsonResponse({}), content_policy.config())
        self.assertNotIn(content_policy.REPORT_ONLY, answer.headers)

    def test_a_report_is_kept_as_a_line_without_its_query(self):
        self.assertEqual(self.post(json.dumps(self.REPORT)).status_code, 204)
        (line,) = self.lines(content_policy.PREFIX)
        entry = json.loads(line)
        self.assertEqual((entry["page"], entry["directive"], entry["blocked"], entry["line"]),
                         ("https://x.test/compare/", "script-src-elem", "inline", 12))
        self.assertNotIn("original-policy", line)

    def test_the_newer_shape_of_report_is_read(self):
        body = [{"type": "csp-violation", "body": {
            "documentURL": "https://x.test/about", "effectiveDirective": "style-src-attr",
            "blockedURL": "inline"}}]
        self.assertEqual(self.post(json.dumps(body)).status_code, 204)
        self.assertEqual(json.loads(self.lines(content_policy.PREFIX)[0])["directive"],
                         "style-src-attr")

    def test_nonsense_is_taken_and_dropped(self):
        self.assertEqual(self.post("not json").status_code, 204)
        self.assertEqual(self.post(json.dumps({"other": 1})).status_code, 204)
        self.assertEqual(self.lines(content_policy.PREFIX), [])

    def test_a_large_body_is_refused(self):
        self.assertEqual(self.post("x" * (content_policy.MAX_BODY + 1)).status_code, 413)

    def test_a_days_file_stops_growing(self):
        from unittest import mock
        with mock.patch.object(content_policy, "MAX_DAY_BYTES", 10):
            self.post(json.dumps(self.REPORT))
            self.post(json.dumps(self.REPORT))
        self.assertEqual(len(self.lines(content_policy.PREFIX)), 1)

    def test_it_takes_no_token_and_only_a_post(self):
        from django.test import Client
        strict = Client(enforce_csrf_checks=True)
        self.assertEqual(strict.post("/security/csp-report", data=json.dumps(self.REPORT),
                                     content_type="application/json").status_code, 204)
        self.assertEqual(self.client.get("/security/csp-report").status_code, 405)

    def test_the_summary_counts_alike_reports_together(self):
        for _ in range(3):
            self.post(json.dumps(self.REPORT))
        found = content_policy.summary(folder=self.folder)
        self.assertEqual(found["total"], 3)
        self.assertEqual(found["rows"], [{"directive": "script-src-elem", "blocked": "inline",
                                          "count": 3, "pages": ["/compare/"]}])

    @override_settings(MUTINT_GUARDS=OFF)
    def test_off_there_is_no_header_and_no_route(self):
        self.assertNotIn(content_policy.REPORT_ONLY, self.client.get("/project/").headers)
        self.assertEqual(self.post(json.dumps(self.REPORT)).status_code, 404)
