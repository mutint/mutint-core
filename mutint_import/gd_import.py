"""Import breseq GenomeDiff (.gd) mutation entries directly from uploaded files.

This is the one place mutations are stored. It used to be the HTML-free counterpart
to a second, breseq-directory-shaped importer; that one is gone and ``./mutint import``
comes through here too:
the CLI upload path reads a full breseq output directory (``.gd`` + ``index.html``
+ ``summary.html``), while this path takes bare ``.gd`` files dropped in the web
UI and reads everything it needs from the GenomeDiff itself.

Parsing uses the ``genomediff`` package. Each mutation's full parsed record is
stored verbatim in ``MutationCall.supplemental_data["mutint_core"]["genome_diff"]`` so it can
be round-tripped back to a ``.gd`` line for ``gdtools APPLY`` (see ``MutationCall.to_gd_line``).
The ``Mutation`` holds the same record with an indel moved to its rightmost position, which is
what lets samples and callers that placed it differently share one row (see ``allele``).

Imported mutations are attached to the normal experiment hierarchy
(``Experiment -> Population -> Sample -> MutationCall``) so they appear in the existing
mutation tables, stats and dashboards with no extra plumbing. The chain is synthesized from
the A-F-I-R identity parsed from each filename, and nothing else -- there used to be
placeholder `Media`, `Instrument` and `FreezerBox` rows to satisfy required foreign keys
that nothing ever read.
"""

import copy
import logging
import os

from django.db import transaction
from django.db.models import Q

from mutint_experiment.models import (
    Experiment,
    Population,
    Project,
)
from mutint_common.plugin_registry import run_sample_import_hooks
from mutint_import import allele, annotation, identity, incoming
from mutint_import import metadata as sample_metadata
from mutint_import import sniff
from mutint_import.annotate.donor import DONOR_TYPES, donor_description
from mutint_import.gene_annotation import get_annotated_gene_list
from mutint_import import sample_names
from mutint_sample import call_sets, callers, inputs
from mutint_sample.models import (
    CallSet,
    Mutation,
    MutationCall,
    Sample,
    UncalledRegion,
)

from genomediff import GenomeDiff
from genomediff.records import MetadataDict, TYPE_SPECIFIC_FIELDS
from mutint_experiment import accessions, paths

logger = logging.getLogger("mutint_import.gd_import")

# The call set of a breseq run, unless somebody named it.
BRESEQ_SOURCE = callers.BRESEQ


class SeqIdMismatch(Exception):
    """A .gd names a contig the experiment's reference does not have."""


class ReferenceRequired(Exception):
    """The target experiment has no reference genome, and a .gd cannot supply one."""


class NotAGenomeDiff(Exception):
    """A file imported as a .gd declares itself to be some other format."""


def import_gd_files(uploaded_files, project_name, experiment_name, owner_name,
                    is_public=False,
                    require_reference=True):
    """Import a batch of dropped ``.gd`` files into a single Experiment.

    ``uploaded_files`` is an iterable of file-like objects each exposing ``.name``
    and ``.read()`` (e.g. Django ``UploadedFile``). Each file's A-F-I-R identity is
    parsed from its filename. Returns a JSON-serializable summary dict.

    A ``.gd`` carries no reference genome, so it cannot establish the reference every
    sample in an experiment shares -- the experiment must already have one, set by dropping a
    GenBank, GFF3 or FASTA on the Import data page. ``require_reference=False`` is for callers that
    manage that invariant themselves.
    """
    from mutint_import.reference_store import has_reference

    context = _prepare_experiment(project_name, experiment_name, owner_name, is_public)
    if require_reference and not has_reference(context["experiment"]):
        raise ReferenceRequired(
            "Experiment %r has no reference genome. A .gd carries none, so add one "
            "(GenBank, GFF3 or FASTA) first, or import a breseq result folder instead."
            % (context["experiment"].name,))

    file_results = []
    total_mutations = 0
    for uploaded in uploaded_files:
        filename = os.path.basename(getattr(uploaded, "name", "") or "unnamed.gd")
        try:
            with transaction.atomic():
                count, warnings = _import_one_file(uploaded, filename, context)
            file_results.append({"file": filename, "mutations": count, "error": None,
                                 "warnings": warnings})
            total_mutations += count
        except Exception as exc:  # one bad file must not poison the batch
            logger.exception("GenomeDiff import failed for %s", filename)
            file_results.append({"file": filename, "mutations": 0, "error": str(exc),
                                 "warnings": []})

    experiment = context["experiment"]
    if total_mutations:
        run_post_processing(experiment)
    accessions.ensure(experiment)

    return {
        "experiment_id": experiment.id,
        "experiment": experiment.name,
        "total_mutations": total_mutations,
        "files": file_results,
    }


def _prepare_experiment(project_name, experiment_name, owner_name, is_public):
    """Get/create the target project and experiment.

    There used to be placeholder `Media`, `Instrument` and `FreezerBox` rows here as well.
    All three were required foreign keys to singleton rows nothing ever read or displayed --
    the instrument's name was the empty string -- so all three are gone, `Media` last, with
    the table.
    """
    from mutint_import.experiments import try_creating_project

    try:
        project = Project.objects.get(name=project_name)
    except Project.DoesNotExist:
        project = try_creating_project(project_name, owner_name, is_public)

    experiment, _ = Experiment.objects.get_or_create(
        name=experiment_name, project=project)
    return {"experiment": experiment}


def prepare_experiment_by_id(experiment_id, user=None):
    """Context for adding to an *existing* experiment, identified by primary key.

    The web paths use this rather than `_prepare_experiment`, whose name-based
    get_or_create can only ever reach one experiment of a given name in a given project --
    and two experiments may legitimately share a name. Keying on the pk is what reaches the
    second one.

    It also avoids `try_creating_project` -> `find_user`, which prompts on stdin and therefore
    cannot run inside a web request.

    `user` is whoever is importing, for the edit history when hand edits are kept.
    """
    experiment = Experiment.objects.get(pk=experiment_id)
    return {"experiment": experiment, "user": user}


