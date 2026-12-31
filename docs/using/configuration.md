# Configuration

## Settings

| module | for |
|---|---|
| `config/defaults.py` | the base; delegates to `mutint_common.base_settings` |
| `config/settings_local.py` | local development: `DEBUG=True` on top of the defaults |
| `config/settings_private.py` | the defaults, with a sign-in required for every page |

Select one with `DJANGO_SETTINGS_MODULE`. `settings_local.py` is committed and is what
`./mutint` selects, except under `./mutint serve`, which runs without its `DEBUG=True`.

A server's own settings go in `data/site.env`, as `KEY=value` lines, which every command
reads: see [Hosting a site](hosting.md).

## Storage

`MUTINT_STORE_DIR` is where references and alignments live, keyed by database id. It is the one
setting a real deployment must think about — it holds the BAMs.

!!! danger "Point it away from anything you care about before running tests"

    Store paths are derived from primary keys and a test database numbers its experiments from
    1. A test that exercises the importer and forgets to override the store writes its
    fixtures into `experiments/1/` of whatever deployment it was run against.

    The test runner redirects `MUTINT_STORE_DIR` to a temporary directory as a backstop, which
    exists because this happened: a run replaced a real REL606 reference with a 6 kb synthetic
    one, and the genome browser then drew empty tracks for 29 samples whose BAMs were
    perfectly intact.

## Authentication

Pluggable by changing `INSTALLED_APPS`. Any app with `auth_app = True` on its `AppConfig` and
`app_name = 'accounts'` in its `urls.py` is discovered automatically.

- `mutint_accounts` — the only one shipped. Django's built-in login, nothing enforced.

**A local install signs itself in.** While the `admin` user `./mutint start` creates is the
only account, an anonymous page load from the same machine is signed in as it, so the
browser `start` opens lands signed in and nobody types `admin` / `admin`. Three things bound
it: the setting `MUTINT_AUTO_LOGIN` (absent means on; a hosted deployment sets it `False`, and
`./mutint serve` turns it off whatever it says), the request coming from this machine's own
browser and not through a proxy, and there being exactly one user, a superuser. Create a
second user in Django admin and the login page is what everyone meets. **Logout** still
works: it is remembered for that browser session, and the login page then takes any
account; close the browser and the next visit is signed in again.

The routes and templates live in `mutint_common`, not in the app, so a replacement inherits
login, logout and change-password rather than restating them. **Nothing yet limits repeated
sign-in attempts**; `./mutint security` says so, and until it does that is the reverse
proxy's job.

## Filtering

Two controls sit above every mutation table: a **frequency range** and a list of **ignored
genes**. A mutation is hidden when its frequency falls outside the range, or when *every* gene
it touches is on the list — ignoring one gene of two ignores nothing.

!!! note "The filter is yours alone"

    It lives in your session, not in a table. Changing it changes nothing for anybody else,
    nothing records that you did it, and it asks for no permission — a locked experiment
    filters like any other, because there is nothing here to protect.

    It used to be the opposite, and the change is worth knowing if you remember the old
    behavior: there was one row per experiment, editable by anyone with write access, so a
    cutoff one person set was a cutoff everyone saw, silently. That conflated *curating a
    dataset* — which is the mutation editor's job, and is attributed and reversible — with
    *choosing what you want to look at*, which is nobody else's business.

    A filter is remembered per experiment, so narrowing one leaves the others alone. The
    controls also read from the query string, and what a URL says wins and is then remembered:
    a link you paste to a colleague shows them the same rows you were looking at, and leaves
    their session filtering that experiment the same way. The **Clear** link works by the same
    rule — it is a URL that says *no filter*.

There is no separate filter page and no **Show Filtered** checkbox. Both existed for the
shared filter: one to edit what everyone saw, the other to see through what somebody else had
hidden from you. Neither is a question you have about your own filter, where the controls are
on the table itself and clearing them is one click.

**Every mutation table says what filtering produced it**, in a line under the controls: the
cutoffs in force and the genes excluded. A table whose filter hides nothing says *No
filtering: every stored mutation for this experiment is shown* rather than describing a range
that excludes nothing — those are different facts about what you are looking at.

