# Updating

MutInt updates **in place**. Your data stays where it is — the database in `data/db` and the
file store in `data/store` — and only the code moves.

That is why MutInt is installed as a git checkout and why there is no downloadable archive:
unpacking a new version over an installation that already holds data has no safe answer, since
the data lives inside the directory you would be replacing. Git already knows to leave ignored
files alone, which is the whole reason this works.

## From the sidebar

Click **Manage** in the sidebar, then **Update**. The page is superusers-only.

It lists the installation itself and then every component it is made of, each with its version
and the git revision it is at. Under the table is the channel menu and two buttons:

- **Check for updates** asks the remote what is available. It is the only thing on the page
  that touches the network; the page itself always renders instantly from the last answer.

    It tells you what you would be getting, not just that there is something. One sentence
    naming the release — a version number on the Official channel, a commit on the Development
    one — and when it was made; then a list of **everything it would move**. That list starts
    with the installation itself and continues with each component, because a version is a
    commit of the whole assembly and installing it moves each plugin to the revision that
    commit pins. On the Development channel, where `main` moves several times a day, the
    timestamp is usually the thing that tells you whether this is the change you are waiting
    for.

- **Restart to install updates** appears beside it once there is an update to install. One
  click stages the version the check found, stops the server and starts it again, and the page
  you are on reloads itself when it is back. It works wherever MutInt was started with
  `./mutint start` -- in a terminal on Linux or Windows under WSL, from `MutInt.app` on a Mac,
  under systemd -- because the server restarts itself in place: the terminal you started it in
  shows the new launch, and Ctrl-C still stops it afterwards.

MutInt has to be started again because the update is applied *before* the server comes up: a
running MutInt cannot safely replace the code it is executing.

- A copy of MutInt that was started some other way -- a bare `runserver`, a WSGI server --
  cannot start itself again, and there the button is **Install update** instead. It stages the
  version, and the page then says to **quit MutInt and start it again** by hand.

Either way that one launch does everything: it moves the working tree, installs any
dependencies the new version added, installs any new external tools, and applies any new
migrations. You do not have to run `install` or `migrate` yourself.

## From a terminal

```bash
./mutint update --check          # what is available; change nothing
./mutint update                  # check, then move onto it
./mutint update --to v1.4.0      # a particular version
./mutint update --channel main   # remember which channel to follow
```

`./mutint update` moves the working tree and stops there, so **run `./mutint start`
afterwards** — until you do, the code has moved and the database has not.

## Two channels

| Channel | What it follows |
|---|---|
| **Releases** | tagged versions only — the default, and what a shared installation should run |
| **Development** | the `main` branch, so every change as it lands |

Development is useful for trying a fix before it is released. It carries work that has not been
through a release, so a change that turns out to be wrong reaches you before anyone has had the
chance to notice.

## What it does first

**It backs the database up.** A `pg_dump` is written to `data/backups/` before the working tree
moves, named for the version you are leaving. `--no-backup` skips it. A deployment pointed at
its own PostgreSQL server (`MUTINT_DB_HOST`) is skipped too — backups there are the operator's.

**The database, and only the database.** `data/store` — the reads, the BAMs, the coverage
BigWigs, breseq's reports — is not in the dump. It does not need to be: an update never
touches it, so the rows a restore brings back still point at files that are still there. It is
also typically hundreds of times the size of the dump, which is what makes keeping several of
these affordable.

**The last five are kept.** Each dump is the whole database, and the Development channel can
update daily, so the newest five are kept and older ones are deleted as each new dump lands.
Only files this wrote are eligible — a dump you took yourself and named yourself stays. If you
want one kept indefinitely, rename it.

**It refuses to touch a checkout somebody is working in.** If there are uncommitted changes, or
commits the remote has not seen, the update stops and names what it found rather than
discarding it. That is a development checkout, and `git pull` is the right tool for one.

## After it

An updated installation sits on a **detached HEAD**, which is correct: it is pinned to a
release rather than following a branch. `git status` says so, and it is not a problem to fix.

`./mutint rebuild --all --force` recomputes derived data. An update does this for you; it is
worth knowing about if you ever restore a database by hand.

## If something goes wrong

The **Update** page reports what the last attempt did, including a failure — an update that
cannot run is recorded rather than stopping MutInt from starting, so the page is where you find
out. If any part of an update cannot be fetched, the version you had is put back whole.

An installation cloned from a folder on the same computer cannot install a component that an
update adds, because git refuses to. Point it at the repository it came from, then update again:

```bash
git remote set-url origin https://github.com/mutint/mutint.git
```

To go back, update to the version you came from:

```bash
./mutint update --to v1.3.0
```

Going *back* across a migration is not something any tool can do safely in general, which is
what the dump in `data/backups/` is for.

!!! note "Migrations only ever go forward"

    A migration is fixed the moment it is published, and later versions add to it rather than
    rewriting it — see [Releasing](../contributing/releasing.md). That holds on the Development
    channel too, which is what makes the channel safe to run with data: the migrations you take
    part-way between releases are the same ones the release ships, so updating on to it never
    asks you to start again.

    If your database ever holds a migration the installed code does not ship, `./mutint start`
    refuses to migrate and says so, instead of failing later with an error about a table that
    already exists. It is a bug worth reporting.

## Installations that do not update themselves

A deployment can turn the feature off with `MUTINT_UPDATE_ENABLED = False`. The **Update** page
still lists what is installed; it simply offers no buttons.

One served from a private repository can leave it on, as ALEdb does, but its server needs read
access to that repository, such as a deploy key, before it can check for updates.
