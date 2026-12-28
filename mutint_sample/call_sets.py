"""Which call sets a sample holds: finding, creating, switching and deleting them.

`models.CallSet` says what a set is and `merged_calls` how several are read as one. This is
the write side, used by the importers, the Callers page and `./mutint delete_calls`.

**A sample shows one set's details.** Its header, what it was made from, whether it is a clone:
each file says these for itself, and the sample shows its **leading** set's -- the primary set
of the caller that leads (`callers.CALLERS`), breseq before GATK -- so the order the files were
imported in does not matter. What `metadata.csv` or a person says is kept over all of them.
"""

from dataclasses import dataclass

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from mutint_sample import callers
from mutint_sample.merged_calls import one_per_mutation, primary_calls
from mutint_sample.models import CallSet, Mutation, MutationCall, Sample, UncalledRegion

#: The `supplemental_data` groups a set keeps and its sample repeats while the set leads: the
#: headers of the file it came from, and what it was made from.
FILE_GROUPS = ("genome_diff", "vcf", Sample.INPUTS)
MIRRORED_GROUPS = FILE_GROUPS + (Sample.SEQUENCING,)

#: The `Sample.supplemental_data` group naming call sets that were deleted, so that a restore
#: from the edit history does not put one of their calls back.
DELETED = "deleted_call_sets"

#: The sample columns a set decides, kept in its `SAMPLE` group.
MIRRORED_FIELDS = ("source_name", "is_clonal")


class CallSetError(ValueError):
    """A call set cannot be used as asked; the message is for the person who asked."""


def sets_of(sample):
    if sample.pk is None:
        return []
    return list(CallSet.objects.filter(sample=sample).order_by("pk"))


def leading(sets):
    """The set that leads among one sample's, or None."""
    primary = [call_set for call_set in sets if call_set.is_primary]
    return min(primary, key=lambda s: (callers.rank(s.caller), s.caller), default=None)


def lead_of(sample):
    return leading(sets_of(sample))


def clean_name(text, what="call set"):
    """`text` as the name of a caller or call set, or `CallSetError`."""
    name = callers.slug(text)
    if not name:
        raise CallSetError("%r cannot be the name of a %s: use letters and digits."
                           % (text, what))
    if name == callers.MANUAL:
        raise CallSetError("%r is what mutations added by hand are called, so a %s cannot be."
                           % (name, what))
    return name


def spare_name(caller, version, taken):
    """What to call a second set of `caller`'s results: `breseq-0.40.0`, else `breseq-2`."""
    stem = clean_name("%s-%s" % (caller, version)) if version else caller
    name, number = stem, 1
    while name in taken:
        number += 1
        name = "%s-%d" % (stem[:46], number)
    return name


def sources_of(sample):
    """Where this sample's calls came from: each call set's name, the leading one first, then
    `manual` if anything was added by hand."""
    sets = sets_of(sample)
    lead = leading(sets)
    names = [call_set.name for call_set in sorted(sets, key=lambda one: (
        one != lead, callers.rank(one.caller), one.pk))]
    if by_hand(sample, names).exists():
        names.append(callers.MANUAL)
    return names


def source_choices(sample):
    """`[{name, label, counts}]` to choose among for a file, or `[]` where there is no choice."""
    by_name = {call_set.name: call_set for call_set in sets_of(sample)}
    names = sources_of(sample)
    if len(names) < 2:
        return []
    return [{"name": name,
             "label": by_name[name].label if name in by_name else callers.label(name),
             "counts": name not in by_name or by_name[name].is_primary} for name in names]


def by_hand(sample, names):
    """The calls no call set claims: hand-added ones, and those from before calls said who
    made them. Spelled out because `source` may be null, which no comparison matches."""
    return MutationCall.objects.filter(
        Q(source__isnull=True) | ~Q(source__in=names), sample=sample)


def _in_file(calls, ignored):
    return calls if ignored else calls.exclude(review=MutationCall.IGNORED)


@dataclass(frozen=True)
class Export:
    """What goes in one exported file, and whose results it says it is."""
    calls: object             # a queryset of `MutationCall`
    details: object           # the row whose `record(group)` holds the file's own header
    caller: str
    name: str                 # the call set it should land on again
    sources: tuple = ()

    @property
    def merged(self):
        return self.caller == callers.MERGED


