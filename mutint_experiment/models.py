from django.db import models
from django.db.models.functions import Lower
from django.db.models import Q
from django.db.models.functions import Lower
from django.contrib.auth.models import User
from django.urls import reverse

from mutint_experiment import paths
from mutint_experiment.roles import ROLE_CHOICES, ROLE_OWNER

blank_field = {"blank": True, "null": True}


class SoftDeleteMixin(models.Model):
    """Deletion marks a row rather than destroying it.

    Only the top objects -- Project and Experiment -- carry the flag. Children are reached
    by traversing the FK chain when the purge command finally removes them, so a deletion is
    one row written rather than a cascade of them.

    Nothing filters these out automatically: `objects` stays unfiltered so the import paths'
    get_or_create and the CLI keep seeing every row. The user-facing list views exclude deleted
    rows explicitly via `live()`.
    """

    deleted_at = models.DateTimeField(db_index=True, **blank_field)
    deleted_by = models.ForeignKey(User, on_delete=models.SET_NULL, related_name="+",
                                   **blank_field)

    class Meta:
        abstract = True

    @property
    def is_deleted(self):
        return self.deleted_at is not None

    def soft_delete(self, user=None, when=None):
        from django.utils import timezone
        self.deleted_at = when or timezone.now()
        self.deleted_by = user if (user and user.is_authenticated) else None
        self.save(update_fields=["deleted_at", "deleted_by"])
        return self

    def restore(self):
        self.deleted_at = None
        self.deleted_by = None
        self.save(update_fields=["deleted_at", "deleted_by"])
        return self


def live(queryset):
    """Exclude soft-deleted rows from a user-facing queryset."""
    return queryset.filter(deleted_at__isnull=True)


class Project(SoftDeleteMixin):
    name = models.CharField(max_length=50)
    # PROTECT, not DO_NOTHING: this column is NOT NULL and carries a real FK, so deleting a
    # project's primary owner was already impossible -- but as DO_NOTHING Django emitted no
    # handling for it and the refusal arrived from the database as an opaque IntegrityError at
    # commit, with the admin's confirmation page giving no warning and naming no project.
    # PROTECT asks the question up front and answers it with the list of projects in the way.
    # Ownership is transferred, not deleted out from under a project.
    user = models.ForeignKey(User, default=None, on_delete=models.PROTECT, help_text="project owner")
    date = models.DateTimeField(auto_now_add=True, help_text="project created date")
    is_public = models.BooleanField(default=False)
    PROJECT_STATUS = (('new', 'New'), ('in progress', 'In progress'), ('completed', 'Completed'))
    status = models.CharField(max_length=25, default='new', blank=True, choices=PROJECT_STATUS)
    description = models.CharField(max_length=300)
    #: Its permanent public number, or null: see `mutint_experiment.accessions`.
    accession = models.CharField(max_length=20, unique=True, editable=False, **blank_field)
    #: How many versions of it have been released; 0 is never. Shown after the number, as
    #: `EVOX000123.2`. See `mutint_import.releases`.
    version = models.PositiveIntegerField(default=0, editable=False)

    def owner(self):
        return self.user.get_full_name()

    @property
    def accession_shown(self):
        """Its number as a page shows it: with its version, where one has been released."""
        from mutint_experiment import accessions

        return accessions.display(self)

    def experiments(self):
        return live(Experiment.objects.filter(project=self))

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("project_detail", args=(self.pk,))

    def date_str(self):
        if self.date:
            return self.date.strftime("%Y-%m-%d")
        return ''

    def project_context(self) -> dict:
        """The two things base.html needs to render this project in the sidebar.

        The same two keys `Experiment.experiment_context()` supplies, deliberately: the
        sidebar draws the selected project's row under the Projects entry without knowing
        whether it is on a page scoped to one project or to one of its experiments. A
        project-scoped page calls this after its permission check -- a 403 body should not
        name the project it refused.
        """
        return {
            "project_name": self.name,
            "project_id": self.pk,
        }


class StudyCategory(models.Model):
    """One kind of study, such as mutation accumulation, from the list the whole site shares.
    See `mutint_experiment.categories`."""

    #: The fields a category can belong to, in the order they are listed.
    FIELDS = (("biotechnology", "Biotechnology"), ("medicine", "Medicine"),
              ("fundamental", "Fundamental"))

    #: What addresses and archives name it by; never changed.
    key = models.SlugField(max_length=90, unique=True)
    name = models.CharField(max_length=80)
    definition = models.CharField(max_length=200, blank=True, default="")
    #: Which field of work it belongs to, one of `FIELDS`' keys or "": the color it is drawn in.
    field = models.CharField(max_length=20, blank=True, default="")
    #: Names and keys it was once known by, from a rename or a merge.
    former = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(Lower("name"), name="one_study_category_per_name")]

    def __str__(self):
        return self.name


