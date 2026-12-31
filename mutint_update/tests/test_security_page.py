"""The Security page and `./mutint security`. See mutint_common/security_audit.py."""

from io import StringIO

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse

from mutint_common import security_audit

PASSWORD = "correct horse battery"


class AuditTestCase(TestCase):

    def _levels(self):
        return {title: level for level, title, _ in security_audit.findings()}

    def test_a_local_install_has_nothing_that_must_be_fixed(self):
        User.objects.create_superuser("admin", "a@e.com", "admin")
        levels = self._levels()
        self.assertEqual(security_audit.NOTE, levels["Hosted mode"])
        self.assertEqual(security_audit.NOTE, levels["Default password"])
        self.assertNotIn(security_audit.FAIL, levels.values())
        call_command("security", stdout=StringIO())

    @override_settings(MUTINT_HOSTED=True)
    def test_hosted_the_default_password_must_be_fixed(self):
        User.objects.create_superuser("admin", "a@e.com", "admin")
        self.assertEqual(security_audit.FAIL, self._levels()["Default password"])
        with self.assertRaises(CommandError):
            call_command("security", stdout=StringIO())

    @override_settings(MUTINT_HOSTED=True, DEBUG=False, SECRET_KEY="x" * 60,
                       ALLOWED_HOSTS=["aledb.org", "testserver"], MUTINT_HTTPS=True,
                       SECURE_HSTS_SECONDS=2592000)
    def test_a_sound_hosted_install_passes_and_says_what_is_still_missing(self):
        User.objects.create_superuser("jeff", "a@e.com", PASSWORD)
        levels = self._levels()
        self.assertNotIn(security_audit.FAIL, levels.values())
        self.assertEqual(security_audit.OK, levels["HTTPS"])
        self.assertEqual(security_audit.OK, levels["Automatic sign-in"])
        # Hosted mode turns the guards on ...
        self.assertEqual(security_audit.OK, levels["Sign-in attempts"])
        self.assertEqual(security_audit.OK, levels["Two-factor sign-in"])
        self.assertEqual(security_audit.OK, levels["Crawlers"])
        self.assertEqual(security_audit.OK, levels["Request limits"])
        self.assertEqual(security_audit.OK, levels["Work limits"])
        # ... and what is not set up is said rather than left off the list.
        self.assertEqual(security_audit.WARN, levels["Backups"])


class PageTestCase(TestCase):

    def test_only_a_superuser_sees_it(self):
        self.assertEqual(403, self.client.get(reverse("security")).status_code)
        User.objects.create_user("reader", "r@e.com", PASSWORD)
        self.client.login(username="reader", password=PASSWORD)
        self.assertEqual(403, self.client.get(reverse("security")).status_code)
        self.assertNotContains(self.client.get("/group/"), reverse("security"))

    def test_a_superuser_sees_the_list_and_the_link(self):
        User.objects.create_superuser("root", "a@e.com", PASSWORD)
        self.client.login(username="root", password=PASSWORD)
        response = self.client.get(reverse("security"))
        self.assertContains(response, "Hosted mode")
        self.assertContains(response, "Backups")
        self.assertContains(self.client.get("/group/"), 'href="%s"' % reverse("security"))


@override_settings(MUTINT_GUARDS={"login_lockout": True, "two_factor": {"require": "nobody"},
                                  "crawlers": False})
class SignInControlsTestCase(TestCase):
    """The two things the Security page can change: a lock, and a lost second factor."""

    def setUp(self):
        from mutint_common import lockout
        self.admin = User.objects.create_superuser("root", "r@e.com", PASSWORD)
        self.alice = User.objects.create_user("alice", "a@e.com", PASSWORD)
        for _ in range(5):
            lockout.record_failure("alice", "203.0.113.9")

    def test_it_lists_who_is_locked_and_unlocks_them(self):
        from mutint_common import lockout
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("security")), 'id="security-locked"')
        self.client.post(reverse("security_unlock"), {"kind": "account", "name": "alice"})
        self.assertIsNone(lockout.locked_until("alice"))

    def test_it_resets_a_lost_second_factor(self):
        from django_otp.plugins.otp_totp.models import TOTPDevice
        from mutint_common import two_factor
        TOTPDevice.objects.create(user=self.alice, name="authenticator", confirmed=True)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("security")), 'id="security-two-factor"')
        self.client.post(reverse("security_two_factor_reset"), {"username": "alice"})
        self.assertFalse(two_factor.enrolled(self.alice))

    def test_neither_is_anyone_elses_to_press(self):
        from mutint_common import lockout
        self.client.force_login(self.alice)   # signing in forgets alice's own failures
        for _ in range(5):
            lockout.record_failure("bob", "")
        response = self.client.post(reverse("security_unlock"),
                                    {"kind": "account", "name": "bob"})
        self.assertEqual(403, response.status_code)
        self.assertIsNotNone(lockout.locked_until("bob"))
        self.assertEqual(403, self.client.post(reverse("security_two_factor_reset"),
                                               {"username": "root"}).status_code)

    def test_the_audit_says_the_guards_are_on(self):
        levels = {title: level for level, title, _ in security_audit.findings()}
        self.assertEqual(security_audit.OK, levels["Sign-in attempts"])
        self.assertIn("Two-factor sign-in", levels)
        self.assertIn("Crawlers", levels)