def _is_storable(record):
    """Whether a parsed mutation has enough to become a `Mutation` row.

    The parser is lenient now: a line missing positional columns is read as far as it goes,
    with the missing fields set to None, and the problem recorded in `document.parse_errors`.
    That is the right call for reading a file -- one bad line should not cost the other
    hundred -- but such a record cannot be stored: `Mutation.start_position` is NOT NULL, so
    handing it on turns a reported bad line into an IntegrityError that rolls back the whole
    sample. Skipping it here is what makes leniency actually lenient.

    Nothing is lost by the skip: the reason is already in `parse_errors`, which the import
    summary reports per file, so the person who uploaded it is told which line and why.
    """
    return record.get("position", None) is not None and record.get("seq_id", None) is not None


def parse_warnings(document):
    """What the parser could not make sense of, as sentences for the person who uploaded it.

    Non-fatal by construction: the mutations it *could* read are already imported by the time
    anyone sees these. Surfacing them is what stops a truncated line being silently worth
    fewer mutations than the file appears to contain.
    """
    return [str(error) for error in getattr(document, "parse_errors", ())]


def import_warnings(document):
    """Everything to tell the person who dropped this file, once its mutations are written."""
    return (parse_warnings(document) + list(getattr(document, "placement_notes", ()))
            + list(getattr(document, "edit_notes", ())))


def _import_one_file(uploaded, filename, context):
    document = _parse_document(uploaded)
    document.file_name = filename
    sample_name = filename[:-3] if filename.lower().endswith(".gd") else filename
    sample, count, _replaced = import_document_as_sample(
        document, sample_name, context)
    # The sample used to be discarded here. What a bare `.gd` drop was made from is the `.gd`
    # -- and if breseq wrote it, the file itself names the reads it was called from.
    record_document_inputs(sample, document, filename)
    record_document_header(sample, document)
    return count, import_warnings(document)


#: The `Sample.supplemental_data` group holding a `.gd`'s own header, under `mutint_core`.
GD_RECORD = "genome_diff"


def record_document_header(sample, document):
    """Keep the `.gd`'s `#=` header on the sample, so its export can write it back.

    Everything the file said about itself -- `TITLE`, `AUTHOR`, `CREATED`, `COMMAND`, every
    `REFSEQ` and `READSEQ` -- in file order, as `[name, value]` pairs because a key may
    repeat and `MetadataDict.lists` answers every value. The importer reads three of these
    keys into columns and would otherwise discard the rest, which is what left a re-imported
    file with a header of two lines. The VCF path keeps its header the same way
    (`vcf_import.header_record`).

    Only a real `GenomeDiff` has `lists`; the VCF importer's `_AsGenomeDiff` carries a plain
    dict and records its header under its own key, so this is a no-op there. Called after
    the sample exists, like `record_document_inputs`, so a re-import refreshes it.
    """
    metadata = getattr(document, "metadata", None)
    if not hasattr(metadata, "lists"):
        return
    header = [[name, "" if value is None else str(value)]
              for name, values in metadata.lists()
              for value in values]
    keep_with_call_set(sample, document, {GD_RECORD: {"header": header}})


def keep_with_call_set(sample, document, groups):
    """Keep what a file said about itself with the call set it became.

    The sample shows it only while that set leads (`call_sets.keep_details`), so a second
    caller's header does not displace breseq's.
    """
    call_set = getattr(document, "call_set", None)
    if call_set is not None:
        call_sets.keep_details(sample, call_set, None, groups)
        return
    for group, value in groups.items():
        sample.set_record(Sample.COMPONENT, group, value)


def record_document_inputs(sample, document, filename, kind=inputs.KIND_GENOMEDIFF):
    """Record what this sample was made from, preferring what the document itself says.

    breseq names its read files in `#=READSEQ`, so a `.gd` it wrote -- or a folder somebody
    analysed elsewhere and uploaded -- can say what the reads were called rather than only what
    the file was called. Falls back to the file or folder handed in, which is all a `.gd` from
    anywhere else can offer.

    Called after the sample exists, never through `get_or_create(defaults=...)`: those do not
    run for a sample the experiment already holds, and a re-import is exactly when the answer
    changes.
    """
    reads = read_files_named_by(document)
    entries = (inputs.read_entries(reads) if reads
               else [inputs.Input(kind, filename)])
    inputs.record_inputs(sample, entries, call_set=getattr(document, "call_set", None))


