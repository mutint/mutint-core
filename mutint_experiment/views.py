from django.shortcuts import get_object_or_404, render
from mutint_experiment.models import live
from django.shortcuts import redirect
from . import accessions, categories
from .version_views import versions_box
from .models import Project, Experiment, StudyCategory
from .utils import get_user_projects, get_all_user_exps
from .permissions import (
    accessible_projects, can_admin_project, can_edit_experiment, can_edit_project,
    can_lock_experiment, can_view_project, experiment_lock_refusal,
)
from .roles import ROLE_ADMIN, ROLE_WRITE
from mutint_common.logger import user_extra
from mutint_common.util import get_user_context
from mutint_common.storage_registry import bytes_by_experiment
from mutint_experiment.storage_views import (
    experiment_storage_context, project_storage_context,
)
import logging

logger = logging.getLogger(__name__)


def projects(request):
    project_list = get_user_projects(request.user)
    template_name = "project/list.html"
    from mutint_bibliome.models import Publication
    project_dic = {}
    # Sizes are for a project's admins and owners. One query for every such project's
    # stored-data sizes, summed per project below; the rest carry None and an empty cell.
    administered = _administered_project_ids(request.user)
    sizes = bytes_by_experiment(
        live(Experiment.objects.filter(project__in=administered)).values_list("id", flat=True))
    for project in project_list:
        project_experiments = live(project.experiment_set.all())
        # One entry per paper, however many of the project's experiments cite it.
        seen, publications = set(), []
        for pub in Publication.objects.filter(experiment__in=project_experiments).order_by("id"):
            if pub.url not in seen:
                seen.add(pub.url)
                publications.append(pub)
        project_dic[project] = publications
        project.storage_bytes = sum(
            sizes.get(experiment_id, 0)
            for experiment_id in project_experiments.values_list("id", flat=True)
        ) if project.id in administered else None

    by_project = categories.by_project(live(Experiment.objects.filter(project__in=project_list)))
    for project in project_dic:
        project.shown_categories = by_project.get(project.id, [])
    return render(request, template_name, {
        'project_dic': project_dic.items(),
        'show_categories': bool(by_project),
        'show_storage': any(project.id in administered for project in project_dic),
    })


def _editable_projects(user):
    """Projects the user may create an experiment under.

    Viewable is not enough: `experiment_create` gates on `can_edit_project`, so offering a
    project here that the POST would 403 on is just a slower error. One query -- this was a
    Python filter over every readable project, which meant a permission check per row.
    """
    return accessible_projects(user, ROLE_WRITE)


def _administered_project_ids(user):
    """Ids of the projects whose stored-data sizes `user` may see: admin or owner."""
    return set(accessible_projects(user, ROLE_ADMIN).values_list("id", flat=True))


def _attach_storage_bytes(experiments, user):
    """`experiment.storage_bytes` on each instance, from one query over the stored sizes.

    Sizes are for a project's admins and owners, so an experiment in a project `user` does
    not administer carries None and its cell is empty. Returns the experiments and whether
    any of them carries a size, which is whether the column is drawn at all.

    The templates iterate model instances, so the number rides on the instance rather than
    in a parallel dict. Stored rows only: a list page does not measure, and an experiment
    nobody has measured yet reads as 0 here, which the Overview corrects on its first view.
    """
    experiments = list(experiments)
    administered = _administered_project_ids(user)
    shown = [e for e in experiments if e.project_id in administered]
    sizes = bytes_by_experiment(experiment.id for experiment in shown)
    for experiment in experiments:
        experiment.storage_bytes = (sizes.get(experiment.id, 0)
                                    if experiment.project_id in administered else None)
    return experiments, bool(shown)


