"""Study categories: anyone who can edit an experiment assigns them, only a superuser changes the
list, and nothing tells a reader about an experiment they cannot open."""

import csv
import importlib
import io
import json
import os
import tempfile

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from mutint_experiment import categories
from mutint_experiment.models import Experiment, Project, StudyCategory
from mutint_experiment.permissions import set_primary_owner

LTEE, STRESS = "long-term-evolution", "environmental-stress"


def keys(experiment):
    return set(experiment.categories.values_list("key", flat=True))


class CategoryTestCase(TestCase):

    def setUp(self):
        self.owner = User.objects.create(username="owner", is_active=True)
        self.stranger = User.objects.create(username="stranger", is_active=True)
        self.admin = User.objects.create(username="root", is_active=True, is_superuser=True)
        self.public = self._project("Public", True)
        self.private = self._project("Private", False)
        self.one = Experiment.objects.create(name="one", project=self.public)
        self.two = Experiment.objects.create(name="two", project=self.public)
        self.hidden = Experiment.objects.create(name="hiddenexp", project=self.private)

    def _project(self, name, public):
        project = Project.objects.create(name=name, user=self.owner, is_public=public)
        set_primary_owner(project, self.owner)
        return project

    def _get(self, key):
        return StudyCategory.objects.get(key=key)

    def _assign(self, experiments, add=(), remove=()):
        return self.client.post("/experiment/categories/assign/", json.dumps(
            {"experiments": [one.pk for one in experiments], "add": list(add),
             "remove": list(remove)}), content_type="application/json")


class ListTestCase(CategoryTestCase):

    def test_the_standard_set_is_there_and_a_deleted_one_stays_deleted(self):
        self.assertEqual(16, StudyCategory.objects.exclude(definition="").count())
        self._get(LTEE).delete()
        call_command("migrate", "mutint_experiment", verbosity=0)
        self.assertFalse(StudyCategory.objects.filter(key=LTEE).exists())

    def test_only_a_superuser_changes_the_list(self):
        root = "/experiment/categories/"
        writes = [("create/", {"name": "New one"}), (LTEE + "/update/", {"name": "Renamed"}),
                  (LTEE + "/merge/", {"into": STRESS}), (LTEE + "/delete/", {})]
        for user in (None, self.stranger, self.owner):
            self.client.logout()
            if user:
                self.client.force_login(user)
            self.assertEqual(403, self.client.get(root).status_code)
            for path, data in writes:
                with self.subTest(user=user, path=path):
                    self.assertEqual(403, self.client.post(root + path, data).status_code)
        self.assertEqual(16, StudyCategory.objects.count())
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(root), "Long-term evolution")
        for path, data in writes[:3]:
            self.assertEqual(200, self.client.post(root + path, data).status_code)
        self.assertEqual({"new-one"}, set(StudyCategory.objects.values_list("key", flat=True))
                         - set(key for key, _n, _d in importlib.import_module(
                             "mutint_experiment.migrations.0008_standard_categories").STANDARD))

    def test_a_category_has_a_field_and_its_label_wears_it(self):
        fields = dict(StudyCategory.objects.values_list("key", "field"))
        self.assertEqual({"biotechnology", "medicine", "fundamental"}, set(fields.values()))
        self.assertEqual(("fundamental", "medicine"), (fields[LTEE], fields["antimicrobial-resistance"]))
        made = categories.create("Made here", "", "Medicine")
        self.assertEqual("medicine", made.field)
        categories.update(made, "Made here", "")
        self.assertEqual("medicine", self._get(made.key).field)
        categories.update(made, "Made here", "", "")
        self.assertEqual("", self._get(made.key).field)
        with self.assertRaises(categories.CategoryError):
            categories.update(made, "Made here", "", "physics")
        self.assertEqual(["biotechnology", "fundamental", ""], [one.field for one in categories.in_field_order(
            [self._get(made.key), self._get(LTEE), self._get("bioproduction")])])
        self.one.categories.set([self._get(LTEE), self._get(made.key)])
        self.client.force_login(self.admin)
        html = self.client.get("/experiment/").content.decode()
        self.assertIn('class="study-category study-field-fundamental" href="/experiment/?category=%s"' % LTEE, html)
        self.assertIn('class="study-category" href="/experiment/?category=%s"' % made.key, html)
        self.assertEqual(200, self.client.post("/experiment/categories/%s/update/" % made.key, {
            "name": "Made here", "field": "biotechnology"}).status_code)
        self.assertEqual("biotechnology", self._get(made.key).field)

    def test_two_cannot_have_one_name(self):
        for name in ("long-term EVOLUTION", "phage-bacteria coevolution", "", "a, b", "a; b"):
            with self.subTest(name), self.assertRaises(categories.CategoryError):
                categories.create(name, "")

    def test_an_old_name_still_finds_a_renamed_one_and_its_key_is_kept(self):
        categories.update(self._get(LTEE), "Very long evolution", "Changed")
        self.assertEqual(LTEE, categories.find("Long-term evolution").key)
        self.assertEqual("Very long evolution", categories.find(LTEE).name)

    def test_a_merge_moves_each_experiment_once(self):
        self.one.categories.set([self._get(LTEE), self._get(STRESS)])
        self.two.categories.set([self._get(LTEE)])
        categories.merge(self._get(LTEE), self._get(STRESS))
        self.assertEqual([{STRESS}] * 2, [keys(self.one), keys(self.two)])
        self.assertEqual(2, self._get(STRESS).experiments.count())
        for word in (LTEE, "Long-term evolution"):
            self.assertEqual(STRESS, categories.find(word).key)
        with self.assertRaises(categories.CategoryError):
            categories.merge(self._get(STRESS), self._get(STRESS))

    def test_a_new_category_with_a_retired_name_is_the_one_found(self):
        categories.merge(self._get(LTEE), self._get(STRESS))
        self.assertEqual("Long-term evolution",
                         categories.find(categories.create("Long-term evolution", "").key).name)


