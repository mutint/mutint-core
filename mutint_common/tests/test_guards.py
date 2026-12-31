"""The guard seam and the three guards core ships: sign-in limits, the second factor and the
crawler rules. Each is tested on and off, because off is what every desktop install runs."""

import datetime

from django.contrib.auth.models import User
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from mutint_common import crawlers, guard_registry, lockout, two_factor
from mutint_common.models import SignInFailure
from mutint_experiment.models import Experiment, Project

PASSWORD = "correct horse battery"
ON = {"login_lockout": True, "two_factor": True, "crawlers": True}
LOCKOUT_ONLY = {"login_lockout": True, "two_factor": False, "crawlers": False}
TWO_FACTOR_ONLY = {"login_lockout": True, "two_factor": True, "crawlers": False}


def code_for(device):
    from django_otp.oath import totp
    return "%06d" % totp(device.bin_key, step=device.step, t0=device.t0,
                         digits=device.digits, drift=device.drift)


def enrol(user):
    from django_otp.plugins.otp_totp.models import TOTPDevice
    return TOTPDevice.objects.create(user=user, name=two_factor.DEVICE_NAME, confirmed=True)


class RegistryTestCase(SimpleTestCase):

    def setUp(self):
        self.saved = dict(guard_registry._guards)
        self.addCleanup(lambda: (guard_registry._guards.clear(),
                                 guard_registry._guards.update(self.saved)))
        guard_registry.register_guard("probe", before=lambda request, config: None,
                                      defaults={"n": 1, "m": 2})

    def test_a_guard_is_off_on_a_desktop_install_and_on_when_hosted(self):
        with override_settings(MUTINT_GUARDS={}, MUTINT_HOSTED=False):
            self.assertIsNone(guard_registry.config("probe"))
        with override_settings(MUTINT_GUARDS={}, MUTINT_HOSTED=True):
            self.assertEqual({"n": 1, "m": 2}, guard_registry.config("probe"))

    def test_the_setting_wins_either_way(self):
        with override_settings(MUTINT_GUARDS={"probe": False}, MUTINT_HOSTED=True):
            self.assertFalse(guard_registry.enabled("probe"))
        with override_settings(MUTINT_GUARDS={"probe": True}, MUTINT_HOSTED=False):
            self.assertEqual({"n": 1, "m": 2}, guard_registry.config("probe"))
        with override_settings(MUTINT_GUARDS={"probe": {"n": 9}}, MUTINT_HOSTED=False):
            self.assertEqual({"n": 9, "m": 2}, guard_registry.config("probe"))

    def test_a_guard_nothing_registered_is_off(self):
        with override_settings(MUTINT_GUARDS={"absent": True}):
            self.assertIsNone(guard_registry.config("absent"))

    def test_the_environment_turns_guards_off_by_name(self):
        self.assertEqual({"crawlers": False, "two_factor": False},
                         guard_registry.off_from_environment(
                             {"MUTINT_GUARDS_OFF": "crawlers, two_factor,"}))
        self.assertEqual({}, guard_registry.off_from_environment({}))

    def test_costly_marks_a_view_and_changes_nothing_else(self):
        @guard_registry.costly
        def table(request):
            return "table"

        @guard_registry.costly("download")
        def archive(request):
            return "archive"

        def plain(request):
            return "plain"

        self.assertEqual("table", table(None))
        self.assertEqual(guard_registry.COST_COSTLY, guard_registry.cost_of(table))
        self.assertEqual(guard_registry.COST_DOWNLOAD, guard_registry.cost_of(archive))
        self.assertEqual(guard_registry.COST_ORDINARY, guard_registry.cost_of(plain))
        with self.assertRaises(ValueError):
            guard_registry.costly("enormous")

    @override_settings(MUTINT_GUARDS={"probe": True, "broken": True, "stamp": True})
    def test_a_guard_that_raises_is_skipped_and_the_rest_still_run(self):
        def broken(request, config):
            raise RuntimeError("no")

        def stamp(request, response, config):
            response.headers["X-Stamp"] = "1"
            return response

        guard_registry.register_guard("broken", before=broken, after=broken, priority=1)
        guard_registry.register_guard("stamp", after=stamp)
        middleware = guard_registry.GuardMiddleware(lambda request: HttpResponse("page"))
        with self.assertLogs("mutint_common.guard_registry", level="ERROR"):
            response = middleware(RequestFactory().get("/"))
        self.assertEqual(b"page", response.content)
        self.assertEqual("1", response.headers["X-Stamp"])

    @override_settings(MUTINT_GUARDS={"probe": True, "wall": True})
    def test_a_guard_may_answer_in_the_views_place(self):
        guard_registry.register_guard(
            "wall", before=lambda request, config: HttpResponse("no", status=403))
        middleware = guard_registry.GuardMiddleware(lambda request: HttpResponse("page"))
        self.assertEqual(403, middleware(RequestFactory().get("/")).status_code)


