import os
import tempfile
from contextlib import contextmanager

import mutint_experiment.models
from mutint_import import breseq_folder
import mutint_sample.models
import mutint_sample.views.common
import logging
from mutint_experiment.models import Experiment, Project
from django.contrib.auth.models import User
from datetime import datetime
from mutint_experiment.permissions import set_primary_owner

BRESEQ_OUTPUT_REPORT_DIR = "output/"
BRESEQ_LOG_FILE = "log.txt"
METADATA_RELATIVE_PATH = 'metadata/'
REF_RELATIVE_PATH = 'ref/'

logger = logging.getLogger(__name__)


def remove_time_point(population_pk, time_point):
    """Delete every sample at one time point of one population.

    Executed from Django ipython shell.

    It took a `TimePoint` primary key and deleted the row, taking its samples by cascade.
    There is no row now, so the coordinate is the argument and the samples are deleted
    directly -- which is what the operation always meant.
    """
    from mutint_common.rebuild_registry import request_rebuild

    population = mutint_experiment.models.Population.objects.get(pk=population_pk)
    experiment_id = population.experiment_id
    mutint_sample.models.Sample.objects.filter(
        population=population, time_point=time_point).delete()
    _delete_all_orphaned_mutations()
    # After the delete, not before: marking data stale that is about to change again would be
    # cleared by any rebuild that ran in between. Marked rather than rebuilt, because this is
    # a shell operation and the next reader of any of it will rebuild what it needs.
    request_rebuild(experiment_id, reason='time point removed')


def delete_experiments(experiment_ids):
    """Hard-delete experiments and everything below them.

    Executed from Django ipython shell, and by `./mutint delete` and `purge_deleted`.
    """
    from mutint_common.rebuild_registry import SITE_SCOPE, run_rebuilds

    for exp_id in experiment_ids:
        experiment_to_delete = mutint_experiment.models.Experiment.objects.get(pk=exp_id)
        print("Deleting Experiment #" + str(exp_id) + ":", experiment_to_delete.name)
        message = "Experiment %s was deleted" % experiment_to_delete.name
        experiment_to_delete.delete()
        # The `StaticData` sweep that stood here is gone with the table. It was needed because
        # that row had no FK to the experiment -- only the convention that its pk *was* the
        # experiment's -- so a cascade could not reach it, and `get()` raised on an experiment
        # that had never been post-processed, leaving the delete half-finished. Nothing
        # derived from this experiment outlives it now, because nothing derived is stored.
        print(message)
    _delete_all_orphaned_mutations()
    print("deleted orphaned mutations")
    # Through the registry rather than calling `rebuild_dashboard_data()` directly, which is
    # what stood here. Both produce the right numbers; only this one *clears the flag*. The
    # direct call left `stale_since` set and `rebuilt_at` unwritten, so the next reader of
    # /dashboard recomputed the same answer over again -- the mechanism bypassed rather than
    # used.
    #
    # `scope=SITE_SCOPE` rather than naming the two dashboard rebuilders: the installation-wide
    # totals are exactly the site-scoped ones, and a list of names here would be a second copy
    # of something `mutint_dashboard` already declares. `force=True` because this deletion is
    # the change -- there is no earlier `request_rebuild` for it to answer, and running eagerly
    # is right for a command the operator is already waiting on.
    run_rebuilds(scope=SITE_SCOPE, force=True)
    # The rows are gone and the files are not: nothing here touches the store, so every
    # sample directory these experiments had is now owned by nobody. That is the dashboard's
    # unattributed line, marked rather than walked -- this is a shell command, and the
    # dashboard recounts on its next view. (`purge_deleted` removes the files afterwards and
    # marks it again.)
    from mutint_common.rebuild_registry import request_rebuild
    from mutint_common.storage_registry import UNATTRIBUTED_REBUILD
    request_rebuild(only=[UNATTRIBUTED_REBUILD], reason='experiments hard-deleted')


def _delete_all_orphaned_mutations():
    """Find the orphaned muations that don't have associated mutation calls.
    Retrieving mutation calls for each mutation to check if it is orphan is very expensive
    """
    orphans = mutint_sample.models.Mutation.objects.raw(
        'select * from mutint_sample_mutation m where not exists (select * from mutint_sample_mutationcall ob where ob.mutation_id = m.id)')
    for mutation in orphans:
        mutation.delete()


def delete_sample(experiment_pk, population_name, time_point, sample_name):
    """Delete the sample at a coordinate.

    Executed from Django ipython shell. `sample_name` is the whole label (`1-2`).

    The shell's spelling of `mutint_experiment.samples.delete_samples`, which the sample
    pages call too, so the two cannot disagree about what a deleted sample takes with it --
    its mutations, its population if emptied, its files in the store, and the derived data.
    Like every management path it ignores the experiment lock.
    """
    from mutint_experiment.samples import delete_samples

    experiment = Experiment.objects.get(pk=experiment_pk)
    samples = mutint_sample.models.Sample.objects.filter(
        name=sample_name, population__experiment_id=experiment_pk,
        population__name=population_name, time_point=time_point)
    for label in delete_samples(experiment, samples):
        print("Successfully removed: ", label)


