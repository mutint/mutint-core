# The data model

The tables a plugin queries, and the handful of rules about them that are not obvious from the
field lists. This is the schema as it stands, not a tour of every column — read
`mutint_sample/models.py` and `mutint_experiment/models.py` for those, where the reasoning is in
the docstrings.

## The spine

Five models carry the data. Everything else in the schema hangs off one of them.

```
Experiment ── Population ── Sample ── MutationCall ── Mutation
     └────────────────────────────────────────────────┘
```

| | |
|---|---|
| `Experiment` | one evolution experiment; the unit access is granted below and the unit almost every page is scoped to |
| `Population` | one ALE — a lineage within the experiment, with its strain and species |
| `Sample` | one sequenced sample -- a clone or a mixed population -- drawn from a `Population` at a `time_point`; carries three flags, `is_hypermutator`, `is_contaminated`, `is_low_coverage` (`mutint_sample.flags`), and an optional `treatment` label, free text, that the sample selectors filter on beside the population |
| `StudyCategory` | what an experiment was for, from one list the whole site shares; `experiment.categories`. Find one with `categories.find(word)`, by key, name or former name, and never create one from an import |
| `IssuedAccession` | every permanent number issued on a site with `MUTINT_ACCESSIONS` set, kept after its object is gone. Draw one with `{% accession obj.accession %}`; code that makes a project, experiment or sample ends with `accessions.ensure(...)` |
| `Mutation` | one genomic change, **per experiment**, with its annotation |
| `MutationCall` | one caller's assertion about one mutation in one sample |

`Mutation` belongs to the experiment rather than to a sample, because the same change seen in
forty samples is one row and forty calls. That is why a cross-sample table is a join over
`MutationCall` and why `Mutation.id` means something outside the row it came from.

**Do not spell the joins by hand.** `mutint_experiment.paths` holds them in one place:

```python
from mutint_experiment import paths

paths.to_experiment()                    # 'population__experiment'      from a Sample
paths.to_experiment(paths.FROM_CALL)     # 'sample__population__experiment'
```

The chain has changed twice — `TimePoint`, `Isolate` and `TechnicalReplicate` were levels of
their own and are not any more — and every repo that hardcoded a path had to be edited both
times. Nothing that goes through `paths` did.

## One mutation may be several calls

A sample can hold the results of breseq, GATK and others, and mutations a person added. Each
keeps its own `MutationCall`, named in `source`, so a mutation two callers found in one sample is
two rows. **Counting raw `MutationCall` rows counts it twice.** The helpers below return one row
per sample and mutation; for a query of your own:

```python
from mutint_sample.merged_calls import counted_calls

calls = counted_calls(MutationCall.objects.filter(...)).filter(frequency__gte=0.1)
```

It leaves out what the experiment does not count and what a curator ignored, before choosing
whose frequency to show. Where you honour the reader's filter, pass it (`view_filter=`), for the
callers they hide.

Filter on frequency after `counted_calls`, not before: the frequency to test is the leading
caller's. `CallSet` rows say which callers were run on a sample, and `samples_with_results` which
samples have anything to go by. To check a reader of yours, subclass
`mutint_sample.tests.second_caller.SecondCallerMixin` beside your fixture and return its answer.
It leaves the second caller out both ways and expects your first answer back.

## Mutation ids are stable; call rows are not

This is the one invariant a plugin is most likely to depend on without noticing.

- **`MutationCall` rows are hard-deleted.** The mutation editor removes an observation
  outright; nothing filters on a "deleted" flag, because there is nothing to filter. A row
  that is gone is gone.
- **`Mutation` rows are never deleted by an edit.** So a stored `Mutation.id` — in a JSON
  column, in an exported CSV — keeps meaning the same mutation. `mutint_phylogeny` stores bare
  ids on that promise.
- **But a mutation can be split.** Editing a mutation in *some* of the samples carrying it
  moves those calls onto a different row, which may be one that did not exist before. Ids
  never *move*; a mutation you recorded may simply have a sibling now.

If you store ids, store them for something you can rebuild. See
[Models and derived data](derived-data.md).

## What is JSON, and where yours goes