def experiments(request):
    experiment_list = get_all_user_exps(request.user)
    used = categories.counts(experiment_list)
    category = None
    if request.GET.get("category"):
        category = categories.find(request.GET["category"])
        if category is None:
            raise Http404("No such study category.")
        experiment_list = experiment_list.filter(categories=category)
    experiment_list, show_storage = _attach_storage_bytes(
        experiment_list.select_related("project")
        .prefetch_related("categories", "publication_set"), request.user)
    template_name = "experiment/list.html"
    return render(request, template_name, {
        'experiments': experiment_list,
        'category': category,
        'used_categories': used,
        'show_categories': bool(used),
        'show_storage': show_storage,
        'all_categories': StudyCategory.objects.all(),
        'editable_projects': _editable_projects(request.user),
    })


def project_detail(request, pk):
    project = get_object_or_404(Project, pk=pk)
    if can_view_project(request.user, project):
        experiments = live(project.experiment_set.all())
        listed, _ = _attach_storage_bytes(
            experiments.annotate(sample_count=Count("population__sample"))
            .prefetch_related("categories"), request.user)
        context = {
            "project": project,
            # Every sample, the ancestor included: the count the Samples page lists.
            "experiments": listed,
            # Drawn for an admin even over no experiments, as the other columns are.
            "show_storage": can_admin_project(request.user, project),
            "show_categories": experiments.filter(categories__isnull=False).exists(),
            "all_categories": StudyCategory.objects.all(),
            "can_edit": can_edit_project(request.user, project),
            "can_admin": can_admin_project(request.user, project),
            "versions": versions_box(project, request.user),
            # The Publication column is drawn only when some experiment has one: a column
            # that is empty on every row is a column to read past.
            "show_publications": experiments.filter(publication__isnull=False).exists(),
        }
        # After the permission check, so the 403 below never names the project. This is what
        # puts the project's bolded row in the sidebar with no experiment selected.
        context.update(project.project_context())
        return render(request, "project/detail.html", context)
    # `status=403`, as every other refusal on this page does. Without it a refused project
    # rendered the 403 body under an HTTP 200, so anything reading the status -- a test, a
    # link checker, a client -- was told the request had succeeded.
    return render(request, "403.html", get_user_context(request.user), status=403)


def experiment_detail(request, pk):
    # experiment = get_object_or_404(Experiment, pk=pk)
    # context = {
    #     "experiment_id": experiment.id,
    #     "experiment_name": experiment.name,
    # }
    url = "/stats?experiment_id="+pk
    return redirect(url)





# --- create / delete ---------------------------------------------------------------------
#
# Creation used to happen only as a side effect of uploading, and deletion only from the CLI
# or /admin/. These give both a home under the objects they act on.
#
# Deletion is soft: the row is flagged with a timestamp and the acting user, and
# `purge_deleted` removes it for real once the retention window passes.

from django.db import transaction
from django.db.models import Count
from django.http import Http404, JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .permissions import can_delete_experiment, can_delete_project, set_primary_owner



def project_new(request):
    """The create-a-project form, on a page of its own.

    Pages rather than dialogs: a create form wants a heading, room to explain its
    fields and a URL you can link someone to, and none of that survives in a modal
    over a table. The POST still goes to project_create, which is where the
    permission check lives.
    """
    if not request.user.is_authenticated:
        return render(request, "403.html", get_user_context(request.user), status=403)
    return render(request, "project/new.html", get_user_context(request.user))


