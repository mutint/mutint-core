"""Whether a hand-entered mutation is well-formed, and whether it would do anything.

A mutation that arrives through `gd_import` was written by breseq and has read evidence behind
it. One typed into a form has neither, so this is the only thing between a person and a stored
mutation that is malformed, out of range, or a no-op -- a SNP whose new base is the base
already there changes nothing, and nothing downstream would ever notice.

Four stages, in increasing cost, and the order is load-bearing:

1. **Shape** -- the fields this type requires are present and parse. Needs nothing.
2. **Sequence-independent no-ops** -- an AMP to one copy is not an amplification. Needs
   nothing, so it is refused even on an experiment with no reference.
3. **Contig and bounds** -- read from `ReferenceSequences.seq_ids`, which carries a `length`
   per contig, so this costs one already-loaded JSON column and no file access.
4. **Sequence no-ops** -- the only stage that needs the bases. Loading them parses the whole
   genome (seconds on a cold worker, memoised after), which is why `load_references` is a
   callable rather than a value: a DEL never triggers it.

Stage 4 must not run before stage 3. `LoadedReferenceSequences.get_sequence_1` does no bounds
checking of its own -- an over-long end returns a short string and a start of 0 returns the
wrong bases entirely, both silently -- so an unchecked position produces a confident wrong
answer rather than an error.

Stages 3 and 4 are skipped when the experiment has no stored reference. That is a real state:
a `.gd` can be imported before a reference is established. The form says so rather than
pretending it validated.

The field sets come from `genomediff.records.TYPE_SPECIFIC_FIELDS`, which is what the parser
fills a record from and what `Record.__str__` serializes in order. Restating them here would
give the form a second opinion about what a MOB needs.
"""

import re

from genomediff.schema import TYPE_SPECIFIC_FIELDS, check_field

from mutint_import.annotate.annotator import mutation_interval
from mutint_import.annotate.donor import (
    DONOR_TYPES, REGION_RE, donor_bases, donor_region,
)
from mutint_import.annotate.model import reverse_complement

#: The GenomeDiff mutation types, in the order the dropdown offers them: the ones people reach
#: for most, first. `GenomeDiff.read` classifies by type-string length -- three letters is a
#: mutation, two is evidence, four is validation -- which is also why `Mutation.mutation_type`
#: is `max_length=3`.
MUTATION_TYPES = ("SNP", "SUB", "DEL", "INS", "INV", "AMP", "MOB", "CON", "INT")

#: What each type is, for the dropdown and the field legend. breseq's own wording, from its
#: GenomeDiff field documentation.
TYPE_LABELS = {
    "SNP": "SNP — single base substitution",
    "SUB": "SUB — multiple base substitution",
    "DEL": "DEL — deletion",
    "INS": "INS — insertion",
    "INV": "INV — inversion",
    "AMP": "AMP — amplification",
    "MOB": "MOB — mobile element insertion",
    "CON": "CON — gene conversion",
    "INT": "INT — integration",
}

#: Per-field help, keyed by the spec's own field name. One entry per field, so a field shared
#: between types is explained once -- which is the same reason the form can carry values
#: between types without a mapping table.
FIELD_HELP = {
    "seq_id": "Reference sequence (contig) the mutation is on.",
    "position": "1-based position in that contig.",
    "new_seq": "The new base(s). A SNP takes exactly one; INS inserts after the position.",
    "size": "Number of reference bases the mutation covers, starting at the position.",
    "new_copy_number": "How many copies the amplified region ends up as. Two or more.",
    "repeat_name": "Name of the mobile element, as annotated in the reference.",
    "strand": "Orientation of the inserted element: 1 or -1.",
    "duplication_size": "Bases duplicated at the insertion site. May be 0 or negative.",
    "region": "Where the replacement sequence comes from, as seq_id:start-end.",
    "no_normalize": "In a repeat, one indel can be written at several positions. Keep the "
                    "position to record it as a separate event from the same indel elsewhere.",
}

