"""Which callers count, and settling what they disagree about.

One sample throughout: breseq has 100 at 40% and 120, GATK has 100 at 90% and 140. So they
disagree about all three.
"""

import json

from django.contrib.auth.models import User

from mutint_curate.models import MutationEditSet
from mutint_experiment.caller_policy import not_counted, set_not_counted
from mutint_experiment.permissions import ExperimentLocked, grant_project_access
from mutint_filter.view_filter import ViewFilter
from mutint_import import archive, gd_import
from mutint_import.tests.test_call_sets import BRESEQ, GATK, NAME, CallSetTestCase
from mutint_sample import agreement
from mutint_sample.merged_calls import counted_calls, samples_with_results
from mutint_sample.models import MutationCall, Sample
from mutint_sample.util import get_evolved_call_queryset


class _Case(CallSetTestCase):
    """`CallSetTestCase`'s fixture without its tests."""

    def setUp(self):
        super().setUp()
        self.drop({NAME: BRESEQ})
        self.drop({NAME: GATK})

    def counted(self, view_filter=None):
        """`{position: percent}` as every page counts them."""
        return {call.mutation.start_position: round(100 * call.frequency)
                for call in get_evolved_call_queryset(self.experiment.pk, view_filter=view_filter)
                .select_related("mutation")}

    def review(self, review, *items, status=200):
        """`items` are `(position, caller)`."""
        self.experiment.refresh_from_db()
        named = []
        for position, caller in items:
            call = MutationCall.objects.filter(sample=self.sample(),
                                               mutation__start_position=position).first()
            named.append({"sample_id": call.sample_id, "mutation_id": call.mutation_id,
                          **({"caller": caller} if caller else {})})
        response = self.client.post("/curate/review/apply", {
            "experiment_id": self.experiment.pk, "review": review, "items": json.dumps(named)})
        self.assertEqual(status, response.status_code, response.content)
        return response.json()

    def undo(self):
        response = self.client.post("/curate/restore", {
            "experiment_id": self.experiment.pk,
            "edit_set_id": MutationEditSet.objects.order_by("-pk")[1].pk})
        self.assertEqual(200, response.status_code, response.content)

    def disagreements(self):
        rows = agreement.rows(self.experiment, [self.sample().pk])
        return len([row for row in rows if row.verdict.disagree])


for _name in [name for name in dir(CallSetTestCase) if name.startswith("test_")]:
    setattr(_Case, _name, None)


class CountingTestCase(_Case):

    def test_everything_counts_until_somebody_unticks_it(self):
        self.assertEqual({100: 40, 120: 100, 140: 100}, self.counted())

    def test_leaving_a_caller_out_and_putting_it_back(self):
        self.assertTrue(set_not_counted(self.experiment, ["breseq"], self.user))
        self.assertEqual({100: 90, 140: 100}, self.counted())
        self.assertFalse(set_not_counted(self.experiment, ["breseq"], self.user))
        set_not_counted(self.experiment, [])
        self.assertIsNone(self.experiment.caller_policy)
        self.assertEqual({100: 40, 120: 100, 140: 100}, self.counted())

    def test_a_reader_can_hide_more_and_not_bring_one_back(self):
        hides = ViewFilter.parse(hide_callers="gatk")
        self.assertEqual({100: 40, 120: 100}, self.counted(hides))
        set_not_counted(self.experiment, ["breseq"])
        self.assertEqual({}, self.counted(hides))
        self.assertEqual({100: 90, 140: 100}, self.counted())

    def test_mutations_added_by_hand_are_a_caller(self):
        MutationCall.objects.filter(mutation__start_position=140).update(source="manual")
        set_not_counted(self.experiment, ["breseq", "gatk"])
        self.assertEqual({140: 100}, self.counted())
        set_not_counted(self.experiment, ["manual"])
        self.assertEqual({100: 40, 120: 100}, self.counted())

    def test_two_experiments_each_follow_their_own(self):
        other = self.new_experiment("two")
        self.drop({NAME: BRESEQ}, other)
        self.drop({NAME: GATK}, other)
        set_not_counted(self.experiment, ["gatk"])
        set_not_counted(other, ["breseq"])
        found = {(call.sample_id, call.mutation.start_position) for call in counted_calls(
            MutationCall.objects.all()).select_related("mutation")}
        mine, theirs = self.sample().pk, self.sample(other).pk
        self.assertEqual({(mine, 100), (mine, 120), (theirs, 100), (theirs, 140)}, found)

    def test_the_query_does_not_grow_with_the_experiments_that_leave_a_caller_out(self):
        def size():
            return str(counted_calls(MutationCall.objects.all()).query).count("EXISTS")

        set_not_counted(self.experiment, ["gatk", "manual"])
        before = size()
        for name in ("two", "three"):
            set_not_counted(self.new_experiment(name), ["gatk", "manual"])
        self.assertEqual(before, size())

    def test_a_sample_with_no_counted_results_is_unknown(self):
        self.drop({"Ara-1_900gen_c1.gd": GATK})
        late = Sample.objects.get(time_point=900)
        set_not_counted(self.experiment, ["gatk"])
        self.assertEqual({Sample.objects.get(time_point=500).pk},
                         samples_with_results(Sample.objects.values_list("pk", flat=True)))
        page = self.client.get("/mutations/breseq", {
            "experiment_id": self.experiment.pk, "sample_id": late.pk}).content.decode()
        self.assertIn("No results that count", page)

    def test_the_ancestor_subtracts_what_an_uncounted_caller_found_and_not_what_is_ignored(self):
        self.drop({"Ara-1_900gen_c1.gd": GATK})
        self.experiment.ancestor = Sample.objects.get(time_point=500)
        self.experiment.save()
        self.assertEqual({}, self.counted())
        # The ancestor's 140 is GATK's word alone.
        set_not_counted(self.experiment, ["breseq"])
        self.assertEqual({}, self.counted())
        MutationCall.objects.filter(sample=self.experiment.ancestor,
                                    mutation__start_position=140).update(review="ignored")
        self.assertEqual({140: 100}, self.counted())

    def test_a_locked_experiment_refuses(self):
        self.experiment.locked_at = "2026-01-01T00:00Z"
        with self.assertRaises(ExperimentLocked):
            set_not_counted(self.experiment, ["gatk"])

    def test_files_hold_what_is_stored(self):
        before = gd_import.export_gd_text(self.sample())
        set_not_counted(self.experiment, ["gatk"])
        self.assertEqual(before, gd_import.export_gd_text(self.sample()))


