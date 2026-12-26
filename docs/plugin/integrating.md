# Fitting into core's pages

A plugin does not have to add a page of its own. Five registrations let it appear inside
pages core already owns.

## An export type

Core's export menus are rendered from the registry, so a new type appears in them without an
edit:

```python
from mutint_common.plugin_registry import register_export_handler

register_export_handler('yourthing_mut', get_your_calls,
                        label='Your Mutations')
```

The handler takes an experiment id and returns a queryset of `MutationCall`. `label` is
what the menu shows; without it the menu shows the type string, which is a name for a URL
rather than for a person.

It may also take the reader's filter, so a download matches the page it was launched from:

```python
def get_your_calls(experiment_id, view_filter=None):
    ...
```

The second argument is optional. The registry inspects your signature once at registration and
hands the filter only to a handler that can take it, so one written before this existed keeps
working untouched. See [Showing filtered data](filtering.md).

`mutint_export/util.py` dispatches on the type: `mut` uses the base queryset and everything
else is looked up here. There are no plugin names anywhere in core's export code.

If your handler reads derived data, this is a read path like any other — call `ensure_fresh`
inside it, or an export will happily write out last week's answer. Register the same function
as your page's queryset and your export handler, which is the reason the freshness check
belongs in the function rather than in the view.

## An import type

```python
from mutint_common.import_registry import register_import_handler

register_import_handler(
    name='yourthing',
    label='Your measurements (.tsv)',
    patterns=['.tsv'],
    handle=import_your_files,
    priority=50)
```

That routes drops of your type. To give it a **tab on the Import page**, register one
too, from the same `ready()`:

```python
from mutint_common.import_tab_registry import register_import_tab

register_import_tab('yourthing', 'Your measurements', import_type='yourthing')
```

The tab lands on the Import page with your type chosen. `import_types=(...)` names
several in preference order, and the page takes the first the experiment can run. A tab may
instead be a page of your own -- `register_import_tab('run_thing', 'Run thing',
url_name='your_route')` -- when a drop needs something the Import page has no box for;
mutint-breseq's Run breseq tab is that, and its page renders `{% import_tabs 'run_thing' %}`
so it wears the same strip. Tabs render in `INSTALLED_APPS` order, after core's, except
`first=True` ones, which lead the strip, and `last=True` ones, which sort after everything.
Core's Reference Sequence is `first` and its Update Annotation `last`; mutint-breseq's Run
breseq and mutint-refsniff's Identify Reference from Reads are `first` too, each the main way
in at its own moment.

**The strip only offers tabs that can run now.** A tab naming import types is hidden while
none of them can, which the registry works out for you. A tab that is a page of your own is
opaque to it, so say `requires_reference=True` if your page needs the experiment to have a
reference genome -- mutint-breseq's does, because breseq calls mutations against one -- or
`only_without_reference=True` if it is pointless once there is one, which is
mutint-refsniff's Identify Reference from Reads.

`priority` is real ordering, not a preference: a reference genome must be established before
anything hash-checked against it, so core registers `reference` at 10, `breseq_folder` at 50
and `genomediff` at 60. Pick a number that puts you after whatever your files depend on.

`patterns` does more than route. `identify()` uses it to tell somebody who chose the wrong
type what their file looks like instead, and the Import page serializes it to say the same
thing *before* anything uploads. Both come free from registering.

Two optional declarations worth knowing:

- `requires_reference=True` hides your type until the experiment has a reference genome. It is
  hidden rather than grayed out, because a dropdown entry you can see and cannot pick is a
  dead end; the page's banner explains the short menu instead.
- `only_without_reference=True` is the opposite, for a type that establishes one.

If your shape is not a suffix match — a directory, say — supply your own `detect`.

`menu_order` is where you sit in the dropdown, and it defaults to `priority` so you need not
pass it. The two are separate because `priority` is correctness and cannot be moved: core puts
`.gd` first and `replace_annotation` last, which no arrangement of run order could express.

### Reporting progress

An import that takes minutes should say how far it has got, or the page looks hung. Nothing is
required of you — a handler that reports nothing still returns its rows, and they still appear
— but two lines make your type behave like core's:

