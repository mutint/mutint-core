"""The links on a coverage job's log page: the sample whose coverage it built.

Registered through `mutint_common.job_link_registry` by this app's `ready()`. Coverage has no
row of its own -- the task is handed a sample's primary key and nothing else -- so the sample
is read off the queue's record of the call, `queue.args_of`, and a job the queue has pruned
links nowhere rather than somewhere guessed.

**No origin.** A coverage job is enqueued by whichever import made the sample: a Results
Folder drop, `./mutint import`, or a *breseq* run that handed its output to the importer.
Pointing back at any one of those pages would be wrong for the others.
"""

from mutint_common.job_link_registry import job_link


def coverage_job_links(job):
    from mutint_jobs import queue
    from mutint_sample.models import Sample
    from mutint_sample.mutation_matrix import sample_page_url

    args = queue.args_of(job.task_result_id, job.task_path)
    if not args:
        return {}
    sample = Sample.objects.filter(pk=args[0]).select_related("population").first()
    if sample is None:
        return {}
    return {"result": job_link("Mutations — %s" % sample.label,
                               sample_page_url(sample, job.experiment))}
