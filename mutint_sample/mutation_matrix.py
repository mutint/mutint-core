"""The mutation matrix: mutations down, samples across, drawn the way breseq draws a mutation.

This is what Compare and Search render, and what a plugin renders when it has "a set of
mutation calls" to show. It replaced a builder that
produced positional arrays for a DataTable and a script that located the sample columns by
arithmetic on where the reference column sat -- arithmetic that went stale the first time the
fixed columns changed.

**The descriptive columns are the per-sample table's**, rendered by the same code
(`breseq_report.describe_mutation`, over `mutint_import.annotate.display`), so a mutation looks
the same whether one sample or forty are beside it. Each sample column holds that sample's call:
its frequency as breseq writes it, linked into the genome browser when the sample has reads,
blank when the sample does not carry the mutation. There is no descriptive Freq column, because
in a table with a column per sample every cell already is one.

**Rows are objects, not arrays.** DataTables reads a cell by name (`data: "gene"`,
`data: "samples.3"`), so hiding a column or adding one later moves no index anywhere. The sample
cells are compact -- `{"f": "42.0%", "s": 0.42, "p": true, "u": "..."}` -- because rows x
samples is the whole payload of the page.

What is deliberately not here: curation menus and a `user` argument. The matrix is a
read-only view; whoever wants to change the data has the mutation editor. A sample's flags
(hypermutator, contaminated, low coverage) are shown as badges, because they describe
the column; they are edited on the sample's own page.
"""

import json
from dataclasses import dataclass, field, replace
from typing import Optional

from django.core.exceptions import ObjectDoesNotExist
from django.urls import reverse

from mutint_common.util import get_gene_list
from mutint_sample.breseq_report import GENE_LIST_FIELDS, _frequency, describe_mutation
from mutint_experiment import accessions, caller_policy
from mutint_sample import agreement
from mutint_sample import callers as caller_names
from mutint_sample.flags import flags_of
from mutint_sample.merged_calls import samples_with_results
from mutint_sample.ncbi import verified_contig_names

#: What a present call with no recorded frequency shows -- a hand-added mutation need not
#: claim one. The character itself, not an entity: the cell is set as text by the page.
PRESENT_MARK = "✓"

VERIFIED_TITLE = "Show this position in the NCBI annotation"
UNVERIFIED_TITLE = "This sequence has not been matched to an NCBI record yet"


@dataclass(frozen=True)
class Column:
    """One descriptive column: what the row key is, what the header says, which breseq class
    styles it, and whether it shows before anyone has chosen."""
    key: str
    title: str
    css_class: str
    default_visible: bool = True
    #: What the header cell says, when that is not `title` -- the Curate column's is empty, so
    #: the column is only as wide as its buttons. The Columns menu always names it by `title`.
    header: Optional[str] = None

    @property
    def header_text(self):
        return self.title if self.header is None else self.header


@dataclass(frozen=True)
class SampleColumn:
    id: int
    label: str
    index: int
    bam_stored: bool
    #: The sample's flags (`mutint_sample.flags.Flag`), drawn as badges in the header and menu.
    flags: tuple = ()
    #: Where the sample's header links: its own Mutations page.
    url: str = ""
    #: Which of the header palette's colors the column wears: the same for every sample of
    #: one population (ALE), the next for the next population met, wrapping after PALETTE_SIZE.
    palette: int = 0
    #: The sample's treatment label, or "". Named in the header's tooltip and the Samples
    #: menu; it colors nothing, the palette being the population's.
    treatment: str = ""
    #: Its permanent number, for the header's tooltip; "" where the site shows none.
    accession: str = ""
    #: What the Populations, Time and Sample types tabs hide a column by. On the header as
    #: `data-*` attributes; the script decides, the server only describes.
    #: Which palette color the column wears when the reader colors by treatment: the
    #: experiment's treatments in sorted order, wrapping like `palette`; None for a sample
    #: with no treatment, which then wears a neutral grey.
    treatment_palette: Optional[int] = None
    population_id: Optional[int] = None
    population: str = ""
    time_point: Optional[float] = None
    clonal: bool = True
    #: The callers run on the sample that count, comma-separated, where the table compares them.
    callers: str = ""
    #: Whether nothing that counts was run on it, so its empty column is unknown, not absent.
    no_results: bool = False


