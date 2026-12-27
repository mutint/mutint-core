"""Asking doi.org about an experiment's papers. See `mutint_bibliome.citation`."""

from django.tasks import task


@task
def look_up_publications(experiment_id):
    """Fill in the details of the experiment's DOIs that have none.

    Skipping it costs a formatted citation, and `./mutint publications --fill` asks again. A
    failure to reach doi.org is raised, so the job page says so.
    """
    from mutint_bibliome import citation
    from mutint_experiment.models import Experiment

    experiment = Experiment.objects.filter(pk=experiment_id).first()
    if experiment is None:
        return None
    return sum(citation.fill(publication) for publication in citation.missing(experiment))
