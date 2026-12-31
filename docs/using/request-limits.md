# Request limits

Two protections against a crawler, a runaway script or a deliberate flood of requests.
Both come on when an installation is run with [`serve`](hosting.md), and neither runs on a
desktop installation. A person reading the site should never meet either.

## How often a visitor may ask

Each visitor has a budget of requests a minute, and for costly kinds an hour. A visitor is
an account when signed in, and an address otherwise. Past the budget the answer is
**429 Too Many Requests**, with a `Retry-After` header giving the seconds to wait.

| kind of request | not signed in | signed in |
|---|---|---|
| ordinary pages: lists, Overviews, About | 300 a minute | 600 a minute |
| costly pages: mutation tables, Compare, Genome, Recurrent, Phylogeny, Specificity, Search, Counts | 30 a minute and 300 an hour | 120 a minute |
| downloads: exports, archives, references, `.gd` and VCF files | 10 a minute and 100 an hour | 60 a minute |
| API answers | 60 a minute and 1,000 an hour | the same |

Administrators (superusers) are not limited. Static files are not counted.

The ordinary limit is high on purpose: a classroom can share one address. The hourly
figures are what stop a patient crawler.

!!! note "Scripts that use the API"

    A script should wait the number of seconds `Retry-After` gives and try again. Sample
    `.gd` and VCF files fetched through `/api/` count as API answers. An experiment's
    archive and its reference count as downloads, so fetching every experiment's archive
    takes 100 an hour.

To change a number, a project sets it in `config/settings.py`. Only the kinds named
change:

```python
MUTINT_GUARDS["throttle"] = {
    "anonymous": {"costly": ["60/m", "600/h"], "download": ["20/m", "200/h"]},
}
```

A limit is `N/m` or `N/h`, and an empty list means no limit for that kind.

## How much runs at once

A few dozen mutation tables being built at the same moment can hold every thread of the
server. So costly pages and downloads take a place while they run:

- one address may have **2** running at once, and one account **4**;
- the site runs at most **half its threads' worth** at once, so the other half is always
  free for ordinary pages.

A request that finds no place waits up to 2 seconds for one, then gets **503**, "The
server is busy", with `Retry-After: 5`.

A page being read may also hold the database for at most **30 seconds** a statement.
Imports and other changes are not limited this way.

```python
MUTINT_GUARDS["work_limits"] = {"per_visitor": 3, "site": 12, "statement_seconds": 60}
```

## Turning them off

```bash
MUTINT_GUARDS_OFF=throttle,work_limits      # in data/site.env
```

## Seeing what was refused

Each refusal is written to the server's log, once a minute per visitor, with the address
or account and the kind of request:

```bash
journalctl -u mutint | grep -E "refusing|busy:"
```

`./mutint security` and **Manage > Security** state the limits in force.

## What this does not stop

A flood from thousands of addresses. Each address stays under its own budget, and the
traffic reaches the server whatever MutInt answers. That has to be stopped in front of the
server: by limits in the proxy, or by a service such as Cloudflare.