def _print_metadata_report(report):
    """What a drop's `metadata.csv` did, after the per-file lines."""
    if not report:
        return
    print("  %s: %d row(s); placed %d input(s)"
          % (report["file"], report["rows"], len(report["applied"])))
    for line in report.get("unmatched_rows") or []:
        print("    row naming nothing in the drop: %s" % line)
    for name in report.get("unnamed_inputs") or []:
        print("    not named by the file (placed by its own name): %s" % name)
    for warning in report.get("warnings") or []:
        print("    warning: %s" % warning)


def require_paths(paths):
    """Raise ValueError naming every path that is not there."""
    missing = [path for path in paths if not os.path.exists(path)]
    if missing:
        raise ValueError("no such file or folder: %s" % ", ".join(missing))


@contextmanager
def _drops(paths):
    """Yield `[(label, folder)]`: what each `run_import` is given, which is always a folder.

    A folder is a drop of its own. **The files named directly are one drop together**, at the
    place of the first of them, because they may need each other: a FASTA and the GFF3 that
    annotates it are one reference, and a `metadata.csv` is about the files beside it. They
    are links in a temporary folder, laid out as they sit under the folder they share, so two
    files of one name stay two.
    """
    files = list(dict.fromkeys(
        os.path.abspath(path) for path in paths if not os.path.isdir(path)))
    with tempfile.TemporaryDirectory(prefix="mutint-import-") as gathered:
        if files:
            shared = os.path.commonpath([os.path.dirname(path) for path in files])
            for path in files:
                link = os.path.join(gathered, os.path.relpath(path, shared))
                os.makedirs(os.path.dirname(link), exist_ok=True)
                os.symlink(path, link)
        drops = []
        for path in paths:
            if os.path.isdir(path):
                drops.append((path, path))
            elif files:
                drops.append((files[0] if len(files) == 1 else "%d files" % len(files),
                              gathered))
                files = []
        yield drops


def import_paths(paths, experiment, user, options=None):
    """Import each path into `experiment`, exactly the way a web drop is imported.

    Named for what it does rather than for how the bytes arrived: nothing is uploaded from a
    shell. The registry is `import_registry`, the handlers are import handlers and the page
    is `/import/`; `upload` was the one word in that chain saying something else.

    One `run_import` per folder, and one for all the files named directly (`_drops`), with
    **no import type named**, so auto-detect routes every
    file the way the Import data page does. That is the whole of the unification, and it is worth
    saying what the CLI gains by it: it used to call `breseq_folder.import_breseq_folders`
    directly, which is one handler of four, so a `.gd` sitting loose beside the folders was
    imported only by the flag that told `import_breseq_folders` to report it, a reference
    genome dropped in was ignored, and an import type registered by a *plugin* was
    unreachable from the shell entirely. All of that now works here because none of it is
    known here.

    What went with the old path is the metadata directory. `<exp>/metadata/*.csv` carried
    the project name, the experiment name and the person, and `find_experiment_paths` would
    only walk a directory that had one -- so identity came out of a file format nothing else
    in the suite read. It is options now, which is what the web has always done: the Add
    page is scoped to an experiment by primary key before a byte is uploaded.

    `options` are `run_import`'s: whose results these are and what becomes of hand edits. A
    shell is not asked, so what a page would ask about is printed before the import runs.

    A path that does not exist is a ValueError before anything is imported, and a drop with
    nothing in it says so: neither may look like an import that worked.
    """
    from mutint_common.import_registry import run_import

    require_paths(paths)
    summaries = []
    with _drops(paths) as drops:
        for label, folder in drops:
            print("Importing", label, "into", experiment.name)
            summary = run_import(experiment, folder, user, options=dict(
                options or {}, notify=lambda sentence: print("  warning: " + sentence)))
            for result in summary["files"]:
                if result["error"]:
                    print("  %s: %s" % (result["file"], result["error"]))
                else:
                    count = result.get("mutations")
                    print("  %s: %s" % (result["file"],
                                        "reference" if count is None
                                        else "%d mutations" % count))
                for warning in result.get("warnings") or []:
                    print("    warning: %s" % warning)
            if not summary["files"]:
                print("  nothing to import in %s" % label)
            print("  %d mutations from %d file(s)"
                  % (summary["total_mutations"], len(summary["files"])))
            _print_metadata_report(summary.get("metadata"))
            summaries.append(summary)
    return summaries


