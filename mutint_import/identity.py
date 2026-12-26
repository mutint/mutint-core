"""Which row of an experiment a mutation is: the database half of `allele`.

The importer and the mutation editor both ask here, so a mutation typed by hand and the same
one called by breseq cannot land on two rows.

An experiment matches by **allele key** when it has a readable reference and every mutation it
observes has a key. Otherwise it matches by the fields in `COLUMN_FIELDS`, which is how every
experiment loaded before keys existed was built, and new rows get no key. The two are never
mixed: an unkeyed row could not be found by key, and the same mutation would be stored again
beside it. Emptying the experiment and importing it again moves it to keys.
"""

from mutint_import import allele, annotation
from mutint_sample.models import Mutation

#: What a mutation is matched on where it has no key.
COLUMN_FIELDS = ("start_position", "seq_id", "mutation_type", "feature_length",
                 "sequence_change", "gene")


def references_for_keys(experiment):
    """The parsed reference when this experiment matches by key, else None."""
    if experiment is None:
        return None
    if Mutation.objects.filter(experiment=experiment, allele_key__isnull=True,
                               mutationcall__isnull=False).exists():
        return None
    return annotation.reference_sequences_for(experiment)


def sequence_of(references):
    """A function from a contig's name to its bases, or None for one it does not have."""
    def bases(seq_id):
        contig = references.sequences.get(seq_id)
        return contig.sequence if contig is not None and contig.sequence else None
    return bases


def place(experiment, record, unplaced_like=None):
    """`(record, key)` for one record typed or logged rather than read from a file.

    The key is None, and the record as it was, where the experiment does not use keys.
    `unplaced_like` is the mutation being edited: one that was left where it was as one line of
    several (`allele.place_all`) stays there, unless the edit moves it.
    """
    references = references_for_keys(experiment)
    if references is None:
        return dict(record), None
    sequence = sequence_of(references)(record.get("seq_id"))
    piece = (unplaced_like is not None
             and record.get("type") in ("INS", "DEL")
             and record.get("type") == unplaced_like.mutation_type
             and record.get("seq_id") == unplaced_like.seq_id
             and str(record.get("position")) == str(unplaced_like.start_position)
             and bool(unplaced_like.genome_diff)
             and allele.place(unplaced_like.genome_diff, sequence)[1]
                 != unplaced_like.allele_key)
    return allele.place(record, sequence, piece=piece)


def find(experiment, fields):
    """The experiment's row holding `fields`, or None. `fields` has `allele_key` or lacks it."""
    if fields.get("allele_key"):
        lookup = {"seq_id": fields.get("seq_id"), "allele_key": fields["allele_key"]}
    else:
        lookup = {field: fields.get(field) for field in COLUMN_FIELDS}
    return Mutation.objects.filter(experiment=experiment, **lookup).order_by("pk").first()


def find_or_create(experiment, fields, defaults):
    """`(row, created)`. Callers hold the import lock or an edit's transaction."""
    row = find(experiment, fields)
    if row is not None:
        return row, False
    return Mutation.objects.create(
        experiment=experiment, allele_key=fields.get("allele_key") or None,
        **{field: fields.get(field) for field in COLUMN_FIELDS}, **defaults), True
