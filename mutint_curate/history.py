"""Applying mutation edits, and reconstructing what the mutations were at any earlier point.

Three ideas, in order of how much they depend on each other.

**A change is a call appearing or disappearing.** `apply_edits` is the only writer
of `MutationCall` in this app, and it writes the log in the same transaction as the rows,
so there is no state in which a row moved and the log did not.

**A version is an edit set.** The rows in an edit set are what that version did. There is no
snapshot table -- the state at a version is *derived*, by taking the live state and undoing
every edit set newer than it, newest first. That is `state_after`. Snapshots would have to be
written on every edit and kept consistent with a log that already says the same thing.

**Restoring is a new change, not a rewind.** `restore` diffs the live state against
`state_after(...)` and applies the difference as a fresh edit set with `kind=RESTORE`. The log
is never rewritten, restoring twice to the same point is a no-op the second time, and a restore
can itself be restored past -- because by the time you look back at it, it is just another
edit set with rows in it.

The identity of a call, throughout, is `(sample_id, mutation_key, source)` and
deliberately **not** its primary key. A restored row is a new row with a new pk, and the
Mutation it points at may itself have been recreated -- see `mutation_key`. Two calls
can legitimately share that key (nothing in the schema forbids it), so the state maps a key to
a *list* and the diff compares lengths.

Edit sets are ordered by **primary key, not by `created_at`**, wherever "newer than" is being
decided. The timestamp is what a person picks a version by and is what the history page shows;
the pk is what guarantees a total order, which two edit sets written in the same microsecond
would otherwise not have.
"""

import logging
from collections import namedtuple

from django.db import transaction

from mutint_experiment.permissions import ExperimentLocked
from mutint_curate.models import (
    KIND_EDIT, KIND_RESTORE, KIND_REVIEW, OP_ADD, OP_REMOVE,
    MutationEdit, MutationEditSet,
)
from mutint_import.annotate.annotator import ANNOTATION_KEYS
from mutint_import import identity as mutation_rows
from mutint_import.gd_import import LINK_KEYS, LINKS_RECORD, repoint_links, synthesize_sequence_change
from mutint_sample.models import Mutation, MutationCall
from mutint_experiment import paths

logger = logging.getLogger(__name__)

#: Every column of MutationCall except the two foreign keys and the pk. Snapshotted whole
#: so a removal can be undone exactly: a restore that guessed at `frequency` or dropped the
#: caller's evidence would put back a row that renders differently from the one deleted.
#:
#: `evidence` is one entry here where four used to be, and the list is what keeps that from
#: mattering to stored blobs: `_call_kwargs` builds its kwargs by walking this tuple and
#: calling `snapshot.get(field)`, so the retired keys left behind in older
#: `MutationEdit.snapshot` blobs are simply never read again, and a blob written before
#: `evidence` existed restores with it null. No migration either way.
CALL_FIELDS = (
    "present", "evidence", "frequency", "source", "supplemental_data", "review",
)

#: Keys of a stored GenomeDiff record that are not about what the mutation is: the line's own
#: bookkeeping, one sample's frequency, and the links a call holds for itself.
RECORD_BOOKKEEPING = ("type", "id", "parent_ids", "frequency") + LINK_KEYS

#: A mutation's identity where it has no `allele_key`, and columns to put back either way.
#: Together with the experiment they are what lets a swept Mutation row be recreated as the
#: same mutation rather than as a new one.
MUTATION_KEY_FIELDS = mutation_rows.COLUMN_FIELDS

#: The join from a MutationCall up to its experiment. Spelled once here; it is the same
#: traversal `mutint_sample.util` and `mutint_filter.util` use.
_EXPERIMENT_PATH = paths.to_experiment(paths.FROM_CALL)


# --- snapshotting ---------------------------------------------------------------------------


def call_snapshot(call):
    """Every column of a MutationCall, JSON-safe.

    Every field goes in as it stands. `frequency` used to be stringified here and rebuilt with
    `Decimal(...)` on the way out, because JSON cannot carry a `Decimal` and a round trip
    through float would have moved the value. It is a float now, which JSON carries natively
    and `json` round-trips exactly, so the detour is gone.
    """
    return {field: getattr(call, field) for field in CALL_FIELDS}


def _call_kwargs(snapshot):
    """A snapshot back into constructor kwargs."""
    kwargs = {}
    for field in CALL_FIELDS:
        value = snapshot.get(field)
        # Coerced rather than trusted: a snapshot written before `frequency` became a float
        # holds a *string*, and restoring one would put a string in a float column.
        if field == "frequency" and value is not None:
            try:
                value = float(value)
            except (TypeError, ValueError):
                value = None
        # Not nullable, and absent from a snapshot written before it was captured.
        if field == "supplemental_data":
            value = value or {}
        kwargs[field] = value
    return kwargs


