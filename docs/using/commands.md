# Management commands

Everything here works the same from `./mutint` in mutint-core and from an assembled project's
entry script — both end at the same dispatcher, so a project inherits every command plus any
its plugins ship.

```bash
./mutint start                # migrate, create an admin, open a browser, run the server
./mutint start --port 8124    # ...on a port of your choosing; the default is 8000
./mutint install              # (re)install every component's requirements
./mutint check                # Django's system checks
./mutint test                 # the full suite
./mutint shell
./mutint makemigrations && ./mutint migrate
./mutint db status            # where the database is, whether it is running, who owns it
./mutint db start             # start it unowned, so it outlives the command
./mutint db stop
./mutint db reset --yes       # throw the database away and start again, empty
```

### Running two installations at once

Each installation has its own database and files, so two can run side by side once each has a
port of its own:

```bash
cd ~/mutint && ./mutint start                 # http://127.0.0.1:8000
cd ~/aledb && ./aledb start --port 8124       # http://127.0.0.1:8124
```

`start` serves on this machine only, whichever port it is given. A restart from the update page
keeps the port. If the port is taken, `start` says so and stops before it changes anything.

Browsers share cookies between the ports of one address, so signing in to one installation signs
you out of the other. Open one of them as `http://localhost:8124` instead of `127.0.0.1` to
keep the two apart.

## Data

```bash
./mutint import <path> ... --project P --experiment E --owner U
                             # import breseq folders, .gd files and reference genomes
./mutint import <path> --experiment-id 4    # ...into an experiment that exists
./mutint delete 4 20 19       # soft-delete experiments by id
./mutint delete_calls --experiment-id 4 --caller gatk   # one program's results; --dry-run first
./mutint purge_deleted --older-than 30
./mutint load_example         # list the datasets components ship; name one to load it
./mutint reannotate <id>      # recompute annotations against the stored reference
                              #   (or --project "P" --experiment "E", as the pages name them)
./mutint coverage [<id>]      # backfill coverage for samples imported before it existed
./mutint rename_contigs <id>  # rename an experiment's contigs, telling every plugin
                              #   (takes --project/--experiment too)
./mutint ncbi_accessions      # record or check NCBI accessions for stored references
./mutint relabel_samples <id> # one-shot cleanup of labels from the retired coordinate format; --dry-run first
./mutint project_access       # grant or revoke a role on a project from the shell
./mutint storage --list       # disk taken by each experiment's stored data, per kind
./mutint storage --clear alignments 4   # remove one kind for one experiment (see Disk space)
```

`load_example` loads a directory of real files through the real import path, so the derived
data it exists to demonstrate is genuinely computed rather than fixtured. Each dataset ships a
README stating the expected answer.

### Accession numbers

```bash
./mutint accessions --list               # every number issued, as CSV
./mutint accessions --assign --dry-run   # how many things have none
./mutint accessions --assign             # number them, oldest first
./mutint import <archive> --experiment-id 4 --restore-accessions   # give an archive its old numbers back
```

For a site with `MUTINT_ACCESSIONS` set (see Configuration). `--restore-accessions` is for
rebuilding a site from its archives. It imports nothing if any of the numbers is taken.

### Study categories

```bash
./mutint categories --list                   # each one and how many experiments have it
./mutint categories --export                 # every experiment and its categories, as CSV
./mutint categories --apply <csv> --dry-run  # what applying an edited CSV would change
```

See [Study categories](study-categories.md).

### Versions

```bash
./mutint releases --list                         # every released version, as CSV
./mutint releases --all --note "First release"   # release whatever has changed, per project
./mutint releases --release EVOX000123 --note "Fixed calls"
./mutint releases --export history/              # every kept version, for moving a site
./mutint releases --import history/              # bring them back after the experiments
```

Only on a site with `MUTINT_ACCESSION_VERSIONS` on. See [Versions](versions.md).