class AssigningTestCase(CategoryTestCase):

    def test_who_can_set_them_on_several(self):
        self.assertEqual(403, self._assign([self.one], [LTEE]).status_code)
        self.client.force_login(self.stranger)
        body = self._assign([self.one, self.hidden], [LTEE]).json()
        self.assertEqual(0, body["changed"])
        self.assertEqual(1, len(body["refused"]))
        self.assertNotIn("hiddenexp", json.dumps(body))
        self.assertEqual((set(), set()), (keys(self.one), keys(self.hidden)))

        self.client.force_login(self.owner)
        self.two.categories.add(self._get(STRESS))
        self.assertEqual({"changed": 2, "refused": []},
                         self._assign([self.one, self.two], [LTEE], [STRESS]).json())
        self.assertEqual([{LTEE}] * 2, [keys(self.one), keys(self.two)])
        self.assertEqual(400, self._assign([self.one], ["invented"]).status_code)
        self.assertFalse(StudyCategory.objects.filter(key="invented").exists())

    def test_a_locked_one_is_skipped_and_named(self):
        Experiment.objects.filter(pk=self.one.pk).update(locked_at=timezone.now())
        self.client.force_login(self.admin)
        body = self._assign([self.one, self.two], [LTEE]).json()
        self.assertEqual(1, body["changed"])
        self.assertIn("one", body["refused"][0])
        self.assertEqual((set(), {LTEE}), (keys(self.one), keys(self.two)))
        self.client.post("/experiment/%d/update/" % self.one.pk,
                         {"name": "one", "categories": LTEE})
        self.assertEqual(set(), keys(self.one))

    def test_the_edit_page_sets_clears_and_leaves_alone(self):
        self.client.force_login(self.owner)
        url = "/experiment/%d/update/" % self.one.pk
        for posted, expected in (({"categories": LTEE + "," + STRESS}, {LTEE, STRESS}),
                                 ({}, {LTEE, STRESS}), ({"categories": ""}, set())):
            with self.subTest(posted):
                self.assertEqual(200, self.client.post(url, {"name": "one", **posted}).status_code)
                self.assertEqual(expected, keys(self.one))
        self.assertEqual(400, self.client.post(url, {"name": "changed", "categories": "nope"})
                         .status_code)
        self.one.refresh_from_db()
        self.assertEqual("one", self.one.name)

    def test_a_new_experiment_has_the_ones_chosen(self):
        self.client.force_login(self.owner)
        body = self.client.post("/experiment/create/", {
            "name": "made", "project": self.public.pk, "categories": LTEE}).json()
        self.assertEqual({LTEE}, keys(Experiment.objects.get(pk=body["experiment_id"])))