def moved_snapshot(call):
    """`call`'s snapshot for putting it on a *different* mutation, or in another sample.

    Its links come along and nothing else that arrived with the import does: a VCF record is
    exported verbatim, and it describes the mutation this call is leaving. A delete or a
    restore keeps the whole container, because there the mutation is the same one.
    """
    snapshot = call_snapshot(call)
    links = call.record(LINKS_RECORD)
    snapshot["supplemental_data"] = (
        {MutationCall.COMPONENT: {LINKS_RECORD: links}} if links else {})
    return snapshot


def record_details(genome_diff):
    """What a GenomeDiff record says the mutation *is*, comparable between two records.

    As text, because the parser leaves an optional key a string where the form makes it a
    number.
    """
    return {key: str(value) for key, value in (genome_diff or {}).items()
            if key not in RECORD_BOOKKEEPING and key not in ANNOTATION_KEYS
            and not key.startswith("html_") and value not in (None, "")}


def mutation_identity(mutation):
    """Enough of a Mutation to recreate it as *the same* mutation.

    The allele key and the columns matched on without one, plus the columns that carry everything renderable.
    `supplemental_data` holds the record `to_gd_line()` round-trips for `gdtools APPLY` and `annotation` is what the
    breseq-style tables render from, so a mutation recreated without them would come back
    displayable-but-degraded rather than identical.
    """
    identity = {field: getattr(mutation, field) for field in MUTATION_KEY_FIELDS}
    identity["allele_key"] = mutation.allele_key
    # The whole container, not core's record alone. A plugin's import record has to come
    # back with the row -- `_delete_all_orphaned_mutations` hard-deletes a mutation whose
    # last call goes, and a restore mints a fresh row from this blob. Carrying only what core
    # knows about is exactly the "a field missing from it is a field a restore silently
    # drops" failure `MutationEdit` warns of, one level down.
    identity["supplemental_data"] = mutation.supplemental_data
    identity["annotation"] = mutation.annotation
    identity["product"] = mutation.product
    identity["protein_change"] = mutation.protein_change
    # Not part of the identity: what a recreated row's links have to be followed from.
    identity["mutation_id"] = mutation.pk
    return identity


def genome_diff_from(identity):
    """The GenomeDiff record inside a logged identity's container.

    The identity carries `supplemental_data` whole so a foreign key survives a restore; a
    caller asking "did the mutation change" wants core's record out of it.
    """
    container = identity.get("supplemental_data") or {}
    return container.get(Mutation.COMPONENT, {}).get(Mutation.GENOME_DIFF) or {}


def mutation_key(mutation):
    """A mutation's stable identity, as a hashable tuple.

    Deliberately not the primary key. `_delete_all_orphaned_mutations` can sweep a Mutation
    whose last call this app removed, and a later restore recreates it
    with a *new* pk for the same biological mutation. Keying the state map
    on pk would make that restore look like a different mutation entirely.
    """
    if mutation.allele_key:
        return (mutation.seq_id, mutation.allele_key)
    return tuple(getattr(mutation, field) for field in MUTATION_KEY_FIELDS)


def key_from_identity(identity):
    """The same key, from a logged `mutation_identity` blob rather than a live row.

    JSON round-tripping turns tuples into lists and leaves everything else alone, so this
    rebuilds the tuple explicitly rather than trusting whatever came back.
    """
    if identity.get("allele_key"):
        return (identity.get("seq_id"), identity["allele_key"])
    return tuple(identity.get(field) for field in MUTATION_KEY_FIELDS)


def keyed_identity(experiment, identity):
    """A logged identity, given the allele key it would have if it were written now.

    An experiment that was emptied and imported again matches by key, while its log still
    holds identities from before. Left alone they would match no row, and restoring one would
    put an unkeyed mutation back -- which turns keys off for the whole experiment.
    """
    if identity.get("allele_key"):
        return identity
    kind = identity.get("mutation_type")
    record = genome_diff_from(identity)
    if not record:
        record = {"type": kind, "seq_id": identity.get("seq_id"),
                  "position": identity.get("start_position"),
                  "size": identity.get("feature_length"),
                  "new_seq": identity.get("sequence_change")}
        if kind not in ("SNP", "INS", "SUB"):
            record["change"] = record.pop("new_seq")
    placed, key = mutation_rows.place(experiment, record)
    if key is None:
        return identity
    updated = dict(identity, allele_key=key)
    if genome_diff_from(identity):
        updated.update(
            start_position=placed.get("position"), mutation_type=placed["type"],
            feature_length=placed.get("size"),
            sequence_change=synthesize_sequence_change(placed)[:200])
        container = dict(identity["supplemental_data"])
        container[Mutation.COMPONENT] = dict(container[Mutation.COMPONENT],
                                             **{Mutation.GENOME_DIFF: placed})
        updated["supplemental_data"] = container
    return updated