#: The `key=value` fields the form offers beside a type's positional ones, any of which may be
#: left blank. An edit rebuilds the record from the form, so a key missing here is one an edit
#: silently drops -- and each of these changes the genome the mutation makes.
OPTIONAL_FIELDS = {
    "AMP": ("mediated", "mediated_strand", "mob_region"),
    "MOB": ("ins_start", "ins_end", "del_start", "del_end", "mob_region"),
    "CON": ("strand",),
    "INT": ("strand", "mediated", "mediated_strand", "mob_region", "delete"),
    "SUB": ("no_normalize",),
    "INS": ("no_normalize",),
    "DEL": ("no_normalize",),
}

_DONOR_HELP = {
    "strand": "Direction of the source region. Not given: start-end is forward and end-start is "
              "the reverse complement. Given: the region runs from start to end, and a start "
              "after the end crosses the origin of a circular sequence.",
}

#: Help that differs from `FIELD_HELP` for one type.
TYPE_FIELD_HELP = {
    "AMP": {
        "mediated": "A mobile element inserted between the copies. Needs a strand.",
        "mediated_strand": "Orientation of that new element.",
        "mob_region": "Which existing copy of the element to use, as seq_id:start-end.",
    },
    "MOB": {
        "ins_start": "Bases added at the start of the inserted element.",
        "ins_end": "Bases added at the end of the inserted element.",
        "del_start": "Number of bases missing from the start of the element.",
        "del_end": "Number of bases missing from the end of the element.",
        "mob_region": "Which existing copy of the element to use, as seq_id:start-end.",
    },
    "CON": _DONOR_HELP,
    "INT": dict(
        _DONOR_HELP,
        size="Number of reference bases replaced, starting at the position. 0 inserts after "
             "the position and replaces nothing.",
        mediated="A mobile element that arrived with the integration, placed before the source "
                 "sequence. Needs a strand.",
        mediated_strand="Orientation of that new element.",
        mob_region="Which existing copy of the element to use, as seq_id:start-end.",
        delete="Whether the source sequence was removed from where it was."),
}

#: Fields whose value is an integer.
INTEGER_FIELDS = ("position", "size", "new_copy_number", "duplication_size", "strand",
                  "mediated_strand", "delete", "del_start", "del_end", "no_normalize")

#: Fields holding bases.
SEQUENCE_FIELDS = ("new_seq", "ins_start", "ins_end")

#: The types whose validity depends on the actual bases. Everything else is decided by shape
#: and bounds alone, and must not trigger a reference load -- that parses the whole genome.
SEQUENCE_CHECKED_TYPES = ("SNP", "SUB", "INV", "CON", "INT", "MOB")

#: Our sentence for a field `check_field` guards, where we have a better one than breseq's.
#:
#: The package decides **whether** a value is acceptable -- it mirrors breseq's own
#: `genome_diff_entry.cpp` tables and was checked against `gdtools VALIDATE` over breseq's test
#: suite, so it is the authority and we do not keep a second opinion. This only decides how to
#: say no: "Expected positive integral value for field [position] instead of [0]" is right in a
#: `.gd` and wrong beside a form input. A guarded field with no entry here shows the package's
#: own message, which is better than inventing one for a rule we do not own.
GUARD_MESSAGES = {
    "position": "Positions are 1-based, so the first base is 1.",
    "strand": "Strand is 1 or -1.",
    "mediated_strand": "Strand is 1 or -1.",
    "new_copy_number": "A copy number below 1 is a deletion, not an AMP.",
    "new_seq": "Use only the bases A, C, G, T or N.",
    "ins_start": "Use only the bases A, C, G, T or N.",
    "ins_end": "Use only the bases A, C, G, T or N.",
    "del_start": "Must be at least 1. Leave it blank for none.",
    "del_end": "Must be at least 1. Leave it blank for none.",
}

_SEQUENCE_RE = re.compile(r"^[ACGTN]+$")


def field_names(mutation_type):
    """The positional fields this type takes, in the spec's declared order."""
    return TYPE_SPECIFIC_FIELDS.get(mutation_type, ())


def optional_field_names(mutation_type):
    """The `key=value` fields this type may also carry."""
    return OPTIONAL_FIELDS.get(mutation_type, ())