class CallersPageTestCase(_Case):

    def post(self, **data):
        return self.client.post("/experiment/%d/callers/count/" % self.experiment.pk, data)

    def test_it_previews_saves_and_says_who(self):
        answer = self.post(not_counted="gatk", preview="1").json()
        self.assertEqual({"gained": 0, "lost": 1, "calls": 2, "no_results": []}, answer)
        self.assertEqual(3, len(self.counted()))
        self.assertEqual({"not_counted": ["gatk"]}, self.post(not_counted="gatk").json())
        self.assertEqual({100: 40, 120: 100}, self.counted())
        page = self.client.get("/experiment/%d/callers/" % self.experiment.pk).content.decode()
        self.assertIn("Results from GATK are not counted", page)
        self.assertIn("by tester", page)
        self.assertEqual(1, self.post(not_counted="", preview="1").json()["gained"])

    def test_it_warns_when_nothing_is_left(self):
        answer = self.post(not_counted="gatk,breseq", preview="1").json()
        self.assertEqual(1, len(answer["no_results"]))

    def test_a_reader_is_refused(self):
        reader = User.objects.create(username="reader")
        grant_project_access(self.project, reader, "read")
        self.client.force_login(reader)
        self.assertEqual(403, self.post(not_counted="gatk").status_code)
        self.review("ignored", (140, "gatk"), status=403)
        self.assertEqual({100: 40, 120: 100, 140: 100}, self.counted())