def _entry(sample_id, identity, snapshot, mutation=None, call=None,
           source_sample_id=None):
    """One call in a state map -- live or reconstructed."""
    return {
        "sample_id": sample_id,
        "identity": identity,
        "snapshot": snapshot,
        "mutation": mutation,
        "call": call,
        "source_sample_id": source_sample_id,
    }


def _entry_key(entry):
    return (entry["sample_id"], key_from_identity(entry["identity"]),
            entry["snapshot"].get("source"))


# --- applying -------------------------------------------------------------------------------


def mutation_for_identity(experiment, identity):
    """The experiment's row holding `identity`, minted if it has none. `(row, created)`.

    The same lookup `gd_import` makes, so a row minted here is the row
    a re-import would have produced -- and a later import finds it rather than adding a second.
    That single behavior is what both callers want and why it is one function: `_resolve_mutation`
    puts a swept mutation back, and `mutation_edit_apply` moves calls onto the row that
    already holds the corrected values or onto a new one, which is the same question asked with
    a different motive.

    `created` matters to a caller because the promoted annotation columns are not part of the
    identity: a row minted here has them empty and needs `record_builder.apply_annotation`,
    while one that was already here keeps what it has.
    """
    return mutation_rows.find_or_create(
        experiment, identity,
        defaults={
            "supplemental_data": identity.get("supplemental_data") or {},
            "annotation": identity.get("annotation"),
            "product": identity.get("product") or "",
            "protein_change": identity.get("protein_change") or "",
        })


def rewrite_record(mutation, identity):
    """Give a row the record and display values `identity` carries. Its key does not move."""
    mutation.supplemental_data = identity.get("supplemental_data") or {}
    mutation.annotation = identity.get("annotation")
    mutation.product = identity.get("product") or ""
    mutation.protein_change = identity.get("protein_change") or ""
    mutation.save()


def _resolve_mutation(experiment, mutation, identity):
    """The Mutation row an addition should point at, recreating it if it has been swept."""
    if mutation is not None and mutation.pk is not None:
        live = Mutation.objects.filter(pk=mutation.pk).first()
        # The row has to still *be* the mutation the identity describes. It is not enough that
        # it exists: `apply_mutation_edit` moves a row's fields while keeping its primary key,
        # so a restore to before an edit arrives here holding the old identity and a row that
        # has since become something else. Returning it would put the call back on the
        # edited mutation and report success, leaving the restore silently undone.
        if live is not None and mutation_key(live) == key_from_identity(identity):
            return live

    recreated, created = mutation_for_identity(experiment, identity)
    if created:
        logger.info("recreated mutation %s for experiment %s from a change-log snapshot",
                    recreated.pk, experiment.id)
    return recreated


