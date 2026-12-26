"""Where the callers run on a sample disagree about a mutation in it.

One definition, for the marks in a table's cells, the Disagreements tab and the Overview. They
disagree when

- one that was run there **could have reported the mutation and did not**
  (`callers.Caller.can_report`: GATK's silence about an IS element insertion says nothing), or
- their **frequencies differ by more than `APART`**.

Only callers that count are asked. **A person settles it**: by ignoring a call, after which that
caller has no say about this mutation here; by keeping one (`MutationCall.review`); or by having
added the mutation by hand.

`js/caller_marks.js` is a port, for a table that hides callers without a round trip.
`tests/test_agreement.py` holds the two to each other.
"""

import json
from collections import Counter
from dataclasses import dataclass

from mutint_experiment import paths
from mutint_experiment.caller_policy import all_not_counted, not_counted, not_counted_by_id
from mutint_sample import callers
from mutint_sample.breseq_report import frequency_text
from mutint_sample.merged_calls import primary_calls
from mutint_sample.models import CallSet, Mutation, MutationCall

#: How far apart two callers' frequencies may be and still agree.
APART = 0.1


@dataclass(frozen=True)
class Word:
    """What one call says, as `compare` needs it."""
    caller: str
    frequency: object = None
    present: bool = True
    review: object = None


@dataclass(frozen=True)
class Verdict:
    found: tuple = ()        # the callers reporting it, the leading one first
    missed: tuple = ()       # those that could have and did not
    apart: bool = False
    settled: bool = False

    @property
    def disagree(self):
        return bool(self.found) and not self.settled and bool(self.missed or self.apart)

    @property
    def mark(self):
        """The letters of the callers that found it, where another did not; `≠` where their
        frequencies differ."""
        if not self.disagree:
            return ""
        letters = "".join(callers.get(key).mark for key in self.found) if self.missed else ""
        return letters + ("\u2260" if self.apart else "")


def order(keys):
    return tuple(sorted(keys, key=lambda key: (callers.rank(key), key)))


def compare(run, words, able):
    """The `Verdict` on one mutation in one sample.

    `run` is the callers that count and were run there, `words` the `Word`s of the callers that
    count, and `able` the callers that could report such a mutation.
    """
    ignored = {word.caller for word in words if word.review == MutationCall.IGNORED}
    said = [word for word in words
            if word.present is True and word.review != MutationCall.IGNORED]
    highest = {}
    for word in said:
        if word.frequency is not None:
            highest[word.caller] = max(word.frequency, highest.get(word.caller, 0))
    found = {word.caller for word in said}
    # A little slack, so that 0.4 and 0.3 are not apart by the width of a float.
    apart = bool(highest) and max(highest.values()) - min(highest.values()) > APART + 1e-9
    return Verdict(
        found=order(found),
        missed=order(key for key in run if key in able and key not in found | ignored),
        apart=apart,
        settled=callers.MANUAL in found or any(
            word.review == MutationCall.KEPT for word in said))


def size_of(mutation_type, feature_length, sequence_change):
    """How many bases a mutation inserts, deletes or repeats."""
    if mutation_type in ("INS", "SUB"):
        return max(feature_length or 0, len(sequence_change or ""))
    return feature_length or 1


def able_to_report(keys, mutation_type, feature_length, sequence_change):
    size = size_of(mutation_type, feature_length, sequence_change)
    return [key for key in keys if callers.get(key).can_report(mutation_type, size)]


def callers_run(sample_ids):
    """`{sample id: [caller, ...]}`, the leading one first; a sample with none is absent."""
    run = {}
    for sample_id, caller in (CallSet.objects.filter(sample_id__in=list(sample_ids),
                                                     is_primary=True)
                              .values_list("sample_id", "caller")):
        run.setdefault(sample_id, []).append(caller)
    return {sample_id: list(order(keys)) for sample_id, keys in run.items()}


def callers_of(experiment):
    """Every caller run on some sample of the experiment, the leading one first."""
    return list(order(CallSet.objects.filter(**{"sample__" + paths.to_experiment(): experiment})
                      .order_by().values_list("caller", flat=True).distinct()))


