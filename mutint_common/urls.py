from django.urls import include, re_path
from django.views.generic import RedirectView
from django.contrib import admin
from mutint_common import crawlers
from mutint_common.guard_registry import costly
from mutint_common.plugin_registry import get_plugin_urlpatterns
from mutint_common.preferences import preferences


def admin_enabled():
    """Whether Django admin is served. `MUTINT_ADMIN`, on by default."""
    from django.conf import settings
    return bool(getattr(settings, 'MUTINT_ADMIN', True))


def get_core_urlpatterns():
    """Return the full list of URL patterns provided by mutint-core apps.

    Assembled projects import this instead of duplicating the pattern list:

        from mutint_common.urls import get_core_urlpatterns
        urlpatterns = get_core_urlpatterns() + [path('myapp/', include('myapp.urls'))]
    """
    from django.apps import apps as django_apps

    from mutint_dashboard.views import storage
    from mutint_common import content_policy
    from mutint_update.views import (security_page, security_two_factor_reset,
                                     security_unlock, traffic_page)
    from mutint_experiment.version_views import accession_page, version_download, withdrawn_update

    _auth_cfg = next(
        (cfg for cfg in django_apps.get_app_configs() if getattr(cfg, 'auth_app', False)),
        None,
    )

    urlpatterns = [
        re_path(r'^', include('mutint_home.urls')),
        re_path(r'^overview', include('mutint_dashboard.urls')),
        # The Overview's address until December 2026; links to it are out there.
        re_path(r'^dashboard/?$', RedirectView.as_view(url='/overview', permanent=True)),
        re_path(r'^storage/$', storage, name='storage'),
    ]
    # Django admin can be left out of an installation that does not use it:
    # MUTINT_ADMIN=0 in data/site.env, or MUTINT_ADMIN = False in settings. One fewer
    # sign-in page to defend; the sidebar's link goes with it.
    if admin_enabled():
        urlpatterns.append(re_path(r'^admin/', admin.site.urls))
    # Answer 404 unless the `crawlers` guard is on. See mutint_common/crawlers.py.
    urlpatterns += [
        re_path(r'^robots\.txt$', crawlers.robots, name='robots'),
        re_path(r'^sitemap\.xml$', crawlers.sitemap, name='sitemap'),
    ]

    if _auth_cfg:
        urlpatterns += [
            re_path(r'^accounts/', include(f'{_auth_cfg.name}.urls', namespace='accounts'))
        ]

    urlpatterns += [
        re_path(r'^about', include('mutint_about.urls')),
        # Four subjects that shared one `^ale/` prefix, each at its own. Projects and
        # groups were never about ALEs at all; the experiment and the sample are, and are
        # still two different things to address.
        re_path(r'^experiment/', include('mutint_experiment.experiment_urls')),
        re_path(r'^sample/', include('mutint_experiment.sample_urls')),
        re_path(r'^project/', include('mutint_experiment.project_urls')),
        re_path(r'^group/', include('mutint_experiment.group_urls')),
        re_path(r'^export/', include('mutint_export.urls')),
        re_path(r'^import/', include('mutint_import.urls')),
        re_path(r'^jobs/', include('mutint_jobs.urls')),
        re_path(r'^update/', include('mutint_update.urls')),
        re_path(r'^security/$', security_page, name='security'),
        re_path(r'^security/unlock/$', security_unlock, name='security_unlock'),
        re_path(r'^security/traffic/$', traffic_page, name='traffic'),
        re_path(r'^security/csp-report$', costly('free')(content_policy.report),
                name='csp_report'),
        re_path(r'^security/two-factor/reset/$', security_two_factor_reset,
                name='security_two_factor_reset'),
        re_path(r'^curate/', include('mutint_curate.urls')),
        re_path(r'^mutations/', include('mutint_sample.urls')),
        re_path(r'^search/', include('mutint_search.urls')),
        re_path(r'^stats/', include('mutint_stats.urls')),
        re_path(r'^counts/', include('mutint_stats.counts_urls')),
        # Writing the reader's filter back from a page that applies it in the browser.
        re_path(r'^filter/', include('mutint_filter.urls')),
        # What a page remembers about one person -- see mutint_common/preferences.py. Here
        # rather than under an app because the store is any component's to write to.
        re_path(r'^preferences/$', preferences, name='preferences'),
    ]

    urlpatterns += get_plugin_urlpatterns()
    # `/EVOX000123`, the address an accession number is quoted by. After everything else, and
    # there whether or not the site issues them: off, it is the 404 it would have been.
    urlpatterns += [
        re_path(r'^(?P<accession>[A-Za-z]{2,8}[0-9]{6,}(?:\.[0-9]+)?)/?$', accession_page, name='accession'),
        re_path(r'^(?P<accession>[A-Za-z]{2,8}[0-9]{6,})/withdrawn/$', withdrawn_update,
                name='withdrawn_update'),
        re_path(r'^(?P<accession>[A-Za-z]{2,8}[0-9]{6,}\.[0-9]+)/download$', costly('download')(version_download),
                name='version_download'),
    ]
    return urlpatterns