def exported(sample, sources=None, ignored=False):
    """The `Export` of some of a sample's sources, or of everything that counts.

    One source is that caller's own file, a person being a source like any other. **Several are
    merged**: each mutation once, from the source that leads, because gdtools applies every line
    it is given and two lines for one mutation would apply it twice. Such a file is nobody's
    results and says so.

    A sample one caller was run on has one file, which carries what was added by hand as well:
    there is no other caller to tell it from.

    What somebody ignored is left out, as what they deleted is, unless `ignored`: an archive
    carries it and says so. Which callers an experiment counts has no say here.
    """
    sets = sets_of(sample)
    held = sources_of(sample)
    unknown = sorted(set(sources or ()) - set(held))
    if unknown:
        raise CallSetError("%s has no calls from %s." % (sample.label, ", ".join(unknown)))
    chosen = tuple(name for name in held if not sources or name in sources)
    by_name = {call_set.name: call_set for call_set in sets}
    names = [call_set.name for call_set in sets]
    lead = leading(sets)
    call_sets = [by_name[name] for name in chosen if name in by_name]

    if chosen == (callers.MANUAL,) and sources:
        details = CallSet()
        details.set_record(CallSet.COMPONENT, Sample.SEQUENCING, {
            "reference_genome": sample.sequencing.get("reference_genome", "")}, save=False)
        return Export(_in_file(by_hand(sample, names), ignored), details, callers.MANUAL, callers.MANUAL, chosen)

    calls = _in_file(MutationCall.objects.filter(sample=sample), ignored)
    if len(chosen) != len(held):
        wanted = Q(source__in=chosen)
        if callers.MANUAL in chosen:
            wanted |= Q(pk__in=by_hand(sample, names).values("pk"))
        calls = calls.filter(wanted)
    if len(chosen) > 1:
        # Asked for by name, a set counts whether or not it is its caller's primary one.
        calls = one_per_mutation(calls if sources else primary_calls(calls, ignored))
    if len(chosen) > 1 and len(sets) > 1:
        return Export(calls, CallSet(supplemental_data=sample.supplemental_data),
                      callers.MERGED, callers.MERGED, chosen)
    if not call_sets:
        return Export(calls, sample, callers.BRESEQ, callers.BRESEQ, chosen)
    [one] = call_sets
    return Export(calls, sample if lead is not None and one.pk == lead.pk else one,
                  one.caller, one.name, chosen)


def header_names(metadata, export, is_vcf=False):
    """The `(key, value)` lines a file needs so that importing it lands on this set again.

    Empty when its header already says so, or when saying nothing means the same, so a file
    with one caller's results comes back out as it went in.
    """
    found, _version = callers.from_headers(metadata, is_vcf)
    default = callers.VCF if is_vcf else callers.BRESEQ
    lines = []
    if (found or default) != export.caller:
        lines.append(("CALLER", export.caller))
    if export.name not in (export.caller, callers.VCF):
        lines.append(("CALL_SET", export.name))
    if export.merged:
        lines.append(("MERGED_FROM", ",".join(export.sources)))
    return lines


# --- writing --------------------------------------------------------------------------------


def make_primary(call_set):
    """Count this set and not its caller's others on the sample. No rebuild."""
    (CallSet.objects.filter(sample=call_set.sample_id, caller=call_set.caller, is_primary=True)
     .exclude(pk=call_set.pk).update(is_primary=False))
    if not call_set.is_primary:
        call_set.is_primary = True
        call_set.save(update_fields=["is_primary"])


def keep_details(sample, call_set, details, groups=None):
    """Keep what a file said on its call set, and show it on the sample if the set leads.

    Hand-added calls have no set to keep it on.
    """
    if call_set.pk is None:
        return
    for name, value in (groups or {}).items():
        call_set.set_record(CallSet.COMPONENT, name, value, save=False)
    if details:
        call_set.set_record(CallSet.COMPONENT, CallSet.SAMPLE,
                            dict(call_set.record(CallSet.SAMPLE), **details), save=False)
    call_set.save(update_fields=["supplemental_data"])
    lead = lead_of(sample)
    if groups and lead is not None and lead.pk == call_set.pk:
        _copy_groups(sample, call_set, groups)
        sample.save(update_fields=["supplemental_data"])