@dataclass(frozen=True)
class RowSet:
    """A named subset of the rows, for the Show menu: `key` is what the client filters on,
    `label` what the menu says, `mutation_ids` which mutations belong.

    The matrix annotates each row with the keys of the sets holding it and offers the sets
    in a menu; it does not filter -- the reader chooses, in the browser, with the count and
    the pager describing what is left. What a set *means* is the caller's business: the
    builder is handed ids and asks nothing about how they were chosen.
    """
    key: str
    label: str
    mutation_ids: frozenset

    @property
    def count(self):
        return len(self.mutation_ids)


#: The References menu's choice, per experiment: `<prefix><experiment_id>` -> `{"hidden": [...]}`.
#: The matrix owns the `mutation_matrix.` namespace; the per-sample Mutations page reads and
#: writes this one key too, so hiding a contig on either page hides it on both.
REFERENCES_PREFERENCE_PREFIX = "mutation_matrix.references."

#: The Filter tab's rules, per experiment: `<prefix><experiment_id>` -> `{"rules": [...]}`.
#: Shared with the per-sample Mutations page for the References menu's reason: a rule over
#: the mutations' columns means the same thing on both tables. The shape of a rule is
#: mutint_match_rules.js's business; the server stores and embeds it, and reads nothing.
FILTER_PREFERENCE_PREFIX = "mutation_matrix.filter."


def contig_lengths(reference):
    """`((seq_id, length), ...)` for the stored reference's contigs, in its own order; `()`
    with no reference.

    What the Filter tab's position rule offers: the contigs to choose between, each length
    the placeholder of the upper bound. The name and the length only -- the digests beside
    them in `seq_ids` are identity material and stay out of the page.
    """
    if reference is None:
        return ()
    return tuple((entry.get("id") or "", int(entry.get("length") or 0))
                 for entry in (reference.seq_ids or []) if entry.get("id"))


def reference_names(reference, rows):
    """`(seq_id, ...)` for the References menu: every contig of the stored reference, in
    its own order, mutations on it or not, then any name the rows carry that the reference
    does not, sorted; the rows' names alone, sorted, with no reference (Search).

    Every contig rather than only the ones with rows, because a menu that lists two of a
    reference's four sequences reads as the other two having gone missing, when the truth
    is that nothing was called on them.
    """
    named = [seq_id for seq_id, _ in contig_lengths(reference)]
    extra = sorted({row["seq_id_text"] for row in rows if row["seq_id_text"]} - set(named))
    return tuple(named + extra)


@dataclass(frozen=True)
class ClientSet:
    """A row set the *browser* decides: the Show menu offers it, and a script registered
    under `key` with `window.mutintMatrixSets` computes which rows it holds every time what
    is shown changes. The server sends no ids, because the answer depends on choices the
    reader makes without a round trip -- which samples, which frequencies. Compare's
    Convergent and Fixed are the producers."""
    key: str
    label: str