A page that filters by its own rules says so instead. The phylogeny page is the one to know
about: it encodes frequency in three states rather than excluding on it, so a call between 0
and 100 % becomes *ambiguous* rather than absent, and its site count will not match the
mutation tables. Search says so too, because it spans experiments and no one filter applies.

!!! warning "The ancestor is not part of your filter"

    If an experiment designates an ancestral sample, its mutations are subtracted from every
    other sample before anything is computed, and the sample itself leaves most listings. That
    is a fact about the dataset rather than a view of it: it is shared, it is permanent, and
    **nothing computed can be asked to include them** — so the summary line names it
    separately from your own filtering, and links to the sample it is about. What you can do,
    on the Mutations page and on Compare, is press **Show ancestral mutations** in that line
    to see the subtracted rows shaded red; nothing counted or computed changes, and the choice
    is remembered for you per experiment.

    An editor designates the ancestor from the Samples page (**Designate ancestor**), or --
    when the ancestor was never sequenced -- builds one there from the mutations shared
    across the experiment's populations and samples, choosing which to keep.

Filtering is not deleting. A filtered mutation is still stored and comes back when the filter
changes; a deleted one is removed from the sample, recorded against whoever did it, and
restorable from the mutation editor's history. The two were once the same mechanism and that
was the bug — the old ignored-mutation lists were a delete that kept the row, per experiment,
attributed to nobody, with no way back.

## NCBI

