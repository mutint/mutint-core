"""A paper's details from its DOI. No test may reach doi.org: `requests.get` is patched."""

import io
from unittest import mock

import requests
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from django.utils.html import conditional_escape

from mutint_bibliome import citation
from mutint_bibliome.models import Publication
from mutint_bibliome.publication import publications_for, set_dois
from mutint_experiment.models import Experiment, Project

PAPER = {
    "title": "Evolution of <i>Escherichia\n coli</i> &amp; friends", "container-title": "Nature",
    "volume": "536", "page": "165-170", "issued": {"date-parts": [[2016, 8]]},
    "author": [{"given": "Olivier", "family": "Tenaillon"},
               {"given": "Jeffrey E.", "family": "Barrick"},
               {"given": "Jean-Luc", "family": "Ribeck"}, {"name": "The Consortium"},
               {"given": "Richard E.", "family": "Lenski"}]}


def answering(payload=PAPER, status=200):
    response = mock.Mock(status_code=status)
    response.json.return_value = payload
    response.raise_for_status.side_effect = (
        requests.HTTPError("bad") if status >= 400 else None)
    return mock.patch("mutint_bibliome.citation.requests.get", return_value=response)


class LookUpTestCase(SimpleTestCase):

    def test_the_fields_come_out_plain(self):
        with answering() as get:
            found = citation.look_up("10.1/a<b")
        self.assertEqual("https://doi.org/10.1/a%3Cb", get.call_args.args[0])
        self.assertEqual("Evolution of Escherichia coli & friends", found["title"])
        self.assertEqual(("Nature", "536", "165-170", 2016),
                         tuple(found[k] for k in ("journal", "volume", "pages", "year")))
        self.assertEqual({"family": "The Consortium", "given": ""}, found["authors"][3])

    def test_a_title_keeps_its_italics_and_nothing_else(self):
        def drawn(title):
            with answering({"title": title}):
                paper = Publication(details=citation.look_up("10.1/x"))
            return paper.details["title"], str(conditional_escape(paper.title_html))
        self.assertEqual(("In E. coli & CO2", "In <i>E. coli</i> &amp; CO<sub>2</sub>"),
                         drawn("In\n <em class='x'>E. coli</em> &amp; CO<SUB>2</SUB>"))
        self.assertEqual(("a b", "a b"), drawn("a <script src=x>b</script>"))
        self.assertEqual("&lt;img onerror=x&gt; a", drawn("&lt;img onerror=x&gt; a")[1])
        self.assertEqual("p &lt; 0.05", drawn("p &lt; 0.05")[1])
        for unclosed in ("<i>a", "a</i>", "<i><sub>a</i></sub>"):
            self.assertEqual("a", drawn(unclosed)[1])

    def test_the_experiments_organism_is_italic_where_the_publisher_said_nothing(self):
        def drawn(title, organism="Escherichia coli B str. REL606", lineage=()):
            experiment = Experiment(pk=1, organism=organism, lineage=list(lineage))
            return str(Publication(experiment=experiment, details={
                "title": title, "title_marked": title}).title_html)
        self.assertEqual("<i>Escherichia coli</i> W, <i>E. coli</i> &amp; <i>Escherichia</i>",
                         drawn("Escherichia coli W, E. coli & Escherichia"))
        self.assertEqual("Escherichia coli <i>rpoB</i>", drawn("Escherichia coli <i>rpoB</i>"),
                         "the publisher chose what to set in italics")
        self.assertEqual("In <i>Synechocystis</i> sp. PCC 6803",
                         drawn("In Synechocystis sp. PCC 6803", "Synechocystis sp. PCC 6803"))
        self.assertEqual("Escherichia phage T7", drawn("Escherichia phage T7", "Escherichia phage T7"))
        self.assertEqual("Escherichia coli", drawn("Escherichia coli", ""))
        self.assertEqual("<i>Bacillus subtilis</i>", drawn("Bacillus subtilis", "168", [
            {"rank": "genus", "name": "Bacillus"}, {"rank": "species", "name": "Bacillus subtilis"}]))

    def test_it_waits_when_asked_to_slow_down(self):
        busy, answer = mock.Mock(status_code=429, headers={"Retry-After": "99"}), mock.Mock(status_code=200)
        answer.json.return_value = PAPER
        with mock.patch("mutint_bibliome.citation.requests.get", side_effect=[busy, answer]), \
                mock.patch("mutint_bibliome.citation.time.sleep") as slept:
            self.assertEqual(2016, citation.look_up("10.1/x")["year"])
        slept.assert_called_once_with(citation.LONGEST_WAIT_SECONDS)

    def test_a_preprint_is_placed_by_its_server_and_a_page_by_its_article_number(self):
        with answering({"title": "T", "container-title": [], "publisher": "openRxiv",
                        "institution": [{"name": "bioRxiv"}], "article-number": "e1"}):
            found = citation.look_up("10.1/x")
        self.assertEqual(("bioRxiv", "e1", None, []),
                         tuple(found[k] for k in ("journal", "pages", "year", "authors")))

    def test_an_unknown_doi_is_none_and_no_answer_is_an_error(self):
        with answering(status=404):
            self.assertIsNone(citation.look_up("10.1/x"))
        with answering(status=503), self.assertRaises(citation.LookupFailed):
            citation.look_up("10.1/x")

    def test_details_from_a_file_are_checked(self):
        with answering():
            found = citation.look_up("10.1/x")
        self.assertEqual(found, citation.checked(found))
        for bad in (None, [], "x", {"authors": []}):
            self.assertEqual({}, citation.checked(bad))
        self.assertEqual([], citation.checked({"title": "T", "authors": [3, {}]})["authors"])

    def test_the_lines_a_page_writes(self):
        with answering():
            paper = Publication(title="10.1/x", details=citation.look_up("10.1/x"))
        self.assertEqual("Tenaillon O, Barrick JE, Ribeck JL, The Consortium, Lenski RE", paper.author_line)
        self.assertEqual("536:165–170 (2016)", paper.issue_line)
        self.assertEqual("Tenaillon et al. 2016", paper.short)
        paper.details["authors"] = paper.details["authors"][:2]
        self.assertEqual("Tenaillon & Barrick 2016", paper.short)
        self.assertEqual("e00828-19", Publication(details={"pages": "e00828-19"}).issue_line)
        self.assertEqual(("10.1/x", "", ""), (lambda p: (p.short, p.author_line, p.issue_line))(
            Publication(title="10.1/x")))


