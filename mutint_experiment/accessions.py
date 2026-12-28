"""Permanent numbers for projects, experiments and samples: `EVOX000123`, beside the name.

`MUTINT_ACCESSIONS` turns them on by giving each kind its prefix. Empty, the default, issues
none and draws none; a deployment that publishes its data sets it.

- **Permanent.** Nothing but `claim` writes one onto an object, and only where it has none.
- **Never reused.** `IssuedAccession` keeps a row for every number ever issued or reserved, and
  outlives the object. The next number is one past the highest it holds.
- **Not the primary key**, which rebuilding a site from its archives changes.
- **Stored as text on the object**, so showing one costs no query and changing the setting
  changes only the numbers issued after it.

`ensure` is called where objects are made, once an import is over. It is not a `post_save`
handler: that would number an experiment before the archive it is restored from could.

**A number may have versions**, `EVOX000123.2`, where `MUTINT_ACCESSION_VERSIONS` is on. The
number is still the bare one everywhere it is stored or matched; `display` adds the version
for a page, and `split` reads one off what somebody typed. `mutint_import.releases` makes them.

**A number whose object is gone says so.** `note_withdrawal` keeps what the withdrawn page
needs on the ledger row, since nothing else will be left to ask.

`claim` and `reserve` are for commands and scripts. Whoever can claim can take `EVOX999999`, and
every later number then follows it.
"""

import re

from django.conf import settings
from django.db import connection, transaction

from mutint_experiment.models import Experiment, IssuedAccession, Project

PROJECT, EXPERIMENT, SAMPLE = "project", "experiment", "sample"
KINDS = (PROJECT, EXPERIMENT, SAMPLE)

#: A minimum: the millionth sample is `EVOS1000000`.
DIGITS = 6

_FORM = re.compile(r"([A-Z]+)([0-9]{%d,})" % DIGITS)

#: PostgreSQL's advisory lock for the ledger, held to the end of the transaction. Any fixed
#: number no other lock here uses.
_LEDGER_LOCK = 0x4D414343


class AccessionError(ValueError):
    """The number cannot be given to this object; the message says why."""


def prefixes():
    """`{kind: prefix}`, empty when accession numbers are off."""
    return getattr(settings, "MUTINT_ACCESSIONS", None) or {}


def enabled():
    return bool(prefixes())


def shown(obj):
    """Its number where the site shows them, else ""."""
    return (obj.accession or "") if enabled() else ""


def versions_enabled():
    """Whether this site releases versions of what it numbers."""
    return enabled() and bool(getattr(settings, "MUTINT_ACCESSION_VERSIONS", False))


def display(obj):
    """Its number as a page shows it: with the version, where it has been released."""
    number = shown(obj)
    if number and versions_enabled() and getattr(obj, "version", 0):
        return "%s.%d" % (number, obj.version)
    return number


def split(typed):
    """`(number, version)` from `EVOX000123.2` as typed; the version None when there is none."""
    typed = (typed or "").strip().upper()
    number, dot, version = typed.partition(".")
    if dot and not (version.isdigit() and int(version) > 0):
        return typed, None
    return number, (int(version) if dot else None)


def text(kind, number):
    return "%s%0*d" % (prefixes()[kind], DIGITS, number)


def parse(accession):
    """`(kind, number)` for a number as this site writes them, or None."""
    match = _FORM.fullmatch(accession or "")
    if match is None:
        return None
    kind = next((kind for kind, prefix in prefixes().items() if prefix == match.group(1)), None)
    number = int(match.group(2))
    return (kind, number) if kind and number and text(kind, number) == accession else None


def _model(kind):
    from mutint_sample.models import Sample

    return {PROJECT: Project, EXPERIMENT: Experiment, SAMPLE: Sample}[kind]


def kind_of(obj):
    return next(kind for kind in KINDS if isinstance(obj, _model(kind)))


def _lock():
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_LEDGER_LOCK])


