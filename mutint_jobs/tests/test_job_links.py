"""The ways off a job's log page: back to `/jobs/`, back to where it started, on to its result."""

import shutil
import tempfile
from types import SimpleNamespace

from django.apps import apps
from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase, override_settings

from mutint_common import job_link_registry
from mutint_common.job_link_registry import job_link, links_for, register_job_links
from mutint_jobs import logs
from mutint_jobs.models import Job

DATABASE_BACKEND = {"default": {"BACKEND": "django_tasks_db.DatabaseBackend"}}
TASK = "app.tasks.thing"


def _register(links, task=TASK):
    register_job_links(apps.get_app_config("mutint_jobs"), task, links)


class RegistryTestCase(SimpleTestCase):
    def tearDown(self):
        job_link_registry.unregister_job_links(TASK)

    def job(self):
        return SimpleNamespace(task_path=TASK, task_result_id="r")

    def test_an_unregistered_task_has_no_links(self):
        self.assertEqual(links_for(self.job()), {"origin": None, "result": None})

    def test_a_registered_task_has_its_links(self):
        _register(lambda job: {"origin": job_link("Start", "/start/"),
                               "result": job_link("Done", "/done/")})
        self.assertEqual(links_for(self.job()),
                         {"origin": {"label": "Start", "url": "/start/"},
                          "result": {"label": "Done", "url": "/done/"}})

    def test_an_origin_that_is_the_result_is_dropped(self):
        """Two buttons to one page read as two places."""
        _register(lambda job: {"origin": job_link("Runs", "/runs/"),
                               "result": job_link("Results", "/runs/")})
        self.assertEqual(links_for(self.job()),
                         {"origin": None, "result": {"label": "Results", "url": "/runs/"}})

    def test_a_callable_that_raises_costs_only_its_links(self):
        def broken(job):
            raise RuntimeError("no")

        _register(broken)
        with self.assertLogs("mutint_common.job_link_registry", level="ERROR"):
            self.assertEqual(links_for(self.job()), {"origin": None, "result": None})

    def test_a_task_object_is_keyed_by_the_path_the_job_records(self):
        """`Job.task_path` is `task.module_path`, so the two must agree."""
        from mutint_import import tasks

        self.assertEqual(job_link_registry.task_path_of(tasks.build_coverage),
                         tasks.build_coverage.module_path)


class LogPageTestCase(TestCase):
    def setUp(self):
        self.store = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.store, True)
        patcher = override_settings(MUTINT_STORE_DIR=self.store)
        patcher.enable()
        self.addCleanup(patcher.disable)
        self.addCleanup(job_link_registry.unregister_job_links, TASK)

        self.user = User.objects.create(username="asker", email="a@e.com", is_active=True)
        self.client.force_login(self.user)
        # Under the suite's immediate backend the queue cannot answer, so this job reads as
        # finished -- the state in which a result is offered.
        self.job = Job.objects.create(task_result_id="result-1", task_path=TASK,
                                      user=self.user, label="A job")
        with logs.open_log("result-1") as log:
            logs.write(log, "done")

    def page(self):
        return self.client.get("/jobs/%d/log" % self.job.pk).content.decode()

    def test_every_log_links_back_to_the_jobs_list(self):
        html = self.page()
        self.assertIn('id="job-log-jobs"', html)
        self.assertIn('href="/jobs/"', html)
        self.assertNotIn('id="job-log-origin"', html)

    def test_a_finished_job_links_to_where_it_started_and_to_its_result(self):
        _register(lambda job: {"origin": job_link("Run breseq", "/breseq/?experiment_id=4"),
                               "result": job_link("Mutations — S1", "/mutations/x")})
        html = self.page()
        self.assertIn('href="/breseq/?experiment_id=4"', html)
        self.assertIn("&larr; Run <i>breseq</i>", html)
        self.assertIn('href="/mutations/x"', html)
        self.assertIn("Mutations — S1", html)

    def test_a_job_with_no_result_renders_the_button_hidden(self):
        """So a poll has somewhere to put one; and none is offered."""
        _register(lambda job: {"origin": job_link("Start", "/start/")})
        html = self.page()
        self.assertRegex(html, r'id="job-log-result"\s+hidden')

    def test_the_tail_of_a_finished_job_carries_its_result(self):
        _register(lambda job: {"result": job_link("Done", "/done/")})
        body = self.client.get("/jobs/%d/log/tail" % self.job.pk).json()
        self.assertTrue(body["finished"])
        self.assertEqual(body["result"], {"label": "Done", "url": "/done/"})


@override_settings(TASKS=DATABASE_BACKEND)
class RunningJobTestCase(TestCase):
    """Against the database backend, because only there can a job still be running."""

    def setUp(self):
        self.store = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.store, True)
        patcher = override_settings(MUTINT_STORE_DIR=self.store)
        patcher.enable()
        self.addCleanup(patcher.disable)

        self.user = User.objects.create(username="asker", email="a@e.com", is_active=True)
        self.client.force_login(self.user)

    def _sample(self):
        from mutint_experiment.models import Experiment, Population
        from mutint_sample.models import Sample

        experiment = Experiment.objects.create(name="e")
        population = Population.objects.create(experiment=experiment, name="Ara-1")
        return experiment, Sample.objects.create(population=population, time_point=500,
                                                 is_clonal=True, name="A")

    def _queued(self, sample_id=123456789, experiment=None):
        from mutint_import import tasks as import_tasks
        from mutint_jobs import jobs as jobs_api

        return jobs_api.enqueue(import_tasks.build_coverage, sample_id, user=self.user,
                                experiment=experiment)

    def test_a_running_job_offers_no_result_yet(self):
        """A coverage job's sample exists before the job ends; the link waits for the end."""
        experiment, sample = self._sample()
        job = self._queued(sample.pk, experiment)

        html = self.client.get("/jobs/%d/log" % job.pk).content.decode()
        self.assertRegex(html, r'id="job-log-result"\s+hidden')
        self.assertNotIn("sample_id=%d" % sample.pk, html)

        body = self.client.get("/jobs/%d/log/tail" % job.pk).json()
        self.assertFalse(body["finished"])
        self.assertIsNone(body["result"])

    def test_a_coverage_job_links_the_sample_it_was_about(self):
        """Read off the queue's own record of the call: coverage keeps no row."""
        from mutint_import.job_links import coverage_job_links
        from mutint_jobs import queue

        experiment, sample = self._sample()
        job = self._queued(sample.pk, experiment)

        self.assertEqual(queue.args_of(job.task_result_id, job.task_path), [sample.pk])
        self.assertEqual(coverage_job_links(job)["result"]["url"],
                         "/mutations/breseq?experiment_id=%d&sample_id=%d"
                         % (experiment.pk, sample.pk))

    def test_a_coverage_job_for_a_sample_since_deleted_links_nowhere(self):
        from mutint_import.job_links import coverage_job_links

        self.assertEqual(coverage_job_links(self._queued()), {})
