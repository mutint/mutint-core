import os
import sys


def production_settings_module():
    """`config.settings` where the project has one -- an assembled project does -- and
    `config.defaults` standalone, which is the same thing under mutint-core's own name.
    Either is `settings_local` without its `DEBUG = True`."""
    import importlib.util
    try:
        found = importlib.util.find_spec('config.settings')
    except (ImportError, ValueError):
        found = None
    return 'config.settings' if found else 'config.defaults'


def manage():
    """Entry point — equivalent to manage.py with settings_local pre-set."""
    # A server's own settings, from data/site.env, before anything reads the environment.
    from mutint_common import hosted
    hosted.load_site_env()

    # `serve` is hosted mode: debug off, the production settings module, and a secret key
    # of this installation's own. Decided here because settings read all three on import.
    if sys.argv[1:2] == ['serve']:
        os.environ['MUTINT_HOSTED'] = '1'
        if not os.environ.get('DJANGO_SECRET_KEY'):
            hosted.ensure_secret_key(hosted.project_root())
    if os.environ.get('MUTINT_HOSTED', '').strip().lower() in ('1', 'true', 'yes', 'on'):
        os.environ.setdefault('DJANGO_SETTINGS_MODULE', production_settings_module())
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings_local')

    # Django's ManagementUtility answers `version` itself, with Django's version,
    # before it ever looks at an app's commands -- the name is reserved and cannot
    # be overridden the usual way. `./mutint version` should report mutint-core, so
    # dispatch that one command directly. It is still listed under mutint_common in
    # `./mutint help`, and still reachable as a normal command elsewhere.
    if sys.argv[1:2] == ['version']:
        import django
        django.setup()
        from mutint_common.management.commands.version import Command
        # run_from_argv exits itself on CommandError, and returns on success --
        # same contract as execute_from_command_line below.
        Command().run_from_argv(sys.argv[:1] + ['version'] + sys.argv[2:])
        return

    from django.core.management import execute_from_command_line
    execute_from_command_line(sys.argv)