def experiment_new(request):
    """The create-an-experiment form. `?project=<pk>` fixes the project.

    `?reference=<pk>` preselects the experiment whose reference genome the new one should
    start from -- what **Create new experiment with this reference** on the Reference page
    links to. It is resolved here rather than left to the client so a hand-typed id cannot
    reach past what the picker offers, and it is checked with `can_view_project`, not
    `can_edit_project`: reading a reference is all this does, and that page already lets any
    reader download the whole genome.
    """
    if not request.user.is_authenticated:
        return render(request, "403.html", get_user_context(request.user), status=403)

    context = get_user_context(request.user)
    editable = _editable_projects(request.user)

    project = None
    requested = request.GET.get("project")
    if requested:
        project = get_object_or_404(Project, pk=requested)
        if not can_edit_project(request.user, project):
            return render(request, "403.html", context, status=403)

    if project is None and not editable:
        # Nothing to create under. The project page is where that starts, and it
        # offers the button once you get there.
        return redirect("/project/new/")

    source = None
    requested_source = request.GET.get("reference")
    if requested_source:
        source = get_object_or_404(Experiment, pk=requested_source)
        if not can_view_project(request.user, source.project):
            return render(request, "403.html", context, status=403)
        if not _has_stored_reference(source):
            raise Http404("that experiment has no reference genome to start from")

    context.update({
        "project": project,
        "editable_projects": editable,
        "reference_sources": _reference_sources(request.user),
        "reference_from": source.id if source else None,
        "reference_from_project": source.project_id if source else None,
    })
    context["all_categories"] = StudyCategory.objects.all()
    return render(request, "experiment/new.html", context)


def _reference_sources(user):
    """Experiments the new-experiment picker may copy a reference from, by project.

    Every experiment the reader can *see* that has a reference -- read access is the right
    bar, since `/mutations/reference` already offers any reader the whole genome as a
    download, so reusing one grants nothing new. Write access is still required on the
    project being created *under*, which `experiment_create` checks.
    """
    from mutint_import import reference_store

    return reference_store.reference_sources(get_all_user_exps(user))


def _has_stored_reference(experiment):
    from mutint_import import reference_store

    return reference_store.has_reference(experiment)


@require_POST
def project_create(request):
    """Create a project, optionally with its first experiment in the same step."""
    if not request.user.is_authenticated:
        return JsonResponse({"error": "You must be signed in."}, status=403)

    name = (request.POST.get("name") or "").strip()
    if not name:
        return JsonResponse({"error": "A project name is required."}, status=400)

    project = Project.objects.create(
        name=name,
        user=request.user,
        is_public=bool(request.POST.get("is_public")),
        status="in progress",
        description=(request.POST.get("description") or "").strip())
    set_primary_owner(project, request.user)
    accessions.ensure(project)

    payload = {"project_id": project.id, "project": project.name, "experiment_id": None}

    experiment_name = (request.POST.get("experiment") or "").strip()
    if experiment_name:
        experiment = _create_experiment(project, experiment_name, request.user)
        payload["experiment_id"] = experiment.id
        payload["experiment"] = experiment.name
    return JsonResponse(payload)


@require_POST
def experiment_create(request):
    """Create an experiment under an existing project.

    `reference_from` is optional and names an experiment whose reference genome the new one
    starts from, which saves re-uploading a genome the installation already holds. The source
    is resolved and refused **before** anything is created, so a bad request leaves no
    nameless experiment behind; the copy itself then runs inside one transaction with the
    create, so a failure leaves nothing either.
    """
    if not request.user.is_authenticated:
        return JsonResponse({"error": "You must be signed in."}, status=403)

    name = (request.POST.get("name") or "").strip()
    if not name:
        return JsonResponse({"error": "An experiment name is required."}, status=400)

    project = get_object_or_404(Project, pk=request.POST.get("project"))
    if not can_edit_project(request.user, project):
        return JsonResponse({"error": "You cannot add to this project."}, status=403)

    try:
        chosen = categories.chosen(request.POST.get("categories"))
    except categories.CategoryError as error:
        return JsonResponse({"error": str(error)}, status=400)

    source = None
    requested_source = (request.POST.get("reference_from") or "").strip()
    if requested_source:
        source = get_object_or_404(Experiment, pk=requested_source)
        # Read access, and deliberately not `can_edit_experiment`: nothing is written to the
        # source, so neither its role nor its lock is the question. What is written is the
        # new experiment, under a project `can_edit_project` has already allowed.
        if not can_view_project(request.user, source.project):
            return JsonResponse(
                {"error": "You cannot read that experiment's reference genome."}, status=403)
        if not _has_stored_reference(source):
            return JsonResponse(
                {"error": "%s has no reference genome to start from." % source.name},
                status=400)

    if source is None:
        experiment = _create_experiment(project, name, request.user)
        experiment.categories.set(chosen or [])
        return JsonResponse({"experiment_id": experiment.id,
                             "experiment": experiment.name,
                             "project_id": project.id,
                             "reference_from": None})

    return _create_experiment_with_reference(request, project, name, source, chosen)


