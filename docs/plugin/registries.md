# The registries

There are seventeen, all in `mutint_common`. Each is a module holding a list, a `register_*`
function an app calls from `AppConfig.ready()`, and a `get_*` function core calls when it
renders. That is the whole mechanism — there is no plugin base class, no manifest and no
entry-point scanning.

They are separate modules rather than one because **core's own apps use them too**. The
sidebar is rendered from `nav_registry` whether or not a plugin is installed; `import_registry`
holds core's five import types. A plugin is just another caller.

## Which one you want

| registry | you register | core does |
|---|---|---|
| [`plugin_registry`](../reference/plugin_registry.md) | URL patterns, export handlers, rename hooks | mounts your pages, offers your export type |
| [`rebuild_registry`](../reference/rebuild_registry.md) | a function that recomputes derived data | marks it stale when the mutations change, and runs it |
| [`nav_registry`](../reference/nav_registry.md) | a label and a URL | draws a sidebar entry |
| [`import_registry`](../reference/import_registry.md) | a file type and a handler | routes drops of that type to it |
| [`import_tab_registry`](../reference/import_tab_registry.md) | a label and an import type, or a page of your own | draws a tab on the Import page |
| [`curate_tab_registry`](../reference/curate_tab_registry.md) | a label and a page of your own | draws a tab on the Curate page, beside Edit, Delete, Add, Copy, Disagreements and History; `visible=` hides it from an experiment with no use for it |
| [`about_registry`](../reference/about_registry.md) | a template | gives your component a section on `/about` |
| [`example_registry`](../reference/example_registry.md) | a directory of data | loads it with `./mutint load_example` |
| [`context_registry`](../reference/context_registry.md) | a callable | adds to the experiment views' context |
| [`panel_registry`](../reference/panel_registry.md) | a template and a context callable | draws your panel on the experiment Overview |
| [`annotator_registry`](../reference/annotator_registry.md) | a panel of options and a callable | draws the panel on the reference tabs of the Import page, and runs the callable on the reference after it lands |
| [`storage_registry`](../reference/storage_registry.md) | a label and a measure, optionally a clear | counts your files on the Edit pages and Manage > Storage, and offers a Clear button |
| [`read_step_registry`](../reference/read_step_registry.md) | a step on a sample's reads, and its stage | offers it as a checkbox wherever reads are analysed, and a producer runs it before predicting mutations |
| [`sample_link_registry`](../reference/sample_link_registry.md) | a callable returning links | draws them in the box at the top of a sample's page |
| [`job_link_registry`](../reference/job_link_registry.md) | a task and a callable returning two links | puts "back to where it was started" and "see the result" on that task's job log pages |
| [`guard_registry`](../reference/guard_registry.md) | a check before every view, or a change to every response | runs it on the installations that switch it on; also where `@costly` marks an expensive view |
| [`organism_image_registry`](../reference/organism_image_registry.md) | a callable returning the picture for an organism, and one returning all of them | draws it, with its credit, wherever it shows an organism |

`context_registry` and `panel_registry` are close enough together to be worth telling apart.
The first hands the experiment views extra *context*, which some template must already be
written to render — so it can enrich a page core draws, and cannot add a section to one. The
second hands over a **template as well**, which is what lets a component put content of its own
on `/stats` with no edit to core. A component may
register a panel and nothing else at all: no URL, no nav entry, no model.

`organism_image_registry` gives core a picture and leaves the drawing to it. `register_organism_images`
takes two callables, one answering for a single organism and one listing every picture you have,
and core draws the credit wherever it draws the picture. `mutint-phylopic` is one.

## Direction

All but two run one way: an app contributes something and core consumes it. Registration
is additive and core never calls back.

`read_step_registry` is consumed by *plugins* rather than by core: core has no reads, so it
owns the seam, and a producer such as mutint-breseq calls `run_read_steps` and later
`attach_read_steps` or `discard_read_steps`. See [Steps on a sample's reads](read-steps.md).

`rebuild_registry` is the exception and the only one that runs **both** ways.
(`panel_registry` looks like a second exception, because core calls your context callable while
rendering. It is not: that call is core consuming what you registered, in the request that
draws it -- nothing tells you an experiment has changed.)

- Core → you: when an experiment's mutations change, core marks your derived data stale and,
  unless you opted out, calls your rebuild function.
- You → core: your plugin can call `request_rebuild()` to say that something *it* changed has
  invalidated derived data, including core's.

That second direction is what makes it possible to have derived data at all without core
knowing what it is. See [Models and derived data](derived-data.md).

## Ordering

Three have explicit ordering, and the distinction is worth internalising because it
determines whether you get to ask for a position at all.

- **`import_registry` has `priority`**, because a reference genome must be established before
  mutations that are hash-checked against it. Order is correctness.
- **`rebuild_registry` has `priority`**, because the per-experiment filter defaults must exist
  before anything that counts mutations through them, and installation-wide totals must be
  counted after the per-experiment tables they aggregate.
- **`read_step_registry` has a `stage`**: every `inspect` step sees the reads before any
  `transform` step rewrites them, so a QC report describes what was uploaded rather than what
  trimming left. Within a stage it is `INSTALLED_APPS` order.
- **Everything else is `INSTALLED_APPS` order**, and deliberately has no `order` parameter. A
  nav entry's position is cosmetic, and so is a panel's; to move one, move its app. Plugins load after every core
  app, so a plugin's nav entry lands at the end of its section, and plugins order among
  themselves by their order in the assembled project's `.gitmodules`.

## Registering is not free of obligations

Two things a registry cannot check for you:

- **A registered template that does not exist** drops to a bare heading with a logged warning,
  and a `url_name` that will not reverse makes its nav entry disappear. Both are deliberate:
  one plugin's typo must not take down a page that is mostly other components' content. The
  consequence is that a mistake here is quiet.
- **Registering derived data means promising to keep it correct.** If you take the
  `auto=False` route so that nothing rebuilds it behind your back, the page that reads it has
  to check `is_stale` itself — and a page that forgets is worse off than one that never
  registered, because now there is a staleness record nobody reads.

## Guards and costly views

`guard_registry` is for a protection that looks at every request, such as a limit on how
often a visitor may ask. `register_guard(name, before=..., after=..., defaults=...)` from
`ready()` registers one, and the installation switches it by that name in `MUTINT_GUARDS`.
It is on by default only where the installation is hosted. Most plugins will never
register one.

What most plugins should do is mark their expensive views, so that a guard which budgets
by cost covers them without core naming them:

```python
from mutint_common.guard_registry import costly

@costly
def compare(request): ...

@costly('download')
def export(request): ...
```

Or in `urls.py`, which keeps the marks in one place: `re_path(r'^$', costly(views.compare),
name='compare')`. The kinds are `costly` for a page that takes real work to build,
`download` for a file, `api` for an answer meant for a program, and `free` for a request
that must never be counted, such as one chunk of an upload. A route fetched in many small
pieces, as the genome browser fetches an alignment, should stay unmarked.

The mark changes nothing about the view. A plugin's pages are also closed to search
engines unless the deployment's `crawlers` guard allows them; see
[Sign-in protection and crawlers](../using/sign-in-protection.md).
