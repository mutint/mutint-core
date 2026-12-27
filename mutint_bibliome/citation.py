"""A paper's details, from its DOI.

doi.org answers for every registration agency -- Crossref for journals and preprints, DataCite
for datasets -- when it is asked for citation data instead of the paper's page. The DOI is all
that is sent. It is asked in a job when a DOI is saved, never while a page renders, and the
answer is kept in `Publication.details`. Without one a page shows the DOI, as a link.
"""

import html
import logging
import re
import time
from urllib.parse import quote

import requests
from django.db import transaction

from mutint_bibliome.models import Publication

logger = logging.getLogger(__name__)

CITATION_DATA = "application/vnd.citationstyles.csl+json"
TIMEOUT_SECONDS = 20

#: doi.org and the agencies behind it refuse a burst with a 429. How often to try again, and
#: the longest to wait each time.
RETRIES = 3
LONGEST_WAIT_SECONDS = 10

#: The tags a title keeps, as they are stored: a species in italics, a formula's numbers.
_KEPT_TAG = re.compile(r"<(/?)(?:(i)|em|(sub)|(sup))(?:\s[^<>]*)?>", re.IGNORECASE)
_ANY_TAG = re.compile(r"</?[A-Za-z][^<>]*>")
_STORED_TAG = re.compile(r"</?(?:i|sub|sup)>")


class LookupFailed(Exception):
    """doi.org could not be asked, which is not the same as its knowing nothing."""


def _plain(value):
    """One line of text: publishers send titles with markup, entities and line breaks in."""
    return _STORED_TAG.sub("", _marked(value))


def _marked(value):
    """The same line with its `<i>`, `<sub>` and `<sup>` left in, and no other tag.

    `Publication.title_html` is what makes it safe to draw: the rest of it is still text.
    """
    if isinstance(value, list):
        value = value[0] if value else ""
    text = _ANY_TAG.sub(lambda tag: _KEPT_TAG.sub(
        lambda m: "<%s%s>" % (m.group(1), (m.group(2) or m.group(3) or m.group(4) or "i").lower()),
        tag.group(0)) if _KEPT_TAG.fullmatch(tag.group(0)) else "", str(value or ""))
    return " ".join(html.unescape(text).split())


def _ask(doi):
    """doi.org's response, waiting out a refusal to be hurried."""
    for attempt in range(RETRIES + 1):
        response = requests.get(Publication.DOI_URL + quote(doi, safe="/:;()"),
                                headers={"Accept": CITATION_DATA, "User-Agent": "mutint"},
                                timeout=TIMEOUT_SECONDS)
        if response.status_code != 429 or attempt == RETRIES:
            return response
        asked = str(response.headers.get("Retry-After") or "")
        time.sleep(min(int(asked) if asked.isdigit() else 2 ** (attempt + 1),
                       LONGEST_WAIT_SECONDS))


def look_up(doi):
    """The paper's details, or None when nobody has registered the DOI."""
    try:
        response = _ask(doi)
        if response.status_code in (404, 406):
            return None
        response.raise_for_status()
        found = response.json()
    except (requests.RequestException, ValueError) as error:
        raise LookupFailed("doi.org did not answer for %s: %s" % (doi, error)) from error
    if not isinstance(found, dict) or not _plain(found.get("title")):
        return None

    authors = []
    for author in found.get("author") or []:
        # A consortium has one name, under either key.
        family = _plain(" ".join(filter(None, (author.get("non-dropping-particle"),
                                               author.get("family"))))
                        or author.get("literal") or author.get("name"))
        if family:
            authors.append({"family": family, "given": _plain(author.get("given"))})
    parts = ((found.get("issued") or {}).get("date-parts") or [[None]])[0]
    institution = found.get("institution") or [{}]
    institution = institution[0] if isinstance(institution, list) else institution
    return {
        "title": _plain(found["title"]),
        "title_marked": _marked(found["title"]),
        "authors": authors,
        # A preprint has no journal, and its server is where to find it.
        "journal": (_plain(found.get("container-title")) or _plain(institution.get("name"))
                    or _plain(found.get("publisher"))),
        "volume": _plain(found.get("volume")),
        "pages": _plain(found.get("page")) or _plain(found.get("article-number")),
        "year": int(parts[0]) if parts and str(parts[0]).isdigit() else None,
    }


def checked(details):
    """`details` from somebody else's file, as `look_up` would have written them, or {}."""
    if not isinstance(details, dict) or not _plain(details.get("title")):
        return {}
    authors = details.get("authors")
    year = str(details.get("year") or "")
    return {
        **{key: _plain(details.get(key)) for key in ("title", "journal", "volume", "pages")},
        "title_marked": _marked(details.get("title_marked") or details.get("title")),
        "authors": [{"family": _plain(author.get("family")), "given": _plain(author.get("given"))}
                    for author in (authors if isinstance(authors, list) else [])
                    if isinstance(author, dict) and _plain(author.get("family"))],
        "year": int(year) if year.isdigit() else None,
    }


def missing(experiment):
    """The experiment's DOI publications whose details are not known."""
    return [publication for publication in
            Publication.objects.filter(experiment=experiment, details={}).order_by("id")
            if publication.doi]


def fill(publication):
    """Look one up and keep the answer. Returns whether there was one."""
    details = look_up(publication.doi)
    if details:
        publication.details = details
        publication.save(update_fields=["details"])
    return bool(details)


def request_details(experiment, user=None):
    """Ask for what is missing, in the background. Cannot raise: the DOI is already saved."""
    transaction.on_commit(lambda: _enqueue(experiment, user))


def _enqueue(experiment, user):
    from mutint_bibliome import tasks
    from mutint_jobs import jobs

    try:
        if missing(experiment):
            jobs.enqueue(tasks.look_up_publications, experiment.id, user=user,
                         component="mutint-core", experiment=experiment,
                         label="Look up publications at doi.org")
    except Exception:
        logger.exception("could not queue the publications of experiment %s", experiment.id)
