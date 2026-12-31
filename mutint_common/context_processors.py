from django.conf import settings

from mutint_common.version import __version__


def branding(request):
    """Two separate things, deliberately.

    `branding` is the deployment's identity -- its name, version and logo. It is
    whatever MUTINT_BRANDING says and is empty by default, so an unconfigured
    mutint-core renders no name and no icon at all.

    `mutint_version` is mutint-core's own version, which is not configurable, for
    prose: the About page says which mutint-core this is.

    `asset_version` is what every first-party asset is linked with, as `?v=`: the
    version plus a digest of every installed component's git revision, so the URLs
    change with every commit and not only with every release -- a Development-channel
    update keeps the version, and a browser must still refetch the scripts. See
    `mutint_common.util.compute_asset_version`.
    """
    from mutint_common.util import get_asset_version
    return {
        'branding': getattr(settings, 'MUTINT_BRANDING', {}),
        'mutint_version': __version__,
        'asset_version': get_asset_version(),
    }


def deployment_name():
    """What this deployment calls itself, or None where nothing is branded.

    Not a context processor -- it takes no request. It lives here because this is the module
    that reads `MUTINT_BRANDING`, and it has two callers that must agree: `/update/` and
    `./mutint update --check` both hand it to `mutint_common.update.summarize`, which composes
    one sentence precisely so the page and the command cannot word it differently. A name read
    two ways would put the difference back one level down.

    Read here rather than in `update.py`, which imports nothing from Django -- the entry script
    loads that module before the venv exists.

    None rather than a fallback: standalone mutint-core is unbranded, and the sentence then
    says "A new version is available" rather than inventing a name for it.
    """
    return (getattr(settings, 'MUTINT_BRANDING', None) or {}).get('name') or None


def _two_factor_on():
    from mutint_common import guard_registry
    return guard_registry.enabled('two_factor')


def global_settings(request):
    return {
        'GOOGLE_ANALYTICS_TAG': settings.GOOGLE_ANALYTICS_TAG,
        # What the account block offers: the admin link where admin is served, and the
        # second factor's page where that guard is on.
        'MUTINT_ADMIN': getattr(settings, 'MUTINT_ADMIN', True),
        'two_factor_on': _two_factor_on(),
    }


def plugin_exports(request):
    from mutint_common.plugin_registry import get_export_types
    return {
        'plugin_export_types': get_export_types(),
    }


def nav_items(request):
    from mutint_common.nav_registry import (
        END_SECTION, EXPERIMENT_SECTION, MAIN_SECTION, get_nav_items,
    )
    return {
        'nav_main_items': get_nav_items(MAIN_SECTION),
        'nav_experiment_items': get_nav_items(EXPERIMENT_SECTION),
        'nav_end_items': get_nav_items(END_SECTION),
    }


def request_vocabulary(request):
    """The query-string names and values templates have to spell out.

    A template writes `name="population"` and `value="mixed"` as literals, which is fine until
    one of those words changes meaning. One already has: the mixed-sample token was
    `population`, which is now the model one level up and is what `?population=` becomes, so for
    one commit the same word meant two different things. Routing it through here is what let
    it change in one place -- a literal in a template is the kind of site a Python grep does
    not see and a rename tool cannot reach.

    So the names live in `constants.py` and arrive here. Views need not pass them, and the
    rename is an edit of one module rather than an audit of every form.
    """
    from mutint_common import constants
    return {
        'PARAM_EXPERIMENT': constants.REQUEST_EXPERIMENT_ID,
        'PARAM_POPULATION': constants.REQUEST_POPULATION,
        'PARAM_TREATMENT': constants.REQUEST_TREATMENT,
        'PARAM_SAMPLE_TYPE': constants.REQUEST_SAMPLE_TYPE,
        'PARAM_ALL': constants.REQUEST_ALL,
        'SAMPLE_TYPE_CLONAL': constants.SAMPLE_TYPE_CLONAL,
        'SAMPLE_TYPE_MIXED': constants.SAMPLE_TYPE_MIXED,
    }