def _create_experiment_with_reference(request, project, name, source, chosen=None):
    """Create an experiment and establish `source`'s reference on it, or neither.

    The lock is taken outside the transaction on purpose: `import_lock.acquire` opens a
    transaction of its own to create its row, and nesting that inside ours would make it a
    savepoint whose fate is tied to a rollback we may want to perform while still holding
    the lock. `hold` rather than `hold_waiting` -- a request would rather answer 409 than sit
    open for the length of somebody else's drop.
    """
    from mutint_import import annotation, import_lock

    try:
        with import_lock.hold():
            with transaction.atomic():
                experiment = _create_experiment(project, name, request.user)
                experiment.categories.set(chosen or [])
                annotation.copy_reference(source, experiment,
                                          actor=request.user.get_username())
    except import_lock.ImportInProgress as error:
        return JsonResponse({"error": str(error)}, status=409)
    except annotation.ReferenceUnavailable as error:
        return JsonResponse({"error": str(error)}, status=400)

    logger.info("copied reference from experiment %s to %s", source.id, experiment.id,
                extra=user_extra(request))
    return JsonResponse({"experiment_id": experiment.id,
                         "experiment": experiment.name,
                         "project_id": project.id,
                         "reference_from": source.id})


def _create_experiment(project, name, user):
    """Experiments are identified by primary key, so a duplicate name is allowed."""
    experiment = Experiment.objects.create(name=name, project=project)
    accessions.ensure(experiment)
    return experiment


#: The dashboard's installation-wide totals, which a soft delete changes and nothing else
#: here does. Named rather than requesting everything: removing one experiment cannot make
#: another's needle plot or fixation table wrong, and `request_rebuild()` with no experiment
#: would mark every one of them.
_AGGREGATE_REBUILDS = ("sample_counts", "mutation_counts")


@require_POST
def project_delete(request, pk):
    # Admin, not `can_edit_project`. Editing widened to `write` when roles arrived, and
    # letting everyone who may add data also delete the whole project is not what anyone
    # means by "may add data". Admin rather than owner because the delete is soft and
    # `purge_deleted` gives a retention window.
    project = get_object_or_404(Project, pk=pk)
    if not can_delete_project(request.user, project):
        return JsonResponse({"error": "You cannot delete this project."}, status=403)

    # A locked experiment cannot be deleted, and deleting the project that holds it would
    # take it away just the same -- so the lock has to reach one button sideways or it is
    # sidestepped by the most obvious route there is. Named rather than counted: the person
    # has to know which one to go and unlock.
    locked = list(live(project.experiment_set.all())
                  .filter(locked_at__isnull=False).values_list("name", flat=True))
    if locked:
        return JsonResponse(
            {"error": "This project holds locked experiments (%s). Unlock them first."
                      % ", ".join(locked)}, status=409)

    if project.deleted_at is None:
        project.soft_delete(request.user)
        _mark_totals_stale('project deleted')
    return JsonResponse({"project_id": project.id, "deleted_at": project.deleted_at})