def resolve_experiment(*, experiment_id=None, project_name=None, experiment_name=None,
                       owner=None, is_public=False):
    """The experiment an upload targets, and the user who owns it.

    Two ways in, and they are the two the product already had:

    - `experiment_id` is the web's form. `/import/?experiment_id=<pk>` is scoped by
      primary key precisely so two experiments may share a name and two people may add to
      one, and a shell upload should not be weaker than that.
    - `project_name` + `experiment_name` get-or-create, which is what the metadata file used
      to supply. It reaches one experiment per name per project, so `--experiment-id` is
      still the way to add to the second of two that share a name.

    `owner` is a username or a real name, resolved the way the CLI has always resolved one.
    It is required when creating, because a new project needs an owner; with `experiment_id`
    it defaults to the project's owner, so the common case needs no flag. **It names a real
    `User`** -- it is not the free-text attribution `Experiment.person` used to hold, which
    is gone.
    """
    from mutint_import.gd_import import _prepare_experiment

    if experiment_id is not None:
        experiment = Experiment.objects.get(pk=experiment_id)
        user = find_user(owner) if owner else experiment.project.user
        return experiment, user

    if not (project_name and experiment_name):
        raise ValueError(
            "give --experiment-id, or both --project and --experiment")
    if not owner:
        raise ValueError("--owner is required when naming a project and experiment")

    user = find_user(owner)
    context = _prepare_experiment(project_name, experiment_name, owner, is_public)
    return context["experiment"], user


def find_experiment(experiment_id=None, project_name=None, experiment_name=None):
    """An existing experiment, by id or by its project's and its own name.

    The shell's lookup for commands that work on an experiment that is already there --
    `reannotate`, `rename_contigs` -- where `resolve_experiment` would create one. An id
    wins. Names reach a live experiment exactly; two experiments sharing a name in one
    project is the one case names cannot settle, and the error says to use the id.
    """
    if experiment_id is not None:
        try:
            return Experiment.objects.get(pk=experiment_id)
        except Experiment.DoesNotExist:
            raise ValueError("No experiment with id %s." % experiment_id)
    if not (project_name and experiment_name):
        raise ValueError("Name the experiment by id, or with --project and --experiment.")
    matches = list(mutint_experiment.models.live(Experiment.objects.filter(
        project__name=project_name, name=experiment_name)))
    if not matches:
        raise ValueError("No experiment %r in project %r." % (experiment_name, project_name))
    if len(matches) > 1:
        raise ValueError("%d experiments in project %r are called %r; name one by id."
                         % (len(matches), project_name, experiment_name))
    return matches[0]


def find_user(user):
    potential_user_list = []
    while len(potential_user_list) == 0:
        try:
            return User.objects.get(username=user)
        except User.DoesNotExist:
            name_parts = user.split(' ')

            potential_user_list = User.objects.filter(first_name__iexact=name_parts[0]).filter(last_name__iexact=name_parts[len(name_parts)-1])
            if len(potential_user_list) == 1:
                return potential_user_list[0]
            potential_user_list = []

            print("User", user, "can't be found. Querying name parts individually.")

            for each in name_parts:
                potential_user_list=potential_user_list+list(User.objects.filter(first_name__icontains=each))
                potential_user_list=potential_user_list+list(User.objects.filter(last_name__icontains=each))
            # Deduplicated *and ordered*. This was `list(set(...))`, and a set of model
            # instances iterates in hash order -- which for a Django model is its primary
            # key's -- so the numbered menu below came out in an order nobody chose and that
            # moved as soon as the primary keys did. This prompt decides which person an
            # experiment is attributed to; "type 0" meaning somebody different between two
            # runs is the last thing it should do. Ordered by primary key, so the menu reads
            # oldest account first -- an arbitrary rule, but a fixed one, which is the whole
            # requirement.
            potential_user_list = sorted(set(potential_user_list), key=lambda found: found.pk)
            if len(potential_user_list) == 1:
                return potential_user_list[0]
            if len(potential_user_list) == 0:
                user = input("No matches found for " + user + ". Please enter another name:")

    print("Multiple matches found for", user)
    while True:
        nb = input(
            "Please select one of the following users:\n" + str(dict(enumerate(potential_user_list))).replace(",",
                                                                                                               "\n").replace("{"," ").replace("}","\n"))
        try:
            selected = potential_user_list[int(nb)]
            print("you've selected:", selected)
            nb = input("is that correct? Yn\n")
            if nb == "Y" or nb == "y" or nb == "\n":
                return selected
            continue
        except (IndexError, ValueError) as e:
            print(e.__class__.__name__ + ": please select a value between 0 and", len(potential_user_list))
            continue


def try_creating_project(project, owner_name, is_pub=False):
    print("Creating", project, "project with owner", owner_name, "public:", is_pub)
    owner = find_user(owner_name)
    new_project = Project.objects.create(name=project, user=owner, date=datetime.now(),
                           status="In progress", is_public=is_pub)
    set_primary_owner(new_project, owner)
    return new_project

