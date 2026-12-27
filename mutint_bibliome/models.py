import re

from django.db import models
from django.utils.html import escape
from django.utils.safestring import mark_safe

from mutint_experiment.models import Experiment


class Publication(models.Model):
    """A paper an experiment is described in. See `mutint_bibliome.publication`."""

    url = models.URLField()
    title = models.TextField()
    #: What doi.org says of the paper (`mutint_bibliome.citation.look_up`), or {} when it has
    #: not been asked or knows nothing. Fields rather than a finished citation, so how a
    #: page writes one can change without asking again.
    details = models.JSONField(default=dict, blank=True)
    experiment = models.ForeignKey(Experiment, on_delete=models.DO_NOTHING)

    DOI_URL = "https://doi.org/"

    @property
    def doi(self):
        """The bare DOI when the URL is a doi.org link, else None."""
        if self.url.startswith(self.DOI_URL):
            return self.url[len(self.DOI_URL):]
        return None

    @property
    def title_html(self):
        """The paper's title with the publisher's italics, subscripts and superscripts.

        Everything is escaped and then those tags alone are let back in, and only when each
        one closes: the text came from outside, and an open `<i>` would slant the page.

        Many publishers register no italics. In a title that has none, the experiment's own
        organism is set in them.
        """
        text = escape(self.details.get("title_marked") or "")
        opened, balanced = [], bool(text)
        for closing, tag in re.findall(r"&lt;(/?)(i|sub|sup)&gt;", text):
            if not closing:
                opened.append(tag)
            elif not opened or opened.pop() != tag:
                balanced = False
                break
        if balanced and not opened:
            text = re.sub(r"&lt;(/?)(i|sub|sup)&gt;", r"<\1\2>", text)
        else:
            text = str(escape(self.details.get("title") or ""))
        if "<i>" not in text and self.experiment_id:
            from mutint_import.organism import names_in_prose, wrap_names

            text = wrap_names(text, names_in_prose(self.experiment.organism,
                                                   self.experiment.lineage))
        return mark_safe(text)

    @property
    def author_line(self):
        """`Tenaillon O, Barrick JE, Ribeck N, … Lenski RE`: the first three and the last."""
        names = []
        for author in self.details.get("authors") or []:
            initials = "".join(part[0] for part in re.split(r"[\s.\-]+", author.get("given") or "")
                               if part).upper()
            names.append(("%s %s" % (author["family"], initials)).strip())
        if len(names) > 4:
            return "%s, … %s" % (", ".join(names[:3]), names[-1])
        return ", ".join(names)

    @property
    def issue_line(self):
        """What follows the journal's name: ` 536:165–170 (2016)`, as much as is known."""
        volume, pages = self.details.get("volume"), self.details.get("pages")
        year = self.details.get("year")
        where = ":".join(filter(None, (volume, (pages or "").replace("-", "–")
                                       if re.fullmatch(r"\d+-\d+", pages or "") else pages)))
        return " ".join(filter(None, (where, "(%s)" % year if year else "")))

    @property
    def short(self):
        """`Tenaillon et al. 2016`, for a table; the title where the details are not known."""
        families = [author["family"] for author in self.details.get("authors") or []]
        if not families:
            return self.title
        who = families[0] if len(families) == 1 else (
            " & ".join(families) if len(families) == 2 else "%s et al." % families[0])
        return " ".join(filter(None, (who, str(self.details.get("year") or ""))))

    def __str__(self):
        return self.title
