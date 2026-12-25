"""The donor of a CON or INT: its `region`, read together with its optional `strand` key.

Mirrors breseq's `cDonorRegion` and `cDiffEntry::get_donor_region` (genome_diff_entry.cpp).
Without `strand` the order of the coordinates is the direction: descending means the reverse
complement. With it the direction is the key's alone, the region always runs from start to end
along the sequence, and a start after the end crosses the origin of a circular sequence.
"""

import re
from collections import namedtuple

from mutint_import.annotate.model import reverse_complement

DONOR_TYPES = ('CON', 'INT')

#: `seq_id:start-end`. The contig name is greedy up to the last colon, because a name may
#: itself contain one; start and end are what must be numeric.
REGION_RE = re.compile(r"^(?P<seq_id>.+):(?P<start>\d+)-(?P<end>\d+)$")

#: start <= end unless `wraps`.
DonorRegion = namedtuple('DonorRegion', 'seq_id start end strand wraps')


def _strand(value):
    """1, -1, or None for a key that is absent or is not a strand. An importer meets both."""
    try:
        return -1 if int(value) < 0 else 1
    except (TypeError, ValueError):
        return None


def donor_region(region, strand=None):
    """The `DonorRegion` a `region` and `strand` name, or None for a region that will not parse."""
    match = REGION_RE.match(str(region or '').strip())
    if match is None:
        return None
    seq_id, start, end = match.group('seq_id'), int(match.group('start')), int(match.group('end'))
    strand = _strand(strand)
    if strand is None:
        if start > end:
            return DonorRegion(seq_id, end, start, -1, False)
        return DonorRegion(seq_id, start, end, 1, False)
    return DonorRegion(seq_id, start, end, strand, start > end)


def donor_bases(references, donor, length):
    """The donor's bases in the reference, in the direction they are copied.

    `length` is the donor sequence's own, which a region crossing the origin runs to.
    """
    if donor.wraps:
        bases = (references.get_sequence_1(donor.seq_id, donor.start, length)
                 + references.get_sequence_1(donor.seq_id, 1, donor.end))
    else:
        bases = references.get_sequence_1(donor.seq_id, donor.start, donor.end)
    return reverse_complement(bases) if donor.strand == -1 else bases


def donor_description(record):
    """What a CON or INT puts at its target, as one string: `Mutation.sequence_change`.

    Part of a mutation's identity, so it holds every key that changes the resulting genome, and
    one donor written two ways gives one string: `strand=-1` over ascending coordinates is the
    older descending region. An entry with none of the keys is its `region` untouched, which is
    what rows stored before the keys existed hold.

    `mob_region` is left out. It only picks which copy of the element is used, and a contig
    rename rewrites this string by its leading name alone.
    """
    region = str(record.get('region', None) or '')
    parts = [region]
    donor = donor_region(region, record.get('strand', None))
    if donor is not None and _strand(record.get('strand', None)) is not None:
        if donor.wraps or (donor.start == donor.end and donor.strand == -1):
            parts.append('strand=%d' % donor.strand)
        elif donor.strand == -1:
            parts = ['%s:%d-%d' % (donor.seq_id, donor.end, donor.start)]
    if record.get('mediated', None):
        parts.append('mediated=%s' % record.get('mediated', None))
        mediated_strand = _strand(record.get('mediated_strand', None))
        if mediated_strand is not None:
            parts.append('mediated_strand=%d' % mediated_strand)
    if str(record.get('delete', None)) == '1':
        parts.append('delete=1')
    return ' '.join(parts)