Two features reach NCBI: confirming that a reference contig is the record somebody said it is
(the **Reference** page's *Match NCBI record* box), and importing a reference genome by accession in the
first place (see *Reference genomes*). Both are optional, and a deployment with no outbound
network simply does neither — nothing else changes, and no page waits on NCBI to render.

| setting | default | for |
|---|---|---|
| `MUTINT_NCBI_API_KEY` | unset | raises NCBI's rate limit from 3 requests a second to 10 |
| `MUTINT_NCBI_EMAIL` | unset | identifies the deployment to NCBI, as NCBI asks callers to |
| `MUTINT_NCBI_TIMEOUT` | `30` | seconds per request |
| `MUTINT_NCBI_MAX_BASES` | `50000000` | the most one check or one import will download |

All four are read from the environment.

**The key and the address are the operator's, and they are used for every user's request.**
There is no per-user key and no UI for one: a deployment that sets `MUTINT_NCBI_API_KEY` is
spending its own quota on behalf of everyone who imports, and NCBI sees those requests as that
deployment's. That is what the key is for — it is a rate-limit identifier, not an access
credential, and it grants no access to anything that is not already public — but it is worth
deciding knowingly rather than discovering later. Leaving both unset is a supported
configuration: requests are spaced so that one import stays within the slower keyless limit.

Neither value reaches a browser, and neither appears in an error message: `mutint_sample.ncbi`
redacts them out of anything derived from a failed request, because the HTTP client puts the
whole URL — query string included — into its exception strings, and those are rendered on the
Reference page.

## SRA reads

Running breseq on reads named by SRA accession (see *Running breseq* in the mutint-breseq
plugin's pages) fetches them from ENA, the European mirror of the archive, which serves each
run's FASTQ files over plain HTTPS with a checksum beside each. ENA needs no key and asks for
no identification, so there is nothing to set for it to work; the three settings are limits.

| setting | default | for |
|---|---|---|
| `MUTINT_SRA_MAX_RUNS` | `50` | the most runs one launch may resolve to — a study accession can mean hundreds |
| `MUTINT_SRA_MAX_BYTES` | `20000000000` | the most one launch will download, over every file of every run it names |
| `MUTINT_SRA_TIMEOUT` | `60` | seconds a download may go with no bytes arriving before it is given up on |

All three are read from the environment. The two caps are checked when the accession is
resolved, before anything is downloaded, and the refusal names the setting; the timeout bounds
silence rather than duration, so a multi-gigabyte file may take as long as it takes while a
stalled mirror fails with a sentence. The download itself runs on a background worker, is
written to the job's log as each file arrives, and can be cancelled from the Jobs page.

## Background workers

`./mutint start` runs background workers alongside the server, and they are what actually
executes queued work — coverage derivation, breseq runs, ISEScan runs, SRA downloads. How many
is yours to choose.

| setting | default | for |
|---|---|---|
| `MUTINT_WORKERS` | half the machine's cores, at most 4 | how many workers `./mutint start` runs; `0` runs none |

Read from the environment, so `MUTINT_WORKERS=8 ./mutint start` is enough for one launch, and
`./mutint start --workers 8` does the same from the command line. A value that is not a number
is ignored with a sentence rather than stopping the server, and anything above 16 is clamped —
past that it is a typo more often than an intention. `--no-worker`, `--workers 0` and
`MUTINT_WORKERS=0` are the same thing: no worker runs, and queued work waits for a
`./mutint db_worker` started somewhere else.

The default leaves half the machine because the workers are not the only thing on it: the web
server and the PostgreSQL cluster are running too, and **a task may itself be parallel**.
breseq's `-j` and ISEScan's thread count each default to every core but two, and neither knows
how many workers exist — so four workers each running breseq will ask for more threads than
the machine has. That oversubscribes rather than fails, but on a machine doing several runs at
once, naming `-j` yourself is worth it.

The cap of 4 is about memory rather than cores — a worker can be holding a whole breseq run —
and about one other thing worth knowing before raising it. **Imports are serialized.** One
lock covers the whole database, so several workers finishing runs at the same moment queue up
to install their results, and a worker waiting for that lock is not taking anything else off
the queue meanwhile. The parallelism is in the computation, not in the landing.

**Nothing restarts a worker that dies.** This is a pool, not process supervision: a worker that
exits is announced in the terminal and not replaced, and `/jobs/` says when work has been
waiting with nothing taking it. A deployment does not use `./mutint start` at all — it runs
`db_worker` under systemd, supervisor or a container restart policy, which already do this
properly.

## Access

Four ordered roles, granted on a **project** and nowhere else:

```
read  <  write  <  admin  <  owner
```

`read` sees the project and its data. `write` adds, edits and curates. `admin` additionally
manages access and may delete the project. `owner` additionally grants ownership. Groups can
hold any role except owner — ownership has to be answerable about a person.

Three things confer a role with no grant row: a superuser is owner everywhere, a project's
primary owner is owner of it, and a public project gives everyone `read`. **There is no
blanket grant for staff.**

## Locking an experiment

An admin can lock an experiment, and a lock outranks every role: while it is set the experiment
refuses every web write from everyone, superusers included. It answers "is this dataset still
open", which is a different question from "who are you". Rebuilds are deliberately exempt, so
derived data still keeps up, and management commands still write — the lock guards the web.

## Accession numbers

```python
MUTINT_ACCESSIONS = {'project': 'ABCP', 'experiment': 'ABCX', 'sample': 'ABCS'}
```

Gives every project, experiment and sample a permanent number, such as `ABCX000123`, for a paper
to quote. It is shown beside the name, and `https://your.site/ABCX000123` leads to the page. Off
unless set. Each prefix is 2 to 8 capital letters, and the three must differ.

A number never changes and is never used twice, even after what it named is deleted. **Choose the
prefixes once**: changing one affects only the numbers issued afterwards.

Turning it on numbers new things. To number what is already there, run
`./mutint accessions --assign` once (`--dry-run` first).

```python
MUTINT_ACCESSION_VERSIONS = True
```

Lets a project admin release versions of those numbers, such as `ABCX000123.2`, each a kept
copy of the experiment as it then was. Off unless set, and it needs `MUTINT_ACCESSIONS`. See
[Versions](versions.md).

## Branding

mutint-core is unbranded: `/` is the project list, the sidebar carries no name, no institution
is credited. A deployment adds its own through `MUTINT_BRANDING` and by supplying templates at
known paths, because an assembled project's `templates/` directory is searched ahead of every
app's.

The `Powered by ALEdb` line under the name at the top of the sidebar is mutint-core's
attribution. It is shown unless `MUTINT_BRANDING['powered_by_ALEdb']` is `False`, and links to
[aledb.org](https://aledb.org/). It carries no version number:
`./mutint version` reports the platform's, and `/about` lists the version and git revision of
every installed component.

The name at the top of the sidebar — whatever `MUTINT_BRANDING['name']` says, or the word
**Overview** when there is no branding — links to `/overview`, the installation's inventory
of projects, experiments, organisms and mutations. There is no separate sidebar entry for it
unless `MUTINT_BRANDING['url']` sends the name somewhere else, which adds one.