@transaction.atomic
def apply_edits(experiment, user, kind, removals=(), additions=(), note="",
                  restored_to=None, moves=(), reapplying=False):
    """Write an edit set and make it true. The only writer of MutationCall here.

    removals   MutationCall instances to delete.
    additions  entry dicts (see `_entry`): the target sample id, the mutation identity, the
               call snapshot, and optionally the live Mutation and a source sample.
    moves      `(sample_id, old mutation id, new mutation id)` for calls going from one row to
               another, so `before` and `within` links to them follow.
    reapplying whether these are edits kept across an import (`reapply`), whose records have
               to be put back as a restore's do.

    Returns the edit set, or None if there was nothing to do. An empty edit set would be a
    history entry recording that nothing happened -- noise on the page, and a step
    `state_after` would walk for no reason.

    The rebuild is deliberately *not* done here; `rebuild_after_edit` runs it outside this
    transaction, for the reason `gd_import` runs its own after committing: a rebuild is long
    and reads what was just written, and holding a write transaction open across it would make
    every concurrent edit queue behind it.
    """
    # Defense in depth. Every caller checks permission first, and this trusts none of them:
    # it is the lowest layer that still knows which experiment it is writing to, and a new
    # write path added later is exactly the thing that forgets. Raising rather than returning
    # None because a silent no-op here would read as "there was nothing to do".
    if experiment is not None and experiment.is_locked:
        raise ExperimentLocked(experiment.lock_message())

    removals = list(removals)
    additions = list(additions)
    if not removals and not additions:
        return None

    edit_set = MutationEditSet.objects.create(
        experiment=experiment,
        created_by=user if getattr(user, "is_authenticated", False) else None,
        kind=kind,
        note=note,
        restored_to=restored_to)

    edits = []

    for call in removals:
        edits.append(MutationEdit(
            edit_set=edit_set,
            operation=OP_REMOVE,
            sample_id=call.sample_id,
            mutation=call.mutation,
            snapshot=call_snapshot(call),
            mutation_identity=mutation_identity(call.mutation)))

    moves = list(moves)
    leaving = [call.pk for call in removals]
    for entry in additions:
        identity = entry["identity"]
        resolved = _resolve_mutation(experiment, entry.get("mutation"), identity)
        if kind == KIND_RESTORE or reapplying:
            was = getattr(entry.get("mutation"), "pk", None)
            if not reapplying:
                was = identity.get("mutation_id") or was
            moves.append((entry["sample_id"], was, resolved.pk))
            # A change to the record alone left the row's key where it was, so the row found
            # is the right one holding the wrong record. Its own calls all have to be on the
            # way out: another sample still observing it is still observing it as it is.
            if (record_details(resolved.genome_diff)
                    != record_details(genome_diff_from(identity))
                    and not resolved.mutationcall_set.exclude(pk__in=leaving).exists()):
                rewrite_record(resolved, identity)
        created = MutationCall.objects.create(
            sample_id=entry["sample_id"],
            mutation=resolved,
            **_call_kwargs(entry["snapshot"]))
        edits.append(MutationEdit(
            edit_set=edit_set,
            operation=OP_ADD,
            sample_id=entry["sample_id"],
            mutation=resolved,
            source_sample_id=entry.get("source_sample_id"),
            snapshot=call_snapshot(created),
            mutation_identity=identity))

    if removals:
        MutationCall.objects.filter(
            pk__in=leaving).delete()
    repoint_links(moves)

    MutationEdit.objects.bulk_create(edits)
    return edit_set


@transaction.atomic
def apply_mutation_edit(experiment, user, mutation, identity, note=""):
    """Change a mutation's own fields, everywhere it is observed. One edit set.

    The calls are logged as **removed and re-added**, which is not bookkeeping: the log
    is keyed on `(sample_id, mutation_key, source)`, and `mutation_key` is derived from the
    fields that change. Move a Mutation without saying so and `live_state` starts computing a
    different key than every earlier entry recorded, with no edit set for `state_after` to
    undo -- so "restore to before the edit" would silently leave the edit in place.

    What is *not* re-created is the Mutation row. `_resolve_mutation` returns the row it is
    handed, so the additions point back at the one the removals came off, and its primary key
    never moves. That matters because Mutation ids are stored as bare integers, with no foreign
    key, in mutint-phylogeny's `branch_mutations` and in every exported CSV -- and nothing
    refreshes them. What mutint-phylogeny does on a mutation edit is throw its cached trees
    away, which corrects the ids it held by no longer holding them; an exported CSV is not
    even reachable to correct. Minting a new row would leave all of that pointing at a
    mutation with no calls; reusing it leaves them resolving, to the corrected call.

    The order below is the whole of this function. The removal snapshots have to be taken
    **before** the row moves, or both sides of the edit set would record the new identity and
    `state_after` would read the edit as having changed nothing.
    """
    if experiment is not None and experiment.is_locked:
        raise ExperimentLocked(experiment.lock_message())

    calls = list(calls_for(experiment).filter(mutation=mutation))
    if not calls:
        # Nothing observes it, so there is no state to move and nothing to log. The row is
        # left alone rather than edited in silence.
        return None

    before = mutation_identity(mutation)
    edit_set = MutationEditSet.objects.create(
        experiment=experiment,
        created_by=user if getattr(user, "is_authenticated", False) else None,
        kind=KIND_EDIT,
        note=note)

    edits = [
        MutationEdit(
            edit_set=edit_set,
            operation=OP_REMOVE,
            sample_id=call.sample_id,
            mutation=mutation,
            snapshot=call_snapshot(call),
            mutation_identity=before)
        for call in calls
    ]

    for field in MUTATION_KEY_FIELDS:
        setattr(mutation, field, identity.get(field))
    mutation.allele_key = identity.get("allele_key") or None
    rewrite_record(mutation, identity)

    for call in calls:
        created = MutationCall.objects.create(
            sample_id=call.sample_id,
            mutation=mutation,
            **_call_kwargs(moved_snapshot(call)))
        edits.append(MutationEdit(
            edit_set=edit_set,
            operation=OP_ADD,
            sample_id=call.sample_id,
            mutation=mutation,
            snapshot=call_snapshot(created),
            mutation_identity=identity))

    MutationCall.objects.filter(
        pk__in=[call.pk for call in calls]).delete()
    MutationEdit.objects.bulk_create(edits)
    return edit_set