def import_document_as_sample(document, sample_name, context, aliases=()):
    """Build the experiment chain for ``sample_name`` and write the document's mutations.

    Shared by the bare-.gd upload, where the sample name comes from the filename, and the
    breseq folder import, where it comes from the sample directory -- so both derive sample
    identity through exactly one rule.

    Returns ``(seq_experiment, mutation_count, replaced)``, where ``replaced`` is how many
    calls went to make room. **One caller's results replace that caller's and nobody else's**:
    importing GATK's onto a sample breseq called leaves breseq's calls as they are, and
    importing breseq's again rewrites them, which is how a corrected run supersedes the one
    before it. `mutint_import.incoming` decides whose results a file is and which call set they
    go to; `document.call_set` is that set afterwards.
    """
    _check_seq_ids(document, context["experiment"], sample_name)

    # Where the sample goes and whose results these are, by the rules `incoming.check` has
    # already asked them of for the whole drop.
    metadata = getattr(document, "metadata", None) or {}
    is_vcf = getattr(document, "records_are_converted", False)
    row, identity, placed_by = incoming.placement(metadata, sample_name, aliases)
    choice = incoming.choose(
        incoming.find_sample(context["experiment"], row, identity, sample_name)[0],
        metadata, is_vcf, row)
    context.setdefault("placements", {})[sample_name] = placed_by

    # The treatment is descriptive rather than placement, so it is read from the header
    # whichever source placed the sample: a CSV row that has no treatment column defers to
    # the file, and a file placed by its name still says what it was grown under.
    header_treatment = sample_metadata.header_treatment(getattr(document, "metadata", None))
    if row is not None and row.treatment is None and header_treatment:
        row = row._replace(treatment=header_treatment)

    if row is not None:
        seq_experiment = _place_by_metadata(context, document, row, sample_name)
    elif identity is None:
        # The name says nothing about where the sample belongs. Give it its own isolate
        # rather than letting every such name collapse onto 1-1-1-1.
        seq_experiment = _get_or_create_autonumbered_chain(
            context, document, sample_name)
    else:
        seq_experiment = _get_or_create_chain(
            context, document, identity.population, identity.time_point, identity.name,
            identity.replicate, sample_name,
            # A label only where the name carries one. `3-30000-1-1` says exactly what the
            # coordinate says, and `label` prefers the description over the
            # computed `A3 F30000 I1-1` -- so filling it for an A-F-I-R sample would
            # relabel every table column with the filename it came from.
            description=(sample_name
                                 if identity.shape == sample_names.SHAPE_TRIPLE else ""))
    if row is None and header_treatment and seq_experiment.treatment != header_treatment:
        seq_experiment.treatment = header_treatment
        seq_experiment.save(update_fields=["treatment"])

    # Imported here because the edit history reads this module's own rules.
    from mutint_curate import history

    experiment = context["experiment"]
    if choice.caller == callers.MANUAL:
        return (seq_experiment,) + _import_by_hand(seq_experiment, document, context)

    before = call_sets.lead_of(seq_experiment)
    call_set, existed = call_sets.write_to(
        seq_experiment, choice.caller, choice.name, version=choice.version,
        primary=choice.primary, file_name=getattr(document, "file_name", "") or sample_name,
        source_name=sample_name, is_clonal=_is_clonal(metadata),
        sequencing=_sequencing(metadata))
    document.call_set = call_set
    leads = call_sets.lead_of(seq_experiment).pk == call_set.pk

    # What somebody did to this set by hand, read before the import takes the rows away.
    keep_edits = existed and incoming.answers().keep_edits
    edits = history.hand_edits(experiment, _as_it_was(call_set, choice)) if keep_edits else []

    going = Q(source=call_set.name)
    if (existed and before is not None and before.pk == call_set.pk and not keep_edits
            and seq_experiment.pk not in context.get("by_hand", ())):
        # Hand-added mutations stand beside the results of the caller that leads, so
        # importing those again replaces both, unless this drop brought them. Another caller's import leaves them alone.
        going |= Q(source=callers.MANUAL)
    if call_set.caller == callers.BRESEQ and call_set.is_primary:
        # From before calls said who made them, when breseq's were most of what there was.
        going |= Q(source__isnull=True)
    going = MutationCall.objects.filter(going, sample=seq_experiment)
    replaced = going.count()
    going.delete()

    count = _database_gd_mutations(seq_experiment, document, experiment, call_set)
    if edits:
        document.edit_notes = history.reapply(
            experiment, context.get("user"), call_set, edits)

    if leads:
        call_sets.follow_lead(seq_experiment, before)
        call_sets.show_files(seq_experiment, call_set)
        if row is not None and row.is_clonal is not None \
                and seq_experiment.is_clonal != row.is_clonal:
            seq_experiment.is_clonal = row.is_clonal
            seq_experiment.save(update_fields=["is_clonal"])
    return seq_experiment, count, replaced


def _import_by_hand(sample, document, context):
    """Write a file of hand-added mutations, which belong to no call set.

    It replaces what was added to the sample by hand before, or with `keep_edits` adds to it.
    """
    call_set = CallSet(sample=sample, name=callers.MANUAL, caller=callers.MANUAL)
    document.call_set = call_set
    context.setdefault("by_hand", set()).add(sample.pk)
    old = MutationCall.objects.filter(sample=sample, source=callers.MANUAL)
    old_ids = list(old.values_list("pk", flat=True))
    keep = incoming.answers().keep_edits
    if not keep:
        old.delete()
    count = _database_gd_mutations(sample, document, context["experiment"], call_set)
    if keep:
        written = (MutationCall.objects.filter(sample=sample, source=callers.MANUAL)
                   .exclude(pk__in=old_ids).values("mutation_id"))
        old_ids = list(MutationCall.objects.filter(pk__in=old_ids, mutation_id__in=written)
                       .values_list("pk", flat=True))
        MutationCall.objects.filter(pk__in=old_ids).delete()
    return count, len(old_ids)


def _as_it_was(call_set, choice):
    """`call_set` with the date of the import being replaced, which edits are counted from."""
    was = copy.copy(call_set)
    was.imported_at = choice.existing.imported_at if choice.existing is not None else None
    return was


def _is_clonal(metadata):
    """breseq marks a polymorphism run with `-p`. That is the *mixed* case, so the stored flag
    is its negation -- the one place in the suite that turns the .gd into polarity."""
    return " -p" not in (metadata.get("COMMAND", "") or "")


def _sequencing(metadata):
    """The `REFSEQ` header names the *genome*, and shares no spelling with `Mutation.seq_id`,
    which is a contig within that genome."""
    return {"date": metadata.get("CREATED", "") or "",
            "reference_genome": metadata.get("REFSEQ", "") or ""}


def _place_by_metadata(context, document, row, sample_name):
    """The chain for a sample whose coordinate a metadata row or a header decided.

    `source_name` stays the input's own name, so a re-import still finds the sample and so
    mutint-breseq's lookup still works; the description is cleared, so the sample's label is
    its coordinate rather than the file it came from.

    Three cases, because a sample imported *before* the metadata existed must not become a
    second sample beside itself:

    - the input was imported before and the coordinate is free (or is its own): the sample
      is **moved** there, and the population it vacated is pruned if empty;
    - the input was imported before and another sample already holds the coordinate: the
      sample is left where it is and the summary says so, rather than two samples silently
      swapping calls;
    - otherwise `get_or_create` on the coordinate, which is what makes a same-metadata
      re-import a no-op and lets a row supersede an existing sample the way a filename
      collision does.
    """
    from mutint_experiment import samples as sample_edits

    experiment = context["experiment"]
    population_name = row.population or UNSPECIFIED_POPULATION
    coordinate = (population_name, row.time_point, row.sample)

    existing = Sample.objects.filter(
        source_name=sample_name, **{paths.to_experiment(): experiment}).first()
    occupant = Sample.objects.filter(
        population__experiment=experiment, population__name=population_name,
        time_point=row.time_point, name=row.sample).first()

    if existing is not None and occupant is not None and occupant.pk != existing.pk:
        current = sample_metadata.current()
        message = ("%s stays at %s: the coordinate %s is already held by %s."
                   % (sample_name,
                      sample_edits.coordinate_str(sample_edits.sample_coordinate(existing)),
                      sample_edits.coordinate_str(coordinate), occupant.source_name))
        if current is not None:
            current.note(message)
        logger.warning(message)
        return existing

    if existing is not None:
        fields = []
        old = None
        if sample_edits.sample_coordinate(existing) != coordinate or existing.description:
            old = existing.population
            existing.population = sample_edits.resolve_population(
                experiment, coordinate, species=old.species, strain=old.strain)
            existing.time_point = row.time_point
            existing.name = row.sample
            existing.description = ""
            fields += ["population", "time_point", "name", "description"]
        if row.is_clonal is not None and existing.is_clonal != row.is_clonal:
            existing.is_clonal = row.is_clonal
            fields.append("is_clonal")
        fields += [field for field in _apply_row_details(existing, row)
                   if field not in fields]
        if fields:
            existing.save(update_fields=fields)
        if old is not None and old.pk != existing.population_id:
            sample_edits.prune_orphans([old])
        return existing

    created = _get_or_create_chain(context, document, population_name, row.time_point,
                                   row.sample, None, sample_name, description="",
                                   is_clonal=row.is_clonal)
    fields = []
    if row.is_clonal is not None and created.is_clonal != row.is_clonal:
        # A row that reused a sample already at the coordinate: `get_or_create`'s defaults
        # did not apply, and the metadata's word still stands.
        created.is_clonal = row.is_clonal
        fields.append("is_clonal")
    fields += _apply_row_details(created, row)
    if fields:
        created.save(update_fields=fields)
    return created


