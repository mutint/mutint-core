from django.db import models


class InstallationCounts(models.Model):
    """How much of each thing the installation holds, as one row per kind of count.

    **Why any of this is stored**, when almost nothing derived is any more: the dashboard
    applies no filter. Its answer is the same for every reader, so it can live in a shared
    table at all -- and `mutation_counts` is the most expensive rebuild in the suite, walking
    every `MutationCall` there is. `ensure_fresh` pays that once after a change; computing it
    per view would pay it per view, and its cost grows with the whole database rather than
    with one experiment.

    JSON because nothing queries these: they are read whole to render a page, and a new
    counter needs no migration.
    """

    #: The installation's inventory: `{"population": n, "time_point": n, "sample": n}`.
    INVENTORY = "inventory"
    #: Every call, bucketed. See `data` for the shape.
    MUTATION_CALLS = "mutation_calls"
    #: Distinct mutations behind those calls, same shape.
    UNIQUE_MUTATIONS = "unique_mutations"
    #: Bytes in the store no experiment's rows own:
    #: `{"staging": n, "orphan_samples": n, "orphan_experiments": n, "total": n}`.
    #: A fourth row for a fourth rebuilder, `storage_unattributed`, invalidated by anything
    #: that moves files -- see `mutint_common.storage_registry`.
    STORAGE_UNATTRIBUTED = "storage_unattributed"

    #: Which count this row holds -- one of the three above.
    #:
    #: **Three rows rather than one merged payload**, because the two rebuilders that write
    #: them are invalidated by different things. `mutint_experiment.samples` narrows to
    #: `only=('sample_counts',)` on a renumber, which provably cannot change a mutation count
    #: and must not pay for one. Separate rows mean the cheap rebuild writes its own row
    #: whole, rather than reading and re-writing one the expensive rebuild also owns.
    name = models.CharField(max_length=32, unique=True)

    #: The counts. For the two mutation rows::
    #:
    #:     {"total": 74859, "type": {"SNP": 41203, ..., "unannotated": 0}}
    #:
    #: and the unique one also holds `category`, `{bar category: n}` for the page's bar, and
    #: `experiment`, `{experiment id: n}`. Both add up to its total. `type` is what a
    #: deployment's splash page may render; its labels are `MUTATION_TYPE_LABELS`.
    data = models.JSONField(default=dict)

    class Meta:
        verbose_name_plural = "installation counts"

    def __str__(self):
        return "%s counts" % self.name