@dataclass
class MutationMatrix:
    columns: list
    samples: list
    rows: list
    experiment_id: Optional[int] = None
    dom_id: str = "mutation-matrix"
    csv_title: str = "mutations"
    #: The mutation types the rows hold (SNP, DEL, ...), sorted, for the Types menu.
    types: tuple = ()
    #: The reference sequences the rows are on, sorted, for the References menu.
    seq_ids: tuple = ()
    #: Every contig of the experiment's reference with its length, for the Filter tab's
    #: position rule (`contig_lengths`); empty with no experiment, as on Search, where the
    #: pane offers `seq_ids` with no lengths instead.
    seq_lengths: tuple = ()
    #: The `RowSet`s the Show menu offers, each with the count of rows it holds. Empty for a
    #: page with nothing to offer, and then the menu is not rendered.
    sets: tuple = ()
    #: The `ClientSet`s the Show menu offers, counted by the browser.
    client_sets: tuple = ()
    #: `(population_id, name)` in column order, for the Populations tab.
    populations: tuple = ()
    #: The treatment labels the samples carry, sorted, for the Treatments tab; and whether
    #: some sample carries none, which is an entry of its own there.
    treatments: tuple = ()
    has_untreated: bool = False
    #: The distinct time points the samples were taken at, sorted: the Time Points tab's stops.
    time_points: tuple = ()
    #: How many samples have no time point, which the Time Points tab never hides.
    untimed: int = 0
    #: For the Curate menu's "Copy to ancestor": the designated ancestor's sample id, and the
    #: endpoint the copy is posted to. None where there is no ancestor or no Curate column.
    curate_ancestor_id: Optional[int] = None
    curate_copy_apply_url: str = ""
    #: The callers to tell apart (`agreement.described`), where there are several; and where
    #: Ignore and Keep are posted, for a reader who can edit.
    callers: tuple = ()
    review_url: str = ""
    #: The ones a reader may hide, for the Callers tab: `agreement.choices`.
    caller_choices: tuple = ()

    @property
    def offered_callers(self):
        return [choice for choice in self.caller_choices if choice["counts"]]

    @property
    def callers_json(self):
        left_out = {choice["key"] for choice in self.caller_choices if not choice["counts"]}
        return json.dumps([dict(one, counts=one["key"] not in left_out) for one in self.callers])

    @property
    def callers_not_counted(self):
        return caller_policy.sentence([choice["key"] for choice in self.caller_choices
                                       if not choice["counts"]])

    @property
    def offers_sets(self):
        """Whether there is a Show menu, and so a Sets tab: any row set at all."""
        return bool(self.sets or self.client_sets)

    @property
    def offers_time(self):
        """Whether the Time Points tab has anything to choose: two time points at least."""
        return len(self.time_points) > 1

    @property
    def width(self):
        return len(self.columns) + len(self.samples)


#: The class every gene-list column's header and cells carry, and what the script keys the
#: plain-text export of those columns on.
GENE_LIST_CSS_CLASS = "breseq-gene-list"

#: The gene-list fields (`GENE_LIST_FIELDS`) as columns, hidden until asked for: most readers of a
#: mutation table never want them, and they run as long as a deletion is wide. Both tables
#: offer them, after Description. The per-sample table's partial renders their cells hidden and
#: carries this class literally, as the matrix's script does.
GENE_LIST_COLUMNS = tuple(Column(key, title, GENE_LIST_CSS_CLASS, default_visible=False)
                          for key, title, _italic in GENE_LIST_FIELDS)

#: A row's actions -- Edit and Copy, from a small menu -- for a reader who can curate this
#: experiment. First, and with no header so it stays slim; see `build_matrix(curate=)`.
CURATE_COLUMN = Column("curate", "Curate", "breseq-curate", header="")

#: Who found the row's mutation, in any sample shown. Only where several callers were run.
CALLERS_COLUMN = Column("callers", "Callers", "breseq-callers", default_visible=False)

#: breseq's `snp_type`, in its words and the Annotation cell's colours, blank for a non-SNP;
#: `breseq_report.snp_type_cells` writes it and its `_text` twin. Both tables carry it.
SNP_TYPE_COLUMN = Column("snp_type", "SNP type", "breseq-snp-type")

#: The per-sample table's columns, minus Freq. Description is hidden until asked for: it is
#: prose, and the widest column by far.
DESCRIPTIVE = (
    Column("type", "Type", "breseq-evidence"),
    Column("seq_id", "Reference", "breseq-seq-id"),
    Column("position", "Position", "breseq-position"),
    Column("mutation", "Mutation", "breseq-mutation"),
    SNP_TYPE_COLUMN,
    Column("annotation", "Annotation", "breseq-annotation"),
    Column("gene", "Gene", "breseq-gene"),
    Column("description", "Description", "breseq-description", default_visible=False),
) + GENE_LIST_COLUMNS


#: How many colors breseq_table.css defines for `.sample-palette-<n>`.
PALETTE_SIZE = 8


def palette_indexes(population_ids):
    """One palette index per entry: populations in order of first appearance, wrapping.

    The first population met wears the header's own blue, index 0, so an experiment of one
    ALE is uniform and one of several reads as bands. Population ids are unique across
    experiments, so the cross-experiment Search page needs no other rule.
    """
    seen = {}
    return [seen.setdefault(population_id, len(seen)) % PALETTE_SIZE
            for population_id in population_ids]


def experiment_id_of(sample, experiment=None):
    """The experiment given when there is one -- every sample of a per-experiment page shares
    it, and asking each sample costs a query -- and the sample's own otherwise."""
    return experiment.id if experiment is not None else sample.population.experiment_id


