# Kept pages, the traffic log and the content policy

Three more things an installation run with [`serve`](hosting.md) switches on. None runs on
a desktop installation, and each can be turned off by name.

## Kept pages

A page made for a reader who is not signed in, and who has chosen no filter, is the same
for every such reader and for every crawler. MutInt keeps it and gives the kept copy to
the next one without building it again. This is the cheapest protection a site has
against crawlers: a kept page costs a file read.

- **Who gets a kept page.** Only a reader who is not signed in and whose browser carries
  no session. Signing in, or setting a filter, starts a session, and from then on every
  page is made for that reader alone. So a kept page only ever holds what anyone may see.
- **How long it is kept.** Until anything on the installation changes, and five minutes
  at most. An import, an edit, a release, or a project made private all throw every kept
  page away at once.
- **What is not kept.** Downloads, anything over 8 MB, the sign-in pages, and the pages
  under Manage.
- **Browsers and crawlers are told to ask again.** Each such page carries an `ETag`, so a
  program that already has it is answered `304 Not Modified` with no body.

A kept page still counts against the visitor's [request limits](request-limits.md). It
takes no place among the costly requests running at once.

The pages are files in `data/cache`. They are not backed up, and deleting the folder
costs only building the pages again.

```python
MUTINT_GUARDS["page_cache"] = {"seconds": 900}
```

### A released archive is not built twice

Where a site releases versions, an experiment's archive is served from the file kept at
its latest release for as long as the data is still what that release holds. MutInt
compares the two once after each change to the installation, and until the next change
every download of that archive is the kept file.

## The traffic log

One line for every request, in `data/logs/traffic-YYYY-MM-DD.log`:

```
2026-12-31T18:04:05Z 203.0.113.9 200 costly 132ms GET /mutations/breseq?sample_id=4 u=- c=hit "Mozilla/5.0 ..."
```

The fields are the time (UTC), the visitor's address, the status, the kind of request,
how long the answer took, the method and path, the account's id (`u=`), whether a kept
page answered (`c=hit`), and what the program calls itself. A status of 429 is a request
limit's refusal and 503 a busy server's.

**Manage > Traffic** shows the busiest addresses and programs of the last hour, day or
week, and who was refused. `./mutint traffic` prints the same; `--hours N` sets how far
back.

The log holds visitors' addresses. Files older than 30 days are deleted by
[`nightly`](backups.md).

```python
MUTINT_GUARDS["traffic_log"] = {"days": 14}
```

### Blocking a repeat offender at the firewall

`fail2ban` can read the log and block an address that keeps being refused, before its
requests reach MutInt at all. A filter, `/etc/fail2ban/filter.d/mutint.conf`:

```ini
[Definition]
failregex = ^\S+ <HOST> (429|503) 
datepattern = ^%%Y-%%m-%%dT%%H:%%M:%%SZ
```

and a jail, in `/etc/fail2ban/jail.local`:

```ini
[mutint]
enabled  = true
filter   = mutint
logpath  = /srv/mutint/data/logs/traffic-*.log
maxretry = 100
findtime = 600
bantime  = 3600
```

That blocks for an hour an address refused 100 times in ten minutes. Behind a proxy on
another machine the address to block is not the one the firewall sees, so this is for a
server whose proxy is on the same machine.

## The content policy

A content security policy tells a browser where a page's scripts and styles may come
from, which limits what hostile markup could do if any ever reached a page. MutInt's pages
were not written under one, and most carry scripts inline, which a useful policy forbids.

So the policy is sent in **report-only** form. A browser blocks nothing, and reports
each thing the policy would have blocked. **Manage > Traffic** lists those reports,
the commonest first. They are the list of what must change before the policy can be
enforced.

Nothing a page loads is affected, Google Analytics included.

## Turning one off

In `data/site.env`:

```
MUTINT_GUARDS_OFF=page_cache,content_policy
```

The names are `page_cache`, `traffic_log` and `content_policy`. `./mutint security` and
**Manage > Security** say which are on.