def has_several(experiment):
    """Whether there is anything to compare: the gate on every control and column this adds."""
    return len(callers_of(experiment)) > 1


def choices(experiment_id):
    """`[{key, label, counts}]`: the callers somebody can leave out of this experiment, or `[]`
    where one was run. `callers.MANUAL` is among them if anything was added by hand."""
    keys = callers_of(experiment_id)
    if len(keys) < 2:
        return []
    calls = MutationCall.objects.filter(
        **{paths.to_experiment_id(paths.FROM_CALL): experiment_id})
    if (calls.filter(source=callers.MANUAL).exists()
            or calls.filter(source__isnull=True).exists()):
        keys.append(callers.MANUAL)
    left_out = not_counted_by_id(experiment_id)
    return [{"key": key, "label": callers.label(key), "counts": key not in left_out}
            for key in keys]


#: What a call's fifth field in `said` is, beside "" for one that counts.
IGNORED, KEPT, NOT_COUNTED = "i", "k", "x"


def said(sample_ids, mutation_ids, left_out=None):
    """`{(sample id, mutation id): [[caller, text, frequency, polymorphic, state], ...]}`: what
    each caller reported, for a page that shows it, the leading one first.

    `left_out` is `{sample id: callers its experiment does not count}`. The order is
    `counted_calls`', so the first whose state is "" or `KEPT` is the call the page shows.
    """
    left_out = left_out or {}
    sample_ids = list(sample_ids)
    caller_of = {(sample_id, name): caller for sample_id, name, caller in
                 CallSet.objects.filter(sample_id__in=sample_ids)
                 .values_list("sample_id", "name", "caller")}
    found = {}
    for pk, sample_id, mutation_id, source, frequency, review in (
            primary_calls(MutationCall.objects.filter(
                sample_id__in=sample_ids, mutation_id__in=list(mutation_ids), present=True),
                ignored=True)
            .order_by().values_list("pk", "sample_id", "mutation_id", "source", "frequency",
                                    "review").iterator(chunk_size=5000)):
        caller = caller_of.get((sample_id, source), callers.MANUAL)
        text, polymorphic = frequency_text(frequency)
        state = (IGNORED if review == MutationCall.IGNORED
                 else NOT_COUNTED if caller in left_out.get(sample_id, ())
                 else KEPT if review == MutationCall.KEPT else "")
        found.setdefault((sample_id, mutation_id), []).append((
            (frequency is None, callers.rank(caller), -(frequency or 0), pk),
            [caller, text, frequency, int(polymorphic), state]))
    return {pair: [word for _key, word in sorted(words, key=lambda item: item[0])]
            for pair, words in found.items()}


def verdict_of(run, words, able):
    """`compare`, from the lists `said` gives."""
    reviews = {IGNORED: MutationCall.IGNORED, KEPT: MutationCall.KEPT}
    return compare(run, [Word(caller, frequency, True, reviews.get(state))
                         for caller, _text, frequency, _p, state in words
                         if state != NOT_COUNTED], able)


#: What a word is called where a page lists it.
STATES = {"": "", KEPT: "kept", IGNORED: "ignored", NOT_COUNTED: "not counted"}


def for_rows(experiment, sample, given, hidden=()):
    """Give each of one sample's `build_rows` rows `callers`: what every caller said of it.

    `{words: [{label, text, state}], mark, disagree, silent: [label, ...], json}`, where
    `silent` is those that were run, could have reported it and did not, and `json` is what the
    Ignore and Keep menu reads (`caller_marks.js`). `hidden` is the reader's own.
    """
    uncounted = set(not_counted(experiment))
    left_out = uncounted | set(hidden)
    run = [key for key in callers_run([sample.id]).get(sample.id, ()) if key not in left_out]
    found = said([sample.id], [row["mutation_id"] for row in given], {sample.id: left_out})
    kinds = {pk: rest for pk, *rest in Mutation.objects.filter(
        pk__in=[row["mutation_id"] for row in given])
        .values_list("pk", "mutation_type", "feature_length", "sequence_change")}
    for row in given:
        words = found.get((sample.id, row["mutation_id"]), [])
        verdict = verdict_of(run, words, able_to_report(run, *kinds[row["mutation_id"]]))
        row["callers"] = {
            "words": [{"key": word[0], "label": callers.label(word[0]), "text": word[1],
                       "state": ("hidden" if word[4] == NOT_COUNTED and word[0] not in uncounted
                                 else STATES[word[4]])} for word in words],
            "mark": verdict.mark, "disagree": verdict.disagree,
            "silent": [callers.label(key) for key in verdict.missed] if verdict.found else [],
            "json": json.dumps(words)}
    return given