@override_settings(MUTINT_GUARDS=LOCKOUT_ONLY)
class LockoutTestCase(TestCase):

    def setUp(self):
        self.user = User.objects.create_user("alice", "a@e.com", PASSWORD)

    def _try(self, password="wrong", username="alice", **extra):
        return self.client.post("/accounts/login/", {"username": username, "password": password},
                                **extra)

    def test_five_wrong_passwords_lock_the_account_even_to_the_right_one(self):
        for _ in range(5):
            self._try()
        self.assertIsNotNone(lockout.locked_until("alice"))
        response = self._try(PASSWORD)
        self.assertEqual(200, response.status_code)
        self.assertContains(response, 'id="lockout-notice"')
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_four_do_not(self):
        for _ in range(4):
            self._try()
        self.assertEqual(302, self._try(PASSWORD).status_code)

    def test_signing_in_forgets_the_failures(self):
        for _ in range(4):
            self._try()
        self._try(PASSWORD)
        self.assertEqual(0, SignInFailure.objects.filter(username="alice").count())

    def test_trying_while_locked_does_not_extend_the_lock(self):
        for _ in range(5):
            self._try()
        before = SignInFailure.objects.count()
        for _ in range(3):
            self._try()
        self.assertEqual(before, SignInFailure.objects.count())

    def test_a_lock_ends_by_itself(self):
        for _ in range(5):
            self._try()
        later = timezone.now() + datetime.timedelta(minutes=16)
        self.assertIsNone(lockout.locked_until("alice", now=later))

    def test_failures_spread_over_a_long_time_do_not_lock(self):
        now = timezone.now()
        for hours in range(5):
            lockout.record_failure("alice", "", now=now - datetime.timedelta(hours=hours))
        self.assertIsNone(lockout.locked_until("alice", now=now))

    def test_a_name_that_is_no_account_locks_the_same_way(self):
        for _ in range(5):
            self._try(username="nobody")
        self.assertIsNotNone(lockout.locked_until("nobody"))

    def test_the_name_is_matched_whatever_its_case(self):
        for _ in range(5):
            self._try(username="ALICE")
        self.assertIsNotNone(lockout.locked_until("alice"))

    def test_twenty_failures_from_one_address_block_it_for_every_name(self):
        for index in range(20):
            self._try(username="guess%d" % index, REMOTE_ADDR="203.0.113.9")
        response = self._try(PASSWORD, REMOTE_ADDR="203.0.113.9")
        self.assertContains(response, 'id="lockout-notice"')
        self.assertEqual(302, self._try(PASSWORD, REMOTE_ADDR="203.0.113.10").status_code)

    def test_django_admins_own_sign_in_is_covered(self):
        User.objects.create_superuser("root", "r@e.com", PASSWORD)
        for _ in range(5):
            self.client.post("/admin/login/", {"username": "root", "password": "wrong"})
        self.client.post("/admin/login/", {"username": "root", "password": PASSWORD})
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_unlocking_lets_them_in(self):
        for _ in range(5):
            self._try()
        self.assertEqual([{"kind": "account", "name": "alice"}],
                         [{"kind": row["kind"], "name": row["name"]} for row in lockout.locked()
                          if row["kind"] == "account"])
        lockout.unlock(username="Alice")
        self.assertEqual(302, self._try(PASSWORD).status_code)

    def test_old_failures_are_pruned(self):
        lockout.record_failure("alice", "", now=timezone.now() - datetime.timedelta(days=2))
        lockout.record_failure("alice", "")
        self.assertEqual(1, lockout.prune())

    @override_settings(MUTINT_GUARDS={"login_lockout": False})
    def test_off_nothing_is_recorded_and_nothing_locks(self):
        for _ in range(8):
            self._try()
        self.assertEqual(0, SignInFailure.objects.count())
        self.assertEqual(302, self._try(PASSWORD).status_code)


