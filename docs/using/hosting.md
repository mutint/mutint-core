# Hosting a site

`./mutint start` runs MutInt for the person at the keyboard: a development server on this
machine only, debug pages on, signed in without asking. **`./mutint serve` runs the same
installation for other people.** Nothing else about the installation differs: the same
checkout, database and files, started with a different word.

## What `serve` changes

| | `start` | `serve` |
|---|---|---|
| Server | Django's development server | gunicorn, several processes |
| Debug pages | on | off |
| Sign-in | automatic while there is one account | always asked for |
| `admin` / `admin` account | created | never created |
| HTTPS | not expected | required: plain HTTP is redirected, cookies are HTTPS-only |
| Secret key | shared by every checkout | this installation's own, made on first run in `data/secret_key` |
| Static files | served by Django | collected, and served by the application |
| Browser | opened | not opened |
| Background workers, updates and restart from the Update page | yes | yes |

`serve` refuses to start with debug on, with the shared secret key, or with no public
hostname, and says which.

## What goes in front

`serve` listens on `127.0.0.1:8000`. A **reverse proxy** on the same machine faces the
internet, ends HTTPS and passes requests on. That is not optional: a Python process cannot
afford slow connections or a flood, and the proxy can.

[Caddy](https://caddyserver.com) is the least work, because it obtains and renews its own
certificate. The whole configuration, in `/etc/caddy/Caddyfile`:

```
mysite.example.org {
    encode zstd gzip
    request_body {
        max_size 2GB
    }
    reverse_proxy 127.0.0.1:8000
}
```

Caddy sets `X-Forwarded-For` and `X-Forwarded-Proto`, which is what MutInt reads. With
nginx, set both yourself (`proxy_set_header X-Forwarded-For $remote_addr;` and
`proxy_set_header X-Forwarded-Proto $scheme;`) and pass `Host` through.

## The site's own settings: `data/site.env`

A server's settings live in one file, `data/site.env`, which every command reads and no
update touches. `KEY=value` lines; `#` starts a comment.

```
MUTINT_HOSTS=mysite.example.org
MUTINT_BACKUP_REMOTE=backup:mysite
```

| setting | default | for |
|---|---|---|
| `MUTINT_HOSTS` | none | the names the site answers to, comma-separated. Required by `serve`. `.example.org` means the domain and its subdomains |
| `MUTINT_TRUSTED_PROXIES` | 1 under `serve` | how many reverse proxies stand in front. A visitor's address is read that many entries from the right of `X-Forwarded-For`. Raise it to 2 if a CDN or a campus proxy sits in front of yours |
| `MUTINT_HTTPS` | on under `serve` | `0` for a private network with no certificate. Sign-in then travels unencrypted, and `security` says so |
| `MUTINT_HSTS_SECONDS` | 30 days | how long browsers are told to insist on HTTPS |
| `MUTINT_GUARDS_OFF` | none | guards to turn off, comma-separated: `login_lockout`, `two_factor`, `crawlers`, `throttle`, `work_limits`. See [Sign-in protection and crawlers](sign-in-protection.md) |
| `MUTINT_ADMIN` | on | `0` leaves Django admin out |
| `MUTINT_BACKUP_REMOTE`, `MUTINT_BACKUP_KEEP` | none; `7,4,12` | see [Backups](backups.md) |

Anything set in the real environment wins over the file. The database variables
(`MUTINT_DB_HOST` and the rest) are read before this file can be, so they must be in the
real environment.

!!! warning "Get the proxy count right"

    Too low and every visitor appears to be the proxy. Too high and a visitor can claim any
    address by sending a header. One proxy on the same machine is `1`.

## Starting it at boot

A systemd unit, `/etc/systemd/system/mutint.service`. Change the user and the path:

```ini
[Unit]
Description=MutInt
After=network-online.target
Wants=network-online.target

[Service]
User=mutint
WorkingDirectory=/srv/mutint
ExecStart=/srv/mutint/mutint serve
Restart=on-failure
RestartSec=5
KillMode=control-group
TimeoutStopSec=60

[Install]
WantedBy=multi-user.target
```

`systemctl enable --now mutint`. The process systemd starts is the one that owns the
database and the workers, and the Update page's **Restart** replaces it in place, so
systemd sees the same service throughout.

And once a day, `/etc/systemd/system/mutint-nightly.service` and `.timer`:

```ini
[Unit]
Description=MutInt nightly housekeeping and backup

[Service]
Type=oneshot
User=mutint
WorkingDirectory=/srv/mutint
ExecStart=/srv/mutint/mutint nightly
```

```ini
[Unit]
Description=MutInt nightly housekeeping and backup

[Timer]
OnCalendar=*-*-* 03:00:00
RandomizedDelaySec=15m
Persistent=true

[Install]
WantedBy=timers.target
```

`./mutint nightly` deletes expired sessions, reaps abandoned uploads and queue rows, and
takes the [backup](backups.md). It fails if any step did, so `systemctl status
mutint-nightly` says whether last night worked.

## First run

```bash
./mutint install                 # as the service's user
./mutint createsuperuser         # serve makes no account
echo 'MUTINT_HOSTS=mysite.example.org' >> data/site.env
./mutint serve                   # or: systemctl start mutint
./mutint security
```

## Checking it

`./mutint security` lists how the installation is protected and what is not, and exits
non-zero when something must be fixed. **Manage > Security** in the sidebar shows the same
list to an administrator. Run before `serve`, it says what `serve` would change.

`serve` also turns on limits on wrong passwords, two-factor sign-in for administrators, and
rules for crawlers: see [Sign-in protection and crawlers](sign-in-protection.md). **The first
administrator to sign in is sent to set up two-factor sign-in**, so have an authenticator app
to hand.

It also limits how often one visitor may ask for pages and how many costly pages are
built at once: see [Request limits](request-limits.md). What it cannot do is absorb a
flood: traffic that large has to be stopped before it reaches the server, by the proxy or
by a service in front of it.

And it keeps the pages it makes for readers who are not signed in, writes a line for
every request to `data/logs`, and reports what a content security policy would block:
see [Kept pages, the traffic log and the content policy](kept-pages-and-traffic.md).

## Options

```bash
./mutint serve --port 8001          # another port, for a second site on one machine
./mutint serve --web-processes 6    # server processes; default one per core, 2 to 4
./mutint serve --workers 2          # background workers, as for start
./mutint serve --host 0.0.0.0       # only when the proxy is on another machine
```