def follow_lead(sample, before):
    """Show the leading set's details on the sample, if it is not `before` that leads now.

    A column a person has changed since `before` set it stays as they left it.
    """
    lead = lead_of(sample)
    if lead is None:
        for group in ("genome_diff", "vcf"):
            sample.set_record(Sample.COMPONENT, group, {}, save=False)
        sample.save(update_fields=["supplemental_data"])
        return
    if before is None or before.pk == lead.pk:
        return
    was, now = before.record(CallSet.SAMPLE), lead.record(CallSet.SAMPLE)
    fields = [field for field in MIRRORED_FIELDS
              if field in now and field in was and getattr(sample, field) == was[field]]
    for field in fields:
        setattr(sample, field, now[field])
    _copy_groups(sample, lead, MIRRORED_GROUPS)
    sample.save(update_fields=fields + ["supplemental_data"])
    # What the sample was made from is now the new leading set's, and so are the runs it names.
    from mutint_sample import sequencing_runs
    sequencing_runs.refresh_from_inputs(sample)


def show_files(sample, call_set):
    """Make the sample say only what this set's file does: nothing yet, for one being
    imported, so that a `.gd` replaced by a VCF does not leave its header behind."""
    _copy_groups(sample, call_set, FILE_GROUPS)
    sample.save(update_fields=["supplemental_data"])


def _copy_groups(sample, call_set, groups):
    for group in groups:
        value = call_set.record(group)
        if group == Sample.SEQUENCING:
            if not value:
                continue
            value = dict(sample.sequencing, **value)
        sample.set_record(Sample.COMPONENT, group, value, save=False)


def write_to(sample, caller, name=None, version="", primary=None, file_name="",
             is_clonal=None, source_name=None, sequencing=None):
    """The call set an import writes to, made if the sample has none of that name.

    `(call set, whether it was there)`. `primary` None leaves the set as it is, and makes a new
    one primary when its caller has none.
    """
    name = name or caller
    call_set = CallSet.objects.filter(sample=sample, name=name).first()
    existed = call_set is not None
    if not existed:
        call_set = CallSet(sample=sample, name=name, is_primary=False)
    call_set.caller, call_set.version = caller, version
    call_set.file_name = (file_name or "")[:300]
    call_set.imported_at = timezone.now()
    details = {"source_name": source_name, "is_clonal": is_clonal}
    call_set.set_record(CallSet.COMPONENT, CallSet.SAMPLE,
                        {key: value for key, value in details.items() if value is not None},
                        save=False)
    call_set.set_record(CallSet.COMPONENT, Sample.SEQUENCING, sequencing or {}, save=False)
    for group in FILE_GROUPS:
        call_set.set_record(CallSet.COMPONENT, group, {}, save=False)
    call_set.save()
    if primary or not CallSet.objects.filter(sample=sample, caller=caller,
                                             is_primary=True).exists():
        make_primary(call_set)
    forgotten = sample.record(DELETED).get("names") or []
    if name in forgotten:
        sample.set_record(Sample.COMPONENT, DELETED,
                          {"names": [other for other in forgotten if other != name]})
    return call_set, existed


def deleted_names(sample_ids):
    """`{(sample id, call set name)}` of results that have been deleted and not imported again."""
    found = set()
    for sample in Sample.objects.filter(pk__in=list(sample_ids)):
        for name in sample.record(DELETED).get("names") or []:
            found.add((sample.pk, name))
    return found


# --- deleting -------------------------------------------------------------------------------


def select(experiment, caller=None, name=None, sample_ids=None):
    """The call sets of an experiment by caller (every run of it) or by name."""
    from mutint_experiment import paths

    found = CallSet.objects.filter(**{"sample__" + paths.to_experiment(): experiment})
    if caller:
        found = found.filter(caller=caller)
    if name:
        found = found.filter(name=name)
    if sample_ids is not None:
        found = found.filter(sample_id__in=list(sample_ids))
    return found.select_related("sample__population").order_by("pk")


