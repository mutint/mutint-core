# Sign-in protection and crawlers

Five protections come on when an installation is run with [`serve`](hosting.md). Each is a
**guard**: it can be turned off by name, and none of them runs on a desktop installation
started with `start`.

| guard | what it does |
|---|---|
| `login_lockout` | locks an account, or blocks an address, after repeated wrong passwords |
| `two_factor` | asks for a code from an authenticator app after the password |
| `crawlers` | tells search engines which pages to index and which to leave alone |
| `throttle` | limits how often one visitor may ask for pages. See [Request limits](request-limits.md) |
| `work_limits` | limits how many costly pages are built at once. See [Request limits](request-limits.md) |
| `page_cache` | keeps pages made for readers who are not signed in. See [Kept pages, traffic and content policy](kept-pages-and-traffic.md) |
| `traffic_log` | writes one line for every request |
| `content_policy` | reports what a content security policy would block, and blocks nothing |

To turn one off on a server, name it in `data/site.env`:

```bash
MUTINT_GUARDS_OFF=crawlers
```

`./mutint security`, and **Manage > Security**, say which are on.

## Wrong passwords

- **5 wrong passwords for one account within 15 minutes** lock that account for 15 minutes.
  While it is locked the right password is refused too, and the sign-in page says how long
  is left.
- **20 wrong passwords from one address within an hour** block sign-in from that address
  for an hour, whatever name is tried.

Reading the site is not affected, only signing in. Django admin's sign-in page is covered
by the same limits.

A lock lifts by itself. To lift one sooner:

- **Manage > Security** lists what is locked, with an **Unlock** button for each.
- From the server, which is how the only administrator gets back in:

```bash
./mutint unlock                 # what is locked now
./mutint unlock alice           # let alice try again
./mutint unlock --address 203.0.113.9
```

!!! note "Somebody can lock an account on purpose"

    Anyone who knows an account's name can lock it for 15 minutes at a time by typing wrong
    passwords. That is the cost of any lockout. The address limit bounds how many accounts
    one machine can do it to.

## Two-factor sign-in

With it set up, signing in takes the password and then the six-digit code an authenticator
app shows. A stolen or guessed password is then not enough.

**Administrators (superusers) must set it up.** The first page an administrator opens after
`serve` is first run is the set-up page, and nothing else opens until it is done. Everyone
else may set it up from **User > Two-factor Sign-in** and is not required to.

Setting up:

1. Open an authenticator app: Google Authenticator, Microsoft Authenticator, 1Password, Duo
   and others all work.
2. Scan the code on the page, or type the key under it.
3. Type the six-digit code the app shows.
4. **Save the ten recovery codes** somewhere that is not the phone. Each works once in
   place of a code from the app. They are shown once.

A lost phone:

- A recovery code signs in. Then make new codes, or ask an administrator to reset the
  account and set it up again on the new phone.
- With no recovery codes, an administrator presses **Reset** beside the account on
  **Manage > Security**.
- For the only administrator, from the server:

```bash
./mutint two_factor                  # who has it set up
./mutint two_factor --reset alice    # remove alice's
```

A wrong code counts as a wrong password, so guessing codes locks the account.

To require it of more people, a project sets the guard's `require` in its
`config/settings.py`:

```python
MUTINT_GUARDS["two_factor"] = {"require": "admins"}
```

| `require` | who must set it up |
|---|---|
| `superusers` | administrators of the installation. The default |
| `admins` | those, and anyone who administers or owns a project |
| `everyone` | every account |
| `nobody` | nobody; anyone still may |

## Search engines and other crawlers

`/robots.txt` lets a crawler read the front page, the lists of projects and experiments,
each project's and experiment's own page, an experiment's Overview, the installation's
Overview and About. Everything else is closed to it: mutation tables, exports, plots,
search, the API and every page a plugin adds. Closed pages also carry an
`X-Robots-Tag: noindex, nofollow` header. `/sitemap.xml` lists the public projects and
experiments.

This asks crawlers; it cannot make them. One that ignores `robots.txt` meets the
[request limits](request-limits.md).

To keep a named crawler out entirely, or to open a plugin's page:

```python
from mutint_common import crawlers
MUTINT_GUARDS["crawlers"] = {
    "block": ["GPTBot", "CCBot"],
    "allow": crawlers.ALLOW + ("/genome/",),
}
```

## Django admin

`/admin/` is behind the same lockout and second factor. An installation that does not use
it can leave it out, which removes one sign-in page:

```bash
MUTINT_ADMIN=0        # in data/site.env
```
