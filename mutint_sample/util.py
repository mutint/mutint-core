import collections
import mutint_sample.models
from mutint_experiment.ordering import sample_order, sample_sort_key
from mutint_filter.util import filter_mutation_calls
from mutint_common.constants import SAMPLE_TYPE_MIXED
from mutint_experiment import paths

HTML_ECOCYC = """<a href = "https://ecocyc.org/ECOLI/substring-search?type=GENE&object={gene}">{gene}</a>"""


def get_mutation_call_queryset(experiment_id):
    """Every call this experiment holds -- what is *stored*, ancestor and every caller included.

    **Usually not what you want.** An experiment may designate an ancestor, whose mutations
    are the starting line rather than evolution, and a mutation has a call from each caller
    that found it; anything analyzing or summarizing the data wants `get_evolved_call_queryset`
    below, and anything listing it wants `get_counted_call_queryset`. This raw form is for the
    places that mean "what is stored", such as the mutation editor.
    """
    return mutint_sample.models.MutationCall.objects.filter(**{paths.to_experiment_id(paths.FROM_CALL): experiment_id})


def get_counted_call_queryset(experiment_id, view_filter=None):
    """This experiment's calls, one per mutation in each sample, ancestor included.

    What a listing of everything reads. `mutint_sample.merged_calls` says which caller's call
    stands for the others, and takes the reader's `view_filter` for the callers it hides.
    """
    from mutint_sample.merged_calls import counted_calls
    return counted_calls(get_mutation_call_queryset(experiment_id), view_filter)


def get_evolved_call_queryset(experiment_id, view_filter=None):
    """This experiment's calls, one per mutation in each sample, with its designated ancestor
    subtracted.

    The default choice for anything that analyzes or counts. See
    `mutint_experiment/ancestor.py` for what subtraction means and why it is not the reader's
    filter. With no ancestor designated this is `get_counted_call_queryset` exactly.
    """
    from mutint_experiment.ancestor import exclude_ancestry
    return exclude_ancestry(get_counted_call_queryset(experiment_id, view_filter), experiment_id)


def get_all_calls_filtered(experiment_id, *, filter_type=None, view_filter=None,
                           include_ancestral=False):
    """An experiment's calls, through the reader's filter.

    `view_filter` comes from `mutint_filter.view_filter.get_view_filter(request, experiment_id)`
    and is the reader's own; None means unfiltered. It replaced `skip_experiment_filter`, which
    asked to see through a *shared* filter -- a question that stops meaning anything once the
    filter is yours to clear.

    `include_ancestral=True` is for **display only** -- the rows a table draws when the reader
    has asked to see the designated ancestor's mutations (`ancestral_shown`). Nothing is
    subtracted, so the ancestor sample's own calls come along too; `build_matrix` drops those
    for want of a column. Never hand it to anything that derives: the sets, the counts and
    the trees subtract, whatever the reader is looking at.

    A call's `evidence` and `supplemental_data` are left in the database: no table of many
    samples reads them, and reading one here costs a query.
    """
    queryset = (get_counted_call_queryset(experiment_id, view_filter) if include_ancestral
                else get_evolved_call_queryset(experiment_id, view_filter))
    return filter_mutation_calls(queryset.defer("evidence", "supplemental_data"),
                                 filter_type=filter_type, view_filter=view_filter,
                                 across_samples=True)


def calls_for_samples(sample_id_list, experiment_id, view_filter=None):
    """Calls in these samples, one per mutation in each, with the experiment's designated
    ancestor subtracted.

    The entry point for a plugin that derives something. It was `get_all_calls`,
    which did the `filter` half and had no callers left -- mutint-compare, mutint-converge,
    mutint-fixation and mutint-phylogeny had each written that one line out by hand instead.

    That hand-copying is exactly what this fixes. Dropping the ancestor from a *sample* list
    removes its column from a table but leaves its mutations sitting in every other sample --
    and because an ancestral mutation is present in every ALE, convergence would report all of
    them as convergent and fixation all of them as fixed. **The subtraction has to reach the
    derivation, not the render**, the same rule `docs/plugin/filtering.md` states for the
    reader's filter and for the same reason.
    """
    from mutint_experiment.ancestor import exclude_ancestry
    from mutint_sample.merged_calls import counted_calls
    queryset = counted_calls(mutint_sample.models.MutationCall.objects.filter(
        sample_id__in=sample_id_list), view_filter)
    return exclude_ancestry(queryset, experiment_id)