class ReviewTestCase(_Case):

    def test_ignoring_a_call_falls_to_the_next_caller_and_can_be_undone(self):
        self.assertEqual(3, self.disagreements())
        answer = self.review("ignored", (100, "breseq"))
        self.assertEqual([["gatk", ""], ["breseq", "i"]],
                         sorted([[one[0], one[4]] for one in answer["said"][0]["callers"]],
                                reverse=True))
        self.assertEqual({100: 90, 120: 100, 140: 100}, self.counted())
        self.assertEqual(2, self.disagreements())
        self.review("ignored", (140, "gatk"))
        self.assertEqual({100: 90, 120: 100}, self.counted())
        self.undo()
        self.assertEqual({100: 90, 120: 100, 140: 100}, self.counted())

    def test_keeping_changes_no_number(self):
        self.review("kept", (120, None), (140, None), (100, None))
        self.assertEqual({100: 40, 120: 100, 140: 100}, self.counted())
        self.assertEqual(0, self.disagreements())
        self.review("", (120, None))
        self.assertEqual(1, self.disagreements())

    def test_several_at_once_are_one_change(self):
        before = MutationEditSet.objects.count()
        self.review("ignored", (100, "gatk"), (140, "gatk"))
        self.assertEqual({100: 40, 120: 100}, self.counted())
        self.assertEqual(before + 1, MutationEditSet.objects.count())
        self.assertEqual(2, self.review("", (100, "gatk"), (140, "gatk"))["changed"])
        self.assertEqual({100: 40, 120: 100, 140: 100}, self.counted())

    def test_ignoring_needs_a_caller(self):
        self.review("ignored", (100, None), status=400)
        self.review("nonsense", (100, "gatk"), status=400)

    def test_a_locked_experiment_refuses(self):
        type(self.experiment).objects.filter(pk=self.experiment.pk).update(
            locked_at="2026-01-01T00:00Z")
        self.review("ignored", (100, "gatk"), status=403)

    def test_importing_again_replaces_or_carries_the_choice(self):
        self.review("ignored", (140, "gatk"))
        self.drop({NAME: GATK}, keep_edits=True)
        self.assertEqual({100: 40, 120: 100}, self.counted())
        self.drop({NAME: GATK})
        self.assertEqual({100: 40, 120: 100, 140: 100}, self.counted())

    def test_a_download_leaves_out_what_is_ignored(self):
        self.review("ignored", (140, "gatk"))
        self.assertNotIn("\t140\t", gd_import.export_gd_text(self.sample()))
        self.assertIn("\t140\t", gd_import.export_gd_text(self.sample(), ignored=True))

    def test_an_archive_carries_the_choices(self):
        self.review("ignored", (140, "gatk"))
        self.review("kept", (120, None))
        set_not_counted(self.experiment, ["breseq"])
        other = self.new_experiment("two", reference=False)
        self.drop({"one.zip": archive.archive_bytes(self.experiment)}, other)
        other.refresh_from_db()
        self.assertEqual(("breseq",), not_counted(other))
        self.assertEqual(
            {(120, "breseq", "kept"), (140, "gatk", "ignored")},
            set(MutationCall.objects.filter(sample=self.sample(other), review__isnull=False)
                .values_list("mutation__start_position", "source", "review")))


class PagesTestCase(_Case):

    def get(self, path, **query):
        response = self.client.get(path, {"experiment_id": self.experiment.pk, **query})
        self.assertEqual(200, response.status_code, response.content[:500])
        return response

    def test_the_disagreements_tab(self):
        page = self.get("/curate/disagreements")
        self.assertEqual(3, page.context["total"])
        self.assertEqual(2, self.get("/curate/disagreements", caller="gatk").context["total"])
        self.review("ignored", (140, "gatk"))
        self.assertEqual(2, self.get("/curate/disagreements").context["total"])
        self.assertEqual(1, self.get("/curate/disagreements", show="ignored").context["total"])
        self.assertIn("/curate/disagreements", self.get("/curate/").content.decode())

    def test_one_caller_has_none_of_it(self):
        other = self.new_experiment("two")
        self.drop({NAME: BRESEQ}, other)
        query = {"experiment_id": other.pk}
        for path in ("/curate/", "/mutations/breseq", "/stats"):
            page = self.client.get(path, query, follow=True).content.decode()
            for word in ("disagreements", "caller-cell\"", "Compare callers"):
                self.assertNotIn(word, page, path)

    def test_the_sample_page_says_who_found_what(self):
        page = self.get("/mutations/breseq", sample_id=self.sample().pk).content.decode()
        self.assertEqual(3, page.count('<button type="button" class="caller-cell'))
        self.assertIn("not GATK", page)
        self.assertIn("Compare callers", page)
        page = self.get("/mutations/breseq", sample_id=self.sample().pk, min_freq=0,
                        hide_callers="gatk")
        self.assertEqual(2, len(page.context["rows"]))

    def test_an_ignored_mutation_stays_on_curate(self):
        self.review("ignored", (140, "gatk"))
        self.assertEqual(3, len(self.get("/curate/", sample_id=self.sample().pk).context["rows"]))
        self.assertEqual(2, len(self.get("/mutations/breseq",
                                         sample_id=self.sample().pk).context["rows"]))

    def test_comparing_two_callers(self):
        page = self.client.get("/mutations/compare_callers", {
            "sample_id": self.sample().pk, "first": "breseq", "second": "gatk"})
        self.assertEqual([1, 1, 1], [len(part["rows"]) for part in page.context["parts"]])
        self.assertTrue(page.context["parts"][0]["rows"][0]["apart"])
        self.assertEqual(404, self.client.get("/mutations/compare_callers", {
            "sample_id": self.sample().pk, "first": "breseq", "second": "x"}).status_code)
        self.client.logout()
        self.assertEqual(403, self.client.get("/mutations/compare_callers", {
            "sample_id": self.sample().pk, "first": "breseq", "second": "gatk"}).status_code)

    def test_the_browser_says_who_did_not(self):
        mutation = MutationCall.objects.get(mutation__start_position=120).mutation_id
        page = self.client.get("/mutations/browse", {
            "mutation_id": mutation, "sample_id": self.sample().pk}).content.decode()
        self.assertIn("Not found by GATK", page)