def sample_page_url(sample, experiment=None):
    """The sample's own Mutations page."""
    return "/mutations/breseq?experiment_id=%d&sample_id=%d" % (
        experiment_id_of(sample, experiment), sample.id)


def browse_url_for(sample_dict):
    """The default `browse_url`: into the genome browser, when the sample has an alignment.

    Only the breseq-folder importer stores a BAM, so a bare .gd sample has none and gets no
    link -- linking would send the reader to a page explaining the absence.
    """
    page = reverse("browse_mutation")

    def url(call):
        sample = sample_dict.get(call.sample_id)
        if sample is None or not sample.bam_stored:
            return None
        return "%s?mutation_call_id=%d" % (page, call.id)
    return url


def refseq_url_for(experiment=None):
    """The default `refseq_url`: the contig's page in the NCBI viewer, for every contig.

    Verified or not -- an unverified contig's page is where its accession gets recorded, so
    gating the link on verification would hide the one page that does the verifying. What
    verification changes is the title. Resolved once per experiment: Search spans many, so the
    verified set is looked up by the mutation's experiment and cached.
    """
    verified = {}
    if experiment is not None:
        verified[experiment.id] = verified_contig_names(experiment)

    def url(mutation):
        if not mutation.seq_id:
            return None, None
        experiment_id = mutation.experiment_id
        if experiment_id not in verified:
            from mutint_experiment.models import Experiment
            verified[experiment_id] = verified_contig_names(
                Experiment.objects.filter(pk=experiment_id).first())
        title = VERIFIED_TITLE if mutation.seq_id in verified[experiment_id] else UNVERIFIED_TITLE
        return "%s?mutation_id=%d" % (reverse("ncbi_view"), mutation.id), title
    return url


def _sample_cell(call, browse_url):
    text, polymorphic = _frequency(call)
    cell = {"f": text or PRESENT_MARK,
            "s": float(call.frequency) if call.frequency is not None else 1.0,
            "p": polymorphic}
    if call.frequency is None:
        # No recorded frequency: a frequency cutoff never removes it, which is what the
        # server's exclusion does with a NULL, and `s` above is only how it is drawn.
        cell["n"] = True
    url = browse_url(call) if browse_url else None
    if url:
        cell["u"] = url
    return cell