class SavingTestCase(TestCase):

    def setUp(self):
        from django.contrib.auth.models import User
        self.experiment = Experiment.objects.create(name="E", project=Project.objects.create(
            name="P", user=User.objects.create(username="u")))

    def save(self, dois):
        with self.captureOnCommitCallbacks(execute=True):
            set_dois(self.experiment, dois)

    def test_saving_a_doi_looks_it_up_once(self):
        with answering() as get:
            self.save("10.1/a")
            self.save("10.1/b 10.1/a")
        self.assertEqual(2, get.call_count, "10.1/a was known the second time")
        self.assertEqual(["10.1/b", "10.1/a"], [p.doi for p in publications_for(self.experiment)])
        self.assertTrue(all(p.details for p in publications_for(self.experiment)))

    def test_a_doi_is_saved_when_nobody_answers(self):
        with mock.patch("mutint_bibliome.citation.requests.get",
                        side_effect=requests.ConnectionError("down")):
            self.save("10.1/a")
        self.assertEqual({}, publications_for(self.experiment).get().details)
        with answering():
            call_command("publications", fill=True, stdout=io.StringIO())
        self.assertEqual(2016, publications_for(self.experiment).get().details["year"])

    def test_a_link_that_is_no_doi_is_never_asked_about(self):
        Publication.objects.create(experiment=self.experiment, url="https://x.org/p", title="P")
        self.assertEqual([], citation.missing(self.experiment))