def form_schema():
    """What the page needs to build and drive the form, as JSON-safe data.

    Handed to the template through `json_script` so the dropdown, the visible fields and the
    required-field check all read the one table. A field breseq adds to a type appears in the
    form without an edit here.
    """
    return {
        "types": [{"name": name,
                   "label": TYPE_LABELS.get(name, name),
                   "fields": list(field_names(name)),
                   "optional": list(optional_field_names(name)),
                   "help": TYPE_FIELD_HELP.get(name, {})}
                  for name in MUTATION_TYPES],
        "help": FIELD_HELP,
        "integer_fields": list(INTEGER_FIELDS),
        "sequence_fields": list(SEQUENCE_FIELDS),
    }


# --- stage 1: shape -------------------------------------------------------------------------


def _blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def _coerce_int(raw, field, errors):
    """An integer field, or None with an error recorded."""
    try:
        return int(str(raw[field]).strip())
    except (KeyError, TypeError, ValueError):
        errors[field] = "Must be a whole number."
        return None


def _coerce_sequence(raw, field, errors, single=False):
    """Bases, upper-cased.

    The character rule is `check_field`'s (`BASE_SEQUENCE`), applied in the guard pass below.
    What stays here is upper-casing, and the two rules where we are deliberately **stricter**
    than breseq: it accepts the empty string as a base sequence, and it has no notion of a SNP
    taking exactly one base.
    """
    value = str(raw.get(field, "")).strip().upper()
    if not value:
        errors[field] = "Use only the bases A, C, G, T or N."
        return None
    if single and len(value) != 1:
        errors[field] = "A SNP changes exactly one base; use SUB for %d." % len(value)
        return None
    return value


def _coerce_region(raw, errors, field="region"):
    """`seq_id:start-end` into (seq_id, start, end).

    start may exceed end: breseq reads a reversed region as the reverse complement, and gene
    conversion from the opposite strand is a real thing to want to record.
    """
    match = REGION_RE.match(str(raw.get(field, "")).strip())
    if not match:
        errors[field] = "Use seq_id:start-end, for example NC_000913:1000-2000."
        return None
    return match.group("seq_id"), int(match.group("start")), int(match.group("end"))


def _shape(raw, mutation_type, errors):
    """Coerce every field this type declares. Returns the attributes dict."""
    attributes = {}

    for field in field_names(mutation_type):
        if _blank(raw.get(field)):
            errors[field] = "Required for a %s." % mutation_type

    given = [field for field in optional_field_names(mutation_type)
             if not _blank(raw.get(field))]
    for field in list(field_names(mutation_type)) + given:
        if field in errors:
            continue
        if field in INTEGER_FIELDS:
            value = _coerce_int(raw, field, errors)
            if value is not None:
                attributes[field] = value
        elif field in SEQUENCE_FIELDS:
            value = _coerce_sequence(raw, field, errors, single=(mutation_type == "SNP"))
            if value is not None:
                attributes[field] = value
        elif field in ("region", "mob_region"):
            parsed = _coerce_region(raw, errors, field)
            if parsed is not None:
                attributes[field] = "%s:%d-%d" % parsed
        else:
            attributes[field] = str(raw[field]).strip()

    # breseq's own guards, from the package. This is where `position` must be positive, a
    # `strand` must be 1 or -1, a `new_copy_number` must be at least one and a `new_seq` must
    # be bases -- all of it mirrored from `genome_diff_entry.cpp` rather than restated here.
    for field, value in attributes.items():
        if field in errors:
            continue
        message = check_field(mutation_type, field, value)
        if message is not None:
            errors[field] = GUARD_MESSAGES.get(field, message)

    # Stricter than breseq, on purpose. `size` is a NonNegativeInteger to breseq, so a size of
    # zero passes its guard -- but a DEL covering no bases deletes nothing, and this form is
    # the one place a person can type it by hand. Checked after the guard pass so that a
    # negative size gets this sentence rather than the package's.
    # An INT is the exception: a size of zero inserts its source without replacing anything.
    smallest = 0 if mutation_type == "INT" else 1
    if attributes.get("size") is not None and attributes["size"] < smallest:
        errors["size"] = "A size of %d covers no bases." % attributes["size"]

    _shape_optional(attributes, mutation_type, errors)
    return attributes


