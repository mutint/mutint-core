from django.apps import AppConfig


class ExperimentConfig(AppConfig):
    name = "mutint_experiment"

    def ready(self):
        from mutint_common.nav_registry import (
            EXPERIMENT_SECTION, MAIN_SECTION, register_nav_item,
        )
        register_nav_item('Projects', url='/project/', section=MAIN_SECTION)
        # `key='experiments'` is what lets base.html put the selection -- the selected
        # project, its experiment and that experiment's pages -- directly under this entry.
        # See mutint_common/nav_registry.py.
        register_nav_item('Experiments', url='/experiment/', section=MAIN_SECTION,
                          key='experiments')
        # First in the experiment section, ahead of mutint_sample's Mutations, because this
        # app is ahead of that one in INSTALLED_APPS. Not `requires_edit`: the page opens as
        # a read-only table for any reader and gates its Edit button itself. The url
        # redirects to `/experiment/<pk>/samples/`, since every entry in this section is its
        # url with `?experiment_id=` appended.
        register_nav_item('Samples', url='/experiment/samples/', section=EXPERIMENT_SECTION)
        # Groups is deliberately not registered. It is a per-user thing -- the groups you own
        # or belong to -- so it lives in base.html's account block beside Jobs and Change
        # Password, where `{% if user.is_authenticated %}` already governs it. Registered here
        # it would render for anonymous visitors and lead to a 403, which is the dead end
        # nav_registry has no way to express around.

        # Deleting the designated ancestor un-subtracts its mutations everywhere. A signal
        # rather than a call in each delete path, because there are several --
        # `remove_time_point`, `delete_sample`, the experiment purge -- and the one added
        # next is exactly the one that would forget. See
        # `mutint_experiment.ancestor.note_sample_deleted`.
        from django.db.models.signals import post_delete, pre_delete
        from mutint_experiment.ancestor import note_sample_deleted
        pre_delete.connect(note_sample_deleted, sender="mutint_sample.Sample",
                           dispatch_uid="mutint_experiment.ancestor")

        # A deleted object's accession number stays taken. A signal, for the same reason.
        from django.core.checks import register
        from mutint_experiment import accessions
        for sender in ("mutint_experiment.Project", "mutint_experiment.Experiment",
                       "mutint_sample.Sample"):
            post_delete.connect(accessions.retire, sender=sender,
                                dispatch_uid="mutint_experiment.accessions." + sender)
            pre_delete.connect(accessions.note_withdrawal, sender=sender,
                               dispatch_uid="mutint_experiment.withdrawal." + sender)
        register(accessions.check_setting)