class Experiment(SoftDeleteMixin):
    # The primary key is Django's implicit `id`, and used to be an explicit
    # `ale_id = AutoField(primary_key=True)`. Two things were wrong with that.
    #
    # It made `ale_id` mean three different things depending on what you were holding: this
    # experiment's pk, the population's text label, and the time point's foreign key to a
    # population row. Every query in the suite traverses that chain, so "the path ending in
    # ale_id" was two destinations and a reader could not tell which.
    #
    # And being explicit meant DEFAULT_AUTO_FIELD did not reach it: this was the only
    # 32-bit `integer` primary key left among 26 `bigint` ones, and every foreign key
    # pointing at it was 32-bit too.
    #
    # The query parameter has always been `experiment_id`, so the URLs did not move.
    name = models.CharField(max_length=200)
    date = models.DateTimeField(auto_now_add=True)
    notes = models.TextField(**blank_field)
    project = models.ForeignKey(Project, default=None, **blank_field, on_delete=models.DO_NOTHING)

    #: What it is of, as a name, and `[{"rank", "name", "tax_id"}, ...]` from domain to strain.
    #: `tax_id` is the closest taxon NCBI has and `tax_rank` that taxon's rank, since a lab
    #: strain often matches only at its species. Per experiment because the reference is. See
    #: mutint_import/organism.py.
    organism = models.CharField(max_length=300, blank=True, default="")
    tax_id = models.PositiveIntegerField(null=True, blank=True)
    tax_rank = models.CharField(max_length=30, blank=True, default="")
    lineage = models.JSONField(default=list, blank=True)
    #: What it was for. See `mutint_experiment.categories`.
    categories = models.ManyToManyField(StudyCategory, blank=True, related_name="experiments")

    # --- the lock ---------------------------------------------------------------------
    #
    # Shaped like SoftDeleteMixin above: the timestamp *is* the flag, and there is no
    # boolean beside it to disagree with. A locked experiment refuses every write in the
    # web UI regardless of who is asking -- an admin unlocks, edits, and locks it again.
    # That is what makes it a lock rather than a fifth role: it guards against the
    # accidental edit to a finished dataset, which no permission tier can.
    #
    # There is no `locked_reason`. It was a third column and a text box on the lock dialog,
    # and the dialog is a plain confirm now: the question a lock has to answer is whether
    # this dataset is closed, and who to ask about it, both of which the two columns below
    # carry. A free-text field nobody is required to fill in cannot be relied on for either.
    locked_at = models.DateTimeField(db_index=True, **blank_field)
    locked_by = models.ForeignKey(User, on_delete=models.SET_NULL, related_name="+",
                                  **blank_field)

    # --- the designated ancestor ------------------------------------------------------
    #
    # The sample this experiment started from. Its mutations are the starting line rather
    # than evolution, so they are subtracted from every other sample before anything is
    # computed, and the sample itself leaves every listing and every analysis.
    # `mutint_experiment/ancestor.py` is the whole mechanism.
    #
    # The FK *is* the flag, as `locked_at` is: null means no ancestor, with no boolean
    # beside it to disagree. One column on the experiment also makes "exactly one per
    # experiment" structural -- designating a new one is a single UPDATE, so there is no
    # prior flag left to clear and no way to end up with two.
    #
    # Named by string because `mutint_experiment` must not import `mutint_sample` at load time;
    # the dependency runs the other way, which is why `Sample.time_point` names its own
    # target the same way.
    #
    # SET_NULL: deleting the sample leaves the experiment simply without an ancestor.
    # That the sample belongs to *this* experiment cannot be a database constraint, so
    # `mutint_experiment.views.experiment_ancestor_apply` checks it.
    #
    # The two columns beside it are not decoration. This is shared state that changes what
    # everyone sees, which is exactly what `AleExperimentFilter` got wrong -- one row per
    # experiment that anybody with write access could change silently, with no record of
    # who did it. Attribution is the difference between that and this.
    ancestor = models.ForeignKey("mutint_sample.Sample",
                                 on_delete=models.SET_NULL, related_name="ancestor_of",
                                 **blank_field)
    ancestor_set_at = models.DateTimeField(**blank_field)
    ancestor_set_by = models.ForeignKey(User, on_delete=models.SET_NULL, related_name="+",
                                        **blank_field)

    #: The callers whose results do not count here, and who said so: `{"not_counted": [...],
    #: "set_by", "set_at"}`. Null means they all count. See mutint_experiment/caller_policy.py.
    caller_policy = models.JSONField(**blank_field)
    #: Its permanent public number, or null: see `mutint_experiment.accessions`.
    accession = models.CharField(max_length=20, unique=True, editable=False, **blank_field)
    #: How many versions of it have been released; 0 is never. Shown after the number, as
    #: `EVOX000123.2`. See `mutint_import.releases`.
    version = models.PositiveIntegerField(default=0, editable=False)

    class Meta:
        verbose_name_plural = "experiments"

    def __str__(self):
        return self.name

    @property
    def is_locked(self):
        return self.locked_at is not None

    def lock(self, user=None, when=None):
        from django.utils import timezone
        self.locked_at = when or timezone.now()
        self.locked_by = user if (user and user.is_authenticated) else None
        self.save(update_fields=["locked_at", "locked_by"])
        return self

    def unlock(self):
        """Clear the lock. Takes no user, as `SoftDeleteMixin.restore()` does not.

        So the columns record who last *locked* it, not who unlocked it. Who unlocked it
        is a question for an audit log rather than two columns, and there is no such log
        for experiments -- `mutint_curate`'s edit sets cover the mutations only.
        """
        self.locked_at = None
        self.locked_by = None
        self.save(update_fields=["locked_at", "locked_by"])
        return self

    @property
    def has_ancestor(self):
        return self.ancestor_id is not None

    def set_ancestor(self, sample, user=None):
        """Designate `sample` as this experiment's ancestor, replacing any prior one."""
        from django.utils import timezone
        self.ancestor = sample
        self.ancestor_set_at = timezone.now()
        self.ancestor_set_by = user if (user and user.is_authenticated) else None
        self.save(update_fields=["ancestor", "ancestor_set_at", "ancestor_set_by"])
        return self

    def clear_ancestor(self):
        """Forget the designation. All three columns go, as `unlock()` clears both of its."""
        self.ancestor = None
        self.ancestor_set_at = None
        self.ancestor_set_by = None
        self.save(update_fields=["ancestor", "ancestor_set_at", "ancestor_set_by"])
        return self

    def lock_message(self):
        """Why a write was refused, written for the person who tried it."""
        if not self.is_locked:
            return ""
        return ("%s is locked, so it cannot be changed. An administrator of its project "
                "can unlock it." % self.name)

    def get_absolute_url(self):
        return reverse("experiment_detail", args=(self.pk,))

    def date_str(self):
        if self.date:
            return self.date.strftime("%Y-%m-%d")
        return ''

    @property
    def accession_shown(self):
        """Its number as a page shows it: with its version, where one has been released."""
        from mutint_experiment import accessions

        return accessions.display(self)

    def experiment_context(self) -> dict:
        """The four things base.html needs to render the experiment in the sidebar.

        It returns the experiment's own name and the project's separately, because that is
        how the template joins them: `{{ project_name }}: {{ experiment_name }}`.
        This used to return a *composed* `"project: experiment"` under the experiment key
        and no project key at all, so a caller that trusted it rendered `": project:
        experiment"` -- a stray leading colon -- and one that added the project name without
        also overriding the composed one rendered the project twice.

        Every experiment-scoped view was carrying its own workaround for that, and the two
        that were not carried the bug: the sample edit pages had the leading colon, the
        genome browser and the Import data page had the doubled name.

        **This is now the only supplier of those keys.** Seven views went on re-setting
        `project_name` and `project_id` to the same values immediately after calling this,
        long after the composed string they were working around was gone.

        `project` is nullable, so the project name can be empty; the template renders the
        colon regardless, which is a template question rather than this one's.
        """
        return {
            "experiment_name": self.name,
            "experiment_id": self.id,
            "project_name": self.project.name if self.project else "",
            "project_id": self.project_id,
            "experiment_accession": self.accession_shown,
            "project_accession": self.project.accession_shown if self.project else None,
            # Fifth, and here for the same reason as the other four: every experiment-scoped
            # page renders the shell, and a locked experiment should say so on all of them
            # rather than only on the one page that happens to check.
            "experiment_locked": self.is_locked,
            # Sixth, and for the same reason: a page that hides the ancestor should be able
            # to say so without asking the database again.
            "experiment_ancestor_id": self.ancestor_id,
        }