Thirteen columns are `JSONField`, and that is deliberate: nothing queries them, they are read
whole to render something, and a caller with a field core has no column for should not need a
migration.

Two of them are **namespaced by component**, and those are the ones you may write to:

```python
sample.set_record("your_plugin", "assembly", {"n50": 41203})
sample.record("assembly", component="your_plugin")     # -> {"n50": 41203} or {}
```

`Sample.supplemental_data` and `Mutation.supplemental_data` are both
`{component: {kind: {...}}}`. Core owns the `mutint_core` key and nothing else; write under
your own component name and core's writers will not touch it. `set_record` merges rather than
replaces, which matters because `update_fields` can name the column but cannot say which part
of it you meant.

Core's own groups, for reading:

| | |
|---|---|
| `sample.breseq` | `version`, `reads`, `average_read_length`, `mean_coverage`, `percentage_mapped` |
| `sample.sequencing` | `date`, `library_prep`, `reference_genome` |
| `sample.curation` | `medium_description`; `legacy_tags`, whatever free text the retired `tags` column held |
| `sample.inputs` | what the sample was made from — see below. A **list**, where the others are dicts |
| `mutation.genome_diff` | the GenomeDiff record the import parsed, which `to_gd_line()` writes back |
| `call.vcf` | the VCF line this call arrived on, when it came from one |

Each answers `{}` when nothing was recorded, so a sample nobody has filled in renders rather
than raising. **Every one of these keys may be absent** — they were columns until recently and
several never had a writer at all.

## Saying what a sample was made from

A component that produces a sample should record what produced it — read files, an SRA
accession, the `.gd` or folder it was imported from. `mutint_sample.inputs` is the one writer:

```python
from mutint_sample import inputs

inputs.record_inputs(sample, [
    inputs.Input(inputs.KIND_READS, "a_R1.fastq.gz", group=1, mate=1),
    inputs.Input(inputs.KIND_READS, "a_R2.fastq.gz", group=1, mate=2),
])
```

Mates share a `group`; anything that is not half of a pair takes a group of its own and no
`mate`. An accession is **one** entry even though it yields two files, because the accession is
what was given.

Three things about it are worth knowing before calling it:

- **It writes under `mutint_core`, not your component's key**, which is the one exception to
  the rule above. This is a core-defined record you are contributing facts to, and the box that
  renders it reads one place rather than walking every component's key and merging.
- **It replaces rather than appends**, because a re-import supersedes a sample rather than
  adding to it — the same reason `_database_gd_mutations` clears a sample's calls first.
- **Call it after the sample exists**, never as a `get_or_create(defaults=...)` key: `defaults`
  does not run for a sample the experiment already holds, and a re-import is exactly when the
  answer changes.

`KIND_*` is a fixed vocabulary in that module rather than something you register — a new kind is
a constant there, because nothing enumerates them and the label a page shows has to live
somewhere anyway.

**`MutationCall` carries `supplemental_data` as well as `evidence`, and they are different
things.** `evidence` is breseq's read counts in breseq's own shape, read by the mutation table
to render a cell; `supplemental_data` is the namespaced container, for the record a call
*arrived* with. The VCF import is what needed the second: `INFO`, `QUAL` and `FILTER` describe
a site while `FORMAT` and each sample column describe one sample's call, and a `Mutation` is
shared between samples. If your plugin has per-call material that came in with an import, it
goes here under your own component name.