# --- issuing -------------------------------------------------------------------------------


def _issue(kind, pks):
    """Number the objects of `pks` that have none, in that order. The caller holds the lock."""
    model = _model(kind)
    # Asked again under the lock: another import may have numbered some of them meanwhile.
    lacking = set(model.objects.filter(pk__in=pks, accession__isnull=True).values_list("pk", flat=True))
    pks = [pk for pk in pks if pk in lacking]
    if not pks:
        return 0
    last = (IssuedAccession.objects.filter(kind=kind).order_by("-number")
            .values_list("number", flat=True).first() or 0)
    issued = [(pk, number, text(kind, number)) for number, pk in enumerate(pks, start=last + 1)]
    IssuedAccession.objects.bulk_create(
        [IssuedAccession(kind=kind, number=number, accession=accession)
         for _, number, accession in issued], batch_size=1000)
    model.objects.bulk_update(
        [model(pk=pk, accession=accession) for pk, _, accession in issued],
        ["accession"], batch_size=1000)
    return len(pks)


def ensure(obj):
    """Number a project, or an experiment with its project and every sample, where lacking.

    Samples in page order. Does nothing when off, or when nothing lacks one."""
    if not enabled():
        return
    if isinstance(obj, Project):
        wanted = [(PROJECT, [obj.pk])]
    else:
        from mutint_sample.util import get_ordered_sample_queryset

        wanted = [(PROJECT, [obj.project_id] if obj.project_id else []), (EXPERIMENT, [obj.pk]),
                  (SAMPLE, list(get_ordered_sample_queryset(obj.pk, include_ancestor=True)
                                .filter(accession__isnull=True).values_list("pk", flat=True)))]
    if any(_model(kind).objects.filter(pk__in=pks, accession__isnull=True).exists()
           for kind, pks in wanted):
        with transaction.atomic():
            _lock()
            for kind, pks in wanted:
                _issue(kind, pks)
    # The caller goes on using this object, and may save it whole.
    obj.refresh_from_db(fields=["accession"])


def unnumbered():
    """`{kind: [pk, ...]}` for everything with no number, deleted or not, oldest first."""
    return {kind: list(_model(kind).objects.filter(accession__isnull=True)
                       .order_by("pk").values_list("pk", flat=True)) for kind in KINDS}


def assign_all():
    """Number everything that has none. `{kind: how many}`."""
    _require_enabled()
    with transaction.atomic():
        _lock()
        return {kind: _issue(kind, pks) for kind, pks in unnumbered().items()}


# --- giving out particular numbers ---------------------------------------------------------


def _require_enabled():
    if not enabled():
        raise AccessionError("This site issues no accession numbers (MUTINT_ACCESSIONS is empty).")


def refusal(kind, accession, obj=None, revive=False):
    """Why an object of `kind` cannot have `accession`, or None when it can.

    `obj` is the object, when there is one yet. A retired number is refused unless `revive`:
    it named something that is gone, and only its own record coming back may have it."""
    _require_enabled()
    parsed = parse(accession)
    if parsed is None:
        return "%r is not an accession number of this site." % (accession,)
    if parsed[0] != kind:
        return "%s is the number of a %s, not of a %s." % (accession, parsed[0], kind)
    if obj is not None and obj.accession:
        return None if obj.accession == accession else (
            "This %s already has the number %s." % (kind, obj.accession))
    state = (IssuedAccession.objects.filter(kind=kind, number=parsed[1])
             .values_list("state", flat=True).first())
    if state == IssuedAccession.LIVE:
        return "%s belongs to another %s." % (accession, kind)
    if state == IssuedAccession.RETIRED and not revive:
        return "%s belonged to a %s that was deleted, and numbers are not used twice." % (
            accession, kind)
    return None