def experiment_ancestor(request, pk):
    """The page that designates one sample as this experiment's ancestor.

    A page of its own rather than a field on the edit form, for the reason
    `experiment_lock` gives: a details form rewrites every field it carries on every save,
    and this one needs to say what it is about to do before it does it.

    Rendered for anyone who can view the experiment; the list is read-only without write
    access, and `experiment_ancestor_apply` refuses the write regardless -- the button being
    hidden is not a permission check.
    """
    experiment = get_object_or_404(Experiment, pk=pk)
    context = get_user_context(request.user)
    if not can_view_project(request.user, experiment.project):
        return render(request, "403.html", context, status=403)

    from mutint_sample.util import get_ordered_sample_queryset

    # `include_ancestor=True`: the current ancestor has to appear in the list that changes it.
    samples = list(get_ordered_sample_queryset(experiment.id, include_ancestor=True))
    context.update(experiment.experiment_context())
    context.update({
        "experiment": experiment,
        "samples": samples,
        "can_edit": can_edit_experiment(request.user, experiment),
        "lock_refusal": experiment_lock_refusal(experiment),
        "title": "%s ancestor" % experiment.name,
        "template_header": "Designate ancestor",
    })
    return render(request, "experiment/ancestor.html", context)


@require_POST
def experiment_ancestor_apply(request, pk):
    """Set or clear the designated ancestor. Write access, and not while locked.

    Posting no `sample_id` clears the designation, which is what the "No ancestor" row does.

    **`can_edit_experiment`, not `can_edit_project`.** A predicate handed the project cannot
    see the lock on the experiment, and this is exactly the kind of write a lock exists to
    stop: it changes what every reader of a finished dataset sees. It also means a locked
    experiment cannot have its ancestor *cleared* either, which is correct -- an admin
    unlocks, changes it, and locks it again.
    """
    experiment = get_object_or_404(Experiment, pk=pk)
    if not can_edit_experiment(request.user, experiment):
        return JsonResponse(
            {"error": (experiment_lock_refusal(experiment)
                       or "You do not have permission to change this experiment.")},
            status=403)

    raw = (request.POST.get("sample_id") or "").strip()
    if not raw:
        experiment.clear_ancestor()
    else:
        from mutint_sample.util import get_ordered_sample_queryset
        try:
            sample_id = int(raw)
        except (TypeError, ValueError):
            return JsonResponse({"error": "That is not a sample id."}, status=400)

        # Resolved out of *this experiment's* samples rather than by bare pk. Nothing in the
        # schema stops the column pointing at another experiment's sample, and a mutation
        # belongs to one experiment's reference genome -- subtracting a foreign sample's
        # mutations would be meaningless where it was not simply a no-op.
        sample = get_ordered_sample_queryset(
            experiment.id, include_ancestor=True).filter(pk=sample_id).first()
        if sample is None:
            return JsonResponse(
                {"error": "That sample is not in this experiment."}, status=404)
        experiment.set_ancestor(sample, request.user)

    # Everything derived changes: the ancestor's mutations leave or rejoin every other sample.
    # Marked *and* run, the shape `mutint_curate.history.rebuild_after_edit` uses for
    # "the mutations effectively changed" -- experiment scope now, so phylogeny's cached trees
    # are discarded before anyone reads one; site scope left marked for the dashboard's own
    # `ensure_fresh`.
    from mutint_common.rebuild_registry import EXPERIMENT_SCOPE, request_rebuild, run_rebuilds
    request_rebuild(experiment.id, reason="ancestor designated")
    run_rebuilds(experiment.id, scope=EXPERIMENT_SCOPE)

    logger.info("ancestor designated", extra=user_extra(request))
    return JsonResponse({
        "experiment_id": experiment.id,
        "ancestor_id": experiment.ancestor_id,
        "ancestor_set_by": (experiment.ancestor_set_by.get_username()
                            if experiment.ancestor_set_by_id else None),
    })


@require_POST
def experiment_lock(request, pk):
    """Lock or unlock an experiment. Admin on its project.

    Its own endpoint rather than a field on the edit form: a details form rewrites every
    field it carries on every save, and a locked experiment refuses `experiment_update`
    outright -- so a lock checkbox on that form could only ever be used to lock, never to
    unlock.

    Idempotent, like `project_delete`: locking a locked experiment is not an error, it just
    does not move the timestamp.
    """
    experiment = get_object_or_404(Experiment, pk=pk)
    if not can_lock_experiment(request.user, experiment):
        return JsonResponse(
            {"error": "Only an administrator of this project can lock or unlock it."},
            status=403)

    wants_locked = bool(request.POST.get("locked"))
    if wants_locked and not experiment.is_locked:
        experiment.lock(request.user)
    elif not wants_locked and experiment.is_locked:
        experiment.unlock()

    return JsonResponse({"experiment_id": experiment.id,
                         "locked": experiment.is_locked,
                         "locked_at": experiment.locked_at,
                         "locked_by": (experiment.locked_by.get_username()
                                       if experiment.locked_by_id else None)})


