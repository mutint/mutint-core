"""Kept pages, and the moment of the last change they are trusted against."""

import time

from django.contrib.auth.models import User
from django.core.cache import caches
from django.middleware.csrf import get_token
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings

from mutint_common import changes, page_cache
from mutint_common.models import UserPreference
from mutint_experiment.models import Experiment, Project

PASSWORD = "correct horse battery"
ONLY = {"page_cache": True, "login_lockout": False, "two_factor": False, "crawlers": False,
        "throttle": False, "work_limits": False, "traffic_log": False,
        "content_policy": False}


def settle():
    """As if the last change were a minute ago, and the next one will be written."""
    caches[changes.CACHE].set(changes.KEY, time.time() - 60, None)
    changes._written = 0.0
    changes._registered = 0.0


class ChangesTestCase(TestCase):
    def setUp(self):
        caches[changes.CACHE].clear()
        self.owner = User.objects.create_user("owner", "o@e.com", PASSWORD)
        settle()

    def test_saving_a_row_of_ours_is_a_change(self):
        before = time.time()
        self.assertTrue(changes.unchanged_since(before))
        Project.objects.create(name="p", user=self.owner)
        self.assertFalse(changes.unchanged_since(before))
        self.assertGreaterEqual(changes.last(), before)

    def test_deleting_one_is_too(self):
        project = Project.objects.create(name="p", user=self.owner)
        settle()
        before = time.time()
        project.delete()
        self.assertFalse(changes.unchanged_since(before))

    def test_a_readers_own_bookkeeping_is_not(self):
        before = time.time()
        UserPreference.objects.create(user=self.owner, key="a.b", value=1)
        self.assertTrue(changes.unchanged_since(before))

    def test_an_account_is_not_ours_to_watch(self):
        before = time.time()
        User.objects.create_user("other", "x@e.com", PASSWORD)
        self.assertTrue(changes.unchanged_since(before))

    def test_asking_for_a_rebuild_is_a_change(self):
        from mutint_common import rebuild_registry
        before = time.time()
        rebuild_registry.request_rebuild()
        self.assertFalse(changes.unchanged_since(before))

    def test_made_just_after_a_change_is_not_trusted(self):
        # A second change in the same second may have gone unwritten.
        changes.note(force=True)
        self.assertFalse(changes.unchanged_since(time.time() + changes.SPACING / 2))
        self.assertTrue(changes.unchanged_since(time.time() + changes.SLACK + 0.1))

    def test_writes_are_spaced(self):
        changes.note()
        first = changes.last()
        changes.note()
        self.assertEqual(first, changes.last())

    def test_unknown_is_now(self):
        caches[changes.CACHE].clear()
        self.assertFalse(changes.unchanged_since(time.time() - 5))

    def test_a_change_in_a_transaction_is_noted_again_at_commit(self):
        with self.captureOnCommitCallbacks() as callbacks:
            Project.objects.create(name="p", user=self.owner)
        self.assertIn(changes.note, callbacks)


class TokenTestCase(SimpleTestCase):
    def test_unmask_is_djangos_arithmetic(self):
        request = RequestFactory().get("/")
        token = get_token(request)
        self.assertEqual(page_cache.unmask(token), request.META["CSRF_COOKIE"])

    def test_only_this_visitors_tokens_are_taken_out(self):
        request = RequestFactory().get("/")
        mine, again = get_token(request), get_token(request)
        other = get_token(RequestFactory().get("/"))
        self.assertNotEqual(mine, again)
        body = ("<input value='%s'> %s <i>%s</i> %s" % (mine, other, again, "a" * 64)).encode()
        kept, found = page_cache.without_tokens(body, request.META["CSRF_COOKIE"])
        self.assertTrue(found)
        self.assertEqual(kept.count(page_cache.PLACEHOLDER), 2)
        self.assertIn(other.encode(), kept)
        self.assertNotIn(mine.encode(), kept)

    def test_a_page_with_none_is_left_alone(self):
        self.assertEqual(page_cache.without_tokens(b"<p>hello</p>", "x" * 32),
                         (b"<p>hello</p>", False))