@transaction.atomic
def review_calls(experiment, user, calls, review, note=""):
    """Mark `calls` ignored, kept or, with None, undecided. One edit set, or None where they all
    say so already.

    Logged as a removal and an addition, like any other edit, so the state before it can be
    rebuilt; the rows themselves are changed where they stand.
    """
    if experiment is not None and experiment.is_locked:
        raise ExperimentLocked(experiment.lock_message())
    calls = [call for call in calls if call.review != review]
    if not calls:
        return None
    edit_set = MutationEditSet.objects.create(
        experiment=experiment,
        created_by=user if getattr(user, "is_authenticated", False) else None,
        kind=KIND_REVIEW, note=note)
    edits = []
    for call in calls:
        identity, before = mutation_identity(call.mutation), call_snapshot(call)
        for operation, snapshot in ((OP_REMOVE, before), (OP_ADD, dict(before, review=review))):
            edits.append(MutationEdit(
                edit_set=edit_set, operation=operation, sample_id=call.sample_id,
                mutation=call.mutation, snapshot=snapshot, mutation_identity=identity))
    MutationCall.objects.filter(pk__in=[call.pk for call in calls]).update(review=review)
    MutationEdit.objects.bulk_create(edits)
    return edit_set


def rebuild_after_edit(experiment):
    """Recompute what an edit invalidated. Call outside the transaction.

    **Unnarrowed by name, and narrowed by scope.** Both halves matter and they are different
    questions.

    Never narrowed with `only=`, unlike `mutint_experiment.samples.rebuild_after_structural_change`
    -- a renumber provably cannot change a mutation count, while adding or removing an
    call changes every derived thing an experiment has.

    That used to have a second and sharper reason: mutint-fixation cached MutationCall
    *ids*, in a column only its delete-and-recompute rebuild cleared, and those are rows this
    module hard-deletes. Fixation stores nothing now, so no registered rebuild holds an
    call id and that particular trap is gone. The first reason stands on its own.

    But `request_rebuild` marks the **site-scoped** totals stale too, correctly, and running
    them here made a single delete recount every MutationCall in the installation --
    measured at 4.9 seconds for the read half alone on a 74,859-row database, which is exactly
    the cost `rebuild_after_structural_change` refuses to pay. They stay marked; the dashboard
    calls `ensure_fresh` and rebuilds them on the next view. Ten deletes then cost one recount
    rather than ten.

    That measurement predates `rebuild_mutation_counts` reading tuples rather than
    materialising every call to filter it, so the per-recount price is lower than it
    was. What this does is unchanged: one recount instead of ten is the argument, and it does
    not depend on what one costs.
    """
    from mutint_common.rebuild_registry import (
        EXPERIMENT_SCOPE, request_rebuild, run_rebuilds,
    )

    request_rebuild(experiment.id, reason='mutations edited')
    run_rebuilds(experiment.id, scope=EXPERIMENT_SCOPE)


# --- reconstructing -------------------------------------------------------------------------


def calls_for(experiment, sample_ids=None):
    """Every live call in an experiment, as a queryset.

    Unfiltered on purpose -- no `filter_mutation_calls` here. Filtering is a display
    concern; a mutation excluded by a gene or frequency filter must still be visible to the
    editor, or it cannot be deleted and silently returns when the filter changes.
    """
    queryset = (MutationCall.objects
                .filter(**{_EXPERIMENT_PATH: experiment})
                .select_related("mutation"))
    if sample_ids is not None:
        queryset = queryset.filter(sample_id__in=list(sample_ids))
    return queryset


def live_state(experiment, sample_ids=None):
    """The current calls, as {key: [entry, ...]}."""
    state = {}
    for call in calls_for(experiment, sample_ids):
        entry = _entry(call.sample_id,
                       mutation_identity(call.mutation),
                       call_snapshot(call),
                       mutation=call.mutation,
                       call=call)
        state.setdefault(_entry_key(entry), []).append(entry)
    return state


