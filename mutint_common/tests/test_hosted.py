"""Hosted mode: what `./mutint serve` turns on, and what it refuses. See
mutint_common/hosted.py."""

import ast
import os
import stat
import tempfile
from types import SimpleNamespace

from django.conf import settings
from django.contrib.auth.models import AnonymousUser, User
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings

from mutint_common import cli, hosted
from mutint_common.auto_login import AutoLoginMiddleware
from mutint_update import restart


class SiteEnvTestCase(SimpleTestCase):

    def test_lines_comments_quotes_and_export(self):
        text = ('# a server\n\nMUTINT_HOSTS=aledb.org, www.aledb.org\n'
                'export MUTINT_BACKUP_REMOTE="backup:aledb"\nnot a line\n = x\n')
        self.assertEqual({'MUTINT_HOSTS': 'aledb.org, www.aledb.org',
                          'MUTINT_BACKUP_REMOTE': 'backup:aledb'},
                         hosted.parse_site_env(text))

    def test_the_real_environment_wins(self):
        root = tempfile.mkdtemp()
        os.makedirs(os.path.join(root, 'data'))
        with open(os.path.join(root, hosted.SITE_ENV), 'w') as handle:
            handle.write('MUTINT_HOSTS=file.example\nMUTINT_HTTPS=0\n')
        environ = {'MUTINT_HOSTS': 'env.example'}
        self.assertEqual(['MUTINT_HTTPS'], hosted.load_site_env(root, environ))
        self.assertEqual({'MUTINT_HOSTS': 'env.example', 'MUTINT_HTTPS': '0'}, environ)

    def test_no_file_and_no_root_are_nothing(self):
        self.assertEqual([], hosted.load_site_env(tempfile.mkdtemp(), {}))
        self.assertEqual([], hosted.load_site_env(None, {}))


class SecretKeyTestCase(SimpleTestCase):

    def test_it_is_generated_once_and_private(self):
        root = tempfile.mkdtemp()
        key = hosted.ensure_secret_key(root)
        self.assertGreaterEqual(len(key), 50)
        self.assertEqual(key, hosted.ensure_secret_key(root))
        mode = stat.S_IMODE(os.stat(os.path.join(root, hosted.SECRET_KEY_FILE)).st_mode)
        self.assertEqual(0o600, mode)

    def test_the_environment_then_the_file_then_the_shared_one(self):
        root = tempfile.mkdtemp()
        self.assertEqual(hosted.INSECURE_SECRET_KEY, hosted.secret_key({}, root))
        key = hosted.ensure_secret_key(root)
        self.assertEqual(key, hosted.secret_key({}, root))
        self.assertEqual('from-env', hosted.secret_key({'DJANGO_SECRET_KEY': 'from-env'}, root))