def _shape_optional(attributes, mutation_type, errors):
    """The rules between a type's optional keys, which breseq's reader refuses a file for breaking."""
    for flag in ("delete", "no_normalize"):
        if flag not in attributes:
            continue
        if attributes[flag] not in (0, 1):
            errors[flag] = "Must be 1 or 0."
        elif attributes[flag] == 0:
            # Stored as the key's absence. breseq reads `delete=0` that way, and any
            # `no_normalize` at all, a 0 included, as set.
            del attributes[flag]
    if "mediated" in attributes and "mediated_strand" not in attributes:
        errors.setdefault("mediated_strand", "Required with a mobile element.")
    if "mediated" not in attributes and mutation_type != "MOB":
        # A MOB's `mob_region` is a copy of the element its own `repeat_name` names.
        for field in ("mediated_strand", "mob_region"):
            if field in attributes:
                errors.setdefault("mediated", "Name the mobile element this describes.")


# --- stage 2: no-ops that need no reference -------------------------------------------------


def _sequence_independent_noop(attributes, mutation_type, errors):
    """The one case that is decidable without looking at any bases.

    Run even when the experiment has no reference, because it is still true there -- refusing
    it only when a reference happens to be stored would be an odd place to draw the line.
    """
    if mutation_type == "AMP" and attributes.get("new_copy_number") == 1:
        errors["new_copy_number"] = (
            "One copy is what is already there, so this would change nothing.")


# --- stage 3: contig and bounds, from the stored manifest ------------------------------------


def contig_lengths(reference_row):
    """{seq_id: length} from `ReferenceSequences.seq_ids` -- no file access."""
    if reference_row is None:
        return {}
    return {entry.get("id"): entry.get("length")
            for entry in (reference_row.seq_ids or []) if entry.get("id")}


def circular_contigs(reference_row):
    """The contigs known to be circular. One whose topology nothing states reads as linear, as
    it does on the Reference page and to breseq."""
    return {entry.get("id") for entry in (reference_row.seq_ids or [])
            if entry.get("circular")}


def _check_span(lengths, seq_id, start, end, errors, field, what):
    length = lengths.get(seq_id)
    if length is None:
        errors[field] = "%s is not a sequence in this experiment's reference." % seq_id
        return False
    if start < 1:
        errors[field] = "%s starts before the beginning of %s." % (what, seq_id)
        return False
    if end > length:
        errors[field] = ("%s runs past the end of %s, which is %d bases."
                         % (what, seq_id, length))
        return False
    return True


def _bounds(attributes, mutation_type, lengths, circular, errors):
    """Whether the mutation, and any region it reads from, lie inside the reference."""
    record = dict(attributes, type=mutation_type)
    try:
        start, end = mutation_interval(record)
    except (TypeError, ValueError):
        return False

    # A size of zero ends one base before it starts, and still needs a real position.
    ok = _check_span(lengths, attributes.get("seq_id"), start, max(start, end), errors,
                     "position", "This mutation")

    if mutation_type in DONOR_TYPES and "region" in attributes:
        donor = donor_region(attributes["region"], attributes.get("strand"))
        low, high = sorted((donor.start, donor.end))
        inside = _check_span(lengths, donor.seq_id, low, high, errors,
                             "region", "The source region")
        if inside and donor.wraps and donor.seq_id not in circular:
            errors["region"] = (
                "With a strand given, a start after the end crosses the origin, and %s is not "
                "marked circular. Put the smaller coordinate first, or set its topology on the "
                "Reference page." % donor.seq_id)
            inside = False
        ok = inside and ok
        if "mob_region" in attributes:
            copy = donor_region(attributes["mob_region"])
            ok = _check_span(lengths, copy.seq_id, copy.start, copy.end, errors,
                             "mob_region", "That copy") and ok

    return ok


# --- stage 4: no-ops that need the bases -----------------------------------------------------


def _check_repeat(references, name, strand, errors, field):
    if not references.repeat_family_sequence(name, strand):
        errors[field] = (
            "This experiment's reference annotates no repeat element named %s, so "
            "nothing would be inserted." % name)