def state_after(experiment, edit_set=None, sample_ids=None):
    """The calls as they stood immediately after `edit_set` was applied.

    `edit_set=None` means before any recorded change -- what the import produced.

    Derived from the live state by undoing every later edit set, newest first: an ADD is
    undone by dropping an entry with that key, a REMOVE by putting its snapshot back. Walking
    backwards rather than replaying forwards from the import is what makes this cheap in the
    common case, where the point being restored to is recent and the history behind it is long.
    """
    state = live_state(experiment, sample_ids)

    edits = (MutationEdit.objects
               .filter(edit_set__experiment=experiment)
               .select_related("mutation"))
    if edit_set is not None:
        edits = edits.filter(edit_set__pk__gt=edit_set.pk)
    # Newest first, and within an edit set in reverse application order, so each undo sees the
    # state the change it is undoing produced.
    edits = edits.order_by("-edit_set__pk", "-pk")

    wanted = None if sample_ids is None else set(sample_ids)
    keyed = mutation_rows.references_for_keys(experiment) is not None

    for edit in edits:
        if wanted is not None and edit.sample_id not in wanted:
            continue
        entry = _entry(edit.sample_id, keyed_identity(experiment, edit.mutation_identity)
                       if keyed else edit.mutation_identity, edit.snapshot,
                       mutation=edit.mutation)
        key = _entry_key(entry)
        if edit.operation == OP_ADD:
            bucket = state.get(key)
            if bucket:
                # Of two calls by one caller, the one in the state this edit left it in.
                bucket.remove(next(
                    (one for one in reversed(bucket)
                     if one["snapshot"].get("review") == edit.snapshot.get("review")),
                    bucket[-1]))
                if not bucket:
                    del state[key]
            else:
                logger.warning(
                    "undoing add of %s on sample %s found nothing to remove; the log and the "
                    "rows disagree, most likely because the sample was re-imported",
                    key, edit.sample_id)
        else:
            state.setdefault(key, []).append(entry)

    return state


def _has_a_place(entries):
    """`(entries that can be put back, entries whose call set has been deleted)`.

    A call somebody removed by hand is still in the log after its caller's results are
    deleted, and putting it back would leave one stray call of a caller the sample no longer
    has.
    """
    from mutint_sample.call_sets import deleted_names

    entries = list(entries)
    gone = deleted_names({entry["sample_id"] for entry in entries})
    kept = [entry for entry in entries
            if (entry["sample_id"], entry["snapshot"].get("source")) not in gone]
    return kept, [entry for entry in entries if entry not in kept]


def plan_restore(experiment, edit_set=None, sample_ids=None):
    """(removals, additions, skipped) that would turn the live state into
    `state_after(edit_set)`; `skipped` are the entries whose call set no longer exists.

    Compared per key and by count, so a mutation deleted and later re-copied cancels out and
    produces no change at all -- which is what stops a restore across a long history from
    churning rows that already hold the right value.
    """
    target = state_after(experiment, edit_set, sample_ids)
    current = live_state(experiment, sample_ids)

    removals = []
    additions = []

    for key, entries in current.items():
        surplus = len(entries) - len(target.get(key, ()))
        if surplus > 0:
            removals.extend(entry["call"] for entry in entries[-surplus:])

    for key, entries in target.items():
        missing = len(entries) - len(current.get(key, ()))
        if missing > 0:
            additions.extend(entries[-missing:])

    # The key does not hold everything a record does -- an AMP's `mediated`, a MOB's
    # `ins_start` -- so a change to those alone moves no key. Put back only where every call of
    # the row is in scope, since the record is one per row.
    changed = {}
    for key, entries in target.items():
        for live, wanted in zip(current.get(key, ()), entries):
            if (record_details(genome_diff_from(live["identity"]))
                    != record_details(genome_diff_from(wanted["identity"]))):
                changed.setdefault(live["mutation"].pk, []).append((live["call"], wanted))
    leaving = {call.pk for call in removals}
    for pk, pairs in changed.items():
        pairs = [pair for pair in pairs if pair[0].pk not in leaving]
        staying = MutationCall.objects.filter(mutation_id=pk).exclude(pk__in=leaving)
        if pairs and staying.count() == len(pairs):
            removals.extend(call for call, _ in pairs)
            additions.extend(wanted for _, wanted in pairs)

    # Nor does it hold what somebody decided about a call.
    leaving = {call.pk for call in removals}
    for key, entries in target.items():
        staying = [one for one in current.get(key, ()) if one["call"].pk not in leaving]
        wanted = [one["snapshot"].get("review") for one in entries]
        for one in list(staying):
            if one["snapshot"].get("review") in wanted:
                wanted.remove(one["snapshot"].get("review"))
                staying.remove(one)
        for one, review in zip(staying, wanted):
            removals.append(one["call"])
            additions.append(dict(one, snapshot=dict(one["snapshot"], review=review)))

    additions, skipped = _has_a_place(additions)
    return removals, additions, skipped