def _apply_row_details(sample, row):
    """Set the description, treatment and flags a metadata row carries; returns the fields
    changed.

    A non-blank description is set; otherwise the placement's own rule stands, which the
    caller has already applied -- a sample placed by metadata is labelled by its coordinate.
    Only the flags the row named are touched: a blank cell has not said the flag is off. The
    treatment follows the flags -- a blank cell leaves it -- since an import is additive and
    the Edit samples page is where a treatment is cleared.
    """
    return apply_sample_details(sample, sample_metadata.details_of(row), save=False)


def apply_sample_details(sample, details, save=True):
    """Set the description, treatment and flags in `details` on `sample`; returns the fields
    changed, saved unless `save=False`.

    `details` is `metadata.details_of`'s dict -- `treatment`, `description`, `flags` -- and
    the rules are the import path's: a non-blank description or treatment is set, a blank one
    leaves what is there, and only the flags named are touched. Public for a component that
    places a sample by another route and applies a row's details when the sample exists;
    mutint-breseq stores them on its run and calls this after the import.
    """
    fields = []
    details = details or {}
    description = (details.get("description") or "").strip()
    if description and sample.description != description:
        sample.description = description
        fields.append("description")
    treatment = (details.get("treatment") or "").strip()
    if treatment and sample.treatment != treatment:
        sample.treatment = treatment
        fields.append("treatment")
    for field, value in (details.get("flags") or {}).items():
        if getattr(sample, field) != value:
            setattr(sample, field, value)
            fields.append(field)
    if fields and save:
        sample.save(update_fields=fields)
    return fields


def _parse_document(uploaded):
    """Parse an uploaded ``.gd`` into a ``genomediff.GenomeDiff``.

    Decodes bytes to text and drops blank lines (a bare newline matches no entry
    pattern, and the parser would report every one of them).

    Read leniently, which is the parser's default: a line it cannot fully make sense of
    lands in ``document.parse_errors`` and the rest of the file still loads. `strict=True`
    would restore the old raise-and-lose-the-file behavior, and is deliberately not used --
    it raises on *any* problem including the field-guard violations breseq's own output
    contains, so it would start refusing files that import cleanly today. The errors are
    reported per file instead; see `parse_warnings`.

    Only mutations are read from the result. GenomeDiff spells a mutation with a
    three-letter code and the parser classifies on that, so evidence (RA, MC, JC,
    CN, UN, SC, PD) and validation entries never reach ``document.mutations``.
    Nothing is filtered out of the text beforehand: reading an entry type the
    parser does not recognize is genomediff's job, and it does not fail a file over
    one -- see the unknown-type handling in its parser.
    """
    raw = uploaded.read()
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    # The mirror of the GenomeDiff check in `reference.detect_format`: a reference genome
    # named `.gd` otherwise reaches the GenomeDiff parser, which reports the first line it
    # cannot match rather than the fact that this is a GenBank and belongs on another type.
    # Only a positively identified other format is refused -- anything the first line does
    # not name is still the parser's to judge.
    kind = sniff.kind_of_text(raw)
    if kind is not None and kind != sniff.KIND_GENOMEDIFF:
        raise NotAGenomeDiff(
            "this is %s, not a GenomeDiff -- import it with the 'Reference genome' type"
            % (sniff.describe(kind),))
    lines = [line for line in raw.splitlines() if line.strip()]
    return GenomeDiff.read(iter(lines))


def read_files_named_by(document):
    """The read files a `.gd` says it was made from, in file order.

    breseq writes one `#=READSEQ` line per read file, which is a better answer than picking
    them out of `#=COMMAND` -- that is a command line, and telling a read file from an option's
    value in one means knowing every breseq flag that takes an argument.

    **Every value, not the last.** The header is multi-valued and `genomediff` kept only the
    final line of a repeated name until `MetadataDict`; a document from anywhere else -- the VCF
    importer hands over a plain dict -- may still answer scalar, so `getlist` is asked for and
    not assumed.
    """
    metadata = getattr(document, "metadata", None) or {}
    if hasattr(metadata, "getlist"):
        return [name for name in metadata.getlist("READSEQ") if name]
    single = metadata.get("READSEQ")
    return [single] if single else []


def _get_or_create_chain(context, document, population_name, time_point,
                         sample_label, replicate, sample_name,
                         description="", is_clonal=None):
    """Synthesize the experiment chain down to a Sample, reading
    reference/date/type hints from the GenomeDiff header (no breseq HTML).

    `population_name` and `sample_label` are text and the other two are integers, which is the
    shape `sample_names.parse_sample_identity` answers in and the shape of the columns.

    **The replicate is part of the label, not a level.** `3-30000-1-1` and `3-30000-1-2` are
    two samples under one flask called `1-1` and `1-2`; they used to be one isolate with two
    replicate rows under it. The suffix is kept even when the replicate is 1, so an A-F-I-R
    name always yields the label the filename spelled -- a conditional would make `1` and
    `1-2` siblings, which reads as two unrelated samples rather than two replicates of one.
    """
    experiment = context["experiment"]
    metadata = document.metadata

    # A metadata row or header that said `sample_type` outranks the command line.
    if is_clonal is None:
        is_clonal = _is_clonal(metadata)

    population, _ = Population.objects.get_or_create(experiment=experiment, name=population_name)
    label = sample_names.sample_label(sample_label, replicate)
    seq_experiment, _ = Sample.objects.get_or_create(
        population=population,
        time_point=time_point,
        name=label,
        defaults={
            "source_name": sample_name,
            "is_clonal": is_clonal,
            "supplemental_data": {Sample.COMPONENT: {
                Sample.SEQUENCING: _sequencing(metadata)}},
            # A label to read the sample by, on creation only: `label`
            # prefers it, so `Ara-2_500gen_763A` shows as itself rather than as
            # `AAra-2 F500 I763A`. Not part of the identity -- a sample found by its
            # coordinate keeps whatever description it was given, including a hand-edited
            # one.
            "description": description[:300],
        })
    return seq_experiment


