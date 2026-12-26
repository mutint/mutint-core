"""The programs that call mutations, and which one leads when several called the same one.

A **caller** is a program -- breseq, GATK, CNVnator -- or a person (`manual`). `MutationCall.source`
names a *call set*, one run of a caller on one sample (`mutint_sample.models.CallSet`), and the
two are the same word unless somebody kept two runs of one caller.

A caller is a lowercase slug. One that is not listed here works: its slug is its label and it
ranks last. Being listed buys a proper name, a place in the order, and being recognized in a
file's `#=PROGRAM` or `##source` line.
"""

import re
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Caller:
    key: str
    label: str
    mark: str              # one or two letters, for a table cell
    rank: int              # lower leads: whose frequency and position a merged row shows
    aliases: tuple = ()    # other words a file calls it by, lowercase
    #: What it is able to report, as `(mutation types, smallest size, largest size)`; None is
    #: anything. A caller disagrees by silence only about a mutation it could have reported
    #: (`mutint_sample.agreement`). Has no say in what counts.
    reports: Optional[tuple] = None

    def can_report(self, mutation_type, size):
        if self.reports is None:
            return True
        types, smallest, largest = self.reports
        size = size or 1
        return (mutation_type in types and size >= smallest
                and (largest is None or size <= largest))


MANUAL = "manual"
BRESEQ = "breseq"
GATK = "gatk"
CNVNATOR = "cnvnator"
#: Whose results a file merging several callers' is: none of theirs.
MERGED = "merged"
#: The caller of a VCF that does not say which program wrote it.
VCF = "vcf"

#: The rank of every caller without one of its own.
OTHER_RANK = 3

CALLERS = (
    Caller(MANUAL, "By hand", "M", 0),
    Caller(BRESEQ, "breseq", "B", 1),
    Caller(GATK, "GATK", "G", 2,
           ("haplotypecaller", "mutect2", "unifiedgenotyper", "genomeanalysistk"),
           # Small variants, found by assembling reads across them.
           reports=(("SNP", "SUB", "INS", "DEL"), 1, 100)),
    # Changes in read depth over windows of the genome, never where one begins to the base.
    Caller(CNVNATOR, "CNVnator", "C", OTHER_RANK, reports=(("AMP", "DEL"), 1000, None)),
    Caller("freebayes", "FreeBayes", "F", OTHER_RANK),
    Caller("bcftools", "BCFtools", "BC", OTHER_RANK, ("bcftools_call", "samtools")),
    Caller("lofreq", "LoFreq", "L", OTHER_RANK),
    Caller(MERGED, "Merged", "Σ", OTHER_RANK + 1),
    Caller(VCF, "VCF, caller not named", "V", OTHER_RANK + 1),
)

_BY_KEY = {caller.key: caller for caller in CALLERS}
_BY_WORD = {word: caller.key for caller in CALLERS if caller.key not in (MANUAL, MERGED, VCF)
            for word in (caller.key,) + caller.aliases}

#: A program's version where a header gives one: `breseq 0.35.4 revision f352f80f4bc9`.
_VERSION = re.compile(r"\bv?(\d+(?:\.[0-9A-Za-z]+)+)")


def slug(text):
    """`text` as a caller or call set name: lowercase, no spaces, at most 50 characters."""
    return re.sub(r"[^a-z0-9._+-]+", "-", str(text or "").strip().lower()).strip("-")[:50]


def get(key):
    """The `Caller` for a slug, known or not."""
    key = key or ""
    return _BY_KEY.get(key) or Caller(key, key or "Unknown", key[:1].upper() or "?",
                                      OTHER_RANK)


def named():
    """The programs listed here, for a box that suggests one."""
    return [caller for caller in CALLERS if caller.key not in (MANUAL, MERGED, VCF)]


def label(key):
    return get(key).label


def rank(key):
    return get(key).rank


def recognize(text):
    """The known caller a free-text header value names, or None.

    Only a known one, because `#=AUTHOR` is as often a person as a program.
    """
    for word in re.findall(r"[a-z0-9_]+", str(text or "").lower()):
        if word in _BY_WORD:
            return _BY_WORD[word]
    return None


def version_in(text):
    match = _VERSION.search(str(text or ""))
    return match.group(1)[:50] if match else ""


def _values(metadata, key):
    if hasattr(metadata, "getlist"):
        return [value for value in metadata.getlist(key) if value]
    value = metadata.get(key)
    return [value] if value else []


#: Header keys MutInt writes to say whose results a file is.
OWN_KEYS = ("caller", "call_set", "merged_from")

#: Header keys that may name the program, in the order they are asked. `COMMAND` is where the
#: VCF importer puts `##source`; in a `.gd` it is a command line, which names files as well.
_PROGRAM_KEYS = ("PROGRAM", "AUTHOR")


def call_set_in(metadata):
    """The call set name a file MutInt exported carries, or None."""
    return next((slug(value) for key in ("CALL_SET", "call_set")
                 for value in _values(metadata or {}, key)), None)


def from_headers(metadata, is_vcf=False):
    """`(caller, version)` a file's own header names; `(None, "")` when it names none.

    `#=CALLER` (or `##CALLER=`) is the explicit way to say it and accepts any name. A program
    line counts only when it names a caller known here.
    """
    metadata = metadata or {}
    named = next((slug(value) for key in ("CALLER", "caller")
                  for value in _values(metadata, key)), None)
    found, version = None, ""
    for key in _PROGRAM_KEYS + (("COMMAND",) if is_vcf else ()):
        for value in _values(metadata, key):
            caller = recognize(value)
            if caller and found is None:
                found, version = caller, version_in(value)
    if is_vcf and found is None and any(
            str(key).lower().startswith("gatkcommandline") for key in metadata):
        found = GATK
    if named:
        return named, version if found == named else ""
    return found, version


def slugs(names):
    """Callers to leave out, as they are stored and compared: from a list, or from the comma-
    separated text a URL carries. No blanks, no repeats, sorted."""
    if isinstance(names, str):
        names = names.split(",")
    found = {slug(str(name)) for name in names or ()}
    return tuple(sorted(found - {""}))


def label_list(names):
    """`GATK and CNVnator`."""
    labels = [label(name) for name in sorted(names, key=lambda name: (rank(name), name))]
    return " and ".join([", ".join(labels[:-1]), labels[-1]] if len(labels) > 1 else labels)