def build_matrix(mutation_calls, sample_dict, *, experiment=None, labels="plain",
                 browse_url=None, refseq_url=None, csv_title="mutations",
                 dom_id="mutation-matrix", sets=(), client_sets=(),
                 ancestral_mutation_ids=frozenset(), curate=False):
    """Lay `mutation_calls` out against the samples in `sample_dict`.

    `sample_dict` is `{sample_id: Sample}` in the order the columns should appear -- what
    `get_ordered_sample_dict` and `samples_in_calls` return. `labels="qualified"` puts the
    experiment's name in front of each sample's, for a page that spans experiments.

    A row is one mutation, and it is included when at least one listed sample carries it
    (`present is True`); a call in a sample that is not a column is ignored, and a call that
    says "looked for and absent" leaves its cell blank. Rows come out ordered by reference
    then position, the order breseq's own report uses, and that is the order they are shown
    in: the table does not sort. Two at one position are in the order they were stored.

    `browse_url(call)` and `refseq_url(mutation)` -> `(url, title)` may be replaced; the
    defaults are `browse_url_for` and `refseq_url_for`. Each row's `type_url` is derived from
    its sample cells' browse links -- see `_type_url`.

    `sets` is a sequence of `RowSet`s. Each row is annotated with the keys of the sets that
    hold its mutation, and the sets are offered in the Show menu, counted by the rows they
    hold here rather than by the ids handed in: an id no listed sample carries is no row.

    `client_sets` is a sequence of `ClientSet`s, which the browser computes; see that class.

    `curate=True` -- for a reader who can edit the experiment -- puts the Curate column first,
    and gives each row the two places its menu leads: `curate_edit_url`, the mutation's edit
    page with every sample carrying it selected, and `curate_copy_url`, the Copy tab with the
    mutation selected in the first sample, in column order, that carries it. Where the
    experiment designates an ancestor, `curate_copy_source` names that sample as well, so the
    menu can offer "Copy to ancestor" and post the copy directly.

    `ancestral_mutation_ids` marks the rows observed in the experiment's designated ancestor,
    for the script to tint the way the per-sample table tints them -- the same argument
    `build_rows` takes, for the same reason. Display only: the matrix filters nothing and
    asks nothing about why a row is ancestral. A page that wants those rows drawn hands the
    raw calls in and the ids alongside; one that does not hands the evolved calls in and
    nothing here changes.
    """
    palette = palette_indexes(s.population_id for s in sample_dict.values())
    treatment_order = {name: i % PALETTE_SIZE for i, name in enumerate(
        sorted({s.treatment for s in sample_dict.values() if s.treatment}))}
    samples = [SampleColumn(id=sample.id,
                            label=sample.qualified_label if labels == "qualified" else sample.label,
                            index=index, bam_stored=bool(sample.bam_stored),
                            flags=tuple(flags_of(sample)),
                            url=sample_page_url(sample, experiment), palette=palette[index],
                            treatment=sample.treatment or "",
                            accession=accessions.display(sample),
                            treatment_palette=treatment_order.get(sample.treatment),
                            population_id=sample.population_id,
                            population=sample.population_name or "",
                            time_point=sample.time_point,
                            clonal=bool(sample.is_clonal))
               for index, sample in enumerate(sample_dict.values())]
    column_of = {sample.id: sample.index for sample in samples}
    browse_url = browse_url or browse_url_for(sample_dict)
    refseq_url = refseq_url or refseq_url_for(experiment)

    by_mutation = {}
    for call in mutation_calls:
        if call.present is not True or call.sample_id not in column_of:
            continue
        row = by_mutation.get(call.mutation_id)
        if row is None:
            row = _describe(call.mutation, refseq_url, len(samples))
            by_mutation[call.mutation_id] = row
        row["samples"][column_of[call.sample_id]] = _sample_cell(call, browse_url)

    rows = sorted(by_mutation.values(), key=lambda r: (r["seq_id_text"], r["position_sort"], r["id"]))
    for row in rows:
        row["type_url"] = _type_url(row["samples"])
    if sets:
        for row in rows:
            row["sets"] = [s.key for s in sets if row["id"] in s.mutation_ids]
        sets = tuple(RowSet(s.key, s.label, frozenset(s.mutation_ids & by_mutation.keys()))
                     for s in sets)
    if ancestral_mutation_ids:
        for row in rows:
            row["ancestral"] = row["id"] in ancestral_mutation_ids
    if curate and experiment is not None:
        edit_url, copy_url = reverse("mutation_edit"), reverse("mutation_copy")
        for row in rows:
            row["curate_edit_url"] = "%s?experiment_id=%d&mutation_id=%d" % (
                edit_url, experiment.id, row["id"])
            first = next((samples[i].id for i, cell in enumerate(row["samples"]) if cell), None)
            if first is not None:
                row["curate_copy_source"] = first
                row["curate_copy_url"] = "%s?experiment_id=%d&source_sample_id=%d&mutation_id=%d" % (
                    copy_url, experiment.id, first, row["id"])
    samples, callers, caller_choices = _add_callers(rows, samples, sample_dict, experiment)
    populations = []
    for sample in samples:
        if (sample.population_id, sample.population) not in populations:
            populations.append((sample.population_id, sample.population))
    curating = curate and experiment is not None
    columns = ([CURATE_COLUMN] if curating else []) + list(DESCRIPTIVE) + (
        [CALLERS_COLUMN] if callers else [])
    reference = None
    if experiment is not None:
        try:
            reference = experiment.reference
        except ObjectDoesNotExist:
            reference = None
    seq_lengths = contig_lengths(reference)
    return MutationMatrix(columns=columns, samples=samples, rows=rows,
                          experiment_id=experiment.id if experiment is not None else None,
                          dom_id=dom_id, csv_title=csv_title,
                          types=tuple(sorted({row["type"] for row in rows if row["type"]})),
                          seq_ids=reference_names(reference, rows),
                          seq_lengths=seq_lengths,
                          sets=sets, client_sets=tuple(client_sets),
                          populations=tuple(populations),
                          treatments=tuple(sorted({s.treatment for s in samples if s.treatment})),
                          has_untreated=any(not s.treatment for s in samples),
                          time_points=tuple(sorted({s.time_point for s in samples
                                                    if s.time_point is not None})),
                          untimed=sum(1 for s in samples if s.time_point is None),
                          curate_ancestor_id=experiment.ancestor_id if curating else None,
                          curate_copy_apply_url=reverse("mutation_copy_apply") if curating else "",
                          callers=tuple(callers), caller_choices=tuple(caller_choices),
                          review_url=reverse("mutation_review_apply")
                          if curating and callers else "")