def get_ordered_sample_queryset(experiment_id, population=None, sample_type=None, *,
                               treatment=None, include_ancestor=False):
    """An experiment's samples in A/F/I/R order, without its designated ancestor.

    `treatment` narrows to the samples carrying that label, the way `population` narrows to
    a lineage; the two are orthogonal and a page may pass both. Keyword-only, being the
    newer of the two and for the reason below.

    **The ancestor is excluded by default**, and the few callers that curate rather than
    read pass `include_ancestor=True`: the Edit-samples page and the mutation editor, which
    must still be able to see and change it.

    Defaulting this way round is deliberate, and it is the opposite of what
    `get_mutation_call_queryset` does. The two mistakes are not symmetric. Forgetting to
    opt *in* hides the ancestor from a curation page, which is visible and gets reported the
    same day; forgetting to opt *out* leaves ancestral data in an analysis, which is
    invisible and wrong. It also means mutint-compare, mutint-converge and mutint-fixation need
    no edit here at all.

    Keyword-only: this module already carries a scar from `get_ordered_sample_dict` being
    called with a `request` in the `sample_type` slot, which silently dropped every
    population sample from two plugin pages.
    """
    sample_qryset = mutint_sample.models.Sample.objects.select_related(
        paths.to_experiment()
    ).order_by(*sample_order())
    if experiment_id:
        sample_qryset = sample_qryset.filter(**{paths.to_experiment_id(): experiment_id})
    # `is not None`, not truthiness: the starting strain's ALE is "0"
    # (`common.STARTING_STRAIN_ALE_ID`), which was falsy while this column held integers and
    # so quietly selected every ALE instead of that one.
    if population is not None and population != "":
        sample_qryset = sample_qryset.filter(**{paths.to_population_label(): population})
    if treatment:
        sample_qryset = sample_qryset.filter(**{paths.to_sample_treatment(): treatment})
    if sample_type:
        # Two named filters rather than a computed boolean. `get_sample_type` has already
        # refused anything that is not one of the two, so this is a genuine two-way choice
        # -- it used to be "population, or else clonal", which silently subset the page.
        sample_qryset = sample_qryset.filter(
            **(paths.mixed_filter() if sample_type == SAMPLE_TYPE_MIXED
               else paths.clonal_filter()))
    if not include_ancestor:
        from mutint_experiment.ancestor import exclude_ancestor_samples
        sample_qryset = exclude_ancestor_samples(sample_qryset, experiment_id)
    return sample_qryset


def get_ordered_sample_dict(experiment_id, population=None, sample_type=None,
                           *, treatment=None, include_ancestor=False):
    """An experiment's samples as `{id: Sample}`, in the order their columns should appear.

    `population`, `sample_type` and `treatment` narrow the set; `include_ancestor` keeps the
    designated ancestor, for a page that curates rather than reads. See
    `get_ordered_sample_queryset`, which this wraps.

    It took a `request` too, for a `tag_select` query parameter that showed or hid sample
    columns by their tags. Tagging is gone; the parameter went first, so a caller cannot pass
    one and believe it filtered.
    """
    sample_queryset = get_ordered_sample_queryset(experiment_id, population, sample_type,
                                                treatment=treatment,
                                                include_ancestor=include_ancestor)
    return collections.OrderedDict((sample.id, sample) for sample in sample_queryset)


def get_mutations_from_calls(mutation_calls):
    mut_map = {call.mutation.id: call.mutation for call in mutation_calls}
    return mut_map.values()


def samples_in_calls(mutation_calls):
    """The samples appearing in these calls, `{id: sample}`, in A/F/I/R order.

    **It sorts rather than trusting what it was handed.** The name said "ordered" and nothing
    here did any ordering: the dict came out in first-appearance order, which is A/F/I/R only
    because `filter_mutation_calls` applies `sample_order` two modules away. Its one
    caller is the CSV export, so every exported file's column order rested on an `order_by`
    that carries no comment saying anything depends on it -- and which
    `filtered_mutation_call_queryset` explicitly warns callers to strip before
    aggregating. Sorting here costs nothing on a list already in the right order and makes
    the guarantee local to the function that claims it.

    Still only the samples that *appear*: a sample with no calls left after filtering
    gets no column, where the on-screen table builds its columns from the sample list and so
    keeps an empty one. That difference is left alone -- a CSV of the rows it contains is a
    defensible thing for an export to be -- but it is a difference, not an oversight.
    """
    by_id = {call.sample.id: call.sample
             for call in mutation_calls}
    return collections.OrderedDict(
        (sample.id, sample) for sample in sorted(by_id.values(), key=sample_sort_key))


def get_ecocyc_gene_list(gene_list, is_ecocyc_gene: bool = False):
    url_list = []
    for each in gene_list:
        if each.startswith("<"):
            each = each.split(">")[-1]
        if is_ecocyc_gene:
            url_list.append(HTML_ECOCYC.format(gene=each))
        else:
            url_list.append(each)
    return url_list


def get_ref_sequences():
    return sorted(
        mutint_sample.models.Mutation.objects.exclude(seq_id__isnull=True).exclude(seq_id='')
        .values_list('seq_id', flat=True).distinct()
    )