class IssuedAccession(models.Model):
    """One accession number, issued or reserved. Kept when its object is gone, which is what
    stops the number being used again. See `mutint_experiment.accessions`."""

    RESERVED, LIVE, RETIRED = "reserved", "live", "retired"

    accession = models.CharField(max_length=20, unique=True)
    kind = models.CharField(max_length=10)
    number = models.PositiveBigIntegerField()
    state = models.CharField(max_length=10, default=LIVE, choices=[
        (RESERVED, "reserved"), (LIVE, "live"), (RETIRED, "retired")])
    note = models.TextField(blank=True, default="")
    issued_at = models.DateTimeField(auto_now_add=True)
    #: What a withdrawn number's page says, since the object is not there to ask: what it was
    #: called, when it went, whether anybody could see it, and the number that took its place.
    title = models.CharField(max_length=300, blank=True, default="")
    withdrawn_at = models.DateTimeField(**blank_field)
    was_public = models.BooleanField(default=False)
    replaced_by = models.CharField(max_length=20, blank=True, default="")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["kind", "number"],
                                               name="one_accession_per_number")]

    def __str__(self):
        return self.accession


class Release(models.Model):
    """One released version of an experiment: a kept copy of its archive.

    Named by the experiment's accession number and not by a foreign key, so that it outlives
    the experiment. `mutint_import.releases` is the only writer."""

    accession = models.CharField(max_length=20, db_index=True)
    version = models.PositiveIntegerField()
    released_at = models.DateTimeField(auto_now_add=True)
    released_by = models.ForeignKey(User, on_delete=models.SET_NULL, related_name="+",
                                    **blank_field)
    note = models.TextField(blank=True, default="")
    #: Of what the archive holds, leaving out when it was written and every number in it.
    digest = models.CharField(max_length=64)
    name = models.CharField(max_length=300, blank=True, default="")
    #: The project's number then, for the withdrawn experiment's page.
    project = models.CharField(max_length=20, blank=True, default="")
    size = models.BigIntegerField(default=0)
    #: Which layout of archive the kept file is (`archive.VERSION` when it was written), so
    #: that what is kept in an old layout can be counted before a reader is ever retired.
    archive_version = models.PositiveIntegerField(default=1)
    #: `[{accession, version, name, files, digest}]`, one per sample in it.
    samples = models.JSONField(default=list)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["accession", "version"],
                                               name="one_release_per_version")]
        ordering = ["accession", "version"]

    def __str__(self):
        return "%s.%d" % (self.accession, self.version)


