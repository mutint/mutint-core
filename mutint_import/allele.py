"""Where an allele sits, and the key that says two records describe the same one.

An indel in a repeat can be written at several positions that all give the same sequence, and
callers choose differently -- breseq shifts right in consensus mode and not at all in
polymorphism mode, VCF shifts left. `place` puts every such record at one position, the
rightmost, which is breseq's own consensus convention, and gives it a key. Two records in one
experiment, on one contig, are one `Mutation` exactly when their keys are equal.

Pure: records are dicts (`type`, `id`, `parent_ids` and the GenomeDiff fields) and the
reference is a string, so nothing here needs a database.

**The reference alone decides.** breseq stops short when shifting would run an indel into the
sample's next mutation. Following that would make the key depend on what else a sample holds,
and one deletion would have two keys in two samples.

The key starts with a version, so the rule can change without old keys being mistaken for new
ones. It leaves out `seq_id`, which is a column of its own; only a CON or INT names a contig in
it, through the region it copies, and `reference_rename` recomputes those.
"""

import hashlib

from mutint_import.annotate.donor import DONOR_TYPES, donor_description
from mutint_import.annotate.model import trim_repeat_name

VERSION = "1"

#: The types that replace some reference bases with some others, and so can be compared as
#: sequence. The rest assert a mechanism -- a MOB, an AMP -- and are never merged with an INS
#: or DEL that happens to give the same bases.
SEQUENCE_TYPES = ("SNP", "SUB", "INS", "DEL")

#: Keys that pin a record where it is. breseq places these deliberately, and a `within`
#: position is not a reference coordinate at all. `no_normalize` is how a person says it: two
#: lineages that gained one deletion separately are two mutations when they are written at two
#: positions and marked. The mark is not in the key, so a marked and an unmarked record at one
#: position are still one mutation.
PINNING_KEYS = ("within", "no_normalize", "mediated", "between")

#: Longer than this and a value is hashed, so a key always fits its column.
LONGEST_VALUE = 40


def place(record, sequence, piece=False):
    """`(record, key)`: a placed copy of `record`, and its key.

    `sequence` is the contig's bases, or None when the contig is not in the reference, in
    which case nothing moves. Every record gets a key, however odd: one without would put the
    whole experiment back on the older matching (`mutint_import.identity`).

    `piece` keeps the record where it is written, for one line of several; see `place_all`.
    """
    placed = dict(record)
    kind = record.get("type")
    if kind in SEQUENCE_TYPES:
        key = _place_sequence(placed, sequence, piece)
    else:
        key = _mechanism_key(record)
    if key is None:
        key = "%s:other:%s" % (kind, _digest(repr(sorted(
            (name, str(value)) for name, value in record.items()
            if name not in ("id", "parent_ids", "seq_id", "frequency", "type")))))
    return placed, "%s:%s%s" % (VERSION, key, _within(record))


def place_all(records, sequence_of):
    """`place` for every record of one file. `sequence_of(seq_id)` gives a contig's bases.

    breseq's polymorphism mode writes one insertion as several lines at one position, told
    apart by `insert_position`. The first looks like any other insertion, so it can only be
    recognized beside the rest: it stays where they are rather than moving off on its own.

    **Two lines of one file never become one mutation by moving.** The caller, or the person
    who wrote the file, listed them apart: a deletion written base by base, or one that
    happened twice. Lines written at different positions that would land on one key all stay
    where they were written.
    """
    pieces = {(record.get("seq_id"), _int(record.get("position"))) for record in records
              if record.get("type") == "INS" and insert_position(record) > 1}
    placements = [place(record, sequence_of(record.get("seq_id")),
                        piece=(record.get("seq_id"), _int(record.get("position"))) in pieces)
                  for record in records]
    written = {}
    for record, (_placed, key) in zip(records, placements):
        written.setdefault((record.get("seq_id"), key), set()).add(_int(record.get("position")))
    return [place(record, sequence_of(record.get("seq_id")), piece=True)
            if len(written[record.get("seq_id"), key]) > 1 else (placed, key)
            for record, (placed, key) in zip(records, placements)]


def spelling(record):
    """What `place` may change about a record: equal for two that were written alike."""
    return record.get("type"), _int(record.get("position")), _int(record.get("size"))


def insert_position(record):
    """Which line of a split insertion this is. Absent means 1: breseq versions differ on
    writing it."""
    return _int(record.get("insert_position")) or 1


def written_at(record, sequence, position):
    """An INS or DEL `record` written at `position` instead, or None where that would be a
    different change."""
    size = _int(record.get("size")) or 0
    if record["type"] == "INS":
        start, bases, offset = record["position"] + 1, record["new_seq"].upper(), 1
    else:
        start, offset = record["position"], 0
        bases = sequence[start - 1:start - 1 + size].upper()
    while _base(sequence, start - 1) == bases[-1:]:
        bases = bases[-1] + bases[:-1]
        start -= 1
    while start < position + offset and _base(sequence, start + size) == bases[0]:
        bases = bases[1:] + bases[0]
        start += 1
    if start != position + offset:
        return None
    moved = dict(record, position=position)
    if record["type"] == "INS":
        moved["new_seq"] = bases
    return moved


def vcf_alleles(sequence, start, ref, alt):
    """`(POS, REF, ALT)` as VCF writes a change: trimmed, leftmost, and with no empty allele.

    What `bcftools norm` leaves alone. The base before an indel anchors it, or the base after
    where the change takes the first base of the contig. None where there is neither.
    """
    start, ref, alt = _trim(start, ref.upper(), alt.upper())
    if ref and alt:
        return start, ref, alt
    if not (ref or alt):
        return None
    start, ref, alt = left_aligned(sequence, start, ref, alt)
    anchor = _base(sequence, start - 1)
    if anchor:
        return start - 1, anchor + ref, anchor + alt
    anchor = _base(sequence, start + len(ref))
    return (start, ref + anchor, alt + anchor) if anchor else None


