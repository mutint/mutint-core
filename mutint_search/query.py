"""What a search asks for, read from its address, and the calls that answer it.

Every field is optional, so a link needs only the ones it uses. Whatever is asked, the answer is
limited to the live experiments this reader can open: `calls` applies that itself, and nothing in
the address can lift it.
"""

import functools
import operator

from django.db.models import Q

from mutint_experiment import categories, paths
from mutint_experiment.ancestor import exclude_all_ancestry
from mutint_experiment.utils import get_all_user_exps
from mutint_sample.merged_calls import counted_calls
from mutint_sample.models import MutationCall

MUTATION_TYPES = [("SNP", "Base substitution"), ("SUB", "Multiple-base substitution"),
                  ("INS", "Insertion"), ("DEL", "Deletion"), ("MOB", "Mobile element insertion"),
                  ("AMP", "Amplification"), ("CON", "Gene conversion"), ("INV", "Inversion"),
                  ("INT", "Integration")]

FIELDS = ("gene", "project", "category", "mut_type", "ref_seq", "strain",
          "min_freq", "max_freq", "min_pos", "max_pos")


class SearchError(ValueError):
    """The search cannot be run; the message says why."""


def _number(text, kind, what):
    try:
        return kind(text.replace(",", ""))
    except ValueError:
        raise SearchError("%s has to be a number." % what)


def gene_terms(text):
    """`(wanted, unwanted)` lookups for the gene box: `thrA`, `thr*`, `*A`, and `-` to leave out.

    Any case. A plain word matches anywhere in the gene, so `atp` finds atpA and atpB, and also
    finds a deletion with atpA in its list of genes.
    """
    wanted, unwanted = [], []
    for word in text.replace(",", " ").split():
        terms = unwanted if word.startswith("-") else wanted
        word = word.lstrip("-")
        if word.endswith("*"):
            how, word = "istartswith", word.rstrip("*")
        elif word.startswith("*"):
            how, word = "iendswith", word.lstrip("*")
        else:
            how = "icontains"
        if word:
            terms.append(Q(**{"mutation__gene__" + how: word}))
    return wanted, unwanted


class Search:
    """One search: `values` for the form, `active` for its labels, and `calls()`."""

    def __init__(self, params, user):
        self.user = user
        self.values = {field: (params.get(field) or "").strip() for field in FIELDS}
        self.experiments = get_all_user_exps(user)

    def __bool__(self):
        return any(self.values.values())

    def query(self, without=()):
        """The search as an address, without the fields named."""
        from django.http import QueryDict
        params = QueryDict(mutable=True)
        for field, value in self.values.items():
            if value and field not in without:
                params[field] = value
        return params.urlencode()

    def active(self):
        """`[{"text", "query"}]`: each filter in use besides the gene box, and the search without
        it."""
        v = self.values
        project = self.experiments.filter(
            project_id=v["project"]).values_list("project__name", flat=True).first() \
            if v["project"].isdigit() else None
        category = categories.find(v["category"])
        found = [("Project", project or v["project"], ("project",)),
                 ("Category", category.name if category else v["category"], ("category",)),
                 ("Type", dict(MUTATION_TYPES).get(v["mut_type"].upper(), v["mut_type"]),
                  ("mut_type",)),
                 ("Reference", v["ref_seq"], ("ref_seq",)),
                 ("Strain", v["strain"], ("strain",)),
                 ("Frequency", self._range("min_freq", "max_freq"), ("min_freq", "max_freq")),
                 ("Position", self._range("min_pos", "max_pos"), ("min_pos", "max_pos"))]
        return [{"text": "%s: %s" % (name, value), "query": self.query(without=fields)}
                for name, value, fields in found if value]

    def _range(self, low, high):
        low, high = self.values[low], self.values[high]
        if low and high:
            return "%s to %s" % (low, high)
        return "at least %s" % low if low else "at most %s" % high if high else ""

    def _bounds(self, low, high, kind, what):
        bounds = [_number(self.values[name], kind, what) if self.values[name] else None
                  for name in (low, high)]
        if None not in bounds and bounds[0] > bounds[1]:
            raise SearchError("%s: the first number is larger than the second." % what)
        return bounds

    def calls(self, experiment_id=None):
        """One call per sample and mutation found, as a queryset. Raises `SearchError`."""
        v = self.values
        experiments = self.experiments
        if experiment_id is not None:
            experiments = experiments.filter(pk=experiment_id)
        if v["project"]:
            experiments = experiments.filter(project_id=_number(v["project"], int, "Project"))
        if v["category"]:
            category = categories.find(v["category"])
            if category is None:
                raise SearchError("There is no study category %s." % v["category"])
            experiments = experiments.filter(categories=category)
        asked = Q(**{paths.to_experiment(paths.FROM_CALL, "in"): experiments.order_by()})

        wanted, unwanted = gene_terms(v["gene"])
        if wanted:
            asked &= functools.reduce(operator.or_, wanted)
        if v["mut_type"]:
            asked &= Q(mutation__mutation_type=v["mut_type"].upper())
        if v["ref_seq"]:
            asked &= Q(mutation__seq_id=v["ref_seq"])
        if v["strain"]:
            asked &= Q(**{paths.to_population(paths.FROM_CALL, "strain"): v["strain"]})
        low, high = self._bounds("min_pos", "max_pos", int, "Position")
        if low is not None:
            asked &= Q(mutation__start_position__gte=low)
        if high is not None:
            asked &= Q(mutation__start_position__lte=high)

        calls = MutationCall.objects.filter(asked)
        if unwanted:
            calls = calls.exclude(functools.reduce(operator.or_, unwanted))
        # The merge, then the frequency: the cutoff is asked of the frequency the page shows, not
        # of each caller's.
        calls = counted_calls(calls).filter(present=True)
        low, high = self._bounds("min_freq", "max_freq", float, "Frequency")
        if low is not None:
            calls = calls.filter(frequency__gte=low)
        if high is not None:
            calls = calls.filter(frequency__lte=high)
        # A designated ancestor's mutations are left out, as every experiment page leaves them.
        return exclude_all_ancestry(calls)