class ProjectRelease(models.Model):
    """One version of a project: which of its experiments it held, and at which version.

    A list and not a second copy; its data is those experiments' own releases."""

    accession = models.CharField(max_length=20, db_index=True)
    version = models.PositiveIntegerField()
    released_at = models.DateTimeField(auto_now_add=True)
    released_by = models.ForeignKey(User, on_delete=models.SET_NULL, related_name="+",
                                    **blank_field)
    note = models.TextField(blank=True, default="")
    name = models.CharField(max_length=300, blank=True, default="")
    #: `[{accession, version, name}]`.
    experiments = models.JSONField(default=list)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["accession", "version"],
                                               name="one_project_release_per_version")]
        ordering = ["accession", "version"]

    def __str__(self):
        return "%s.%d" % (self.accession, self.version)


class Population(models.Model):
    """One evolving lineage within an experiment.

    **This was `AleId`, and its own docstring already called these populations.** The model
    carried `# TODO: this model should be called "Ale"` while describing `Ara-1` and `Ara+1`
    as "two different LTEE populations" -- the biology had the word all along and the schema
    did not.

    `name` is **text**, not a number, and so is the sample's. Real lineage names are
    labels: `Ara-1` and `Ara+1` both end in 1, so any rule reducing them to an integer merges
    them. `Sample.time_point` is the one member of the coordinate that is genuinely numeric,
    because a time point is a real ordinal -- mutint-fixation sorts by it and takes a
    population's last two. It used to be a `TimePoint` row between this model and the sample;
    it is a float column on the sample now.

    Ordering is therefore lexicographic unless asked otherwise, which puts `10` before `2`.
    `mutint_experiment.ordering.sample_order()` is what every sample listing orders by
    instead; see its docstring.
    """
    name = models.CharField(max_length=100)
    description = models.CharField(max_length=300, **blank_field)
    species = models.CharField(max_length=300, **blank_field)
    strain = models.CharField(max_length=300, **blank_field)
    experiment = models.ForeignKey(Experiment, on_delete=models.CASCADE)

    def __str__(self):
        return "%s < %s" % (self.name, self.experiment)

    class Meta:
        unique_together = (("experiment", "name"),)

        verbose_name_plural = "populations"