def left_out_by_sample(samples):
    """`{sample id: callers its experiment does not count}`, for samples of any experiments."""
    by_experiment = all_not_counted()
    if not by_experiment:
        return {}
    return {sample.id: by_experiment[sample.population.experiment_id] for sample in samples
            if sample.population.experiment_id in by_experiment}


def described(keys):
    """Callers for a page's script: `[{key, label, mark}]`."""
    return [{"key": key, "label": callers.label(key), "mark": callers.get(key).mark}
            for key in keys]


@dataclass(frozen=True)
class Row:
    """One mutation in one sample, and what the callers run there say of it."""
    sample_id: int
    mutation_id: int
    mutation_type: str
    words: tuple
    verdict: Verdict
    able: tuple = ()


def rows(experiment, sample_ids):
    """A `Row` for each mutation in each sample more than one counted caller was run on, the
    ancestor's mutations subtracted."""
    from mutint_experiment.ancestor import exclude_ancestry

    left_out = set(not_counted(experiment))
    run = {sample_id: [key for key in keys if key not in left_out]
           for sample_id, keys in callers_run(sample_ids).items()}
    run = {sample_id: keys for sample_id, keys in run.items() if len(keys) > 1}
    if not run:
        return []
    caller_of = {(sample_id, name): caller for sample_id, name, caller in
                 CallSet.objects.filter(sample_id__in=run)
                 .values_list("sample_id", "name", "caller")}
    words, what = {}, {}
    calls = exclude_ancestry(primary_calls(MutationCall.objects.filter(sample_id__in=run),
                                           ignored=True), experiment.id)
    for (sample_id, mutation_id, source, frequency, present, review, kind, length,
         change) in calls.order_by().values_list(
             "sample_id", "mutation_id", "source", "frequency", "present", "review",
             "mutation__mutation_type", "mutation__feature_length",
             "mutation__sequence_change").iterator(chunk_size=5000):
        caller = caller_of.get((sample_id, source), callers.MANUAL)
        if caller in left_out:
            continue
        words.setdefault((sample_id, mutation_id), []).append(
            Word(caller, frequency, present, review))
        what[mutation_id] = (kind, length, change)
    found = []
    for (sample_id, mutation_id), said in words.items():
        able = able_to_report(run[sample_id], *what[mutation_id])
        found.append(Row(sample_id, mutation_id, what[mutation_id][0], tuple(said),
                         compare(run[sample_id], said, able), tuple(able)))
    return found


def summary(experiment, sample_ids):
    """The Overview's table: `{samples, disagree, rows: [{found, n, only}]}`, or None with
    nothing to compare.

    `n` counts a mutation once in each sample. `only` is how many of one caller's no
    other caller run there could have reported, which is no disagreement.
    """
    given = rows(experiment, sample_ids)
    if not given:
        return None
    n, only = Counter(), Counter()
    for row in given:
        if row.verdict.found:
            n[row.verdict.found] += 1
            only[row.verdict.found] += (len(row.verdict.found) == 1
                                        and not set(row.able) - set(row.verdict.found))
    return {"samples": len({row.sample_id for row in given}),
            "disagree": sum(1 for row in given if row.verdict.disagree),
            "rows": [{"found": " and ".join(callers.label(key) for key in found),
                      "single": len(found) == 1, "n": count, "only": only[found]}
                     for found, count in sorted(n.items(),
                                                key=lambda item: (-len(item[0]), -item[1]))]}
