# Backups

An installation holds two things nothing can rebuild: its **database**, and its **file
store** (`data/store`: references, alignments, reports, and on a site that releases
versions, the kept archive of every release). `./mutint backup` copies both to another
machine.

## What it does

```bash
./mutint backup              # dump, send, prune
./mutint backup --local      # dump into data/backups and send nothing
./mutint backup --dry-run    # say what would be done
./mutint backup --list       # the backups that could be restored
```

1. The database is dumped to `data/backups/mutint-<date>-<time>.dump`.
2. The dump is sent to the remote, into `db/`, and dumps the keep rule has let go are
   removed there.
3. The file store is synced to the remote, into `store/`. Only new and changed files
   travel. **A file deleted or changed on the site is not deleted from the backup**: the
   backup's copy is moved into `store-changed/<date>-<time>/`.

With no remote set, step 1 still happens and nothing leaves the machine.

## Setting it up

The remote is an [rclone](https://rclone.org) remote. rclone is installed with MutInt
(`env/tools/bin/rclone`). For another Linux machine reached over SSH:

```bash
env/tools/bin/rclone config create backup sftp host backup.example.org user mutint key_file ~/.ssh/id_ed25519
```

Then name it, with a folder, in `data/site.env`:

```
MUTINT_BACKUP_REMOTE=backup:mysite
MUTINT_BACKUP_KEEP=7,4,12
```

`MUTINT_BACKUP_KEEP` is how many daily, weekly and monthly dumps to keep, on the remote and
on this machine. `7,4,12` is the default. No password or key is in any MutInt setting; the
key belongs to rclone and to the account the site runs as.

Run `./mutint backup` once by hand and read what it says. After that it is part of
`./mutint nightly`; see [Hosting a site](hosting.md) for the timer.

## What protects the backups

The site pushes its backups, so anyone who took over the site could reach them. The
protection has to be on the other machine:

- **Take snapshots of the backup folder there** (ZFS, btrfs, LVM or the storage's own), kept
  at least as long as the keep rule, and not deletable by the account the site signs in
  with. A backup overwritten or deleted from the site's side is then still in an earlier
  snapshot.
- Give the site an ordinary account limited to its backup folder.
- Where the other machine has no snapshots, use an account that can add files and not
  delete them (for SFTP, a restricted shell or an append-only rclone `serve`), and prune by
  hand.

## What is not sent

`data/secret_key` and `data/site.env`. A restored site makes a new key, which signs
everybody out once. Keep your own copy of `site.env`; it is a few lines.

## Restoring

On a fresh machine, or the same one:

```bash
./mutint install
# data/site.env with MUTINT_BACKUP_REMOTE, and the rclone remote, as above
./mutint backup --list
./mutint restore --yes           # the newest; or name one
./mutint serve
```

`restore` replaces the **whole database** with the dump's and copies the file store from
the remote over what is here. It refuses without `--yes`, and while anything else is using
the database: stop the site first. `--no-store` restores the database alone. Starting the
site afterwards migrates the restored database to the version installed.

A file the backup moved into `store-changed/` is not restored; copy it back with rclone if
it is the one you need.

## Knowing it ran

`./mutint security` and **Manage > Security** say when the last backup succeeded and warn
when it is more than two days old or the last attempt failed.

## What it does not cover

- A database on another server (`MUTINT_DB_HOST`) is dumped too, provided a `pg_dump` at
  least as new as that server is on the PATH.
- The pre-update dump `./mutint update` takes is separate, stays on this machine, and is
  pruned by its own rule.