#: Where a sample whose name carries no coordinate is filed. A word rather than a number,
#: because `1` sorted among the real populations and read as one of them.
UNSPECIFIED_POPULATION = "Unspecified"


def _get_or_create_autonumbered_chain(context, document, sample_name):
    """Chain for a sample whose filename carries no identity at all.

    Everything hangs off the `Unspecified` population with **no time point**, and each distinct
    sample gets its own label so the samples stay individually addressable. Re-importing a
    sample must not allocate a second one, so an existing sample of this name is reused.

    **It was population `1`, time point 1**, and both were lies that looked like data: `1` sorts
    among the real populations and reads as one, and a time point of 1 is a point on an axis
    nobody measured -- `mutint-compare` would order such a sample against genuine ones.
    `Sample.time_point` is nullable and `mutint_experiment.ordering.sample_order` already sorts
    a null one first, calling it "a sample with no time point is one nobody has placed yet",
    which is exactly what this is. Nothing migrates: samples already on `1` stay there.
    """
    experiment = context["experiment"]

    existing = incoming.known_as(experiment, sample_name)
    if existing is not None:
        return existing

    metadata = document.metadata
    population, _ = Population.objects.get_or_create(
        experiment=experiment, name=UNSPECIFIED_POPULATION)

    return Sample.objects.create(
        population=population,
        time_point=None,
        name=_next_sample_number(population, None),
        # label() prefers the description, so this is what makes the
        # sample show up as "Ara-1_500gen_762B" rather than a generic "A1 F1 I3".
        description=sample_name[:300],
        is_clonal=_is_clonal(metadata),
        source_name=sample_name,
        supplemental_data={Sample.COMPONENT: {Sample.SEQUENCING: _sequencing(metadata)}})


def _next_sample_number(population, time_point):
    """The next free number at this coordinate, as text.

    Counted in Python rather than by `Max("name")`, which stopped meaning anything when the
    column became text (`mutint_experiment.0008`): `MAX` over strings answers `"9"` for a
    coordinate holding 1..10, and the next sample would collide with 10. Labels that are not
    numbers are skipped rather than counted -- a sample called `763A`, or one called `1-2`,
    says nothing about which numbers are free.

    `time_point` may be None, which is the auto-numbered coordinate: Django turns
    `filter(time_point=None)` into `IS NULL`, so the unplaced samples are counted among
    themselves rather than against a time point of 1.

    It took a `TimePoint` row and takes the pair that replaced it. Same question either way:
    the coordinate is what a name has to be unique within.
    """
    numbers = [int(value) for value
               in Sample.objects.filter(population=population, time_point=time_point)
                                .values_list("name", flat=True)
               if str(value).isdigit()]
    return str(max(numbers, default=0) + 1)


def _check_seq_ids(document, experiment, sample_name):
    """Refuse a .gd whose contigs are not the experiment's reference.

    Nothing checked this before, which is how an experiment ended up holding
    mutations on `REL606` while its own reference was stored as `REL606.6`. The
    annotator then quietly skipped every record whose seq_id it could not resolve,
    so the failure showed up as missing annotation rather than as a rejected
    import.

    Matched exactly, with no version-suffix trimming -- see
    ``reference_store.known_seq_ids`` for why MutInt does not follow breseq here.
    An experiment with no reference yet is not checked: a .gd cannot establish one,
    and ``import_gd_files`` already refuses that case earlier with a better message.
    """
    from mutint_import.reference_store import known_seq_ids

    known = known_seq_ids(experiment)
    if not known:
        return

    found = {
        str(record.attributes.get("seq_id"))
        for record in document.mutations
        if record.attributes.get("seq_id")
    }
    unknown = sorted(found - known)
    if unknown:
        raise SeqIdMismatch(
            "%s names %s, which is not this experiment's reference (%s). The same "
            "genome under a different name has to be renamed to match -- upload that "
            "reference on the Import data page, or ask an administrator to rename the "
            "contigs -- and a different genome belongs in its own experiment."
            % (sample_name, ", ".join(unknown), ", ".join(sorted(known))))


