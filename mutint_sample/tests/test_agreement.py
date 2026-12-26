"""What counts as callers disagreeing, and that the browser's port says the same."""

import itertools
import json
import os
import shutil
import subprocess
import unittest

from mutint_sample import agreement, callers

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "..", "mutint_common", "staticfiles",
                      "js", "caller_marks.js")

RUN = ["breseq", "gatk"]


def verdict(run, words, able=None):
    return agreement.verdict_of(run, words, run if able is None else able)


def word(caller, frequency=1.0, state=""):
    return [caller, "", frequency, 0, state]


class CompareTestCase(unittest.TestCase):

    def test_agreeing_callers_have_no_mark(self):
        self.assertEqual("", verdict(RUN, [word("breseq"), word("gatk", 0.95)]).mark)

    def test_one_that_missed_it_is_marked_with_who_found_it(self):
        self.assertEqual("B", verdict(RUN, [word("breseq")]).mark)

    def test_one_that_was_not_run_says_nothing(self):
        self.assertEqual("", verdict(["breseq"], [word("breseq")]).mark)

    def test_one_that_cannot_report_it_says_nothing(self):
        self.assertEqual("", verdict(RUN, [word("breseq")], able=["breseq"]).mark)

    def test_frequencies_apart(self):
        self.assertEqual("\u2260", verdict(RUN, [word("breseq", 0.9), word("gatk", 0.5)]).mark)
        self.assertEqual("", verdict(RUN, [word("breseq", 0.4), word("gatk", 0.3)]).mark)
        self.assertEqual("", verdict(RUN, [word("breseq", 0.4), word("gatk", None)]).mark)

    def test_ignoring_the_wrong_call_settles_it(self):
        self.assertEqual("", verdict(RUN, [word("breseq"), word("gatk", 0.2, "i")]).mark)

    def test_keeping_settles_it(self):
        self.assertFalse(verdict(RUN, [word("breseq", state="k")]).disagree)

    def test_a_mutation_added_by_hand_is_settled(self):
        self.assertFalse(verdict(RUN, [word("manual"), word("breseq")]).disagree)

    def test_a_caller_that_is_not_counted_is_not_asked(self):
        self.assertFalse(verdict(["breseq"], [word("breseq"), word("gatk", 0.1, "x")]).disagree)

    def test_what_a_caller_can_report(self):
        def able(kind, length, change=""):
            return agreement.able_to_report(["breseq", "gatk", "cnvnator"], kind, length, change)

        self.assertEqual(["breseq", "gatk"], able("SNP", 1, "A"))
        self.assertEqual(["breseq"], able("MOB", 9))
        self.assertEqual(["breseq", "gatk"], able("DEL", 20))
        self.assertEqual(["breseq"], able("DEL", 500))
        self.assertEqual(["breseq", "cnvnator"], able("DEL", 5000))
        self.assertEqual(["breseq", "cnvnator"], able("AMP", 5000))


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class PortTestCase(unittest.TestCase):

    def test_the_browser_says_the_same_of_every_case(self):
        said = [None] + [(frequency, state) for frequency in (1.0, 0.45, 0.4, None)
                         for state in ("", "i", "k", "x")]
        cases = []
        for one, two, hand, run, able in itertools.product(
                said, said, (None, (1.0, "")), (["breseq"], ["breseq", "gatk"]),
                (["breseq"], ["breseq", "gatk"])):
            words = [word(name, *what) for name, what in
                     (("manual", hand), ("breseq", one), ("gatk", two)) if what]
            # A caller that is not counted is not among those run.
            out = {w[0] for w in words if w[4] == "x"}
            cases.append([[key for key in run if key not in out], words, able])
        expected = []
        for run, words, able in cases:
            found = verdict(run, words, able)
            expected.append([list(found.found), list(found.missed), found.apart,
                             found.settled, found.disagree, found.mark])
        program = """
            const m = require(%s), fs = require("fs");
            const given = JSON.parse(fs.readFileSync(0, "utf8"));
            const order = given.callers.map(c => c.key);
            console.log(JSON.stringify(given.cases.map(([run, words, able]) => {
                const v = m.verdict(run, words, able);
                return [order.filter(k => v.found.includes(k)), v.missed, v.apart, v.settled,
                        v.disagree, m.markOf(v, given.callers)];
            })));""" % json.dumps(os.path.abspath(SCRIPT))
        answer = subprocess.run(
            ["node", "-e", program], check=True, capture_output=True, text=True,
            input=json.dumps({"cases": cases, "callers": agreement.described(
                agreement.order([callers.MANUAL, "breseq", "gatk"]))}))
        self.assertGreater(len(cases), 500)
        self.assertEqual(expected, json.loads(answer.stdout))

    def test_hiding_a_caller_in_the_browser_shows_the_next_ones_word(self):
        program = """
            const m = require(%s);
            const words = [["breseq", "40%%", 0.4, 1, "i"], ["gatk", "90%%", 0.9, 1, ""],
                           ["bcftools", "80%%", 0.8, 1, ""], ["cnvnator", "", null, 0, "x"]];
            const said = hidden => (m.leading(words, hidden) || [null])[0];
            console.log(JSON.stringify([said({}), said({gatk: true}),
                                        said({gatk: true, bcftools: true})]));""" % (
            json.dumps(os.path.abspath(SCRIPT)))
        answer = subprocess.run(["node", "-e", program], check=True, capture_output=True, text=True)
        self.assertEqual(["gatk", "bcftools", None], json.loads(answer.stdout))