def restore(experiment, user, edit_set=None, sample_ids=None, note="", skipped=None):
    """Put the experiment back to how it stood after `edit_set`, as a *new* edit set.

    Returns the new edit set, or None if the live state already matches -- restoring twice to
    the same point is a no-op the second time rather than a second identical history entry.
    `skipped` is a list to collect what had no call set to go back to, for `skipped_note`.
    """
    removals, additions, left_out = plan_restore(experiment, edit_set, sample_ids)
    if skipped is not None:
        skipped.extend(left_out)
    if not note:
        note = _restore_note(edit_set, sample_ids)
    if left_out:
        note += " " + skipped_note(left_out)
    edit = apply_edits(experiment, user, KIND_RESTORE,
                           removals=removals, additions=additions,
                           note=note, restored_to=edit_set)
    if edit is not None:
        rebuild_after_edit(experiment)
    return edit


def skipped_note(skipped):
    """What a restore leaves out, as a sentence."""
    from mutint_sample.callers import label

    names = sorted({label(entry["snapshot"].get("source")) for entry in skipped})
    return ("%d mutation(s) called by %s were not put back, because those results have been "
            "deleted." % (len(skipped), ", ".join(names)))


def _restore_note(edit_set, sample_ids):
    where = "the whole experiment"
    if sample_ids:
        where = "%d sample(s)" % len(list(sample_ids))
    if edit_set is None:
        return "Restored %s to the originally imported mutations." % where
    return "Restored %s to the state after change #%d." % (where, edit_set.pk)


# --- hand edits across a re-import ------------------------------------------------------------

#: What somebody did to one of a call set's mutations, net of every step in between. `was` and
#: `now` are logged identities: `was` alone is a deletion, `now` alone an addition, both a
#: change from one to the other, or the same mutation twice where they ignored or kept the call.
#: `snapshot` is the call as they left it.
HandEdit = namedtuple("HandEdit", ["was", "now", "snapshot"])


def hand_edits(experiment, call_set):
    """The net hand edits to one call set's calls since its results were last imported.

    From the log and not the rows, because a deletion leaves no row; since the last import,
    because that one has already replaced what came before it. Checked against the rows as well,
    which is what settles a set stored before imports were dated: an edit an import has since
    undone is not one. Hand-added calls are not here, belonging to no call set; see
    `added_by_hand`.
    """
    edits = (MutationEdit.objects
             .filter(sample=call_set.sample_id, snapshot__source=call_set.name)
             .select_related("edit_set").order_by("edit_set__pk", "pk"))
    if call_set.imported_at is not None:
        edits = edits.filter(edit_set__created_at__gt=call_set.imported_at)
    by_set = {}
    for edit in edits:
        by_set.setdefault(edit.edit_set_id, []).append(edit)
    if not by_set:
        return []

    keyed = mutation_rows.references_for_keys(experiment) is not None

    def identity_of(edit):
        return (keyed_identity(experiment, edit.mutation_identity) if keyed
                else edit.mutation_identity)

    tracks = []      # [was, now, snapshot], each followed through every edit

    def find(which, key):
        for track in reversed(tracks):
            other = track[1 - which]
            if (track[which] is not None and key_from_identity(track[which]) == key
                    and (which == 1 or other is None)):
                return track
        return None

    for group in by_set.values():
        removed = [edit for edit in group if edit.operation == OP_REMOVE]
        added = [edit for edit in group if edit.operation == OP_ADD]
        pairs = (list(zip(removed, added))
                 if group[0].edit_set.kind in (KIND_EDIT, KIND_REVIEW) else [])
        steps = [(before, after) for before, after in pairs]
        steps += [(edit, None) for edit in removed[len(pairs):]]
        steps += [(None, edit) for edit in added[len(pairs):]]
        for before, after in steps:
            was = identity_of(before) if before is not None else None
            now = identity_of(after) if after is not None else None
            snapshot = (after or before).snapshot
            if was is not None:
                track = find(1, key_from_identity(was))
                if track is None:
                    track = [was, None, snapshot]
                    tracks.append(track)
            else:
                # Putting back what an earlier step took away.
                track = find(0, key_from_identity(now))
                if track is None:
                    track = [None, None, snapshot]
                    tracks.append(track)
            track[1:] = [now, snapshot]

    live = {}
    for call in MutationCall.objects.filter(
            sample=call_set.sample_id, source=call_set.name).select_related("mutation"):
        live.setdefault(mutation_key(call.mutation), []).append(call)

    found = []
    for was, now, snapshot in tracks:
        if now is None:
            if was is not None and key_from_identity(was) not in live:
                found.append(HandEdit(was, None, snapshot))
        elif key_from_identity(now) in live and (
                was is None or not _same_mutation(was, now) or snapshot.get("review")):
            found.append(HandEdit(was, now, snapshot))
    return found


