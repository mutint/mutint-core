"""Annotating imported mutations against an experiment's own reference.

This is the database-aware glue; `mutint_import.annotate` itself knows nothing about
Django. An import path hands over the GD records it just parsed, and gets back
mutations carrying the same gene, codon and amino-acid fields `gdtools ANNOTATE`
would have written.

Annotation reads the experiment's stored reference -- the same canonical GFF3 the
store hashes and igv.js draws. It is written in breseq's own dialect precisely so
one artifact can serve all three; see `mutint_import.reference.normalize_reference`.

Annotation is deliberately **additive**. It fills the columns that were empty
(`protein_change` has always been ""), and never rewrites `sequence_change`,
which `gd_import` uses as part of the mutation dedup key.
"""

import logging
import os

from django.db import transaction

from mutint_import import reference_store
from mutint_import.annotate.annotator import ANNOTATION_KEYS, annotate_mutations
from mutint_import.annotate.display import (
    add_html_fields,
    gene_list_names,
    text_mutation_annotation,
)
from mutint_import.annotate.loader import UnsupportedReferenceFormat, load_reference
from mutint_import.gene_annotation import get_annotated_gene_list

logger = logging.getLogger(__name__)


class ReferenceUnavailable(Exception):
    """The experiment has no reference that can be read back and annotated against."""

# Promoted to real columns because they are filtered, counted or sorted on.
# They are also left in the `annotation` blob, so that blob stays self-describing
# and rendering is a plain dict merge rather than a column-by-column rebuild.
PROMOTED_COLUMNS = ('snp_type', 'mutation_category', 'gene_name', 'locus_tag')
# `start_position` is deliberately absent: it is set at creation from the record's own
# `position` and is part of `MUTATION_KEY_FIELDS`, so re-annotation must not rewrite it.
# `mutation_interval` computes the identical value, which is what makes leaving it out safe.
POSITION_COLUMNS = (('end_position', 'position_end'),)

_reference_cache = {}


def clear_cache():
    """Drop memoised reference sequences. For tests and for reannotate."""
    _reference_cache.clear()


def reference_sequences_for(experiment):
    """Parsed reference for `experiment`, or None if it has none stored.

    Memoised per process: parsing a bacterial genome takes a couple of seconds and
    every sample in an import annotates against the same reference.
    """
    path = reference_store.annotation_reference_path(experiment.id)
    if not path:
        return None

    key = (experiment.id, os.path.getmtime(path))
    if key not in _reference_cache:
        try:
            _reference_cache[key] = load_reference(path)
        except (UnsupportedReferenceFormat, ValueError) as error:
            logger.warning("cannot annotate experiment %s: %s", experiment.id, error)
            return None
    return _reference_cache[key]


def annotate_records(records, experiment):
    """Annotate parsed GD records in place. Returns True if annotation happened.

    Returns False -- rather than raising -- when the experiment has no usable
    reference. Import paths on this codebase accept bare .gd files that may
    arrive before any reference does, so a missing reference means "not annotated
    yet", not "this import is invalid". `reannotate` fills them in later.
    """
    if not records:
        return False
    references = reference_sequences_for(experiment)
    if references is None:
        return False
    return annotate_records_with(records, references, experiment.id)


def annotate_records_with(records, references, experiment_id=None):
    """Annotate records against an already-loaded reference. Returns True if it ran.

    Records naming a contig the reference does not have are left alone rather
    than annotated against nothing.
    """
    known = set(references.seq_ids())
    annotatable = [r for r in records if r.get('seq_id') in known]
    if not annotatable:
        logger.warning(
            "experiment %s: no mutation matches a reference sequence (%s)",
            experiment_id, ", ".join(sorted(known)[:5]))
        return False

    annotate_mutations(annotatable, references)
    for record in annotatable:
        add_html_fields(record)
    return True


#: MutInt's own annotation keys, derived from breseq's gene lists: the one gene -- and,
#: decided separately, the one locus tag -- a mutation affects, when the union of the genes it
#: inactivates, overlaps and sits in the promoter of holds exactly one. Absent when the union
#: holds several (a deletion across genes, a SNP between two divergent promoters) or none.
#:
#: Derived here rather than in `annotate.annotator`, which is a port of breseq checked field by
#: field against gdtools and writes only what gdtools writes. `annotation_values` is the one
#: function every path storing an annotation goes through -- import with or without a
#: reference, `reannotate_experiment` and so `install_annotation`, the curate editor, a contig
#: rename -- so computing them there keeps them in step with the lists they come from.
#: A data migration in `mutint_sample` backfilled the rows written before they existed, with
#: its own copy of this rule.
SINGLE_AFFECTED_FIELDS = (
    ("single_gene_affected", ("genes_inactivated", "genes_overlapping", "genes_promoter")),
    ("single_locus_tag_affected",
     ("locus_tags_inactivated", "locus_tags_overlapping", "locus_tags_promoter")),
)


