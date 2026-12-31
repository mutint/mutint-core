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
        # Not built yet, and said so rather than left off the list.
        self.assertEqual(security_audit.WARN, levels["Sign-in attempts"])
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
