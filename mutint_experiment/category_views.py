"""Study categories: the page that manages the list, and the endpoint that assigns several."""

import json

from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_POST

from mutint_common.util import get_user_context
from mutint_experiment import categories
from mutint_experiment.models import Experiment, StudyCategory, live


@ensure_csrf_cookie
def study_categories(request):
    """Manage > Study categories. Superusers only, the gate its menu entry has."""
    context = get_user_context(request.user)
    if not request.user.is_superuser:
        return render(request, "403.html", context, status=403)
    used = {category.pk: category.n for category in categories.counts(live(Experiment.objects.all()))}
    listed = list(StudyCategory.objects.order_by("name"))
    for category in listed:
        category.n = used.get(category.pk, 0)
    context["categories"] = listed
    context["fields"] = StudyCategory.FIELDS
    return render(request, "category/manage.html", context)


def _change(request, change):
    """Run one change to the list for a superuser, with its refusal as a sentence."""
    if not request.user.is_superuser:
        return JsonResponse({"error": "Only a site administrator can change the study "
                                      "categories."}, status=403)
    try:
        change()
    except categories.CategoryError as error:
        return JsonResponse({"error": str(error)}, status=400)
    return JsonResponse({"ok": True})


@require_POST
def category_create(request):
    return _change(request, lambda: categories.create(
        request.POST.get("name"), request.POST.get("definition"), request.POST.get("field")))


@require_POST
def category_update(request, key):
    return _change(request, lambda: categories.update(
        get_object_or_404(StudyCategory, key=key), request.POST.get("name"),
        request.POST.get("definition"), request.POST.get("field")))


@require_POST
def category_merge(request, key):
    return _change(request, lambda: categories.merge(
        get_object_or_404(StudyCategory, key=key),
        get_object_or_404(StudyCategory, key=request.POST.get("into"))))


@require_POST
def category_delete(request, key):
    return _change(request, lambda: get_object_or_404(StudyCategory, key=key).delete())


@require_POST
def categories_assign(request):
    """`{"experiments": [id], "add": [key], "remove": [key]}`, from the lists' Set categories."""
    if not request.user.is_authenticated:
        return JsonResponse({"error": "You must be signed in."}, status=403)
    try:
        asked = json.loads(request.body)
        ids = [int(pk) for pk in asked["experiments"]]
        add, unknown = categories.matching([str(key) for key in asked.get("add") or []])
        remove, _gone = categories.matching([str(key) for key in asked.get("remove") or []])
    except (ValueError, KeyError, TypeError):
        return JsonResponse({"error": "That request could not be read."}, status=400)
    if unknown:
        return JsonResponse({"error": "There is no study category %s. Reload the page for the "
                                      "current list." % ", ".join(unknown)}, status=400)
    changed, refusals = categories.change_many(request.user, ids, add, remove)
    return JsonResponse({"changed": changed, "refused": refusals})