def _database_gd_mutations(seq_experiment, document, experiment=None, call_set=None):
    """Create Mutation + MutationCall rows from the parsed mutations.

    Writes one call set, whose earlier calls the caller has cleared (`breseq`'s are cleared
    here when none is named). Mutations are deduplicated per experiment, by
    allele key where the experiment uses them (`identity`), and that shared row is all that
    links one caller's call to another's.

    When the experiment has a reference, the records are annotated first, so gene,
    codon and amino-acid fields come from the reference rather than from whatever
    the .gd happened to carry. A .gd dropped before any reference simply imports
    unannotated; `./mutint reannotate` fills it in once one arrives."""
    if call_set is None:
        call_set, _existed = call_sets.write_to(seq_experiment, callers.BRESEQ)
        document.call_set = call_set
        MutationCall.objects.filter(sample=seq_experiment, source=call_set.name).delete()

    records = [record for record in document.mutations if _is_storable(record)]
    # What else each call keeps, by group: the VCF line it came from.
    kept_with = {id(record): groups for record, groups in
                 zip(document.mutations, getattr(document, "call_records", ()))}
    verbatim = [{
        "type": record.type,
        "id": record.id,
        "parent_ids": record.parent_ids,
        **dict(record.attributes),
    } for record in records]

    # After the sample's own calls are gone, so re-importing the only sample of an experiment
    # loaded before keys existed moves it to them.
    references = identity.references_for_keys(experiment)
    if references is None:
        placements = [(entry, None) for entry in verbatim]
    else:
        placements = allele.place_all(verbatim, identity.sequence_of(references))

    # Annotate copies: to_gd_line() splats every key of a stored record onto the line it emits
    # for gdtools APPLY. The placed ones, because the annotation describes the Mutation.
    annotated = [dict(placed) for placed, _ in placements]
    if experiment is not None:
        annotation.annotate_records(annotated, experiment)

    if getattr(document, "records_are_converted", False):
        # Nobody wrote these as GenomeDiff, so the calls take breseq's placement as well.
        verbatim = [placed for placed, _ in placements]

    mutation_calls = []
    row_ids = {}
    for record, written, (genome_diff, allele_key), annotated_record in zip(
            records, verbatim, placements, annotated):
        attributes = genome_diff
        gene_list = get_annotated_gene_list(
            annotated_record.get("gene_name") or attributes.get("gene_name"),
            annotated_record.get("gene_product") or attributes.get("gene_product"))
        gene_str = ", ".join(gene_list)

        mutation, created = identity.find_or_create(
            experiment,
            {
                "allele_key": allele_key,
                # The record's `position` is the mutation's start; `mutation_interval`
                # returns exactly this for every type we store, so there is nothing to
                # derive and the column can be NOT NULL from creation.
                "start_position": attributes.get("position"),
                "seq_id": attributes.get("seq_id"),
                "mutation_type": genome_diff["type"],
                "feature_length": attributes.get("size"),
                "sequence_change": synthesize_sequence_change(genome_diff)[:200],
                "gene": gene_str,
            },
            defaults={
                "supplemental_data": Mutation.genome_diff_container(genome_diff),
                "product": attributes.get("gene_product") or "",
                "protein_change": "",
            })
        if not created and not mutation.genome_diff:
            # Backfill a pre-existing (e.g. CLI-imported) row so it becomes APPLY-complete.
            # Through `set_record`, which merges: the row may already carry another
            # component's import record, and a blind assignment would drop it.
            mutation.set_record(Mutation.COMPONENT, Mutation.GENOME_DIFF, genome_diff)
        annotation.apply_to(mutation, annotated_record)
        row_ids[str(record.id)] = mutation.pk

        mutation_calls.append(MutationCall(
            sample=seq_experiment,
            mutation=mutation,
            present=True,
            source=call_set.name,
            frequency=_coerce_frequency(attributes.get("frequency")),
            supplemental_data=Mutation.genome_diff_container(written)))
        for group, value in (kept_with.get(id(record)) or {}).items():
            mutation_calls[-1].set_record(MutationCall.COMPONENT, group, value, save=False)

    _record_links(records, mutation_calls, row_ids)
    document.placement_notes = _placement_notes(mutation_calls)
    MutationCall.objects.bulk_create(mutation_calls)
    if call_set.caller == callers.BRESEQ and not getattr(
            document, "records_are_converted", False):
        # Only a breseq `.gd` says where it could not call. Another caller's file saying
        # nothing about it is not a statement that everything was covered.
        _database_uncalled_regions(seq_experiment, document, call_set)
    # Whatever else a component wants out of this document -- the evidence no mutation
    # accounts for, say -- it reads here, from the one parse, after the calls are written.
    run_sample_import_hooks(seq_experiment, document)
    return len(mutation_calls)


#: The `MutationCall.supplemental_data` group holding a call's `before` and `within`, as
#: `{key: {"targets": [mutation pk, ...], "rest": ":<copy>"}}`. `targets` is every row the
#: entry it names has been in this sample, oldest first: an edit can move that entry onto
#: another row and a restore can move it back.
LINKS_RECORD = "gd_links"

#: The keys whose value names another entry of the same file, as `<id>` or `<id>:<rest>`.
#: Mirrors breseq's `gd_keys_with_ids`.
LINK_KEYS = ("before", "within")


def _placement_notes(calls):
    """A sentence naming each indel that shares a row with one written at another position.

    Usually two callers' habits, and what placing them is for. But a person can write one
    deletion at two positions to say it happened twice, and nothing in the file tells the two
    apart unless they marked it -- so what was joined is said, with how to undo it.

    `calls` are this sample's, not yet written. A moved one is named whenever its row holds
    another spelling; one that was not moved, only when it is the first to disagree, so an
    ordinary sample is not listed against every one that came before it.
    """
    written = {}
    for call in calls:
        if call.mutation.mutation_type in allele.SEQUENCE_TYPES and call.mutation.allele_key:
            written.setdefault(call.mutation_id, []).append(call)
    record = "supplemental_data__%s__%s__" % (Mutation.COMPONENT, Mutation.GENOME_DIFF)
    others = {}
    for pk, kind, position, size in (
            MutationCall.objects.filter(mutation_id__in=written)
            .values_list("mutation_id", record + "type", record + "position", record + "size")
            .order_by().distinct()):
        if kind:   # a call typed by hand has no record of its own
            others.setdefault(pk, set()).add(
                allele.spelling({"type": kind, "position": position, "size": size}))

    joined = []
    for pk, mine in written.items():
        mutation = mine[0].mutation
        placed = allele.spelling(mutation.genome_diff)
        before = others.get(pk, set())
        for call in mine:
            own = allele.spelling(call.genome_diff)
            rest = before | {allele.spelling(c.genome_diff) for c in mine}
            if rest == {own} or (own == placed and placed in before):
                continue
            if own == placed and len(mine) > 1:
                continue   # its other line in this file says it
            # Always the one off the standard position, which may be in an earlier file:
            # marking the other changes nothing.
            for kind, position, _size in (
                    [own] if own != placed else sorted(before - {placed}, key=str)):
                joined.append("%s %s:%s (same as %s)" % (
                    kind, mutation.seq_id, position, mutation.start_position))
    if not joined:
        return []
    return ["Written at two positions and stored as one mutation: %s. To keep one separate, "
            "add no_normalize=1 to the line at the first position and import that file again."
            % ", ".join(joined)]


def _record_links(records, mutation_calls, row_ids):
    """Keep what each call's `before` and `within` point at, as mutation rows.

    An export numbers its lines by row, so the id in the file means nothing there, and gdtools
    refuses a file whose `before` names no entry. On the call rather than the mutation: ids
    belong to one file, and the mutation's record is whichever file wrote it first. An id the
    file does not contain is not kept, and exports as it was written.
    """
    for record, call in zip(records, mutation_calls):
        links = {}
        for key in LINK_KEYS:
            target, colon, rest = str(record.attributes.get(key) or "").partition(":")
            if target in row_ids:
                links[key] = {"targets": [row_ids[target]], "rest": colon + rest}
        if links:
            call.set_record(MutationCall.COMPONENT, LINKS_RECORD, links, save=False)