def single_affected(record):
    """`{key: value}` for each of `SINGLE_AFFECTED_FIELDS` whose union is exactly one value.

    Distinct values, so a gene named in two lists -- a split-location gene a deletion removes
    one segment of and clips the other -- is still one gene. Empty entries are dropped: breseq
    lists a gene with no locus tag as an empty string in `locus_tags_*`.
    """
    values = {}
    for key, sources in SINGLE_AFFECTED_FIELDS:
        union = set()
        for source in sources:
            union.update(gene_list_names(record.get(source)))
        if len(union) == 1:
            values[key] = union.pop()
    return values


def annotation_values(record):
    """The Mutation field values implied by an annotated GD record.

    Returns {} for a record that was never annotated, so a caller can apply this
    unconditionally without clobbering anything.
    """
    if not record.get('gene_name') and not record.get('mutation_category'):
        return {}

    blob = {key: record[key] for key in ANNOTATION_KEYS
            if record.get(key) not in (None, '')}
    blob.update(single_affected(record))

    values = {'annotation': blob}
    for column in PROMOTED_COLUMNS:
        values[column] = record.get(column) or ''
    for column, source_key in POSITION_COLUMNS:
        values[column] = _as_int(record.get(source_key))
    return values


def display_values(record):
    """Columns the existing mutation table reads, derived from the annotation.

    `sequence_change` is deliberately absent: `gd_import` uses it as part of the
    dedup key, so changing its shape would fork every mutation on re-import.
    """
    if not record.get('gene_name'):
        return {}

    values = {'protein_change': text_mutation_annotation(record)[:300]}

    gene_list = get_annotated_gene_list(record.get('gene_name'), record.get('gene_product'))
    if gene_list:
        values['gene'] = ', '.join(gene_list)
    product = record.get('gene_product')
    if product:
        values['product'] = product
    return values


def sample_groups(experiment, mutations):
    """The experiment's mutations, grouped by the sample they were observed in.

    Annotation is per sample because breseq's same-codon SNP merge is: two
    consensus SNPs sharing a codon only inform each other if they were seen
    together. A mutation observed in several samples is annotated once, with the
    first group that contains it, so the result does not depend on iteration
    order.
    """
    from mutint_sample.models import MutationCall

    by_id = {mutation.pk: mutation for mutation in mutations}
    calls = (MutationCall.objects
                .filter(mutation__experiment=experiment)
                .values_list("sample_id", "mutation_id")
                .order_by("sample_id", "mutation_id"))

    groups, assigned = {}, set()
    for sample_id, mutation_id in calls.iterator():
        if mutation_id in assigned or mutation_id not in by_id:
            continue
        assigned.add(mutation_id)
        groups.setdefault(sample_id, []).append(by_id[mutation_id])

    orphans = [m for pk, m in by_id.items() if pk not in assigned]
    if orphans:
        groups[None] = orphans
    return list(groups.values())


def differs(mutation, record):
    """Whether re-annotating would change anything stored for this mutation."""
    values = {}
    values.update(annotation_values(record))
    values.update(display_values(record))
    return any(getattr(mutation, field) != value for field, value in values.items())


def apply_to(mutation, record, save=True):
    """Copy a record's annotation onto a Mutation. Returns the fields it changed."""
    values = {}
    values.update(annotation_values(record))
    values.update(display_values(record))
    if not values:
        return []

    for field, value in values.items():
        setattr(mutation, field, value)
    if save:
        mutation.save(update_fields=sorted(values))
    return sorted(values)


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def reannotate_experiment(experiment, mutations=None, references=None, dry_run=False,
                          on_error=None):
    """Re-derive annotation for an experiment against its stored reference.

    Returns `(annotated, changed, skipped, failed)`.

    Extracted from `./mutint reannotate` so the command and the contig-rename path share one
    rule rather than growing two that can disagree. A rename in particular *must* re-annotate:
    `annotate_records_with` filters records on `record['seq_id']`, so a mutation still naming
    the old contig matches nothing and is silently left unannotated.

    `on_error` receives a message per sample that fails; one bad sample never stops the rest.
    """
    from mutint_sample.models import Mutation

    if mutations is None:
        mutations = list(Mutation.objects.filter(experiment=experiment))
    if references is None:
        references = reference_sequences_for(experiment)
    if references is None:
        raise ReferenceUnavailable(
            "Experiment %s has no readable reference to annotate against."
            % (experiment.id,))

    annotated = changed = failed = 0
    skipped = sum(1 for mutation in mutations if not mutation.genome_diff)

    for group in sample_groups(experiment, mutations):
        payloads = [(mutation, dict(mutation.genome_diff))
                    for mutation in group if mutation.genome_diff]
        if not payloads:
            continue

        records = [record for _mutation, record in payloads]
        try:
            annotate_records_with(records, references)
        except Exception as error:  # noqa: BLE001 - one bad sample must not stop the rest
            failed += len(payloads)
            if on_error is not None:
                on_error("  failed to annotate a sample: %s" % error)
            else:
                logger.warning("failed to annotate a sample of experiment %s: %s",
                               experiment.id, error)
            continue

        for mutation, record in payloads:
            annotated += 1
            if not differs(mutation, record):
                continue
            changed += 1
            if not dry_run:
                with transaction.atomic():
                    apply_to(mutation, record)

    return annotated, changed, skipped, failed