```python
from mutint_common import import_progress

for path in paths:
    import_progress.begin(name_of(path))
    ...
    import_progress.report({'file': name_of(path), 'mutations': n, 'error': None})
```

Both are no-ops unless something is listening, so the CLI and `load_example` are unaffected.

**The one rule: the name you announce must be the `file` key you report.** Units are paired by
position, so a mismatch renders a row that never fills in. If one unit of your work is not one
claimed file — a breseq sample is a directory of five — declare `list_units=` to say what your
units are called, mirroring exactly what your own loop will report:

```python
register_import_handler(
    ...,
    list_units=lambda staged_root, claimed: [os.path.basename(p) for p in claimed])
```

It defaults to `claimed` itself, which is right whenever one file is one unit.

## A section on `/about`

```python
register_about_section(self, name='mutint-yourthing',
                       template='about/sections/mutint_yourthing.html')
```

Called with `self`, the `AppConfig`, because the unit is the **component** — the checkout an
app came from — rather than the Django app. mutint-core is fifteen apps and has to read as one
entry.

Every installed component appears whether or not it registers anything, with its directory
name and its git revision, so the page is an inventory as much as prose. Registering adds your
words under your heading. A template that does not exist drops to a bare heading with a logged
warning rather than breaking a page that is mostly other components' content.

## A panel on the experiment Overview

```python
from mutint_common.panel_registry import register_overview_panel

register_overview_panel(self, name='needle_plot',
                        title='Mutation Needle Plot',
                        template='needle/panel.html',
                        context=needle_panel_context)
```

`/stats` draws a heading and your rendered template under the counts and the sample table it
owns itself. Your `context` callable takes `(experiment, request)` and returns a dict — the
request as well as the experiment, because a panel may legitimately depend on the query string:
the needle plot's sequence picker is a `?contig=` away.

**Your template is the body only.** The heading and the rule above it are drawn by the page, so
two components cannot disagree about what a section there looks like.

Each panel is rendered on its own, with its own context, so two panels using the name `data`
for different things cannot read each other's. A panel whose callable or template raises is
dropped with a logged warning and the rest of the page renders — the same posture as a nav
entry whose route will not reverse.