class SettingsTestCase(SimpleTestCase):

    def test_unhosted_changes_nothing_else(self):
        self.assertEqual({'MUTINT_HOSTED': False, 'MUTINT_TRUSTED_PROXIES': 0,
                          'MUTINT_HTTPS': False}, hosted.settings_for({}))

    def test_hosted_requires_https_and_trusts_one_proxy(self):
        chosen = hosted.settings_for({'MUTINT_HOSTED': '1'})
        self.assertTrue(chosen['SECURE_SSL_REDIRECT'])
        self.assertTrue(chosen['SESSION_COOKIE_SECURE'])
        self.assertTrue(chosen['CSRF_COOKIE_SECURE'])
        self.assertEqual(hosted.DEFAULT_HSTS_SECONDS, chosen['SECURE_HSTS_SECONDS'])
        self.assertEqual(('HTTP_X_FORWARDED_PROTO', 'https'), chosen['SECURE_PROXY_SSL_HEADER'])
        self.assertEqual(1, chosen['MUTINT_TRUSTED_PROXIES'])
        self.assertFalse(chosen['MUTINT_AUTO_LOGIN'])
        self.assertIn('Argon2', chosen['PASSWORD_HASHERS'][0])

    def test_https_can_be_declined_and_then_nothing_assumes_it(self):
        chosen = hosted.settings_for({'MUTINT_HOSTED': '1', 'MUTINT_HTTPS': '0'})
        self.assertFalse(chosen['MUTINT_HTTPS'])
        for name in ('SECURE_SSL_REDIRECT', 'SECURE_HSTS_SECONDS', 'SESSION_COOKIE_SECURE'):
            self.assertNotIn(name, chosen)

    def test_no_proxy_means_the_proxy_header_is_not_believed(self):
        chosen = hosted.settings_for({'MUTINT_HOSTED': '1', 'MUTINT_TRUSTED_PROXIES': '0'})
        self.assertNotIn('SECURE_PROXY_SSL_HEADER', chosen)

    def test_hosts_and_their_origins(self):
        names = hosted.hosts({'MUTINT_HOSTS': 'aledb.org, .example.org',
                              'DJANGO_SERVER_HOST': 'old.example'})
        self.assertEqual(['aledb.org', '.example.org', 'old.example', 'localhost', '127.0.0.1'],
                         names)
        self.assertEqual(['https://aledb.org', 'https://example.org', 'https://*.example.org',
                          'https://old.example'], hosted.trusted_origins(names, True))
        self.assertEqual(['localhost', '127.0.0.1'], hosted.hosts({}))

    def test_the_middleware_goes_where_each_must(self):
        given = ['mutint_common.compression.CompressPagesMiddleware', 'a', 'b']
        plain = hosted.add_middleware(given, hosted=False)
        self.assertEqual(['mutint_common.compression.CompressPagesMiddleware',
                          'django.middleware.security.SecurityMiddleware', 'a', 'b',
                          'django.middleware.clickjacking.XFrameOptionsMiddleware'], plain)
        served = hosted.add_middleware(plain, hosted=True)
        self.assertEqual('whitenoise.middleware.WhiteNoiseMiddleware', served[2])
        self.assertEqual(len(plain) + 1, len(served))

    def test_the_module_imports_no_django_at_the_top(self):
        """It is imported by settings and by the entry point before Django is configured."""
        for module in (hosted, __import__('mutint_common.backup', fromlist=['x'])):
            with open(module.__file__) as handle:
                tree = ast.parse(handle.read())
            top = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
            names = [alias.name for node in top if isinstance(node, ast.Import)
                     for alias in node.names]
            names += [node.module or '' for node in top if isinstance(node, ast.ImportFrom)]
            self.assertFalse([name for name in names if name.startswith(('django', 'mutint'))],
                             module.__name__)


class ClientAddressTestCase(SimpleTestCase):

    def _request(self, forwarded=None, peer='127.0.0.1'):
        extra = {'REMOTE_ADDR': peer}
        if forwarded:
            extra['HTTP_X_FORWARDED_FOR'] = forwarded
        return RequestFactory().get('/', **extra)

    def test_with_no_proxy_the_header_is_ignored(self):
        with override_settings(MUTINT_TRUSTED_PROXIES=0):
            self.assertEqual('127.0.0.1',
                             hosted.client_address(self._request('203.0.113.9')))

    def test_one_proxy_reads_the_last_entry(self):
        with override_settings(MUTINT_TRUSTED_PROXIES=1):
            self.assertEqual('203.0.113.9', hosted.client_address(
                self._request('10.9.9.9, 203.0.113.9')))

    def test_two_proxies_read_the_one_before_it(self):
        with override_settings(MUTINT_TRUSTED_PROXIES=2):
            self.assertEqual('203.0.113.9', hosted.client_address(
                self._request('6.6.6.6, 203.0.113.9, 172.16.0.1')))

    def test_a_header_too_short_is_not_believed(self):
        with override_settings(MUTINT_TRUSTED_PROXIES=2):
            self.assertEqual('198.51.100.7', hosted.client_address(
                self._request('203.0.113.9', peer='198.51.100.7')))

    def test_a_forwarded_request_is_not_local(self):
        self.assertTrue(hosted.is_local_request(self._request()))
        self.assertFalse(hosted.is_local_request(self._request('203.0.113.9')))
        self.assertFalse(hosted.is_local_request(self._request(peer='198.51.100.7')))


@override_settings(MUTINT_AUTO_LOGIN=True)
class AutoLoginTestCase(TestCase):
    """The lone admin must never be handed to a visitor who came through a proxy."""

    def setUp(self):
        User.objects.create_superuser('admin', 'a@e.com', 'correct horse battery')
        self.middleware = AutoLoginMiddleware(lambda request: HttpResponse('ok'))

    def _signed_in(self, **extra):
        request = RequestFactory().get('/about/', **extra)
        request.user = AnonymousUser()
        from django.contrib.sessions.backends.db import SessionStore
        request.session = SessionStore()
        hosted._warned_exposed = True          # this test is not about the warning
        self.middleware(request)
        return request.user.is_authenticated

    def test_a_direct_loopback_page_load_still_is(self):
        self.assertTrue(self._signed_in())

    def test_one_a_proxy_forwarded_is_not(self):
        self.assertFalse(self._signed_in(HTTP_X_FORWARDED_FOR='203.0.113.9'))
        self.assertFalse(self._signed_in(HTTP_X_REAL_IP='203.0.113.9'))

    @override_settings(MUTINT_HOSTED=True)
    def test_hosted_turns_it_off_whatever_the_setting_says(self):
        self.assertFalse(self._signed_in())