def _add_callers(rows, samples, sample_dict, experiment):
    """Say who reported what, where there are several callers to tell apart.

    Each cell gets `c`, what every caller reported there (`agreement.said`), and each row
    `able`, the callers that could have reported it, and `callers`, those that did, in words.
    The script makes the marks, since it is what knows whom the reader is hiding.

    On a page of one experiment every cell has them, so that a caller can be hidden there; on
    one that spans experiments, only the samples several callers were run on.

    Returns `(samples, the callers, those a reader may hide)`; with one caller, nothing is
    added.
    """
    blank = {sample.id for sample in samples} - {
        samples[i].id for row in rows for i, cell in enumerate(row["samples"]) if cell}
    if blank:
        blank -= samples_with_results(blank)
        samples = [replace(sample, no_results=sample.id in blank) for sample in samples]
    run = agreement.callers_run(sample_dict)
    if experiment is not None:
        choices = agreement.choices(experiment.id)
        compared = set(sample_dict) if choices else set()
    else:
        choices, compared = [], {sample_id for sample_id, keys in run.items() if len(keys) > 1}
    if not compared:
        for row in rows:
            del row["_length"], row["_change"]
        return samples, [], []
    left_out = agreement.left_out_by_sample(sample_dict.values())
    said = agreement.said(compared, [row["id"] for row in rows], left_out)
    seen = {key for sample_id in compared for key in run.get(sample_id, ())}
    index_of = {sample.index: sample.id for sample in samples}
    for row in rows:
        found = set()
        for index, cell in enumerate(row["samples"]):
            words = said.get((index_of[index], row["id"])) if cell else None
            if words:
                cell["c"] = words
                found.update(word[0] for word in words
                             if word[4] in ("", agreement.KEPT))
        seen |= found
        row["callers"] = ", ".join(caller_names.label(key) for key in agreement.order(found))
        row["able"] = agreement.able_to_report(
            sorted(seen), row["type"], row.pop("_length"), row.pop("_change"))
    samples = [replace(sample, callers=",".join(
        key for key in run.get(sample.id, ()) if key not in left_out.get(sample.id, ())))
        if sample.id in compared else sample for sample in samples]
    return samples, agreement.described(agreement.order(seen | {
        choice["key"] for choice in choices})), choices


def _type_url(cells):
    """Where a row's Type cell links: the genome browser at the first linked sample cell,
    asked to show every sample carrying the mutation rather than that one alone.

    The row is a mutation rather than one sample's call, so the browser opens on all of them;
    it still has to open *at* a sample, and the leftmost with reads is as good as any. Taken
    from the cell's own URL, so a caller's `browse_url` is honoured. None when no carrying
    sample has reads -- the per-sample table's Type cell is plain text in that case too.
    """
    for cell in cells:
        if cell and cell.get("u"):
            url = cell["u"]
            return url + ("&" if "?" in url else "?") + "samples=mutant"
    return None


def _describe(mutation, refseq_url, width):
    row = describe_mutation(mutation)
    url, title = refseq_url(mutation) if refseq_url else (None, None)
    row.update({
        "id": mutation.id,
        "type": mutation.mutation_type or "",
        "seq_id_text": mutation.seq_id or "",
        "seq_id_url": url,
        "seq_id_title": title,
        "position_sort": mutation.start_position,
        # The gene names as the reader's filter splits them -- `get_gene_list`, unstripped,
        # empties included -- so the browser applies the ignored-gene rule exactly as
        # `mutint_filter.util.gene_is_filtered` does, and a row set can count genes.
        "genes": get_gene_list(mutation.gene) if mutation.gene is not None else [],
        "samples": [None] * width,
        # Taken out again below: how long it is decides who could have reported it.
        "_length": mutation.feature_length,
        "_change": mutation.sequence_change,
    })
    return row