def _line_ids(calls):
    """`(id per call, {mutation pk: [ids]})` for one exported file.

    A line's id is its mutation's pk, which names the row it came from. A caller can write one
    mutation twice in a sample -- an AMP inside an identical AMP -- and
    breseq's reader refuses a file whose ids repeat, so the later ones are numbered past
    every pk in the file.
    """
    ids, by_mutation = [], {}
    spare = max((call.mutation_id for call in calls), default=0)
    for call in calls:
        if call.mutation_id in by_mutation:
            spare += 1
            line_id = spare
        else:
            line_id = call.mutation_id
        ids.append(line_id)
        by_mutation.setdefault(call.mutation_id, []).append(line_id)
    return ids, by_mutation


def _export_links(call, line_id, lines_of):
    """`{key: value or None}` for `to_gd_line`: None drops the key, because the mutation it
    named is no longer in this sample and there is nothing left to be ordered against."""
    links = {}
    for key, link in call.record(LINKS_RECORD).items():
        target = None
        for pk in reversed(link["targets"]):
            # Never the line itself, when what it names is another call of the same mutation.
            others = [other for other in lines_of.get(pk, ()) if other != line_id]
            if others:
                target = others[0]
                break
        links[key] = None if target is None else "%d%s" % (target, link["rest"])
    return links


def _written_position(call):
    """Where this call's caller put it, which is the order its file was in."""
    try:
        return int(call.genome_diff.get("position"))
    except (TypeError, ValueError):
        return call.mutation.start_position


def repoint_links(moves):
    """Follow entries that now sit on another row: `moves` is `[(sample_id, old, new), ...]`."""
    by_sample = {}
    for sample_id, old, new in moves:
        if old and new and old != new:
            by_sample.setdefault(sample_id, []).append((old, new))
    if not by_sample:
        return
    calls = MutationCall.objects.filter(**{
        "sample_id__in": list(by_sample),
        "supplemental_data__%s__has_key" % MutationCall.COMPONENT: LINKS_RECORD})
    for call in calls:
        links = {key: dict(link) for key, link in call.record(LINKS_RECORD).items()}
        changed = False
        for link in links.values():
            for old, new in by_sample[call.sample_id]:
                if old in link["targets"]:
                    link["targets"] = [pk for pk in link["targets"] if pk != new] + [new]
                    changed = True
        if changed:
            call.set_record(MutationCall.COMPONENT, LINKS_RECORD, links)


def _database_uncalled_regions(seq_experiment, document, call_set):
    """Record the regions a .gd's MC (missing coverage) evidence says were not called.

    mutint_stats counts them per sample, and mutint-phylogeny reads them to mark a site
    *ambiguous* rather than ancestral -- so a sample missing these does not merely lose a
    number on a page, it starts asserting that mutations are absent where nothing is known.

    Only the breseq-directory CLI path used to write them, so a web-imported sample had
    none; both paths go through here now.
    """
    UncalledRegion.objects.filter(
        Q(source=call_set.name) | Q(source__isnull=True), sample=seq_experiment).delete()
    for record in document.evidence:
        if record.type != "MC":
            continue
        attributes = record.attributes
        # `start`/`end` are integer columns, and genomediff already parses an MC record's
        # as ints -- but it leaves anything it cannot read as the raw string, and a file
        # that hands us one of those must not fail the whole import. The sample keeps its
        # mutations and loses one region, which is the same bargain coverage derivation
        # makes; a region nobody can place is not one worth storing.
        try:
            start, end = int(attributes.get("start")), int(attributes.get("end"))
        except (TypeError, ValueError):
            logger.warning("skipping an MC record with unreadable bounds (%r..%r) in %s",
                           attributes.get("start"), attributes.get("end"),
                           seq_experiment.source_name)
            continue
        UncalledRegion.objects.get_or_create(
            seq_id=attributes.get("seq_id"),
            start=start,
            end=end,
            sample=seq_experiment,
            source=call_set.name)


def export_gd_text(seq_experiment, sources=None, ignored=False):
    """Reconstruct a GenomeDiff (.gd) file for a Sample.

    `sources` names whose calls: one call set's, or `manual`, for that file alone, and several
    for one file merging them. None is everything that counts (`call_sets.exported`). A call
    somebody ignored is left out unless `ignored`.

    The result is a valid ``.gd`` accepted by ``gdtools APPLY`` (resolution of MOB
    ``repeat_name`` / CON/INT ``region`` still requires the reference genbank named
    in ``#=REFSEQ``), and one the importer places where the sample sits now: the header
    is the file's own, replayed, followed by the lines MutInt writes itself. See
    `export_gd_header`.
    """
    export = call_sets.exported(seq_experiment, sources, ignored)
    lines = export_gd_header(seq_experiment, export)
    calls = sorted(export.calls.select_related("mutation").order_by("pk"),
                   key=_written_position)
    line_ids, lines_of = _line_ids(calls)
    for mutation_call, line_id in zip(calls, line_ids):
        gd_line = mutation_call.to_gd_line(entry_id=line_id,
                                           links=_export_links(mutation_call, line_id,
                                                               lines_of))
        if gd_line:
            lines.append(gd_line)
    return "\n".join(lines) + "\n"


#: Header lines the export writes, in this order after the replayed ones.
_SAMPLE_KEY = "SAMPLE"
_POPULATION_KEY = "POPULATION"
_TIME_POINT_KEY = "TIME_POINT"
_SAMPLE_TYPE_KEY = "SAMPLE_TYPE"
_TREATMENT_KEY = "TREATMENT"


def _as_metadata(header):
    """A stored header as the reader gives one, without the lines MutInt writes itself."""
    metadata = MetadataDict()
    for name, value in header:
        if name.lower() not in callers.OWN_KEYS:
            metadata.add(name, value)
    return metadata