class SessionRowTestCase(TestCase):
    """A visitor who has chosen nothing costs no row: a crawler reading every page of a
    public site must not grow `django_session` by one each."""

    def test_reading_pages_writes_no_session(self):
        from django.contrib.sessions.models import Session
        for url in ("/about", "/project/", "/experiment/", "/search/"):
            response = self.client.get(url, follow=True)
            self.assertEqual(200, response.status_code, url)
        self.assertEqual(0, Session.objects.count())
        self.assertNotIn("sessionid", self.client.cookies)


class RefusalTestCase(SimpleTestCase):

    def _settings(self, **changes):
        base = dict(MUTINT_HOSTED=True, DEBUG=False, SECRET_KEY='x' * 60,
                    ALLOWED_HOSTS=['aledb.org', 'localhost'])
        base.update(changes)
        return SimpleNamespace(**base)

    def test_a_sound_configuration_has_none(self):
        self.assertEqual([], hosted.problems(self._settings()))

    def test_unhosted_is_never_refused(self):
        self.assertEqual([], hosted.problems(self._settings(
            MUTINT_HOSTED=False, DEBUG=True, SECRET_KEY=hosted.INSECURE_SECRET_KEY,
            ALLOWED_HOSTS=['localhost'])))

    def test_debug_the_shared_key_and_no_name_each_are(self):
        ids = lambda **changes: [i for i, _ in hosted.problems(self._settings(**changes))]
        self.assertEqual(['mutint_common.E010'], ids(DEBUG=True))
        self.assertEqual(['mutint_common.E011'], ids(SECRET_KEY=hosted.INSECURE_SECRET_KEY))
        self.assertEqual(['mutint_common.E012'], ids(ALLOWED_HOSTS=['localhost', '127.0.0.1']))
        self.assertEqual(['mutint_common.E012'], ids(ALLOWED_HOSTS=['*']))

    @override_settings(MUTINT_HOSTED=True, DEBUG=True)
    def test_the_system_check_reports_them(self):
        self.assertIn('mutint_common.E010', [error.id for error in hosted.check_hosted()])


class ServeTestCase(SimpleTestCase):

    def test_a_restart_is_asked_of_the_process_serve_named(self):
        with self.settings():
            old = os.environ.get(restart.SERVER_PID_ENV)
            os.environ[restart.SERVER_PID_ENV] = '4242'
            try:
                self.assertEqual(4242, restart.server_pid())
            finally:
                if old is None:
                    del os.environ[restart.SERVER_PID_ENV]
                else:
                    os.environ[restart.SERVER_PID_ENV] = old

    def test_the_server_is_this_environments_gunicorn_on_loopback(self):
        from mutint_common.management.commands import serve
        argv = serve.gunicorn_argv('127.0.0.1', 8000, 3, '/srv/aledb')
        self.assertEqual(['-m', 'gunicorn', 'config.wsgi:application'], argv[1:4])
        self.assertEqual('127.0.0.1:8000', argv[argv.index('--bind') + 1])
        self.assertEqual('/srv/aledb', argv[argv.index('--pythonpath') + 1])
        self.assertIn('--no-control-socket', argv)
        self.assertIn('--timeout', argv)

    def test_the_production_settings_module_is_one_that_exists(self):
        import importlib
        importlib.import_module(cli.production_settings_module())


class HostedLoggingTestCase(SimpleTestCase):
    """A served site has debug off, and the console handler speaks only with it on."""

    def _handlers(self, hosted_on):
        import os
        from unittest import mock
        from mutint_common.base_settings import get_base_settings
        env = {"MUTINT_HOSTED": "1", "MUTINT_HOSTS": "site.example.org"} if hosted_on else {}
        with mock.patch.dict(os.environ, env):
            if not hosted_on:
                os.environ.pop("MUTINT_HOSTED", None)
            logging_config = get_base_settings(settings.BASE_DIR)["LOGGING"]
        return logging_config["handlers"], logging_config["loggers"]

    def test_hosted_warnings_reach_stderr_whatever_debug_says(self):
        handlers, loggers = self._handlers(True)
        self.assertEqual("WARNING", handlers["hosted"]["level"])
        self.assertNotIn("filters", handlers["hosted"])
        self.assertIn("hosted", loggers[""]["handlers"])
        self.assertIn("hosted", loggers["django"]["handlers"])

    def test_unhosted_nothing_is_added(self):
        handlers, _ = self._handlers(False)
        self.assertNotIn("hosted", handlers)
