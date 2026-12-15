"""Registry of the links on a job's log page: where it was started, and where its result is.

Apps call `register_job_links()` from their `AppConfig.ready()`, once per task they enqueue;
`/jobs/<pk>/log` draws what the registered callable returns for that job, beside a link back
to `/jobs/` that every log page has. The fifteenth registry.

**Why this exists.** A job is started from a page -- Run *breseq*, the Import data page's
annotator panel, Specificity -- and its log is opened from that page's run list. Without
these links the log was a dead end: the only way back to the page that started it, or on to
what the job made, was the browser's Back button. Only the component knows either answer,
because only it knows that `run_breseq(4)` became a sample and which one, so the answer is
the component's to give and core's to draw.

**Computed when the page renders, never stored on the job.** The answer is read off the
component's own rows -- a `BreseqRun` by its `task_result_id`, a sample it imported -- so a
job enqueued before its component registered anything has links as soon as it does, a
sample renamed since is linked under its new name, and a run or sample deleted since is
simply not linked. A URL frozen into `Job` at enqueue time would have none of those
properties, and the result is not known at enqueue time anyway.

**Keyed by the task, not the component.** One component may enqueue several tasks whose
pages differ, and `Job.task_path` is what every job carries whichever way it was enqueued.

**The result link is offered only once the job has finished**, whatever the callable says:
the log page asks for it at render when the queue already says so, and again on the poll
that first reports the job over, so it appears without a reload. A callable should still
answer `None` for a result that does not exist -- a failed *breseq* run made no sample --
because a link to an empty page is worse than none.

**Failures are isolated**, the posture `sample_link_registry` takes: a callable that raises
is logged and the page renders with only the link back to `/jobs/`.
"""

import logging

logger = logging.getLogger(__name__)

#: {task_path: {'app', 'task_path', 'links'}}
_providers = {}


def job_link(label, url):
    """One link, as a callable returns it: `job_link("Run breseq", url)`."""
    return {'label': label, 'url': url}


def task_path_of(task):
    """The dotted path `Job.task_path` records for `task`: a `@task` object or a string."""
    if isinstance(task, str):
        return task
    return getattr(task, 'module_path', '') or ''


def register_job_links(app_config, task, links):
    """Register the links for one task's jobs (from `AppConfig.ready()`).

    app_config  the AppConfig itself, `self` at the call site.
    task        the `@task` the jobs run, or its dotted path. Registering it again replaces
                the earlier entry.
    links       callable(job) -> {'origin': link or None, 'result': link or None}, where a
                link is `job_link(label, url)`. `origin` is the page the job was started
                from; `result` is where what it made can be seen. Either may be absent.
    """
    path = task_path_of(task)
    if not path:
        raise ValueError("register_job_links needs a task or its dotted path")
    _providers[path] = {'app': app_config.name, 'task_path': path, 'links': links}
    return path


def unregister_job_links(task):
    """Remove a registered entry. For tests; nothing in the product unregisters."""
    _providers.pop(task_path_of(task), None)


def _clean(value):
    if not value:
        return None
    label, url = value.get('label'), value.get('url')
    if not (label and url):
        return None
    return {'label': str(label), 'url': str(url)}


def links_for(job):
    """`{'origin': link or None, 'result': link or None}` for `job`.

    An origin that is the same page as the result is dropped: two buttons to one place read
    as two places.
    """
    provider = _providers.get(job.task_path or '')
    if provider is None:
        return {'origin': None, 'result': None}
    try:
        answer = provider['links'](job) or {}
        origin, result = _clean(answer.get('origin')), _clean(answer.get('result'))
    except Exception:
        logger.exception("job links for %s (%s) failed; skipping them",
                         job.task_path, provider['app'])
        return {'origin': None, 'result': None}
    if origin and result and origin['url'] == result['url']:
        origin = None
    return {'origin': origin, 'result': result}