### Public sequencing runs

```bash
./mutint sequencing --from-reads             # pair each sample with the runs its read files name
./mutint sequencing --look-up                # ask the archive about runs not asked about yet
./mutint sequencing --export                 # every sample and its runs, as CSV
./mutint sequencing --apply <csv> --dry-run  # what applying a CSV would change
```

`--dry-run` works with `--from-reads`, `--look-up` and `--apply`. See
[Public sequencing runs](sequencing-runs.md).

### Organisms

```bash
./mutint organisms            # each experiment's organism
./mutint organisms --fill     # name the blanks from stored data, and look up missing tax IDs and ranks
```

The Overview groups experiments by organism. An import names it when the reference says what it
is; otherwise type its name or its NCBI tax ID on **Edit experiment**. `--fill` never replaces a
name, and sends NCBI Taxonomy only the name or the ID.

### Publications

```bash
./mutint publications         # each experiment's papers
./mutint publications --fill  # look up the ones whose details are missing
```

Type a paper's DOI on **Edit experiment**, and its title, authors and journal are looked up at
doi.org in the background. Only the DOI is sent. Use `--fill` once after updating from a version
that kept only the DOI, or when doi.org could not be reached.

## Background work and housekeeping

```bash
./mutint db_worker            # run queued work (coverage derivation, breseq runs); --batch drains and exits
                              #   `./mutint start` runs MUTINT_WORKERS of them for you;
                              #   this is for everywhere else
./mutint reap_uploads         # discard staged uploads nobody finalized
./mutint reap_jobs            # discard queue rows no worker ever claimed; --dry-run first
./mutint nightly              # both of those, expired sessions, and the backup: a server's daily timer
./mutint traffic              # who has been asking for what: the traffic log's last day; --hours N
./mutint unlock               # who is locked out of signing in; name an account to let it back in
./mutint two_factor           # who has two-factor sign-in; --reset NAME removes a lost one
```

## Running a site

```bash
./mutint serve                # run for other people: production server, hosted mode
./mutint security             # how this installation is protected, and what is not
./mutint backup               # dump the database; send it and the file store to the remote
./mutint backup --list        # the backups that could be restored
./mutint restore --yes        # replace the database and the file store with a backup's
```

See [Hosting a site](hosting.md) and [Backups](backups.md).

## Derived data

Most pages compute what they show when you look at it. What is still stored and rebuilt when
the mutations change is the Overview's installation-wide totals and whatever the installed
plugins register.

```bash
./mutint rebuild --list                 # what is registered, what is stale, what last failed
./mutint rebuild 4                      # everything stale for experiment 4
./mutint rebuild --all --force          # every live experiment, stale or not
./mutint rebuild 4 --only overview
./mutint rebuild --all --only storage   # measure every experiment's stored data once
```

Most of the time nothing here is needed: a page rebuilds its own data when it notices it is
stale. Reach for it after an update, after restoring a database, or when `--list` shows an
error — a failed rebuild is recorded rather than raised, so it is quiet by design.

An entry marked `(manual -- --only runs it)` never rebuilds on its own. That is derived data
expensive or specific enough that recomputing it unasked would be wrong; its own page says
when it has gone stale.

## Versions and documentation

```bash
./mutint version              # every component's version, the assembly's first
./mutint version --bump patch --component mutint-core
./mutint docs                 # build this project's manual
./mutint docs --serve         # and read it at :8001
```

`version` reports each installed component, and an assembled project's own number leads the
list. With more than one component installed `--component` is required -- bumping the wrong
repository's version is quiet, and the mistake only surfaces at release.

## Updating

```bash
./mutint update --check      # what is available; change nothing
./mutint update              # move this installation onto it
./mutint update --to v1.4.0  # a particular version
```

`update` moves the working tree and stops there, so run `./mutint start` afterwards: that is
what installs new dependencies and applies new migrations. See [Updating](updating.md).
