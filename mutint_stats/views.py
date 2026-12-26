import time
from django.http import HttpResponse, Http404, HttpResponseForbidden
from django.template import loader
from django.utils.safestring import mark_safe
from django.conf import settings
from mutint_sample.util import get_evolved_call_queryset, get_ordered_sample_queryset
from mutint_experiment import caller_policy
from mutint_sample import agreement
from mutint_sample.views import common
from mutint_stats.util import get_sample_info_list
from mutint_common.util import get_user_context
from mutint_import.organism import taxon_url
from mutint_stats.counts import category_counts, count_bar
from mutint_stats.tiles import experiment_tiles
import logging
from mutint_common.context_registry import get_experiment_context
from mutint_common.panel_registry import render_overview_panels
from mutint_experiment.models import Experiment
from mutint_experiment.permissions import can_edit_experiment, can_lock_experiment
from mutint_common.logger import user_extra, join_extras

logger = logging.getLogger(__name__)

__author__ = 'pphaneuf'
STATS_TEMPLATE = "stats.html"




def stats(request):
    logger.info("stats usage", extra=user_extra(request))
    try:
        start_time = time.time()
        context = get_user_context(request.user)
        experiment = common.get_experiment(request)
        if experiment:
            context.update(experiment.experiment_context())
            context.update(get_experiment_context(experiment))

        # This used to fetch the experiment a second time here. The file imported the same
        # module twice under two names -- `import mutint_sample.views.common` alongside
        # `from mutint_sample.views import common` -- which made the second call look like a
        # different one, so every view of this page paid for a second Experiment query, a
        # second project FK query and a second permission check, then discarded the object
        # the lines above had already fetched. The duplicate import is gone with it.
        exp_name = experiment.name
        experiment_id=experiment.id
        population = common.get_population(request)
        treatment = common.get_treatment(request)
        treatment_names = common.get_treatment_names(experiment.id)

        sample_queryset = get_ordered_sample_queryset(experiment.id, population,
                                                     treatment=treatment)
        sample_info_list = get_sample_info_list(sample_queryset)

        template = loader.get_template(STATS_TEMPLATE)

        bar = count_bar(category_counts(get_evolved_call_queryset(experiment.id)))

        # Whatever the installed components put on this page under what it owns itself.
        # The needle plot was the first, and lived in this app until it became one: it is
        # `mutint-needle` now, and a deployment without that component simply has no such
        # section. See mutint_common/panel_registry.py.
        panels = render_overview_panels(experiment, request)
        context.update({"experiment_name": exp_name,
                        "population": population,
                        "treatment": treatment,
                        # The sample table draws a Treatment column only when any sample
                        # carries one: a column of blanks on every experiment says nothing.
                        "treatment_names": treatment_names,
                        "experiment_id": experiment_id,
                        # Unfiltered: this page summarizes what the experiment holds, as the
                        # installation's Overview does, and is not a set of rows to read.
                        "taxon_url": taxon_url(experiment.tax_id),
                        "count_bar": bar,
                        # Where several callers were run: how far they agree. Every sample's,
                        # whatever the page is narrowed to, as the tiles are.
                        "agreement": agreement.summary(experiment, list(
                            get_ordered_sample_queryset(experiment.id)
                            .values_list("pk", flat=True))),
                        "callers_not_counted": caller_policy.sentence(
                            caller_policy.not_counted(experiment)),
                        "tiles": experiment_tiles(experiment, bar["n"]),
                        "sample_info_list": sample_info_list,
                        "panels": panels,
                        "notes": experiment.notes,
                        # Gates the whole experiment_actions block. Delete used to render
                        # for everyone -- the POST refused it, so it was a dead end
                        # dressed as an action rather than a hole, but a dead end all the
                        # same. Add and Edit now come and go with it.
                        # `can_edit_experiment`, so the Add/Edit/Delete block also
                        # disappears while the experiment is locked -- every endpoint behind
                        # those buttons refuses a locked experiment, and an action that can
                        # only produce a refusal is the dead end this comment already
                        # describes.
                        "can_edit": can_edit_experiment(request.user, experiment),
                        # Separate, and admin-level: the whole point of the lock is that the
                        # people who ordinarily edit cannot lift it themselves.
                        "can_lock": can_lock_experiment(request.user, experiment),
                        "experiment": experiment,
                        })

        # Rendered before the log, not after: the sample table used to issue two queries per
        # sample while the template ran, so a timing taken above this line reported a page
        # that had not finished being built. Those queries are gone, and this stays below the
        # render so the number keeps meaning what it says.
        rendered = template.render(context, request)
        logger.info("stats performance",
                             extra=join_extras(user_extra(request), {"time taken": time.time() - start_time}))

        return HttpResponse(rendered, content_type="text/html")

    except Experiment.DoesNotExist:
        return common.no_experiment_selected(
            request, get_user_context(request.user), logger, "statistics")
    except Exception as e:
        logger.exception("stats broke", extra=user_extra(request))
        template = loader.get_template("500.html")
        context = get_user_context(request.user)
        context['err_message'] = str(e)
        return HttpResponse(template.render(context, request), content_type="text/html")



def counts(request):
    """The Counts page: an experiment's mutations by kind, per sample or per population, as
    stacked horizontal bars. See `mutint_stats/counts.py` for what is counted."""
    from django.shortcuts import render
    from django.urls import reverse

    from mutint_common.glyphs import count_legend
    from mutint_common.preferences import get_preferences
    from mutint_export.util import safe_filename
    from mutint_filter.view_filter import get_view_filter
    from mutint_stats.counts import experiment_counts

    context = get_user_context(request.user)
    try:
        experiment = common.get_experiment(request)
    except Experiment.DoesNotExist:
        return common.no_experiment_selected(request, context, logger, "mutation counts")
    except ValueError:
        return render(request, "403.html", context, status=403)

    user = request.user
    authenticated = bool(user is not None and user.is_authenticated)
    context.update(experiment.experiment_context())
    context.update(get_experiment_context(experiment))
    context.update({
        "experiment": experiment,
        "experiment_id": experiment.id,
        "experiment_name": experiment.name,
        "data": experiment_counts(experiment, get_view_filter(request, experiment.id)),
        "count_legend": count_legend(),
        # What a download is named by: the project and the experiment, never an id.
        "file_stem": "%s_%s" % (safe_filename(experiment.project.name if experiment.project else ""),
                                safe_filename(experiment.name)),
        "authenticated": authenticated,
        # The page's own choices, and how Compare colors this experiment's samples: the
        # Color samples by menu here shares Compare's key, so the choice follows the reader.
        "preferences": ({**get_preferences(user, "counts."),
                         **get_preferences(user, "mutation_matrix.color.%d" % experiment.id)}
                        if authenticated else {}),
        "preferences_url": reverse("preferences"),
    })
    logger.info("counts page", extra=user_extra(request))
    return render(request, "counts.html", context)