def left_aligned(sequence, start, ref, alt):
    """`(start, ref, alt)` of a pure insertion or deletion, moved as far left as VCF can spell.

    VCF's convention is the leftmost position and it needs a base before the indel to anchor
    it, so this stops with one in hand.
    """
    bases = ref or alt
    while start > 2 and _base(sequence, start - 1) == bases[-1:].upper():
        bases = bases[-1] + bases[:-1]
        start -= 1
    return (start, bases, "") if ref else (start, "", bases)


# --- sequence types -------------------------------------------------------------------------


def _place_sequence(record, sequence, piece):
    """Place a SNP, SUB, INS or DEL in `record`, and return its key without the version."""
    kind = record["type"]
    position = _int(record.get("position"))
    if position is None:
        return None
    alt = "" if kind == "DEL" else str(record.get("new_seq") or "").upper()
    if kind == "INS":
        start, length = position + 1, 0
    else:
        start, length = position, 1 if kind == "SNP" else _int(record.get("size"))
    if length is None or not (length or alt):
        return None

    number = insert_position(record)
    pinned = piece or number > 1 or any(record.get(key) not in (None, "")
                                        for key in PINNING_KEYS)
    ref = None if sequence is None else sequence[start - 1:start - 1 + length].upper()
    if not pinned and ref is not None and start >= 1 and len(ref) == length:
        trimmed = _trim(start, ref, alt)
        # REF and ALT the same is a record that changes nothing: left as it was written.
        if trimmed[1] or trimmed[2]:
            start, ref, alt = _roll_right(sequence, *trimmed)
            length = len(ref)
            _rewrite(record, position, start, ref, alt)
    suffix = ":piece=%d" % number if number > 1 else ""
    return "%d:%d:%s%s" % (start, length, _short(alt), suffix)


def _trim(start, ref, alt):
    """Drop what REF and ALT share, from the front and then the back."""
    front = 0
    while front < min(len(ref), len(alt)) and ref[front] == alt[front]:
        front += 1
    start, ref, alt = start + front, ref[front:], alt[front:]
    back = 0
    while back < min(len(ref), len(alt)) and ref[-1 - back] == alt[-1 - back]:
        back += 1
    return start, ref[:len(ref) - back], alt[:len(alt) - back]


def _roll_right(sequence, start, ref, alt):
    """Move a pure insertion or deletion to its rightmost equivalent position.

    Stops at the end of the contig, a circular one included: the origin is where coordinates
    begin again, and a deletion that crossed it could not be written.
    """
    if ref and alt:
        return start, ref, alt
    bases = ref or alt
    shift = 0
    while _base(sequence, start + len(ref) + shift) == bases[shift % len(bases)]:
        shift += 1
    turn = shift % len(bases)
    bases = bases[turn:] + bases[:turn]
    return (start + shift, bases, "") if ref else (start + shift, "", bases)


def _rewrite(record, position, start, ref, alt):
    """Make `record` say `(start, ref, alt)`, touching nothing when it already does."""
    if not ref:
        kind, moved_to = "INS", start - 1
    elif not alt:
        kind, moved_to = "DEL", start
    elif len(ref) == len(alt) == 1:
        kind, moved_to = "SNP", start
    else:
        kind, moved_to = "SUB", start

    changed_type = kind != record["type"]
    shift = moved_to - position
    if changed_type:
        record["type"] = kind
        record.pop("size", None)
        record.pop("new_seq", None)
    elif not shift and (kind != "SUB" or _int(record.get("size")) == len(ref)):
        # A SUB can lose bases from its end alone, which moves nothing and still changes it.
        return
    record["position"] = moved_to
    if kind != "DEL":
        record["new_seq"] = alt
    if kind in ("DEL", "SUB"):
        record["size"] = len(ref)
    # The unit of the repeat the indel sits in, spelled from where the indel begins.
    unit = record.get("repeat_seq")
    if unit and not changed_type:
        turn = shift % len(unit)
        record["repeat_seq"] = unit[turn:] + unit[:turn]


# --- everything else ------------------------------------------------------------------------


def _mechanism_key(record):
    kind = record.get("type")
    position = _int(record.get("position"))
    if position is None:
        return None
    if kind == "MOB":
        details = ",".join(
            "%s=%s" % (key, str(value).upper()) for key, value in sorted(record.items())
            if key.startswith(("ins_", "del_")) and str(value) not in ("", "0", "None"))
        parts = [_short(trim_repeat_name(str(record.get("repeat_name") or ""))),
                 _int(record.get("strand")), _int(record.get("duplication_size")) or 0]
        if details:
            parts.append(_short(details))
    elif kind == "AMP":
        parts = [_int(record.get("size")), _int(record.get("new_copy_number"))]
    elif kind == "INV":
        parts = [_int(record.get("size"))]
    elif kind in DONOR_TYPES:
        parts = [_int(record.get("size")), _short(donor_description(record))]
    else:
        return None
    return ":".join(str(part) for part in [kind, position] + parts)


def _within(record):
    """The mark that keeps a mutation inside another from matching one in the reference.

    The copy it is in is part of it. The id is not: it belongs to one file.
    """
    value = record.get("within")
    if value in (None, ""):
        return ""
    _target, _colon, copy = str(value).partition(":")
    return ":within" + (":" + _short(copy) if copy else "")


def _base(sequence, position):
    """The base at a 1-based position, or "" off either end."""
    return sequence[position - 1].upper() if 1 <= position <= len(sequence) else ""


def _short(value):
    return value if len(value) <= LONGEST_VALUE else "#" + _digest(value)


def _digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