def claim(obj, accession, revive=False):
    """Give `obj` this particular number. Raises `AccessionError` where `refusal` has a reason."""
    kind = kind_of(obj)
    with transaction.atomic():
        _lock()
        obj.refresh_from_db(fields=["accession"])
        reason = refusal(kind, accession, obj, revive)
        if reason:
            raise AccessionError(reason)
        if obj.accession != accession:
            IssuedAccession.objects.update_or_create(
                kind=kind, number=parse(accession)[1],
                defaults={"accession": accession, "state": IssuedAccession.LIVE})
            obj.accession = accession
            obj.save(update_fields=["accession"])


def reserve(kind, numbers, note=""):
    """Keep `numbers` for objects that do not exist yet; returns them as text.

    `claim` takes a reserved number, and `ensure` never does. Reserving one again only rewrites
    its note. One that has been issued refuses the whole request."""
    _require_enabled()
    if kind not in KINDS:
        raise AccessionError("%r is not one of %s." % (kind, ", ".join(KINDS)))
    numbers = sorted(set(numbers))
    if any(not isinstance(number, int) or number < 1 for number in numbers):
        raise AccessionError("Accession numbers are whole numbers from 1.")
    with transaction.atomic():
        _lock()
        known = {row.number: row for row in
                 IssuedAccession.objects.filter(kind=kind, number__in=numbers)}
        used = [row.accession for row in known.values() if row.state != IssuedAccession.RESERVED]
        if used:
            raise AccessionError("Already issued: %s." % ", ".join(sorted(used)))
        IssuedAccession.objects.filter(pk__in=[row.pk for row in known.values()]).update(note=note)
        IssuedAccession.objects.bulk_create(
            [IssuedAccession(kind=kind, number=number, accession=text(kind, number), note=note,
                             state=IssuedAccession.RESERVED)
             for number in numbers if number not in known], batch_size=1000)
    return [known[number].accession if number in known else text(kind, number) for number in numbers]


def retire(sender, instance, **kwargs):
    """`post_delete` of all three models: the object is gone and its number stays taken."""
    if instance.accession:
        IssuedAccession.objects.filter(accession=instance.accession).update(
            state=IssuedAccession.RETIRED)


def note_withdrawal(sender, instance, **kwargs):
    """`pre_delete` of all three models: keep what its withdrawn page will say.

    Before and not after, because afterwards there is no project left to ask whether anybody
    could see it."""
    if not instance.accession:
        return
    from django.utils import timezone

    kind = kind_of(instance)
    try:
        if kind == SAMPLE:
            experiment = instance.population.experiment
            project, title = experiment.project, "%s: %s" % (experiment.name, instance.label)
        elif kind == EXPERIMENT:
            project, title = instance.project, instance.name
        else:
            project, title = instance, instance.name
    except Exception:    # a half-deleted chain: the number is still withdrawn
        project, title = None, ""
    row = IssuedAccession.objects.filter(accession=instance.accession).first()
    if row is None:
        return
    row.title = row.title or (title or "")[:300]
    row.withdrawn_at = row.withdrawn_at or timezone.now()
    row.was_public = bool(project is not None and project.is_public)
    row.save(update_fields=["title", "withdrawn_at", "was_public"])


def say_why(accession, note="", replaced_by=""):
    """Record why a number was withdrawn and what replaced it. Blank leaves each as it is."""
    updates = {}
    if note.strip():
        updates["note"] = note.strip()
    replaced_by = replaced_by.strip().upper()
    if replaced_by:
        if parse(split(replaced_by)[0]) is None:
            raise AccessionError("%r is not an accession number of this site." % (replaced_by,))
        updates["replaced_by"] = replaced_by
    if updates:
        IssuedAccession.objects.filter(accession=accession).update(**updates)