def export_gd_header(sample, export=None):
    """The `#=` lines of a sample's `.gd`, as a list without newlines.

    Two parts. **The file's own header replayed**, from what `record_document_header` kept,
    minus `GENOME_DIFF` (written first, once) and minus every key that places a sample --
    anything `metadata.SYNONYMS` knows, so an LTEE file's `#=TIME 30000` cannot contradict a
    sample somebody has since moved. A sample with no stored header (imported before it was
    kept, or from a VCF) gets `REFSEQ` and `CREATED` back from the `sequencing` group, which
    is where the importer put them.

    **Then where the sample sits**, in the spelling `coordinate_from_headers` reads back:
    `SAMPLE`, then `POPULATION` and `TIME_POINT` together or not at all -- the importer
    refuses one without the other, and a sample not placed yet has neither -- then
    `SAMPLE_TYPE clone|population`, then `TREATMENT` when the sample has one. Last, one
    `READSEQ` per read file the sample records, only when the replayed header named none,
    since a header breseq wrote already has them.

    And `CALLER`, where the file would otherwise be taken for another caller's: see
    `call_sets.header_names`.
    """
    export = export or call_sets.exported(sample)
    details = export.details
    stored = details.record(GD_RECORD).get("header") or []
    named = call_sets.header_names(_as_metadata(stored), export)
    lines = ["#=GENOME_DIFF\t1.0"]
    replayed_keys = set()
    for name, value in stored:
        if name == "GENOME_DIFF":
            continue
        if sample_metadata.is_placement_key(name) or name.lower() in callers.OWN_KEYS:
            continue
        replayed_keys.add(name)
        lines.append("#=%s\t%s" % (name, value))
    lines.extend("#=%s\t%s" % line for line in named)
    if not stored:
        sequencing = details.record(Sample.SEQUENCING)
        if sequencing.get("reference_genome"):
            lines.append("#=REFSEQ\t%s" % sequencing["reference_genome"])
        if sequencing.get("date"):
            lines.append("#=CREATED\t%s" % sequencing["date"])

    lines.append("#=%s\t%s" % (_SAMPLE_KEY, sample.name))
    population = sample.population_name
    if sample.time_point is not None and population != UNSPECIFIED_POPULATION:
        lines.append("#=%s\t%s" % (_POPULATION_KEY, population))
        lines.append("#=%s\t%s" % (_TIME_POINT_KEY, format_time_point(sample.time_point)))
    lines.append("#=%s\t%s" % (_SAMPLE_TYPE_KEY,
                                "clone" if sample.is_clonal else "population"))
    if sample.treatment:
        lines.append("#=%s\t%s" % (_TREATMENT_KEY, sample.treatment))
    if "READSEQ" not in replayed_keys:
        for item in details.record(Sample.INPUTS).get("items") or []:
            if item.get("kind") == inputs.KIND_READS and item.get("value"):
                lines.append("#=READSEQ\t%s" % item["value"])
    return lines


def format_time_point(time_point):
    """`500` for `500.0`, `2.5` for `2.5` -- the way a person writes the column."""
    value = float(time_point)
    if value == int(value):
        return "%d" % int(value)
    return "%g" % value


def synthesize_sequence_change(record):
    """Build a short human-readable allele description used for display and, in an
    experiment without allele keys, to match on (the discrete alleles themselves live in
    the stored record).

    `record` is a stored record or a genomediff `Record`. Public because `mutint_curate`
    builds mutations by hand and has to land on the same string this does: a second rule
    would let a hand-entered mutation and a later re-import of the same call become two rows.
    """
    mutation_type = record["type"] if isinstance(record, dict) else record.type

    def field(name, default=None):
        return _plain(record.get(name, default))

    if mutation_type in ("SNP", "INS", "SUB"):
        return str(field("new_seq", ""))
    if mutation_type == "DEL":
        return "del %s bp" % field("size", "?")
    if mutation_type == "MOB":
        sign = "+" if field("strand") == 1 else "-"
        return "%s (%s) +%s bp" % (field("repeat_name", ""), sign, field("duplication_size", 0))
    if mutation_type == "AMP":
        return "%s bp x%s" % (field("size", "?"), field("new_copy_number", "?"))
    if mutation_type == "INV":
        return "inv %s bp" % field("size", "?")
    if mutation_type in DONOR_TYPES:
        return donor_description(record)
    return " ".join(
        str(field(name))
        for name in TYPE_SPECIFIC_FIELDS.get(mutation_type, ())
        if field(name) is not None)


def _plain(value):
    """A parsed number as its own value, independent of how the file spelled it.

    genomediff returns `PreservedInt`/`PreservedFloat` for values whose source text would not
    format back identically -- `size=0042`, `frequency=8.39314286e-01` -- and their `__str__`
    answers that original text. That is right for writing a `.gd` back out and wrong here:
    `sequence_change` is matched on in an experiment without allele keys, so
    formatting from source text would fork one mutation into two rows depending on how each
    file happened to write the number.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    return value


def _coerce_frequency(value):
    """MutationCall.frequency is a float; default clonal 1.0.

    `float(value)` rather than `float(str(value))`: genomediff hands back `PreservedFloat` /
    `PreservedInt` for numbers whose source text would not format back identically, and those
    subclass `float` / `int` -- so this reaches the *parsed* number directly and needs none of
    the detour through source text that `_plain` exists to undo.
    """
    if value is None:
        return 1.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 1.0


def run_post_processing(experiment):
    """Recompute derived data so imported mutations surface everywhere the CLI
    path's do (filters, plugin rebuilds, stats, dashboard).

    Public because re-annotation needs it too: changing a mutation's annotation
    changes what convergence, fixation and the dashboard counts see.

    This was four statements naming four things by hand -- the filter row, the plugin hooks,
    the needle-plot data and the dashboard -- and adding a fifth meant editing this function,
    which is what kept core's derived data reachable only from the import path. The list lives
    in `mutint_common.rebuild_registry` now and this asks for all of it, which is also why
    nothing had to be removed here when the needle plot stopped being stored: a rebuild that
    no longer exists is simply not in the registry to be run.

    Eager, and marked stale first. Eager because an import is already a long operation and
    its whole point is to leave the data queryable, so the Overview should be warm when it
    finishes rather than making its first reader wait. Marked stale first so that a rebuild
    which fails is recorded as still needing to run -- the old code left no trace of that at
    all, and a plugin hook that raised took the whole import down with it."""
    from mutint_common.rebuild_registry import request_rebuild, run_rebuilds

    from mutint_import import organism

    # A results folder brings its own reference, and this is where every import ends.
    organism.fill(experiment)
    request_rebuild(experiment.id, reason='experiment data imported')
    run_rebuilds(experiment.id)
