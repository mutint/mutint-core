from django.apps import AppConfig


class ImportConfig(AppConfig):
    name = "mutint_import"

    def ready(self):
        from mutint_common.import_tab_registry import register_import_tab
        from mutint_common.nav_registry import EXPERIMENT_SECTION, register_nav_item
        from mutint_import.handlers import register_core_import_handlers
        register_core_import_handlers()

        # `requires_edit`: the page refuses a reader with no write role, so an entry
        # leading them to it would be a dead end -- which is the objection this
        # codebase raises against every nav entry that 403s.
        register_nav_item('Import', url='/import/', section=EXPERIMENT_SECTION,
                          requires_edit=True)
        # The Reference page is mutint_sample's view, registered here so it follows Import:
        # the two are how an experiment is set up, and the section runs set-up first, then
        # Samples and Mutations, which are what it holds. A literal URL, as every core
        # entry's is, so nothing here imports mutint_sample. The page is the only one that
        # says what genome the experiment is called against and the only place an NCBI
        # accession is recorded, which is why it has an entry rather than a link that
        # appears once an accession has been.
        register_nav_item('Reference', url='/mutations/reference',
                          section=EXPERIMENT_SECTION)

        # The tabs core ships, in the order the page shows them. Core is a caller of the tab
        # registry like any plugin; a plugin's tab lands after these, and may be a page of its
        # own (mutint-breseq's Run breseq). The labels are the page's words, not the
        # handlers' -- a handler's label names formats, a tab names a kind of import.
        #
        # **Two tabs for one question at two moments, and only ever one of them showing.**
        # This was a single Reference Sequence tab naming both handlers, which is what kept a
        # Replace Annotation tab from sitting beside a Reference Sequence tab that said
        # "already has one" -- the two are never offered together, so a tab per moment says
        # the same thing without that risk, and lets each be named and placed for its moment.
        #
        # Establishing a reference is the first thing an experiment needs, so that tab leads:
        # `first=True`, because a plugin's tab may join the head of the strip (mutint-refsniff's
        # Identify Reference from Reads, right after it) and INSTALLED_APPS order alone would
        # put every plugin's tab after every one of core's.
        register_import_tab("reference", "Reference Sequence", import_type="reference",
                            first=True)
        register_import_tab("genomediff", "Genome Diff", import_type="genomediff")
        register_import_tab("vcf", "Variant Call Format", import_type="vcf")
        # "Results Folder" rather than "breseq output": the tab is for what a pipeline left
        # behind, and breseq's is the one kind it reads today.
        register_import_tab("breseq_folder", "Results Folder", import_type="breseq_folder")
        # An exported experiment brings its own reference, so the tab is on the strip
        # whether or not this experiment has one yet -- like Results Folder.
        register_import_tab("mutint_archive", "MutInt Archive", import_type="mutint_archive")
        # Last, after the plugins' tabs: correcting the annotation of an experiment that is
        # already set up is not a way of getting data into one, and it is the tab somebody
        # wants least often. `reference` above is the same question at the other moment and
        # they are never offered together.
        register_import_tab("update_annotation", "Update Annotation",
                            import_type="replace_annotation", last=True)

        # The kept archives of released versions: counted, and never offered for clearing,
        # since keeping them is the whole of what a version is.
        from mutint_common.storage_registry import register_storage_kind
        from mutint_import import releases
        register_storage_kind(
            self, key='released_versions', label='Released versions',
            measure=releases.kept_bytes,
            description="Each released version of the experiment, as it was published.")

        # A coverage job's log page links to the sample it built coverage for.
        from mutint_common.job_link_registry import register_job_links
        from mutint_import import tasks
        from mutint_import.job_links import coverage_job_links
        register_job_links(self, tasks.build_coverage, coverage_job_links)

    # The nav entry is EXPERIMENT_SECTION and could not have been anywhere else. It used to
    # have none at all, on the reasoning that "a sidebar link could only ever land on
    # /import/ with no experiment to import into" -- true of MAIN_SECTION, which is the only
    # section that existed for it at the time. An experiment-section entry renders only when
    # one is selected and carries `?experiment_id=`, which is exactly the objection answered.
