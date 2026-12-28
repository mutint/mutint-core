"""The pages of versioned numbers: `/EVOX000123.2`, the withdrawn page, and releasing.

`mutint_import.releases` is the mechanism and `mutint_experiment.accessions` the numbers; this
is only how they are asked for. Every page of a version follows the live project's read
permission, and one that is unknown, private or off is the same 404."""

from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from mutint_common.util import get_user_context
from mutint_experiment import accessions
from mutint_experiment.models import Experiment, Project, ProjectRelease, Release
from mutint_experiment.permissions import (
    can_admin_project, can_edit_experiment, can_view_project, experiment_lock_refusal,
)


def _releases():
    from mutint_import import releases

    return releases


def _withdrawn_or_404(request, number):
    gone = accessions.withdrawn(number, request.user)
    if gone is None:
        raise Http404("No such page.")
    context = dict(get_user_context(request.user), gone=gone,
                   can_say_why=request.user.is_superuser,
                   template_header="Withdrawn: %s" % gone["accession"])
    return render(request, "versions/withdrawn.html", context, status=410)


@require_POST
def withdrawn_update(request, accession):
    """Say why a withdrawn number went, and what replaced it. Superusers: the thing is gone,
    so there is no project left whose admins could be asked."""
    if not request.user.is_superuser:
        return JsonResponse({"error": "Only a site administrator can change this."}, status=403)
    number = accessions.split(accession)[0]
    if accessions.withdrawn(number, request.user) is None:
        raise Http404("No such page.")
    try:
        accessions.say_why(number, request.POST.get("note", ""),
                           request.POST.get("replaced_by", ""))
    except accessions.AccessionError as error:
        return JsonResponse({"error": str(error)}, status=400)
    return redirect("/" + number)


def accession_page(request, accession):
    """`/EVOX000123` to the page of what it names, and `/EVOX000123.2` to that version's.

    A bare number whose object is gone, and was public, gets the withdrawn page. Anything
    unknown or private is the same 404, so asking says nothing about which."""
    number, version = accessions.split(accession)
    obj = accessions.find(number, request.user)
    if version is None:
        if obj is not None:
            return redirect(accessions.address(obj))
        return _withdrawn_or_404(request, number)
    if not accessions.versions_enabled():
        raise Http404("No such page.")
    if obj is None:
        return _withdrawn_or_404(request, number)
    context = _version_context(obj, number, version)
    if context is None:
        raise Http404("No such page.")
    context.update(get_user_context(request.user))
    return render(request, "versions/version.html", context)


def _version_context(obj, number, version):
    """What the page of one version shows, or None when there is no such version."""
    releases, kind = _releases(), accessions.kind_of(obj)
    context = {"kind": kind, "number": number, "version": version, "current": obj.version,
               "name": obj.label if kind == accessions.SAMPLE else obj.name,
               "address": accessions.address(obj),
               "download": "/%s.%d/download" % (number, version)}
    if kind == accessions.PROJECT:
        release = ProjectRelease.objects.filter(accession=number, version=version).first()
        if release is None:
            return None
        context.update(release=release, experiments=release.experiments,
                       versions=[one.version for one in releases.project_releases_of(number)])
    elif kind == accessions.EXPERIMENT:
        release = Release.objects.filter(accession=number, version=version).first()
        if release is None:
            return None
        context.update(release=release, samples=release.samples, project=release.project,
                       versions=[one.version for one in releases.releases_of(number)])
        context.update(obj.experiment_context())
    else:
        found = releases.sample_releases(number)
        release = next((release for release, its in found if its == version), None)
        if release is None:
            return None
        context.update(release=release, within="%s.%d" % (release.accession, release.version),
                       versions=[its for _, its in found])
        context.update(obj.population.experiment.experiment_context())
    return context