def _sequence_noop(attributes, mutation_type, references, lengths, errors):
    """Refuse a mutation whose result is the sequence that is already there.

    DEL and INS are absent on purpose: any size of deletion removes bases and any non-empty
    insertion adds them, so neither can be a no-op once the shape checks have passed.
    """
    seq_id = attributes.get("seq_id")
    position = attributes.get("position")

    if mutation_type == "SNP":
        current = references.get_sequence_1(seq_id, position, position)
        if current == attributes.get("new_seq"):
            errors["new_seq"] = (
                "Position %d on %s is already %s, so this would change nothing."
                % (position, seq_id, current))

    elif mutation_type == "SUB":
        end = position + attributes["size"] - 1
        current = references.get_sequence_1(seq_id, position, end)
        if current == attributes.get("new_seq"):
            errors["new_seq"] = (
                "%s is already the sequence at %s:%d-%d, so this would change nothing."
                % (current, seq_id, position, end))

    elif mutation_type == "INV":
        end = position + attributes["size"] - 1
        span = references.get_sequence_1(seq_id, position, end)
        if reverse_complement(span) == span:
            errors["size"] = (
                "%s:%d-%d is its own reverse complement, so inverting it would change "
                "nothing." % (seq_id, position, end))

    elif mutation_type in DONOR_TYPES:
        if "mediated" in attributes:
            _check_repeat(references, attributes["mediated"], attributes["mediated_strand"],
                          errors, "mediated")
            return
        if attributes.get("delete") or not attributes["size"]:
            # Moving the source, or inserting it, changes the genome whatever the bases are.
            return
        end = position + attributes["size"] - 1
        target = references.get_sequence_1(seq_id, position, end)
        donor = donor_region(attributes["region"], attributes.get("strand"))
        if donor_bases(references, donor, lengths.get(donor.seq_id)) == target:
            errors["region"] = (
                "That region already matches %s:%d-%d, so this would change nothing."
                % (seq_id, position, end))

    elif mutation_type == "AMP":
        _check_repeat(references, attributes["mediated"], attributes["mediated_strand"],
                      errors, "mediated")

    elif mutation_type == "MOB":
        _check_repeat(references, attributes.get("repeat_name"), attributes.get("strand", 1),
                      errors, "repeat_name")


# --- the whole thing --------------------------------------------------------------------------


def validate_record(raw, mutation_type, reference_row=None, load_references=None):
    """Check one hand-entered mutation. Returns `(attributes, errors)`.

    `attributes` is the coerced, spec-named field dict, and is only meaningful when `errors`
    is empty. `errors` maps a field name to a sentence written for the person who typed it.

    reference_row     `ReferenceSequences` or None. None means the experiment has no stored
                      reference, and stages 3 and 4 are skipped -- the mutation is stored
                      unvalidated against any sequence, which the page says out loud.
    load_references   zero-argument callable returning `LoadedReferenceSequences` or None, called
                      **only** if stage 4 is reached. Loading parses the whole genome, so a
                      DEL, whose validity never depends on the bases, must not pay for it.
    """
    errors = {}

    if mutation_type not in MUTATION_TYPES:
        return {}, {"mutation_type": "Choose a mutation type."}

    attributes = _shape(raw, mutation_type, errors)
    _sequence_independent_noop(attributes, mutation_type, errors)
    if errors or reference_row is None:
        return attributes, errors

    lengths = contig_lengths(reference_row)
    if not _bounds(attributes, mutation_type, lengths, circular_contigs(reference_row), errors):
        # Deliberately returning here rather than falling through. `get_sequence_1` slices a
        # plain string: an over-long end returns a short one and a start of 0 returns the
        # wrong bases, both without raising, so a no-op check on an out-of-range span would
        # answer confidently and wrongly.
        return attributes, errors

    if mutation_type not in SEQUENCE_CHECKED_TYPES and "mediated" not in attributes:
        # A DEL removes bases and an INS adds them whatever they are, and an AMP was settled
        # in stage 2 unless it names a mobile element, which the reference has to have. None of them is worth a genome parse.
        return attributes, errors

    references = load_references() if load_references is not None else None
    if references is None or attributes.get("seq_id") not in references:
        return attributes, errors

    _sequence_noop(attributes, mutation_type, references, lengths, errors)
    return attributes, errors
