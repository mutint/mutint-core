"""Rules for crawlers: the `crawlers` guard.

A search engine should find a public site's projects and experiments. It should not walk
every mutation table under every filter, download every export, or page through the API:
each of those costs the server seconds and tells a search index nothing a description does
not. So the guard publishes three things:

- **`/robots.txt`**, which closes the whole site and opens it again for the pages named in
  `allow`: the front page, the project and experiment lists and pages, an experiment's
  Overview, the installation's Overview, About, and accession numbers where a site has them.
- **`X-Robots-Tag: noindex, nofollow`** on every other response, for a crawler that reached
  a page by a link and did not ask first.
- **`/sitemap.xml`**, the public projects and experiments, so they are found without
  following links.

**An allow-list, because core cannot name what plugins add.** A page a plugin serves is
closed without the plugin doing anything, and a plugin whose page is worth indexing says so
in the guard's `allow` setting. A deny-list would open every new page by default.

**This asks; it does not enforce.** A crawler that ignores `robots.txt` is slowed by request
limits, not by this. `block` is a list of user-agent names told to stay out entirely.

Off, `/robots.txt` and `/sitemap.xml` are 404 and no header is added, which is what a
desktop installation wants: nothing is reading it.
"""

from xml.sax.saxutils import escape

from django.http import Http404, HttpResponse

from mutint_common import guard_registry

GUARD = 'crawlers'

#: Path prefixes a crawler may read. `$` ends a path, as robots.txt writes it.
ALLOW = ('/$', '/project/', '/experiment/', '/stats/', '/overview', '/about',
         '/robots.txt', '/sitemap.xml')
DEFAULTS = {'allow': ALLOW, 'block': ()}

HEADER = 'X-Robots-Tag'
CLOSED = 'noindex, nofollow'

#: A sitemap file may hold 50,000 addresses; nothing here pages past that.
SITEMAP_LIMIT = 50000


def config():
    return guard_registry.config(GUARD)


def allowed_prefixes(chosen):
    """The guard's `allow` plus one prefix per kind of accession number."""
    found = list(chosen.get('allow') or ())
    try:
        from mutint_experiment import accessions
        found += ['/' + prefix for prefix in accessions.prefixes().values()]
    except Exception:  # noqa: BLE001 -- no accessions is the common case
        pass
    return found


def is_open(path, chosen):
    for prefix in allowed_prefixes(chosen):
        if prefix.endswith('$'):
            if path == prefix[:-1]:
                return True
        elif path.startswith(prefix):
            return True
    return False


def robots_text(chosen, sitemap_url=None):
    lines = []
    for agent in chosen.get('block') or ():
        lines += ['User-agent: %s' % agent, 'Disallow: /', '']
    lines.append('User-agent: *')
    lines += ['Allow: %s' % prefix for prefix in allowed_prefixes(chosen)]
    lines.append('Disallow: /')
    if sitemap_url:
        lines += ['', 'Sitemap: %s' % sitemap_url]
    return '\n'.join(lines) + '\n'


def public_addresses():
    """Paths of the public projects and experiments, as an anonymous reader may open them."""
    from django.contrib.auth.models import AnonymousUser

    from mutint_experiment.permissions import accessible_projects
    from mutint_experiment.utils import get_all_user_exps
    anonymous = AnonymousUser()
    found = ['/']
    for pk in accessible_projects(anonymous).order_by('pk').values_list('pk', flat=True):
        found.append('/project/%d/' % pk)
    for pk in get_all_user_exps(anonymous).order_by('pk').values_list('pk', flat=True):
        found.append('/stats/?experiment_id=%d' % pk)
    return found[:SITEMAP_LIMIT]


def robots(request):
    chosen = config()
    if chosen is None:
        raise Http404()
    return HttpResponse(robots_text(chosen, request.build_absolute_uri('/sitemap.xml')),
                        content_type='text/plain; charset=utf-8')


def sitemap(request):
    if config() is None:
        raise Http404()
    rows = ''.join('  <url><loc>%s</loc></url>\n' % escape(request.build_absolute_uri(path))
                   for path in public_addresses())
    body = ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n%s</urlset>\n' % rows)
    return HttpResponse(body, content_type='application/xml; charset=utf-8')


def after(request, response, chosen):
    if HEADER not in response.headers and not is_open(request.path_info, chosen):
        response.headers[HEADER] = CLOSED
    return response


def connect():
    guard_registry.register_guard(GUARD, after=after,
                                  priority=guard_registry.PRIORITY_RESPONSE, defaults=DEFAULTS)