The rest are not namespaced and are core's: `Mutation.annotation`, `MutationCall.evidence`
(one sample's read counts for one call), `ReferenceSequences.seq_ids`,
`InstallationCounts.data`, the editor's `snapshot` and `mutation_identity`,
`UploadSession.manifest` and `progress`, and `PhylogeneticTree`'s three.

## The public run a sample came from

`SequencingRun` is one run in the public read archives, with its experiment, submission,
BioSample, study and read count; `SampleRun` pairs a sample with a run and says on what
`basis`. `mutint_sample.sequencing_runs` is the only writer, and reading is one call:

```python
from mutint_sample import sequencing_runs

for pairing in sequencing_runs.runs_for(sample):
    pairing.run.accession, pairing.basis, pairing.is_inferred
```

A producer needs to do nothing: calling `record_inputs` with a `KIND_SRA` entry, or with read
files named for a run, records the pairing. **Do not read these as what a sample was made
from.** A curator may have inferred the match from a name; `Sample.inputs` is the list a
component may download and align.

## Getting the right samples and the right calls

Four helpers, and using them is not a style preference:

```python
from mutint_sample.util import (calls_for_samples, get_mutation_call_queryset,
                               get_ordered_sample_queryset, get_ordered_sample_dict)
```

- `get_mutation_call_queryset(experiment_id)` — every call in an experiment, one per caller,
  ancestor included.
- `calls_for_samples(sample_ids, experiment_id)` — calls for a chosen set of samples, one per
  sample and mutation.
- `get_ordered_sample_queryset(experiment_id)` / `get_ordered_sample_dict(...)` — the samples, in
  the order every page shows them.

**All but the first subtract the experiment's designated ancestor, and hand-rolling the query does not.**
`Experiment.ancestor` names one sample whose mutations are the starting line rather than
evolution; they are removed from every other sample before anything is computed, and the
sample itself leaves every listing. This is not the reader's filter — it is shared, permanent,
and cannot be turned off for anything derived; the Mutations and Compare tables can *show* the
subtracted rows, tinted, on request, and nothing computed changes when they do.

Four repos each hand-wrote `MutationCall.objects.filter(sample_id__in=...)` before these
existed. The failure is quiet and severe: an ancestral mutation is in every ALE by
construction, so convergence reported all of them as convergent and fixation all of them as
fixed. If you need the cross-experiment form, it is
`mutint_experiment.ancestor.exclude_all_ancestry`.

Pass `include_ancestor=True` only on a page that curates rather than reads.

## Around the edges

**The reference.** `ReferenceSequences` is one row per experiment (`experiment.reference`)
holding `seq_ids`, the contig list with each contig's `sha256` and length. The files
themselves are in the managed store, not the database. `Mutation.seq_id` names a contig
within it.

`DatabaseSequenceLink` records that a contig's bases are byte-for-byte some database's record
— keyed on `(database, sha256)`, so the verdict cannot outlive the sequence it was about.
Today the only value is `"NCBI-nucleotide"`. Ask
`mutint_sample.ncbi.verified_contig_names(experiment)` before drawing anything in a public
database's coordinate space; a contig name is never the evidence.

**Uncalled regions.** `UncalledRegion` is where a sample had no coverage, per contig. A
mutation absent from a sample there was not observed to be absent — it was not looked at.
`mutint_phylogeny` encodes that as ambiguous rather than ancestral.

**Editing.** `MutationEditSet` and `MutationEdit` are the append-only log that makes every
edit reversible. You never write these; know they exist because every write to them requests a
rebuild of everything derived.

**Access.** `ProjectAccess` grants one of four ordered roles — read < write < admin < owner —
to a `User` or a `UserGroup`, on a **project**. Nothing below the project is owned. Ask
`can_view_project(user, experiment.project)` to read and
`can_edit_experiment(user, experiment)` to write — the second one, not
`can_edit_project`, because a lock lives on the experiment and a predicate handed the project
cannot see it.

**Derived state.** `DerivedDataState` tracks what is stale, `InstallationCounts` holds the
main Overview's site-wide totals. Both are described in
[Models and derived data](derived-data.md).

## What is not here

- **No table per plugin by default.** Four of the six shipped plugins define no models at all
  — compare, converge and fixation are computed by the request that renders
  them, and were faster for it. `mutint_phylogeny` stores one table, and what it stores is a
  cache it deletes rather than derived data it repairs.
- **No `TimePoint`, `Isolate` or `TechnicalReplicate`.** A sample's `time_point` is a float
  column on the sample, so `time_point__gte=500` is a filter rather than a join.
- **No per-sample media, instrument or freezer tables.** They were required foreign keys to
  singleton rows nothing read.
- **No `person` field anywhere.** Free text that looked like ownership and was not; ownership
  is `ProjectAccess`, and every write records the logged-in user.
