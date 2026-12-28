# Versions

On a site that gives its projects, experiments and samples permanent numbers, a number can
also have versions: `EVOX000123.2`. The data behind a number can then be corrected without
losing what somebody cited. This is off unless the site turns it on (see
[Configuration](configuration.md)).

## What a version is

A version is a copy of an experiment as it was when a project admin **released** it: the
reference genome and every sample's mutations, in the same archive
[Export experiment](exporting-an-experiment.md) writes. It is kept for good and never
changes. Read files, alignments and breseq's reports are not part of it.

- `EVOX000123` always leads to the experiment as it is now.
- `EVOX000123.2` leads to the page of version 2, with its date, the note written when it was
  released, its samples, and a download of the data as it was.
- A sample's version goes up only when that sample changed, so `EVOS000456.1` can be part of
  `EVOX000123.3`.
- A project's version goes up whenever one of its experiments is released or withdrawn.
  `EVOP000031.2` lists its experiments and the version each was at, and downloads them all.

Something that has never been released is shown with its bare number.

## Releasing

Importing, editing and curating change an experiment freely. None of that makes a version.

1. Make the changes and check them.
2. On the experiment's Overview, the **Versions** box says "Changed since version 2".
3. Press **Release version** and say what changed. Only an admin of the project can, and not
   while the experiment is locked.

On a project's page, **Release project** releases every experiment that has changed, as one
new version of the project. Use it when an update touches several experiments.

A release is refused when nothing has changed since the last.

!!! warning "Release before you update"
    Until an experiment has a version, an update replaces data that nothing has kept. A site
    turning versions on should release everything first (below).

## Withdrawn numbers

A number is never given to anything else. When its project, experiment or sample is deleted,
and it was public, the number leads to a short page saying it was withdrawn and when. A site
administrator can add why, and the number that replaced it, on that page.

## From the command line

```bash
./mutint releases --list                               # every version, as CSV
./mutint releases --all --note "First release" --dry-run
./mutint releases --all --note "First release"         # every project's changed experiments
./mutint releases --project EVOP000031 --note "…"      # one project
./mutint releases --release EVOX000123 --note "…"      # one experiment
```

## Old versions stay readable

A kept version is never rewritten. If MutInt's archive layout ever changes, it goes on
reading the older layouts, so a version released today can still be imported then.
`./mutint releases --list` shows which layout each kept version is in.

## Moving a site, or rebuilding one

Every kept version is a file that says what it is, so the whole history can be carried to a
new database:

```bash
./mutint releases --export history/          # on the old site: every kept version
./mutint import … --restore-accessions       # on the new one: each experiment's archive
./mutint releases --import history/          # then every past version
```

The second step gives each project, experiment and sample its number and the version it was
at. The third brings back the past versions themselves, with their dates and notes, so
`EVOX000123.1` downloads as it always did. Where the new site kept the old one's store,
`./mutint releases --import` with no folder reads the versions from there.

If only the second step is done, the numbers and versions are right and the earlier
versions' files are simply not there; the page says so.

## What it does not do

- It does not put an old version back over the current data. An old version's download can be
  imported like any other archive.
- A project's name, description or sharing changing is not a new version.