class ShowingTestCase(CategoryTestCase):

    def test_nothing_is_shown_until_one_is_used(self):
        pages = ("/experiment/", "/project/", "/project/%d/" % self.public.pk, "/overview")
        self.client.force_login(self.owner)
        for page in pages:
            html = self.client.get(page).content.decode()
            self.assertNotIn("<th>Category</th>", html, page)
            self.assertNotIn("Experiments by study category", html, page)
        self.one.categories.add(self._get(LTEE))
        for page in pages + ("/stats/?experiment_id=%d" % self.one.pk,):
            self.assertContains(self.client.get(page, follow=True), "?category=" + LTEE)

    def test_a_private_experiments_categories_are_not_told(self):
        self.hidden.categories.add(self._get(LTEE))
        self.one.categories.add(self._get(STRESS))
        self.client.force_login(self.stranger)
        for page in ("/experiment/", "/project/", "/overview", "/search/"):
            html = self.client.get(page).content.decode()
            self.assertIn(STRESS, html, page)
            # The Set categories dialog lists every category, used or not.
            self.assertNotIn("?category=" + LTEE, html, page)
        html = self.client.get("/experiment/", {"category": LTEE}).content.decode()
        self.assertNotIn("hiddenexp", html)

    def test_the_list_narrows_to_one(self):
        self.one.categories.add(self._get(LTEE))
        self.client.force_login(self.owner)
        listed = lambda word: [one.name for one in self.client.get(
            "/experiment/", {"category": word}).context["experiments"]]
        self.assertEqual(["one"], listed(LTEE))
        self.assertEqual([], listed(STRESS))
        self.assertEqual(404, self.client.get("/experiment/?category=nope").status_code)

    def test_more_experiments_take_no_more_queries(self):
        self.client.force_login(self.owner)
        pages = ("/experiment/", "/project/", "/project/%d/" % self.public.pk, "/overview")

        def cost():
            found = []
            for page in pages:
                with CaptureQueriesContext(connection) as queries:
                    self.client.get(page)
                found.append(len(queries))
            return found
        self.one.categories.add(self._get(LTEE))
        cost()
        before = cost()
        for number in range(5):
            Experiment.objects.create(name="n%d" % number, project=self.public).categories.add(
                self._get(STRESS), self._get(LTEE))
        self.assertEqual(before, cost())


class CommandTestCase(CategoryTestCase):

    def _file(self, *rows):
        handle, path = tempfile.mkstemp(suffix=".csv")
        self.addCleanup(os.remove, path)
        with os.fdopen(handle, "w", newline="") as out:
            csv.writer(out).writerows([("experiment_id", "categories", "reason")] + list(rows))
        return path

    def _run(self, *args):
        out = io.StringIO()
        call_command("categories", *args, stdout=out)
        return out.getvalue()

    def test_an_export_applies_back(self):
        self.one.categories.set([self._get(LTEE), self._get(STRESS)])
        exported = self._run("--export")
        self.assertIn("Environmental stress; Long-term evolution", exported)
        self.one.categories.clear()
        handle, path = tempfile.mkstemp(suffix=".csv")
        self.addCleanup(os.remove, path)
        with os.fdopen(handle, "w") as out:
            out.write(exported)
        self.assertIn("Would change 1 of 3", self._run("--apply", path, "--dry-run"))
        self.assertEqual(set(), keys(self.one))
        self._run("--apply", path)
        self.assertEqual({LTEE, STRESS}, keys(self.one))
        self.assertIn("1  Long-term evolution", self._run("--list"))

    def test_one_bad_row_changes_nothing(self):
        good = (self.one.pk, "Long-term evolution", "")
        for bad in ((self.two.pk, "Invented", ""), (999999, "", ""), ("", "", ""), good):
            with self.subTest(bad), self.assertRaises(CommandError) as refused:
                self._run("--apply", self._file(good, bad))
            self.assertIn("line 3", str(refused.exception))
            self.assertEqual(set(), keys(self.one))