@require_POST
def experiment_delete(request, pk):
    experiment = get_object_or_404(Experiment, pk=pk)
    if not can_delete_experiment(request.user, experiment):
        return JsonResponse(
            {"error": experiment_lock_refusal(experiment)
                      or "You cannot delete this experiment."}, status=403)
    if experiment.deleted_at is None:
        experiment.soft_delete(request.user)
        _mark_totals_stale('experiment deleted')
        # A released experiment leaving is a change to its project's data.
        from mutint_import import releases
        releases.note_experiment_withdrawn(experiment, request.user)
    return JsonResponse({"experiment_id": experiment.id,
                         "deleted_at": experiment.deleted_at})


def _mark_totals_stale(reason):
    """Marked, not rebuilt. The dashboard recounts on its next view.

    Deleting is a fast operation and recounting the installation is not -- and the person who
    just deleted something is on a list page, not the dashboard.
    """
    from mutint_common.rebuild_registry import request_rebuild

    request_rebuild(only=_AGGREGATE_REBUILDS, reason=reason)


# --- edit --------------------------------------------------------------------------------
#
# Creating and deleting were the first two thirds of this; until now a project or experiment
# could be brought into existence and taken out of it, but not corrected. The summary on
# ale/project_detail.html carries the comment about what the previous attempt looked like:
# editable inputs in a form that posted nowhere, silently discarding anything typed. That
# summary stays read-only. Editing is a page of its own, like creating, for the same reasons
# -- a heading, room to explain a field, and a URL you can send someone.


def project_edit(request, pk):
    """The edit-a-project form."""
    project = get_object_or_404(Project, pk=pk)
    context = get_user_context(request.user)
    if not can_edit_project(request.user, project):
        return render(request, "403.html", context, status=403)

    context.update({"project": project, "statuses": Project.PROJECT_STATUS})
    context.update(project_storage_context(live(project.experiment_set.all())))
    context.update(project.project_context())
    return render(request, "project/edit.html", context)


def experiment_edit(request, pk):
    """The edit-an-experiment form.

    The project picker lists only what `can_edit_project` allows, so it cannot offer a
    destination the POST would refuse -- the same rule `experiment_new` follows.

    `can_edit_experiment` rather than `can_edit_project`: a locked experiment refuses this
    page as well as the endpoint behind it, so there is no form to fill in and be refused at
    the end of.
    """
    experiment = get_object_or_404(Experiment, pk=pk)
    context = get_user_context(request.user)
    if not can_edit_experiment(request.user, experiment):
        return render(request, "403.html", context, status=403)

    from mutint_bibliome.publication import dois_for
    from mutint_experiment import treatments
    context.update({
        "experiment": experiment,
        "dois": " ".join(dois_for(experiment)),
        "editable_projects": _editable_projects(request.user),
        # The experiment's treatments are its samples' labels, listed here so the list can
        # be maintained -- a rename across every sample -- and so a population whose samples
        # disagree is named rather than silently split. See mutint_experiment/treatments.py.
        "treatments": treatments.treatments_in_use(experiment),
        "mixed_populations": treatments.mixed_populations(experiment),
        **experiment_storage_context(experiment),
    })
    context["all_categories"] = StudyCategory.objects.all()
    context["chosen_categories"] = set(experiment.categories.values_list("key", flat=True))
    return render(request, "experiment/edit.html", context)