def install_annotation(experiment, gff3_text, sequences, actor="", allow_rename=False):
    """Store a new annotation for the same sequence and bring every mutation up to date.

    **The one function everything that changes an experiment's annotation writes through** --
    the Update Annotation drop and every registered reference annotator alike. It is
    `reference_store.establish_or_check(update_annotation=True)` followed by what that call
    deliberately does not do: `clear_cache()`, `reannotate_experiment()` and
    `gd_import.run_post_processing()`, so a mutation's gene names, codons and categories
    follow the annotation rather than sitting stale until somebody runs `./mutint reannotate`
    -- which is what a plain annotation replace used to leave behind.

    Reannotation is skipped in two cases and both are correct. When the reference was just
    **created**, nothing has mutations yet: every mutation-bearing import type requires a
    reference, and a breseq folder brings its own. When the stored GFF3's digest **did not
    change**, the same annotation arrived again and there is nothing to re-derive. A rename
    changes the digest and has already reannotated inside `apply_rename`; the second pass here
    finds nothing to change and is not worth a special case.

    Returns `(reference, created)`, as `establish_or_check` does. **Callers hold the import
    lock; this takes none** -- a request already holds it through `finalize_upload`, and a
    task takes it through `import_lock.hold_waiting`.
    """
    from mutint_import import gd_import, organism
    from mutint_sample.models import ReferenceSequences

    before = (ReferenceSequences.objects.filter(experiment=experiment)
              .values_list("gff3_sha256", flat=True).first())
    reference, created = reference_store.establish_or_check(
        experiment, gff3_text, sequences, update_annotation=True,
        allow_rename=allow_rename, actor=actor)
    organism.fill(experiment)
    if created or reference.gff3_sha256 == before:
        return reference, created

    clear_cache()
    try:
        reannotate_experiment(experiment)
    except ReferenceUnavailable:
        # Written a moment ago and unreadable now is a bug worth a log line, not a failed
        # import: the annotation is installed, and `./mutint reannotate` is the recovery.
        logger.exception("could not reannotate experiment %s after installing its annotation",
                         experiment.id)
    gd_import.run_post_processing(experiment)
    return reference, created



def copy_reference(source, target, actor=""):
    """Establish `target`'s reference as the genome `source` already holds.

    The shortcut behind **Create new experiment with this reference**: a deployment running
    ten ALEs against one genome should not have to upload or re-download it ten times, and
    the canonical artifacts are already on disk beside the experiment next door.

    It goes through `install_annotation` rather than copying files, so there is still one
    code path that writes a reference -- and it hands over the *stored* text and the *stored*
    FASTA's sequences verbatim (`reference_store.stored_reference`), which is what makes the
    copy byte-identical rather than merely equivalent. Re-normalising would have been the
    obvious implementation and is worse twice over: it parses a whole genome into the
    annotation model for no new information, and `sequences_of` sorts the contigs, so a
    reference established from an unsorted multi-record bare FASTA would come out with a
    different `fasta_sha256` than the one it was copied from.

    `target` must have no reference of its own. This establishes one where there was none --
    it is emphatically not the shell-only `establish_or_check(replace=True)`, which overwrites
    a *different* genome and still has no UI. `seq_ids[].aliases` are deliberately not
    carried across, which falls out of `_sequence_fields` writing none on a create: an alias
    is the name this experiment's stored BAMs and BigWigs were built with, and a new
    experiment has none.

    Returns `(ReferenceSequences, created)` as `install_annotation` does. Raises
    `ReferenceUnavailable` when `source` has no reference, when its stored files cannot be
    read, or when they do not hash to what its row records -- that last being a corrupt
    store, which is better refused than propagated. **Callers hold the import lock**, as
    every `install_annotation` caller does.
    """
    from mutint_sample.models import ReferenceSequences

    source_row = ReferenceSequences.objects.filter(experiment=source).first()
    if source_row is None:
        raise ReferenceUnavailable(
            "%s has no reference genome to start from." % (source.name,))

    stored = reference_store.stored_reference(source.id)
    if stored is None:
        raise ReferenceUnavailable(
            "%s's reference files could not be read, so they cannot be copied."
            % (source.name,))
    gff3_text, sequences = stored

    # The row and the files disagreeing means the store was edited or half-written. Copying
    # it anyway would establish a reference that is not the one the source page describes.
    if (reference_store.digest(gff3_text) != source_row.gff3_sha256
            or reference_store.digest(
                reference_store.normalized_fasta_text(sequences)) != source_row.fasta_sha256):
        raise ReferenceUnavailable(
            "%s's stored reference files do not match its recorded digests, so they cannot "
            "be copied." % (source.name,))

    return install_annotation(target, gff3_text, sequences, actor=actor)