This is the seam to reach for when what you have is *one panel and not a page*.
[`mutint-needle`](https://github.com/mutint/mutint-needle) — the mutation needle plot — is a component
that registers a panel and an About section and nothing else whatever: no URL, no nav entry, no
model, no migration. Before this registry existed it had to live in mutint-core, for no better
reason than that `/stats` is where it is drawn.

## Data you keep in the store

```python
from mutint_common.storage_registry import register_storage_kind

register_storage_kind(self, key='my_plugin_caches', label='My plugin caches',
                      measure=measure_caches,        # callable(experiment) -> bytes
                      clear=clear_caches,            # or None: counted, not offered
                      description='what stops working once they are cleared')
```

If your component writes files under `store.component_dir`, register a kind so they are
counted: the total on Manage > Storage is meant to be the whole store, and an experiment's Edit page
lists every kind beside its size. `measure` walks the files **your rows point at** -- never
the store itself, which would count directories nothing owns. Pass a `clear` callable to get
a Clear button beside the kind on the experiment and project Edit pages; it must remove the files
*and* correct whatever rows say they exist. Leave it `None` for data that has a better way to
be freed. And consider not keeping the files at all: mutint-breseq was going to register its
run directories and instead made every run delete its reads and output when it ends, however
it ends, which left nothing to count.

**Call `request_remeasure(experiment.id)` wherever you write or delete under the store.**
Sizes are stored rows, rebuilt when something says the files moved; the import path says so
for what it stores, and nothing can say so for you. A kind that forgets is not wrong on the
page -- it is quietly out of date, which is worse.

## An annotator that runs on the reference

```python
from mutint_common.annotator_registry import register_reference_annotator

register_reference_annotator(self, name='isescan', label='ISEScan IS elements',
                             run=annotator.run, clean=annotator.clean,
                             template='isescan/panel.html',
                             context=annotator.panel_context,
                             description='Predicts insertion sequences and annotates them.')
```

The Import page's two reference tabs — **Reference Sequence** and **Update Annotation** —
draw a fieldset per registered annotator: an enable box and your description, which core
owns, and your template underneath. When the box is ticked and the reference lands, `run` is
called; the Update Annotation tab also has a **Run annotators** button that calls it against
the stored reference with nothing uploaded. A Results Folder import never runs one: the panels
are only drawn on tabs whose import type says it establishes or updates the reference.

**Your template is the body only, and its inputs travel by name.** Give every control a
`name=`; the page collects them as `{name: value}` — a checkbox as a boolean, a radio as the
checked value, everything else as its string — and posts them with the import. `enabled` is
reserved for the box core draws. `clean(options)` is where you say what those strings mean:
it receives the dict with `enabled` stripped and returns what `run` will be handed, and a
`ValueError` from it is shown to the person as a refusal of the form, before anything is
uploaded. The `annotator` name is in your template's context.

**`run(experiment, options, user)` returns a JSON-safe dict and is expected to return
promptly.** Its `message` is what the import summary shows. Anything that takes minutes
belongs on the worker: enqueue a job through `mutint_jobs` (see [Background jobs](background-jobs.md))
and return `"queued as job N"`. An exception from `run` becomes an error on your row of the
summary, and the other annotators still run — the reference is already installed by then.

**Return `job_id` too, and enqueue with `annotates_reference=True`.** They are what connect
the job to the page, and they do different things:

```python
job = jobs.enqueue(tasks.run_thing, thing.pk, user=user, label='Thing — %s' % experiment.name,
                   component='mutint_thing', experiment=experiment,
                   cancellable=True, annotates_reference=True)
return {'message': 'Thing queued as job %d.' % job.pk, 'job_id': job.pk}
```

`job_id` is the `Job` primary key, and core reverses it into the link the summary row's label
becomes. **Hand back the id, never a URL**: every part of that row is written with
`textContent` precisely because the words come from components, so an `href` is the one thing
a component must not be able to supply — an integer cannot carry a `javascript:`.

`annotates_reference` puts your job in the panel under the import tab strip, live, with its log
and a Cancel button, on **every** tab — and holds the Import button on all of them until it
finishes. That is worth doing even though nothing would be corrupted if somebody imported
meanwhile: `install_annotation` re-annotates every mutation when you finish, but a sample
imported in the meantime was *called* against the reference as it stands, and re-annotating
cannot undo that. For ISEScan it is the whole point — an IS insertion called before the merge
is two junctions, and afterwards it is one MOB.

**Ask the queue what is still running, never your own status column.** If your `run` refuses a
second start while one is under way, decide that on `queue.status_of` rather than on a row you
wrote: a worker killed outright never gets to write `failed`, so a column saying `running`
says it for ever. `mutint_isescan.annotator.in_flight` is the shape.

**Write the annotation through `install_annotation`, holding the import lock.** Core's
`mutint_import.annotation.install_annotation(experiment, gff3_text, sequences)` stores a new
annotation for the same sequence, re-annotates every mutation and rebuilds what derives from
them; the plain Update Annotation drop goes through it too. A request already holds the lock
when it calls `run`. A task does not, and takes it with `import_lock.hold_waiting`, which waits
for a running import rather than refusing — nobody is waiting on a worker's response, and what
is at stake is the work the task just did:

```python
with import_lock.hold_waiting(holder=..., check=lambda: jobs.check_cancelled(queue_id)):
    install_annotation(experiment, gff3_text, sequences)
```

A lock the current process already holds is not waited on: under an immediate task backend
the task runs inside the request that enqueued it, which holds the lock, and the hold yields
at once. A worker is another process and always takes it for itself.

**Your page hears `mutint:annotation-status`, if it has a control worth holding.** Every page
that renders `{% import_tabs %}` gets the panel and the script behind it, and that script
touches no button on any page — it runs on pages core does not own, so reaching for an id it
did not choose is a coupling that breaks quietly. It draws the panel and dispatches on
`document`:

```javascript
document.addEventListener("mutint:annotation-status", function (event) {
    annotationBusy = !!(event.detail && event.detail.busy);
    renderList();          // whatever already owns your button's disabled flag
});
```

It fires on load as well as on every change, so there is no initial state to fetch. If your
page *starts* an annotator, dispatch `mutint:annotators-started` on `document` afterwards and
the panel polls at once rather than waiting for the next page load.

[`mutint-isescan`](https://github.com/mutint/mutint-isescan) is the worked example: a panel of
two checkboxes, a `run` that queues a job, and a task that runs ISEScan, merges its predictions
into the reference's features and installs the result.

## Context for the experiment views

```python
from mutint_common.context_registry import register_experiment_context_provider

register_experiment_context_provider(add_your_context)
```

Your callable contributes to the context of core's experiment views, which is how
`mutint_bibliome` puts publication data on those pages without core depending on it. Use it
when your data belongs *on somebody else's page* and that page already renders it; reach for
`register_overview_panel` above when you are bringing the markup too, and use a nav entry and
your own view when it deserves its own page.

## When contigs are renamed

```python
from mutint_common.plugin_registry import register_sequence_rename_hook

register_sequence_rename_hook(resync_after_rename)
```

Called as `fn(experiment_id, renames)` where `renames` maps old contig name to new, when
an experiment's reference contigs are renamed. It is separate from the rebuild registry
because a rename carries a *mapping*: rewriting a stored blob in place is as valid a response
as recomputing from scratch, and only you know which applies.

This matters more than it sounds if you store anything positional. `mutint-phylogeny` rebuilds
its whole tree here, because its character matrix is ordered by `seq_id` and its
site list is positional — renaming one contig can move its columns relative to another's and
leave every stored index off by some amount. A single-contig experiment is unaffected, which
is exactly what makes it the kind of bug that ships.

Failures are isolated per hook, so yours raising cannot undo a rename that is already true.

## A tab on the Curate page

```python
from mutint_common.curate_tab_registry import register_curate_tab

register_curate_tab("evidence", "Evidence", url_name="breseq_evidence")
```

Curate is one strip of tabs -- Edit, Delete, Add, Copy, History -- and a page of yours that
belongs to the same task sits in it with `register_curate_tab`: the tab links to your route
with `?experiment_id=` appended, and your page renders `{% load curate_tabs %}{% curate_tabs
"evidence" %}` to wear the strip. A `url_name` that will not reverse is skipped. History is
`last`, so a plugin's tab lands before it. See `mutint-breseq`'s Evidence tab.

## When a sample's GenomeDiff has been imported

```python
from mutint_common.plugin_registry import register_sample_import_hook

register_sample_import_hook(keep_unassigned_evidence)
```

Called as `fn(sample, document)` once per sample, after its mutation calls are written, with
the parsed `genomediff.GenomeDiff` the sample came from. Core keeps the mutations and the MC
evidence out of a `.gd` and nothing else; if you want anything else breseq wrote beside the
mutations -- `mutint-breseq` keeps the evidence no mutation accounts for -- read it here, from
the same parse, rather than re-opening a file core may not have kept. A dropped `.gd`, a
breseq folder and a run the breseq plugin made all reach it; the VCF path hands over a
document with no evidence.

`document.call_set` says whose results these are. A sample holds one call set per caller, so
keep what you read by `(sample, document.call_set.name)` and replace only that on the next
import; a second caller's file must not clear what breseq's left. `document.call_set.caller`
is `breseq`, `gatk` and so on, or `manual` for a file of hand-added mutations.

Failures are isolated per hook: the sample's calls are already committed, and your rows
missing is recoverable by re-importing where a failed import over committed mutations is not.

## When a sample's call sets change

```python
from mutint_common.plugin_registry import register_call_sets_changed_hook

register_call_sets_changed_hook(forget_deleted_call_sets)
```

Called as `fn(experiment_id, sample_ids)` after a caller's results are deleted from those
samples, or another of a caller's sets starts to count. Remove what you kept for a set that is
no longer there. If all you have is *derived* from the calls, you do not need this: the same
change asks for every rebuild.