@require_POST
def experiment_treatment_rename(request, pk):
    """Rename one treatment across every sample of the experiment; a blank name clears it.

    Its own endpoint rather than a field of `experiment_update`, because it acts on the
    samples and not on the experiment row, and because a rename is a thing done once and
    seen at once rather than a value saved with the form.
    """
    from mutint_experiment import treatments
    from mutint_experiment.samples import SampleEditError

    experiment = get_object_or_404(Experiment, pk=pk)
    if not can_edit_experiment(request.user, experiment):
        return JsonResponse(
            {"error": experiment_lock_refusal(experiment)
                      or "You cannot edit this experiment."}, status=403)
    try:
        renamed = treatments.rename_treatment(
            experiment, request.POST.get("old"), request.POST.get("new"))
    except SampleEditError as error:
        return JsonResponse({"error": error.message}, status=error.status)
    return JsonResponse({"experiment_id": experiment.id, "renamed": renamed})


@require_POST
def project_update(request, pk):
    project = get_object_or_404(Project, pk=pk)
    if not can_edit_project(request.user, project):
        return JsonResponse({"error": "You cannot edit this project."}, status=403)

    name = (request.POST.get("name") or "").strip()
    if not name:
        return JsonResponse({"error": "A project name is required."}, status=400)
    if len(name) > 50:
        return JsonResponse(
            {"error": "A project name is at most 50 characters."}, status=400)

    description = (request.POST.get("description") or "").strip()
    if len(description) > 300:
        return JsonResponse(
            {"error": "A project description is at most 300 characters."}, status=400)

    status = (request.POST.get("status") or "").strip()
    valid = [value for value, _label in Project.PROJECT_STATUS]
    if status and status not in valid:
        return JsonResponse({"error": "Unknown project status."}, status=400)

    project.name = name
    project.description = description
    project.status = status or project.status
    project.is_public = bool(request.POST.get("is_public"))
    project.save(update_fields=["name", "description", "status", "is_public"])
    return JsonResponse({"project_id": project.id, "project": project.name})


@require_POST
def experiment_update(request, pk):
    """Save an experiment, possibly moving it to another project.

    The move is checked against **both** ends. Checking only the destination would let you
    take an experiment out of a project you have no say over; checking only the source
    would let you push your experiment into someone else's.
    """
    experiment = get_object_or_404(Experiment, pk=pk)
    if not can_edit_experiment(request.user, experiment):
        # Refuses a locked experiment too, which stops the *move* as well as the rename --
        # the destination check below is about the other end and would not catch it.
        return JsonResponse(
            {"error": experiment_lock_refusal(experiment)
                      or "You cannot edit this experiment."}, status=403)

    name = (request.POST.get("name") or "").strip()
    if not name:
        return JsonResponse({"error": "An experiment name is required."}, status=400)
    if len(name) > 200:
        return JsonResponse(
            {"error": "An experiment name is at most 200 characters."}, status=400)

    project = experiment.project
    requested = (request.POST.get("project") or "").strip()
    if requested and str(requested) != str(experiment.project_id):
        project = get_object_or_404(Project, pk=requested)
        if not can_edit_project(request.user, project):
            return JsonResponse({"error": "You cannot move it into that project."},
                                status=403)

    try:
        chosen = categories.chosen(request.POST.get("categories"))
    except categories.CategoryError as error:
        return JsonResponse({"error": str(error)}, status=400)

    from mutint_bibliome.publication import set_dois
    experiment.name = name
    experiment.notes = (request.POST.get("notes") or "").strip()
    experiment.project = project
    experiment.save(update_fields=["name", "notes", "project"])
    if chosen is not None:
        experiment.categories.set(chosen)
    set_dois(experiment, request.POST.get("doi") or "", user=request.user)
    named = (request.POST.get("organism") or "").strip()
    if "organism" in request.POST and named != experiment.organism:
        from mutint_import.organism import name_organism
        name_organism(experiment, named, user=request.user)
    return JsonResponse({"experiment_id": experiment.id,
                         "experiment": experiment.name,
                         "project_id": project.id if project else None})
