# Public sequencing runs

A sample can say which run in the public read archives its reads are: an SRR, ERR or DRR
number at the Sequence Read Archive, the European Nucleotide Archive or DDBJ. From the run
MutInt also keeps the archive's other numbers for it, so a reader can get from a sample to
its raw reads, its BioSample and its study.

## What you see

- **A sample's page** lists its runs in the box at the top, each linked to the archive, with
  its experiment (SRX), BioSample and study where they are known.
    - **inferred** marks a match somebody made from the sample's name, its read count or its
      place in a series, as opposed to one the reads or the paper state.
    - **partial** marks a sample holding under 90% of the run's reads. Hover for both counts.
- **An experiment's Overview** lists the studies its samples' runs belong to, and how many
  samples have a run recorded.
- **Search** takes any of these numbers (run, SRX, submission, BioSample, study) and goes to
  the sample, or lists the samples when there are several.

With nothing recorded, none of this appears.

## How a run gets recorded

**By itself.** When a sample is imported and its read files are named for a run
(`SRR7892090_R1.fastq.gz`), or MutInt downloaded the run to make the sample, the two are
paired. Importing the sample again redoes these from the new files.

**By a person.** On **Edit sample**, under *Public sequencing runs*, anyone who can edit the
experiment adds a run, says how they know and may leave a note:

| Basis | Meaning | Shown as |
|---|---|---|
| Stated | the paper or its authors say so | |
| Name and read count | the submitter's name for the sample and the read counts agree | inferred |
| Name | the names agree | inferred |
| Order | its place in a series | inferred |

A run MutInt found keeps its own basis, which cannot be chosen. It can be removed, and comes
back if the sample is imported again. What a person enters is never changed by an import.

A sample may have several runs, and one run may belong to several samples.

## In bulk

```bash
./mutint sequencing --from-reads --dry-run   # what the read files of every sample name
./mutint sequencing --from-reads             # record them
./mutint sequencing --look-up                # ask the archive about runs not asked about yet
./mutint sequencing --export > runs.csv      # every sample and its runs
./mutint sequencing --apply runs.csv --dry-run
```

`--from-reads` is for samples imported before runs were recorded; a new import does it itself.

`--look-up` asks the European Nucleotide Archive for each run's experiment, submission,
BioSample, study, submitted name, read count and layout. It sends run and study numbers and
nothing else. It fills blanks only: where the archive disagrees with what is stored, it says
so and changes nothing. `--limit N` asks about at most N runs, and `--again` asks about every
run rather than only new ones.

`--apply` reads a CSV with one row per sample and run. Each row names its sample by
`sample_id` or `sample_accession`, never by name, and gives `run` and `basis`
(`stated`, `name_and_reads`, `name` or `order`); `note` is optional. The columns `--export`
writes for the run's facts (`run_experiment`, `submission`, `biosample`, `biosample_alias`,
`study`, `study_alias`, `submitted_name`, `run_reads`, `layout`) fill blanks, as a look-up
does. Rows with no run are skipped. If any row cannot be placed, nothing is changed and every
bad row is listed.

## What it does not do

- It does not download reads or run anything on them. What a sample was *made from* is a
  separate list, and a run recorded here is not added to it.
- It does not match samples to runs by name or count for you.
- A BioSample or study cannot be recorded without one of its runs.

## Moving between sites

An [archive](exporting-an-experiment.md) carries each sample's runs with the archive's facts
about them, and the other site fills only what it does not already know. An archive written
before runs were recorded leaves a sample's runs as they are. The API publishes them too,
where it is installed.