@override_settings(MUTINT_GUARDS=ONLY)
class PageCacheTestCase(TestCase):
    def setUp(self):
        caches[changes.CACHE].clear()
        self.owner = User.objects.create_user("owner", "o@e.com", PASSWORD)
        self.public = Project.objects.create(name="Open", user=self.owner, is_public=True)
        self.shown = Experiment.objects.create(name="shown", project=self.public)
        settle()

    def get(self, path="/project/", **extra):
        return self.client.get(path, **extra)

    def test_the_second_reader_gets_the_kept_page(self):
        first = self.get()
        self.assertEqual((first.status_code, first.headers[page_cache.HEADER]), (200, "miss"))
        second = self.get()
        self.assertEqual(second.headers[page_cache.HEADER], "hit")
        self.assertEqual(second.content, first.content)
        self.assertEqual(second.headers["Content-Type"], first.headers["Content-Type"])
        self.assertIn("Cookie", second.headers["Vary"])
        self.assertEqual(second.headers["Cache-Control"], "no-cache")

    def test_a_kept_page_runs_no_view(self):
        self.get()
        with self.assertNumQueries(0):
            self.assertEqual(self.get().headers[page_cache.HEADER], "hit")

    def test_a_change_makes_it_again(self):
        self.get()
        Project.objects.create(name="Newer", user=self.owner, is_public=True)
        again = self.get()
        self.assertEqual(again.headers[page_cache.HEADER], "miss")
        self.assertContains(again, "Newer")

    def test_a_project_made_private_leaves_at_once(self):
        self.assertContains(self.get(), "Open")
        self.public.is_public = False
        self.public.save()
        self.assertNotContains(self.get(), "Open")

    def test_a_signed_in_reader_is_given_their_own(self):
        self.get()
        self.client.force_login(self.owner)
        mine = self.get()
        self.assertNotIn(page_cache.HEADER, mine.headers)
        self.assertContains(mine, "owner")
        self.client.logout()

    def test_what_a_signed_in_reader_sees_is_never_kept(self):
        private = Project.objects.create(name="Closed", user=self.owner)
        settle()
        self.client.force_login(self.owner)
        self.assertContains(self.get(), "Closed")
        self.client.logout()
        self.client.cookies.clear()
        anonymous = self.get()
        self.assertEqual(anonymous.headers[page_cache.HEADER], "miss")
        self.assertNotContains(anonymous, "Closed")
        self.assertIsNotNone(private.pk)

    def test_a_reader_with_a_session_is_given_their_own(self):
        self.get()
        session = self.client.session
        session["chosen"] = 1
        session.save()
        self.assertNotIn(page_cache.HEADER, self.get().headers)

    def test_two_addresses_are_two_pages(self):
        self.get("/project/")
        self.assertEqual(self.get("/project/?x=1").headers[page_cache.HEADER], "miss")

    def test_only_a_get_is_answered_from_it(self):
        self.get()
        self.assertNotIn(page_cache.HEADER, self.client.head("/project/").headers)

    def test_sign_in_is_never_kept(self):
        self.assertNotIn(page_cache.HEADER, self.get("/accounts/login/").headers)
        self.assertNotIn(page_cache.HEADER, self.get("/accounts/login/").headers)

    def test_a_missing_page_is_not_kept(self):
        self.assertEqual(self.get("/project/999999/").status_code, 404)
        self.assertNotIn(page_cache.HEADER, self.get("/project/999999/").headers)

    def test_an_unchanged_page_is_304(self):
        etag = self.get().headers["ETag"]
        again = self.get(HTTP_IF_NONE_MATCH=etag)
        self.assertEqual((again.status_code, again.content), (304, b""))
        weak = self.get(HTTP_IF_NONE_MATCH="W/" + etag)
        self.assertEqual(weak.status_code, 304)
        self.assertEqual(self.get(HTTP_IF_NONE_MATCH='"other"').status_code, 200)

    def test_it_ends_after_its_seconds(self):
        with override_settings(MUTINT_GUARDS=dict(ONLY, page_cache={"seconds": 1})):
            self.get()
            self.assertEqual(self.get().headers[page_cache.HEADER], "hit")
            time.sleep(1.1)
            self.assertEqual(self.get().headers[page_cache.HEADER], "miss")

    def test_a_page_over_the_size_is_not_kept(self):
        with override_settings(MUTINT_GUARDS=dict(ONLY, page_cache={"max_bytes": 10})):
            self.assertNotIn(page_cache.HEADER, self.get().headers)
            self.assertNotIn(page_cache.HEADER, self.get().headers)

    @override_settings(MUTINT_GUARDS=dict(ONLY, page_cache=False))
    def test_off_nothing_is_kept(self):
        self.get()
        self.assertNotIn(page_cache.HEADER, self.get().headers)
        self.assertNotIn("ETag", self.get().headers)


@override_settings(MUTINT_GUARDS=ONLY)
class KeptFormTestCase(TestCase):
    """A page with a form: each reader's copy carries their own token."""

    def setUp(self):
        caches[changes.CACHE].clear()
        settle()
        from django.test import Client
        self.one, self.two = Client(enforce_csrf_checks=True), Client(enforce_csrf_checks=True)

    def view(self, request):
        from django.http import HttpResponse
        return HttpResponse('<form><input name="csrfmiddlewaretoken" value="%s"></form>'
                            % get_token(request))

    def token_in(self, response):
        import re
        return re.search(rb'value="([A-Za-z0-9]{64})"', response.content).group(1).decode()

    def test_each_reader_gets_a_token_of_their_own(self):
        from django.urls import re_path

        from mutint_common.urls import get_core_urlpatterns

        class Urls:
            urlpatterns = [re_path(r'^form/$', self.view)] + get_core_urlpatterns()

        with override_settings(ROOT_URLCONF=Urls):
            first = self.one.get("/form/")
            second = self.two.get("/form/")
        self.assertEqual(first.headers[page_cache.HEADER], "miss")
        self.assertEqual(second.headers[page_cache.HEADER], "hit")
        mine, theirs = self.token_in(first), self.token_in(second)
        self.assertNotEqual(page_cache.unmask(mine), page_cache.unmask(theirs))
        # The second reader's token is the one their cookie holds.
        cookie = self.two.cookies["csrftoken"].value
        self.assertEqual(page_cache.unmask(theirs), cookie)
        self.assertNotIn(page_cache.PLACEHOLDER, second.content)