@override_settings(MUTINT_GUARDS=TWO_FACTOR_ONLY)
class TwoFactorTestCase(TestCase):

    def setUp(self):
        self.admin = User.objects.create_superuser("root", "r@e.com", PASSWORD)
        self.reader = User.objects.create_user("reader", "x@e.com", PASSWORD)

    def test_a_superuser_is_sent_to_set_it_up_before_anything_else(self):
        self.client.force_login(self.admin)
        response = self.client.get("/group/")
        self.assertRedirects(response, "/accounts/two-factor/setup/?next=/group/",
                             fetch_redirect_response=False)
        self.assertEqual(403, self.client.post("/group/create/", {"name": "x"}).status_code)
        self.assertContains(self.client.get("/accounts/two-factor/setup/"), 'id="two-factor-qr"')

    def test_an_ordinary_account_is_asked_for_nothing(self):
        self.client.force_login(self.reader)
        self.assertEqual(200, self.client.get("/group/").status_code)
        self.assertContains(self.client.get("/accounts/two-factor/"), "<b>Off.</b>")

    def test_setting_it_up_takes_one_code_and_gives_ten_recovery_codes(self):
        self.client.force_login(self.admin)
        self.client.get("/accounts/two-factor/setup/")
        device = two_factor.authenticator(self.admin, confirmed=False)
        wrong = self.client.post("/accounts/two-factor/setup/", {"code": "000000"})
        self.assertContains(wrong, 'id="two-factor-wrong"')
        self.assertFalse(two_factor.enrolled(self.admin))
        device.refresh_from_db()
        device.throttle_reset()
        done = self.client.post("/accounts/two-factor/setup/", {"code": code_for(device)})
        self.assertContains(done, 'id="two-factor-codes"')
        self.assertTrue(two_factor.enrolled(self.admin))
        self.assertEqual(10, two_factor.recovery_codes_left(self.admin))
        # ... and this session is verified, so the site is open.
        self.assertEqual(200, self.client.get("/group/").status_code)

    def test_the_key_shown_is_the_one_an_app_needs(self):
        device = enrol(self.admin)
        url, key = two_factor.provisioning(device, site="ALEdb")
        self.assertTrue(url.startswith("otpauth://totp/ALEdb%3Aroot?"))
        self.assertIn("secret=%s" % key, url)
        self.assertIn("issuer=ALEdb", url)
        self.assertIn("<svg", two_factor.qr_svg(url))

    def test_an_enrolled_account_must_give_a_code_after_its_password(self):
        device = enrol(self.reader)
        self.client.post("/accounts/login/", {"username": "reader", "password": PASSWORD})
        self.assertRedirects(self.client.get("/group/"),
                             "/accounts/two-factor/verify/?next=/group/",
                             fetch_redirect_response=False)
        response = self.client.post("/accounts/two-factor/verify/",
                                    {"code": code_for(device), "next": "/group/"})
        self.assertRedirects(response, "/group/", fetch_redirect_response=False)
        self.assertEqual(200, self.client.get("/group/").status_code)

    def test_next_cannot_lead_off_the_site(self):
        device = enrol(self.reader)
        self.client.force_login(self.reader)
        response = self.client.post("/accounts/two-factor/verify/",
                                    {"code": code_for(device), "next": "https://evil.example/"})
        self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_a_recovery_code_signs_in_once(self):
        enrol(self.reader)
        code = two_factor.new_recovery_codes(self.reader)[0]
        self.client.force_login(self.reader)
        self.assertEqual(302, self.client.post("/accounts/two-factor/verify/",
                                               {"code": code}).status_code)
        self.assertEqual(9, two_factor.recovery_codes_left(self.reader))
        self.client.logout()
        self.client.force_login(self.reader)
        again = self.client.post("/accounts/two-factor/verify/", {"code": code})
        self.assertContains(again, 'id="two-factor-wrong"')

    def test_wrong_codes_count_as_failed_sign_ins_and_lock_the_account(self):
        enrol(self.reader)
        self.client.force_login(self.reader)
        for _ in range(4):
            self.client.post("/accounts/two-factor/verify/", {"code": "000000"})
        self.assertEqual(4, SignInFailure.objects.filter(username="reader").count())
        response = self.client.post("/accounts/two-factor/verify/", {"code": "000000"})
        self.assertRedirects(response, "/accounts/login/", fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertIsNotNone(lockout.locked_until("reader"))

    def test_logout_is_reachable_before_the_code(self):
        enrol(self.reader)
        self.client.force_login(self.reader)
        self.client.post("/accounts/logout/")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_turning_it_off_is_refused_where_it_is_required(self):
        for user, stays in ((self.admin, True), (self.reader, False)):
            device = enrol(user)
            self.client.force_login(user)
            self.client.post("/accounts/two-factor/verify/", {"code": code_for(device)})
            self.client.post("/accounts/two-factor/off/")
            self.assertEqual(stays, two_factor.enrolled(user), user.username)
            self.client.logout()

    def test_a_reset_removes_it_and_a_required_account_enrols_again(self):
        enrol(self.admin)
        two_factor.new_recovery_codes(self.admin)
        self.assertTrue(two_factor.reset(self.admin))
        self.assertFalse(two_factor.enrolled(self.admin))
        self.assertEqual(0, two_factor.recovery_codes_left(self.admin))
        self.client.force_login(self.admin)
        self.assertIn("/two-factor/setup/", self.client.get("/group/")["Location"])

    def test_who_must_is_the_guards_setting(self):
        project = Project.objects.create(name="P", user=self.reader)
        self.assertTrue(project.pk)
        cases = (("superusers", True, False), ("admins", True, True),
                 ("everyone", True, True), ("nobody", False, False))
        for rule, admin, owner in cases:
            with override_settings(MUTINT_GUARDS={"two_factor": {"require": rule}}):
                self.assertEqual(admin, two_factor.required_for(self.admin), rule)
                self.assertEqual(owner, two_factor.required_for(self.reader), rule)

    @override_settings(MUTINT_GUARDS={"two_factor": False})
    def test_off_its_pages_are_absent_and_an_enrolled_account_is_asked_for_nothing(self):
        enrol(self.admin)
        self.client.force_login(self.admin)
        self.assertEqual(200, self.client.get("/group/").status_code)
        self.assertEqual(404, self.client.get("/accounts/two-factor/").status_code)
        self.assertNotContains(self.client.get("/group/"), "Two-factor Sign-in")


class CrawlersTestCase(TestCase):

    def setUp(self):
        self.owner = User.objects.create_user("owner", "o@e.com", PASSWORD)
        self.public = Project.objects.create(name="Open", user=self.owner, is_public=True)
        self.private = Project.objects.create(name="Closed", user=self.owner)
        self.shown = Experiment.objects.create(name="shown", project=self.public)
        self.hidden = Experiment.objects.create(name="hidden", project=self.private)

    def test_off_there_is_no_robots_file_and_no_header(self):
        self.assertEqual(404, self.client.get("/robots.txt").status_code)
        self.assertEqual(404, self.client.get("/sitemap.xml").status_code)
        self.assertNotIn("X-Robots-Tag", self.client.get("/group/").headers)

    @override_settings(MUTINT_GUARDS={"crawlers": {"block": ["BadBot"]}})
    def test_robots_closes_the_site_and_opens_the_pages_worth_indexing(self):
        text = self.client.get("/robots.txt").content.decode()
        self.assertIn("User-agent: BadBot\nDisallow: /\n", text)
        everyone = text.split("User-agent: *")[1]
        self.assertIn("Allow: /experiment/\n", everyone)
        self.assertIn("Allow: /stats/\n", everyone)
        self.assertNotIn("/mutations", everyone)
        self.assertNotIn("/export", everyone)
        self.assertTrue(everyone.index("Allow:") < everyone.index("Disallow: /\n"))
        self.assertIn("Sitemap: http://testserver/sitemap.xml", text)

    @override_settings(MUTINT_GUARDS={"crawlers": True})
    def test_a_closed_page_says_so_in_a_header_and_an_open_one_does_not(self):
        self.assertEqual("noindex, nofollow",
                         self.client.get("/mutations/breseq").headers["X-Robots-Tag"])
        self.assertEqual("noindex, nofollow",
                         self.client.get("/accounts/login/").headers["X-Robots-Tag"])
        self.assertNotIn("X-Robots-Tag", self.client.get("/project/").headers)
        self.assertNotIn("X-Robots-Tag", self.client.get("/").headers)

    @override_settings(MUTINT_GUARDS={"crawlers": True})
    def test_the_sitemap_lists_what_is_public_and_nothing_else(self):
        body = self.client.get("/sitemap.xml").content.decode()
        self.assertIn("http://testserver/project/%d/" % self.public.pk, body)
        self.assertIn("/stats/?experiment_id=%d<" % self.shown.pk, body)
        self.assertNotIn("/project/%d/" % self.private.pk, body)
        self.assertNotIn("experiment_id=%d<" % self.hidden.pk, body)

    @override_settings(MUTINT_GUARDS={"crawlers": True},
                       MUTINT_ACCESSIONS={"project": "EVOP", "experiment": "EVOX",
                                          "sample": "EVOS"})
    def test_accession_numbers_are_open_where_a_site_has_them(self):
        self.assertTrue(crawlers.is_open("/EVOX000123", crawlers.config()))
        self.assertFalse(crawlers.is_open("/export/", crawlers.config()))
