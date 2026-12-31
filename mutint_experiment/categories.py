"""Study categories: what an experiment was for, from one list the whole site shares.

Bioproduction, long-term evolution, mutation accumulation. An experiment has any number, and
whoever can edit it assigns them. **Only a superuser changes the list**, because it is everybody's:
two spellings of one category are two lists of experiments that each look complete.

A category's `key` is what addresses, archives and spreadsheets name it by, and is never changed.
`former` holds the names and keys it has been known by, from a rename or a merge, so an old
archive still finds it.

A category may belong to a **field** -- biotechnology, medicine or fundamental
(`StudyCategory.FIELDS`) -- which is the color its label is drawn in everywhere, and nothing
else. One with no field is drawn grey.
"""

from django.db import transaction
from django.db.models import Count
from django.utils.text import slugify

from mutint_experiment.models import Experiment, StudyCategory, live
from mutint_experiment.permissions import can_edit_experiment, can_view_project

NAME_LENGTH = 80
DEFINITION_LENGTH = 200


class CategoryError(ValueError):
    """The change cannot be made; the message says why."""


def _plain(word):
    """A name or key as it is compared: any case, any dash."""
    return " ".join(str(word).replace("\u2013", "-").replace("\u2014", "-").split()).lower()


def _index():
    """`{plain word: category}`; what a category is called now outranks what one used to be."""
    categories = list(StudyCategory.objects.all())
    found = {}
    for words in (lambda c: c.former, lambda c: (c.name,), lambda c: (c.key,)):
        for category in categories:
            for word in words(category):
                found[_plain(word)] = category
    return found


def matching(entries):
    """`(categories, unknown)` for what a form, an archive or a spreadsheet names.

    Each entry is a key or a name, or a sequence of words any of which will do. `unknown` has
    the last word of each that matched nothing: nothing here ever creates a category."""
    index = _index()
    found, unknown = {}, []
    for entry in entries:
        words = [entry] if isinstance(entry, str) else [word for word in entry if word]
        category = next((index[_plain(word)] for word in words if _plain(word) in index), None)
        if category is not None:
            found[category.pk] = category
        elif words:
            unknown.append(words[-1])
    return list(found.values()), unknown


def find(word):
    """The one category called this, or None."""
    return next(iter(matching([word or ""])[0]), None)


def chosen(posted):
    """The categories of a form's comma-separated keys, or None where the form said nothing."""
    if posted is None:
        return None
    found, unknown = matching([key for key in posted.split(",") if key.strip()])
    if unknown:
        raise CategoryError("There is no study category %s. Reload the page for the current list."
                            % ", ".join(unknown))
    return found


def change_many(user, experiment_ids, add, remove):
    """Add and remove categories on several experiments: `(how many changed, [refusal, ...])`.

    One the user cannot edit, or that is locked, is skipped and named. One they cannot open is
    not named, since its name is not theirs to know."""
    changed, refusals = 0, []
    experiments = live(Experiment.objects.filter(pk__in=experiment_ids)).select_related("project")
    for experiment in experiments.order_by("name", "pk"):
        if not can_view_project(user, experiment.project):
            continue
        if not can_edit_experiment(user, experiment):
            refusals.append(experiment.lock_message()
                            or "You cannot edit %s." % experiment.name)
            continue
        with transaction.atomic():
            experiment.categories.remove(*remove)
            experiment.categories.add(*add)
        changed += 1
    return changed, refusals


def counts(experiments):
    """The categories `experiments` carry, by name, each with `n`: how many carry it."""
    return list(StudyCategory.objects.filter(experiments__in=experiments)
                .annotate(n=Count("experiments")).order_by("name"))


def by_project(experiments):
    """`{project id: [category, ...]}`: every category a project's experiments carry."""
    through = Experiment.categories.through
    found = {}
    for project_id, category_id in (through.objects.filter(experiment__in=experiments)
                                    .values_list("experiment__project_id", "studycategory_id")
                                    .distinct()):
        found.setdefault(project_id, set()).add(category_id)
    names = StudyCategory.objects.in_bulk() if found else {}
    return {project_id: sorted((names[pk] for pk in pks), key=lambda c: c.name.lower())
            for project_id, pks in found.items()}


# --- the list itself: superusers only, which the views and the command see to --------------


def _clean_field(field):
    field = (field or "").strip().lower()
    if field and field not in dict(StudyCategory.FIELDS):
        raise CategoryError("A study category's field is %s, or none."
                            % ", ".join(key for key, _label in StudyCategory.FIELDS))
    return field


def in_field_order(categories):
    """`categories` by field, in `FIELDS`' order with the fieldless last, then as they came."""
    place = {key: at for at, (key, _label) in enumerate(StudyCategory.FIELDS)}
    return sorted(categories, key=lambda one: place.get(one.field, len(place)))


def _clean(name, definition, category=None):
    name, definition = " ".join((name or "").split()), " ".join((definition or "").split())
    if not name:
        raise CategoryError("A study category needs a name.")
    if "," in name or ";" in name:
        raise CategoryError("A name cannot have a comma or a semicolon, which separate names in "
                            "a spreadsheet.")
    if len(name) > NAME_LENGTH or len(definition) > DEFINITION_LENGTH:
        raise CategoryError("A name is at most %d characters and a definition %d."
                            % (NAME_LENGTH, DEFINITION_LENGTH))
    for other in StudyCategory.objects.exclude(pk=category.pk if category else None):
        if _plain(name) in (_plain(other.name), _plain(other.key)):
            raise CategoryError("There is already a study category called %s." % other.name)
    return name, definition


def create(name, definition, field=""):
    name, definition = _clean(name, definition)
    field = _clean_field(field)
    base = slugify(_plain(name))[:NAME_LENGTH] or "category"
    key, number = base, 2
    while StudyCategory.objects.filter(key=key).exists():
        key, number = "%s-%d" % (base, number), number + 1
    return StudyCategory.objects.create(key=key, name=name, definition=definition, field=field)


def update(category, name, definition, field=None):
    """A new name, definition or field. Its key stays, and its old name still finds it.
    `field` None leaves the field as it is; "" takes it away."""
    name, definition = _clean(name, definition, category)
    if field is not None:
        category.field = _clean_field(field)
    if _plain(name) != _plain(category.name):
        category.former = [word for word in category.former
                           if _plain(word) != _plain(name)] + [category.name]
    category.name, category.definition = name, definition
    category.save()


@transaction.atomic
def merge(category, into):
    """Every experiment of `category` becomes one of `into`, which answers to its names."""
    if category.pk == into.pk:
        raise CategoryError("A study category cannot be merged into itself.")
    into.experiments.add(*category.experiments.all())
    into.former = into.former + [category.key, category.name] + category.former
    into.save(update_fields=["former"])
    category.delete()