def calls_in(call_sets):
    """Every call the given sets hold."""
    names = {}
    for call_set in call_sets:
        names.setdefault(call_set.name, []).append(call_set.sample_id)
    wanted = Q(pk__in=[])
    for name, sample_ids in names.items():
        wanted |= Q(source=name, sample_id__in=sample_ids)
    return MutationCall.objects.filter(wanted)


def deletion_counts(experiment, call_sets):
    """What deleting these sets would take: `{samples, calls, mutations, edited}`.

    `mutations` are those no other caller or person supports, and `edited` the calls somebody
    changed by hand, which keep their caller's name and so go with it.
    """
    from mutint_curate.history import hand_edits

    call_sets = list(call_sets)
    calls = calls_in(call_sets)
    ids = set(calls.values_list("mutation_id", flat=True))
    kept = set(MutationCall.objects.filter(mutation_id__in=ids)
               .exclude(pk__in=calls.values("pk")).values_list("mutation_id", flat=True))
    return {"samples": len({call_set.sample_id for call_set in call_sets}),
            "calls": calls.count(),
            "mutations": len(ids - kept),
            "edited": sum(1 for call_set in call_sets
                          for edit in hand_edits(experiment, call_set) if edit.now)}


def delete(experiment, call_sets, reason="calls deleted"):
    """Delete call sets, their calls and uncalled regions, and the mutations nobody else calls.

    Returns the counts `deletion_counts` gives. Reads, coverage and the report are the
    sample's and stay, and so do hand-added calls. Where a caller's primary set goes and it has
    others on that sample, the one imported last becomes primary. **Not logged, so not undone
    from the edit history**: importing the file again is the way back. The caller holds the
    import lock, and runs the rebuilds this asks for.
    """
    from mutint_common.plugin_registry import run_call_sets_changed_hooks
    from mutint_common.rebuild_registry import request_rebuild

    call_sets = list(call_sets)
    counts = deletion_counts(experiment, call_sets)
    if not call_sets:
        return counts
    with transaction.atomic():
        leads = {call_set.sample_id: lead_of(call_set.sample) for call_set in call_sets}
        calls = calls_in(call_sets)
        mutation_ids = set(calls.values_list("mutation_id", flat=True))
        calls.delete()
        for call_set in call_sets:
            UncalledRegion.objects.filter(sample=call_set.sample_id,
                                          source=call_set.name).delete()
        CallSet.objects.filter(pk__in=[call_set.pk for call_set in call_sets]).delete()
        Mutation.objects.filter(pk__in=mutation_ids, mutationcall__isnull=True).delete()

        for call_set in call_sets:
            others = CallSet.objects.filter(sample=call_set.sample_id, caller=call_set.caller)
            if others and not any(other.is_primary for other in others):
                make_primary(max(others, key=lambda other: (
                    other.imported_at is not None, other.imported_at, other.pk)))
        for sample_id, before in leads.items():
            sample = Sample.objects.get(pk=sample_id)
            gone = {call_set.name for call_set in call_sets if call_set.sample_id == sample_id}
            sample.set_record(Sample.COMPONENT, DELETED, {"names": sorted(
                gone | set(sample.record(DELETED).get("names") or []))})
            follow_lead(sample, before)
    run_call_sets_changed_hooks(experiment.pk, sorted(leads))
    request_rebuild(experiment.pk, reason=reason)
    return counts


def use(experiment, call_set):
    """Count this set instead of its caller's other one. The caller runs the rebuilds.

    Changes which calls count and nothing that is stored for the sample: its reads, coverage
    and report stay the ones that came with the set imported as primary.
    """
    from mutint_common.plugin_registry import run_call_sets_changed_hooks
    from mutint_common.rebuild_registry import request_rebuild

    with transaction.atomic():
        before = lead_of(call_set.sample)
        make_primary(call_set)
        follow_lead(call_set.sample, before)
    run_call_sets_changed_hooks(experiment.pk, [call_set.sample_id])
    request_rebuild(experiment.pk, reason="primary call set changed")