class UserGroup(models.Model):
    """A named set of people, so a whole lab can be given access in one grant.

    It was `AleGroup`, which was the only thing in the schema called ALE that had nothing to
    do with one -- a group is people, and the same group is used across projects that are
    not ALE experiments at all.

    Deliberately not `django.contrib.auth.Group`: that one is administered from /admin/, has
    no notion of who owns it, and carries a `permissions` m2m that would sit unused and
    invite someone to wire Django model permissions into a per-object scheme.

    `owner` is PROTECT, not the DO_NOTHING that `Project.user` uses for historical reasons: a
    group whose owner has been deleted is unmanageable -- nobody can rename it, add to it, or
    delete it -- and ownership transfer exists precisely so a departing member's groups get
    handed on first.
    """

    name = models.CharField(max_length=80)
    description = models.CharField(max_length=300, blank=True, default="")
    owner = models.ForeignKey(User, on_delete=models.PROTECT,
                              related_name="owned_user_groups")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        # Case-insensitive, because a group is added to a project by typing its name into a
        # plain text box. Two groups differing only in case would be unresolvable, and the
        # person typing would have no way to say which they meant.
        constraints = [
            models.UniqueConstraint(Lower("name"), name="usergroup_name_ci_unique"),
        ]
        ordering = ["name"]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("group_detail", args=(self.pk,))

    def member_count(self):
        return self.memberships.count()


class UserGroupMembership(models.Model):
    """One person's place in one group.

    `is_manager` is a flag rather than a separate `managers` m2m so that "every manager is a
    member" is true by construction. With two tables it is only true by convention, and every
    membership query then has to union them.

    The group's owner holds a row here too, with `is_manager=True`, written when the group is
    created. That keeps `group.memberships` a complete roster, which is what lets the
    permission query reach a group's owner through the same join as everyone else instead of
    needing a `Q(group__owner=user)` special case in the hot path.
    """

    group = models.ForeignKey(UserGroup, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(User, on_delete=models.CASCADE,
                             related_name="user_group_memberships")
    is_manager = models.BooleanField(default=False)
    added_at = models.DateTimeField(auto_now_add=True)
    added_by = models.ForeignKey(User, on_delete=models.SET_NULL, related_name="+",
                                 **blank_field)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["group", "user"],
                                    name="usergroup_one_row_per_member"),
        ]
        ordering = ["-is_manager", "user__username"]

    def __str__(self):
        return "%s in %s" % (self.user.get_username(), self.group.name)


class ProjectAccess(models.Model):
    """One grant: a role on a project, held by either a user or a group.

    The unique constraints have to be **conditional**. A plain
    `unique_together = ("project", "user", "group")` looks equivalent and is not: SQL treats
    NULLs as distinct, so it would permit unlimited duplicate rows for the same group (whose
    `user` is NULL) and the same user (whose `group` is NULL).

    **A group may not hold `owner`.** Ownership is accountability, and "who is the last owner"
    has to be answerable about a person. It also closes the obvious escalation: were it
    allowed, a group's manager could add themselves to the group and become an owner of every
    project that group owns.
    """

    project = models.ForeignKey('Project', on_delete=models.CASCADE,
                                related_name="access_entries")
    user = models.ForeignKey(User, on_delete=models.CASCADE,
                             related_name="project_access", **blank_field)
    group = models.ForeignKey(UserGroup, on_delete=models.CASCADE,
                              related_name="project_access", **blank_field)
    role = models.CharField(max_length=10, choices=ROLE_CHOICES)
    granted_at = models.DateTimeField(auto_now_add=True)
    granted_by = models.ForeignKey(User, on_delete=models.SET_NULL, related_name="+",
                                   **blank_field)

    class Meta:
        verbose_name_plural = "project access"
        constraints = [
            models.CheckConstraint(
                condition=(Q(user__isnull=False, group__isnull=True)
                       | Q(user__isnull=True, group__isnull=False)),
                name="projectaccess_exactly_one_subject"),
            models.UniqueConstraint(fields=["project", "user"],
                                    condition=Q(user__isnull=False),
                                    name="projectaccess_one_row_per_user"),
            models.UniqueConstraint(fields=["project", "group"],
                                    condition=Q(group__isnull=False),
                                    name="projectaccess_one_row_per_group"),
            models.CheckConstraint(
                condition=~Q(group__isnull=False, role=ROLE_OWNER),
                name="projectaccess_groups_cannot_own"),
        ]

    def subject_kind(self):
        return "user" if self.user_id else "group"

    def subject_name(self):
        return self.user.get_username() if self.user_id else self.group.name

    def __str__(self):
        return "%s: %s on %s" % (self.subject_name(), self.role, self.project.name)