def withdrawn(accession, user):
    """What to say of a number whose object is gone or in the trash, or None.

    `{accession, kind, title, withdrawn_at, note, replaced_by}`. Only for one that everybody
    could see when it went, or for a superuser: a private thing's number tells a stranger
    nothing, withdrawn or not. None where the site releases no versions, where a number that
    is gone stays the 404 it was."""
    parsed = parse((accession or "").strip().upper()) if versions_enabled() else None
    if parsed is None:
        return None
    kind, number = parsed
    row = IssuedAccession.objects.filter(kind=kind, number=number).first()
    if row is None or row.state == IssuedAccession.RESERVED:
        return None
    if row.state == IssuedAccession.RETIRED:
        title, when, public = row.title, row.withdrawn_at, row.was_public
    else:
        # In the trash: still a row, and not yet for good.
        related = {PROJECT: (), EXPERIMENT: ("project",),
                   SAMPLE: ("population__experiment__project",)}
        obj = (_model(kind).objects.select_related(*related[kind])
               .filter(accession=row.accession).first())
        if obj is None:
            return None
        experiment = obj.population.experiment if kind == SAMPLE else (
            obj if kind == EXPERIMENT else None)
        project = obj if kind == PROJECT else experiment.project
        trashed = [one.deleted_at for one in (project, experiment)
                   if one is not None and one.deleted_at]
        if not trashed:
            return None
        title = obj.name if kind != SAMPLE else "%s: %s" % (experiment.name, obj.label)
        when, public = min(trashed), bool(project is not None and project.is_public)
    if not (public or (user is not None and user.is_superuser)):
        return None
    return {"accession": row.accession, "kind": kind, "title": title, "withdrawn_at": when,
            "note": row.note, "replaced_by": row.replaced_by}


# --- finding -------------------------------------------------------------------------------


def find(accession, user):
    """The object with this number, whatever its case, that `user` may see; or None.

    None for one that is unknown, private or deleted alike, so that asking tells a stranger
    nothing."""
    from mutint_experiment.permissions import can_view_project

    parsed = parse((accession or "").strip().upper())
    if parsed is None:
        return None
    kind, number = parsed
    related = {PROJECT: (), EXPERIMENT: ("project",), SAMPLE: ("population__experiment__project",)}
    obj = (_model(kind).objects.select_related(*related[kind])
           .filter(accession=text(kind, number)).first())
    if obj is None:
        return None
    experiment = {PROJECT: None, EXPERIMENT: obj}.get(kind) if kind != SAMPLE else (
        obj.population.experiment)
    project = obj if kind == PROJECT else experiment.project
    if project is None or project.deleted_at or (experiment is not None and experiment.deleted_at):
        return None
    return obj if can_view_project(user, project) else None


def address(obj):
    """The page an accession number leads to."""
    kind = kind_of(obj)
    if kind == PROJECT:
        return "/project/%d/" % obj.pk
    if kind == EXPERIMENT:
        return "/stats/?experiment_id=%d" % obj.pk
    return "/mutations/breseq?experiment_id=%d&sample_id=%d" % (obj.population.experiment_id, obj.pk)


# --- the setting ---------------------------------------------------------------------------


def check_setting(app_configs=None, **kwargs):
    """A system check: nothing, or a distinct prefix of 2 to 8 capitals for each kind."""
    from django.core.checks import Error

    given = getattr(settings, "MUTINT_ACCESSIONS", None)
    if not given and not getattr(settings, "MUTINT_ACCESSION_VERSIONS", False):
        return []
    if not given and getattr(settings, "MUTINT_ACCESSION_VERSIONS", False):
        return [Error("MUTINT_ACCESSION_VERSIONS needs MUTINT_ACCESSIONS: there is nothing to "
                      "version on a site that issues no numbers.", id="mutint_experiment.E002")]
    good = (isinstance(given, dict) and set(given) == set(KINDS)
            and all(isinstance(prefix, str) and re.fullmatch("[A-Z]{2,8}", prefix)
                    for prefix in given.values())
            and len(set(given.values())) == len(KINDS))
    return [] if good else [Error(
        "MUTINT_ACCESSIONS must be empty, or give %s each a prefix of its own of 2 to 8 capital "
        "letters." % ", ".join(KINDS), id="mutint_experiment.E001")]