def version_download(request, accession):
    """The data of one version, as it was released."""
    number, version = accessions.split(accession)
    obj = accessions.find(number, request.user)
    if obj is None or version is None or not accessions.versions_enabled():
        raise Http404("No such page.")
    releases, kind = _releases(), accessions.kind_of(obj)
    name = "%s.%d" % (number, version)
    if kind == accessions.PROJECT:
        release = get_object_or_404(ProjectRelease, accession=number, version=version)
        return FileResponse(releases.project_archive(release), as_attachment=True,
                            filename=name + ".zip", content_type="application/zip")
    if kind == accessions.EXPERIMENT:
        release = get_object_or_404(Release, accession=number, version=version)
        kept = releases.open_release(release)
        if kept is None:
            raise Http404("No such page.")
        return FileResponse(kept, as_attachment=True, filename=name + ".zip",
                            content_type="application/zip")
    release = next((release for release, its in releases.sample_releases(number)
                    if its == version), None)
    found = releases.sample_file(release, number) if release else None
    if found is None:
        raise Http404("No such page.")
    filename, body = found
    response = HttpResponse(body, content_type="text/plain; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="%s.%s"' % (
        name, filename.rsplit(".", 1)[-1])
    return response


def _described(release):
    return {"version": release.version, "released_at": release.released_at.isoformat(),
            "note": release.note}


def experiment_versions(request, pk):
    """Whether an experiment's data is what its latest version holds. Asked by the page after
    it has drawn, since answering costs an export."""
    experiment = get_object_or_404(Experiment, pk=pk)
    if not can_view_project(request.user, experiment.project) or not accessions.versions_enabled():
        raise Http404("No such page.")
    return JsonResponse({"version": experiment.version,
                         "changed": _releases().changed_since(experiment)})


@require_POST
def experiment_release(request, pk):
    """Release a version of an experiment. Project admins, and never a locked experiment's."""
    experiment = get_object_or_404(Experiment, pk=pk)
    if not can_admin_project(request.user, experiment.project):
        return JsonResponse({"error": "Only an admin of the project can release a version."},
                            status=403)
    if not can_edit_experiment(request.user, experiment):
        return JsonResponse({"error": experiment_lock_refusal(experiment)
                             or "You cannot release this experiment."}, status=403)
    releases = _releases()
    try:
        made = releases.release(experiment, request.user, request.POST.get("note", "").strip())
    except releases.ReleaseError as error:
        return JsonResponse({"error": str(error)}, status=400)
    return JsonResponse(dict(_described(made), accession=made.accession))


def project_versions(request, pk):
    """Which of a project's experiments a release would take, and which it could not."""
    project = get_object_or_404(Project, pk=pk)
    if not can_view_project(request.user, project) or not accessions.versions_enabled():
        raise Http404("No such page.")
    ready, held_back = _releases().changed_in(project)
    return JsonResponse({"version": project.version,
                         "changed": [one.name for one in ready],
                         "held_back": [{"name": one.name, "why": why} for one, why in held_back]})


@require_POST
def project_release(request, pk):
    """Release every changed experiment of a project as one version of it."""
    project = get_object_or_404(Project, pk=pk)
    if not can_admin_project(request.user, project):
        return JsonResponse({"error": "Only an admin of the project can release a version."},
                            status=403)
    releases = _releases()
    try:
        made, experiments, held_back = releases.release_project(
            project, request.user, request.POST.get("note", "").strip())
    except releases.ReleaseError as error:
        return JsonResponse({"error": str(error)}, status=400)
    return JsonResponse(dict(_described(made), accession=made.accession,
                             released=[str(one) for one in experiments],
                             held_back=[{"name": one.name, "why": why}
                                        for one, why in held_back]))


def versions_box(obj, user):
    """The Versions box of a project's or an experiment's page, or None where it has none to
    draw: versions off, or no number."""
    if not accessions.versions_enabled() or not obj.accession:
        return None
    releases, kind = _releases(), accessions.kind_of(obj)
    project = obj if kind == accessions.PROJECT else obj.project
    listed = (releases.project_releases_of if kind == accessions.PROJECT
              else releases.releases_of)(obj.accession)
    can_release = can_admin_project(user, project) and (
        kind == accessions.PROJECT or can_edit_experiment(user, obj))
    if not listed and not can_release and not obj.version:
        return None
    return {"kind": kind, "number": obj.accession, "pk": obj.pk, "releases": listed,
            "version": obj.version,
            "can_release": can_release}