def _same_mutation(one, other):
    return (key_from_identity(one) == key_from_identity(other)
            and record_details(genome_diff_from(one)) == record_details(genome_diff_from(other)))


def added_by_hand(sample):
    """The calls a person added to this sample."""
    from mutint_sample.callers import MANUAL

    return MutationCall.objects.filter(sample=sample, source=MANUAL)


def describe(identity):
    """`DEL NC_000913:2173363 \u03942 bp`, for a sentence about one mutation."""
    return " ".join(str(part) for part in (
        identity.get("mutation_type"),
        "%s:%s" % (identity.get("seq_id"), identity.get("start_position")),
        identity.get("sequence_change")) if part)


@transaction.atomic
def reapply(experiment, user, call_set, edits):
    """Make `edits` true again of calls that have just been imported afresh.

    `edits` are `hand_edits` from before the import. Matched by allele key, so an indel the
    caller now writes elsewhere in its repeat is still the one somebody edited. One edit set
    holds all of it, so it can be undone and the next import finds it.

    Returns sentences saying what was done, what there was no longer any need for, and what
    could not be matched. A mutation changed from A to B where the caller now reports neither is
    the last of these: guessing which of its new calls was meant would edit the wrong one.
    """
    live = {}
    for call in MutationCall.objects.filter(
            sample=call_set.sample_id, source=call_set.name).select_related("mutation"):
        live.setdefault(mutation_key(call.mutation), []).append(call)

    changed, deleted, additions = [], [], []
    unneeded, unmatched = 0, []
    for edit in edits:
        was = live.get(key_from_identity(edit.was), []) if edit.was else []
        now = live.get(key_from_identity(edit.now), []) if edit.now else []
        if edit.now is None:
            deleted.extend(was)
            unneeded += not was
        elif edit.was is None:
            if now:
                unneeded += 1
            else:
                additions.append(_entry(call_set.sample_id, edit.now, edit.snapshot))
        elif (was or now) and _same_mutation(
                mutation_identity((was or now)[0].mutation), edit.now):
            review = edit.snapshot.get("review")
            again = [call for call in was or now if call.review != review]
            changed.extend(
                (call, _entry(call_set.sample_id, mutation_identity(call.mutation),
                              dict(call_snapshot(call), review=review), mutation=call.mutation))
                for call in again)
            unneeded += not again
        elif was:
            if key_from_identity(edit.was) == key_from_identity(edit.now) and (
                    was[0].mutation.mutationcall_set.exclude(
                        pk__in=[call.pk for call in was]).exists()):
                # A detail of the record, which is one per row, and another call holds the row.
                unmatched.append(edit)
                continue
            for call in was:
                changed.append((call, _entry(call_set.sample_id, edit.now,
                                             dict(moved_snapshot(call),
                                                  review=edit.snapshot.get("review")),
                                             mutation=call.mutation)))
        elif now:
            unneeded += 1
        else:
            unmatched.append(edit)

    # Changed ones first and in step, which is how `hand_edits` pairs them again.
    edit_set = apply_edits(
        experiment, user, KIND_EDIT,
        removals=[call for call, _entry_ in changed] + deleted,
        additions=[entry for _call, entry in changed] + additions,
        reapplying=True,
        note="Hand edits kept when %s's results were imported again." % call_set.label)

    notes = []
    done = len(changed) + len(deleted) + len(additions)
    if done or unneeded:
        notes.append("Kept hand edits: %d made again%s." % (
            done, ", %d no longer needed" % unneeded if unneeded else ""))
    if unmatched:
        notes.append("Not made again, because %s now reports neither version: %s."
                     % (call_set.label, "; ".join(
                         "%s changed to %s" % (describe(edit.was), describe(edit.now))
                         for edit in unmatched)))
    return notes
