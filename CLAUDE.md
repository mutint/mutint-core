# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

MutInt is a Django web application for the mutations found by sequencing evolved microbial
populations -- adaptive laboratory evolution (ALE) experiments analysed with breseq, most
often. `requirements.txt` pins the Django version; check it rather than any sentence here.

It stores each experiment's reference genome, populations and samples, imports the mutations
called in each (breseq `.gd`, VCF), annotates them against the reference, and provides the
pages to compare, curate and export them.

**Python is 3.13 and PostgreSQL is the only backend**, both provisioned by the entry script
rather than taken from the host: Django 6.1 requires Python 3.12+ and a current macOS ships
3.9. See **The database** in the suite `CLAUDE.md` for the whole design, including why running
anything outside `./mutint` will not find the database.

### Role of this repo

`mutint-core` serves two purposes:

1. **Standalone app** — run directly from this repo for a self-contained MutInt instance (`./mutint start`, with its own PostgreSQL under `env/`).
2. **Git submodule** — embedded in an assembled project (e.g. `mutint`) that adds custom Django apps without modifying mutint-core. The assembled project provides its own `config/` package (settings, URLs, wsgi) and uses helpers from `mutint_common` to inherit core settings and URL patterns:
   - `mutint_common.base_settings.get_base_settings()` — returns all core settings as a dict
   - `mutint_common.urls.get_core_urlpatterns()` — returns all core URL patterns

See `docs/assembling/` (built by `./mutint docs`) for the full assembly guide.

## Commands

**Local dev setup** (nothing to install on the host):
```bash
./mutint start             # first run: auto-creates a venv at env/main and installs
                          #   requirements, then re-execs under it; runs migrations,
                          #   creates admin user, opens browser, starts server
./mutint install           # (re)install deps into env/main without starting the server
```

`./mutint` bootstraps its own virtualenv at `env/main/` (sentinel `env/main/.installed`)
and re-execs under `env/main/bin/python` — no manual `python -m venv` / `activate` needed.
This mirrors mutint's `./mutint` entry script. `env/` is git-ignored.

**The script is byte-identical to `mutint/mutint` and `aledb/aledb`**, and
`mutint_common/tests/test_entry_script.py` both runs it (against a scratch project, as a
subprocess) and asserts the other two copies match wherever the suite is checked out beside
this repo. Edit here and copy; the test says which copy drifted. On `start` it reads
`.gitmodules` twice -- at the top, and again after applying a staged update -- because an
update can add a component whose `tools.txt` and `requirements.txt` the first read cannot
know about.

**Run all tests**:
```bash
./mutint test
```

**Run a single test**:
```bash
./mutint test mutint_import.tests.test_sample_names.UnderscoreTripleTestCase
```

**Coverage** (`coverage` is not in `requirements.txt`; install it into the venv first):
```bash
env/main/bin/pip install coverage && env/main/bin/coverage run ./mutint test && env/main/bin/coverage report
```

### Testing notes

**The suite takes about three minutes**: 157s standalone, 188s assembled, on PostgreSQL 18 under
Python 3.13. Startup is a couple of seconds; the tests are the rest. Per app it runs from 1.9s
(`mutint_stats`, 32 tests) to 96s (`mutint_experiment`, 416) -- that one app is two thirds of
the whole run, and inside it `test_access_views` (57s) and `test_groups` (34s) are 90 of its
96: both call `User.set_password` per user in `setUp`, and the default PBKDF2 hasher costs a
few tenths of a second every time. A test-only `PASSWORD_HASHERS` override is the usual answer
if it ever becomes worth fixing. The test database is `test_<name>` on the cluster the entry
script starts under `env/`, created and dropped per run.

**Tests refuse to run against a database this checkout does not manage.** `base_settings`
raises `ImproperlyConfigured` unless `MUTINT_DB_MANAGED=1` (which only the entry script sets)
or `MUTINT_ALLOW_REMOTE_TESTS=1`: the suite creates and drops a real database on whatever
server is configured, and that server could be a deployment's.

**A full run outlasts a two-minute command timeout**, which is the first thing to suspect when
a run appears to die near the end having printed nothing. Give it a longer timeout, or run one
app at a time -- everything except `mutint_experiment` finishes in under half a minute.

**If a test run appears to hang, that aside, it is almost certainly not the tests.** Two
things cause it:

1. *Chaining the run onto slow setup.* `patch files && migrate && ./mutint test` can blow a
   command timeout in the earlier steps, and the run looks stuck when it never really started.
   Run `./mutint test` as its own command.
2. *Killing your own shell.* `ps aux | grep "[z]sh -c source" | xargs kill` matches the wrapper
   of the command currently running it, so it kills itself and exits 144. If you want to clear
   a genuinely orphaned run, match on the Python process (`pkill -f "django test"`) instead.

**Baseline: 4096 run, 0 failures** standalone (2026-12-31); **4936** assembled (2026-12-27). Count from one
run, CI's or your own: adding up parts run in separate processes counts a test class twice where
one test module imports it from another.
The suite is green; treat *any* failure as yours. **Re-measure rather than adjusting these by
what you think you added**: every figure here that was arithmetic instead of a run was later
found wrong.

**An assembled project's venv needs the genomediff pin too.** The entry script re-runs pip
when `requirements.txt` changes, but every commit of that package reports itself as `0.4.2`,
so if pip still says it is satisfied after a SHA bump, use the `--force-reinstall` line from
`requirements.txt` against `mutint/env/main/bin/pip` -- or the suite runs green against the
wrong package.

**A bare `test` runs the installed first-party apps, not whatever discovery finds.**
`mutint_common/test_runner.py` substitutes them when no labels are given. Standalone this
changes nothing; in an assembled project it is the difference between running the suite and
not: unittest discovery walks the working directory, and an assembled project's code lives in
submodule directories named `mutint-core`, `mutint-compare` and so on, which can never be
Python packages. Giving a submodule root an `__init__.py` would not help either -- every app
would then be importable by two dotted paths at once, and `mutint_sample.models` and
`mutint_core.mutint_sample.models` are two module objects, which means two sets of model
classes. The app set comes from `about_registry.first_party_app_configs()`, the same
predicate the About page inventories with, so "which apps are ours" is stated once.

**Core's tests must not assert on what is *absent* from a shared registry.** Nav entries,
About sections and export types are contributed by whatever is installed, so
`assertNotIn("Compare", nav_labels)` is a statement about the install set, not about core —
it passes standalone and fails the moment a plugin is added. Assert core's own registrations,
and leave a plugin's to the plugin; the About test counts entries per *checkout*, which is
the invariant it means.

### Gotchas when writing tests

- **`find_user()` prompts on stdin.** Anything reaching `try_creating_project` with an owner
  name that matches no `User` raises `EOFError` under the test runner. Create the `User` first,
  or use `gd_import.prepare_experiment_by_id`, which never resolves one.
- **`Project.objects.create()` is enough.** `effective_role` reads `Project.user` directly, so
  the owner can open the project with no grant row. Call `set_primary_owner(project, user)`
  when you want the grant row as well — it is what the create view, the CLI importer and
  `load_example` all use.
- **Access is explicit; staff have no blanket read.** A test that gives someone
  `is_staff=True` and expects them to see a project is asserting behavior that is gone.
- **A `tests/` directory with no `__init__.py` is not run at all, and says nothing.** A bare
  `./mutint test` runs *app labels* (see above), and label discovery cannot descend into a
  directory that is not a package; naming the module explicitly
  (`./mutint test mutint_dashboard.tests.test_x`) works fine, which is what makes it invisible
  when writing a new test. The symptom is not a failure but a total that is quietly short;
  `./mutint test <app_label>` reporting `Found 0 test(s)` for an app that plainly has tests is
  the tell.
- **Override the store.** Anything touching `MUTINT_STORE_DIR` needs
  `override_settings(MUTINT_STORE_DIR=tempfile.mkdtemp())`, or tests write into the repo.
- **Template content outside a `{% block %}` is silently discarded** in a child template. A
  `<script>` appended after `{% endblock %}` never renders and no error is raised — assert on
  the rendered HTML rather than trusting the file.
- **A soft-deleted row is still in `objects`.** `objects` is deliberately unfiltered; assert
  through `mutint_experiment.models.live()` or the list helpers when checking visibility.

**Django management commands** (local):
```bash
./mutint shell
./mutint makemigrations && ./mutint migrate
./mutint import path1 path2   # import breseq folders, .gd files and reference genomes
./mutint delete 4 20 19       # delete experiments by ID
./mutint collectstatic
./mutint ncbi_accessions --list            # which contigs are confirmed NCBI records
./mutint ncbi_accessions 4 --seq-id NC_000913 --accession NC_000913.3
```

An accession is normally recorded in the web UI instead -- on an experiment's **Reference**
page, or automatically when the reference was imported from an accession in the first place
(see **An accession can be an input, not only a claim**). The command is for bulk work and for
a deployment being set up from a shell.

Migrations are tracked in version control. Commit the files generated by
`./mutint makemigrations` alongside the model changes that produced them.

**There is no Docker in this repo**: no compose file, Dockerfile or Procfile. See
**Infrastructure (production)** below.

## Architecture

### breseq is set in italics

Wherever a page names *breseq* it is `<i>breseq</i>`, the way its own documentation writes it,
in every component's templates. Text that reaches a page as data rather than as template prose
-- a registry's label (Run *breseq*), a job's title, an error a task stored -- goes through
`mutint_common/typography.py`: `italicize(text)` escapes it and then wraps the name, `{{ x|italicize }}` is
the same as a template **builtin** (no `{% load %}`, so plugins have it too), and
`window.mutintItalicize` (`js/mutint_typography.js`, loaded from `base.html`) is the browser's
half, assigned to `innerHTML` where a page would otherwise set `textContent`. It is applied
where generic labels are drawn -- tab strips, nav entries, the page header's `page`, sample
links, storage kinds, job lists, the Import page's messages -- so a new label naming *breseq*
needs nothing. Safe text passes untouched, because a name inside an attribute must not grow
a tag. Where markup cannot go -- `<title>`, a tooltip, an `<option>`, a sweetalert confirm, a
log or a CSV -- the name stays upright. Inside text that is already italic (the
Overviews' footnotes) it stays as it is, since italic within italic reads as
nothing.

### So are species names

Two filters, both builtins, because there are two kinds of text. **`italicize_organism` is for
text that is an organism's name**: genus, species and subspecies italic, strain upright, a virus
left alone. The browser has `window.mutintOrganismHtml`, and `mutintOrganismParts` for an SVG;
a test holds the two patterns equal. **`italicize_names` is for text a person typed**, a
project's or an experiment's name or description. It marks only the organisms this installation
has experiments on, as "Escherichia coli", "E. coli", "E.coli" or the genus, since a guess
would slant ordinary words. It reads them once a request (`mutint_import/organism.py`), and
paper titles use the same names. The Overview's script works its own out from the
experiments it was given: the page must not list organisms the reader cannot open.

### The mutation glyphs are shared

`mutint_common/glyphs.py` says which of twelve shapes a mutation is drawn as --
`glyph_for(mutation_type, snp_type, mutation_category, size_change)`, reading the promoted
columns and never a display string -- and `mutint_common/templates/glyphs/sprite.html` is the
`<symbol id="glyph-<name>">` sprite a page includes once and draws from with `<use>`. The
symbols carry no paint; the referencing element decides. `GLYPHS` is the legend's order and
`mutint_common/tests/test_glyphs.py` asserts every name has a symbol. They were
mutint-recurrent's until mutint-genome drew the same shapes on its rings; plugins do not
import each other, which is what put them here. `SHADES` is here too, beside the glyphs it is
drawn with, although the shade rule -- what a mutation does to a gene -- is recurrent's own.

### Every SVG export has a PNG beside it

`js/svg_png.js` (`window.mutintSvgToPng(svgText, filename)`) is loaded from `base.html`, so
core's pages and every plugin's have it with nothing to include. It rasterises **the very text
the SVG download writes**, so the two files cannot disagree, and no page draws a PNG of its own.
It uses mutint-phylogeny's size rule: the longer side is aimed at 1400 px, never shrunk below
actual size. It is then capped at 16 000 px a side and 16 million px in all, because Safari
refuses a larger canvas and a whole mutation matrix can be one. The background is white,
since a PNG keeps transparency.

Offered on Counts, the mutation matrix's Export tab (*Graphical table (PNG)*, a remembered
`format` choice), and in mutint-recurrent (table, count plots, each gene plot) and
mutint-genome. mutint-phylogeny had its own PNG first and keeps it, since it also follows the
on-screen zoom. **An SVG export added later should offer PNG through this helper.**

### Counts: an experiment's mutations by kind

`/counts/` (`mutint_stats`, nav entry **Counts**) draws one horizontal bar per sample or per
population, stacked by kind of mutation, in raw counts only. `mutint_stats/counts.py` is the
derivation and `experiment_counts(experiment, view_filter)` the whole of it:

- **Ancestor subtracted.** Samples come from `get_ordered_sample_queryset` and calls from
  `calls_for_samples`, `present=True` only.
- **The reader's filter applies**, through `filtered_mutation_call_queryset` and
  `gene_is_filtered`. Unlike `/stats`, this page reads rows, so it filters like one.
- **A population counts distinct mutations.** It takes the union of its samples' mutation
  ids, so one mutation at five time points is one.
- **The kind is recurrent's category**: `bar_category(glyph_for(...))`.
  `size_change` reads the GenomeDiff record by its JSON path in `supplemental_data`, since
  `Mutation.genome_diff` is a property and `values_list` cannot name it. "Inactivating"
  means `genes_inactivated` names some gene.
- **Each bar carries `population`, `treatment`, `time_point`, `palette` and
  `treatment_palette`.** These are the mutation matrix's palette indexes for the same
  sample. The page colours names and orders rows from them in the browser.

**The categories and the drawer are shared with mutint-recurrent's Count plots, which is why
they are here.** `BAR_CATEGORIES`, `bar_category`, `count_categories_payload` and
`count_legend` sit in `mutint_common/glyphs.py`, which recurrent re-exports.
`js/count_bars.js` (`window.mutintCountBars`) draws both pages' horizontal SVG:

- `axis` is `count` or `percent`; this page passes `count` only;
- `hatch`;
- per-bar `color` and `groupStart`;
- `legend`, for files;
- `serialize` writes the XML declaration and puts Arial first.

**The colour menu shares Compare's key**, `mutation_matrix.color.<experiment>`, so colouring
by treatment on either page holds on both. The view embeds that preference beside its own
`counts.*` keys. `counts.order` is population then timepoint (the server's order), timepoint
then population, or -- only when some sample carries a treatment -- either led by the
treatment. Each is a stable sort on the server's order, so ties keep population order, and
samples of one population at one timepoint go by name, compared in the browser (`compareTied`).
Lumped by population the script rebuilds the menu without the timepoint orders, folding each
into the one it equals, and keeps the reader's by-sample choice for the switch back. It
rebuilds rather than hides because Safari ignores `hidden` on an `<option>`.


Migration numbers cited below (`mutint_sample.0010` and the like) predate the migration
collapses of September 2026 and no longer name files; read them as history. The history has
been thrown away and regenerated twice, so **no migration this file names still exists** --
what is left is one initial migration per app (two where a circular foreign key forces the
split), and the data steps are gone with the databases they were written for. Cite the rule a
migration established, never the file.

### The shell's two widths

Neither the sidebar nor the content box has a fixed width, and neither should get one back.

- `.sidebar` is `width: max-content` when open (set inline in `base.html`, and by
  `toggle_sidebar`), so it is as wide as its widest entry plus the 15px `.nav > li > a` padding
  either side. `max-width: 17vw` keeps a long experiment
  name from pushing the page over; `overflow-x: hidden` trims it instead. Collapsed, the inline
  width is cleared and `.sidebar`'s `width: 0` is what remains.
- `#mutint-content` is `display: flow-root` and fills whatever is left beside the sidebar and the
  collapse strip. With the sidebar sized to its own content, any fixed width would be wrong by
  a different amount at every window size.

`flow-root` rather than `overflow: hidden`: both establish the block formatting context that
stops the box sliding under the floats, but `hidden` would clip a menu that opens past the edge
-- the genome browser's sample menu is one.

**The title and the page's content share one left edge, at `#mutint-content`'s 25px padding.**
Two things push against that, in opposite directions:

- The header block sits in a Bootstrap `.col-lg-12`, and a grid column carries a 15px gutter
  each side -- so the title alone stood 15px further in.
- A `.row` placed straight into `#mutint-content` bleeds 15px *out*, because its -15px margins
  are meant to be cancelled by the 15px padding of a `.container`, and this box is not one --
  it has 25px of its own. Most pages use `.row` as a plain wrapper round a form or a table,
  so their content sat left of the title while the edit pages, which use no row, sat flush.
  The Import data page manages the same trick one level up with a bare `.col-lg-8`.

`common.css` flattens the gutters that have nothing to cancel them: the header's column, a
row that is a direct child, and a column used outside a row. A genuine multi-column row keeps
its inter-column gutters -- only the outermost edges go -- so the Overview page's three panels
still breathe.

**The paginate control lays its buttons out with flex, not floats.** Bootstrap 3 builds
`.pagination` as an inline-block `ul` whose `li`s are `display: inline` and whose `a`s are
floated, and the shrink-to-fit width that gives the `ul` comes out one button short -- so
"Last" wraps to a second line at any window width. It is not a width problem;
`display: inline-flex` on the `ul` sizes the row to its contents and takes the float
arithmetic out of it.

**That `display: flow-root` is set inline in `base.html`, not in `common.css`, and must stay
there.** It is the whole of what keeps the content box off the sidebar, so a browser holding a
cached older copy of `common.css` would render every page with the header on top of the
sidebar. Layout this load-bearing ships with the markup that assumes it.

For the same reason mutint-core's own CSS and JS are linked with `?v={{ asset_version }}`:
the version plus a short digest of every installed component's git revision
(`util.get_asset_version`, computed once per process; the bare version where no `.git` is
present). A release changes every one of those URLs, and so does any commit -- which matters
because the Development channel follows `main` without a version bump, and a browser that
kept `mutation_matrix.js` from the previous commit under the same URL drew new rows with old
code. `mutint_version` stays for prose: the About page says which mutint-core this is.
Third-party assets are already versioned in their paths.

`common.css` also trims the header block on every page: `.page-header`'s 40px top margin (and
the `h2`'s own, which collapses through it, since `.page-header` has no top padding or border),
its padding and margin below, and the empty `<h2>{{ error }}</h2>` slot in `base.html`, which
has no height but still contributes Bootstrap's 20px `h2` margin. That leaves 25px above the
title -- the same padding the page has at its foot -- and 16px below the header. `:empty` rather
than hiding the error heading outright, so a real error still shows.

**A row of standalone buttons carries `.btn-row`.** The shared `.btn + .btn { margin-left }`
rule spaces buttons sideways and knows nothing about wrapping, so on a narrow window the
Overview's sixth button dropped to a second line flush against the first -- inline-blocks have
no vertical margin. `.btn-row` is a flex row with a 5px gap on both axes, and it is the rule for
every row of buttons that is not a `.btn-group`: the Overview's actions, the list pages' "+ New"
and Delete, a form's Save / Cancel. Anything that should sit *under* the row (an error line)
goes after the row's `</div>`, not inside it, or flex puts it on the same line.

**A table that scrolls in a box of its own is sized by one rule.** The list tables
(`.mutint-scroll-table`), the Samples table (`.sb-scroll`), the mutation matrix
(`.mutation-matrix-scroll`) and any box a plugin marks `mutint-scroll-box` (mutint-recurrent's
table) are sized by `js/scroll_box.js`, loaded from `base.html`: the box ends where its content
column ends, so it keeps a constant distance from the bottom of the window, and is never
shorter than 240px, past which the page scrolls. It runs when the window or the body changes
size and when a DataTable draws; `window.mutintScrollBoxes.size()` is for a page that has just
shown a hidden box. The scrollbars are the browser's own. Every box but the matrix's, whose
foot is the window's edge, ends in a grey line.

Menus that run as long as the experiment has samples carry `.mutint-menu`, which is only
`max-height` and `overflow-y`: Bootstrap's `.dropdown-menu` already gives these menus everything
else they share with the Metadata page's column menu.

**A list whose highlight is its selection carries `.mutint-select-list` as well**, and
`mutint_common/staticfiles/js/mutint_select_list.js` drives every one of them -- the genome
browser's sample menu, the Copy and Add tabs' target menus, and the Edit page's sample
list. `active`
on the `<li>` is the selection; there is no checkbox anywhere to hold a second opinion about it.
The gestures are the ones a list normally has: plain click selects only that row, ctrl/cmd
toggles one, shift takes the range from the anchor, ctrl/cmd+shift adds a range.

**`{toggle: true}` is the other mode, for the dropdowns.** There every click toggles the
row it lands on and shift adds a range -- a list of checkboxes rather than a selection. The
distinction is whether the rows are independent and whether the list is in view: Edit's list
sits open beside its form and chooses *a* set of samples, where "only this one" is a useful
gesture, while each row of the browser's menu is a BAM that is either loaded or not, and a
plain click that unloaded every other sample would cost reloading each by hand. The Copy
tab's **Copy to** and the Add tab's **Add to** menus are the browser's shape for a different
reason: they live in a dropdown, where the rest of the selection is out of sight when a plain
click would silently replace it.

**Copy's and Add's targets are a dropdown, not a column.** The dropdown sits in the button
row with Select none / Select all beside it and the count in its own button (`controls:
null`), so the table or the form has the page's width. On Copy that is what keeps the table
-- as wide as its gene lists -- from running underneath a list beside it; on Add it is the
same control as Copy's, for the same choice.

**A checkbox in a table cell answers a click anywhere in its cell.** Two kinds sit in the
same columns: the Select extension *draws* a row's box and selects on a click anywhere in
that cell, while a real `<input type="checkbox">` -- every header select-all, the curate
grid's row boxes, the sharing and samples tables -- took a click on its own 13px and nowhere
else, so a click a few pixels off it did nothing (measured: 4px off a drawn box toggled, 3px
off a real one did not). One delegated handler in `mutint_crud.js` clicks the checkbox when
a cell whose only control is that one checkbox is clicked; clicks on the box itself, on a
link, button, label or field, or in a cell with more than one control, are left alone.

Two things the CSS has to do that are easy to miss -- `user-select: none`, or shift-click drags a text
selection across the rows it is selecting; and the fill written on `> li.active > a` rather than
on the `<li>`, for the reason in the next paragraph.

**That reason is a rule about `.active`.** Bootstrap puts `active` on a selected nav tab, a
selected dropdown row and the current sidebar entry, so a bare `.active { background-color }`
rule paints behind all of them -- and on a nav tab, whose `<a>` has `margin-right: 2px` and no
bottom border, the fill shows as a stray edge. `common.css`'s carousel rule is `.dot.active`
for that reason; never write a bare `.active` selector.

**The gap from the column beside it is on the column, not on the list.** These pages lay a
form or a table beside the sample list as two bare `col-lg-*` under `#mutint-content`, and the
rule a few paragraphs up zeroes a bare column's gutter so its content lines up with the page
title -- which leaves the list touching the form, measured at 0px. The column carrying the list
puts 30px back on its left, which is what Bootstrap puts between two columns anyway. Doing it on
the list instead would indent it away from whatever else the column holds.

The two dropdowns get their row box and fill from Bootstrap; Add and Edit's lists are not
dropdowns, and cannot borrow `.dropdown-menu` to get them -- `position: absolute; display:
none` comes with it. So `.mutint-select-list` writes both out to match. `select_list.html` in
`mutint_common/templates/` is the markup those two share; the dropdowns write their own rows,
the browser's because they carry a track's URLs and a mutant flag.

### The account pages, and the sidebar block that reaches them

Login, logout and changing a password. The routes are `mutint_common/account_urls.py` and the
templates `mutint_common/templates/accounts/`, shared by both auth apps -- see **Auth slot**
below for why they are not in the slot.

**`registration/` is a template namespace `django.contrib.admin` owns, and this is the trap to
know.** Django's `PasswordChangeView` defaults to `registration/password_change_form.html`, and
admin ships a file at exactly that path -- along with `password_change_done.html`,
`logged_out.html` and the four `password_reset_*` ones. `django.contrib.admin` is **first** in
INSTALLED_APPS, so with `APP_DIRS=True` its copy wins over any app registered later, whatever
that app intended. The failure is not an error: the page renders, correctly, in admin's chrome.
Every template here is therefore named `accounts/...` and passed explicitly as `template_name=`,
which sidesteps the race rather than depending on app order. `test_accounts` asserts
`assertTemplateNotUsed('registration/password_change_form.html')` as the tripwire.

**`PasswordChangeView.success_url` must be given, and its default fails only on success.** The
default is `reverse_lazy("password_change_done")` -- *un-namespaced* -- and these patterns are
included under `namespace='accounts'`, so left alone it raises `NoReverseMatch` after the new
password has already been saved. The test follows the redirect through rather than asserting a
302, because a test that stops at the 302 passes straight through this.

**The validators reach the page for free, and the page has to say so.**
`AUTH_PASSWORD_VALIDATORS` is configured with all four of Django's and the length minimum raised
to **9**; `PasswordChangeForm.clean_new_password2` calls `validate_password`, so nothing here
implements any of it. But `validate_password` runs *only* from a Django auth form, which until
now meant the admin page ordinary users were bounced from -- so this is the first place an
ordinary user meets those rules at all. Because the fields are hand-written, as every form in
this repo is, `{{ form.new_password1.help_text }}` has to be rendered deliberately or the rules
reach people only as a rejection. It needs `|safe` (Django builds a `<ul>`) and a `<div>` rather
than the `<small>` the rest of the repo uses for `help-block`, since a `<ul>` may not sit inside
a `<small>`.

**Hand-written fields are checked against the form.** The house style is markup, not rendered
Django forms, and its one hole is that a renamed field or a deleted input yields a form that
silently fails validation forever. `test_accounts.HandWrittenFieldsTestCase` compares the
`name=` attributes the rendered page posts against `set(PasswordChangeForm(user).fields)` and
`set(AuthenticationForm().fields)`.

**The login page follows the house shape** (`group/new.html`'s): Bootstrap 3 classes,
`form-group` spacing, and `{{ form.errors }}` rendered, so a wrong password says so. A test
names the Bootstrap 4 classes it must not carry, because "it looks like every other page" is a
claim that rots quietly.

**Change Email is the one account page Django does not ship**, at `/accounts/email/`
(`mutint_common/account_views.py`), and it exists because a component now sends the address
on somebody's behalf: mutint-refsniff names it to NCBI with each BLAST search, and a `User`
made by `start.py` carries `admin@example.com` while one made in Django admin may carry
nothing. Signed-in only, redirecting to login as the password page does; saving re-renders
the page with a line rather than landing on a done page, because nothing about it needs
explaining afterwards.

**A local install signs itself in.** `mutint_common/auto_login.py` is a middleware directly
after `AuthenticationMiddleware`: an anonymous **GET or HEAD** from **loopback**, while
`MUTINT_AUTO_LOGIN` is on (the default; ALEdb sets it False) and there is **exactly one user
and it is a superuser**, is signed in as that user and the request carries on. Counting is
the whole switch -- a second account made in Django admin turns it off, no username or
password is checked -- and it is what makes the `admin` / `admin` that `start` creates a
password nobody types until they log out. Three things about it are easy to lose:

- **GET only, because `auth.login` rotates the CSRF token** and `CsrfViewMiddleware` checks
  a POST in `process_view`, after every middleware's pre-phase: a POST signed in here would
  fail its own check.
- **Logout has to stick, or the button lands you straight back in.** The logout route is
  `DecliningLogoutView`, Django's with one key left in the fresh session `auth.logout`
  creates; the middleware honours it. Sessions expire at browser close, so the next visit
  signs in again.
- **The test runner turns it off for the whole suite** (`MutintTestRunner`), because the
  test client's `REMOTE_ADDR` is loopback and a test with one superuser probing a page
  anonymously would silently become a signed-in superuser. `test_auto_login.py` turns it
  back on for itself, which is also why the real behaviour is checked by running `start`.

**The sidebar's account block is the shell's own, not a nav entry.** Two submenus at
the foot of the menu, under About, or **Login** in their place for an anonymous reader, all in
the logo's orange (`--mutint-user`, openers and entries alike): **User: \<name\>**, holding
what is about your own account -- Logout, Change Password, Change Email -- and under it
**Manage**, holding Jobs, Groups and -- for a superuser -- Update and Django admin. It is written into
`base.html` rather than registered, because `nav_registry`'s one per-user gate --
`requires_edit`, write access to the selected experiment's project -- is not the question any
of these asks, and `base.html` already has `user`. A `visible_to=` predicate for one entry
would be a mechanism with a single producer; `requires_edit` exists only because Import
and Curate both wanted exactly the same gate.

**Groups belongs here rather than in `MAIN_SECTION`**: what `/group/` lists is
`visible_groups(user)` -- the groups you own or belong to, the way this is the password *you*
change -- and a registered entry would render for anonymous visitors too, who can see none.

**Each half collapses behind its opener, and the mechanism is metisMenu's, not ours.** A nested
`<ul class="nav nav-second-level">` inside the opener's `<li>` is sb-admin-2's own sidebar
submenu shape, and `sb-admin-2.min.js` already calls `$("#side-menu").metisMenu()` -- so the
collapsing, the `active` class that flips the chevron (`.sidebar .active > a > .fa.arrow`) and
the 37px indent on the nested links are all borrowed. A hand-rolled toggle setting `hidden`
beside a plugin that sets `collapse` on the same `<ul>` is two mechanisms with one opinion
each, which is what the comment in `base.html` warns against.

Three consequences worth knowing before moving anything in that block:

- **The markup renders open and the plugin closes it**, so a reader with no JavaScript gets the
  sidebar as it was before there was a toggle. Marking it `hidden` in the template would leave
  such a reader looking at a name that does nothing, with Logout behind it.
- **`sb-admin-2.min.js` opens the block when you are on one of its pages**, by walking up from
  the link whose href matches the location and adding `in`. Nothing here arranges that.
- **Each `<ul>` must stay inside its opener's `<li>`.** metisMenu binds `li:has(ul) > a`; move
  one into a second `<li>` and every link still renders while the mechanism silently stops
  applying. `test_accounts._submenu` is what notices, for both halves. metisMenu also opens
  one submenu at a time, so opening Manage closes User and back.

**The admin link is gated on `is_superuser`, not `is_staff`, and the difference is not
pedantic.** Django's admin admits anyone with `is_staff`, so a staff gate would be the one that
matches who gets in -- but the retired `load_projects` importer created every user with
`is_staff=True`, so on a real deployment that is nearly everybody, most of whom would land in
an admin with nothing in it. There is a test for the staff case specifically.

**Change Password is the local page, never `/admin/password_change/`**: that one is wrapped in
`AdminSite.admin_view` and bounces every non-staff user to the admin login.

**The entries are sized like every other row in the sidebar**, and nothing in `common.css`
sizes them: they carried Bootstrap's `.small` -- 85%, so 11.9px against the sidebar's 14px --
and were the only rows rendered at a size of their own. The Logout `<button>` needs no rule
for it either, because normalize gives a button `font: inherit`.
`test_accounts.test_the_entries_are_sized_like_every_other_sidebar_row` asserts the class's
absence, which is the whole of the mechanism.

### The selected project and experiment are rows, not nav entries

Two bolded rows name what a request has selected, both under the **Experiments** entry: the
**project**, and under it the **experiment**, heading its own pages.
They are the third thing in this sidebar that `nav_registry` does not produce, after the brand
and the account block, and for a reason of the same kind -- a name a request happens to have
selected is not something an app can register in `ready()`.

**A project is purple and an experiment is green, everywhere one is named.** The two are
the logo's colors, defined once as `--mutint-project` (`#7c4bd3`) and `--mutint-experiment`
(`#2f9e5f`) on `:root` in `common.css` -- the first custom properties there, beside
`--mutint-user` (`#d18b1e`), the logo's orange, which only the account block
wears -- and worn
through two classes, `mutint-project-name` and `mutint-experiment-name`: by the sidebar's
selection (`li.mutint-sidebar-project` and `li.mutint-sidebar-experiment`, so the pages read
as belonging to the experiment named above them), by the page header, by the button bar
under it (Overview and the experiment's pages, the sidebar's green block laid flat), by the
name links on the Projects and Experiments lists and the Project detail page, by the
`Project:` / `Sharing:` / `Designate ancestor:` headings, and by the places a page names the
experiment in prose (Import, the breseq launcher, a job's log and the Jobs list).

**The page header is one include, `experiment_header.html`**: project linked, experiment,
then `page`, the three joined by a light `»` as a path reads -- a view's `template_header` or a literal -- with `name` overriding
`experiment_name` for a template that carries the experiment as an object, and `project_id`
and `project_name` passed explicitly where `experiment_context()` did not supply them
(mutint-breseq's and mutint-refsniff's pages). It was eighteen copies of the line, with three
separators between them and three pages that passed a `template_header` the line never
showed; `base.html`'s default now renders it only with an `experiment_id`, so the 404 page no
longer carries `<a href="/project/"></a>: `. A plugin page uses the include rather than
spelling the line. The experiment's row and pages and the whole block reads as what this page is about rather than
as more places to go. The pages carry `mutint-sidebar-page` as well and are indented as the
account block's entries are (37px, sb-admin-2's second level). The current page's row -- the link sb-admin-2
marks `active` -- takes a pale wash of its own color in place of the theme's `#eee`; hover
stays the grey gradient everywhere. This was two blue tints on the `<li>`s and a `↳` before
the experiment's name, and both went: a tinted block read as a highlight and the arrow as
clutter, where one secondary color and one indent say the same.

**`register_nav_item(key=...)` is how the shell says which entry the selection goes under**,
and the project row, the experiment row and the experiment's pages are all drawn inside that
one splice. Experiments is last in `MAIN_SECTION` today, but drawing the pages after the loop
would let any later `MAIN_SECTION` entry land between an experiment and its pages. A key the
owning app supplies survives a URL change, which matching on `/experiment/` would not, and
`key` is already this codebase's idiom for entry identity -- `import_tab_registry`. It is
identity, not ordering and not behaviour: there is still no `order=` and no `visible_to=`.
`test_nav_sections` asserts the key, because without it the `{% if %}` matches no entry and
the whole selection silently stops rendering everywhere.

**Both `project_id` and `project_name` come from the view.** `Experiment.experiment_context()`
supplies them on every experiment-scoped page, and `Project.project_context()` on the three
scoped to one project -- `project_detail`, `project_edit` and `project_access`, each **after**
its permission check, so a 403 body never names the project it refused. An experiment whose
`project` is null gets no project row rather than an empty one, and no arrow.

**These two rows wrap; every other entry does not.** `.sidebar .nav > li > a` is
`white-space: nowrap` and the sidebar is capped at 260px, so a long name was trimmed
mid-letter by `overflow-x: hidden` with nothing to say so. `.mutint-sidebar-selection` takes
`white-space: normal` and `overflow-wrap: break-word` instead. The distinction is whose text
it is: every other label is one this repo wrote and can keep short, and these two are the
reader's own.

### Branding: mutint-core has none

`/` is the project list, the sidebar carries no name or version, there is no icon upper-right,
and no institution is credited. A deployment adds its own through three seams, none of which
mutint-core knows the content of:

- `MUTINT_BRANDING` (`mutint_common/base_settings.py`) — `{'name', 'version', 'logo'}`, empty by
  default. `base.html` renders each only `{% if %}` it is set, so an unset value renders nothing
  rather than an empty element.
- `templates/home/splash.html` — `mutint_home.views.home` looks it up and falls back to
  `mutint_experiment.views.projects` on `TemplateDoesNotExist`. Rendered in place, not
  redirected, so `/` stays `/`.
- `templates/branding/footer.html` — the "hosted and maintained by…" footer, included by the
  Overview and About pages. Core ships it **empty**.

More generally, `TEMPLATES['DIRS']` now leads with the project's `templates/` dir and
`STATICFILES_DIRS` with its `staticfiles/`, so a deployment overrides any core template or asset
by path. The source dir is `staticfiles/`, not `static/` — `static/` is `STATIC_ROOT`, and
Django raises `ImproperlyConfigured` if it appears in `STATICFILES_DIRS`. The entry is also
omitted when the directory is absent, or every `./mutint check` reports `staticfiles.W004`.

**Three of those four are templates as well as settings**, and the reason is that a value
cannot express a layout. `branding/brand.html` is the sidebar brand and `branding/head.html`
is whatever a deployment puts in every page's `<head>`; both are overridden by writing a file
at the same path in the project's templates dir, exactly as `branding/footer.html` and
`home/splash.html` are. `MUTINT_BRANDING` keys are the common case -- `brand_logo`,
`brand_logo_alt`, `url` -- and the templates are for what the keys cannot say.

**`branding/head.html` exists because the favicon could not otherwise be changed.** It was
hardcoded to `img/fav.png`, and *the watermark uses that same file* -- so a deployment
shadowing it in its own `staticfiles/` would have restyled mutint-core's attribution to ALEdb
along with its own tab icon. The seam is what keeps those two apart, and there is a test that
replacing the head leaves the watermark alone.

**A `brand_logo` replaces the name and version rather than joining them.** A wordmark carries
the name already, and a version under a logo turns it into a status line -- the same argument
that took the version off the watermark. MutInt and ALEdb both do exactly this.

**`url` moves the brand's link, and `mutint_dashboard` notices.** That app registers no nav
entry precisely because the brand leads to the Overview; a deployment pointing the brand
elsewhere -- MutInt sends it to the source repository, ALEdb to its landing page -- would leave the Overview reachable
from nowhere. So it registers one **when `MUTINT_BRANDING` names a `url`**, which is
self-correcting in both directions rather than a rule somebody has to remember.

**The `Powered by ALEdb` watermark is not the deployment's identity** but mutint-core's
attribution, under the brand at the top of the sidebar, branded or not. It is on by default and
`MUTINT_BRANDING['powered_by_ALEdb'] = False` drops it; ALEdb does, because its own logo sits right
above and says the same thing. Icon and words
are one link to https://aledb.org/, in a new tab, muted in every state so it never reads as a
nav entry. **It carries no version**: a version there makes an attribution read as a status
line on every page. `./mutint version` and `/about` are where a version belongs,
and About gives every installed component's rather than the platform's alone.
`test_branding.test_the_watermark_carries_no_version` pins it.

**`navbar-brand` renders unbranded too, and links to `/overview`.** It is the only route to
the Overview -- `mutint_dashboard` registers no nav entry, because an inventory of the whole
installation is what clicking a site's own name asks for. Unbranded the element carries the
word **Overview**: the label of a link rather than a name this deployment has acquired. An
unbranded checkout that rendered no brand at all would leave the Overview reachable from
nowhere.

### Versioning

`mutint_common/version.py` is the single source of truth. Bump with `./mutint version --bump patch|minor|major`,
which rewrites that file and leaves the `git tag v<version>` to you.

`version` is a name Django reserves: `ManagementUtility.execute()` answers it with Django's own
version before app commands are ever consulted, so the management command alone is not enough.
`mutint_common/cli.py` dispatches it directly. Delete that branch and `./mutint version` silently
starts printing Django's version instead — `mutint_common/tests/test_version.py` goes through
`manage()` rather than `call_command` precisely to catch that.

**A migration becomes immutable the moment it is pushed to `main`, and not one second before.**
That is the whole of the release discipline, and `docs/contributing/releasing.md` is the
procedure. Prove a release by migrating a database built at the *previous* tag — a fresh
database cannot fail the way an operator's will.

**It used to say *ships in a tag*, and the update path is what changed it.** That rule allowed
tidying the history before tagging, on the premise that no database had applied a draft
migration. The **Development** channel follows `main`, so that premise is gone: a migration
pushed there is applied within a day, and regenerating it at release time would strand exactly
the people who help test. So the development history *is* the published history now, a release
adds no migration step, and folding anything already pushed means `squashmigrations` with
`replaces` — deleting the replaced files being a much later release. Nothing has needed it.

Two things enforce it rather than trusting the reader. `mutint_common/update.py` takes a
`pg_dump` before applying an update, and `start.py` refuses to migrate a database whose
`django_migrations` names a migration the checkout no longer ships -- `applied_migrations -
disk_migrations`, restricted to first-party apps, which is exactly the state a collapse
creates. That check earns its place because `migrate --run-syncdb` runs **unattended on every
`./mutint start`**, and `--run-syncdb` will cheerfully create tables for an app whose
`migrations/` directory vanished, leaving a database that looks fine until it does not.


### The page that updates this installation

`mutint_update` is `/update/`, and it is two things at once: an inventory of what is running,
and the one control that changes it. **It was called upgrading, everywhere, until September 2026**: `mutint_upgrade`, `/upgrade/`,
`mutint_common/upgrade.py`, `./mutint upgrade`, `MUTINT_UPGRADE_ENABLED` and
`data/upgrade.json`. All of it is *update* now, links to the old page included. Two things
survive the old name on purpose, each because breaking it would be silent rather than loud:
`MUTINT_UPGRADE_ENABLED` is still read when the new setting is absent, since a deployment
that turned the feature off must not find it back on; and `data/upgrade.json` is moved to
`data/update.json` on first read, since that file is where an installation's channel lives.

**The assembled project is the table's first row.** It has no Django app, so
`get_about_sections` cannot see it, and it is the repository an update is *of*.
`views._rows` prepends `about_registry.get_project_section`, named by
`update.repository_name` -- the same function that names it in the list of what an update
would move -- and versioned by `version.aggregator()`. Standalone mutint-core is its own
project and already has its row, so nothing is prepended there.

**Each row says when its revision was committed**, through the same `update.readable_time`
that describes the available version, so the two timestamps on the page cannot be written
differently. A hash says *which* commit and nothing about how old it is, and how old is the
question this page exists to answer -- on the Development channel `main` moves several times a
day, and a table of seven hashes cannot show that one component is a fortnight behind the rest.
`util.get_revision` carries the date now and is cached per directory, so the extra `git show`
costs nothing beyond the first render. `/about` has the field available and does not render it;
that page is prose about each component rather than a comparison across them.

**It never blocks on the network**, the posture `mutint_sample/ncbi.py` established: the page
renders from the stored verdict in `data/update.json`, and only the Check button reaches the
remote. `update.Unreachable` keeps "could not ask" distinct from "nothing newer", because a
reader told they are up to date when nobody managed to look is worse off than one shown an
error.

**What is offered is described, not merely named.** The page said `main is available.` and
nothing else -- not which commit, not when it was made, and not what installing it would do to
the components, which is most of what a version *is* here: a release is a commit of the
assembled project, and what that commit contains is a pinned SHA per component, which
`apply`'s `submodule update --init --recursive` then moves. (**All of it moves or none does**: when a component cannot be fetched, `apply` puts the
old version back whole.) So `update.describe` fetches the
target and reads its tree, `component_changes` diffs the gitlinks against HEAD, and
`summarize` composes one sentence naming the commit, its timestamp, how far ahead it is and
which components move.

Three things about that are deliberate:

- **It is best effort.** Everything beyond the ref and the SHA needs the target commit's own
  objects, so it fetches -- and a fetch that fails must leave the answer poorer rather than
  turn "there is a new version" into an error. Every field can be absent and the sentence
  shortens accordingly.
- **`^{commit}`, because a release tag is annotated.** `rev-parse v0.0.1` answers the tag
  object's SHA, which appears in no log and is not what an update moves to, and `show -s
  --format=%cI` on one prints its header -- the page said *dated tag v0.0.1* until this was
  peeled.
- **The sentence is composed on the server** and rendered as text by both the initial page and
  its poll, so the two cannot word it differently and neither has to escape a component name.
  `say()` builds nodes rather than concatenating HTML for the same reason.

**What a check found is a comparison, and moving the checkout voids it.** `available` means
*this ref is newer than the one you are on*, so the right-hand side of it changes the moment an
update is applied -- whichever ref was installed. `update.void_verdict` drops it, and every
path that moves the checkout calls it: `apply_staged` on success only (a failed update leaves
you where you were, and what you were offered is still on offer), `./mutint update`, and
`--adopt`. Without it the page went on describing a version this installation now *was* and
kept a live Install button for it, past the update and past every reload -- the green *Updated
to* banner sitting directly above the offer it had just satisfied.

`checked_at` goes with it, which looks like over-deletion and is the same rule: the page falls
back to *Up to date as of <time>* whenever there is a timestamp and no `available`, and after an
update that names a check which ran against the previous version. **Not checked yet** is what
is true, and it is the same refusal `Unreachable` exists for -- a reader told they are up to
date when nobody has looked is worse off than one told nobody has looked. A stored `error` is
about that same check and goes too; blockers are recomputed on every render and come back on
their own.

**A check forgets what the last update did, in the other direction.** `check()` drops
`last_result`, and the Check button's handler removes the *Updated to* banner as it starts.
Left in place, that banner survived the check and the update after it only reworded it, so
nothing on the page marked the new update as having happened. Removed, it is absent until an
update writes a new one, and then it appears.

**Install stages; it does not update.** The mechanism, the channels and the refusals all live
in `mutint_common/update.py` and are described under **Updating in place** in the suite
`CLAUDE.md`. What is worth knowing here is the endpoint's own guard: it refuses a `ref` that is
not the one the last check offered. Without it the endpoint takes an arbitrary string from a
form field and hands it to `git checkout` on the next launch, which is a much larger promise
than the page makes.

Both POSTs re-check `is_superuser` rather than trusting the page that offered them -- the gate
on a write endpoint is not the gate on the page it came from, the same rule `job_cancel` and
`ncbi_match` follow. The view is `update_page`, not `update`, because this module imports
`mutint_common.update` and a view of that name would rebind it; the URL is still `update`.

**A deployment can decline the whole thing** with `MUTINT_UPDATE_ENABLED = False`. The page
still renders -- the inventory is worth having either way -- and offers no buttons.

**Restart is the last step of an update, as a button.** Staging writes a request and the next
launch applies it, so finishing an update was always an instruction somebody had to follow.
`mutint_update/restart.py` does the same quit and the same start on their behalf, and these
things about it are load-bearing:

- **It is one click, *Restart to install updates*, and offered only when there is an update
  to install** -- one the last check found, or one already staged. Staging is only ever a step
  towards the restart that applies it, so where something can start MutInt again the button
  does both: it posts `update_install` unless `data-staged` says that is done, then
  `update_restart`. It sits right of *Check for updates*, green so it does not read as that
  button's twin, and is rendered hidden otherwise -- a permanently visible one reads as a
  general "restart the server", which is not what this page is for. Where nothing can relaunch
  MutInt the button is **Install update** instead, which stages, and the status box says to
  quit and start again. The **endpoint** stays willing either way, and that asymmetry is
  deliberate: `./mutint update` from a shell moves the checkout and leaves the running server
  on the old code, so restarting is a legitimate thing to ask for. What narrows is the offer,
  not the operation.
- **The staged sentence is the check's own.** `update.summarize(staged=True)` describes what
  is staged in the words that offered it, so the banner never names a branch; it renders in
  the status box under the channel menu and the buttons, with the list of what would move
  still beneath it.
- **A view cannot stop MutInt by stopping itself.** Under `runserver` the reloader parent and
  the child serving requests are two processes and views run in the child, so a view that
  exits is restarted a moment later by the reloader. `server_pid` tells them apart on
  `RUN_MAIN`, which Django sets in the child and nowhere else, and answers the parent -- or
  ourselves where `DEBUG` is false and there is no reloader at all.
- **The parent restarts itself in place, and nothing has to know what launched it.** The
  process `./mutint start` becomes -- the entry script `os.execv`s into the venv and keeps its
  pid -- owns the cluster, holds the terminal and is the reloader's parent. `start.py` calls
  `restart.arm()` on a first launch: a `SIGUSR1` handler that raises `SystemExit(0)` (the
  exit Ctrl-C produces; raised inside Django's reloader loop it unwinds `subprocess.run`,
  which kills the serving child on the way), an `atexit` hook that `execve`s a fresh
  `./mutint start` over the same pid when that signal was the reason, and
  `MUTINT_RESTART_ARMED=1` in the environment so the child can offer the button. The view
  writes the no-browser note, waits `RESPONSE_GRACE_SECONDS` for its response to leave, and
  signals `server_pid()`. So the button works from a terminal on WSL or Linux, from
  `MutInt.app` (whose captured pid is still the server's) and under systemd (`MainPID`
  unchanged) alike; the one copy with no button is one not started through `./mutint start`
  -- a bare `runserver`, a WSGI server -- and the endpoint says so with a 409.
- **`arm()` runs before the worker is spawned, and that order is load-bearing.** `atexit` is
  LIFO: the entry script registers the cluster's `stop_if_owned` first, `arm()` its exec hook
  second, `start.py` the worker hook last -- so on a requested restart the workers stop, the
  exec happens, and the cluster hook is never reached. The cluster stays up under the same
  owning pid, the new image's `_ensure_database()` finds a live owner (itself) and leaves it
  alone, and **`update.backup()` actually dumps** -- it dumps only from a running cluster,
  and a restart that stopped it first skipped the pre-update backup on every staged update
  while the docs said otherwise. On Ctrl-C the flag is unset, the hook returns, and the
  cluster hook runs as before. `test_start_command` pins the order.
- **The relaunch is decided at `arm()` time**: `env/python/bin/python3` where the entry script
  has provisioned one (what `Start MutInt.command` already prefers; the host `python3` the
  shebang names may be a stub), else the script through its shebang, with this launch's own
  arguments so `--port N` and `--workers N` survive. Its environment is this process's minus `RUN_MAIN`
  (the parent never has it; belt to that braces) and minus what the entry script exports
  about the cluster, which the exec'd entry script re-derives.

**This replaced a detached helper and a launcher-exported `MUTINT_RELAUNCH_COMMAND`**, which
only `MutInt.app` ever set, so from a terminal there was no button at all -- on the reasoning
that the shell which would relaunch MutInt was the one being killed. The premise was wrong:
the process to restart is the server's own parent and it can exec over itself. The helper
also had to `unset RUN_MAIN` before relaunching, because view code is the reloader's child
and `open` hands the child's environment on; a relaunch that inherited it skipped the whole
first-launch block -- no migrate, no workers -- on the one launch meant to apply an update.
The in-place design cannot meet that bug, and `test_restart.RelaunchHookTestCase` still
asserts the flag is absent from the exec'd environment.

The page polls **twice**: for the server to go down, then to come back. A poll that only asked
"is it back" would be answered yes by the server that has not stopped yet.

**And the restarted MutInt opens no browser**, which is what makes *"this page reloads when it
is back"* true rather than nearly true. `start.py` opens one at the site root on every launch --
right for somebody who double-clicked an icon, wrong here, because the person is already looking
at MutInt in a window that is polling for it. What they saw was that window navigate to the
dashboard, which is not a reload and not the page they pressed the button on.
`update.note_restart` leaves a note in the state file and `start.py` takes it once. A state
file rather than an environment variable because the note has to outlive the environment --
a relaunch that fails or is retried still finds it -- and **not**, as this said for a while,
because an environment variable could not reach that launch. It reaches it perfectly well,
which is the whole of the `RUN_MAIN` bug above. A note left by a restart that never happened
costs one browser window that does not open, on a launch where clicking the Dock icon opens
one.

Two traps in testing it, both found by it happening. `start.py` must **still migrate** on such a
launch -- applying a staged update is the whole point of the restart, and for a long time that
was written here and nothing enforced it; `test_start_command` does now. And a test that reaches
`request_restart` without patching `update.project_root` writes that note into *this
checkout's* `data/update.json`, where another test reads and clears it: an order-dependent
failure in a different test, with nothing pointing at the cause.

### Hosted mode: `serve`, and what it refuses

`./mutint serve` runs an installation for other people, where `start` runs it for the person
at the keyboard. `mutint_common/hosted.py` is the whole of what differs in settings,
`management/commands/serve.py` the command, and `docs/using/hosting.md` the guide with the
proxy's configuration and the systemd units.

**Hosted is a fact about a server, not about a repository**, so it is read from the
environment and never written in a project's `config/settings.py`: the same ALEdb checkout
runs under `start` on its operator's laptop and under `serve` on its server. `cli.manage()`
exports `MUTINT_HOSTED=1` for `serve` before settings load, picks the settings module without
`DEBUG = True` (`config.settings`, or `config.defaults` standalone), and makes the
installation a secret key of its own in `data/secret_key`. `base_settings` then lays
`hosted.settings_for()` over everything else, last.

**A server's own settings are `data/site.env`**, `KEY=value` lines read into the environment
by `cli.manage()` before settings import, the real environment winning. It reaches every
command the same way -- `serve`, `backup`, a worker -- which a systemd `Environment=` would
not, and no update touches `data/`. The database variables are the exception: the entry
script reads them before the venv exists.

What hosted mode decides:

- **HTTPS is assumed** (`MUTINT_HTTPS`, on): the redirect, HSTS for 30 days, secure cookies.
  `MUTINT_HTTPS=0` is for a private network and for trying `serve` on a laptop.
- **`MUTINT_TRUSTED_PROXIES`** (1 hosted, 0 otherwise) is how many reverse proxies stand in
  front. `hosted.client_address(request)` reads that many entries from the right of
  `X-Forwarded-For`, and above zero `X-Forwarded-Proto` is believed. **Anything that asks who
  a visitor is must call `client_address`**, never `REMOTE_ADDR`, which behind a proxy on the
  same machine is always loopback.
- **Automatic sign-in is off**, by `auto_login.enabled()` asking `hosted.is_hosted()` and not
  by the setting alone, since an assembled project's settings are applied after hosted
  mode's. Unhosted, `auto_login.is_loopback` also refuses any request carrying a proxy's
  forwarding header: a `start` put behind nginx would otherwise sign every visitor in as the
  admin, each of them arriving from 127.0.0.1.
- **Argon2 leads `PASSWORD_HASHERS`**; existing hashes verify and are upgraded at sign-in.
- **whitenoise serves `STATIC_ROOT`**, which `serve` fills with `collectstatic`, so a server
  with no proxy rule for `/static/` still has its stylesheets.

`SecurityMiddleware` and the clickjacking header are installed for everyone
(`hosted.add_middleware`), with `X_FRAME_OPTIONS = 'SAMEORIGIN'` because breseq's report is
shown in a frame of this site's own. A sandboxed frame is still same-origin for that header:
it compares URLs, not the frame's opaque origin.

**`hosted.check_hosted` is a system check that refuses to start** with debug on
(`mutint_common.E010`), the shared secret key (`E011`), or no public name in `ALLOWED_HOSTS`
(`E012`, set by `MUTINT_HOSTS`). Unhosted it reports nothing, and
`hosted.warn_if_exposed` says once a process when a request arrives from another machine.

**The process tree is `start`'s with gunicorn where the reloader's child was.** `serve`
subclasses `start`'s command for the migration guard, the migrate, the worker pool and
`restart.arm()`. gunicorn's master is a child and requests are served two processes down, so
`restart.server_pid()` reads `MUTINT_SERVER_PID`, which `serve` exports before spawning
anything; the Update page's Restart then execs a fresh `serve` over the same pid, cluster
kept up. gunicorn is run with `--no-control-socket`: from version 25 it opens
`~/.gunicorn/gunicorn.ctl` by default, one path for every installation of one account. It
makes no account and opens no browser. The entry script applies a staged update for `serve`
as it does for `start`.

**`./mutint security` and `/security/`** (Manage, superusers; `mutint_update.views`) print
`mutint_common/security_audit.findings()`: `ok`, `note`, `warn` or `fail` per line, `fail`
only when hosted, so on a desktop install the list reads as what `serve` would change. It
says which guards are on and the limits in force. The command exits non-zero on a `fail` and skips system checks, since it
reports the very problems they would refuse over.

**A reader who has chosen nothing costs no session row**, though `SESSION_SAVE_EVERY_REQUEST`
is on: Django does not save an empty session. `test_hosted.SessionRowTestCase` pins it. A
filter chosen in a URL does write one, so a crawler following filter links without cookies
makes a row a request; `clearsessions` runs at every `serve` start and nightly.

### Guards: what a hosted installation switches on

`mutint_common/guard_registry.py` is the seventeenth registry: a guard registers a `before`
(may answer in the view's place) or an `after` (adds to the response), `GuardMiddleware` runs
the ones that are on, and `MUTINT_GUARDS` says which. **Absent means "on when hosted"**, so a
desktop install runs none and `serve` runs all; `False` is off, `True` or a dict is on.
`MUTINT_GUARDS_OFF=a,b` in `data/site.env` sets names to `False`. A guard that raises is
logged and skipped: it is a net under each view's own permission check, and must fail open
to that check and not closed to a site nobody can reach. A third phase, `view`, runs in
`process_view`, where `request.mutint_cost` -- the view's `@costly` mark -- is known.
`docs/using/sign-in-protection.md`, `request-limits.md` and `kept-pages-and-traffic.md` are the guides. Core ships eight, connected from
`mutint_common/apps.py`:

**`login_lockout`** (`lockout.py`): 5 failures for a name in 15 minutes lock it for 15; 20
from an address in 60 block the address.

- **It acts in an authentication backend**, so Django admin's sign-in is covered with the
  page's. `LockoutBackend` is first in `AUTHENTICATION_BACKENDS` and raises
  `PermissionDenied` for a locked name; it authenticates nobody. It subclasses
  `ModelBackend` because a session made without a password check (`force_login`, the
  automatic sign-in) is filed under the *first* backend, which must be able to load the
  user back. `auto_login` names its backend because `login` will not choose between two.
- **Nothing stores a lock.** `SignInFailure` rows (`mutint_common`) are the only state and
  "locked" is computed from the newest `tries` of them, so unlocking is deleting rows and a
  lock ends by itself. A failure while locked is not recorded, or retrying would hold a
  lock for ever. A sign-in clears the account's rows; `nightly` prunes day-old ones.
- A name is stored as typed, lowercased, whether or not the account exists, so which names
  lock says nothing about which are real.

**`two_factor`** (`two_factor.py`): TOTP after the password, on django-otp's `TOTPDevice`
and `StaticDevice` (recovery codes), with MutInt's own pages under `/accounts/two-factor/`.

- **django-otp's apps and middleware are always installed**, so its tables exist; the guard
  off, nothing reads them and the pages are 404.
- **The guard's `before` is the enforcement.** A password alone makes a Django session, so
  every request from an enrolled, unverified account goes to the code page, and from a
  required, unenrolled one to set-up; a non-GET gets a 403. That is what covers Django admin.
  `require` is `superusers` (default), `admins`, `everyone` or `nobody`.
- A session known to have no authenticator carries `NO_DEVICE_SESSION_KEY`, so an ordinary
  reader's requests cost no query.
- A wrong code is `lockout.record_failure`; a lock signs the session out.
- `OTPMiddleware` sits after `AutoLoginMiddleware`, which must stay directly after
  `AuthenticationMiddleware`.

**`crawlers`** (`crawlers.py`): `/robots.txt` is `Disallow: /` with an allow-list,
`X-Robots-Tag: noindex, nofollow` goes on every response outside it, and `/sitemap.xml`
lists what an anonymous reader may open. **An allow-list because core cannot name what
plugins add**: a plugin's page is closed with no edit anywhere. Off, both routes are 404.

**`throttle`** (`throttle.py`): per-visitor request budgets by the view's `@costly` kind,
429 with `Retry-After` past them. `docs/using/request-limits.md` has the numbers.

- **It acts in the guard's `view` phase** (`GuardMiddleware.process_view`), the only one
  where `request.mutint_cost` is known. A visitor is the account, else
  `hosted.client_address`; superusers are exempt.
- **The counters are `RequestCount`, an UNLOGGED table**, because `CACHES` is per-process
  and a site runs several. One request is one upsert returning the new counts. Fixed
  windows; finished ones are deleted one request in 200 and by `nightly`.
- **A setting replaces one kind's limits and leaves the rest** (`limits_for`), since the
  registry's own merge is one level deep.
- **`free` exists for the upload chunk endpoint**, which arrives by the hundred, and the
  alignment and reference-FASTA routes are left `ordinary`: igv fetches them in dozens of
  ranges, and a `download` limit would break the genome browser.
  `test_guards.CostMarksTestCase` pins core's marks.
- Core's marks are in each app's `urls.py` (`costly(view)`), and so are the plugins'.
  mutint-api marks `.gd` and VCF `api`, and the archive and reference `download`.

**`work_limits`** (`work_limits.py`): costly and download requests take a place while they
run -- 2 for an address, 4 for an account, half the server's threads for the site
(`MUTINT_WEB_THREADS`, exported by `serve`) -- wait 2 seconds for one, then get 503. A GET
also runs under `statement_timeout` 30s, set in `view` and lifted in `after`.

- **A place is a session advisory lock** on the request's own connection, so a process
  that dies gives its places back with its connection. The two-integer key form, which
  cannot meet `accessions.py`'s one-integer ledger lock.
- **A session may take its own lock twice**, so the tests hold other people's places on a
  second connection.
- A streamed response keeps its place until `close()` (`_resource_closers`); a
  `request_finished` receiver releases anything a thread still holds.
- Writes carry no statement limit: an import's statements are long and made by people the
  site already trusts.

**`page_cache`** (`page_cache.py`): a 200 made for an anonymous GET with an empty session
is kept in the `pages` cache -- Django's file cache at `data/cache`, shared by every
process -- and answered from there in the `view` phase, after `throttle` and before
`work_limits`.

- **Who may share a page is "anonymous and no session"**, tested before the view and again
  after it, with no cookie set by the response. A filter lives in the session, so a reader
  who chose one is never given or made a kept page; a kept page holds only what anyone may
  see.
- **Trusted until anything changes** (`changes.py`, below), and `seconds` (300) at most.
- **A CSRF token is one visitor's.** The kept body has a placeholder where each was, found
  by unmasking every 64-character run against the request's secret, and each answer gets
  `get_token(request)`, which also sets that visitor's cookie. The mutation tables carry a
  token, so without this the costly pages could not be kept.
- **`ETag` and `Cache-Control: no-cache`** on every such answer: nothing outside the
  server serves a page without asking, and asking costs a 304.
- The key is host, scheme, full path, whether JSON was asked for, and `X-Requested-With`.

**`mutint_common/changes.py` is one moment: when anything last changed.** It is kept in
the `pages` cache under `mutint:changed`. `post_save`, `post_delete` and `m2m_changed` of
any `mutint_*` model set it, and so does `request_rebuild`, which covers the bulk writes
that send no signal. `UserPreference`, `SignInFailure` and `RequestCount` are left out,
since they change when somebody reads; a plugin leaves a per-reader model out with
`changes.ignore(Model)`.

- **One moment for the installation, not one per experiment**: a page shows more than its
  experiment (a project made private, a category renamed).
- **Writes are a second apart**, so `unchanged_since(moment)` trusts nothing made within
  `SLACK` (1.25 s) after the recorded moment. A missing moment reads as now.
- **A change in a transaction is noted again `on_commit`**: a page made between the write
  and the commit shows old data and would look newer than the change.
- **A page is dated by when its request arrived** (`request.mutint_began`, set by
  `GuardMiddleware`), not when it was stored.
- **The test runner points `pages` at memory and `MUTINT_LOG_DIR` at a temporary folder**;
  a test of something kept calls `test_page_cache.settle()`, which dates the last change a
  minute back.

**`releases.current(experiment)`** uses the same moment: the latest release, when the data
is still what it holds. The comparison costs most of an export, so its answer is kept
until the next change, and `archive_export_view` and mutint-api's archive then send the
kept file (`current_archive`) without building anything.

**`traffic_log`** (`traffic.py`): one line a request appended to
`data/logs/traffic-YYYY-MM-DD.log` (`MUTINT_LOG_DIR`), address second, for `fail2ban`.
Files, because a row a request is the write a site least wants. `summary()` reads the
tail of the files the hours cover and is what `/security/traffic/` (superusers,
`mutint_update.views.traffic_page`) and `./mutint traffic` show. `traffic --prune` deletes
day files older than `days` (30), the content policy's too.

**`content_policy`** (`content_policy.py`): `Content-Security-Policy-Report-Only` on HTML
answers, with `report-uri /security/csp-report`. That route takes no CSRF token, is marked
`free`, keeps five fields of each report as a JSON line in `csp-YYYY-MM-DD.log`, and stops
at 4 MB a day. `enforce: True` sends the enforced header; the pages' inline scripts would
break under it today. It is MutInt's own header and not Django's CSP middleware, so that
it is switched like every other guard.

`MUTINT_ADMIN` (`MUTINT_ADMIN=0` in `site.env`) leaves `/admin/` out of
`get_core_urlpatterns()` and its link out of the sidebar. The Security page lists locked
names and accounts' second factors, with Unlock and Reset; `./mutint unlock` and
`./mutint two_factor --reset` do the same from the server, for the administrator who is the
one shut out.

### Backups go to another machine

`mutint_common/backup.py`, `./mutint backup`, `restore` and `nightly`;
`docs/using/backups.md` is the guide.

- **A dump is `data/backups/mutint-<stamp>.dump`**, `pg_dump`'s custom format, taken through
  Django's own database settings, so an external `MUTINT_DB_HOST` is dumped too.
  `update.backup`'s `pre-<ref>-<stamp>.sql` files are separate and pruned by that module;
  each module deletes only names of its own shape.
- **The remote is an rclone remote named in `MUTINT_BACKUP_REMOTE`**, so no credential is in
  any setting. rclone is in `tools.txt`. The dump goes to `db/`; the store is `rclone sync`ed
  to `store/` with `--backup-dir store-changed/<stamp>`, so a file changed or deleted here is
  moved aside there and not lost. `staging/` is excluded.
- **`MUTINT_BACKUP_KEEP`** (`7,4,12`) keeps the newest dump of each of the last 7 days, 4
  weeks and 12 months *that have one*, here and on the remote (`to_keep`).
- **What protects a backup is the other machine's snapshots**: this installation pushes, so
  whoever controls it can reach what it pushed.
- **`restore` drops and recreates the database**, then `pg_restore`s, so a table a newer
  version added cannot outlive a dump that does not know it. It wants `--yes` and refuses
  while anything else is connected. The store is copied over what is here.
- **`data/backup.json`** records the last attempt and success; `backup.status` is what the
  Security page shows, warning past two days or after a failure.
- **`./mutint nightly`** is `clearsessions`, `unlock --prune`, `security --prune-counts`, `traffic --prune`, `reap_uploads`, `reap_jobs` and `backup`, each
  tried whatever the others did, failing if any did: one command for one systemd timer.

### What a sample was made from

`Sample.inputs` is a fourth core group in `supplemental_data`, beside `breseq`, `sequencing`
and `curation`: a list of `{kind, value, group, mate}` saying what produced the sample — read
files, an SRA accession, the `.gd` or folder it was imported from. `mutint_sample/inputs.py`
owns the shape and is the only writer; `record_inputs` is what core's importers and any plugin
call.

**Nothing recorded this before.** `Sample.source_name` is the nearest older thing and is
explicitly *identity rather than information* — one string, the basename a re-import matches on.
`mutint-breseq` kept the read filenames on its own row, which is a plugin's, is deletable, and
is not reachable from the sample.

**The supplemental column rather than a table**, which is that column's own test: it arrives
with the import, dies with the sample, and is read whole. The cost is that *which samples came
from SRR37077254* is a scan rather than an index. Nothing asks it of `inputs`: the question is answered by
`SequencingRun`, below, which is indexed.

**breseq names its own read files in `#=READSEQ`**, one line per file, so a manually uploaded
folder can say what the reads were called and not merely what the folder was. That needed a fix
in `genomediff`: `GenomeDiff.read` assigned into a plain dict, so the last of a repeated header
won and the rest were lost — and `write` had the same hole in reverse. `records.MetadataDict` is
multi-valued now, with the scalar view deliberately unchanged (`__getitem__` still answers the
last value, which is what the dict assignment already meant), so no reader here had to change.
`gd_import.read_files_named_by` asks `getlist` and falls back to `get`, because
`vcf_import._AsGenomeDiff` hands over a plain dict.

**Pairing is asymmetric and that is honest.** breseq's rule for which files are mates lives in
mutint-breseq, so core's folder import records read files **ungrouped**; a run launched through
that plugin records the grouping the tools actually used — including a pair its mate check took
apart. Moving `pairing.py` into core is the eventual right home and has not been done.

**A sample imported before any of this has none, and nothing backfills.** The box then shows the
coordinate alone, which is the truth about it.

### Which public run a sample came from

`SequencingRun` is one run in the public read archives (SRR, ERR or DRR) with what the archive
says of it: its experiment (SRX), submission (SRA), BioSample and study with their aliases,
the submitter's name for the sample, read count and layout. `SampleRun` says a sample came
from a run, with a `basis`, a note, who recorded it and when. `mutint_sample/sequencing_runs.py`
is the only writer of both, and `docs/using/sequencing-runs.md` is the guide.

- **Two tables, because a run is shared.** 57 runs on ALEdb are each used by samples in
  several experiments, so a run's facts are kept once. They are tables and not a
  `supplemental_data` group because they are searched by number, carry an author, and must
  survive a re-import, which replaces those groups.
- **Not `Sample.inputs`, and that is the load-bearing rule.** `inputs` means *made from these
  reads*, and mutint-breseq's Check curation downloads and aligns any SRA run it names. A
  match somebody inferred from a name must never be there. Nor is it `Sample.sequencing`,
  which is the reference and date the sample's own file named.
- **The basis says whose row it is.** `downloaded` and `read_files` are MutInt's:
  `refresh_from_inputs` makes them match what the sample's inputs name, and a person cannot
  choose them. `stated`, `name_and_reads`, `name` and `order` are a person's, and the last
  three are shown as *inferred* to every reader. `recorded_by` cannot say whose a row is,
  being emptied when an account is deleted.
- **Three places write a sample's inputs, and each calls `refresh_from_inputs`**:
  `inputs.record_inputs`, `call_sets.follow_lead` (the leading result set changed, so the
  sample now shows another set's inputs) and `archive.apply_manifest` (which writes the group
  directly). A fourth writer must call it too. The refresh removes MutInt's own rows the
  inputs no longer name and never touches a person's, so an automatic pairing an editor
  removed returns at the next import.
- **A run is reached only through a sample.** `find` goes through `get_all_user_exps`, the
  Overview counts one experiment's samples, and the API passes its own public experiments. So
  a number used by a private or trashed experiment is neither found nor counted for anybody
  else. Search redirects only when it finds a sample the reader can open; otherwise the word
  is searched as a gene, which also keeps a locus tag shaped like `DRA0001` working.
- **Partial is worked out when shown**: the sample's `breseq["reads"]` under 90% of the run's
  count. breseq counts both reads of a pair and the archive usually counts the pair once, so
  a complete sample is about 2x and sometimes about 1x; never assume 2. A stored 0 is a
  count that was never read (249 ALEdb samples have one) and marks nothing.
- **Edit sample posts the runs to `/sample/<pk>/runs/`**, an endpoint of their own with
  `can_edit_experiment`, because `sample_update` goes through `apply_rows`, which the bulk
  table shares. Nothing derived reads a run, so nothing is rebuilt.
- **`./mutint sequencing`** is `--from-reads`, `--look-up`, `--export` and `--apply`, each
  with `--dry-run` where it writes. `--look-up` uses `sra_fetch.look_up`, which unlike
  `resolve` accepts a run with no FASTQ and applies no download limit; it asks by run, then
  by the study that answer names, so 1,826 runs took 168 requests. It fills blanks and
  reports a disagreement without changing it.
- **The archive's key is `sequencing_runs`**, always written, so an archive from before it
  (no key) leaves a sample's runs alone while one saying `[]` is a sample with none. Run
  facts fill blanks only on the importing site. The API uses the same key and shape
  (`described`).

### The per-sample mutation page

`mutint_sample/views/breseq_table.py` renders one sample at `/mutations/breseq` in breseq's own
column order and coloring, as the per-sample companion to Compare, which pivots the whole
experiment and lives in the **mutint-compare** plugin at `/compare/` (see **Compare is a
plugin** below). A picker moves between samples; the evidence cell links into the genome
browser when the sample has a stored alignment.

The picker is the same menu as the genome browser's Samples control and the Metadata page's
column menu, but picking one sample rather than any number, so the button carries the chosen
name as its value and exactly one row is `active`. Its rows are **links, not a `<select>` in a
form**: one request per sample either way, and links need no script at all. The href is the same `?experiment_id&sample_id`
pair the form submitted.

The cell markup is not a lookalike -- it is generated by `mutint_import.annotate.display`,
the port of the code that wrote the report the sample was imported from. A row is
`{**mutation.genome_diff, **mutation.annotation}` handed to `add_html_fields()`, which is why
annotation lives in one JSON column rather than twenty scalar ones: rendering is a dict
merge, not a rebuild. It is server-rendered rather than fed to DataTables as a JSON blob,
because the markup already exists by the time the view runs.

**Because that markup is generated in Python, its behavior cannot live in a page.** Past
`MAX_GENES_BEFORE_SUMMARY` (15) genes a deletion's Description collapses behind a **Show**
button, and the click handler for it was an inline `<script>` in *this* page's template --
while three pages render rows from `build_rows`: this one, the genome browser and the mutation
editor's Edit/Delete listing. On the other two the button rendered, was styled by the shared
stylesheet, and did nothing. The handler is `mutint_common/staticfiles/js/breseq_table.js` now
and travels with `breseq_table.css`: **link the stylesheet, load the script**, with no
exception for a page that has no Description column today -- the Copy tab loads it and does not
need it, because deciding that per page is what went wrong.
`mutint_common/tests/test_templates.py` keeps the pair together, and the three pages each assert
the script in their *rendered* HTML, since a `<script>` outside a `{% block %}` is discarded
silently.

**Its controls are five tabs of the matrix's strip** -- Sample (the picker and the
crosslinks), Mutations (the reader's filter form and the summary line with the ancestral
toggle), References (the References menu), Columns (the Columns menu) and Filter (rules
over the columns), the names Compare gives the same controls -- from `control_tabs.html`,
remembered as `breseq_table.tab`; the view embeds that key beside the References, Filter
and Columns choices. The ancestor banner stays above the strip: it is a warning, not a
control.

**Its Filter tab is the matrix's, over this table's server-rendered rows.** The same
partial (`mutation_matrix/_match_rules.html`), the same rules module and the same key
(`mutation_matrix.filter.<exp>`), so a rule typed on Compare is in force here and back --
which is why the columns it offers are the matrix's `DESCRIPTIVE` list and not this
table's: a `freq` rule stored here would name a column Compare does not have, be dropped
there, and be lost on the next write-back. Each row carries its start position as
`data-position` beside `data-seq-id`, and the cells' text is read off the DOM.
`js/breseq_match.js` is the page's side of it, and it owns no row: **`breseq_references.js`
is the one script that hides rows and re-stripes them**, and the Filter tab hands it a
predicate through `addPredicate` rather than setting `hidden` itself. Two scripts each
hiding rows would re-stripe against each other's result and each want an empty row of
its own; so the match script loads after the references script, and a test holds the order.

**Its Columns menu is the matrix's partial over this table's columns**
(`mutation_matrix/_columns_menu.html`): breseq's own, shown, and the gene lists, hidden
-- see **breseq's gene lists are columns, not data** below. Every `th` and `td` in the table
partial carries `data-column`, and `js/breseq_columns.js` sets `hidden` on every cell of a
column the reader turned off. Its own key, `breseq_table.columns`, rather than the matrix's:
the two tables offer different columns, and Description is shown here by default, being
breseq's report column, where Compare hides it. The gene-list cells are rendered
`hidden`, so the common case paints right the first time; a reader who turned one on sees it
appear a paint late, as with the References menu. **Only this page passes
`gene_list_columns` to the partial**: the genome browser and the curate listings render the
same rows with exactly the columns they had, and curate's script holds column indices.

**It carries the matrix's References menu**, in the References tab, and the choice is
the matrix's own key (`mutation_matrix.references.<exp>`), so a contig hidden on Compare is
hidden here and back. Each row carries its contig as `data-seq-id`, and
`js/breseq_references.js` -- this page's alone, since the menu is -- sets `hidden` on the rows
and re-stripes what is left by visible index, with `build_rows`'s own rule: a polymorphic row
keeps its green and takes no stripe but still counts, and the ancestral red is a separate
class it never touches. It is not in `breseq_table.js`, which is the *row markup's* handler
and loads on three pages that have no menu. A signed-in reader's rows show for one paint
before the script hides them, because the table is server-rendered; the matrix reads its
preferences before its first draw and does not.

It is called **Mutations** in the nav and on the page. **Compare** is the mutint-compare
plugin's, so on a deployment without that plugin this page is the only mutation table core
offers. The table markup
itself lives in `mutint_sample/templates/breseq_table/_mutation_table.html`, shared with the genome
browser, which renders the one mutation it is open at through the same `build_rows` — the two
must not drift, because the cell contents come from `annotate.display` and mean nothing without
these columns around them.

A mutation imported before a reference was available has no annotation to render and falls
back to the flat columns, with the page pointing at `./mutint reannotate`. That fallback is
the usual reason the page looks plain: nothing is wrong with the rendering, the rows simply
have no annotation yet. The GenomeDiff record is kept for every mutation, so `reannotate`
recomputes them in place against the stored reference -- re-importing is not needed.

### The plugin API documentation

`docs/`, built with `./mutint docs` (add `--serve` for live reload on :8001, `--strict` to fail
on a broken link). Output goes to `site/`, which is git-ignored. Nothing is hosted.

**The toolchain is MkDocs + Material + mkdocstrings, and the reason is the docstrings.** The
ten registries carry hundreds of lines of docstring with single-backtick code spans, written
as markdown. Sphinx's `autodoc` parses docstrings as reStructuredText, where a single backtick
is a *title reference* -- every one would render as italics and warn. MyST changes how `.md`
pages parse, not how docstrings do. `mkdocstrings` parses them as markdown, so the reference
renders correctly with no edit to any docstring.

**`requirements-docs.txt` is separate from `requirements.txt` on purpose** -- the entry script
installs the latter into every deployment, and production has no use for a site generator.
`./mutint docs` installs it on first run, the way `./mutint start` bootstraps the venv.

**`DEVELOPER.md` moved into the site** (`docs/assembling/`) and is now a stub pointing at it.
Two descriptions of how `config/settings.py` is wired would have drifted.

**Where a fact belongs**: how something behaves goes in the `mutint_common` docstring, because
the Reference pages are generated from those; how to do something goes in a guide under
`docs/plugin/`; why *this repo* is built as it is stays here, for a different reader.

`mutint_common/tests/test_docs.py` guards two kinds of drift, by reading files rather than
importing mkdocs or PyYAML -- neither is installed in a normal environment. It fails when a
registry has no reference page, when a page names the wrong module, when the nav omits one,
and when a public `register_*` is named nowhere in `docs/`. **Neither guard catches prose
going out of date**,
which is said out loud in `docs/contributing/docs.md`.

**The same command builds a deployment's whole manual.** Both entry scripts end at
`mutint_common.cli.manage()`, so `./mutint docs` reaches this command -- and rather than
building mutint-core's docs from inside the submodule, it builds MutInt's manual: MutInt's own
pages plus every installed component's. `mutint_common/docs_manual.py` collects them.

There is no registry for this. A component contributes by having `docs/` and `mkdocs.yml`;
discovery is `about_registry.first_party_app_configs()` → `component_dir()`, so an uninstalled
submodule contributes nothing and the manual is an inventory of what is installed, the way the
About page is.

Four things in that module are load-bearing:

- **The project is excluded from its own component list.** Standalone, mutint-core *is* the
  project and its apps are installed; without the exclusion every page renders twice, once at
  the top level and once nested under a component heading.
- **`MUTINT_TOOLS_DIR` says which project is being built**, because the entry script exports it
  and is the one place that knows -- settings cannot, for the reason `templates/` and
  `staticfiles/` have to be re-pointed.
- **Component docs are symlinked**, not copied: mkdocs walks `docs_dir` with
  `followlinks=True`, so a build reads through to each repository and can never serve a stale
  copy.
- **`mkdocstrings.paths` must name every component**, or a plugin's `:::` reference does not
  resolve once its pages are built from somewhere else.

**The manual is organized by audience, not by component.** `Using MutInt` and `Extending MutInt`
are top-level nav headings a component uses in its *own* `mkdocs.yml` to say who each page is
for, and the collector merges each heading across components. Anything under an unrecognized
heading lands under `About this deployment` named for its component -- visible rather than
dropped, so a component that has not thought about audience still builds.

**Cross-component links are not supported and `--strict` catches them.** A page is at
`mutint-core/plugin/testing/` in a manual and `plugin/testing/` when built alone, so such a link
is broken in one of the two.

Versioning is deliberately not configured. `mike` is the intended path and needs one block in
`mkdocs.yml`; adding it now would render a version picker with nothing in it.

**A caveat with a clock on it**: mkdocs-material warns that MkDocs 2.0 removes the plugin
system entirely with no migration path. `requirements-docs.txt` pins `mkdocs<2`, which holds
today and is not a plan.

### Several callers can call one sample

**Every caller's calls are stored, and one per mutation is counted.** A `MutationCall` is one
caller's assertion about one mutation in one sample, so a mutation that breseq and GATK both found
is one `Mutation` and two calls. Two columns say what it asserts:

- **`present`** -- is this mutation in this sample. False means it was looked for and found
  absent (which renders the read-count cell), null that nothing was recorded. This is the column
  every read path asks.
- **`source`** -- who says so: the name of a call set, or `"manual"` for a person. Null is a call
  stored before callers were recorded.

**A `CallSet` is one run of one caller on one sample**, and is the unit an import replaces:
importing GATK's results rewrites GATK's calls and nobody else's. It also says which callers were
*run*, so "GATK found nothing" differs from "GATK was not run". `source` holds its name rather
than a foreign key because `MutationEdit` copies that column into snapshots. The name is the
caller's own unless two runs of one caller are kept, and then only the **primary** one counts. A
person has no set.

**`mutint_sample/merged_calls.py` is the only place calls are merged, and nothing merged is
stored.** `counted_calls(queryset)` picks one real row per (sample, mutation) in the database, so
its callers go on filtering and joining as if there were one caller. A mutation is present if
anyone says so; its frequency is the leading caller's (`callers.py`: a person, breseq, GATK, the
rest), never an average. `calls_for_samples`, `get_evolved_call_queryset` and
`get_all_calls_filtered` already return counted calls. **Apply a frequency filter after merging**,
or a call breseq puts below the cutoff is counted on GATK's word.
`mutint_sample/tests/second_caller.py` is the test for a new reader: a second caller with the same
mutations must change no answer, and one with others must change it back when it is left out or
its calls are ignored.

**Which callers count is the experiment's setting** (`mutint_experiment/caller_policy.py`,
`Experiment.caller_policy`), ticked on the Callers page. What is stored is the ones that do *not*
count, so a caller imported later does. `"manual"` stands for every call no set claims. It is
applied inside `counting_calls`, **before** the leading call is chosen, so with breseq left out a
mutation shows GATK's frequency; and it is read per experiment, so a page spanning several follows
each one's own. The query has one condition per *caller* left out anywhere, listing the experiments
that leave it out: one per experiment costs seconds on a large installation. Three things ignore it:
the ancestor's subtraction (and the page an ancestor is built on), Curate, and files, which hold
what is stored. A sample with no counted caller's results is unknown rather than free of mutations
(`samples_with_results`). A reader can hide more for themselves, as `ViewFilter.hide_callers`, and
cannot bring one back.

**Where callers disagree is defined once**, in `mutint_sample/agreement.py`: one that was run
there could have reported the mutation and did not, or frequencies differ by more than 0.1.
"Could have" is `Caller.reports`, without which GATK's silence about every IS element would be a
disagreement. It changes marks and lists, never what counts. `js/caller_marks.js` is a port, for
Compare's reader who hides a caller without a round trip, and `test_agreement.py` runs both on
the same cases.

**A person settles one by ignoring or keeping** (`MutationCall.review`, `/curate/review/apply`).
An ignored call counts nowhere, the ancestor's subtraction included, but stays stored: deleting
it would lose what the caller said and leave the cell looking like a disagreement. Keeping
changes no number and is for the other case, where the mutation is right and a caller missed it,
so there is no call to ignore. Both go through `history.review_calls`, so they are logged,
restorable, and carried over a re-import by `hand_edits`. Downloads leave ignored calls out; the
archive carries both choices. `primary_calls` drops ignored calls, and `ignored=True` is for the
readers that show what is stored.

The matrix sends what every caller said of a cell as `c` (`agreement.said`), only where there
are several callers, so a one-caller payload has none of it. Every control this adds -- the
Callers tab, column and marks, Curate's Disagreements tab -- is absent from an experiment with
one caller.

**Which caller a file is from** (`callers.from_headers`, `incoming.choose`): the `metadata.csv` row, then what the
person importing typed, then `#=CALLER` or `##caller=`, which may be any name, then `#=PROGRAM`,
`#=AUTHOR` or `##source`, which count only when they name a caller MutInt knows -- `#=AUTHOR` is
usually a person. Otherwise a `.gd` is breseq's and a VCF is `vcf`. One file is one caller's.

**`mutint_import/incoming.py` looks at every file before any is written.** It refuses two that
are one caller's results for one sample, and asks -- through the same `ConfirmationRequired` a
contig rename uses -- whether to replace results that are there or keep both, and whether to keep
hand edits. The command line does not ask: `--caller`, `--call-set`, `--primary`, `--keep-edits`.
The answers are held for the duration of the drop by `incoming.applying`, as `metadata.applying`
holds the CSV.

**The order of imports does not matter.** What a sample says of itself (clone or population,
header, read files) comes from its leading set, and each set keeps its own copy, so deleting one
shows the next one's (`call_sets.follow_lead`). Only a breseq `.gd` or results folder touches
`UncalledRegion`; another caller's silence is not a statement about coverage.

**Hand edits belong to the set they were made on.** `history.hand_edits` works out the net edits
since that set's last import from the log, because a deletion leaves no row, and `reapply` makes
them again as one edit set, matched by allele key. Hand-added calls go with the leading set.

**Exports are one file per source.** `export_gd_text(sample, sources)` with one source is that
caller's own file, a person's being `#=CALLER manual`, and importing them all in one drop gives
the sample back. With several, or none named, it is one merged file with each mutation once
(`#=CALLER merged`), because gdtools applies every line it is given. A sample with one caller and
some hand-added mutations stays one file. The Export tab on the sample's page offers the choice.

**The Callers page** (`/experiment/<pk>/callers/`, from Edit samples) sets which callers count,
saying first what would appear and disappear, deletes a caller's results
and switches which of two runs counts; `./mutint delete_calls` does the first. Deleting is not in
the change log, so it is typed to confirm, and a restore that would bring back a deleted set's
call skips it and says so. What is left is what never having imported the caller would have left.
A component keeping something per set registers `register_call_sets_changed_hook`.

### Editing a sample's mutations, and the history that makes it safe

`mutint_curate` owns four operations -- **edit** a mutation, **delete** a call
from a sample, **add** one nothing carries yet and **batch-copy** one from a sibling sample --
and an append-only edit log that makes all of them reversible. The toolbar is
`/curate/` (Edit), `/curate/delete`, `/curate/add`,
`/curate/copy` and `/curate/history`, and `/curate/edit` is the one
mutation's form the Edit tab links to.

**Edit and Delete are two tabs over one listing**, and that is a split rather than a
duplication: a page carrying a checkbox column *and* a per-row link leaves the next click
meaning either -- and one of the two is destructive. `_listing(request,
mode)` builds the rows once and the mode decides one column and one button; two views over two
templates would be two places for the "listings here are unfiltered" rule to drift apart.

**Both tabs put their control in the first column** -- a checkbox, or the `edit` link. Last
would have been tidier to write and unusable to read: the gene column alone can run to
thousands of characters, so this table is wider than the window on a real experiment and a
control at the far right is one nobody reaches without scrolling sideways. Both modes adding
exactly one leading column is also what lets the JavaScript hold one set of column indices
rather than two.

Every write is `<what>/apply` -- `delete/apply`, `add/apply`, `copy/apply`, `edit/apply` --
so each tab's own name is free for the page.

**What it deletes is an `MutationCall`, never a `Mutation`.** That distinction is the whole
design. Mutation primary keys are stored as bare integers, with no foreign key and nothing that
prunes them, in mutint-phylogeny's `branch_mutations` JSON -- whose
docstring says *"ids do not move"*, and which is not on the
rebuild hook -- and in every exported CSV's "Mut ID" column. Deleting a Mutation and letting a
re-import recreate it would mint a new pk for
the same biological mutation and quietly invalidate all of it. Removing only the sample's
call changes nothing any stored id means.

**The rows are hard-deleted, and that is what kept every read path untouched.** An
MutationCall is read by `mutation_matrix`, `breseq_table`, `mutint_export`,
`mutint_stats`, `mutint_dashboard`, `mutint_search` and mutint-compare's row sets, and this
repo's default managers are deliberately unfiltered. A soft-delete flag would need every one
of them taught to filter, and the one that was missed would go on showing deleted mutations
in an export or a Fixed table.

The log is two tables in `models.py`. A `MutationEditSet` is one user action against one
experiment; a `MutationEdit` is one call it added or removed, carrying a **full
snapshot** of the row (`call`) and of its mutation's identity (`mutation_identity`).

- The call snapshot is every column, so a restore is exact rather than approximate. Every
  field goes in as it stands: `frequency` was a `DecimalField` and had to be stringified on
  the way in and rebuilt with `Decimal(...)` on the way out, because JSON cannot carry one.
  It is a float now, which JSON carries natively and round-trips exactly, so that detour is
  gone -- but `_call_kwargs` still coerces through `float()`, because a changeset written
  before the change holds a string and restoring one would put a string in a float column.
- **`mutation_identity` exists because the Mutation row may not outlive the log.**
  `mutint_import.experiments._delete_all_orphaned_mutations` hard-deletes any Mutation with
  no MutationCall, and runs after an experiment delete -- so removing a mutation's last
  call makes it eligible for a sweep triggered by something else entirely. The snapshot is the allele key, the columns, `supplemental_data` and
  `annotation`,
  which is enough to put it back indistinguishable from an imported row. `mutint_import` needed
  no edit for this, and `test_restore.SweptMutationTestCase` is what pins it.

**Restoring is a new edit set, not a rewind.** `history.state_after` derives the state at a
version by taking the live rows and undoing every edit set newer than it, newest first;
`plan_restore` diffs that against the present and `restore` applies the difference with
`kind=RESTORE`. So the log is never rewritten, a restore can itself be restored past, and
restoring twice to the same point is a no-op the second time rather than a second identical
entry. Identity throughout is `(sample_id, mutation_key, source)` and **not** a primary key: a
restored row is a new row, and its Mutation may have been recreated. "Newer than" is decided on
`pk`, not `created_at`, because two edit sets written in the same microsecond need a total
order; the timestamp is what a person picks a version by.

**The editor's listings are unfiltered.** `breseq_table` runs its rows through
`filter_mutation_calls`; these pages do not. Filtering is a display concern, and a mutation
excluded by a gene or frequency filter has to stay visible here or it cannot be removed and
returns the moment somebody widens the filter.

Rebuilds run through `history.rebuild_after_edit`, outside the transaction as
`gd_import.run_post_processing` does, and deliberately **without `only=`** -- unlike
`samples.rebuild_after_structural_change`, which refuses to pay for the dashboard's totals
because a renumber cannot change a mutation count. Adding or removing a call changes
every registered rebuild.

**Two traps in the templates.** The selection tables are DataTables with the Select extension,
which is safe here only because no cell is an input -- selection lives in DataTables' data
model, so a row selected on another page or behind a search box still comes back from
`rows({selected:true})`. `sample/list.html` avoids DataTables for the opposite
reason: `deferRender` never builds the DOM for undrawn rows, so a *typed* value on page two
would not exist to read back. If a cell here ever becomes editable, the table has to become a
plain one. And the initialization must sit inside **`$(document).ready`**: base.html loads the
Select and Buttons extensions in the last `<script>` of `<body>`, after `{% block content %}`,
so an IIFE in the content block runs with only plain DataTables loaded and `select:` and
`buttons:` are silently dropped -- the table still draws and the checkbox column still gets its
class from the stylesheet, so it reads as a styling fault rather than a load-order one.

### Derived data is only as fresh as its reader makes it

`rebuild_registry` splits marking from running on purpose -- `request_rebuild` is one UPDATE
and safe from any request, `run_rebuilds` is expensive -- and the design says the page that
reads the data closes the gap by calling **`ensure_fresh`**. Every reader of stored derived
data does; a reader that forgets shows what was true under the previous state of the
mutations, with nothing short of `./mutint rebuild` to correct it.

**Not storing is the better answer where it is available**: an `ensure_fresh` closes the gap
between two caches, and having no cache means there is no gap to close. `/stats` is two
queries over the same rows now, so its two halves cannot disagree about how fresh they are.
What still calls `ensure_fresh` -- the dashboard's totals -- is what is genuinely expensive to
produce.

**A plugin must not spell its own rebuilder's name.** `register_post_experiment_hook` derives
it from the app label, suffixes a second registration, and **returns** what it used; capture
that in `AppConfig.ready()`. A literal would be a second opinion about a name
`_candidate_names` owns.

**`ensure_fresh` cannot raise**, which is what makes it safe on a read path: a rebuild that
fails is logged, recorded in `last_error` and left stale, and the page renders whatever was
stored before. A broken plugin rebuild degrades its own page instead of 500ing it.

#### What the edit path pays for, and what it does not

`rebuild_after_edit` is **unnarrowed by name and narrowed by scope**, and those are different
questions. Never `only=`, unlike `rebuild_after_structural_change`: adding or removing a
call changes every derived thing an experiment has. But `request_rebuild` marks the
**site-scoped** totals stale too, correctly, and running them here would make a single delete
recount every MutationCall in the installation -- exactly the bill
`rebuild_after_structural_change` refuses. They stay marked; the dashboard's own
`ensure_fresh` pays it once on the next view. Ten deletes cost one recount rather than ten,
which is true at any per-row price.

`run_rebuilds` takes `scope=` for this; `get_rebuilders` already did.

**`register_rebuilder(..., auto=False)`** is derived data that is tracked and marked stale but
never rebuilt on its own; only being named in `only=` runs it, and `force=True` does not
override that. Nothing registers it today -- mutint-phylogeny, which it was added for, now
registers a *deletion* of its cached trees instead -- but the flag and its tests stay for the
next expensive stored answer. The skip lives in `run_rebuilds`, not `get_rebuilders`, so
`request_rebuild` and `./mutint rebuild --list` still see manual rebuilders. A page that opts
out and then forgets to ask `is_stale` is worse off than one that never registered.

#### Freshness belongs where the data is written

`mutint_phylogeny.rebuild_phylogeny` settles its own staleness row rather than leaving it to the
view. **A missing `DerivedDataState` row already counts as stale**, so anything built by a route
other than the registry -- the page's own button, `load_example`, `./mutint rebuild_phylogeny` --
is born stale and is thrown away by the very next read unless the write says otherwise.

It is the *first* thing `rebuild_phylogeny` does rather than the last, and it discards
rather than marking fresh -- `ensure_current`, which is `ensure_fresh` under a local name. The
ordering is what matters: making the cache current *before*
writing to it means a row written while a discard was still pending cannot end up sitting
beside rows inferred from the mutations as they were, with the mark cleared afterwards to make
the whole lot look current. Clear-at-the-end is the version of this that looks equivalent and
is not.

#### Derived data cannot notice that the *rules* changed

Every write path marks what it invalidated. Nothing marks anything when the code that decides
what counts changes instead -- no experiment moved, so no `request_rebuild` fires, and the
tables sit there holding pre-change values while `stale_since` says they are fresh. **Any
change to filtering or counting logic therefore ships a migration that stamps every
`DerivedDataState` row stale** -- one UPDATE, no rebuilding, and each page recomputes on its
next view; `./mutint rebuild --all --force` is the manual equivalent. Mark only what changed
where that is knowable. And such a migration must **depend on any migration that adds a
column the ensuing rebuild writes**: `ensure_fresh` cannot raise, so a rebuild scheduled
before the column existed would log a `FieldError` into `last_error` and leave the page stale
indefinitely -- the quiet failure the registry's isolation deliberately trades for.

#### The Overview is what the installation holds

`/overview` (`mutint_dashboard`; the app keeps the old name, because its
table and its published migrations carry it, and `/dashboard` redirects) is headed
**Overview**. From the top: tiles, the first two linking to the project and experiment lists;
the ring of organisms; the map of experiments; and a funnel of every mutation by category.

**Two audiences are mixed on it, and the line between them is what names something.** The tiles
and the funnel are totals over the whole installation for every reader. The ring and the map name
experiments, so `mutint_dashboard/composition.py` builds them from `get_all_user_exps` alone.

**The tiles are `number_tiles.html`, shared with an experiment's Overview**, from `mutint_stats/tiles.py`. All of them leave out the designated ancestor and
count a time point once per population, and Mutations is the N of the funnel where the page has one.
Treatments and Organisms are absent when there are none. Organisms counts species over the
whole installation, so two strains are one: it is a number, and names no experiment.

**An experiment's samples are circles, in two views**, `sample_circles.html` from
`mutint_stats/sample_circles.py`. Both group by treatment where any sample has one, and color by
it, or by population otherwise, in the matrix's palette. No filter applies and the ancestor is
left out. Buttons switch the view and the scale, which serves both. The page holds everything,
and opens on Tiles across populations, then as the reader last left it (`overview.samples_view`,
`overview.samples_scale`). **Across** is one scale for the experiment; **within** sizes each
population's circles against its own largest. A population split across treatments is sized by
the samples of that treatment.

- **Tubes** looks down each population's line of descent: an equal square per population, and in
  it a grey circle per sample, white for the experiment's earliest time point to black for its
  latest. A circle's area is its mutations and two circles' overlap the mutations they share, so
  a lineage nests and branches part. `sample_tubes.py` finds the arrangement on the server, by
  repeated averaging from three fixed starts. It is approximate from three samples up, and always
  the same picture for the same data. Only pairs within a population are compared, and the rounds shrink as a
  population grows, so 67 samples take under 0.1 s and nothing is stored. Within
  populations each fills its square. Across them a mutation has the same area everywhere, set by
  the population that needs the most room, so one mutator makes the others small.
- **Tiles** is a row per population in time order. A circle's *area* follows the square root of
  its mutation count, so its diameter follows the fourth root. A hollow one has no mutations.

It is HTML, CSS and SVG the server writes; the script switches views and places the tooltip,
whose words are in each Tiles link for a screen reader and named by each Tubes one.

**The funnel is `count_funnel.html`, shared with ALEdb's front page**, from
`mutint_stats.counts.count_funnel`: the total in black, then a centered
bar per category as wide as its share of the total, the most common first. The categories
are the Counts page's, so a color means one thing everywhere. **An experiment's Overview has
the number alone**; its breakdown is the Counts page. N is distinct mutations with a
present call in a live experiment, the ancestor's subtracted. The funnel's counts are stored, by
`rebuild_mutation_counts`; an experiment's number is counted per request, with no reader's
filter. The project page has no tiles: it is the list of its experiments.

**The ring and the map are `js/overview_plots.js`, from one list.** In the ring the color is
the genus: seven validated slots go to the genera with the most experiments, in fixed order, and
the rest share grey. In the map each experiment has its own, since an installation is often all
one genus and every block is labelled. Some slots are under 3:1 on white, so names are printed on the marks and the
table beside the ring lists every experiment with its numbers. A rank nobody knows leaves its
place in the ring empty rather than moving the next one inward.

**What the store holds is `/storage/`**, in the Manage menu, for superusers only: it is about
running the machine, and it counts files of experiments a reader may not see.

#### The Overview applies no filter

It is an inventory of what the installation **holds**. An experiment's frequency cutoff or
ignored-gene list is one person's view of one experiment, and a site-wide total computed
through every experiment's filters answers a question nobody asked. Under per-user filtering it
stops being computable at all: a shared table cannot be keyed by user.

So a filter save does not mark `mutation_counts`. That matters more than it sounds: a filter
edit marks *every* experiment at once, and this is the most expensive rebuild registered.
Applying no filter is also what lets nothing be materialised: filtering needed the gene column
parsed per row, so every row had to be built; counting needs three columns, read as
`values_list` tuples.

### A gene list has two separators, and a ceiling

`Mutation.gene` is written by `mutint_import.gene_annotation.get_annotated_gene_list` and read
by `mutint_common.util.get_gene_list`, and the two must agree about what separates a name.

- A mutation spanning a **gene range** stores every name breseq listed, and those come through
  `annotate.annotator`, which joins with a bare comma (`GENE_LIST_SEPARATOR = ','`).
- Every other shape -- intergenic, single gene -- is joined by the import path with `", "`.

A reader splitting on `", "` alone reads a 4,000-odd-gene inversion back as one gene name
about 23,000 characters long -- with no error anywhere: the Gene column's expander never
appears, ecocyc rendering makes one broken link of the whole string, and an ignored-gene list
cannot name a gene inside it. A reader typing `thrA,thrB` without the space meets the same
thing, since `_gene_tuple` parses with the same function.

`GENE_LIST_SPLIT` (`,\s*`) accepts both. **The writer is deliberately not corrected**, and
that is the load-bearing part: `gene` is one of the fields an experiment
without allele keys matches on, so re-joining a range's names with `", "` would
change the stored string for every range mutation and fork all of them on the next import. The
column holds two spellings and the reader takes both.

**Past `GENE_LIST_LIMIT` (1,000) genes the names are neither recorded nor rendered.** A
structural variant can span most of a chromosome, and about 23,000 characters overflows
`gene`'s own `CharField(max_length=19000)`, which PostgreSQL refuses. Over the limit the
importer records the **range**
(`mokC–[fimA]`, breseq's own Gene column for such a mutation) and both renderers show a count
rather than a list, with no expander to open. The limit lives in `mutint_common/util.py` because
the importer and the renderers have to agree: a row written under one limit and read under
another would show a truncation nothing performed.

A migration moved the rows written before the cap, and that was not tidying: a row left
holding the long string no longer matches what the importer computes, so re-importing that
sample would mint a second `Mutation` and split its calls across both. It wrote
`annotation['gene_name']`, exactly what `get_annotated_gene_list` returns, and
`mutint_sample/tests/test_gene_cap.py` still asserts that equality rather than that the string
merely got shorter -- which is the half worth keeping, the migration itself having gone with
the collapse.

### breseq's gene lists are columns, not data

The annotator writes breseq's `genes_inactivated`, `genes_overlapping` and `genes_promoter`,
and a `locus_tags_*` twin of each, into `Mutation.annotation` exactly as `gdtools ANNOTATE`
does -- a gene is inactivated by a nonsense SNP, a frameshift, a new stop, a change of more
than 15 bp, a MOB, INV or INT in its first 80%, or a DEL covering it whole; its promoter holds
an intergenic mutation within 150 bp upstream of its start codon, the nearest gene each side
only. `test_annotator` pins all six against gdtools' own output.

**`single_gene_affected` and `single_locus_tag_affected` are MutInt's own**, beside them in the
blob: the union of the three lists -- names and locus tags decided separately -- when it holds
exactly one distinct value, absent when it holds several or none. So a nonsense SNP or an
intergenic SNP upstream of one gene names it, and a deletion across genes or a SNP between two
divergent promoters names nothing. `annotation.single_affected` is the rule, applied in
`annotation_values` rather than in the annotator: the annotator is a port checked field by field
against gdtools and writes only what gdtools writes, while `annotation_values` is the one
function every path storing an annotation shares -- import with or without a reference,
`reannotate_experiment` and so `install_annotation`, the editor, a contig rename -- so the two
keys cannot fall out of step with the lists. A data migration in `mutint_sample` backfilled the
rows written before them, with its own copy of the rule, from the stored lists and no
reference; it is elidable, having nothing to do on a database created after it.

`breseq_report.GENE_LIST_FIELDS` names all eight once, and both mutation tables offer them as
columns hidden by default
(`mutation_matrix.GENE_LIST_COLUMNS`), rendered by `display.html_gene_list`: italic names,
escaped -- they are a reference's text, with none of breseq's markup in them -- collapsed
behind the Description column's Show button past 15 and a count past `GENE_LIST_LIMIT`.

**Each row carries a `<key>_text` twin**, the plain list, and the matrix's CSV export reads it
(`mutation_matrix_export.cellText`), so a collapsed list exports whole rather than as its
button. The server `mut` CSV carries all eight after "Details", which moved every sample
column eight places right -- a script reading samples by header name is unaffected, one reading
by position is not.

**Nothing filters or counts by them, so they stay in the JSON**: `annotation.PROMOTED_COLUMNS`
is for keys something filters, counts or sorts on. The Convergent set counting inactivated
genes rather than `Mutation.gene` is the obvious first reader, and would be the reason to
promote one.

### Functional change is counted from `snp_type`

`Mutation.snp_type` is breseq's own functional class, written by the annotator and promoted
to an indexed column, and it is the column functional change is classified from. Not
`protein_change`: that is a *display* string, `I34S (ATC→AGC)`, containing neither
"synonymous" nor "nonsynonymous", and classifying by substring-matching it buckets nearly
everything as `unannotated`. `FUNCTIONAL_CHANGE_TYPE_LIST` is `snp_type`'s vocabulary, and
the mutation tables' SNP type column shows the raw value the buckets are counted from.

`mutint_sample/functional_change.py` owns the vocabulary and the rule; `mutint_sample/views/common.py`
re-exports both so no importer changed. Three things about it are load-bearing:

- **`nonsense` is in the vocabulary**, because the annotator writes it; the count bars
  have a category for it.
- **A compound resolves to its most severe token.** `annotator.py:508` joins one value per
  overlapping gene, so `nonsynonymous|synonymous` is one base in two reading frames. The order
  of `FUNCTIONAL_CHANGE_TYPE_LIST` *is* the hierarchy — `nonsense > nonsynonymous > synonymous >
  noncoding > pseudogene > intergenic > unannotated` — and there is deliberately no second
  ordered tuple to keep in step. Split on `|` and compare whole tokens; substring matching
  would make `nonsynonymous` match `synonymous`.
- **The breakdown is SNP-only.** breseq assigns `snp_type` for SNP and RA entries only, so every
  DEL, INS, MOB, AMP, SUB and INV is `unannotated`. `annotation['gene_position']` could
  recover them, but it answers a different question (which feature it sits in, not what it did
  to a protein), and many non-SNPs are `coding`, a word with no bucket on this axis.

#### The Overview excludes what has been deleted

`rebuild_mutation_counts` and `rebuild_sample_counts` exclude soft-deleted rows, and the two
delete views mark the aggregates stale by name -- removing one experiment cannot make another's
derived data wrong, and `request_rebuild()` with no experiment would mark every one. Both
conditions are needed: **deleting a project does not stamp its experiments**, so a check on
`Experiment.deleted_at` alone would go on counting everything underneath it.

### The frequency cutoff

The reader's min/max frequency cutoff hides calls from every read-only table, and the two
terms are **OR**ed: below the floor *or* above the ceiling is hidden. (They were ANDed for
years, which excluded nothing; the post-mortem is in git history.) `mutint_curate`'s listings
are deliberately unfiltered, because a mutation hidden from every table has to stay somewhere
it can be removed, and there is a test for that.

### The whole experiment at once: `?sample_id=all`

The Edit page has two modes in one sample picker -- a sample, or **All samples**, which lays
the experiment out as a grid with mutations down and samples across and lets a selection span
any number of both. It exists because `mutation_delete` has always taken a list of
calls scoped to the experiment rather than to a sample, so removing the same bad call
from twelve samples was already one edit set' worth of work and twelve page loads' worth of
clicking. Per-sample stays the default: the grid is the more useful view of a large experiment
and also much the more expensive one.

**It renders at most `GRID_ROW_LIMIT` (250) mutations, and narrows server-side.** That is not
a display preference: a few thousand mutations across fifty samples is a page of tens of
megabytes, built quickly by the server and then handed whole to the browser. The search box
is a `GET` that re-renders rather than DataTables' own,
because a client-side filter still ships every row; the box decides what gets built. A number
matches `position` exactly, since a substring match on a coordinate is never what anybody
means.

**Only mutations something observes are listed.** A `Mutation` is never deleted here, so
removing its last call leaves the row behind -- and a grid keyed on
`Mutation.objects.filter(experiment=...)` would render it with every cell empty, which reads
as "the page does not update when I delete". Restricted to the *shown* samples rather than to
the experiment, because a mutation observed only in a sample not shown is an all-empty row for
the same reason. This is not the filtering the editor forbids: a
mutation no sample observes is stored in no sample, so there is nothing on its row to select and
nothing on it to delete.

**Selection lives in a `Set` of call ids and never in the DOM.** DataTables detaches
the rows of undrawn pages, so `.selected` on `<td>`s can only ever see the current page. The
page carries two maps through `json_script` -- `by_mutation` and `by_sample` -- and the row
and column selectors read those, so they reach rows that do not currently exist. Walking the
table instead would find only the current page's cells and silently report success.

**The maps cover only the rendered rows, deliberately.** They could just as easily cover the
whole experiment -- and then a column selector would put calls into the selection that
the person cannot see and does not know about, on a page whose next button deletes them.

Two smaller things:

- **A column header with nothing on the page is not a link.** An experiment's mutations
  concentrate in a subset of its samples, so several headers select nothing; one that looks
  live and silently does nothing reads as broken. Each header carries its own count and says
  it in the tooltip.
- **The per-sample script guards on `#me-table`, not on `#me-apply`.** Both modes render a
  Delete button with that id, so a guard on it would bind the per-sample handler on top of the
  grid's.

The grid is a **second** mutations-by-samples table beside Compare's, and that is allowed: this
one is unfiltered, selectable, capped and shows uncalled calls, and Compare is none of
those. The matrix could not have been reused anyway -- its cells are `<a>`
elements into the genome browser, which would fight a click meaning "select", and it is
handed rows that have been through `filter_mutation_calls` while this page must show what is
stored.

### One allele is one row, wherever a caller put it

An indel in a repeat can be written at several positions that give the same genome. breseq
shifts it right in consensus mode, older versions did not in polymorphism mode, and VCF shifts
it left, so matching on the position written stores one deletion as two mutations: ancestor
subtraction misses it, and Compare, Counts and the tree count it twice.

**`mutint_import/allele.py` gives every record one placement and one key**, from the record and
the reference alone, and `mutint_import/identity.py` finds the row holding a key. The importer
and the editor both go through them, so a typed indel lands on the row an imported one has.

- **SNP, SUB, INS and DEL are compared as sequence**: shared bases are trimmed and a pure
  insertion or deletion is rolled to its **rightmost** equivalent position. A SUB that changes
  less than it spells is reduced to what it changes. MOB, AMP, INV, CON and INT assert a
  mechanism and are keyed by their own fields, so none ever merges with an INS.
- **The reference alone decides.** breseq backs an indel off from the sample's next mutation;
  copying that would make the key depend on what else the sample holds.
- **`within`, `no_normalize`, `mediated` and `between` pin a record**, and `within` is in the key.
- **`no_normalize=1` is how a person keeps two alike indels apart**, to say one deletion happened
  twice on a tree: write them at two positions and mark the one that is off the standard
  position. The Curate form offers it on INS, DEL and SUB, and leaves it off. The mark is
  deliberately not in the key: LTEE files mark one deletion in one sample of a population and
  not in the others, at one position, and that is one mutation. A file with no mark says
  nothing, so its indels are placed and `gd_import._placement_notes` names in the import report
  each one that joined a row written elsewhere.
- **An insertion written as several lines** (`insert_position` 1, 2, 3) stays together: 2 and up
  are in the key, and `place_all` pins the first when the file has the rest. Current breseq links
  the columns and writes one INS; older files, and a run whose columns were not all accepted,
  still have pieces.
- Nothing rolls across the origin of a circular contig.

**The `Mutation` is the placed allele and the `MutationCall` keeps what its caller wrote.** The
`.gd` export writes the call's own record, and the pileup opens at the call's own position,
where the reads show the gap. A call from a VCF keeps its VCF line for that, and its record is
placed like the `Mutation`'s: the record is our conversion, so its `.gd` says what breseq would.
A call that moves to another mutation or is copied drops that
record and exports the mutation's. `reference_rename` rewrites both, and recomputes the key of a
CON or INT, the only ones that name a contig.

**A sample can hold two calls of one mutation**, when one file wrote it at two positions. The
export numbers the second line past every pk, since gdtools refuses a repeated id, and per-sample
counts are of distinct mutations.

**An experiment matches by key or by columns, never both.** `identity.references_for_keys` asks
for a readable reference and no observed mutation without a key. One loaded before keys existed
therefore keeps matching on the six columns until it is emptied and imported again, and so does
one with no reference. This is why every record gets *some* key and why
`history.keyed_identity` gives one to a logged identity that has none before restoring it: a
single unkeyed mutation turns keys off for its experiment.

### Editing a mutation, in every sample or in some of them

`/curate/edit?mutation_id=<pk>` opens the Add form prefilled from the mutation's
its stored record, beside a list of the samples carrying it. It is reached from a row of the Edit tab
rather than from the toolbar, because it needs a mutation to be about.

**Which of them start highlighted depends on where the link came from**, and the two callers
differ because the question they were asked differs. A sample's own mutation table adds
`&sample_id=`, and the page opens on **that sample alone** -- correcting a call you are looking
at, in the sample you are looking at it in, is what following that link means, and defaulting to
every sample sharing the mutation would quietly change eleven of them. The grid's link
(`_grid.html`) carries no sample, because its row spans all of them and there is no one sample
that was clicked; there the whole set is still the default. `?sample_id=all`, the editor's
whole-experiment sentinel, lands on the default too rather than on an empty selection, because
`int("all")` is not a sample -- and an empty selection would open the page on a Save button that
refuses. **The scope is a chosen set of those samples.** Changing a mutation for some of
them splits one mutation into two, and that is a thing worth being able to do -- a call right
in eight samples and wrong in three should not mean deleting it from three and retyping it by
hand.

**Which of two paths runs is decided by two independent questions**: does the whole set move,
and do the new values already name a mutation this experiment has?

| samples | values already held by another row? | what happens |
|---|---|---|
| all of them | no | `apply_mutation_edit` moves the row itself; **its primary key never changes** |
| all of them | yes | the calls move onto that row; the emptied one is left in place |
| some | no | the chosen calls move onto a newly minted row |
| some | yes | the chosen calls move onto the row already holding those values |

Only the first row keeps the primary key, and it is kept there because it can be: mutation ids
are stored as bare integers, with no foreign key, in mutint-phylogeny's `branch_mutations` and in
every exported CSV, and nothing refreshes them.

**The last three paths are one call, and it is the one that was already there.**
`history.mutation_for_identity` looks a mutation up the way the importer does -- which *is*
"the existing row if these values name one, a new row otherwise", asked once rather than
branched on -- and `apply_edits(removals=..., additions=...)` moves the calls.
`_resolve_mutation` uses the same function to put a swept mutation back, so there is one
definition of how a `Mutation` is minted from an identity.

**A restore across a subset change reuses the original row**, which is the opposite of what a
restore across a whole-set change does and is not arranged -- it falls out. The row never moved,
so `_resolve_mutation` finds it still holding the old identity and hands the call straight
back to the same primary key. On the whole-set path the row *has* moved, so the lookup from
the logged identity finds nothing and mints one; see below.

**A merge is allowed and is not announced as one.** What the result names is the *samples*: a chosen sample that already carries the target gets the removal
and no addition, so it observes the mutation once rather than twice and keeps the frequency and
read counts it already had. That is the same choice `_plan_add` and `_plan_copy` make, and all
three report skipped samples by name, because a count of skipped calls is not a thing anybody
can act on.

**An emptied row is left in place, not deleted.** That is the posture delete takes with a
`Mutation` as well, and it is what lets the restore above resolve back to the same pk.
`mutint_import.experiments._delete_all_orphaned_mutations` sweeps it if something else triggers
a sweep.

**The mutation the unchosen samples were left on is not re-annotated.** Calling
`record_builder.apply_annotation(mutation, ...)` unconditionally after the edit is right only
when the row itself moved. On the move path the annotation belongs to the row the calls landed
on, and only when that row was minted by this request -- one that was already there keeps what
it has.

**The calls are logged as removed and re-added, and that is not bookkeeping.** The
edit log is keyed on `(sample_id, mutation_key, source)` and `mutation_key` is the allele key, or
the six `MUTATION_KEY_FIELDS` without one. Move a Mutation without saying so and `live_state` starts
computing a different key than every earlier entry recorded, with no edit set for
`state_after` to undo -- so "restore to before the edit" would silently leave the edit in
place. `KIND_EDIT` labels the *edit set*; its rows stay `OP_ADD` and `OP_REMOVE`, so
`state_after`, `plan_restore` and `restore` know nothing of edits.

**What the whole-set path does not re-create is the Mutation row.** `_resolve_mutation` returns
the row it is handed, so the additions point back at the one the removals came off and the
primary key never moves. Mutation ids are stored as bare integers, with no foreign key, in mutint-phylogeny's
`branch_mutations` and in every exported CSV -- and **nothing refreshes them**. What
mutint-phylogeny does on a mutation edit is throw its cached trees away, which corrects the ids
it held by no longer holding them; an exported CSV cannot be reached to correct at all. Minting
a new row would leave all of that pointing at a mutation with no calls; reusing it
leaves them resolving, to the corrected call.

**The order inside `apply_mutation_edit` is the whole of that path.** The removal snapshots are
taken *before* the row moves. Taken after, both sides of the edit set would record the new identity
and `state_after` would read the edit as having changed nothing.

Two refusals, before anything is written:

- **A change that changes nothing.** Checked on the key *and* the stored record, because the
  record can move without the identity -- a MOB's `strand`, say -- and that is a real change to
  what `to_gd_line()` writes.
- **A sample that does not carry the mutation.** `target_sample_ids` is scoped to the samples
  observing it, for the reason the mutation is scoped to the experiment: a hand-typed id must
  not reach past what the page offered, and there is nothing to change in a sample that does not
  have it. An **absent or empty** list means every carrying sample.

Two rows sharing a key is still a state `gd_import` cannot produce,
and this still cannot reach it: `mutation_for_identity` joins the existing row rather than
minting a second.

**`_resolve_mutation` checks that the row still *is* the identity**, not merely that its pk
still exists. That is a consequence of reusing the row: a restore to before an edit arrives
holding the old identity and a row that has since become something else, and handing the calls
back by pk would restore them onto the *edited* mutation while reporting success.

So **a restore to before a whole-set edit mints a new Mutation row** -- the lookup from the
logged identity finds nothing matching and creates it, leaving the edited row with no
calls, as a swept mutation would be. It is the one place an edit does not preserve the
pk, and making it do so would mean `state_after` replaying mutation-level state, which nothing
else needs. A restore across a *subset* edit does not have this problem, for the reason above:
the row it is restoring to never moved, so the same check that rejects it here accepts it there.

**The two forms share their fields and their machinery.** `_mutation_fields.html` is every
input any type can ask for, and `_mutation_form.js` -- a template inside `<script>`, the
`table_template.js` idiom -- is the type switching, the values that survive a type change, and
the per-field error display. `select_list.html` is shared too: both pages pick a set of samples, and Add's "Add to" and
Change's "Change in" are the same control over different lists.
Add and Change differ only in what they post. A field added to
`genomediff.schema.TYPE_SPECIFIC_FIELDS` should need one edit, not two.

### The Curate strip is a registry, and a sample's GenomeDiff reaches plugins

Two seams exist for mutint-breseq's Evidence tab -- the evidence breseq could not assign to a
mutation, kept per sample and resolved by curating -- and neither is about breseq.

**`mutint_common/curate_tab_registry.py` is the fourteenth registry**, `import_tab_registry`'s
page-of-its-own form exactly: `register_curate_tab(key, label, url_name=...)` puts a tab in
Curate's strip, reversed at render time with `?experiment_id=` appended, skipped when the
route will not reverse, in `INSTALLED_APPS` order with History `last=True`. Core's five are
registered from `mutint_curate`'s `ready()`, `_toolbar.html` is now one line that renders
`{% curate_tabs active %}`, and a plugin page renders the same tag to wear the strip. There is
deliberately no visibility flag: every tab of this strip is about editing an experiment's
mutations, the Curate sidebar entry already carries `requires_edit`, and a plugin's tab
refuses its own writes as core's do.

**`register_sample_import_hook(fn)`** in `plugin_registry` calls `fn(sample, document)` at the
end of `_database_gd_mutations`, with the parsed `GenomeDiff`, once per sample on every
`.gd`-shaped import -- a drop, a breseq folder, a run the plugin made. Core keeps the mutations
and the MC regions out of a `.gd` and nothing else, and a plugin that wants the rest reads it
here, from the one parse, rather than re-opening a file core may not have kept (a bare `.gd`
drop stores no file). Failures are isolated per hook, the rename hook's posture: the calls
are committed by then, and a plugin's rows missing is recoverable by re-importing where a
failed import over committed mutations is not.

**And `add/apply` answers `mutation_id`**, on the all-skipped path too (looked up by the six
`MUTATION_KEY_FIELDS`), so a page that adds a mutation through core's form can link something
of its own to the row it minted -- the Evidence tab resolves a row against it -- without a
second lookup or a second opinion about what identifies a mutation. `?sample_id=` on the Add
page preselects that one target, the way `/curate/edit`'s `_initial_selection` does.

### breseq's own field guards, and where we are stricter

The `genomediff` pin is a **git SHA, and has to be**: every commit in that repo reports itself
as `0.4.2`, so a version pin cannot tell one from another and pip will not update an installed
`0.4.2` on the strength of the requirement alone. Bumping an existing environment needs the
`--force-reinstall` line spelled out in `requirements.txt`.

At `43a0f72` the package grew `genomediff.schema` — breseq's `genome_diff_entry.cpp` tables,
mirrored and checked against `gdtools VALIDATE` over breseq's own 306-file test suite — behind
`Record.get()` / `set()` / `validate()`. `mutint_curate.validation` defers to
`check_field` for those rules rather than keeping a second opinion about what breseq accepts.

**`check_field` is well-formedness only.** It guards about twenty field names with five rules
(base sequence, positive / non-negative / any integer, strand) and knows nothing semantic — a
SNP to the base already there, an AMP to one copy and an inversion of a palindrome all pass it,
and breseq's own reference-aware check is equally generic. So the whole semantic validator
stays; what was deleted is the hand-rolled range and character checking that duplicated the
table.

**Two rules are deliberately stricter than breseq's**, and a tidy-up that "simplifies" them
away would silently widen what the form accepts:

- **`size`** is a `NonNegativeInteger` to breseq, so a size of **zero passes its guard**. A DEL
  covering no bases deletes nothing, and this form is where somebody types it by hand.
- **`new_seq`** as a base sequence accepts the **empty string** — every character of nothing is
  a base. It also has no notion of a SNP taking exactly one.

`PackageGuardTestCase` asserts both, by checking that `check_field` accepts the value and that
we refuse it anyway.

**Wording.** `check_field` returns breseq's phrasing — *"Expected positive integral value for
field [position] instead of [0]."* — which is right in a `.gd` and wrong beside a form input.
`GUARD_MESSAGES` maps the four fields where we have a better sentence; anything else shows the
package's own, which beats inventing wording for a rule we do not own. A key in that map for a
field breseq does not guard would never be reached, so there is a test that every key names a
real guard.

**`Record.get` is not `dict.get`** — with no default it raises `KeyError`. Every call site
passes one.

### Reading a `.gd`: one bad line no longer costs the file

At `43a0f72` the parser stopped raising on a line it cannot fully read. Problems collect in
`document.parse_errors` and the rest of the file loads. `gd_import.parse_warnings` carries them
into the per-file import summary as `warnings`, beside the existing `error`, and the Import
data page lists them under the file — so a truncated line is named rather than silently worth fewer
mutations.

**`strict=True` restores the old raise, and is deliberately not used.** It raises on *any*
problem including the field-guard violations breseq's own output contains, so it would start
refusing files that import cleanly today.

**Leniency is not enough on its own**, which is the part that is easy to miss: a truncated line
parses with its missing fields set to `None`, and `Mutation.start_position` is NOT NULL — so passing
such a record on turns a reported bad line into an `IntegrityError` that rolls back the whole
sample. `gd_import._is_storable` skips them, and the reason is already in `parse_warnings`.

Two smaller things from the same package: an entry whose id column is `.` parses with
`id=None`, and `Record.__str__` writes `.` back for an absent value rather than the literal
string `None`, which breseq cannot read.

**Numeric notation does not survive the database.** The parser now returns `PreservedInt` /
`PreservedFloat` for values whose text would not format back identically, so
`frequency=8.39314286e-01` writes back byte-for-byte — but JSON has one number type, so storing
it flattens the notation and an exported line says `frequency=0.839314286`. The record is
verbatim in content, not in bytes.

The sharp edge that comes with those wrappers: **`str()` on one returns the source text**, and
`synthesize_sequence_change` formats parsed values into `sequence_change`, which an
experiment without allele keys matches on. Left alone, `size=42` and `size=0042`
would have become two rows for one mutation. `gd_import._plain` coerces numerics first, and a
test imports the same mutation spelled both ways and asserts one row.

### Adding a mutation by hand

`/curate/add` records a mutation no sample carries yet, on one or more samples at
once. It is the third thing the editor does, and the only one that has to invent a `Mutation`
rather than move an existing one about.

**The form's fields come from `genomediff.schema.TYPE_SPECIFIC_FIELDS`.** That table is what
the parser fills a record from and what `Record.__str__` serializes in order, and it is
mirrored from breseq's `genome_diff_entry.cpp`. `validation.form_schema()`
hands it to the page through `json_script`, so the type dropdown, the visible inputs, the
required-field check and the emitted `.gd` line read one table. Restating the field sets in the
template would give the form a second opinion about what a MOB needs. The nine offered types
are exactly the three-letter keys — `GenomeDiff.read` classifies by type-string length, which
is also why `Mutation.mutation_type` is `max_length=3`.

**Four types also have optional keys**, in `validation.OPTIONAL_FIELDS`: a CON's `strand`; an
INT's `strand`, `mediated`, `mediated_strand`, `mob_region` and `delete`; an AMP's `mediated`,
`mediated_strand` and `mob_region`; a MOB's `ins_start`, `ins_end`, `del_start`, `del_end` and
`mob_region`. They are key=value pairs in
breseq's format rather than columns, so the spec table does not list them. An edit rebuilds the
record from the form, so a key the form did not offer would be dropped by moving a position --
and losing `strand` or `delete` is a different genome. A blank one is not sent on.
`annotate/donor.py` is the one reading of what they mean: with `strand` given the region runs
start to end, and a start after its end crosses the origin, which needs a circular contig;
without it a descending region is the reverse complement. `donor_description` is their
`sequence_change`, so two INTs differing only in a key are two mutations, and an entry with no
keys is its bare `region`. An INT may have `size=0`, which inserts after its position.

**A key the form has no input for is carried** by `record_builder.carried_keys` -- a DEL's
`mediated`, a `between`, whatever a person added -- and named on the page. Not onto another
type, where breseq may refuse it.

**An AMP's and a MOB's optional keys are in the record and not in `sequence_change`**, so rows
already stored keep their identity. Two consequences. One row holds one set of them, so an add
or a partial edit that would land on a row with a different set is refused
(`_refuse_other_details`) rather than quietly answered by the lookup. And a change to
those alone moves no key, so `plan_restore` compares records as well as counting calls.

**A call that moves keeps its links and drops the rest of its `supplemental_data`**
(`history.moved_snapshot`): the VCF export writes a stored line verbatim, and that line names
the mutation being left. Deletes and restores snapshot the whole container.

**Values survive a type change because they are keyed by the spec's field name.** The spec
already uses one name for one meaning, so `new_seq` is the same box in SNP, SUB and INS and
`size` in the six types that have it: switching type hides and shows rows and repopulates them
from a single `values` object, and a field the new type does not use keeps its value rather
than being cleared. The only translation beyond same-name is that SNP → SUB fills a blank
`size` with 1, because a SNP *is* a one-base SUB and the commonest widening of a call should
not fail for an empty field. A multi-base `new_seq` carried into SNP is *not* truncated —
validation names the problem instead of silently discarding what was typed.

**Validation is four stages and the order is load-bearing** (`validation.py`): shape, then the
no-ops that need no sequence (an AMP to one copy — refused even with no reference stored, since
nothing about it depends on one), then contig and bounds from `ReferenceSequences.seq_ids`
(which carries a `length` per contig, so no file is opened), then the sequence no-ops. Only
that last stage loads the reference, which is why `load_references` is a *callable* and why
`SEQUENCE_CHECKED_TYPES` exists: a DEL's validity never depends on which bases it removes, and
loading parses the whole genome. Stage 4 must never run before stage 3 —
`LoadedReferenceSequences.get_sequence_1` slices a plain string, so an over-long end returns a short
one and a start of 0 returns the wrong bases, both without raising.

The no-ops worth knowing: a SNP to the base already there, a SUB matching its span, **an
inversion of a palindrome** (a span that is its own reverse complement inverts to itself), a
CON/INT whose source region already matches its target, and a MOB naming a repeat family the
reference does not annotate. DEL and INS can never be no-ops. The interval each is checked over
comes from `annotate.annotator.mutation_interval`, reused rather than re-derived so the form
and the annotator agree about what a mutation covers.

**An experiment with no reference gets stages 1 and 2 only**, and the page says so in a banner
rather than quietly appearing to have checked.

**`record_builder.py` mirrors `gd_import._database_gd_mutations` for a single record**, because
a hand-entered mutation has to be indistinguishable from an imported one. Three details carry
that:

- `sequence_change` comes from `gd_import.synthesize_sequence_change`, which stopped being
  private for this. An experiment without allele keys matches on it, so
  a second rule for it would fork the mutation the next time the same call was imported.
- the record carries **no `id`** — `to_gd_line()` falls back to the row's own pk, and a record
  built before its row exists has no id to give — and **no `frequency`**, which is
  per-call while the record lives on the `Mutation` every observing sample shares.
- `annotation.apply_to` runs *after* `apply_edits`, because `history._resolve_mutation` sets
  only what the identity carries and the promoted columns (`snp_type`, `gene_name`, …) are not
  in it. Without that call the new row renders through the unannotated fallback.

The call is written with `source="manual"`, which distinguishes a typed call from a
called one everywhere that column is read; null would mean "imported before the column
existed", which is a different thing.

**A trap this shook out, left alone deliberately.** `get_annotated_gene_list(None)` stringifies
its argument, so `gd_import` has always written the literal string `"None"` into `Mutation.gene`
for a mutation with no annotation. This path reproduces it, because `gene` is matched on
where there is no allele key and writing `""` here would fork every unannotated mutation on re-import.
Fixing it means changing both paths at once plus a data migration, and is its own change.

### There is one filter, and it belongs to the reader

**A filter is a value a reader carries, not a row.** A frequency range and an ignored-gene
list stored per experiment would be *shared*: changing your own view changes everybody's,
silently, with no record of who did it. That conflates curating a dataset -- `mutint_curate`'s
job, logged and reversible -- with choosing what you want to look at, which is nobody else's
business.

`mutint_filter/view_filter.py` is the value and where it lives; `util.py` is what applies it.
Separate modules so a plugin importing the filter does not drag in `MutationCall`'s joins,
and so the value's tests need no database. `ViewFilter` normalizes `0` and `100` to `None`, which collapses "configured" and
"actually hides something" into one question: `is_empty`.

**It lives in `request.session`**, and the traps are in that module's docstring: the JSON serializer forbids sets,
integer dict keys come back as strings, and mutating a nested dict leaves `session.modified`
False and loses the write with no error. Query parameters win over the session and are
remembered into it; presence is what is tested, not truthiness, which is how a URL says "no
filter" and how the clear link works.

**Compare applies it in the browser and writes it back through `/filter/set`** (`views.py`),
a JSON POST that parses with `ViewFilter.parse`, stores with `set_view_filter` and answers
with the normalized value -- so there is still one parse and one filter, and the other pages
read what was typed there. It sets `ancestral_shown` too, which is the same kind of choice.
See **Compare decides in the browser**.

**No permission gate and no lock check**: a reader's own view has nothing to protect.

Two consequences worth knowing. **`/stats` and Search do not filter at all** -- neither is a page
you read rows through, and the Overview summarizes a dataset the way the dashboard does. And
**core registers no experiment-scoped rebuilder**, so tests that need one register their own.

### The ancestor belongs to the dataset, not to the reader

An ALE starts from an ancestor, and that ancestor already differs from the reference genome.
Those differences are the starting line rather than evolution, so
`Experiment.ancestor` names one sample and everything follows from that column:
its mutations are subtracted from every other sample before anything is computed, and the
sample itself leaves every listing. `mutint_experiment/ancestor.py` is the whole mechanism.

**It sits next to the section above and is the opposite of it on every count**, which is why it
is not in `mutint_filter`. A `ViewFilter` is per-person, session-scoped, ephemeral and clearable
in a click; this is shared, permanent, cannot be turned off for anything derived, and reaches
mutint-phylogeny, which never touches the filter layer. Putting an unconditional exclusion inside
that package would undo the distinction it exists to draw.

**What a reader can choose is whether the two mutation tables draw the subtracted rows.**
`ancestral_shown(request, experiment_id)`, at the foot of `ancestor.py`, is one choice per
experiment, remembered in the session the way `get_view_filter` remembers the filter and for
the same reason -- the sidebar's links carry no parameters -- hidden by default, and shared by
`/mutations/breseq` and Compare. It is **display only**: the rows come back tinted
`ancestral_table_row`, and nothing computed reads the flag -- the sets, the counts, the
trees and the exports subtract whatever the reader is looking at. On the per-sample page the
button sits in the `{% view_filter_summary %}` sentence, for a page passing
`ancestral="toggle"`, and reloads. **On Compare it is a button on the Mutations tab** and
reloads nothing: the page always carries the ancestral rows, flagged, and the script draws
or drops them, writing the choice back through `/filter/set` (`set_ancestral_shown`).
`get_all_calls_filtered(include_ancestral=True)` and `build_matrix(ancestral_mutation_ids=)`
are the two display-only seams a page uses to honour it.

**A convention is not a subtraction.** The starting strain used to be "population `0`", a
label that kept it out of some pickers while its mutations went on landing in every analysis
the moment no population was picked. The migration that retired the label backfilled
`ancestor` from each experiment with exactly one sample under population `0`;
**ambiguity was skipped, not guessed**, because several samples there is a question only
whoever ran the experiment can answer, and a visible absence beats a silent wrong answer.

**Two defaults, pointing opposite ways, and the asymmetry is the reason.**
`get_mutation_call_queryset` stays raw and `get_evolved_call_queryset` is the one
that subtracts; `get_ordered_sample_queryset` subtracts by default and takes
`include_ancestor=True`. Forgetting to opt *in* hides the ancestor from a curation page, which
is visible and gets reported the same day. Forgetting to opt *out* leaves ancestral data in an
analysis, which is invisible and wrong. So each is defaulted to whichever mistake is louder.

`calls_for_samples(sample_ids, experiment_id)` is what a plugin derives from.
**Dropping the ancestor from a sample list is not enough**: that removes its
column while its mutations sit in every other sample, and since an ancestral mutation is in
every ALE by construction, convergence reports all of them as convergent and fixation all of
them as fixed. The subtraction has to reach the derivation, not the render.

`exclude_all_ancestry` is the cross-experiment form, for search, the interop API and the
dashboard. One global exclusion is unambiguous because `Mutation` rows are per experiment, so an
id observed in one experiment's ancestor cannot appear in another's samples.

**Four deliberate exceptions**, and each one is stated where it is taken:

- **`/mutations/breseq` keeps the ancestor sample**, listed in the picker, first, tinted the
  same red its rows take -- and draws those rows, tinted `ancestral_table_row`, when the
  reader asks (`ancestral_shown`; hidden by default, dropped before `build_rows` so the
  striping still starts at the first drawn row). It is what breseq called in one sample, not
  a conclusion drawn from it; a red row says why it is missing everywhere else. **Nothing
  aggregates here**, so there is nothing for an ancestral call to contaminate -- while this
  is the only picker that could reach the ancestor, so hiding the sample would make it
  unreachable rather than merely excluded. It passes `{% view_filter_summary
  ancestral="toggle" %}` so the summary states which of the two states is in force rather
  than claiming a subtraction it may not have done -- that rule cuts both ways -- and the
  ancestor's own page passes `ancestral="own"` and always shows its rows, there being nothing
  else on it. **Listed first is not selected first**: `_selected_sample` opens on the first *non*-ancestor
  sample, because this view reads as "what evolved in this sample" and the one sample whose
  answer is "nothing, by definition" is a poor first thing to show. Its scoped fallback stays,
  for the population and sample-type filters, which can still legitimately drop a requested id.
- **The mutation editor and the Samples page** pass `include_ancestor=True` everywhere.
  They curate; they must be able to change what they are hiding.
- **The genome browser** keeps it, because the ancestor's own evidence link lands there and
  `is_current` would match nothing.
- **The `mut` export does not subtract**; Compare's CSV of a row set is exactly what its page
  showed, because there is no un-subtracted version of "what converged" -- which is also why
  that CSV includes the ancestral rows when the reader has them showing.

**Designating is attributed** (`ancestor_set_at` / `ancestor_set_by`) and gated on
`can_edit_experiment`, so a locked experiment refuses it -- including refusing to *clear* it.
This is the only setting in the product that changes what everyone sees.

**It is designated from the Samples page.** **Designate ancestor** sits beside Edit in that
page's view row and leads to `/experiment/<pk>/ancestor/`: one radio per sample, the current
ancestor checked, **Save** and **No ancestor**, each confirmed and each landing back on the
Samples page, where the badge beside the row is the read-back. It is a link to a page rather
than a button in the edit row acting on a ticked row, because designating is not a value in a
box and the page says what it does before it is chosen. The single-sample edit page keeps its
own Ancestor section, which links here for the full list.

**An ancestor can be built when none was sequenced.** The picker's third button, **Create
ancestor from shared mutations**, is `/experiment/<pk>/ancestor/shared/`
(`mutint_experiment/shared_ancestor.py`): two sliders -- the minimum number of populations
whose samples carry a mutation, and the minimum fraction of all samples -- over a table of
the mutations meeting both, every row ticked by default with Select all / Deselect all, a
name box opening on *Shared ancestor*, and **Create ancestor**. Both sliders default to
*all*: "in every population and every sample" has no false positives and the sliders only
relax it, where a looser default would quietly put evolved mutations into the ancestor -- the
invisible kind of wrong. The rule runs in the browser over every (mutation, sample) presence
pair the page carries, as Compare decides its sets, so moving a slider recounts without a
round trip; a mutation entering the set arrives ticked and one the reader unticked stays so
while it shows. **It reads raw calls, the fifth stated exception**: `calls_for_samples`
would subtract the current ancestor's mutations, which are exactly the ones the page exists
to find when an ancestor is being replaced. The ancestor *sample* is still left out, so it
neither counts as a population nor inflates the denominator. Creating makes a clonal sample
under `Unspecified` with no time point -- the autonumbered import's coordinate for a sample
with no place -- labelled by the typed name through `description`, copies one existing call
per ticked mutation onto it at frequency 1 through `apply_edits(KIND_COPY)` (one edit set,
in the Curate history, restorable like any copy), designates it, and runs the picker's
rebuild pair once. One transaction around the sample, the copy and the designation, so a
refusal cannot leave a sample with no calls behind.

Deleting the designated sample is the quiet failure: `SET_NULL` clears the column and the
derived data does not notice. `ancestor.note_sample_deleted` is a `pre_delete` receiver --
`pre`, because afterwards there is no way left to tell it was the ancestor -- and it marks
rather than runs, since it can fire in the middle of a cascade destroying the whole experiment.

### Every table says what filtering produced it

`{% view_filter_summary %}` renders a line under a mutation table naming the cutoffs and ignored
genes behind it. It exists because a table filtered by state nothing announces disagrees
with the next table over, with nothing to explain the difference.

**One resolution, two consumers**: `describe_filters` and `filtered_mutation_call_queryset`
take the *same* `ViewFilter`. Deriving the description separately would be a second opinion
about what is being hidden, and a page confidently describing filtering it is not doing is
worse than one saying nothing.

**`applied` is not "is a filter configured".** A 0-100 range with no ignored genes is
configured and hides nothing; calling that "filtered" teaches people to ignore the word.
`ViewFilter` normalizes those ends away at construction, so `applied` is simply `not is_empty`.

**Template tags, not context keys**, and that is what makes them generic: they read
`experiment_id` and the request out of the context every table page already sets, so
including `{% view_filter_fields %}` and `{% view_filter_summary %}` once in
`mutation_matrix/page.html` reaches mutint-compare **without touching its repository**. `{% view_filter_form %}` is the standalone variant, for a
page with no view-control form of its own to join -- the per-sample breseq table uses it.

**The tags gate themselves**, rendering nothing without an `experiment_id`: a control that
does nothing is worse than no control, and a property is safer than a flag each page has to
remember to set.

A page filtering by its own rules passes `own_rules=` rather than rendering an empty summary
that reads as "no filtering here" when the truth is "different filtering here".
mutint-phylogeny does, because it encodes frequency in three states rather than excluding on
it. Search spans experiments, has no one filter to describe, and says its own sentence.

**What it does not claim**: criteria a view hardcodes. Widening it means every caller
declaring what it passed.

**A plugin gets both halves in two lines**, and `docs/plugin/filtering.md` is the page that says
so. The half worth repeating here: **a filter has to reach the derivation, not the render.**
The Fixed set asks what is in a population's last two time points and the Convergent set which
genes were hit in more than one population, so hiding a call changes the answer -- Compare
applies the filter when it computes each set.

### Creating and importing are pages, not dialogs

`/project/new/`, `/experiment/new/` and `/import/` are all full pages. The
first two are not modals over the list tables: a create form wants a heading, room to
explain its fields and a URL you can link someone to.

`?project=<pk>` on the experiment page fixes the project, so arriving from a project there
is no picker to get wrong. Each page checks permission itself -- 403 signed out, 403 for a
project you cannot edit -- rather than relying on the button being hidden. The POSTs still
go to `project_create` / `experiment_create`, which is where the real checks live.

#### A new experiment can start from an experiment that already has a reference

`/experiment/new/` carries an optional Project -> Experiment picker naming the experiment whose
reference genome the new one begins with, and `/mutations/reference` carries **Create new
experiment with this reference**, which is a link to that page with `?reference=<pk>` chosen.
A deployment running ten ALEs against one genome should not have to upload or re-download it
ten times when the canonical artifacts are already on disk next door.

**It establishes, and is emphatically not `replace=True`.** `mutint_import.annotation`
`copy_reference(source, target)` goes through `install_annotation` like every other annotation
write, onto an experiment that has none -- so the rule that swapping a *different* genome into
an established reference is shell-only is untouched. `experiment_create` holds
`import_lock.hold()` (409, not a wait: a request would rather refuse than sit open for
somebody else's drop) **outside** a `transaction.atomic()` that does the create and the copy
together, so a refusal leaves no nameless experiment behind.

**The copy is byte-identical rather than merely equivalent**, and that took not
re-normalising. `reference_store.stored_reference` hands back the stored GFF3's text verbatim
and the stored FASTA's sequences in their stored order, so all three digests come out equal by
construction; re-deriving from the annotation model would parse a whole genome for no new
information **and** sort the contigs, which would change `fasta_sha256` for a reference
established from an unsorted multi-record bare FASTA. A store that does not hash to what its
row records is refused rather than propagated. `seq_ids[].aliases` are deliberately *not*
carried across -- that falls out of `_sequence_fields` writing none on a create, and is
correct, because an alias is the name this experiment's stored BAMs and BigWigs were built
with.

**The NCBI verdict follows for free**, because `DatabaseSequenceLink` is keyed on
`(database, sha256)` and not on the experiment: a contig confirmed on the source is confirmed
on the copy with no second request. That was already the stated reason for keying on the
bases, and this is the first feature to collect on it.

Read access is the bar for the *source* -- that page already offers any reader the whole genome
as a download, so reusing one grants nothing new -- and a locked source is fine, nothing being
written to it. The button is gated on the reader having somewhere to create
(`accessible_projects(user, ROLE_WRITE).exists()`), **not** on `may_check`, which asks about
writing to the experiment being looked at.

### Editing is three pages, and one of them is not what it looks like

`/project/<pk>/edit/`, `/experiment/<pk>/edit/` and `/sample/<pk>/edit/`, plus
`/experiment/<pk>/samples/` for the whole experiment at once. Same split as creating: a
GET page that checks permission itself, a `@require_POST` JSON endpoint that checks again.
The three edit pages gate on `can_edit_experiment`; the Samples page gates on *viewing* and
renders its controls for editors only (below). Every write endpoint checks for itself.

**`project/detail.html` is the way into a project's experiments, and carries no summary of
the project** beyond its Description, a panel above everything else shown only when the
project has one. It opens on the experiments table under one sentence -- *Click on an
experiment's name to open it* -- with **Edit project** and **Sharing** in the
table's button row after a gap, beside + New experiment and Delete selected. Edit
project shows the project's fields and Sharing who has access. There
is no Project column, since every row is this project. The Publication column is drawn only when some
experiment in the project has a publication. **Samples** counts every sample, the ancestor
included, as the Samples page lists them, and **Created** is the experiment's date.

**The experiment Overview leads with a box each for Description, Organism and Publication**
(`.titled-box`: the name on grey at the left, the content at the right), and none for what is
blank. Description is the experiment's `notes` column (the edit page labels it Description; the
column keeps its name).

**The Organism box asks for a picture, and core has none.** `mutint_common/organism_image_registry.py`,
the sixteenth registry, is where a plugin supplies the picture that goes with an organism, and
its whole collection; core decides where one is drawn, so a new place needs nothing from the
plugin. `{% organism_picture organism lineage %}` draws one, or nothing. **A picture is never
drawn without its credit**, which most of their licenses require, so any new place uses that
tag or `organism_picture.html` rather than an `<img>` of its own. mutint-phylopic is the source.

**Changing a sample's identity never writes a number.** A coordinate is
`(population, time_point, label)`, and **half of it is on the sample and half is not**: the
label and the time point are the sample's own columns, the population is a row it shares with
its siblings. `mutint_experiment/samples.py` resolves (or creates) the `Population` for the
*target* coordinate and re-points `Sample.population` at it, then assigns the other two.

The shared row must never be edited in place -- `population.name = "Ara-2"` renumbers every
sample in that lineage rather than the one the user was looking at. Re-pointing instead buys
three more things: `sample.pk` never changes, so the store paths (`samples/<pk>/aligned.bam`)
need no file moves; no transient `unique_together` violation is possible, because a name is
only ever looked up; and a swap needs no ordering logic, since both samples move to freshly
resolved targets and the rows they vacated are pruned at the end.

The chain was four rows once (`Population`, `TimePoint`, `Isolate`, `TechnicalReplicate`);
three of the four are the sample itself now, and the hazards they carried went with them.

One difference from `gd_import._get_or_create_chain`, and it is a correction rather than a
preference: **a newly created `Population` copies species and strain but not description.**
The first two are facts about the organism and hold across populations; a description is what
makes *this* population different from the others.

Two samples may not share a coordinate, and the save refuses it. There is no constraint saying
so, but Compare's Fixed set keys a dict on `(time_point, label)` by plain assignment, so the
second sample at a coordinate would silently overwrite the first. Emptied populations are
pruned for the opposite reason: `rebuild_sample_counts` counts `Population` **rows**, and the
population picker is built from them, so an emptied one would inflate the dashboard
permanently and sit in the menu selecting nothing. Emptiness is re-queried rather than
snapshotted, because a swap vacates and refills the same row.

A structural save calls `run_post_experiment_hooks` and `rebuild_sample_counts`, once per
POST. It deliberately does **not** recount the dashboard's installation-wide totals --
nothing about a renumber changes a mutation count, and paying for the whole database on every
rename is what would make this feel broken in production. A descriptive-only save rebuilds
nothing.

**The Samples page opens read-only, and Edit opens the boxes.** Any reader who can view the
experiment gets the table -- coordinates, treatments, badges and numbers -- with Download CSV
beside it; an editor also gets **Edit**, which shows the boxes, the instructions and the
control row (Save, Cancel, Upload CSV, Designate ancestor, Delete selected). Every cell is
server-rendered twice, the value as text (`.sb-view`) and as the box the save script reads
(`.sb-edit`), and the `sb-editing` class on `#sb-page` decides which shows -- so a reader with
no JavaScript sees the table, and the tests that read ids off the rendered HTML read the same
HTML in both modes. **The mode is not remembered**: every load is the view, which is how Save,
Delete selected and Designate ancestor -- all of which reload -- return to it, and Cancel
simply reloads. Not a preference, because which mode you are in is a state of one visit.
**`?edit=` is the one other way into the mode**, and it is what the Edit samples buttons on
the Overview and the experiment's edit page link to: a button called Edit samples should not
land on a table with a second Edit button to press. The view sets `sb-editing` for an editor
only -- a reader or a locked experiment gets the plain table whatever the address says -- and
the script takes the parameter off the address with `replaceState` on load, so every reload
above still lands on the view. A
locked experiment shows the table with no Edit button, where it used to 403; a page nobody can
edit renders no control whose endpoint would refuse them (`sb-can-edit` is absent and the
boxes stay hidden whatever the script does). Upload CSV keeps the page in edit mode, so the
view never shows unsaved values.

**The bulk page reads and writes the import's `metadata.csv`.** *Download CSV* is
`metadata.write` over the table, with `data` set to each sample's source name; *Upload
CSV* is `metadata.parse` plus `Metadata.lookup` per sample, which is the import's
own matching. **The upload saves nothing**: it returns values, the page fills its boxes and
highlights what moved, and **Save** posts them through `_save` like anything
typed. That keeps one validation path, and an upload that turns out wrong costs a reload
rather than a restore. The answer carries only what a row said -- a blank flag cell, or a
column the file lacks, leaves that box alone.

**The sidebar's Samples entry is `/experiment/samples/?experiment_id=`, which redirects
here.** Every experiment-section link is its url with `?experiment_id=` appended, and this
page names the experiment in its path. Not `requires_edit`: the page renders for any reader and
gates its own Edit button. Download CSV is gated on viewing for the same reason; the upload,
which exists only to fill boxes an editor will save, stays an editor's.

**Its save script reads each box by id, and no test runs the script.** The endpoint tests
post directly, so a script reading an id the page does not render passes all of them while
every save blanks that field. `test_sample_spreadsheet` checks the ids the script reads
against the ids the page renders; rename an input and change both.

**Every input in that table is `autocomplete="off"`, and autofill is not the reason.** Save
ends in a reload, and the rows come back sorted by their *new* coordinates -- while a
browser restores typed values on reload by the field's position in the document, not its
id. So a renumber that moved rows put each row's old values into whichever sample now sat
in its slot: the database was right, the boxes were wrong, and the next Save wrote the
wrong ones for real. `test_sample_spreadsheet` asserts the attribute on every input, because a
column added without it fails silently.

**In the view the table is also where a sample's numbers are.** They come from
`mutint_stats.util.get_sample_info_list`, two queries for any number of samples. **Cov
(Mapped) / Len / Uncalled** is one cell, `55× (98.1%) / 150 bp / 1.20%`: mean coverage, the
share of reads mapped, the mean read length and the share of the genome uncalled, with a dash
for a part nobody recorded and the counts in its hover. It sorts by coverage. The ancestor's Mutations is blank
rather than 0. Tags is `flags.tags_of`: the three flags plus Mixed and Ancestor, as badges; in
the edit mode each is a toggle, grey when off, with the checkbox the script reads under it. An
editor's rows end in an **Edit** button to the sample's own page. Treatment and Label are hidden in the view when no sample has one
(`sb-unused`). A heading sorts by its cells' `data-sort`, blanks last either way, by moving the
rows: all of them stay in the page, which Save depends on, and that is why this is not a
DataTable. It does nothing while the boxes are open.

**The bulk page's table scrolls in a box of its own, sized to the window.** A scroll box
round the whole page put the horizontal scrollbar under the last row, off screen on any
experiment of more than a screenful. `.sb-scroll` wraps only the table, its script sizes
the box to the bottom of the window the way `mutation_matrix.js` sizes the matrix's (less
whatever a deployment puts under it, measured), and the heading is `position: sticky`. What
follows the box is measured on `#mutint-content`, **never on the document**: `scrollHeight`
is never less than the window, so once the window grew the space under the box read as a
gap to leave room for and the box kept its old height -- it could shrink and never grow
back, and a few resizes ratcheted it down to its 240px minimum with a screenful to spare.
Save
and Cancel sit in the one control row *above* the table beside the CSV buttons, with
the error line under that row, precisely so nothing sits below the box.

**The source name is not on the bulk page**: the sample's own page, behind each row's Edit button,
is the one place it is changed. It is what a re-import finds the sample by, so it is not a
box to change by accident while renumbering forty rows. The pages call the three names
what they are -- **Source Name** (`source_name`), **Sample ID**, or **Sample** in the table (`name`, the coordinate's
third part) and **Label** (`description`, what the site shows in place of the coordinate)
-- and `metadata.csv` writes `sample_id` and `label` for the last two while still reading
`sample` and `description`, so nothing written before the headers changed stops importing. The save script sends no
`source_name`, and `parse_rows` reads an absent key as "leave it".

**`Sample.time_point` is the only numeric member of the coordinate**, because it is the
ordinal that places a sample along a population -- the Fixed set sorts by it and takes the
last two -- while the population and sample names are text. Real data carries values like
30000, cumulative divisions rather than a count of flasks, so its input is plain text, not
`type="number"`: steppers are useless on a five-figure value. It is a float, so half a
generation is recordable and a value posted back as `500.0` is accepted.

**Neither `Sample` nor `Experiment` carries a `person` column.** Free text that looks like
ownership without being it is a trap; ownership is `ProjectAccess`, and the logged-in user is
recorded everywhere it matters. `--owner` on `./mutint import` resolves a real `User` through
`find_user`, because a newly created project needs one.

**The trap to know about:** a renumber often changes no visible label.
`label` returns `Sample.description` verbatim whenever it is set, and the
import path fills it with the filename for every sample whose name is not `A-F-I-R`. So the
sample page shows the computed coordinate beside the effective label, and both pages put
the Label box (the `description` column) right beside the coordinate's three parts -- in the
Identity section, and as the column before them, whose heading has a color of its own while theirs share one. A duplicate source name within an
experiment is refused for a related reason -- re-import finds an existing sample by name --
but only when the name actually *changed*, or an experiment that already had a duplicate pair
could never be saved at all.

### Sharing: four roles, at the project level only

Access is granted on a **project** and nowhere else. An experiment, a sample and a mutation
are all reached through `experiment.project`, so there is one place to ask the question and
one place to change the answer. Nothing below the project has an owner.

    read  <  write  <  admin  <  owner

`read` sees the project and its data. `write` adds, edits and curates — data, samples and
their flags, mutations. `admin` additionally manages access and may soft-delete the project.
`owner` additionally grants and revokes ownership.

`mutint_experiment/roles.py` holds the ordering and nothing else — it imports nothing from
Django, so `models.py` (which needs `ROLE_CHOICES` for a field) and `permissions.py` (which
needs `rank`) can both use it without importing each other. Roles are strings, not integers,
so the column reads in `/admin/` and in a sqlite dump; `roles_at_least()` is what turns
"role ≥ write" into one `role__in=[...]` lookup.

`mutint_experiment/permissions.py` is the whole policy, and `effective_role(user, project)` is
the whole of *that* — every `can_*` is a comparison against it. Three things confer a role
with no row: a superuser is owner everywhere, `Project.user` is owner of their own project,
and `is_public` gives everyone `read`. **There is no blanket grant for staff**; that clause
used to end `can_view_project` and, since the retired `load_projects` importer marked every
user staff, it made nearly everything readable by nearly everyone. `./mutint project_access` is the escape
hatch for a deployment that relied on it.

**`ProjectAccess` is one row per (project, subject, role)**, where the subject is a user *or*
a group. Its unique constraints are conditional (`condition=Q(user__isnull=False)`) because a
plain `unique_together` would treat NULLs as distinct and permit unlimited duplicate group
rows. A group may not hold `owner`: ownership has to be answerable about a person, and
otherwise a group's manager could add themselves and own every project the group owns.

**`Project.user` stays, as the *primary* owner, mirrored by a `ProjectAccess` owner row.** It
is read by `Project.owner()`, two templates, `ProjectAdmin`, `load_projects`,
`try_creating_project` and `load_example` — which looks projects up *by* it. Multiple owners are
allowed, so a project whose only owner leaves is not stranded.

**The invariant is that `Project.user` always holds an owner grant.** Three functions write
the field, and each has to maintain it: `set_primary_owner` (creation, and
`ProjectAdmin`), `revoke_project_access` (removing the primary owner's row re-points at the
longest-standing remaining owner) and `grant_project_access` (**demoting** the primary owner
re-points the same way).

Demotion must re-point because `effective_role` grants owner from `Project.user` **alone**
and short-circuits past the grant query: a demotion that leaves the field alone does nothing,
while the sharing page shows the new lesser role. It sits directly on the path the product
recommends -- *"Give ownership to someone else, then lower your own role"*.

**`_remaining_owner_count` counts `Project.user` as an owner**, with or without the row, for the
same reason: a guard reading `ProjectAccess` by itself would demote away the last owner of a
project whose owner is named only by the field — which is exactly what
`Project.objects.create(user=...)` produces and what the suite deliberately blesses.

`effective_role`'s shortcut stays. It is a safety net, not the source of truth: a missing mirror
row should be a display bug rather than an owner locked out of their own project.

**`Project.user` is `on_delete=PROTECT`.** Deleting a project's primary owner cannot succeed
(the column is NOT NULL), and PROTECT refuses up front and names the projects in the way
rather than failing at commit after the admin's confirmation page promised otherwise.
`ProjectAccess.user` stays `CASCADE`: a grant is disposable, and the primary owner always
keeps theirs.

**`/admin/` goes through the same helpers.** `ProjectAdmin.save_model` calls `set_primary_owner`
and `ProjectAccessAdmin` routes saves and deletes through `grant_project_access` /
`revoke_project_access`, reporting an `AccessError` as a message. It is a superuser tool, but it
should not be the one place able to express a state the application forbids.

**The role cache is not an optimisation.** The per-sample and editor pages ask per render,
so `permissions.py` keeps a `{project_pk: (generation, role)}` dict on the `User` instance,
whose lifetime is naturally one request. A module-level generation counter, bumped by every
write helper, invalidates it — which is what stops a `User` object that outlives a grant
(every test, and the CLI) from answering with a stale role.
`test_permissions.CacheTestCase` asserts the query count directly.

**There is no django-guardian.** Access is explicit `ProjectAccess` rows and nothing else.
One lesson from retiring it outlives the migration history: `./mutint check` passes with a
broken migration graph, so the two checks the suite's rules prescribe after a bump are both
blind to exactly that failure; only `migrate` or `test` finds it.

### Groups

`UserGroup` + `UserGroupMembership`, in `mutint_experiment`. Deliberately not
`django.contrib.auth.Group`: that one is administered from `/admin/`, has no owner, and
carries a `permissions` m2m that would sit unused inviting someone to wire model permissions
into a per-object scheme.

`is_manager` is a flag on the membership row rather than a second m2m, so "every manager is a
member" is true by construction. **The group's owner holds a membership row too**, written
when the group is created — that is what lets `effective_role` reach them through the same
join as everyone else instead of needing a `Q(group__owner=user)` special case in the hot
query. Owner renames/manages/appoints/transfers/deletes; a manager renames and manages plain
members only; a member just sees the page. The owner's row can never be removed or demoted —
transfer first, which leaves the outgoing owner a manager.

**Project roles and group roles are disjoint vocabularies with no bridge**, which is itself
the guardrail: holding `admin` on a project lets you add "Barrick Lab" to it and gives you
nothing whatever over that group. The corollary is that **the add-a-group box resolves against
`visible_groups(user)`, not every group**. There is no autocomplete — a box that resolved any
name would be an oracle: type names until one is accepted and you have enumerated every group
on the installation. A group you cannot see returns the same message as one that does not
exist, and `test_permissions` asserts the two strings are equal.

### The sharing and group pages

`/project/<pk>/access/` (admin or owner) and `/group/`, `/group/<pk>/`. Same
shape as every other page here: function-based views, permission checked inline, `403.html`
with a status, hand-written Bootstrap markup posting to `@require_POST` JSON endpoints through
`mutintPost` — no Django `Form` classes, no autocomplete, usernames typed in and resolved
server-side.

The role dropdown on a row posts to the **same** grant endpoint as the add boxes: it is an
upsert keyed on the subject, so there is no second endpoint that could disagree with it. A row
the actor could not re-grant — an owner, seen by an admin — renders as text rather than a
dropdown, so the page never offers a control whose every use the server would refuse.

**`project_access_bulk` applies one role to several subjects at once**, and does not overturn
the per-row design it sits beside. It **loops the same `grant_project_access` helper** every
other path calls, so each guardrail still delivers its own message and the endpoint knows none
of the rules. What it saves is page loads: adding ten people was ten reloads, each clearing
the box you were typing in. The add box takes a textarea of usernames for the same reason,
resolved one at a time because `resolve_username` answers one name at a time and each can fail
for its own reason.

It is deliberately **partial**, unlike `experiment_samples_update`, and that is the same
reasoning read forwards: a half-applied sample renumbering is incoherent, a half-applied set of
independent grants is just the subset that was allowed. It answers
`{applied, added, errors: {subject: message}}` and the page leaves those messages on screen
rather than reloading over them.

**The loop applies sequentially, and must.** The last-owner invariant is the one cross-row
dependency, and `_remaining_owner_count` reads the database on each call — so a batch validated
up front against the starting state would find every individual demotion allowed and leave the
project ownerless. Ticking every owner and setting them all to `read` demotes all but the last
and names the one it refused.

### Locking an experiment

`Experiment.locked_at` / `locked_by`, shaped like `SoftDeleteMixin` above — the timestamp
is the flag, with no boolean beside it to disagree. `/experiment/<pk>/lock/` sets it,
gated on `can_admin_project`.

**There is no `locked_reason`.** The questions a lock has to answer are whether the dataset is
closed and who to ask about it, and the two columns carry both. `lock()` takes no `reason`,
`lock_message()` is the experiment's name plus the way out, and the endpoint ignores a posted
`reason` rather than 500ing on an old client.

**A lock is not a fifth role.** It answers "is this dataset still open", which outranks "who
are you": a locked experiment refuses every web write from everyone, admins, owners and
superusers included. An admin unlocks, edits, and locks it again. That is the point — no
permission tier protects a finished dataset from someone who legitimately has permission and
did not mean to touch it.

`can_edit_experiment(user, experiment)` is the predicate, and `can_delete_experiment`
delegates to it — which is what carries the lock into the mutation editor's endpoints and
every `can_edit` context key without those files knowing about it. Ask it with the
experiment, never `can_edit_project(user, experiment.project)`: a predicate handed the project
cannot see a flag on the experiment.

Two places it would silently not hold, both tested:

- **`finalize_upload` checks again.** Permission asked when the upload session was created and
  never again would let a session opened before the lock ingest after it. The backstop is in
  `import_registry.run_import`, the one funnel every import type passes through including
  plugin-registered ones, plus a check at the view for a clean refusal.
- **`project_delete`** refuses while the project holds a locked experiment, naming them.
  Otherwise the lock is sidestepped by the most obvious adjacent button.

`mutint_curate.history.apply_edits` raises `ExperimentLocked` too, trusting no
caller: it is the lowest layer that still knows which experiment it is writing to, and a write
path added later is exactly what forgets.

**What it deliberately does not stop.** Derived-data rebuilds — those recompute what the
mutations already imply, and a locked experiment whose counts silently went stale would be
worse, not safer. That covers more than it looks: mutint-phylogeny's build button writes a row,
and does not ask, because what it writes is a cached tree keyed by a selection one reader made.
The test is whether the write is *shared*, not whether it is a write. Reading and exporting. Access changes, since locking is per experiment and
access is per project. And **management commands**: the lock guards the web, so `./mutint
import` still writes to a locked experiment.

An experiment with **no project can never be locked**: `effective_role` answers `None` for a
null project before it reaches its superuser branch, so nobody holds admin on one. It cannot
be unlocked either, but it cannot get locked in the first place.

### Compare is a plugin

`/compare/` -- mutations as rows, samples as columns -- lives in the **mutint-compare** repo,
not in core. It is one way of looking at an experiment rather than a core function: a
function view that builds a queryset and renders **the mutation matrix** (below) through
`mutation_matrix/page.html`. mutint-fixation and mutint-converge were two more of the same,
each the matrix over a narrower queryset with one hard-coded rule, and they were folded into
Compare as **row sets** with adjustable thresholds -- see that plugin's CLAUDE.md.

What stayed in core, and why: the matrix itself (`mutint_sample/mutation_matrix.py`, the tag,
the partial, the script), because Search renders it too. The curation
endpoints at `/mutation-table/` stayed for one afternoon as retained API and then went with
tagging altogether -- see **Sample flags** below.

**`/mutations/` is not a page any more** and returns 404. `mutint_sample.urls` has no `^$`, and a
plugin cannot reclaim that path: Django does not backtrack out of a matched `include()`.

Two consequences worth knowing before wondering whether something is broken:

- **Compare's nav entry sits at the end of the experiment section**, after Filter and the other
  plugins, because nav order is `INSTALLED_APPS` order and assembled projects append plugins
  after every core app. Listing `mutint-compare` first in `.gitmodules` makes it the first
  *plugin* entry, which is as close to its old position as the design allows.
- **Core's suite cannot reach it.** `./mutint test` has no plugin discovery, so Compare's tests
  run only as `./mutint test mutint_compare`.

`breseq_table.html` links to it through `{% url 'compare' as compare_url %}` inside an `{% if %}`,
so the "all samples" link disappears rather than dangling where the plugin is not installed --
the posture `nav_registry` takes with a `url_name` that will not reverse.

### The mutation matrix

`mutint_sample/mutation_matrix.py` + `templatetags/mutation_matrix.py` +
`templates/mutation_matrix/{_table,page}.html` + `mutint_common/staticfiles/js/mutation_matrix.js`
is the one cross-sample table: Compare and Search render it, and `docs/plugin/templates.md`
is the plugin-facing guide. It replaced
`mutation_table_builder.py` + `base_table_template.html` + `table_template.js`: a DataTable of
positional arrays whose script found the sample columns by arithmetic on where the reference
column sat, and which grew stale offsets, dead controls (`show_dups`, a `.shut` hover for a
column removed years earlier), tag menus nobody wanted on a reading page, and -- on Search -- a
`ReferenceError` that blanked the table because that page defined one variable fewer than the
others.

**A listing of many samples builds each mutation once** (`filter_mutation_calls(across_samples=
True)`, which `get_all_calls_filtered` and Search pass): a join builds one per call, four for
every mutation on a large experiment, and decodes its JSON each time. `get_all_calls_filtered`
also leaves a call's `evidence` and `supplemental_data` in the database. A listing of one sample
joins, since there each mutation has one call.

**Pages are compressed on the way out** (`mutint_common/compression.py`), which takes a Compare
page to about a tenth. Only finished text and JSON: a stored file is streamed, by byte range where
a genome browser asks, and is never touched.

**It looks like the per-sample table because it is built from the same code.** The descriptive
columns are `breseq_report.describe_mutation` -- the per-sample table's row minus the sample --
styled by `breseq_table.css` through the same `breseq-*` classes on `<th>` and `<td>`, so a
mutation reads identically whether one sample or forty stand beside it. There is no Freq column:
every sample cell already is one (`100%`, `42.0%`, `✓` for a present call with no frequency),
linked into the genome browser when the sample has reads, tinted when present, blank when absent.
`present=False` read-support cells are gone; no importer ever wrote `evidence`, so none had ever
rendered. **The Type cell links into the browser too**, as the per-sample table's does, but a
row is a mutation rather than one sample's call: `type_url` is the leftmost linked sample
cell's URL plus `samples=mutant`, so the browser opens with every sample carrying it shown.
Derived from the cells, so a caller's `browse_url` is honoured, and absent when no carrying
sample has reads.

**SNP type is a column of both tables, after Mutation.** It is breseq's `snp_type` in breseq's
own words -- `synonymous`, `nonsynonymous`, `nonsense`, `noncoding`, `pseudogene`,
`intergenic` -- the coding three in the colour the Annotation cell already gives the
amino-acid change (`snp_type_<token>`), a compound value as `nonsynonymous, synonymous`, and
blank for every non-SNP, since breseq assigns the field to SNPs alone.
`breseq_report.snp_type_cells` is the one writer and the row carries a `snp_type_text` twin
beside the markup, the gene lists' convention, which the Filter tab matches and the CSV carries
-- so a rule on `synonymous` is not met by `nonsynonymous`'s class attribute. It is on the
per-sample table as well (`SNP_TYPE_COLUMN`, in `_columns()` and the shared partial, so the
genome browser's and the NCBI page's one-row tables carry it too) because the Filter tab's rules
are shared between the two pages and offer `DESCRIPTIVE`'s keys: a column one table lacked
would read `""` there and a *contains* rule on it would hide every row.

**Rows are objects and DataTables reads cells by name** (`data: "gene"`, `data: "samples.3"`),
which is what makes hiding a column, or adding one later, move no index anywhere. The header is
server-rendered -- one `th[data-key]` per descriptive column, one `th.breseq-sample[data-sample]
[data-index]` per sample -- so a test can count and read it, and the script builds its column
definitions from those attributes. Rows travel as `json_script`.

**The four menus are the genome browser's sample menu, four times**: `ul.dropdown-menu
.mutint-menu.mutint-select-list` driven by `mutintSelectList` in toggle mode, `active` being
shown. Columns lists the descriptive columns (Description and the eight gene-list fields off by
default: prose, the widest column, and lists as long as a deletion is wide); Samples lists the samples, Mutation Types the types the rows hold and
References every contig of the stored reference, rows on it or not (`reference_names`; a
menu listing two of four contigs read as the other two having gone missing), each with
Show all / Hide all beside it. A row
whose type or reference is hidden, or whose mutation is in no shown sample, leaves the table
through `$.fn.dataTable.ext.search`, so paging and the count describe what is visible, and the
striping is redone per displayed row the way breseq stripes. The page length menu ends in All.
**References is one partial for two tables** (`mutation_matrix/_reference_menu.html`): the
per-sample Mutations page renders the same menu over its server-rendered rows and remembers
the same key, so a plasmid hidden on Compare is hidden there and back -- see **The per-sample
mutation page**.

**The controls are tabs -- on Compare Treatments, Populations, Samples, Time Points,
Mutations, References, Columns, Frequencies, Filter, Sets, Export; on Search the matrix's
own seven, Samples, Mutations, References, Columns, Frequencies, Filter, Export -- and the
page owns the strip.** Mutations is the mutation-type menu (tab key `types`); the
per-sample page's Mutations tab is the reader's filter (key `filter`), and the two never
share a strip. Filter is keyed `match` for that reason: `filter` was taken, and so were the
`filter-*` roles in the script. `mutint_common/templates/control_tabs.html` is the Import data page's strip made
client-side: Bootstrap's tab plugin switches the panes (it arrives inside the DataTables
bundle at the end of body; `bootstrap.min.js` on its own would bind every handler twice), and
`mutint_control_tabs.js` restores and remembers the tab as `<page>.tab` through the
preference store. Two facts decide the structure: the plugin deactivates only the target
pane's *siblings*, so every pane must sit in one `.tab-content`; and a `{% block %}` cannot
cross an inclusion tag, so the Sets pane -- with the two blocks Compare fills -- has to stay
in `page.html`. So `page.html` renders the strip, the Treatments, Populations and Time Points
panes (`_group_panes.html`), the Sets pane, and the matrix's own (`_panes.html`, with the
Samples pane's Sample types menu, the Frequencies pane's bounds and the Mutations pane's
Show/Hide ancestral mutations button switched on, and its own Sets pane switched off), and
calls the tag with `controls=False`; a page that renders the tag alone, as Search does, gets
the matrix's own from the tag and nothing else. Treatments, Time Points and Sets are offered
only where they could do something, and the ancestral button only with an ancestor. The
Show menu is a partial of its own (`_show_menu.html`) because two places render it.
**Compare offers no tab for the reader's filter for now**, and with it no ignored-genes
box. The strips' tabs carry half
Bootstrap's side padding (`.nav-tabs[data-control-tabs]` in `common.css`), which keeps
Compare's ten on one row from about 1200px wide with the sidebar open, measured. The
script finds
its menus through `[data-mutation-matrix-controls="<table id>"]`, wherever the page put the
`.tab-content`. The DataTables toolbar -- one row, the pager at the left, then length and
the count -- sits under the strip on every tab; the Frequency display menu is in the
Frequencies pane and the Cell padding switch in the Columns pane, not in that toolbar.
**There is no search box**: `dom` has no `f`. It matched every column at once, was
remembered nowhere, and could not say "position between" at all; the Filter tab is what
replaced it. **The Export tab is three menus and a button** (below); DataTables' Buttons
extension is no longer used, and `dom` has no `B`. DataTables' empty count line
is overridden to *Showing 0 entries*, since its own *Showing 0 to 0 of 0 entries*, followed
by the filtered-from suffix, read as three zeros in a row on an empty Search.

**Filter is rules over the columns, joined by and/or, and both tables share them.** The Filter tab
(`mutation_matrix/_match_rules.html`, one partial for the matrix and the per-sample page)
holds one row per rule: a column menu over the descriptive columns -- the `DESCRIPTIVE`
list, Curate left out as no data -- and what the cell must hold. A text column takes a
value the cell's plain text (tags stripped; a gene list's `<key>_text`; a collapsed
list's Show button not counted) **contains** or **does not contain**, case-folded unless
**Match case**, and only where no letter, digit or underscore sits at either end of the
match under **Whole word** -- so `mut` finds `mut` and `yjjA/mut` and not `mutT`.
Position, the one position column, takes a reference sequence (every contig of the stored
reference, `contig_lengths`, each length the upper bound's placeholder; the rows' bare
names where there is no experiment, as on Search) and two bounds, either open, the
position must lie **between** or **not between**. **Each rule after the first opens with
an and/or menu, or by default, and and binds tighter**: the rules form or-separated
groups, each the and of its rows, and a row shows when every rule of any group holds --
`mut`, and not `mutT`, or `DEL`. A rule that says nothing leaves its group to the rest.
The page says how the rules combine by leading the rows rather than by a sentence: the
first row reads **Show mutations where:** and every later one, the row being typed
included, carries the menu, set against the fields in a label column of the pane's
two-column grid so every row's menus start at the same edge (the rows contribute their two
cells through `display: contents`). The first rule's join is stored and ignored, which is
what lets removing a group's first rule promote the next without bookkeeping.
**Nothing filters until it is added**:
the last row is always the one being typed, opening on Gene, and its blue **+ Add filter**
button (or Enter in one of its boxes) is what puts the rule in force -- the row locks, its
button becomes a red **– Remove filter**, and a blank row is drawn under it. A rule in
force is only ever removed, never edited in place; the red **Remove all filters** shows
only with two or more in force; the buttons are full-size `btn`s, as the other panes' are; and a row that says nothing -- an empty box, a position rule with neither contig
nor bound, inverted or not -- is not added. Stored as `mutation_matrix.filter.<exp>` --
`{"rules": [{"column": "gene", "text": "mut", "whole": false, "case": false, "not":
false, "join": "or"}, {"column": "position", "seq_id": "REL606", "min": 1, "max": 500000,
"not": true, "join": "and"}]}`, the rules in force and never the row being typed -- per experiment and shared
with the per-sample Mutations page the way the References choice is; transient on Search. **`js/mutint_match_rules.js` is the one reader
of that shape and the one matcher**, loaded from `base.html`, exported for node, and
forgiving: a rule naming a column the page does not offer is dropped, a bound that is not
a number is open, inverted bounds are swapped, a join that is not and is or. It matches over an adapter
(`{text(key), seqId, position}`) rather than a row, because the matrix holds rows as
objects of HTML strings and the per-sample page as `<tr>`s. On the matrix the test runs in
the search hook beside the Types and References menus, so a rule redraws (`dt.draw()`), is
counted by the pager line, is what Export's "Filtered mutations" exports, and **leaves the
row sets alone**, exactly as hiding a type does. No sentence describes the rules: the
locked rows are the description. `mutint_common/tests/test_match_rules_js.py` runs the
module under node and is the only test of what a rule means; nothing on the server reads
one.

**A collapse bar under the panes folds away everything above it** -- the panes, the strip,
and the page header with its button bar -- to give the table the height, and remembers it
as `mutation_matrix.options`, shown by default. It is the sidebar's strip laid flat: a
full-width bar the script inserts after the `.tab-content`, with the same grey, the same
hover gradient and the same double chevron, pointing up while the options show and down
once they are folded, and it stays put in both states so what was folded is one click from
coming back. A bar at the edge of the area rather than a button among the toolbar's
controls, because a button there reads as one more control over the table's data, and
what this one folds is the page. `aria-expanded` and the title say which state it is in,
and Enter or Space toggles it from the keyboard. What it folds is gathered by walking from
the `.tab-content` up to `#mutint-content` and taking every earlier sibling at each level,
so the header is found without the script knowing the shell's markup and on Search the
search form goes with it; it never touches the container, because on a page with no pane
box the script's `controls` *is* the container, and folding that folds the table. Folded
elements take a class with `display: none !important` rather than the `hidden` attribute,
which any `display` rule on the element overrides.

**Every column is divided by a faint rule, and the pinned ones can be resized.** The rule
on the header is a translucent white, so it reads alike over the grey pinned headers and
over each population's color; the sample columns get the rule and no handle, being a fixed
32px. Each pinned header cell
carries a handle on its right edge: dragged, it sets that column's width, remembered per
column key as `mutation_matrix.widths`; double-clicked, it hands the column back to its
content. The width goes on the header cell as `width`, `min-width` and `max-width` at once,
which is what makes it hold in auto table layout against Description's own floor and
ceiling; `autoWidth` is off, so DataTables writes no width over it. A table cell's `width`
is its content width whatever `box-sizing` says, so the script applies, measures and takes
the padding off -- without that every reload grew a resized column by 17px. Auto layout
refuses a column narrower than its cells' min-content, so the cells of a resized column
take a `resized` class with `max-width: 0` and `overflow: hidden`, which takes them out of
that measure: the column is then exactly the header's width and what no longer fits is
clipped, with an ellipsis where the cell is nowrap. The class is put on at pointerdown,
before the first move, because put on at the end of the drag the content held the column
open for the whole of it. The handle is 14px wide, inside the header cell's right edge
rather than straddling the divider (the next header is sticky at the same z-index and would
paint over the half that hung past), and invisible: the resize cursor over it is the whole of how it announces itself, as a spreadsheet's column edges do. A lit strip in every header was tried and was far too loud. **Description has a floor of
12em** for the opposite reason: `overflow-wrap: anywhere` counts every character as a break
for the min-content measure, so when the table was wider than its box that one wrapping
column was crushed to a few characters a line; it is `break-word` now, which leaves
min-content alone.

**The collapse bar runs edge to edge and, folded, sits at the top of the window**, through
`#mutint-content`'s 25px of padding on both sides and, with the `folded` class the script
sets, the top -- a strip of the frame, the way the sidebar's runs the window's height.
"Show [100] entries" is a Bootstrap label, whose 5px bottom margin put its text above the
pager's middle in a centered row; the toolbar zeroes it and makes the label a centered row
of its own. The bar is 10px tall, the width of the sidebar's strip, whose arrow lost a 3px border in the strip's own grey and a rounded corner that showed as a notch beside the glyph under the hover gradient.

**Only as many leading columns are pinned as leave room for the samples.** Pinned columns
adding up to the box's width left nothing that moves in view, so scrolling sideways looked
like nothing happening. `pinColumns` stops pinning at the first descriptive column that
would not fit inside the box less three sample columns' width, and that column and every
later one scroll with the samples -- a spreadsheet freezes only what fits. Recomputed on
every draw, on the table's resize and on the window's. A descriptive column carries
`descriptive` (its divider) and `resized` (its clip) whether or not it is `pinned`.

**The pinned cells sit above a sample cell's number.** A sample cell's digits are a span
positioned at z-index 1 so they paint over the bar drawn behind them, and at the same
z-index a later element in the row wins -- so pinned cells at 1 covered the sample cells'
backgrounds and let the digits scroll across the Gene column. The three levels are ordered
in `breseq_table.css`: pinned cell (2) over the numbers, header (3) over the pinned cells
that scroll up under it, pinned header (4) over all.

**Row sets are the seam for a page that wants a subset of its rows without being a second
page**, and there are two kinds. `build_matrix(sets=(RowSet(key, label, mutation_ids), ...))`
is decided on the server: each row carries the keys of the sets holding it.
`build_matrix(client_sets=(ClientSet(key, label), ...))` is decided in the browser: the page
registers `fn(state, params)` under that key with `window.mutintMatrixSets`, and the script
asks it what it holds on every change -- see **Compare decides in the browser** below. Either
way `_panes.html` renders a **Show** menu -- All, then one entry per set with its count --
the script filters through the same search hook the samples and types use, and remembers the
choice as `mutation_matrix.show`, falling back to All on a table that does not offer the
remembered set. The matrix asks nothing about what a set means. mutint-compare's Convergent
and Fixed are the client sets there are. `page.html` has two blocks on its Sets tab, `matrix_controls` (beside the Show
menu) and `matrix_summary` (under the sets' sentences, which the script writes), so such a
page can extend it rather than copy it.

**Compare decides in the browser.** Its view sends every sample and every call, unfiltered,
with the designated ancestor's rows flagged, and `page.html` carries the reader's frequency
range on its Frequencies tab (`[data-role="view-filter"]`). Where that exists, every control
ends in the script's
`refresh`, which does four things in order:

1. **Which sample columns show.** A column shows when its sample is ticked in Samples and
   no layer hides it: the Populations, Treatments and Sample types menus (each a hidden set,
   like Samples) and the Time range. Each sample header carries `data-population`,
   `data-treatment`, `data-time` and `data-clonal` for this; a sample with no time point is
   never hidden by Time Points, and one with no treatment is the "(no treatment)" entry. A sample a
   layer hides stays in the Samples menu, dimmed, its title naming the tab -- so the Samples
   menu never contradicts the table.
2. **What the table holds.** The reader's frequency range drops cells, below the floor *or*
   above the ceiling (a cell with `n`, no recorded frequency, never -- the server's NULL never
   matched its exclusion); each row's `genes` -- `get_gene_list`, unstripped -- meet
   `gene_is_filtered`'s subset rule; the ancestral rows are dropped unless asked for; and a
   row left with no cell is no row. The table's data is replaced (`clear` + `rows.add`), so
   "All mutations" in Export is the filtered experiment, as it was when the server filtered.
3. **What the row sets hold**, over the shown samples and the kept cells of the
   non-ancestral rows, counted in the Show menu, with each set's sentence under the controls.
4. **One draw.**

**The filter is still one filter, and the reader's.** The page starts from
`get_view_filter`'s value and writes every change back through `/filter/set`
(`mutint_filter/views.py`), which parses it with `ViewFilter.parse` and answers with the
normalized value -- the one the script then applies; a value parse refuses is a 400 and a
sentence under the boxes, and nothing changes. So the per-sample Mutations page, the export
and phylogeny read what was typed on Compare. The same endpoint sets `ancestral_shown`, for
the Show/Hide ancestral mutations button on the Mutations tab. **The ignored-gene list is
applied only where its box is on the page**, and Compare offers none for now: the script
leaves the list in the session -- `/filter/set` is sent it back unchanged with every
frequency change -- and filters nothing by it, so a gene list nobody can see never hides
rows. The layers, the time range
and the set parameters (`[data-set-param]` inputs) are preferences, per experiment:
`mutation_matrix.populations.<exp>`, `.treatments.<exp>`, `.sample_types.<exp>`,
`.time.<exp>` (`{min, max}`, null for open) and `.set_params.<exp>`.

**The Time Points tab's stops are the time points, not a scale.** Two range inputs over the index of
the distinct time points the samples carry, so 0, 500, 1000 and 50000 are four equal steps;
the From and To boxes are the range itself and take any number, a typed bound putting its
handle on the nearest stop inside it. A handle at either end is no bound, so a time point
added later is in. The table follows when a handle is let go, not during the drag. Offered
only with two time points to choose between (`MutationMatrix.offers_time`), and Treatments
only when some sample carries one.

**The Export tab is three menus and a button**, in `_panes.html`: **Rows** (Filtered
mutations, the default -- the rows showing after every menu and the Filter tab's rules,
`search: "applied"` -- or All mutations, every row the table holds), **Columns** (Visible
columns, the default -- after the Columns menu and the sample layers -- or All columns, every
descriptive column and every sample, hidden or not; Curate is never exported) and **Format**
(Text table (CSV), Formatted table (HTML), Graphical table (SVG)), then **Export**,
right after them; the fields sit a little further apart than the menus inside each. The three are remembered together as
`mutation_matrix.export`, each value checked against its menu. `js/mutation_matrix_export.js`
-- the fifth asset every page rendering the tag links, which `test_templates` enforces --
builds the file from DataTables' data, never the DOM (`deferRender` leaves only the current
page in the document, and a hidden column's cells are not in it at all): `collect` interprets
the two choices once for every format, `csv` writes the UTF-8 byte-order mark then RFC-4180
fields with `\r\n` ends, a text cell's `<key>_text` twin where the server wrote one and the
markup's words (buttons dropped, hidden halves kept, entities decoded to characters by a
list a test holds to the annotator's source) otherwise, a sample cell the bare number
it shows; `html` writes a standalone document **with every cell's formatting inline**,
because that is all Excel's HTML importer reads -- inline `style`, `<i>`, simple colours and
its own `mso-rotate` for the vertical sample names, and nothing of the custom properties,
`::before` bars, `color-mix()` heat map and `writing-mode` the page draws with (opened in
Excel, the first version kept the text and lost every colour). Each `th` carries its grey or
population colour, each `td` its row's ground (stripe, ancestral pink, white), each SNP span
its colour, and a frequency cell is **a number on a shaded cell** in every viewer -- the heat
colour (white digits once dark), or for the Bars format the population colour tinted by
frequency, since a spreadsheet cannot draw a bar; the SVG is the figure. The colours and
mixes are the SVG module's own (`mutationMatrixSvg.heatColor`, `mixSrgb`, `colors`), exported
on the function and loadable under node for the test, so the two files cannot disagree. The
matrix's stylesheet is still read back from `document.styleSheets` and carried for the fonts,
padding and vertical header a browser draws from it, with every link unwrapped (they point
into this server) and every collapsed gene list opened (there is no script in the file). `mutint_common/tests/test_matrix_export_js.py` runs `csv` and `html` under node over a
hand-built collection; `collect` and the download need a browser. Filenames keep the CSV's
old rule: `data-csv-title`, `_showing` added for filtered rows, then the format's extension.

**Export SVG draws the table for a figure**, from `js/mutation_matrix_svg.js`, which takes
the same two choices (`mutationMatrixSvg(dt, table, {rows, columns})`). It builds the
drawing from DataTables' data, not the DOM: `deferRender` leaves only the current page in the
document; and an HTML
table inside `<foreignObject>` is not vector to anything that edits figures. So it is plain
`<rect>`/`<text>`/`<line>` in sRGB hex, in the chosen columns and samples, the current
Frequency display and view. The population colors are read back as each header's
`--sample-color`, so the CSS stays the one palette; the heat map is re-mixed in oklab in
JS because its CSS `color-mix` means nothing to an SVG reader. Headers come from
`dt.column(i).header()`, never a fresh `querySelectorAll`: a hidden column's `<th>` leaves the
document and every later index would be off by one -- found by measuring, when a probe that
did it dropped the first sample column. A collapsed gene list exports as its summary.

**A reader who can curate gets a Curate column on Compare.** `build_matrix(curate=True)`,
which Compare passes when `can_edit_project` says so, puts `CURATE_COLUMN` first -- its
`header` empty so the column is only as wide as its caret, its `title` still naming it in
the Columns menu -- and gives each row `curate_edit_url` (the edit page, every carrying
sample selected) and `curate_copy_url` (the Copy tab, from the first sample in column order
that carries it, with `?mutation_id=` selecting that row). Where the experiment designates an
ancestor, the menu also offers **Copy to ancestor** on every row that is not already
ancestral, which posts straight to the Copy tab's endpoint (`curate_copy_source` to
`curate_ancestor_id`) with `frequency=1` -- an ancestor's mutations are fixed, whatever the
source sample reached; the endpoint takes an optional frequency for every copy, and the Copy
tab sends none so its copies keep the source's -- recorded and restorable like any copy -- and reloads, since the
mutation is then subtracted from every sample and every set. The menu is a Bootstrap dropdown
the script fixes to the window when it opens, because the scroll box is `overflow: auto`
and would clip it, and raises its cell over the pinned cells around it; scrolling the box
closes it. Copy to ancestor's reload returns the reader to the page and scroll position they
left, through a one-time `mutation_matrix.return` entry in session storage. Every export leaves the column out.

**Ancestral rows are marked, not filtered.** `build_matrix(ancestral_mutation_ids=...)` puts
`ancestral: true|false` on each row, `rowCallback` toggles `ancestral_table_row` from it on
every draw (toggled, because `deferRender` reuses row nodes), and a rule after the pinned
stripe rule paints the pinned cells the same red -- a positioned cell inherits nothing from
its row, the reason the stripe grey is written twice in `breseq_table.css`, and the two
copies of that grey (`rgb(245, 245, 245)`, a shade off white) move together. Such a row is
in no row set, so choosing one in the Show menu drops it, and an export of either rows choice
includes it while it is drawn. Compare is the producer: it always sends them, and the script drops
them unless the reader asked -- the Show/Hide button on the Mutations tab (no count and no
sentence: the rows it draws are tinted and say what they are), the
`ancestral_shown` session choice the per-sample page reads too.

**The table is as wide as its columns, not the box.** `.breseq-table` is `width: 100%` for
the per-sample table, and inside the scroll box the matrix overrides it to `auto`. With every
sample column a fixed 32px, a full-width table handed every hidden descriptive column's width
to the ones left, so the Columns menu changed nothing about how much room the pinned columns
took -- measured on an eight-sample page: hiding Annotation and Gene left the pinned area at
748px either way, and shrink-wrapped it goes from 535px to 287px. With more samples than fit,
the box scrolls as before; with fewer, the header shade ends at the last sample.

**The table scrolls in its own box, and the samples are the point of it.** DataTables' `dom`
puts its controls in one row above the table -- the pager, length, the count and the search
box -- and wraps the table alone in `.mutation-matrix-scroll`. The box is `fit-content` wide,
clamped to `calc(100% + 25px)`: as wide as the table, so with two samples its vertical
scrollbar sits at the table's right edge, and no wider than the window, which the negative
right margin (breaking out of `#mutint-content`'s padding; not on the left, where the table,
header shade included, begins where the strip above it begins) makes exactly the clamp. The
clamp is load-bearing rather than belt-and-braces: past it, `fit-content` alone would grow
the box and hand the *page* the horizontal scrollbar. `scrollbar-gutter: stable` counts a
classic scrollbar into that width, or the table overflows sideways by its 15px. The script
sizes the box to the bottom of the window, so its bottom edge is the window's, then measures
whether the page still overflows and takes any excess off the box, because a fraction of a
pixel under it gives the page a scrollbar with nothing to scroll. The header sticks to its top and the descriptive columns to its left, each
pinned column's `left` written by the script after every draw, and again from a `ResizeObserver`
on the table, as the sum of the pinned widths before it (`position: sticky` cannot add them up
itself). A stuck cell is painted opaque -- white, the stripe grey, the header green -- because a
positioned cell inherits nothing from the row's stripe and the sample cells would otherwise
show through it. Two selector rules were found by measuring rather than reading: the sticky
rules start with `table.dataTable.mutation-matrix-table`, because DataTables' theme sets
`position: relative` on headers at a specificity a plain class loses to, and the header
computed as `relative` until they did. Sample headers are written vertically and a cell shows
the frequency as a bare percentage number with the full text as its title, so a sample column
is as wide as `100` and forty of them fit where twelve did.

**Headers are dark grey, and a sample's column is colored by population.** `.breseq-table
th` is `#4b5158` on every breseq-styled table (it was the Apply button's blue for a few
commits, which left the population colors nothing to stand out against), and so, from
`common.css`, is every Bootstrap `.table` header on the site -- the list pages' theads carried
`alert-success` for a light green one, and no longer do. The matrix gives
each sample header, and every cell under it, `sample-palette-<n>` from `palette_indexes`:
populations (ALEs) in order of first appearance, 0 being the Apply button's blue, `#337ab7`,
wrapping after `PALETTE_SIZE` (8, matched by hand to the `--sample-color` rules in
`breseq_table.css`). An experiment of one ALE is therefore uniform and one of several reads as
bands; population ids are unique across experiments, so Search needs no other rule. (This was
by experiment for one commit, which colored nothing on any per-experiment page.) Sample names
are bold.

**Compare can color by treatment instead, or not at all.** Each sample header also carries
`treatment-palette-<n>` -- the experiment's treatments in sorted order, the same eight
colors, `none` for a sample with no treatment -- and a class on the table chooses which
palette is in force: `color-population` (the default), `color-treatment`, or `color-none`
(every column the first color). The **Color samples by** menu on the Samples tab is that one
choice -- population, treatment (offered only where some sample carries one), or nothing --
remembered as `mutation_matrix.color.<exp>`. (It was two "Color sample columns by" boxes, one
on the Populations tab and one on Treatments, ticking one unticking the other; one menu
beside the samples it colors says the same thing once.) The bars and the SVG export read
`--sample-color` and follow. Search carries no menu and stays colored by population.

**Frequency display.** A menu in the Frequencies tab chooses how a sample cell shows its frequency: Number (the default; no tint -- the number is
the information),
Bars (the fraction of the cell's height in the population's color, a half tone of it for a
polymorphic call), Heat map (yellow through teal to blue, YlGnBu), or Number and heat map. A
cell is rendered once, as a link carrying its frequency in a CSS variable (`--f`) with the
number inside, and the menu only swaps the table's `freq-<format>` class: the stylesheet draws
the rest, so a format change redraws nothing. Every cell is a fixed 22 by 32 pixel box so the
formats never reflow the table, and an absent cell stays blank in every format. The choice is
`mutation_matrix.frequency`, remembered like the other three.

**Cell padding: Normal or Condensed.** A two-button switch in the Columns tab.
Normal keeps the Mutations page's cell padding (Bootstrap's 8px, a 38px row); Condensed, the
default, drops it to 1px on a 20px line, one line per row. One class on the table
(`view-<name>`) sets two variables, the sample cell's height and the bar's reach, so every
Frequency display format draws right in both; the pinned offsets are recomputed, because the
descriptive columns' widths move with their padding. Remembered as `mutation_matrix.view`.

**Nothing sorts.** `ordering: false`: the rows are shown in the order `build_matrix` produced
them, reference then position, which is breseq's own; a header is not a sort handle, and a
sample's header is a link to that sample's Mutations page (`SampleColumn.url`) instead.

**Choices are remembered per person, not per browser.** `mutint_common.preferences` (below)
holds `mutation_matrix.columns`, `mutation_matrix.types`, `mutation_matrix.frequency`,
`mutation_matrix.view` and `mutation_matrix.page_length` (Show N entries, All included) for the
reader everywhere, and `mutation_matrix.samples.<exp>`, `mutation_matrix.references.<exp>`
and `mutation_matrix.filter.<exp>` per experiment -- a sample id, a contig name or a rule
over an experiment's columns means something only within one experiment; Search has no
experiment and all three are transient there. The last two are read and written by the
per-sample Mutations page as well. The store's client half is `js/mutint_preferences.js`, loaded from
`base.html`, so the second page that remembers something did not need a copy of it. Samples,
types and references are stored as the *hidden* set, so one that did not exist when the
choice was made shows by default. **Columns are stored as both sets**, `{hidden, shown}`,
naming every column the menu offered, and read through `columnHiddenSet` in that script: a
column neither list names takes its own default. A bare hidden set could not do that for a
column hidden *by default* -- the gene lists would have appeared for everybody who had ever
touched the menu. A choice saved in the old shape is read with Description as the only
column it could have meant to show, which is what it meant. The tag embeds a signed-in reader's preferences in the page
and the script reads them before the first draw, so nothing flashes; an anonymous reader (ALEdb
is public) gets the same from localStorage.

What went with the old table, on purpose: tagging (rows, sample headers, the `tag_select`
picker and the `request` parameter of `get_ordered_sample_dict` that served it), the colvis
button, "Column Sort from Right" (and, since, sorting altogether), the
`hidden_columns` query parameter, and the three column constants
`REFSEQ_COLUMN_IN_MUT_TABLE` / `HTML_MUTATION_TABLE_HEADER` / `FIRST_SAMPLE_COLUMN_IN_MUT_TABLE`.
The CSV export (`mutint_export/util.py`) used to borrow the table's header and cell markup; it
carries its own `CSV_MUTATION_HEADER` now, byte-identical, and writes `✓` where `strip_tags` had
left the `&#10003;` entity in the file.

**Every CSV written for a spreadsheet starts with the UTF-8 byte-order mark**, through
`mutint_common/spreadsheet.py` (`csv_response`, `for_spreadsheet`) on the server -- the
`/export/` zip's members, the experiment index, the Samples page's `metadata.csv`,
mutint-specificity's two tables -- and `mutation_matrix_export.js`'s `csv`, which writes it first.
Excel opens a `.csv` in the system's legacy code page unless the mark is there, so the gene
column's arrows and that `✓` came out as nonsense in files that were correct UTF-8. The mark
is written at the HTTP boundary only: `metadata.write` and the archive's `metadata.csv` are
MutInt's own interchange text, read back by `metadata.parse`, and stay plain.

### Sample flags

`Sample.is_hypermutator`, `is_contaminated`, `is_low_coverage`: three booleans, described once in
`mutint_sample/flags.py` (column, form key, label, help text) so the edit pages, the badge partial
(`{% sample_flag_badges %}`, `sample/_flags.html`) and the matrix's `SampleColumn.flags` agree.
They are edited on the sample page and the bulk table, both of which send every flag as `"1"`/`"0"`
-- the same rule as the mixed box -- while the parser treats an *absent* key as "leave it", so a
client that predates a flag cannot clear it. They show as badges (`.sample-flag`, `common.css`) wherever a sample is named: the Mutations page picker, the Samples page, the matrix header and its Samples menu.

**Nothing computes over them yet.** Convergence could leave a hypermutator out, phylogeny could
drop a contaminated sample; each is its own change with its own reason, and a flag nobody reads
is still worth recording because the person looking at the table is a reader too.

**They replaced tagging.** `Sample.tags` and `Mutation.tags` were comma-joined text with a
three-word vocabulary (`contaminated`, `hypermutated`, `fixating`), written by the old cross-sample
table's tag menus (`table_actions.py`, `table_urls.py`, the `@ajax` envelope in
`mutint_common/ajax.py`, all deleted) and the sample edit page, and read by nothing but the
Show/Hide Tag column filter that went with that table. `can_curate` went with the endpoints; its
special case -- a `Mutation` with no experiment -- had no other caller. `mutint_sample.0004` maps
`hypermutated`/`contaminated` onto the booleans, drops `fixating` (Fixed Mutations computes it),
and keeps any other text under `supplemental_data["mutint_core"]["curation"]["legacy_tags"]`
(mutations: `["mutint_core"]["legacy_tags"]`), because a deployment's database may hold curation
nobody here can see. **It is the first `RunPython` in the repository**: there was none because
the history was regenerated from scratch, not because there is a rule against them.

### A sample's treatment is a label, not a model

`Sample.treatment` is the condition a sample was grown under -- a medium, a temperature, a
drug -- as a **factor** analyses can group by across populations. It is a `CharField`,
indexed, and there is deliberately no `Treatment` row: the experiment's list of treatments
*is* the distinct values its samples carry. A model would have bought descriptions and a
constraint at the cost of a row to create before a sample could be filed, and nothing reads
a treatment except to group by it. What makes the list maintainable without one is on the
experiment's edit page (`mutint_experiment/treatments.py`): the values in use with their
counts, a rename that is one UPDATE over the samples carrying the old label (a blank
clears; a name in use merges), and a warning naming the populations whose samples carry
more than one -- because in an ALE a treatment is usually a property of the lineage, and
storing it per sample **permits** a population to be split without enforcing anything.
The edit pages offer the values in use back through a `<datalist>`, so the fortieth sample
gets the word the first thirty-nine used.

**It is descriptive**, in `mutint_experiment/samples.py`'s sense: in `DESCRIPTIVE_FIELDS`,
so a change moves no row and rebuilds nothing, and an absent key leaves it alone. No derived
data groups by it -- convergence counts populations, fixation time points within one --
so that classification is correct today and is the thing to revisit if a rebuilder ever
reads the label.

**Every population selector has a treatment counterpart.** `get_ordered_sample_queryset`
and `get_ordered_sample_dict` take `treatment=` (keyword-only, like `include_ancestor`),
`common.get_treatment` reads `?treatment=` with `get_population`'s rule, and
`common.get_treatment_names` lists the values in use among the visible samples, so the per-sample Mutations page and its picker links, and
mutint-phylogeny's session selection all narrow by it. **Compare's is a tab instead**, the
Treatments tab, decided in the browser like Samples and offered only when some sample carries
a treatment (a picker of one entry is a control that does nothing); its sets are decided over
the samples shown, so "at least N populations" with a treatment hidden counts the populations
still shown, and the rules were not taught the word. The matrix names a sample's treatment in
its header tooltip and Samples menu and colors nothing by it: the palette stays the
population's.

**`treatment` and `condition` were synonyms for population**, and are the treatment now, in
the CSV header, the `.gd` header and the VCF's `##` lines alike. That is the one place this
changes what an existing file does: a `.gd` that placed itself by `#=TREATMENT Ara-3` and
`#=TIME 30000` with no `#=POPULATION` is refused now (a time point with no population)
unless its filename parses, and the LTEE fixture's `#=TREATMENT LTEE` -- a losing synonym
`#=POPULATION` outranked -- lands as the treatment. The key stays in `SYNONYMS` so
`is_placement_key` is true of it, which is what makes both exports drop the replayed line
and write the sample's current value (`#=TREATMENT`, `##SAMPLE=<...,treatment=...>`); but
it is **not** placement, so `coordinate_from_headers` answers None for a header naming
only a treatment and `header_treatment` is how the filename path still reads it. On import
a blank cell **leaves** the treatment (the flags' rule, since an import is additive) where
the Edit samples page, which sends every box, clears it. Precedence is the CSV row, then
the header, then nothing. The CSV column sits after `sample_type` and before `description`
-- a categorical fact about the sample, as the type is -- and the archive's `metadata.csv`
and manifest carry it, the manifest reader touching the field only when the key is present
so an archive written before the column existed clears nothing.

### Per-user preferences

`mutint_common.preferences` is a key/value store per signed-in user -- `UserPreference(user,
key, value JSON)`, one row per key, `get_preference` / `get_preferences(prefix)` /
`set_preference` -- with an endpoint at `/preferences/` (GET `?prefix=`, POST `{key, value}`,
403 for anonymous, plain `JsonResponse` because `mutintPostJson` reads real statuses). The
client half is `js/mutint_preferences.js`, from `base.html`: a page embeds a signed-in
reader's choices as a `json_script` and the script reads them synchronously and saves changes
fire-and-forget; an anonymous reader gets localStorage. `mutation_matrix.js`,
`breseq_references.js` and `mutint_control_tabs.js` are its callers, and `test_templates`
asserts the store is defined in it alone. It exists
for how somebody likes to *see* things, which neither the view filter (per session, and about
which rows) nor localStorage (one browser) can carry across experiments and machines. Keys are
dotted names owned by whoever writes them, so a plugin remembers something by picking a prefix;
`mutint_common/preferences.py` states the size and character rules.

### Example datasets

`./mutint load_example` lists what is registered; `./mutint load_example <name>` loads it.
Components own their own data and register it from `AppConfig.ready()` through
`mutint_common/example_registry.py`; mutint-compare ships three.

**A dataset is a directory of files the import path already understands**, not a Django
fixture. Loading one runs the registered handlers in priority order exactly as a drop on the
Import data page does, so the derived data it exists to show is genuinely computed. A fixture
would load faster and prove nothing. A `README` and dotfiles in the directory are skipped, so
the expected answer can live beside the files that produce it.

The command refuses a second load, naming `--replace`; `--replace` soft-deletes the previous
experiment rather than importing on top of it. Everything lands in one project called
**Examples**, created with an owner grant in `ProjectAccess` -- `Project.objects.create` alone
leaves the owner unable to view what they own.

**Why this exists.** A Fixed or Convergent row set renders an empty table when an experiment
has nothing to show, and an empty table when the feature is broken, and there was no data
anywhere in the suite that could tell the two apart. Each dataset has a `README.md` beside its
data stating the expected answer as a table, asserted by the plugin's tests:

| dataset | shape | what it demonstrates |
|---|---|---|
| `mutint-compare-example` | 2 populations x 3 time points | a pivot with full, partial and single rows across all six mutation types |
| `mutint-compare-convergence-example` | 3 populations x 2 time points | a gene hit in two lineages converges; one recurring in a single lineage does not |
| `mutint-compare-fixation-example` | 2 populations x 4 time points | a mutation in the last two time points is fixed; one lost earlier is not |

The first carries every mutation type, `AMP` included: that used to appear solely on
`/mutations/amplifications` because Compare passed a `filter_type` whose value means
*exclude*, and the `AMP` row is what stops that returning unnoticed.

### Reading a sample's identity out of its filename

**Two breseq folders of one name are one sample, and the second is refused.**
`find_sample_dirs` walks, so `a/s1` and `b/s1` are both samples called `s1` -- and a sample is
named by its directory's basename. That name is its identity: an A-F-I-R name parses to one
coordinate, and an auto-numbered one reuses the `Sample` already matching it.
Imported blindly, the second folder would not arrive *beside* the first but **replace** it --
`_database_gd_mutations` deletes the sample's calls before writing its own -- with both
reported as imported. `_import_samples` imports the first and reports every later one as an
error naming both paths. **Renaming the second automatically would be worse**: the name is
what `parse_sample_identity` reads the population, time point and sample name out of, so a
name this code invented would file the sample at a coordinate nobody chose and the drop would
import looking entirely successful. Which of the two was meant is a question only the person who made
them can answer.

`mutint_import/sample_names.py` is the one place a filename becomes a coordinate, asked by
`gd_import.import_document_as_sample` -- so a bare `.gd` and the breseq directory of the same
sample cannot answer differently. Two shapes are read and anything else is auto-numbered:

| name | population | time point | sample | replicate |
|---|---|---|---|---|
| `3-30000-1-1` | `3` | 30000 | `1` | 1 |
| `Ara-2_500gen_763A` | `Ara-2` | 500 | `763A` | *none* |

**`compose_sample_name` is the inverse and lives in the same module**, because a form that
offers three boxes has to turn them back into the one string every import path reads. It
always joins with `_`, refuses a population without a time point (no name can spell that) and
**checks its answer by parsing it back** -- which is what catches an underscore inside a part,
where the join would silently produce four fields, and a sample named `x_5_y` with nothing else
filled in, which would otherwise read as a whole coordinate. No rule about characters catches
either, and the round trip cannot disagree with the parser by construction.

**There is a copy of the parser in JavaScript**, `mutint_common/staticfiles/js/
mutint_sample_names.js`, so the breseq launcher can show what a name means while it is typed.
The Python is authoritative and the preview cannot misplace anything; `test_sample_names_js.py`
reads the JS case table and asserts Python agrees with it, which catches the two *specs*
drifting apart but not the JS implementation. Running the JS in a browser against the same
table is a verification step, and is how the two divergences recorded in that file's header
were found.

**`Population.name` and `Sample.name` are `CharField`s**, which is what makes the second row
expressible at all: `Ara-1` and `Ara+1` are two LTEE populations that both end in 1, and
`763A` and `763B` are two clones from one time point that differ only in the trailer. Any rule
reducing either to an integer merges rows that are not the same sample -- and a merge is
invisible, because Compare's Fixed set keys a dict on `(time_point, label)` by plain
assignment, so the second sample's mutations simply vanish.

**`Sample.time_point` is numeric**, and is the reason the middle field is the only one whose
*unit* is stripped: `500gen` is 500 because a time point is a genuine ordinal that the Fixed
set sorts by. The unit may sit on either side of the digits -- `500gen`, `day7`, `t12`, `h24`
-- and is discarded from both, because the column is one unit-less number. A middle field with
**no digits at all** (`gen`) is not a time point, so the whole name falls through rather than
being half-read.

**A leading unit used to mean the whole name fell through**, and `t0` is the example this file
carried. The reasoning was that a field with no leading digit is not a number; what it missed
is that a field is often a number wearing its unit on the left, and time points are recorded in
days, generations, transfers and hours. What was widened is where the digits may sit, not
whether there have to be any.

**Spaces are allowed in a population or a sample name.** The parser never had a character rule
-- `Ara 2_500gen_763 A` has always read as population `Ara 2` -- and neither do the columns or
the sample editor, which checks strip, non-empty and length. Only `compose_sample_name` refused
one, so a coordinate somebody could type on the edit page was one no *name* could spell. The
separator is `_`, and `_check_round_trip` still refuses any part whose spacing or underscores
would make the name read back as a different coordinate.

Three rules that look arbitrary and are not:

- **Exactly three underscore-separated fields.** With two there is no telling whether
  `Ara-2_500gen` omits the sample or the population; with four, which extra field is the
  replicate.
- **A-F-I-R stays strict** -- all four dash-separated fields must be integers. It is checked
  first, so a name satisfying both shapes reads as A-F-I-R.
- **A name of neither shape is auto-numbered**: population **`Unspecified`**, **no time
  point**, one sample per distinct source name, and `Sample.description` set to the filename
  so it still displays by name. `_next_sample_number` counts in Python because `Max()` over a
  text column answers `"9"` for a coordinate holding 1 to 10.

  It was population `1` at time point 1, and both were lies that looked like data: `1` sorts
  among the real populations and reads as one of them, and a time point of 1 is a point on an
  axis nobody measured -- Compare would order such a sample against genuine ones.
  `Sample.time_point` is nullable and `ordering.sample_order` already sorted a null one first,
  calling it "a sample nobody has placed yet", which is exactly what this is. **Nothing
  migrates**: samples already on `1` stay there. `samples._optional_time_point` had to learn
  to accept a blank at the same time, or such a sample could be opened in the editor and not
  saved back unchanged.

**Nothing should reintroduce a lenient reader** that turns a field it cannot read into `1`:
a whole drop of non-conforming files then collapses onto one sample. Answering None and
auto-numbering is what keeps a misread name addressable.

**Ordering follows.** A text column sorts `10` before `2`, which on an auto-numbered import
reorders every mutation table's columns. `mutint_experiment/ordering.py` `sample_order()`
is what every sample listing orders by, in core and in mutint-phylogeny: it pads each text
field with zeros for the comparison, so digits sort by value and labels still sort as text.

### A sample's place comes from three sources, asked in order at one seam

`mutint_import/metadata.py` is the second and third of them; the filename rule above is the
last. `gd_import.import_document_as_sample` asks, in order: a **`metadata.csv`** row for this
input, the **file's own header** (`#=SAMPLE`/`#=POPULATION`/`#=TIME` in a `.gd`, `##key=`
lines and `##SAMPLE=<ID=...>` in a VCF, under the synonyms `SYNONYMS` lists), then the
**filename**. The first that answers wins, and `context["placements"]` records which, so
every handler's summary row carries `named_by`.

**The override happens at the seam and not as a relabel afterwards**, and the reason is a
hole rather than a preference: a filename that itself parses would land on the filename's
coordinate first and then be moved, and the next import of that file would find nothing at
its coordinate and mint a second sample. Deciding before the row exists makes a
same-metadata re-import a no-op, because the chain is `get_or_create` on the coordinate.
An optional `sample_type` column (population/mixed, clone/individual/isolate) sets `is_clonal`
through the same placement and outranks the `-p` rule; blank leaves that rule in force.
`description` and the three flag columns (`hypermutator`, `contaminated`, `low_coverage`)
ride the same row and are applied by `_apply_row_details` on every path. A blank
description keeps the placement's own rule -- cleared, so the label is the coordinate -- and
a blank flag cell leaves the flag alone. They are **not** in `SYNONYMS`, which also decides
which `.gd` header keys are placement, so a `#=DESCRIPTION` line still survives the export's
replay. `metadata.write` is the one writer of the format; the archive and the Edit samples
page both call it.
`_place_by_metadata` still has to handle the one transition -- a sample imported before the
metadata existed -- and does so by **moving** it (through `samples.resolve_population` and
`prune_orphans`, not `apply_rows`, which also writes `is_clonal`), unless another sample
already holds the coordinate, in which case it stays and the summary says so.
`source_name` is never touched: it is what re-import and mutint-breseq match on.

**The CSV is read by `run_import`, never by a handler.** It is split out of the paths before
the claim pass, so it is never announced as a unit and never a leftover, parsed, and
installed in a module-level slot through `metadata.applying()` for the seam to ask -- exactly
as `import_progress.reporting()` installs its reporter, and for the same reason: the handler
signature is a published contract. A malformed CSV raises and refuses the whole drop, since
everything under it would otherwise land unplaced; `finalize_upload` maps that to a 400. A
row naming nothing and an input no row names are warnings in `summary["metadata"]`; an input
two rows name is an error for that input alone, raised inside the handler's per-unit
try/except.

**Header fields override the filename field by field**, and a header naming no sample keeps
the filename's -- so the LTEE's `3-30000-1-1.gd`, carrying `#=POPULATION Ara-3` and
`#=TIME 30000`, lands at Ara-3 / 30000 / 1-1. That is what `#=TIME` means in those files,
which is why `time` stays a synonym though breseq's own `output.gd` never writes it. An
exact key beats a synonym, so `#=TIME_POINT` wins over `#=TIME` when a file carries both.
(`#=TREATMENT` was a synonym for population that `#=POPULATION` outranked; it is the
sample's **treatment** now -- see **A sample's treatment is a label** below -- so the
LTEE fixture's `#=TREATMENT LTEE` lands as a treatment rather than being discarded.)
`test_gd_import`'s renaming helpers strip these headers from the fixture, because
those tests are about filenames; the tests that import the fixture as itself let its header
win. A VCF row that names the *file* reaches its sample through an `aliases=` argument at
the seam, for a single-column file only -- for several columns the two cannot mean the same
thing.

### Which import types the Import data page offers

Two rules, because the reasons differ. Both are declared on the handler and applied by
`get_import_types_for(has_reference)`, never in the template, so the tabs and the JSON the
page classifies a drop with cannot disagree:

- `only_without_reference` -- `reference` stops being offered once the experiment has one.
  Establishing a reference is a one-time act; replacing the *annotation* is
  `replace_annotation`, and swapping in a different genome is deliberately shell-only.
- `requires_reference` -- `replace_annotation`, `genomediff` and `vcf` cannot run until there
  is a genome, so **their tabs are not on the strip at all** until there is one. They used to
  stay and say what they were waiting for, on the reasoning that this teaches the order to do
  things in; on a new experiment that is a strip of mostly-dead tabs, each of which errors when
  opened. What is left with no reference is Reference Sequence and Results Folder -- the two
  things that genuinely work then. The page still explains itself: the banner names `.gd` as
  the case it does not cover, and the drop's own file list names the type a stray file belongs
  to, out of the *unscoped* registry, so it can point at a type this experiment cannot use yet.

`breseq_folder` is never blocked: it brings its own reference. Auto-detect is unaffected --
a reference dropped alongside data still runs first on `priority`, which is how a first drop
establishes one. `/import/types/` stays unscoped; it has no experiment to scope by.

**`?accession=` fills the NCBI box, for a page that worked one out and is handing it over.**
mutint-refsniff's Identify Reference from Reads is the first: it used to import the assembly
itself, which meant the one path that knows for certain the experiment has no reference yet was
also the one path that posted `{annotators: {}}` and silently skipped every annotator. It links
here instead, and the person presses Import on the tab where the boxes are.

`accession_prefill` **refuses rather than repairs** -- over 200 characters, or anything outside
`[A-Za-z0-9._,\s-]`, and the whole value is dropped. Stripping the characters out of
`NC_0009<13.3` would leave a string that still looks like an accession and downloads a genome
nobody asked for; an empty box is a visible nothing. The character rule is **not** the security
control and must not be widened on the grounds that something else is: the value goes into a
`<textarea>` through the template, so Django's escaping is what makes it safe. The note under
the box is a fixed sentence of core's own, because core cannot render prose a caller supplied
and has no way to know which page linked here; saying where it came from is that page's job,
before it navigates. And it took a `renderList()` call at load, which nothing had: `renderList`
owns whether Import is enabled, so a server-rendered value sat in the box behind a dead button.

**The order they are listed in is not the order they run in**, and `menu_order` is what
separates the two. `priority` decides which handler runs first and is correctness -- a
reference genome must be established before mutations that are hash-checked against it -- so
it cannot be moved to make the page read better without changing what a mixed drop does.
`menu_order` defaults to `priority`, so a type that says nothing keeps its position; core
lists `.gd` first, breseq folders second, and `replace_annotation` last, that one being the
rarest and least reversible entry. **Only `get_import_types_for` sorts by it** --
`get_import_types()` stays in priority order, because the page walks that list to name what
an unrecognized file *looks* like and wants the handler that would really claim it named
first.

Because both the tabs and the banner are rendered from `has_reference` at page load, a drop
that establishes one leaves the page stale. `finalize` therefore returns `has_reference`, and
the page **reloads** when it flips rather than patching the tabs and the banner in the client,
where the two could drift from what the server would render. The import summary is the only
record that the drop happened, so it rides across the reload in `sessionStorage` under
`mutint-import-summary-<experiment>` and is re-rendered on the way back.

### An import reports itself, sample by sample

An import is long -- `coverage.build_quietly` walks the BAM and runs `bedGraphToBigWig` under a
900-second timeout **per sample**, and the derived-data rebuild after the last one counts every
call in the installation. Reported as a single POST, all of it was a page that had
stopped moving, which is indistinguishable from one that had broken.

`mutint_common/import_progress.py` is the seam. `run_import` **announces every unit before any
handler runs**, and each handler brackets its own work with `begin` / `report`; the Import data page
lists every sample as *waiting* immediately and fills each in as it lands, above a bar counting
samples rather than bytes.

**It polls, and it deliberately does not stream.** A `StreamingHttpResponse` emits by
*yielding*, and progress arrives at `import_progress.report` in a callback several frames below
`run_import` -- a callback cannot yield. Any generator wrapping the import would queue every
event and emit the lot once it had already finished, which is the single POST it was meant to
replace. Streaming would need the import on a worker, which is a different change entirely,
not a progress bar. So `_SessionProgress` writes a snapshot onto `UploadSession.progress` as it goes
and `/import/uploads/<id>/progress` serves it. This works with no worker because **every
progress write lands outside the per-sample `transaction.atomic()` block**, in autocommit, so
the polling connection sees it at once.

Four things about it are load-bearing:

- **A snapshot, not an event log.** The page re-renders whole from whatever the last poll
  returned, so a poll that is slow, lost or doubled costs nothing and there is nothing to
  reconcile. It is also what the pre-listed table wants: a picture of the present.
- **A unit's announced name must equal the `file` key its result carries.** The two are paired
  by position, and the handlers disagree about what that name is -- a directory basename, a
  filename, a path relative to the drop root -- so `list_units` mirrors each handler's own
  reporting rather than there being one rule. `test_import_progress.AnnouncedNamesTestCase`
  pins each of them; getting it wrong renders a row that never fills in.
- **`list_units` exists because a breseq sample is five claimed files and one unit.** Counting
  claimed paths would report five times the work and count nothing anybody waits on.
- **`run_import` sets the cursor per handler** rather than letting reports count themselves. A
  plugin handler is free to report nothing -- its rows still arrive in the final summary -- and
  without an explicit cursor its silence would shift every row after it.

Progress writes are swallowed on failure, and a failed poll is a skipped tick rather than an
error. Commentary must not be able to fail an import, and the finalize response stays the
authority on what happened.

### Every sample lands, and it took three things

**Two of the three are left, and the reason to keep them changed rather than expired.** This
section is the history of a SQLite failure, and the suite is on PostgreSQL now; read it for why
`import_lock` and `retry` exist, not for what they defend against today.

- **The backend piece is gone.** `mutint_common.db.sqlite_immediate`, then
  `OPTIONS={'transaction_mode': 'IMMEDIATE'}`, then nothing: PostgreSQL has no deferred-`BEGIN`
  refusal to work around.
- **`retry` matches SQLSTATE now** (`40001`, `40P01`, `55P03`), not message text. It matched
  SQLite's and MySQL's wording, so on PostgreSQL it recognized *nothing* while still reading
  like live protection. Matching PostgreSQL's wording would be the same bug one step on --
  the server translates messages under `lc_messages`. Its premise is stronger here than it was:
  MVCC produces serialization failures a single-writer database structurally cannot.
- **`import_lock` stays, and its stated reason is now the wrong one.** It was justified by
  "SQLite permits exactly one writer". What it actually buys, and buys more dearly now, is that
  it makes the suite's unconstrained `get_or_create` calls -- `Experiment` and `Project` --
  and `_next_sample_number`'s unlocked read-then-write **unreachable by two importers at
  once**. SQLite's whole-database lock hid that; MVCC does not. Do not remove it on the
  grounds that its original justification expired.

**A poll must not write.** Measured on SQLite before the move, and the reason stands: a
writing poll queues behind the importer's transaction, so with `SESSION_SAVE_EVERY_REQUEST`
writing one `django_session` row per poll the page showed *Scanning the uploaded files for
samples…* for the entire run and the table arrived with the result -- starved, not slow.
`mutint_common/session_middleware.py` is a `SessionMiddleware`
subclass that skips the save for a request that sets `mutint_skip_session_save`, and
`upload_progress` is the only thing that sets it. **Deliberately not
`SESSION_SAVE_EVERY_REQUEST = False`**: that would fix one endpoint by changing when everybody
gets logged out.

**What survives all three is reported, not silent** -- a sample that still cannot be written
appears in the status table with its error. That is
the honest ceiling here: everything lives inside one request, so none of it survives a crash or
a restart. A literal guarantee is durability of the *work item*, which means moving the ingest
onto the queue -- see **What is still on the request path** in the suite `CLAUDE.md`.

**A page must be able to end an import without being told.** The finalize response is the
authority on the summary, and it can simply never arrive -- a dropped connection, a restarted
server -- which would leave the page polling a finished import for as long as it was left
open. `upload_progress` reports the session's own state, so a snapshot reading `finalized` or
`failed` ends the polling and renders what the snapshot holds. Deliberately *not* the success
alert: the snapshot knows what this drop imported, not what the experiment now totals, and
inventing that would be a second answer to what the summary already answers properly.

**A late poll must not wipe the finished page.** `clearInterval` stops the next tick, not the
one already in flight, so a poll that resolves after the summary has rendered would redraw the
table from a snapshot taken before the end, success alert and all. `stopPolling` bumps a generation counter and a poll
whose generation is stale discards its own result.

**A re-import says what it displaced.** Importing a sample the experiment already holds is
allowed and destructive -- `_database_gd_mutations` clears the sample's calls before
writing its own, which is how a corrected breseq run supersedes the one before it, and
`test_reimport_is_idempotent` pins it. What it must not be is silent, so the row carries
`replaced`, the number of calls removed. That is **not** the same as two folders of one
name inside a single drop, which is refused outright: there, neither is an update of the other.
It is also deliberately not a `warnings` entry -- those are lines the parser could not read, and
the page says so in as many words.

**A reference genome has no mutation count, and reporting 0 says something false** -- it
reads as a mutation file that landed nothing. The entry sets `mutations` to None and declares
`kind=KIND_REFERENCE`
(`mutint_common/import_registry.py`) instead; the page prints **Reference** in that column and
uses it for the headline when the drop imported no mutations. The kind rides through
`import_progress` onto the `UploadSession` snapshot as well, or the row would say one thing
while the import ran and another the moment it finished. Absent `kind` means the count is a
mutation count, which is every other handler -- so no plugin's handler changed.

`replace_annotation` claims only GenBank and GFF3, not FASTA. A FASTA is sequence with no
features, so there is nothing in one to install.

### A GenBank's contig names come from its LOCUS line

`annotate/genbank.py` takes each record's `seq_id` from **LOCUS** (`record.name`,
`NC_000913`), not from **VERSION** (`record.id`, `NC_000913.3`). breseq does the same
(`reference_sequence.cpp` `LoadGenBankFileHeader`), so every seq_id in a `.gd` it writes is
the unversioned one — and `LoadedReferenceSequences.add` matches names **exactly**, on purpose, so
a reference that called the contig `NC_000913.3` would reject every one of those `.gd` files.
Taking VERSION would make a GenBank and breseq's own GFF3 of the same genome disagree about
what its contigs are called, which is the one disagreement the whole normalization design
exists to prevent.

The VERSION accession stays in `references.sequences` as an alias, so a lookup by either
spelling resolves. It is an alias only: `_sequences_of` and `render_breseq_gff3` both dedupe
by object identity and emit `annotated.seq_id`, so the canonical name is what gets stored and
hashed.

Existing references are untouched — their GFF3 was rendered when they were established. A
GenBank re-imported through `replace_annotation` against a reference established under the old
rule renames its contigs, which is exactly the case `reference_rename` asks about before
proceeding.

### A contig's name is stored in breseq's safe spelling

breseq rewrites every seq id it loads (`reference_sequence.h` `safe_seq_id_name`): only
letters, digits, `.`, `_`, `-`, `+` and U+2212 are kept, anything else becomes `_`, runs of
`__` collapse to one (its junction divider), and leading and trailing `_` go. It applies that
to `##sequence-region` lines and FASTA headers -- **and not to column 1 of a GFF3 feature
row**, which it reads verbatim. So a stored GFF3 naming a plasmid `P-Ant1_(_ColE1` everywhere
made breseq register `P-Ant1_ColE1` with the sequence and a second contig under the raw name
from the feature rows with none, and `VerifySequenceFeatureMatch` refused the whole reference
with *No sequence found*. breseq never meets this with its own output, whose writer only ever
writes names it already rewrote; MutInt's writer did not.

breseq's own loader sanitizes feature rows too since October 2026, and
`breseq CONVERT-REFERENCE --list-seq-ids` prints each sequence's name in the file beside the
id breseq uses; `BreseqConformanceTestCase` runs it where breseq is installed and holds the
port to the answer, skipping standalone. The set is ASCII only on both sides: breseq's
carried a Unicode minus sign for years, which as a byte set let other characters sharing
one of its bytes through half-rewritten.

`annotate.model.safe_seq_id` is the port, applied at every point a name enters the model --
the GenBank loader's LOCUS name and VERSION alias, `load_gff3`'s FASTA ids and feature rows,
and `reference.parse_fasta` for a bare FASTA -- so no stored id is one breseq would alter. A
second reason is the `.gd`: breseq names contigs in its output by the rewritten form, and
`known_seq_ids` compares exactly, so a raw stored name would refuse breseq's own calls
against it. `LoadedReferenceSequences.renamed` records each `(original, safe)`,
`normalize_references` returns them as `RenamedContig` beside the duplicates, and the Import
data page shows one on the file's row; two names of one file collapsing onto one safe name are
refused rather than merged. `reference_rename._validate_name` refuses a rename to a name
breseq would rewrite, naming the safe form, which is also the way out for an experiment that
already holds a raw name: `./mutint rename_contigs` to that spelling.

### Telling someone they picked the wrong type

The one mistake worth engineering for is a `.gd` chosen as a reference genome, or the reverse:
those are the two things an experiment is made of, and each parser's own words for the other
("No GenBank records found in: ...") name what failed rather than what to do. Three layers,
each catching what the one before it cannot:

- **Before anything uploads**, `renderList()` in `import/import.html` groups the files the chosen
  type declined by what they *do* look like, and names the type they belong to -- including a
  type this experiment cannot use yet ("...which needs this experiment to have a reference
  genome first"), which is why the page embeds the **unscoped** registry as
  `all_import_types` alongside the scoped `import_types` that fills the tabs.
- **Server-side, by pattern**, `import_registry.identify()` turns `run_import`'s "not
  recognized as Reference genome" into "...it looks like GenomeDiff mutations, so import it
  with that type". Patterns only, never a handler's `detect`: the job is to name a likely
  alternative, not to re-decide what the file is.
- **Server-side, by content**, `mutint_import/sniff.py` reads the first non-blank line, which
  is where all four formats declare themselves. This is the layer that survives a wrong
  extension: a `.gd` saved as `.gbk` passes every pattern check above and is caught by
  `reference.detect_format`, and a GenBank named `.gd` by `gd_import._parse_document`.

The sniff is deliberately narrow. It overrides the extension only to *refuse*, never to route:
`detect_format` still trusts `.gff3` over content, and auto-detect still routes on `patterns`.
Only a positively identified other format is refused, so anything whose first line declares
nothing is still the parser's to judge.

### The genome browser

`mutint_sample/views/browse.py` renders igv.js for one `MutationCall` at
`/mutations/browse?mutation_call_id=<pk>`, linked from every mutation-table frequency cell whose
sample has `bam_stored`.

**It also opens at a bare position**: `?sample_id=<pk>&locus=<contig>:<start>-<end>` is the
third spelling, for a place no mutation names -- what a link from evidence breseq could not
assign to a mutation needs (mutint-breseq's Evidence tab). The page then draws no row at the
top, the Samples menu has no `*`, and the contig is checked against the reference's own
`seq_ids` so a mistyped one is a 404 here rather than igv quietly showing nothing.
`locus.parse_locus` reads the spelling igv takes, thousands separators included.

Two things are easy to get wrong and fail *silently* — an empty track, no error:

- **Every track needs an explicit `format:`.** The routes end `/bam`, `/fasta`, `/gff3` and
  carry no file extension; igv.js otherwise infers format from the extension.
- **Every indexed track needs an explicit `indexURL:`.** The store renames breseq's
  `data/reference.bam.bai` to `aligned.bam.bai`, so igv.js's default `<url>.bai` derivation
  would be wrong even if the URLs had extensions.

`igv.min.js` is vendored in `mutint_common/staticfiles/js/` and loaded from the browse template
only — it is ~1.4 MB and no other page needs it.

### A component can put a panel on the Overview

`mutint_common/panel_registry.py` is the registry that lets an app put **its own rendered
content** on a core page rather than contribute a link, a heading, a handler
or a name. An app registers from `AppConfig.ready()`:

```python
register_overview_panel(self, name='example', title='Example',
                        template='example/panel.html', context=example_panel_context)
```

`/stats` draws the heading and the rule; the panel's template is the **body only**, so two
components cannot disagree about what a section there looks like.

**It exists because a component that is one panel and not a page had no seam.** The other
way to be seen is `register_plugin_urlpatterns` plus `register_nav_item`, which is what
mutint-compare is. `context_registry` gets *context* onto an experiment view and stops there:
some template must already be written to render it, which is exactly the compile-time
knowledge of a plugin core is built not to have. Core's own Storage panel comes through it, and
`mutint-example` is the plugin to copy one from.

Four things about the mechanism:

- **A template plus a callable**, not HTML in a setting, for the reason `about_registry` gives:
  a template ships inside the app and a deployment overrides any component's panel by writing
  a file at the same path.
- **The callable takes `(experiment, request)`**. The request as well, because a panel may
  legitimately depend on the query string.
- **Each panel renders on its own**, rather than every panel's context being merged into one
  dict for `{% include %}` to sort out: two panels using the name `data` would otherwise
  silently read each other's. It is also what makes the isolation below expressible at all.
  `request=` is passed to the renderer, so a panel sees the same `mutint_version`, user and
  static configuration as the page around it.
- **A panel that raises is dropped with a logged warning** and the rest of the page renders --
  the posture `nav_registry` takes with a `url_name` that will not reverse. The trade is that
  a broken panel is quiet, which is why the warning names the app and the panel: the symptom
  is a missing section, which nobody can work backwards from.

Ordering is INSTALLED_APPS order with no parameter, as with `nav_registry` and
`about_registry` -- a panel's position is cosmetic.

**Core's own tests may only assert on the panels they register**: assembled, a plugin's
panel may be in the list too. Same rule as the About and nav tests.

### The mutations are drawn from the database, not from a file

`mutint_sample/tracks.py` builds igv features out of database rows, so the browser draws the
calls the reads were opened to look at, not only the reference, the gene track and the reads.

igv takes features as an inline array, so this needs **no route, no store whitelist slot and
no `EXTENSION_CONTENT_TYPES` entry**. The module is pure, in the shape `locus.py` and
`functional_change.py` are, and reads `values_list` tuples rather than model instances.

One track is offered: **Mutations** (`annotation`, colored by `functional_change_bucket`).
A second, **Mutations by sample** (`seg`, one row per sample in `get_ordered_sample_queryset`
order), is still built by `sample_features` and **switched off** by `DRAW_SAMPLE_TRACK = False`.

**A switch rather than a deletion, and the distinction is the point.** What was decided in use
is that the per-sample band did not earn the vertical space it took under the Mutations track
-- not that it is wrong. `sample_features` is unchanged and still tested directly, so flipping
the flag restores a working track rather than resurrecting code that has rotted meanwhile.
`browse.html`'s `showSampleNames: true` is the other half of the switch and is kept for the
same reason: without it a seg track comes back with unlabeled rows, which is subtle enough to
be worth not rediscovering. `test_tracks.py` asserts both halves -- that only Mutations is
offered, and that `sample_features` still returns features -- so the day the flag moves, the
failure says which half moved.

Each track config carries an **`id`** (`MUTATION_TRACK_ID`), which is how the page finds the
clickable track without matching on the label a reader might reword.

**Coordinates are the trap.** igv features are 0-based end-exclusive; GenomeDiff positions are
1-based inclusive. `start = start_1 - 1`, `end = end_1`. Wrong, it draws every mutation one
base from where it is, beside the gene it is actually in, and nothing looks broken.

**Both are reached through the calls, not through `Mutation.experiment`.** That column can
be null, and a mutation observed in an experiment while owned by none would vanish from a
track filtered on it. Going through the calls also makes both ancestor-subtracted, which is
correct: an ancestral mutation is in every sample by construction.

**The per-sample track marks presence, and deliberately does not encode frequency in color.**
igv's `seg` scale is diverging around zero and built for
log2 copy ratios: raw frequencies in [0, 1] paint 5% and 100% the identical blue; mapped into
[0.35, 1.5] they rendered *lighter* as frequency rose; a symmetric [-1.5, 1.5] track rendered
*darker* toward both ends. Those are only consistent if the track **autoscales to its own data
range** -- which is the disqualifying property, not any particular direction: the same
frequency would look different on two experiments' pages and nobody could learn to read it.
Every feature carries `value = SEG_PRESENT` and the frequency rides alongside for igv's popup,
where it is a number rather than a suggestion.

`showSampleNames: true` is set on the browser, or a seg track draws its rows unlabeled.

**The sample label cannot come out of `values_list`.** `label` is a property falling back
from the sample's description to a computed coordinate, so pulling the description column
instead yields NULL for every sample without one and collapses the whole experiment onto a
single row. One small query for the samples and a dict; there are tens of them, not
thousands.


### Coverage comes from a BigWig, not from igv

A sample contributes **two** tracks: a `wig` track on its stored `coverage.bw`, and the
alignment track, at adjacent `order` values so they read as one block. The reason is that
`checkZoomIn` gates the *whole* alignment track on `visibilityWindow` — igv's own coverage row
is inside that track, so it is taken away with the reads. Coverage at a whole-genome view is
therefore impossible from the BAM alone, and asking for the reads instead is what exhausts the
tab.

The alignment track sets **`visibilityWindow: 4000`**, overriding igv's own 30 kb default, so
reads stop drawing above a 4 kb span while the BigWig keeps going at every zoom.

The **Display menu decides which tracks are loaded**, not which rows of one track are shown.
That distinction is the whole feature: *Display Coverage Only* does not load the alignment track
at all, so **no BAM request is made**. It changes track identity rather than a flag, so choosing an item reloads whatever is showing.

**The alignment track's own coverage row is off wherever the BigWig replaces it**
(`showCoverage: !t.coverageURL`). igv draws one inside every alignment track, which would
show the same depth twice in one column -- and since coverage weights reads by `1/X1` the two
do not even agree: igv counts every alignment once, so its row towers over a repeat while the
BigWig does not, and two coverage rows disagreeing is worse than either alone.

Kept where there is *no* BigWig -- a sample imported before coverage existed, or one whose
derivation failed -- because igv's row is then the only coverage that sample has. Unnormalized,
but better than none, and `./mutint coverage` is what replaces it.

A sample imported before coverage existed simply has no wig track until `./mutint coverage` runs.

**Each alignment counts 1/X1, not 1**, and that is most of what `mutint_import/coverage.py` is
for. X1 is breseq's redundancy tag: how many places the read mapped equally well. A read
matching all ten copies of an IS element is written to the BAM ten times, once per copy, so
counting each as 1 gave every copy ten times its real depth and the trace was dominated by
repeats. Weighting by 1/X1 is breseq's own rule -- `coverage_output.cpp` accumulates
`unique_cov++` at redundancy 1 and `redundant_cov += 1.0/redundancy` otherwise, and reports the
sum -- so the browser now agrees with breseq's own coverage plots.

**A read with no X1 counts 1**, which is breseq's rule too (`alignment.cpp`: *"Defaults to 1
when custom breseq tag is missing"*). So a BAM from anything else is unaffected, and a test
asserts the derivation reproduces what `bedtools genomecov -ibam -bg` produces for one.

Three things about it are load-bearing:

- **`bedtools` is gone and `pysam` replaced it.** `genomecov` cannot express a per-read weight
  -- its `-scale` is one factor for the whole file -- so the counting moved in-process. Only
  `bedGraphToBigWig` is still external. The obvious alternative, `bedtools bamtobed -tag X1`,
  **must not be used**: on a BAM whose reads lack the tag it writes a partial line, prints its
  error into the middle of its own stdout, and **exits 0**.
- **The tag is not stored as the type it is written as.** breseq spells `X1:i:<n>` in SAM text,
  but htslib stores an integer aux tag in the narrowest type that fits, so in the file it is
  `C`. Measured on a stored BAM, bowtie2's own `AS:i:` is `C` (and `c` when negative), never
  `i`. A hand-rolled reader matching type `i` would find no tags, weight every read 1 and report
  success -- the unnormalized answer, silently. `read.get_tag()` is htslib's own decode; that is
  the main reason this is a dependency rather than forty lines of struct parsing, and
  `test_coverage` pins both the storage type and every integer width.
- **pysam's failures have to become `CoverageError`.** It raises `ValueError` for a header it
  cannot parse, which is not in `build_quietly`'s except clause -- so untranslated it escaped
  and failed the whole sample import over a coverage track. A sample keeps its reads whether or
  not its coverage builds; there is a test.

**Nothing records which rule a stored BigWig was built under**, deliberately -- no column, no
migration. So every file built before this change is still the old unnormalized kind until
`./mutint coverage --force` re-derives it, and the only thing that can say whether a rebuild
changed anything is the tally that command now prints per sample: how much of the BAM was
redundantly mapped, or that it carried no X1 at all. That last line is the answer to "I rebuilt
and the repeats still spike" -- only breseq writes the tag.

**igv builds its entire UI inside a shadow root on `#igv-browser`**, with its own stylesheet
adopted there (`attachShadow({mode:'open'})` + `adoptedStyleSheets`). Two consequences, both of
which will waste an afternoon if you do not know them:

- **No rule in `browse.css`, or any document stylesheet, can style anything igv draws.** The
  class lands on the element and the rule silently never applies. Styling igv's internals means
  handing the rules to the shadow root — `browse.html` appends a `<style>` there for the mutant
  tint. A rule for `.igv-track-label` sitting in `browse.css` looks correct and does nothing.
- **`document.querySelector` cannot see igv's DOM.** `document.querySelectorAll('.igv-track-label')`
  returns nothing while igv is fully rendered; you have to go through
  `document.getElementById('igv-browser').shadowRoot`. Anything checking igv's rendering — a
  headless probe especially — will otherwise conclude igv never rendered at all.

The **sample menu** is a dropdown over every sample in the experiment with an alignment, the
one being viewed included: it is shown and hidden like the rest, so *Hide all samples* leaves
only the reference and gene tracks. **Clicking a row toggles that one sample** -- it runs
`mutintSelectList` in `{toggle: true}` mode, matching the Tracks menu beside it, because a
plain click that showed one sample by unloading every other has no gesture that puts them
back. The four presets set the whole selection, which is what makes them presets. The page
opens on the clicked sample alone, or with `?samples=mutant` on every sample carrying the
mutation -- the *Show mutant samples* preset applied at load, through `is_shown`, which is
what the Compare table's Type cell asks for. It has the same shape as the column menu on the Metadata
page -- DataTables' colvis collection -- a `ul.dropdown-menu` of `<li><a>` where a showing
sample is `active` on its `<li>`, so Bootstrap's own `.dropdown-menu > .active > a` paints the
row and there is nothing to restyle. (DataTables does put `#717171` on the active `<li>`, but
its `<a>` covers the row, so that gray is never the color you see; do not copy it.) The rows
are links only so Bootstrap styles them, which is why the click handler stops the default as
well as the propagation. Three things about it are load-bearing:

- A sample's track is held as the **promise** of it, not the track. *Show all samples* fires
  every `loadTrack` at once, and a plain "have I got it yet" test would load the same BAM twice.
- Every track config carries an explicit **`order`**, or igv appends a re-shown sample at the
  bottom of the stack instead of returning it to its place in the menu.
- The menu subscribes to igv's **`trackremoved`**, because igv removes tracks by itself too —
  its per-track gear menu has *Remove track*, and a track that fails to load is discarded the
  same way. Without it the box stays ticked for a sample that is no longer on screen.

Every alignment track also sets **`showSoftClips: true`**, which igv defaults to off. The page
exists to look at one called position, and a clipped end is often what explains the call. It is
the same flag the track's gear menu toggles, so it can still be turned off per track.

Beside it a **Display** menu sets reads only, coverage only, or both -- on every alignment
track showing, and as the default the next one loads with. It is deliberately stateless: igv's
own gear menu can change a single track afterwards, so no one value would be true of them all,
and the menu never marks a current choice. The flags are igv's own `showCoverage` and
`showAlignments`, the pair its gear menu toggles, so a track configured with them starts the way
the menu would set it.

**Do not copy igv's own height recipe** for that menu. It adds `coverageTrackHeight` to
`alignmentTrack.height`, which is the reads' *current* box rather than the space they are owed,
so a round trip through coverage-only ratchets a track down and leaves it there. Remember the height the track had while its reads were showing and hand
igv that total instead; it divides the space itself.

A `*` marks the samples the mutation is **in**, using the mutation table's own rule
(`present=True`) rather than a second one, so it agrees with the filled cells back on
`/mutations`. A MutationCall row alone is not enough: one with `present=False` records
that the mutation was looked for and found absent, and one with `present` null records nothing
either way. The same `*` is prefixed to the igv
track name, so a stack of pileups says which of them carry the call — igv puts no constraints on
a track name. In the menu a sample without one gets a same-width empty span so the names stay in
a column; on the track there is deliberately no such padding, because an igv track label is its
own shrink-to-fit badge with centered text and has no column to align to.

#### Clicking a mutation makes it the page's mutation

The Mutations track draws every mutation in the *experiment*, so a click on one is a request
to look at that mutation -- which is exactly what the breseq row at the top of the page and
the `*` flags in the sample menu are about, so both follow the click.

**Swapped in place, not navigated to.** A page load would rebuild igv and re-fetch the BAM in
order to show a locus already on screen. `/mutations/browse/at` (`browse_at`) returns the new
row's HTML, the ids of the samples calling it, and the URL; the page replaces `#mutation-row`,
rewrites the menu's flags, retints igv's track labels and `history.replaceState`s the address.
**The locus is deliberately not moved** -- you clicked the feature, so you are looking at it.

`table_html` is rendered from the same `build_rows` call and the same
`breseq_table/_mutation_table.html` the full page uses, so a swapped-in row cannot drift from
a loaded one. `breseq_table.js` delegates from the document, so the Show button on a wide
deletion's gene list survives the swap with nothing to re-bind.

**The page has a second address, and this is what needed it.** `?mutation_id=&sample_id=` names
a mutation and a sample separately, because a mutation the sample does *not* call has no
`MutationCall` to name -- and the track offers plenty of those. `_resolve` takes either
spelling and `?mutation_call_id=` stays canonical, so every existing link is untouched. The
pair is checked to be one experiment's: two ids arrive from the client, and nothing else stops
a mutation from one experiment being paired with a sample from another.

**A missing call needed no new rendering path.** `_frequency` already answers
`("", False)` for a null frequency, so an **unsaved** `MutationCall` renders the row with
an empty Freq cell and `breseq_report.py` did not change. Nothing announces "not called in
this sample" either -- the Samples menu already says so, because the `*` follows the mutation
and the current sample is simply left without one.

**The `*` in a track's name is recomputed, not baked in.** It is part of the name
`sampleTracks` builds, and the page's mutation can now change under an already-loaded track --
so `markMutantTracks` strips any leading `* ` and re-adds it, rather than knowing what a
sample's two tracks are called.

igv's `trackclick` hands an annotation track the features actually under the cursor. Its
return value decides the popup: `undefined`/`true` gives igv's own, a string replaces it, and
**anything else suppresses it** -- so the popup is dropped for a mutation we switched to,
where the row at the top of the page is the fuller answer, and left alone for every other
track.

#### The Tracks menu, because a removed track could not be got back

Genes and the database tracks are handed to igv once, at `createBrowser`, and igv's own
per-track gear menu has *Remove track*; without a menu of their own, removing the Mutations
track by accident means reloading the page.

`#track-menu` lists every non-sample track, ticked when it is on screen. It is built from
`[GENE_TRACK].concat(dbTracks)` rather than hardcoded, so it lists what the page actually
loaded -- an experiment with no mutations offers Genes alone, and a re-enabled
`DRAW_SAMPLE_TRACK` appears in it with no edit here.

**Deliberately not a Reset button.** Getting a track back should not cost the sample selection
you had arranged or send the Display setting back to Both, and it does not touch either.

**Independent toggles, so not `mutintSelectList`.** That helper is a *selection*, where a plain
click means "only this row"; these are checkboxes. It is a plain `ul.dropdown-menu` whose rows
carry `active`, which Bootstrap's own `.dropdown-menu > .active > a` paints -- the same thing
the sample menu relies on -- and the click handler stops propagation so the menu stays open
across several toggles.

Two things it gets right that are easy to get wrong:

- **`GENE_TRACK` is hoisted out of the `reference: {tracks: [...]}` literal** and given an
  explicit `order`. Without the hoist the menu would hold a second copy of the config to drift
  from; without the order igv appends a re-loaded track at the bottom, so a recovered gene
  track would come back underneath the reads it belongs above.
- **`trackremoved` is the single place a row unticks** -- this menu's own hiding does not clear
  the class itself, it removes the track and lets the handler do it. igv removes tracks by
  itself too, and two paths writing the same class is exactly how a tick comes to disagree with
  what is on screen, which is the fault this menu exists to make visible. igv runs every
  handler registered for an event and takes the first one's return, so this sits beside the
  sample menu's handler without either knowing about the other.

All four margins round the browser are the same 25px; the header trim that makes the top one
work is in `common.css` and applies to every page (see **The shell's two widths**).

### Everything the browser loads is served from here

`mutint_common/staticfiles/vendor/` holds every third-party asset, with
`vendor/VENDOR.md` recording the source URL and sha256 of each. **This is what makes "works
with no outbound network" true.**

**Versions are frozen at exactly what the CDNs were serving** -- jQuery 1.12.4, Bootstrap
3.3.7, DataTables 1.10.x, several of them long EOL. Making the app work offline
and modernising a decade-old front end are separate problems; doing both at once leaves no way
to tell which half broke a page.

`mutint_common/tests/test_offline.py` fails on any `<script src>` or `<link href>` naming an
external host in a first-party template. It matches **asset loads only** -- a plain
`<a href="https://ncbi…">` is an ordinary link that costs nothing offline -- and it strips
Django comments first, because a commented-out include is not a load (`overview.html` carries
one). Two exemptions, each with its reason in the file: NCBI's sviewer (below), and Google
Analytics, which renders only inside `{% if GOOGLE_ANALYTICS_TAG %}` -- the setting defaults
to `''`, and a deployment that never asked for analytics must not report to Google.

Four things about the vendored layout are load-bearing:

- **A stylesheet drags its fonts with it.** Font Awesome asks for `url('../fonts/…woff2')` and
  Bootstrap for `url(../fonts/glyphicons-…woff2)`, so each `css/` keeps a `fonts/` sibling.
  Flatten the layout and every icon becomes a blank box **with no error at all** -- the page
  renders, the glyphs are simply gone.
- **The two DataTables bundles are the only files not byte-identical to their source.** They
  embed Bootstrap and reference glyphicons at an *absolute* `/Bootstrap-3.3.x/fonts/…`, which
  resolves against `cdn.datatables.net`'s root and would 404 from ours; their `url()` paths were
  rewritten to a `fonts/` directory beside each bundle. `VENDOR.md` says so, and its hashes are
  of the rewritten files.
- **`sweetalert` is pinned at 2.1.2.** It came from an unversioned `unpkg.com` URL, under
  which a major release would have changed the `swal()` API under ten templates with no
  commit here.
- **The four DataTables bundles stay distinct.** The pages differ in which extensions they use,
  so consolidating them is a behavior change wearing a cleanup's clothes.

`?v={{ asset_version }}` is deliberately **not** applied to these: every vendored path already
carries its version, so a release cannot serve half of one version and half of another.

`test_templates` asserts it can still find the asset it guards, and that is the general
lesson: a guard that cannot locate its subject must say so rather than pass vacuously.


### The NCBI Sequence Viewer, and the check that has to come first

`mutint_sample/views/ncbi_view.py` renders NCBI's own Sequence Viewer at one mutation's locus, at
`/mutations/ncbi?mutation_id=<pk>`. It is the companion to the genome browser above: that page
shows a mutation as *reads*, this one shows it in *curated annotation* -- the genes, operons
and features NCBI holds, which the stored GFF3 track cannot supply because it carries only
what breseq's reference happened to annotate.

**A `Mutation`, not an `MutationCall`.** That is the one structural difference from
browse, and it follows from the page drawing no sample data at all: the Reference Seq cell it
is reached from is a property of the mutation's row rather than of any sample column.
`sample_id` is accepted and used only to keep the way back pointing where somebody came from.

**Nothing is drawn until the contig's sequence has been confirmed against NCBI**, and that
check is most of the feature. The reason is that getting it wrong is not a visible failure: a
near-miss accession -- a different *E. coli* strain, a different assembly version -- renders a
completely convincing page pointing at the wrong gene.

#### There is no accession stored anywhere, and that is deliberate

`mutint_import/annotate/genbank.py` `_record_seq_id` takes a GenBank's **LOCUS** name
(`NC_000913`) and not its **VERSION** (`NC_000913.3`), because breseq does the same and every
seq_id in a `.gd` it writes is therefore unversioned. The VERSION survives as an in-memory
alias in `load_genbank` and is never persisted -- `sequence_entries()` writes `{id, length,
sha256}`, and `seq_ids[].aliases` is written only by `reference_rename._record_aliases`.

So a contig name is an accession *by convention*, and conventions are what silently draw the
wrong gene. **Nothing here infers one.** There is no regex and no candidate: a person with
write access states which NCBI record a contig is, and the sequence decides whether they were
right. (A reference *downloaded* from an accession is the one case where the answer is known
without asking, and it is still not an inference from a name -- see **An accession can be an
input, not only a claim** below. Nothing about a file path changed.) A pattern strict enough to reject `REL606` would also reject accession formats it was
not written for, and that failure is invisible -- the contig simply never becomes eligible.
Letting NCBI answer "no such record" is simpler and more honest than encoding its namespace
here.

`Mutation.ECOCYC_ACCESSION` + `is_ecocyc_gene()` are the pre-existing version of this idea,
hardcoded to K-12 and unchecked. This feature deliberately does not follow them and does not
touch them.

#### The check is a verification, not a search

`mutint_sample/ncbi.py`, two stages, cheapest first:

1. **esummary** -> `accessionversion` and `slen`. A length that differs is a definitive no,
   settled for one small request with **no genome downloaded** -- which matters, because a
   wrong accession is the common case.
2. **efetch**, streamed, hashed incrementally, compared to the `sha256` already in
   `seq_ids`. Equal is VERIFIED and stores NCBI's *versioned* accession; unequal at equal
   length is MISMATCH, which is the interesting case.

**No local file is opened at any point.** `seq_ids[].sha256` already is the per-contig digest,
so the comparison is a stored hash against a downloaded one.

Two consequences of it being a verification rather than a search, both worth knowing before
extending it. It **cannot discover** an accession, so a locally-named assembly stays unusable
until somebody states what it is -- the accepted cost of never guessing. And **the sequence
never leaves the deployment**: we send an accession and receive a genome. A BLAST-style
lookup would be the other way round, which for an unpublished ALE reference is a different
proposition entirely.

**`match_records` is the same verification asked the other way round**, and it is what the
Reference page runs. `verify` takes one contig and one claimed accession; `match_records`
takes the *experiment* and a list of records -- `{accession, length}` as
`ncbi_fetch.resolve` returns them, an assembly accession expanded to every sequence it
lists -- and finds which unverified contig, if any, each record's bases are. Length first,
so a record the length of no contig costs no download; then `_fetch_digest` **one accession
at a time**, because `sequence_digest_stream` merges every record of one efetch into one
digest, and a batch would hash a concatenation. A hit is `record_verified` under NCBI's
accession. The difference that matters: **nothing in the input claims which contig a record
was meant to be, so a record that matches nothing is unused and no MISMATCH is written.**
`verify` and `check_and_store` stay for `./mutint ncbi_accessions`, which still names one
contig.

`sequence_digest_stream` is a **second implementation** of `reference.sequence_digest`,
written so a genome is never held whole in memory. Two digest functions that can disagree
would make every verdict meaningless while still looking like it worked, so their agreement
is a test rather than an assumption.

#### The verdict is keyed on the bases

`DatabaseSequenceLink.sha256` is the key -- not the contig name, not the experiment.
**The verdict therefore cannot outlive the sequence it was about**: there is no path by which
a stored accession survives onto different bases. It also means the same genome in ten
experiments is verified once, and that a contig **rename needs no hook**, because a rename
does not change the bases. (Extra keys on `seq_ids[]` would have worked too, but would need
`_update_sequence_fields` taught to carry the accession across a rewrite the way it already
carries `aliases` -- an invariant maintained by hand, in the function whose job is to rewrite
that list.)

**The key is `(database, sha256)`.** Nothing above is NCBI's: a contig could be confirmed
against ENA, DDBJ or an institutional archive and the digest key, the four failure states and
"a name is never the evidence" would all read the same. What *is* NCBI's is the protocol and
the viewer, so **the model is named for the concept and the module for the protocol**:
`DatabaseSequenceLink` beside `mutint_sample/ncbi.py`.

`database` is a discriminator, **not a plugin seam**. There are two values, both NCBI's --
`"NCBI-nucleotide"` and `"NCBI-assembly"` (see **A contig knows which assembly it is part of**
below) -- and one module that speaks to NCBI; a database run by anybody else is a sibling of
`ncbi.py`, never a branch inside it. The lookups (`record_for`, `records_for`,
`check_and_store`, `verified_contig_names`, `contig_states`) all take `database=` and default
it, and `records_for` still keys its answer by digest alone -- unambiguous *because* the query
is scoped. `verify()` deliberately takes no such argument: it is eutils and could not honour
one. What the column buys today is only that the table stopped presuming, so adding the second
database is a row rather than a migration unpicking a unique constraint.

Stating an accession is a **cross-experiment write**: someone with write access to experiment
A supplies a candidate experiment B then reads. That is safe because the candidate is not the
answer -- NCBI's sequence is -- so a wrong proposal becomes a rejected verdict, never a wrong
one. The POST is gated on `can_edit_experiment`, not `can_edit_project`: it writes, and a
predicate handed the project cannot see the lock that lives on the experiment.

A missing row means UNCHECKED, so nothing needs backfilling. Failures are stored too: a
MISMATCH somebody already paid for should not be re-fetched by the next reader.

#### The page never blocks on NCBI, and never renders a viewer it has not earned

Verification happens on demand -- a button on the page, or `./mutint ncbi_accessions` -- and
the page renders instantly from the stored verdict, the posture `./mutint coverage` takes.
Four states, each decided in the view and handed to the template as a boolean, and **the
sviewer `<script>` is absent from the page in all four non-verified ones**, the same
discipline `browse.html` applies to `igv.min.js`.

**The script is remote and cannot be vendored.** `https://www.ncbi.nlm.nih.gov/projects/
sviewer/js/sviewer.js` is a client for NCBI's own backend, so the page needs
ncbi.nlm.nih.gov reachable whatever we do with the file -- this is mutint-core's only runtime
CDN dependency. A deployment with no outbound network never reaches VERIFIED, so it never
renders the script either.

**`v=` and `mk=` are written with literal `:` and `|`**, as NCBI's documentation does, rather
than percent-encoded -- their note about escaping marker names by hand suggests the parser may
not decode first. What makes that safe is `_marker_label`, which strips every delimiter,
whitespace and HTML-significant character from the mutation's own text before it reaches the
href. That sanitising is load-bearing, not belt-and-braces.

Both `v=` and `mk=` are 1-based inclusive, as GenomeDiff positions are, so nothing converts
anywhere. The right-hand end is clamped using the `length` in `seq_ids`, so no file is read.

#### The extent rule moved, and there is one of it

`mutint_sample/locus.py` holds `mutation_extent` and `LOCUS_BUFFER_BASES`, extracted from
`browse.py` when this became a second page drawing the same interval. A pure module, in the
shape `functional_change.py` was extracted into and for the same reason: `views/common.py`
imports django.http and the permissions layer, and "which bases does this mutation cover"
should not require either. `browse._extent` survives as an alias. Two derivations would let
the two pages disagree about what a deletion covers while both looking correct.

#### An accession can be an input, not only a claim

The section above says a contig's accession is something a person *states* and NCBI then
settles. That stays true of every file path. What it is not true of is a reference that
**arrived from** an accession: `/import/`'s Reference Sequence and Update Annotation tabs take
a box of accessions -- nucleotide (`NC_000913.3`) or genome assembly (`GCF_`/`GCA_`), separated
by commas, spaces or new lines -- and download the records into the drop, alongside whatever
files were dropped with them.

**Downloaded is evidence; typed is a proposal.** `ncbi.record_downloaded` writes VERIFIED with
no call to `verify` and no second download, and that is the rule met at the other end rather
than an exception to it. `verify` exists to fetch NCBI's copy and compare it with what is
stored; here what is stored *is* NCBI's copy, so re-fetching could only agree with itself at
the cost of downloading every imported genome twice. Two things keep it honest, and both are
upstream: `ncbi_fetch._records_in` reads the accession off the **VERSION line of the file that
was actually written** rather than from what was asked for, and
`upload_session._record_downloads` records only digests that reached `seq_ids`. So a row is
written when, and only when, these exact bases were both sent by that record and stored.

**That `seq_ids` intersection is the whole success condition**, which is why no import handler
learned anything about this: a `replace_annotation` against the wrong genome never reaches
`seq_ids`, nor does a failed establish, nor a contig dropped as a duplicate of one already
there. The two core types declare `accepts_accessions=True` on the registry and are otherwise
untouched.

**The files merge because the download lands in staging before `run_import` walks it.**
`ncbi/<typed accession>.gbk`, one file per accession somebody typed, an assembly's member
sequences all in its one file. From there announcement, per-file rows, the all-or-nothing merge
in `_ingest_reference` and the rename confirmation are all the behaviour that already existed.
Its own subdirectory, rebuilt wholesale each time: a declined-then-confirmed rename finalizes
the same session twice, and a second download landing beside the first would import the genome
twice over.

**Resolved at `create_upload_session`, downloaded at finalize**, and the split is the point. A
typo refused at finalize would arrive after the upload and take the staged files with the
failed session; refused at create it costs the round trip that caught it and no session row at
all. It is `mutint-breseq._preflight`'s reasoning at a better moment. The resolve sits **after**
`can_edit_experiment`, or the endpoint is an open relay to NCBI for anybody signed in.

**The download is outside `import_lock`**, which is one-at-a-time for the whole installation:
holding it across somebody's network would stop every other drop. The cost is that two
simultaneous imports can together pass NCBI's keyless 3/second limit; that is answered as a
429 with a sentence, and establishing a reference happens once per experiment, so there is no
cross-process limiter.

Four things found by running it against the real service, each with a test:

- **`rettype` must be `gbwithparts`.** A CON record -- most RefSeq chromosomes -- comes back
  from a plain `gb` fetch with its features, a LOCUS line stating its length and *no ORIGIN
  block*, which Biopython parses into a record whose `.seq` raises `UndefinedSequenceError`.
  The reference would be established with the right contig names and no bases.
- **Datasets paginates.** `sequence_reports` answers a complete genome in one page and a draft
  assembly in several. Stopping at the first would import a *partial* genome, which looks
  exactly like success until a sample is refused against it; `total_count` is cross-checked for
  the same reason.
- **Its API key is a header (`api-key`), where eutils takes a query parameter.** Sending it the
  wrong way is not an error anybody sees -- it silently just does not raise the limit.
- **Two records can share bases**, so the digest-keyed result map collapses them. Arrival is
  counted separately, or the collapsed one reads as a record NCBI never sent. Only one link can
  exist for one sequence anyway (`unique(database, sha256)`); the first typed wins, in
  `_record_downloads` as well.

**`mutint_sample/ncbi.py`'s client bits went public for this** -- `request_params`,
`timeout_seconds`, `max_bases`, `summary`, `Unreachable` -- because the fetcher is the same
eutils client with a third verb. It is a separate module rather than a branch inside that file
because it also speaks Datasets, and that file's own rule is that another API is a sibling.

#### A contig knows which assembly it is part of

A reference downloaded from a `GCF_`/`GCA_` accession, or matched to one in the Reference
page's box, has each member contig linked to the assembly as well as to its nucleotide record:
a `DatabaseSequenceLink` of database `NCBI-assembly`, keyed on the bases like the nucleotide
row, carrying the **versioned** assembly accession and, in `record_info`, the assembly's name
and organism. The Reference page shows one line per assembly above the table, linking
NCBI's assembly page (`datasets/genome/<accession>/`) -- a different record from the
`nuccore` one each row links -- and saying which sequences it covers.

**Membership rests on the nucleotide link and is never decided on its own.** At import the
bases were downloaded as one of the assembly's records, so both rows are written together
(`upload_session._record_downloads`). From the match box, `ncbi.record_assembly` runs after
`match_records` and records the assembly for every contig whose nucleotide row is VERIFIED as
one of the records the assembly lists -- matched a moment ago or long before. It compares
accessions between two things NCBI said, downloads nothing, and counts each record's other
spelling (`other_accession`: a contig confirmed as `U00096.3` is the `NC_000913.3` a `GCF_`
lists). So the box stays on the page once every sequence is matched, asking only for a
**Genome assembly**, until the assembly is known too; the endpoint refuses anything else in
that state.

**The name is read when the accession is resolved and never when the page renders.**
`ncbi_fetch._assembly_report` asks Datasets' `dataset_report` once, *before* the
`sequence_reports` that say what the assembly is made of, and those are asked of the accession
it returns: `sequence_reports` answers an unversioned accession (`GCF_000017985`) with nothing,
which used to refuse a real assembly as no record at all, while the report answers it with the
current version. It is best effort, unlike the rest of resolving: a failure keeps the typed
accession and no name, because a caption is not worth refusing an import over. An answer naming a different assembly is not believed. A `GCF_` and
its paired `GCA_` hold the same bases and only one row can exist per digest, so the assembly
named most recently is the one kept. References imported before this have no assembly rows
and nothing backfills them; naming the assembly in the box records it.

#### The API key must never reach a message

`requests` puts the whole URL, query string included, into its exception strings, and `verify`
renders those into `DatabaseSequenceLink.detail` -- a column, shown on `/mutations/reference`
and printed by `./mutint ncbi_accessions --list`. So a deployment whose DNS failed published
its own `MUTINT_NCBI_API_KEY`, and the operator's email beside it. `ncbi.redact` takes both out
of anything derived from a failed request, and **every path that turns a `requests` exception
into words goes through it**. It is a substitution rather than a check because the key is a
value this code was handed, not a shape it could recognise.

Worth stating plainly because the settings invite it: the key and the address are the
**operator's**, used for every user's request. There is no per-user key and no UI for one. An
NCBI API key is a rate-limit identifier rather than an access credential, so the exposure is a
shared quota and a throttle that lands on the operator -- but it is a deployment-wide identity
either way, and `docs/using/configuration.md` says so where an operator will read it.

#### The Reference page is where an accession is stated

`/mutations/reference?experiment_id=<pk>` (`ncbi_view.reference_view`) lists every
sequence in an experiment's reference -- name, length, topology, role, the names it used to
have, and which NCBI record it is -- and carries **one box for the whole reference** that
matches NCBI records to its sequences. It has a **nav entry** in
`EXPERIMENT_SECTION` called **Reference**, registered by **`mutint_import`** though the view
is `mutint_sample`'s. The section reads **Import, Reference, Samples, Mutations, Curate**,
then the plugins': set-up first, then what the experiment holds. That is INSTALLED_APPS
order (`mutint_import` precedes `mutint_experiment` and `mutint_sample`) and
`register_nav_item` order within an app, as always, and there is still no `order=` -- which
is exactly why Reference cannot be registered beside Mutations: an entry that has to land
between two other apps' entries is registered by the app whose position that is. (For a
while the order was Samples, Mutations, Reference, Import, on the reading that people open an
experiment for its mutations.)

**The nav entry is not decoration, and neither is linking every contig.** A viewer link gated
on the contig already being verified would leave the only page carrying the accession box
unreachable until the box had been used. Two things prevent that, and both are load-bearing:

- this page, reachable from the sidebar with nothing configured; and
- **every contig is linked from the mutation tables, verified or not.** That deliberately
  does *not* follow `_cell_html`'s rule about a sample with no BAM. That rule is right there
  because the page is a dead end -- there is nothing the reader can do about a missing
  alignment. This page is *actionable*: unverified, it names the contig and offers the box.
  The cell's `title` differs between the two states so the link does not promise annotation
  it cannot show.

The lesson worth keeping: **the states were each tested and the journey between them was
not.** `BootstrapJourneyTestCase` walks a fresh experiment from a table to a drawn viewer for
that reason.

**The box is one per reference, not one per row, and `ncbi_match` is keyed on the
experiment.** It takes what the Import data page's accession box takes -- nucleotide
accessions, assembly accessions, any number of them -- resolves them through
`ncbi_fetch.resolve` (with `check_ceiling=False`: matching fetches only the records that
are the length of an unmatched contig, so the import's whole-drop ceiling does not apply)
and hands the records to `ncbi.match_records`, which says which contigs they turned out to
be. The person need not know which record is which contig, and for a `GCF_` assembly of a
chromosome and three plasmids they could not reasonably be asked to. It used to be a Check
form per row, keyed on `(experiment_id, seq_id)`; that could not take an assembly at all.
The answer is `{matched, unmatched, errors, message}`, the sentence composed on the server so
this page and the mutation page -- whose own box posts to the same endpoint and reloads when
its contig is among `matched` -- cannot word it differently. The box is rendered only while
some contig is **checkable and unverified** (`has_matchable`), because once nothing is left to
match the endpoint refuses, and a box the endpoint would refuse is a dead end.

**It is also where the reference is downloaded**, one contig or any set of them, as FASTA,
GFF3 or GenBank: a checkbox per row, a format menu and a Download button, at
`/mutations/reference/<id>/download?format=&seq_id=...`. Every format is **rendered** from the
loaded annotation model by `mutint_import/reference_export.py`, never served from the store --
the store holds the whole genome in two formats and this offers any subset in three. That the
whole reference in FASTA or GFF3 comes out byte-identical to the stored file is asserted rather
than relied on, and is why there is no streaming shortcut for that case. Three things about it
are worth knowing before touching it:

- **The download form is a sibling of the table, not a wrapper round it**, and the
  checkboxes reach it through the HTML5 `form=` attribute. An input may belong to only one
  form, which is why the topology and role controls under the table are `div`s whose script
  gathers the same checkboxes rather than forms of their own, and why the match box is a
  form that names no checkbox.
- **GenBank is the format the store never held.** The writer is Biopython's, fed from the
  same model the suite's GenBank *reader* fills, and the qualifier mapping is that reader's
  inverted; the test that matters is that `load_genbank` of what it wrote renders to the same
  canonical GFF3. It carries what the stored GFF3 carries -- which, since the stored form
  keeps a file's qualifiers, other feature types and header, is most of what the file had
  (see **The stored GFF3 keeps what a GenBank said** below); its LOCUS line carries the
  contig's topology where one is known, `/translation` is regenerated, and a `gene` is
  written over every locus.
  `/gene` is deliberately omitted when the
  name would only repeat the locus tag, because the GFF3 loader names a nameless gene by its
  locus tag and writing that back as `/gene` would mint a gene symbol the annotation never
  had.
- **It is a plain GET gated on `can_view_project` alone**, so an anonymous reader of a public
  project can take the sequence they can already see. An unknown `seq_id` is a 400 naming it;
  404 on these routes already means no experiment or no reference.

#### Three link sites, and what constrains the first

1. **The mutation matrix's Reference column** -- `mutation_matrix.refseq_url_for`, reaching
   Compare and Search at once. The link and its title are fields on the
   row (`seq_id_url`, `seq_id_title`) and the script draws the anchor, so the cell's markup
   constrains nothing else; the CSV export re-derives `seq_id` itself and is unaffected.
   `test_ncbi_view.TableLinkTestCase` pins the URL and both titles.
2. **The per-sample breseq table**, through a `refseq_url=` callable on `build_rows`, in the
   same shape as the existing `browse_url=`.
3. **The genome browser**, whose own row links across to the annotation at the same locus --
   reads and annotation one click apart rather than two pages that do not know about each
   other.

`verified_contig_names` is resolved **once per table**, not per row, and decides only the
link's wording, never whether there is a link.

#### What is deliberately not handled

**Accession versioning.** Whatever is typed is verified verbatim. An unversioned `NC_000913`
whose current NCBI version is not the genome held here reports MISMATCH -- correct, if blunt --
and `detail` carries enough for a person to retry with the version they meant. Walking back
through earlier versions is a non-goal for now.


### A contig has a role, and it is which breseq option it arrives under

breseq takes reference sequences under three flags, and which one a sequence arrives under
changes the analysis: `-r` fits a coverage distribution per sequence, `-c` fits **one across
every sequence in that file** -- what a draft assembly's contigs want, being one chromosome
at one copy number -- and `-s` uses the file only for calling junctions, fitting no coverage
and calling no mutations on it. **breseq has no way to express this except by which input
file a sequence is in**, and this repo has no input files: `reference.normalize_references`
merges every uploaded file into one canonical GFF3 and FASTA, and the originating filename
is used for duplicate warnings and then dropped.

So `mutint_import/reference_roles.py` records the grouping per contig and rebuilds the files
from it, through `reference_export.subset` + `render` -- the same pair the Reference page's
download already uses. mutint-breseq is the consumer; nothing in core runs breseq.

**A role changes nothing about the data.** Not the bases, not the annotation, not a
mutation's gene names, and nothing derived -- so unlike `install_annotation`, which it
otherwise resembles, it asks for **no rebuild and no reannotation**. What it changes is the
command line of every future breseq run. It is still a *shared* write, which is why the
endpoint asks `can_edit_experiment` rather than being a per-reader preference.

**An absent key means the guess, and that is what made this migration-free.** The role is a
`role` key on the contig's `ReferenceSequences.seq_ids` entry, written only where somebody
set one; `entry_role` falls back to `guess_role` otherwise. Nothing is backfilled, a new
experiment needs no seeding, and no column and no model were added -- the posture a missing
`DerivedDataState` row takes. It also means the page can say *suggested*, and that marker is
the whole reason guessing from a name is defensible: being wrong is visible and costs one
click.

**The guess is narrow, anchored, and refuses to guess the dangerous one.** `^(node|contig|
ctg|scaffold|scf)[._-]?\d` plus megahit's `^k\d+[._-]\d`, so `Contigo`, `NODEL`, a bare
`contig` and a WGS accession like `JAABCD010000001` are all left alone. **`junction_only` is
never guessed**: there is no name that reliably means "this sequence is not in the genome",
and the two mistakes do not cost the same -- a contig wrongly left `-r` is fitted its own
coverage, while a sequence wrongly made junction-only has every mutation on it silently
uncalled.

**Two places carry the key across by hand**, both beside `aliases` and `circular` and for
the same reason -- `sequence_entries` mints entries from the sequences alone, so anything
recorded *about* a contig is lost unless carried. `reference_store._apply_sequence_fields`
carries it by name, which is right for a rewrite where only the annotation moved;
`reference_rename._record_aliases` carries it under the **old** name through `plan.pairs`,
because a rename changes what a contig is called and not what it is. A *guessed* role
re-guesses against the new name, which is the answer somebody would get had the contigs been
called that to begin with.

**The page heads the column Type and calls the roles Reference, Contig and Junction-only**,
with no flag in the label (the code keeps `role` throughout):
`ROLE_LABELS` is what a person reads and `ROLE_FLAGS` is what breseq is given, and
`describe()` -- the sentence the launcher shows about the command line it is about to run --
is the one place the two are spelled together.

**A junction-only sequence is a contig of the reference, imported normally and then
flagged** -- not an extra file attached to one run. That is what keeps `breseq_folder`'s
`sequence_set_digest` check passing, and it was verified against the real breseq rather than
assumed: a run given `-r main -c contigs -s IS150` writes **every** sequence into its own
`data/reference.gff3`, so the digest matches and the sample imports. The same run's
`summary.json` reports `junction_only: true` for it, and the two `-c` contigs come back with
an identical `coverage_average` while the `-r` chromosome has its own -- which is the shared
fit, visible in the output.

**There is deliberately no named-group model.** Three flat roles render to at most three
files, so two draft assemblies fitted *separately* cannot be expressed. That is a real
limitation and the docs say so; a group name would be a mechanism with no producer.

### A contig has a topology, and it lives in two places that must agree

breseq reads whether a sequence is circular off a GenBank LOCUS line or a GFF3 `region` row's
`Is_circular`, and treats an unflagged sequence as linear. Nothing here recorded it, so every
run launched from MutInt got a linear chromosome. `mutint_import/reference_topology.py` is
the module, shaped like `reference_roles`: a `circular` key on the contig's `seq_ids` entry,
**absent meaning linear, shown as *suggested***, with `set_topology` behind the Reference
page's **Set topology for selected** control and `reference_topology_set` as the endpoint.

**Unlike a role, it is also in the file, and the file is what breseq reads.** The stored GFF3
is handed to breseq untouched when every contig shares a role (`mutint-breseq`'s
`reference_arguments`) and is what every download and the GenBank export are rendered from.
So the invariant is that `seq_ids[].circular` and the stored GFF3's `region` rows agree, and
three things keep it:

- **The loaders fill `AnnotatedSequence.circular`**, tri-state: `load_genbank` from
  `record.annotations['topology']`, `load_gff3` from a `region` row's `Is_circular` (which
  `_build_feature` drops, so a region row is never a feature). None for a file that said
  nothing, and **the renderer writes nothing for None** -- one `region` row per contig whose
  topology is known, as a block between the pragmas and the first feature, so a file that
  said nothing does not come back saying linear. `reference.with_topology` rewrites that
  block line-wise and is a fixed point of `render_breseq_gff3`.
- **`reference_store` settles the file against the row before writing it.** A stored key
  wins and the file fills gaps (`_settle_topology`): a replacement annotation cannot flip a
  topology somebody set, and a GenBank that states one fills in a contig nobody has answered
  for. The update-annotation branch settles *before* hashing, so `gff3_sha256` is of the text
  written. A breseq folder's reference (`update_annotation=False`) neither fills nor
  overrides -- that branch refreshes identity and nothing else. `write_topology` is the
  other direction: the page changed the row, so rewrite the file's rows and `gff3_sha256`.
- **Three keys are carried by hand**, `aliases`, `role` and `circular`, in
  `_apply_sequence_fields` by name and in `_record_aliases` under the old name.

Two things a region row broke, each with a test. `reference_rename.has_annotation` must skip
it, or a GenBank stating `circular` and annotating nothing would be installed *as* annotation
and wipe the gene table. And igv.js leaves only `chromosome` features out by default, so
`browse.html`'s gene track sets `filterTypes: ["chromosome", "region"]`, without which a bar
is painted across every contig. The GenBank export sets `annotations["topology"]` only where
known, for the reason the renderer writes nothing for None.

### Django Apps

All apps use the `mutint_*` namespace. Key apps:

- **`mutint_experiment/`** — Core data models: `Project`, `Experiment`, `Population`, plus
  access control (`ProjectAccess`, `UserGroup`, `UserGroupMembership`) and the ORM join paths
  in `paths.py`. Central schema everything else references.
- **`mutint_import/`** — The import pipeline. **Every path ends in `gd_import`**, so a CLI
  import and a web drop produce identical rows:
  - `gd_import.py` parses with the external `genomediff` package (`GenomeDiff.read`) and is
    the one place mutations are stored. Each record is kept verbatim in
    `MutationCall.supplemental_data["mutint_core"]["genome_diff"]` and round-tripped back out by
    `MutationCall.to_gd_line()` (`mutint_sample/models.py`) for `gdtools APPLY`; the shared
    `Mutation` holds it placed -- see **One allele is one row**. `to_gd_line`
    splats every key of what it reads, which is why the column is namespaced by component:
    a plugin keeps its own import records beside core's without them landing in an emitted
    `.gd` -- see `Mutation.supplemental_data` for what belongs there and what does not.
  - CLI import — `./mutint import <path>` resolves the target experiment from its options and
    hands every path to the same `import_registry` handlers the Import data page uses, so the
    shell and the web agree by construction. A folder is one drop; the files named directly are
    one drop together, linked into a temporary folder (`experiments._drops`), because
    `run_import` walks a folder and because a reference's files and a `metadata.csv` need the
    files beside them. A missing path is refused before the experiment is created.
  - **Annotation is internal** (`annotation.py` + `annotate/`). Gene, codon and amino-acid
    fields are derived from the experiment's stored reference at import, not read out of
    the `.gd`, so breseq's plain `output.gd` is enough and `gdtools ANNOTATE` is not needed.
    `./mutint reannotate <id> [--ref FILE...]` recomputes them when a better reference arrives (several files are one reference).
    The annotator is a port of breseq's own, checked against `gdtools` output.
  - Web breseq **folder** upload — `upload_session.py` (chunked: `POST /import/uploads/`,
    `.../chunk`, `.../finalize`) stages the drop, then `breseq_folder.py` imports it. Takes
    `data/output.gd` plus `data/reference.{gff3,fasta}` and `data/reference.bam{,.bai}`,
    storing them under `MUTINT_STORE_DIR` keyed by database id (`mutint_common/store.py`).
    The shared reference is recorded as `ReferenceSequences`; a sample whose reference
    *sequence* does not hash-match the experiment's is rejected on its own. Sequence is the
    sole invariant (`ReferenceSequences.matches_sequence`) — differing annotation never
    rejects, and a folder import leaves the stored annotation alone so import order cannot
    redefine it; only the explicit `replace_annotation` import type refreshes it. A bare `.gd` is *skipped* here —
    it has no reference for that check to apply to.
  - **References arrive with the data**, or through the Reference Sequence tab: the `reference`
    import type (priority 10) runs before anything hash-checked against it, so a GenBank,
    GFF3 or FASTA dropped alongside `.gd` files in one drop is established first whatever
    order the files are listed in. `import_gd_files` still raises `ReferenceRequired` for
    non-registry callers when the target experiment has none.
  - **Several reference files in one drop are one reference.** A chromosome in one GenBank
    and a plasmid in another are merged by `reference.normalize_references` and
    `establish_or_check` is called **once** (`handlers._ingest_reference`); establishing
    them one at a time made the first file the reference and refused every later one as a
    different genome. The merge is at the `LoadedReferenceSequences` level rather than by
    concatenating text, so two files render to precisely the bytes one file holding both
    records would and the shared-reference hash cannot depend on how a genome was split up;
    it also lets formats mix across files, since each file is its own load. **All or
    nothing**: a file that cannot be read establishes nothing and every row carries the
    error, because a partial reference cannot be completed from the page (the tab is
    withdrawn once there is a reference, and `replace_annotation` refuses a different
    sequence). The same bases in two files is a duplicate rather than a second contig -- the
    annotated copy is kept and the skip lands in that file's `warnings` -- but only *across*
    files; within one file identical contigs stay two, the multiset rule
    `sequence_set_digest` states. One name for two different sequences is refused naming
    both files. A single file still goes through `normalize_reference`, untouched, so
    nothing already stored hashes differently. **Breseq folders are not merged**: each
    sample's own `data/reference.gff3` is checked one sample at a time through that
    single-file path, and never reaches the reference handler at all.
  - **`replace_annotation`** (priority 11) refreshes an established reference's annotation
    while holding the *sequence* fixed, and refuses a file whose sequence differs. It claims
    the same files as `reference` and only its higher priority number keeps auto-detect from
    ever picking it, so it is reachable only by being named explicitly: the **Update
    Annotation** tab, which is `requires_reference=True` and therefore appears exactly when
    the Reference Sequence tab has gone. It is also `last=True` on the strip -- after the
    plugins' tabs -- being a correction to an experiment already set up rather than a way of
    starting one.
    `establish_or_check(..., replace=True)`, which overwrites a *different* genome, is
    deliberately reachable from the shell only.
  - **Normalization is the linchpin** (`reference.py`, `reference_store.py`): every reference,
    however it arrives, is converted to one canonical pair — a breseq-dialect GFF3 plus a
    FASTA — before being stored or hashed. The shared-reference check compares the
    sequence digest, so a GenBank and the GFF3 breseq derived from the same genome are one
    reference however their annotation differs.
    GenBank and FASTA go through Biopython; GFF3 uses the small in-repo reader, since
    Biopython has no GFF3 parser.
    **The GFF3 a reference is stored as must give every gene a unique `ID`**, because
    the reader -- this one and breseq's -- merges every row sharing an ID into one spliced
    feature. `gff3._feature_ids` takes the locus tag, else the name, and falls back to
    `feature<n>` for a nameless gene and `<name>_<n>` for a name two genes share. It was
    the bare locus-tag-or-name, and a genome annotated with `/product` alone loaded every
    gene as `unknown`, was written under that one ID, and came back from the store as a
    single CDS per contig with every gene as a sublocation. Alignments are served with HTTP range support by
    `mutint_sample/views/alignments.py`.
    Sample identity comes from the filename, through `sample_names.parse_sample_identity`
    and nowhere else -- see **Reading a sample's identity out of its filename** below.
- **`mutint_sample/`** — Mutation models and views (`/mutations/breseq`, `/mutations/browse`,
  `/mutations/ncbi`, `/mutations/reference`), the shared mutation matrix, and the
  sample flags (`mutint_sample/flags.py`). `/mutations/reference` is the only page that says
  what genome an experiment is called against, and is where an NCBI accession is recorded. `browse` is igv.js over the sample's reads; `ncbi` is NCBI's Sequence
  Viewer over curated annotation, and draws nothing until the contig's sequence has been
  confirmed to be the accession somebody claimed — see **The NCBI Sequence Viewer** above.
  Note `/mutations/` itself is **not** a page: it was Compare, now the mutint-compare plugin.
- **`mutint_filter/`** — The reader's filter: frequency cutoffs and ignored genes, held in
  the session (`view_filter.py`), applied by `util.py`, rendered by its template tags, and
  written back by `/filter/set` from Compare, which applies it in the browser. No models and
  no nav. See **There is one filter, and it belongs to the reader** below.
- **`mutint_curate/`** — Editing, adding, deleting and copying a sample's mutations, with an
  append-only edit log you can restore from. See **Editing a sample's mutations** and
  **Adding a mutation by hand** above.
- **`mutint_export/`** — CSV export of the mutation table. The whole-experiment archive is
  `mutint_import/archive.py`, beside the importer that reads it back.
- **`mutint_stats/`** — The `/stats` page: the Overview's numbers, its circles (`sample_circles.py`, `sample_tubes.py`),
  and whatever the installed components register as panels. **It has no models**: its counts
  are computed by the request that renders them, reading the three or four columns the answer
  needs as `values_list` tuples instead of materialising every MutationCall.
- **`mutint_search/`** — Cross-experiment search.
- **`mutint_bibliome/`** — `Publication` rows per experiment: the one record of the papers an
  experiment is described in, listed on the Overview through `context_registry` and as links on
  the project and experiment lists. The experiment form's DOI box writes them
  (`mutint_bibliome.publication.set_dois`), and a job asks doi.org for each new one's title,
  authors and journal (`citation.py`), kept as fields in `Publication.details`. The DOI is all
  that is sent. A title keeps the publisher's italics, and where there are none the
  experiment's organism is set in them. The Overview writes the citation title first, the lists as *Tenaillon et al.
  2016*, and either shows the DOI where there are no details; `./mutint publications --fill`
  asks again. `Experiment.doi`, a space-separated string that
  never agreed with this table, is gone and its DOIs were migrated into rows. (The `/bibliome/`
  page was a hard-coded ALEdb bibliography and is gone.)
- **`mutint_dashboard/`** — The Overview at `/overview`, its stored counts, and Manage > Storage.
- **`mutint_accounts/`** — The auth slot's only occupant: Django's built-in login/logout, no enforcement. Swap in any other auth app by changing `INSTALLED_APPS`.
- **`mutint_jobs/`** — `/jobs/`: background work, who asked for it, and stopping it. One
  model, `Job`, which stores no status of its own. See **Seeing and stopping background
  work** above.
- **`mutint_update/`** — `/update/`: what this installation is made of, and moving it onto
  a newer version. Superusers only, reached from the account block. It **stages** and the
  entry script applies -- see **Updating in place** in the suite `CLAUDE.md`. No models.
- **`mutint_common/`** — Shared utilities, middleware (`LoginRequiredMiddleware`), the thirteen
  registries (context, import, import_tab, plugin, nav, about, example, panel, annotator,
  storage, rebuild, read_step and sample_link), and global static files. Three models: `DerivedDataState`,
  `UserPreference` and `StorageUsage`.
- **`config/`** — Django project config: settings, root URLs, the WSGI entry point.

### Adding and deleting through the UI

Creation and deletion are nested under the objects they act on:

- `/project/` — **+ New project**, optionally creating its first experiment in the same
  step, and delete selected rows.
- `/experiment/` — **+ New experiment** (a project picker plus a name) and delete selected
  rows. `/project/<pk>/` carries the same **+ New experiment**, with the project implicit.
  Both POST `/experiment/create/` and land on the new experiment's Import data page. The picker
  lists only projects `can_edit_project` allows, so it never offers one the POST would 403 on;
  a user with no editable project is shown **+ New project** instead.
- **`/project/<pk>/` deletes selected experiments too** (it includes the same
  `experiment/_datatables.js` the flat list does). It is the page that shows a project's experiments in context, so it is where
  somebody is standing when they decide one should go. Gated on `can_edit` (project write)
  rather than on being signed in, as the flat list is: that list spans projects and cannot
  tell, while this page knows exactly one. A **locked** experiment in the selection still
  refuses from the endpoint and is named in `#del-error` — the lock lives on the experiment
  and only the experiment can answer for it.
- Shared JS for those controls lives in `mutint_common/staticfiles/js/mutint_crud.js`, loaded
  from `base.html`: `mutintPost`, the two confirm dialogs below, and `mutintDeleteSelected` —
  the whole gather-confirm-post-reload routine. A page using `mutintPost` must
  render `{% csrf_token %}` somewhere: that is what sets the cookie it reads. Both confirms
  call `swal()`, which `base.html` does **not** load — pull sweetalert in per template.
- **Each list page is two rows over its table: the page's buttons, then DataTables' own
  control row.** The three tables (Projects, Experiments, a project's experiments) are
  paged at **100** rows with 500, 1000 and All on the length menu, and `dom` builds one
  row above the table -- length menu, **Showing x to y of z**, a full pager, then the
  experiment tables' **Export** menu and the search box at the far end -- *inside*
  DataTables' wrapper (`.dt-controls` in `common.css`), which matters because **every
  DataTables rule for those controls is scoped to `div.dataTables_wrapper`**: a control
  moved out of it falls back to `.form-control`'s block layout and sits 10px below its
  neighbours. "+ New" and Delete sit in their own `.btn-row` above that, rendered only
  when it holds a button -- a reader gets the control row alone, since searching and
  exporting need no write access. `mutintListToolbar(table)` wires the
  `input.mutint-select-all` checkbox in the first column's header: checked selects every
  row the search box has left, on every page, and it goes indeterminate on a partial
  selection; found by class and handled by delegation, because under `scrollY` DataTables
  splits the header into a table of its own and leaves a hidden copy. Given a `toolbarId`
  it instead moves the search box, the Buttons and a paged table's length menu into that
  `.btn-row`, with `common.css` restating the wrapper-scoped rules for
  `.btn-row > .dataTables_filter` and `.dataTables_length`: that is the mutation editor's
  **Delete** and **Copy** tabs, whose one row holds the page's buttons and the table's.
- **Which confirm dialog a control gets is decided by whether the person can undo it
  themselves.** `mutintConfirm(title, text, verb)` is a plain accept and is what a removal
  they can put back from the page gets: revoking a grant, removing a group member, and the
  mutation editor's delete, whose own sentence says the change is recorded and restorable.
  `mutintConfirmTyped(title, text, verb, word)` makes the person type a word and is for what
  they cannot: **deleting a project, an experiment or a group** types `DELETE` --
  `mutintConfirmDelete` is the stock wording for the first two, behind the two bulk deletes,
  the project list's and **Delete experiment** on `/stats`, and it still says an
  administrator can restore the row until it is purged, because that is true; what is not
  true is that the person who clicked can. **Leaving a project** types `LEAVE`, because only
  somebody who administers it can let you back in, and **Clear** on the Edit pages' Stored data types
  `CLEAR`, because the files are gone short of a re-import. The word names the action rather
  than being `DELETE` everywhere, so the dialog cannot be answered by reflex. (Deleting a
  project or an experiment was a plain accept for a while, on the reasoning that a soft
  delete is recoverable. It is -- by an administrator, through Django admin -- and an
  experiment deleted by a click that was meant for another button is what brought it back.)
  `test_crud.DeleteControlsTestCase` pins which control has which.
  - **It is client-side only, deliberately.** The endpoints already check the role and the
    lock, which is what actually protects the data; a server-side "must post DELETE" field
    would be a contract `./mutint delete` does not honour and one `curl` away from bypass,
    while reading like a security control. It guards the mis-aimed click and nothing more.
  - The trap in writing it: sweetalert resolves the **input's value**, not a boolean — `null`
    when dismissed, `""` when confirmed with an empty box. Both are falsy, so the
    `if (!confirmed)` idiom the plain helper's callers use swallows the second silently, and
    somebody who pressed Delete and saw nothing happen cannot tell that from a broken page.
    The two cases are separated so only one of them says anything.
- An experiment's page (`/stats?experiment_id=<pk>`) carries **+ Import data** and **Delete**,
  rendered through `{% block experiment_actions %}` in `mutint_common/templates/base.html`.
  **Deleting lands on the experiment's project**: having just removed one experiment out of a project, the project is where the rest
  of them are. The destination rides on the button as `data-after-delete` rather than being
  rebuilt in the handler, so it is decided where the template can see whether there is a
  project at all. Its else-branch is a guard and not a live path: `Experiment.project` is
  nullable, but `effective_role` answers `None` for a null project before it reaches its
  superuser branch, so a projectless experiment is viewable by nobody and this page does not
  render for one — superuser included. There is a test pinning that, so the branch is not
  later read as a case somebody exercised.
- There is no Amplifications page. `AMP` is one of eight breseq/GenomeDiff types, first-class
  throughout the pipeline, and Compare renders every type;
  `mutint_sample/tests/test_amplifications_stay_visible.py` guards that.
- `/import/?experiment_id=<pk>` is the one place data goes in. It is scoped to an
  experiment **by primary key**, so two experiments may share a name and two people may add to
  the same one — unlike `_prepare_experiment`, whose name lookup can only ever reach one of
  them. Use `gd_import.prepare_experiment_by_id` for anything web-facing.
  There is **no unscoped form of this page**: without a usable `experiment_id` the route is a
  plain 404. Its sidebar entry is therefore in `EXPERIMENT_SECTION`, which is the only section
  whose links carry one — **Import**, registered with `requires_edit=True`, since a
  read-only reader can do nothing here.
- Everything records the logged-in user; there are no person fields to fill in.
- Editing lives beside all of this -- see **Editing is three pages** above. The controls in
  `stats.html`'s `{% block experiment_actions %}` are gated on `can_edit`: a control that
  renders for everyone and whose endpoint refuses is a dead end dressed up as an action.

**An id is an address, never a label.** The Experiments list and the Project page show no
ID column -- the experiment's id rides on its row as `data-experiment-id`, which is what
`_datatables.js`'s Export reads (it read the ID cell by index, and a column added before it
would have sent the name's HTML to `/export/`). Every download is named by the project and
the experiment through `mutint_export.util.safe_filename` -- the export zip's members (a
counter where two of one name share a zip), Compare's CSV and SVG, and the plugins' -- and
no page shows an experiment's number or a shell command: the Mutations page's unannotated
note and the import's rename messages say an administrator can do it, and
`docs/using/reference-genomes.md` says how. `reannotate` and `rename_contigs` take
`--project`/`--experiment` as well as an id (`experiments.find_experiment`, which unlike
`resolve_experiment` creates nothing), so a superuser reading a page need not look an id up.

**Deletion is soft.** `Project` and `Experiment` carry `deleted_at`/`deleted_by`
(`SoftDeleteMixin`); only those two are flagged, and children are reached by traversal when
`./mutint purge_deleted --older-than <days>` finally removes them. `objects` is deliberately
unfiltered — a filtered default manager would silence the import paths' `get_or_create` — so
user-facing lists exclude deleted rows explicitly via `mutint_experiment.models.live()`.

**A sample's delete is hard**, from **Delete sample** on its own page and **Delete selected**
on the Edit samples table (`/sample/<pk>/delete/`, `/experiment/<pk>/samples/delete/`), both
behind a typed `DELETE`. There is no soft delete below the experiment, and the edit log
cannot restore it -- its `MutationEdit` rows cascade with it -- so re-importing is the way
back, which the confirm says. Both endpoints and the shell's `experiments.delete_sample` end
in `mutint_experiment.samples.delete_samples`, which takes the calls, **the mutations only
that sample observed** (scoped to its own calls rather than the installation-wide orphan
sweep), a population it empties (`prune_orphans`), and its store directory after the rows
commit -- left behind, that directory would sit on the dashboard's unattributed line for
good. It asks `can_edit_experiment` and holds the import lock as a request (409 when
somebody is importing), since an import writing into a sample being deleted either fails on
the foreign key or recreates it half-imported. The bulk endpoint is all or none: an id that
is not this experiment's sample deletes nothing. Deleting the designated ancestor is
allowed; `ancestor.note_sample_deleted` marks what that invalidates.

The sample page also carries the **Ancestor** section -- *Designate as ancestor*, or *Remove
ancestor designation* on the ancestor itself -- posting to the experiment's own
`experiment_ancestor_apply` with the Designate ancestor page's confirm, so there is one
endpoint and one set of words for it. Below the Save row, because Save does not apply it.
The Edit samples table has the same thing as **Designate ancestor** beside Delete selected:
it takes exactly one ticked row, offers to remove the designation when that row is the
ancestor already, and the ancestor's row carries a red *ancestor* badge by its source name.

### Import types are pluggable

`mutint_common/import_registry.py` is one of fourteen registries in `mutint_common/` -- alongside
`import_tab_registry`, `plugin_registry`, `nav_registry`, `about_registry`, `context_registry`,
`example_registry`, `panel_registry`, `annotator_registry`, `storage_registry`,
`rebuild_registry`, `read_step_registry` and `sample_link_registry`. An app registers what it can
ingest from `AppConfig.ready()` and it appears among the Import data page's tabs and in
auto-detect, with no edit to core:

```python
register_import_handler(name='my_type', label='My measurements (.tsv)',
                        patterns=['.tsv'], handle=my_import, priority=50)
```

Unlike `nav_registry`, this one **has explicit ordering**: `priority` decides which handler runs
first, because a reference genome must be established before mutations that are hash-checked
against it. Core registers `reference` (10), `replace_annotation` (11), `breseq_folder`
(50), `genomediff` (60) and `vcf` in `mutint_import/handlers.py`. A handler whose shape is not a suffix match supplies its own
`detect` — breseq folders are directory-shaped, and both the reference and genomediff handlers
exclude files that live inside one.

`patterns` does more than route. `identify()` uses it to name the type a rejected file belongs
to, and the Import data page serializes it to name the type a file in the drop belongs to before
anything uploads — so a plugin gets both of those by registering, with no edit to core.

### Stored data has a size, and some of it can be cleared

`mutint_common/storage_registry.py` is the eleventh registry: a component registers each
**kind** of data it keeps in the store with a `measure(experiment) -> bytes` and, if it can
be thrown away, a `clear(experiment)`. Core registers two from `mutint_sample/storage.py` --
**alignments** (`aligned.bam`, its index and `coverage.bw`, one unit because the BigWig is
derived from the BAM and cannot be rebuilt without it) and the breseq **report** tree -- both
clearable. `sample.gd` and the reference are not kinds: the mutations are the data. The
**report** kind covers both reports a sample may carry -- the import's at `report/` and a
curation check's at `report-check/` (`store.sample_report_dir(pk, "check")`, flagged by
`Sample.check_report_stored`) -- and `mutint_sample.storage.store_report` is the one writer
of either, used by the importer and by mutint-breseq alike. Two plugins register kinds of
their own: mutint-fastqc its reports, and mutint-breseq the **read files** it keeps under
each sample (`store.sample_reads_dir`) so a curation check can analyse them again.

**Sizes are stored rows, and that is the whole reason it is a registry and not a walk.**
`StorageUsage` (in `mutint_common`, beside `DerivedDataState`, because the kinds are any
component's) is one row per experiment per kind, written by the `storage` rebuilder like any
other derived data: the import path runs it, the experiment's Edit page and `/storage/`
`ensure_measured` it, and `request_remeasure` marks it. A breseq report is thousands of files
per sample and `/storage/` sums the installation, so this is exactly the "genuinely
expensive" case the rebuild registry's docstring reserves storing for.

**The rows are only as honest as the remeasures, and two are easy to forget.** Coverage is
built by a task after the import's rebuild already measured the experiment, so `build_for`
marks it again -- without that every BigWig is missing from the total. A plugin whose
files change after the import it triggered has the same problem and the same answer.
Anything that writes or removes under the store must say so, and `request_remeasure`
narrows with `only=`, so it does not recount the Overview's mutations.

**A kind measures the filesystem indexed by the rows, never the flags and never a listing.**
`bam_stored` says a BAM was stored, not that it still is; a `listdir` counts what nobody owns.
What nobody owns is `/storage/`'s unattributed line, `storage_unattributed`, a site-scoped rebuild in
`mutint_dashboard` over abandoned staging and the directories `./mutint delete` leaves --
it hard-deletes rows and touches no file -- and it is reported so that page's total is
the whole store, with no button, because nothing in the database can say what it is.

**Clearing asks `can_edit_experiment`**, at `/experiment/<pk>/storage/clear/`; the project
endpoint asks it per experiment and is partial by design, skipping and naming the locked
ones, as `access/bulk/` reports what it refused. `clear_alignments` flips `bam_stored` and
`coverage_stored` *together*, or `./mutint coverage` tries to derive from a BAM that is gone
on every run. The tables and their buttons are under the form on **Edit experiment** and
**Edit project**, where the person who may clear them is already standing; a locked experiment
has no Edit page, so it shows none. `./mutint storage` is the shell counterpart, which clears a
locked experiment the way `./mutint import` writes to one.

**The lists' Stored data column is for a project's admins and owners.** The experiment list,
the project list and a project's own experiment table each end in it, and how much disk a
dataset takes is its operator's business, not a reader's. It is absent for a reader who
administers nothing listed, an anonymous reader of a public project included; where a list
mixes projects, a row of one the reader does not administer has an empty cell.
`_attach_storage_bytes` in `mutint_experiment/views.py` decides, per row, by
`accessible_projects(user, ROLE_ADMIN)`.

### Serving breseq's report, which is the only HTML we did not write

`mutint_sample/views/report.py` serves breseq's `output/` for one sample -- the mutation index,
the run summary, and the read pileup behind each call. Core's importer keeps it
(`breseq_folder._store_report` -> `store.sample_report_dir`): it is part of what a sample *is*.

**It is untrusted markup, and that is the whole design.** breseq is trusted software generating
HTML from things a user supplied: the sample's name, its read filenames, the reference's gene
names and products. Served plainly on our origin -- and `fileserve` already answers `.html`
with `text/html; inline` -- a `<script>` smuggled through a gene name would run with the
reader's session and read the CSRF token. There is no second origin to serve from, so the
containment is built here.

**Three layers, and `SANDBOX_FLAGS` is one string used in two of them:**

- the viewer frames it with `sandbox=SANDBOX_FLAGS` and **no `allow-same-origin`** -- that
  absence is what gives the document an opaque origin and is the entire isolation;
- every file response carries `Content-Security-Policy: sandbox <the same flags>`, which is
  the only thing covering a reader who pastes the raw URL or follows one of breseq's own
  `target="_top"` links and gets a *top-level* document;
- `X-Content-Type-Options: nosniff`, so a `.png` full of HTML is not sniffed into a document.

**The header and the attribute must list the same flags, because the browser intersects
them.** A header narrower than the attribute silently removes what the attribute granted, and
the symptom is "the evidence links stopped working" with nothing naming the cause.
`test_report.py` asserts the two sets are equal.

**Why each flag is there, measured rather than assumed.** breseq 0.50's `evidence.html` is a
JavaScript application: JSZip and pako bundled inline, every evidence page, SVG and PNG as one
base64 ZIP, unzipped client-side and rendered into a nested `srcdoc` frame with
`<base href>` computed from `location.href`. The file it shows is named by the URL **fragment**,
which never reaches the server -- so one route serves the whole evidence tree, and `.gd`-era
`evidence/` directories work too because the route takes a path.

- `allow-scripts` -- without it the page is blank.
- `allow-top-navigation-by-user-activation` -- the evidence pages carry `<base target="_top">`,
  so their cross-links navigate the top window and without this every one silently does
  nothing. *By user activation* is what still refuses a script redirecting the page on its own.
- `allow-downloads` -- `output.gd` and `log.txt` are linked from the report.

**A report page loaded as the document goes back into the viewer.** `_top` inside our frame is
MutInt's own window, so with that flag a click on *summary* from an evidence page would
replace the whole MutInt page with the bare file -- sandboxed, but with the chrome gone. The
browser says what it is
loading: `Sec-Fetch-Dest: document` for a navigation, `iframe` for the frame's own loads. So
`report_file` answers a top-level request for an `.html` with a redirect to
`report/<id>/?page=<that file>`, the viewer frames any `.html` the report holds (contained
to its directory, not only the bar's three), and the `#RA_123.html` fragment -- which never
reaches the server -- rides across the redirect in the browser and is handed to the frame by
the viewer's script. Only `.html` is redirected, because a click on `output.gd` is a navigation
too and wants the file. "Open in new tab" opens the viewer for the same reason. A browser too
old to send `Sec-Fetch-Dest` gets the file as before.

`serve_file` takes a `headers=` argument for this rather than the view patching the response
afterwards: it has three exit points, and a caller doing it by hand would eventually miss the
range branch -- which for a security header is the whole of the failure.

**`store.sample_report_dir` is inside the sample's own directory** so `purge_deleted`, which
already rmtrees `sample_dir`, reaps it with everything else and there is no second lifecycle to
forget. Storing it is best-effort, the posture coverage takes: a sample keeps its mutations
whether or not its report stores, and a `.gd` drop has no report at all.

**`register_import_handler` has `directories=`** for the same feature, and it is the thing
`patterns` cannot express: patterns are suffix matches and "everything under `output/`" is not
a suffix -- breseq chooses the filenames and they differ between releases. It matters on the
*client* as much as the server, because the Import data page decides what to upload from these
declarations before a byte is sent.

**A sample may carry a second report, at a `check/` path segment.** mutint-breseq's curation
check re-runs breseq with the sample's curated mutations applied, and its HTML report is worth
reading beside the import's rather than instead of it. So `store.sample_report_dir` takes a
`kind` (`store.REPORT_KINDS`, which is `("check",)`), the routes are
`^report/<id>/(?:(?P<kind>check)/)?...`, and the viewer, `_contained_html`, `report_file` and
its top-level redirect all carry the segment. **A segment, not a query**, for the reason the
token is one: the report's own relative links resolve against the prefix and a query would be
gone on the first `breseq_icon.png`. The gate is the kind's own flag
(`Sample.check_report_stored`, `REPORT_FLAGS`), since a check can be run on a sample whose
import brought no report at all; the bar cross-links the other report where both exist. The
sandbox is the same string in the same two places -- nothing about the posture changed, which
is the point of serving it here rather than from the plugin.

### Reading VCF, and why it is not a second kind of mutation

`mutint_import/vcf.py` converts; `vcf_import.py` places; `vcf_export.py` gives it back. Every
mutation still arrives as GenomeDiff, because **the records go to
`gd_import._database_gd_mutations`, the same function the `.gd` path uses**. That is what makes
"GenomeDiff is the anchor format" true rather than aspirational: `synthesize_sequence_change`,
the lookup by allele key, the `"None"`-gene trap, annotation and `_coerce_frequency` are
shared by construction. A site called by breseq and the same site called by GATK are one row
because one function decides.

`mutint_import/tests/test_vcf_import.py` opens with the assertion that says so: a `.gd` and a
VCF of the same SNP, imported as two samples, produce **one** `Mutation` with two calls whose
sources are `breseq` and `vcf`.

**`gdtools VCF2GD` was the pattern, and was measured rather than assumed.** Run against breseq
0.50, it classifies on string length alone and reads the reference for nothing. Four of its
behaviors we match exactly and `GdtoolsAgreementTestCase` holds its real output as fixtures:
`SNP` at POS, `INS` at POS with the inserted bases, `DEL` at `POS + len(ALT)`, and the sizes.
Five we diverge from, each with a test named for its reason:

| VCF | gdtools | us |
|---|---|---|
| `AC -> AGG` | `INS AGG` | `SUB` at POS+1, `size=1`, `new_seq=GG` |
| `ACGT -> TGCA` | dropped with a warning | `SUB size=4` |
| `ACGTAA -> TTT` | `DEL 203 3` | `SUB size=6 new_seq=TTT` |
| `A -> TCGT` | `INS TCGT` | `SUB size=1 new_seq=TCGT` |
| `AAA -> AA` | `DEL 102` | converted as `DEL 100`, then stored at the right end of the run |
| `T -> G,A` | **fatal, whole file abandoned** | split per allele, genotype chooses |
| REF disagreeing with the reference | imported silently | refused, naming the likely cause |

**Trimming before classifying is the load-bearing part.** Common suffix, then common prefix,
advancing the position -- `bcftools norm` semantics except the anchor base goes entirely,
because GenomeDiff needs none. Suffix-before-prefix does two jobs: it keeps `AT -> AGT` an
insertion rather than a substitution, and it **left-aligns** an indel within the bases the line
gives. `allele.place` then moves the record to the rightmost position in the reference, and `vcf_export._regenerate`
writes a line with no stored original the way `bcftools norm` leaves it: trimmed, leftmost and
anchored, on the base after where the first base of the contig goes. `no_normalize` does not hold
it back: `INFO` carries `NO_NORMALIZE=<GenomeDiff position>`, which the importer reads to put the
indel back there with its mark, so a split made by hand survives a VCF. A bare `NO_NORMALIZE`
means the position the line gives, and one the indel cannot be at is reported and ignored.

**Four classification rules, not five.** SNP, INS (REF empty), DEL (ALT empty), and SUB for
everything else -- `SUB` replaces `size` reference bases with `new_seq` and **the two lengths
need not match**. Splitting SUB by whether the lengths happen to be equal would be a
distinction GenomeDiff does not make, and gdtools' two separate wrong answers for the two
halves are what having no SUB path looks like.

`TrimTestCase.test_the_conversion_reproduces_what_the_line_asserted` is the guard that matters
most: 3,000 random REF/ALT pairs, each converted and then *applied back* to the reference, must
reproduce exactly the sequence the VCF asserted. A conversion whose fields look plausible and
whose position is one out passes every example somebody thought to write and fails this.

**Where the VCF's own fields live.** The header on the `Sample`, each call's own line on the
`MutationCall` -- which is why `MutationCall` gained `supplemental_data`. Per call rather than
per mutation, deliberately: a `Mutation` is deduplicated and written once on create, so a site
record hung there would be whichever VCF wrote first, and a multi-allelic split maps one line
to several mutations anyway. **Nothing VCF-specific goes near the GenomeDiff record**, because
`to_gd_line()` splats every key of it onto the emitted line -- this is the one place gdtools'
behavior must not be copied, since it writes `AD=`, `DP=` and `AF=` into the GenomeDiff and
those are not GenomeDiff fields. `AF` becomes `MutationCall.frequency`.

`/import/vcf/<sample_id>/export` re-emits the stored header and lines, byte-for-byte for a
single-sample file. A mutation added or edited since import has no stored line and is
regenerated, with an `##mutint_regenerated=` header saying how many -- refusing outright would
make the mutation editor and this feature mutually exclusive, and saying nothing would hand
somebody a file that quietly is not what they gave us.

**MOB inference is off by default** (`MUTINT_VCF_INFER_MOB`) and the default is the honest one.
An INS becomes a MOB only when exactly one annotated repeat family -- read from
`AnnotatedSequence.repeat_locations`, through `trim_repeat_name`, so IS186B and IS186 are one
family -- matches the inserted sequence end to end on one strand, and `duplication_size` is
*measured* from the flanking sequence rather than assumed. Ambiguity is silence. A wrong MOB is
worse than an honest INS: it asserts a mechanism the data may not support, and because it lands
in the same allele key it forks the row against every other import of the same call.

**Both exports check `can_view_project`**, and each has a test that fails without the check.

**Every sample has a VCF export, and a sample that came from none gets a generated one.**
`export_vcf_text` used to answer None for a breseq sample, on the reasoning that there was
no header to replay and no honest way to invent QUAL, FILTER and INFO. What that refused was
a view for tools that speak VCF, which is a reasonable thing to want as long as the file says
what it is. So `_generated_header` writes one -- `##source=MutInt`, `##reference` from the
sequencing group, a `##contig` per reference contig, the `AF` INFO definition -- every row
comes from `_regenerate`, and **the mutations VCF cannot spell are counted in
`##mutint_omitted`, by type**: a MOB, AMP, INV or CON is left out rather than misspelt, and a
file that silently dropped them would be the failure worth engineering against. The `.gd` is
the complete record, which is why the archive still carries breseq samples as `.gd`. The
stored path counts its unspellable additions the same way, where it used to drop them
without a word.

**Both exports say where the sample sits, in the header the importer reads.** A `.gd` used to
come back out with two header lines and the shared record's `frequency`; dropped again under
a name that said nothing, it landed unplaced. Three things changed, and the VCF export got the
matching one:

- **The `.gd`'s own header is kept at import** -- `gd_import.record_document_header`, under
  `supplemental_data["mutint_core"]["genome_diff"]` as `[name, value]` pairs because a key
  may repeat -- at all three sites that import one (the CLI, the web handler and the breseq
  folder; the web handler had also never recorded inputs). `export_gd_header` replays it
  minus `GENOME_DIFF` and minus every key `metadata.SYNONYMS` knows, then writes `SAMPLE`,
  `POPULATION` and `TIME_POINT` (together or not at all, as `_clean_coordinate` requires) and
  `SAMPLE_TYPE clone|population`, in the spelling `coordinate_from_headers` reads back. The
  placement keys are dropped from the replay rather than kept beside MutInt's because the
  sample may have been moved since; an LTEE file's `#=TIME 30000` must not contradict it.
  `READSEQ` is written from the recorded inputs only when the replay carried none.
- **`Mutation.to_gd_line(frequency=)`** puts the call's own frequency on the line. The record
  is shared and holds whichever file wrote it first, so a mixed sample's line carried another
  sample's number. An equal value keeps the record's spelling, so a fresh import still
  exports the line it was read from -- **up to the id**: `export_gd_text` passes
  `entry_id=mutation.pk`, because the record's own id is the id its mutation had in the file
  that wrote it first, two rows of one sample can therefore both say `1`, and breseq's reader
  refuses a file whose ids are not unique. Found by `gdtools APPLY`ing a real export, which
  is the check `breseq --apply-check` runs on every curation check.
- **`before=` and `within=` name another line by id**, so they are renumbered with the ids.
  Each call keeps what its own file said as `gd_links`, as mutation pks, because the shared
  record holds the ids of whichever file wrote it first. `targets` lists every row the entry
  has been in that sample, and the export takes the newest one present, so a link survives
  its target being edited onto another row, restored, or swept and recreated
  (`gd_import.repoint_links`). One whose target the sample no longer
  carries is left out: `gdtools APPLY` refuses a file naming a line it does not have. Calls
  imported without that record export the ids as written until they are re-imported.
- **The VCF export upserts one `##SAMPLE=<ID=<column>,sample=,population=,time_point=,
  sample_type=>` line** for the sample's column -- the spec's own per-column metadata and the
  line `vcf_import.metadata_for` reads first. Rewritten in place when the file already has
  one, keeping its other fields, so exporting an imported export is byte-identical; the
  `#CHROM` line names the column after the sample too, so a projection of a multi-sample
  file is re-importable as the sample it is. `_structured_fields` parses `key="a, b"` now,
  which the `csv` reader it used did not: a quote after `=` is not a quoted field to it.

### An experiment has an organism

`Experiment.organism` is a name, free text because a lab strain often has no taxon of its own.
`tax_id` is the closest taxon NCBI has and `tax_rank` its rank, so a strain matched only at its
species says so. `lineage` is its phylum, genus, species and strain, as
`[{"rank", "name", "tax_id"}, ...]`. On the experiment because the reference is.
`mutint_import/organism.py` is the whole of it.

**`fill` names it only when nobody has**, from what is already stored: the reference's own
`region` rows, then the NCBI assembly it was matched to, then a population's `species` and
`strain`. It is called wherever one of those lands -- `install_annotation`,
`run_post_processing`, an accession import and an NCBI match -- and cannot raise, because the
import it follows is already done. A person's entry on the Edit page is never replaced.

**The ranks are asked of NCBI Taxonomy, by a job, and only the ID or the name is sent.** A
GenBank lineage does not say which of its names is the phylum. The ID a reference carries
(`/db_xref="taxon:413997"`) or its assembly's is asked for first and needs no matching; then the
name; then its first two words, for an unregistered strain. Every rank NCBI gives is kept, domain
to species (`organism.HIERARCHY`), though the ring draws four (`RANKS`). No answer costs only the phylum:
`ranks_of` reads genus and species off the name. The Edit page's box takes a tax ID too, and the
job replaces it with NCBI's name.

**The ring groups by ID, through one name per ID.** NCBI renames taxa, so two experiments looked
up at different times can hold one taxon under two names; `one_name_each` settles that on the
server, and joins a name with no ID to the taxon of that name.

`./mutint organisms` lists them and `--fill` names the blanks, adds missing IDs, and asks
again for a lineage with no rank but the four the ring draws. The archive
carries all four fields,
and one without them changes nothing on import.

### Search answers by experiment first

`mutint_search` is three modules: `query.py` reads the address and builds the queryset, `results.py` lays the
answer out, and `views.py` is the page and the piece an experiment's row opens.

- **`Search.calls` limits every search to the live experiments the reader can open**, itself and always. No
  field can lift that, and the form's menus are drawn from the same experiments, since a strain or a reference
  name can be as private as the mutation.
- **Every field is optional**, so a link carries only what it uses, and any one filter is a search.
- **By experiment and By mutation read tuples, not rows**, which is why a search matching most of the site still
  answers. The matrix is built only when its tab is opened, and refuses past `MOST_CELLS`: a gene hit in fifty
  experiments is hundreds of sample columns, and as the first thing drawn it hid the answer.
- **By mutation joins experiments on the reference's name and `allele_key`**, because a `Mutation` row belongs to
  one experiment.

### Study categories are one list the whole site shares

`StudyCategory` says what an experiment was for, and `Experiment.categories` holds any number of
them. `mutint_experiment/categories.py` is the logic and `category_views.py` the endpoints.

- **Whoever can edit an experiment assigns them; only a superuser changes the list.** Two spellings
  of one category are two lists of experiments that each look complete, so nothing else creates one:
  an archive, a form or a spreadsheet naming an unknown category says so and carries on, or refuses.
- **`key` never changes, and `former` keeps retired keys and names**, from a rename or a merge, so an
  old archive or link still matches. `matching` and `find` are the only lookups; what a category is
  called now outranks what another used to be.
- **The standard sixteen are a data migration**, holding its own copy of the list. It runs once, so
  one a site deletes stays deleted. Adding to the standard set takes a new migration.
- **A form that does not send `categories` leaves them alone; an empty one clears them.** The same
  goes for a manifest with no `categories` key.
- **Counts and names come from the experiments the reader can open** (`counts(experiments)`), on the
  lists, the Overview's bars, Search and the API. The exceptions show the bare list, which is no
  secret: the checkboxes, the Set categories dialog and `/api/categories/`.
- **The Overview draws bars, not a ring**, because an experiment can be in several.
- **A category's `field` is the color of its label and nothing else.** One of
  `StudyCategory.FIELDS` (biotechnology, medicine, fundamental) or empty, set on Manage > Study
  categories. `category/labels.html` adds `study-field-<field>`, and `common.css` holds the three
  colors as custom properties, grey with none; a page naming a field in words wears the same
  class. Archives do not carry it: a field is the importing site's own.
- `./mutint categories --apply` is the operator's and ignores locks, as the other commands do.

### Accession numbers are permanent, and off by default

`MUTINT_ACCESSIONS = {'project': 'EVOP', 'experiment': 'EVOX', 'sample': 'EVOS'}` gives every
project, experiment and sample a number like `EVOX000123`, shown beside its name. Empty, the
default, issues none and leaves every page, export and API payload without a trace of them; a
system check refuses anything between. The prefixes are written nowhere in the code.
`mutint_experiment/accessions.py` is the whole mechanism:

- **`IssuedAccession` is the ledger**, one row per number, and it outlives the object: deleting
  one for good marks its row `retired` (`post_delete`, so cascades count). The next number is one
  past the highest of its kind, taken under an advisory lock. Not a database sequence, which
  knows nothing of a number claimed or reserved.
- **The number is text on the object**, so showing it costs no query. It is not the primary key,
  which rebuilding a site from archives changes.
- **`ensure(experiment)` numbers it, its project and its samples, where lacking.** It is called
  where objects are made: the create endpoints, the built ancestor, the admin, and the end of
  `run_import` and of the breseq-folder and `.gd` importers. **A new way of making one must call
  it.** Not a `post_save` handler, which would number an experiment before the archive it is
  being restored from could.
- **`ensure` and `assign_all` are the only issuers.** `claim` gives an object a particular number
  and `reserve` keeps some back; both are for commands and scripts, since a claimed `EVOX999999`
  sends every later number past it.
- **An archive carries the numbers and an import ignores them**, because an archive loaded where
  it came from is a copy. `./mutint import --restore-accessions` claims them, all or nothing, and
  is checked before anything is imported.

The project, experiment and Samples tables have an Accession column first, asked for with
`{% accessions_shown as numbered %}`; `{% accession obj.accession %}` draws one by a name, or
nothing. Both are template builtins. An experiment page's header has each number under its name,
from `experiment_context()`'s `experiment_accession` and `project_accession`. Tight
spots -- Compare's column headings, the Counts rows, a tree's tips -- carry it in the tooltip.
`/EVOX000123` and the Search box lead to the object, and an unknown, private or deleted one is
the same 404. `./mutint accessions` lists the ledger and numbers what has none.

### A number has versions, where a site releases them

`MUTINT_ACCESSION_VERSIONS = True` (ALEdb; off by default, and it needs `MUTINT_ACCESSIONS`)
makes `EVOX000123` into `EVOX000123.2`. Off, no page, export or API payload has a trace of it.
`mutint_import/releases.py` is the only writer, and `docs/using/versions.md` is the guide.

- **A release is a kept copy of the experiment's archive**, exactly as `archive.py` writes
  one, at `components/mutint_releases/<EVOX>/<version>.zip` in the store. So an old version
  is downloaded as it was published, and nothing new says what a version holds. No reads.
- **Only a release makes a version.** A project admin presses **Release version** with a
  note; imports and edits change the data freely in between, and the pages show the data as
  it stands. `changed_since` compares a digest of what a release would hold now with the
  latest one's. It costs an export, so the Versions box asks for it after the page has drawn.
- **Three kinds, three rules.** An experiment goes up at every release, and one with nothing
  changed is refused. A sample goes up only when its own file or manifest entry changed. A
  project goes up whenever something under it is released or a released experiment is
  withdrawn; its version is a `ProjectRelease`, a list of its experiments and the version
  each was at, and its download is those kept archives zipped together. **Release project**
  releases every changed experiment as one project version.
- **The digest leaves out when the archive was written and every number and version in it**,
  or two copies of one experiment would differ.
- **`Release` and `ProjectRelease` name their object by number, not by foreign key**, and the
  files are under that number, so both outlive it. A withdrawn thing's versions stay on disk
  and are not served.
- **The number stored and matched is always the bare one.** `accessions.display(obj)` and the
  models' `accession_shown` add the version for a page; `accessions.split` reads one off
  what was typed. `/EVOX000123.2` is that version's page, for all three kinds, under the live
  project's read permission.
- **A number whose object is gone has a page**, with versions on: `note_withdrawal`
  (`pre_delete`, while the project can still be asked whether it was public) keeps the name,
  the date and that answer on the ledger row, and a superuser adds why and what replaced it
  on the page itself. It answers 410, and only for a thing that was public; an experiment in
  the trash counts as withdrawn. With versions off it is the 404 it always was.
- **The import lock is held** for a release, and the file is removed if its transaction
  fails. Releasing is `can_admin_project` and refuses a locked experiment.
- **The first release must come before the first update**: until an experiment has a
  version, an update replaces data nothing kept. `./mutint releases --all --note "…"`.
- **Every archive layout ever written must stay readable**, because a kept version is
  never rewritten and neither is a file somebody exported. `archive.VERSION` only goes up and
  the reader keeps the older layouts. `mutint_import/tests/fixtures/archives/v<N>.zip` is one
  archive of each, written by the code of its day and never regenerated;
  `test_archive_formats` imports them all and fails until a new layout adds its own.
  `Release.archive_version` (and `./mutint releases --list`) says which layout each kept
  file is in.
- **The kept files are the record and the tables an index of them.** Each kept archive's
  manifest has a `release` section (note, date, who, digest, each sample's version), and each
  project version is a `<version>.json` beside them. So a rebuilt site gets everything back:
  `./mutint import --restore-accessions` restores each number **and the version it was at**
  (the manifest carries `version` for the experiment, its samples and its project), and
  `./mutint releases --import <folder>` (`releases.adopt`) rebuilds every `Release` and
  `ProjectRelease` row from the files `--export` copied out, or from the store's own. Adopt
  raises versions to the newest it finds and never lowers one.
- **A version with no kept file still counts.** Where only the numbers came back, the box
  says which version this is and that the earlier files are not kept here, and the next
  release is the one after it.

### An experiment travels as an archive

`mutint_import/archive.py` writes an experiment as one zip and reads it back: `mutint.json`
(the manifest), `metadata.csv`, the stored reference pair byte for byte, and one `.gd` or
VCF per sample -- VCF where the sample arrived as one, since that export is verbatim.
**Export experiment** on the Overview and a link on the Import data page serve it
(`/import/archive/<id>/export`, `can_view_project`, 404 without a reference); mutint-api
serves the same bytes for a public experiment. It carries mutations and the reference and
nothing derived from reads: alignments, coverage and the report are gigabytes, and every
analysis reads the mutations. Writer and reader sit in one module, as `vcf_import` and
`vcf_export` do, so the two halves cannot disagree about a key.

**The manifest is authoritative on import.** `handle_archives` installs the reference
through `install_annotation` (all or nothing: a different sequence refuses every row, a newer
annotation of the same one replaces the target's), imports each sample file through the same
`.gd` and VCF importers a plain drop uses, and then `apply_manifest` overwrites the
experiment's name and notes, the populations' description/species/strain, each sample's
flags, description and four `mutint_core` groups, the publications and the ancestor. A lock
is not carried and nothing about the project is. Derived data is rebuilt once at the end,
after the ancestor is set, since it subtracts that sample.

**A sample with several callers lists its files under `calls`**, each with its caller, version
and whether it counts, and that makes the archive version 2. Version 1 is written whenever no
sample needs it, so an older MutInt can read an archive of a one-caller experiment. An empty
`calls` says no caller was run, which is not the same as finding nothing.

Five decisions are load-bearing:

- **Placement goes through the seam, from the archive's own CSV.** `placement_for` parses
  `metadata_csv(manifest)` with `metadata.parse` and installs it with a nested
  `metadata.applying` (which restores the outer slot), so the archive's `metadata.csv` and
  the coordinate the importer applies are one text -- and re-importing an archive lands on
  the same samples, because the chain is `get_or_create` on the coordinate. The sample each
  entry became is then found by that coordinate (`find_imported`), not by `source_name`,
  which the manifest may have just rewritten.
- **`metadata.split_paths` leaves a CSV with a `mutint.json` sibling alone.** It matches by
  basename at any depth, so it would otherwise take the archive's CSV for the whole drop and
  report every row as naming nothing.
- **The handler runs first and claims everything under its folder** (`PRIORITY_ARCHIVE = 5`).
  `run_import` hands a path to the first claimant, so the reference pair and the sample
  files never reach the handlers that would route them by suffix, with no change to those
  handlers' detects. It is offered with or without a reference, like Results Folder.
- **Its patterns are `mutint.json` and `.zip`, never `.gd`.** `identify()` names types in
  priority order and this handler is first, so a stray `.gd` on any tab would otherwise be
  described as looking like an archive. `directories=["samples", "reference"]` is what makes
  the page upload the folder's contents for the tab.
- **A zip is unpacked into a temporary directory, not beside the drop**, with every member
  checked to land inside it. A CLI import may be walking a directory the operator keeps, and
  the staging area is removed anyway. `zipfile` into a `BytesIO` on the way out, not
  zipstream-ng: genomes are megabytes, the result is trivially testable, and a failure is a
  clean 500 rather than a truncated stream.

`mutint_import/tests/test_archive.py` holds the round trip -- every field, population,
publication, the ancestor and the call set equal on a fresh experiment, from the folder,
from the zip and from the CLI -- and `docs/using/exporting-an-experiment.md` is the guide.

### Reference annotators run on the reference after it lands

`mutint_common/annotator_registry.py` is the tenth registry, and the first whose contribution
is a *step*: a component registers something that runs on the reference genome once it is
stored, rather than a page, a link, a handler or a panel of content. The Import data page's two
reference tabs draw a fieldset per annotator -- an enable box and a description core owns, the
component's body-only template beneath -- and run the ticked ones after the reference lands;
the Update Annotation tab also offers **Run annotators** against the stored reference with
nothing uploaded (`import_views.annotate_view`, `POST /import/annotate`). The case that asked
for it is ISEScan (`mutint-isescan`): breseq's own manual says to predict IS elements on the
reference and merge them in with `CONVERT-REFERENCE -s`, so an insertion is one MOB rather than
two junctions -- an annotation *derived* from the sequence by a tool that takes minutes.

**Panels are keyed off the handler, not off a list of type names.** `register_import_handler`
gained `annotators=`, which core sets on `reference` and `replace_annotation`: "this import
establishes or updates the reference" is a fact about the handler, and a plugin shipping its
own reference-establishing handler gets the panels by saying so. A Results Folder import never
runs one, whatever was posted.

**A queued annotator is watched from the page, not from `/jobs/`.** `run` may return a
`job_id` beside its message, and two things follow from it. Core reverses it into the link the
summary row's label becomes -- *core*, because every part of that row is written with
`textContent` precisely because the words come from components, so an `href` is the one thing
a component must not be able to hand the page; an integer cannot carry a `javascript:`. And
the job itself, enqueued with `jobs.enqueue(annotates_reference=True)`, is drawn live in a
panel under the **tab strip** -- `import/_tabs.html`, so every page wearing the strip has it,
core's tabs and a plugin's page alike -- with its status, its log and a Cancel button, polled
from `/import/annotators/status` while anything is in flight.

Under the strip rather than on a tab, and that is the whole of why it works: the Reference
Sequence tab is `only_without_reference=True`, and a first-reference drop **reloads the page**,
so the tab the person was looking at has left the strip by the time it comes back and
`import_view` falls back to another one. A panel drawn on that tab is the one thing they
cannot get back to. `mutint_import/annotation_status.py` is the single answer all three
surfaces read -- the view, the tag, the endpoint -- so they cannot disagree.

**Import is held on every tab while it runs**, which is not about data integrity: the lock
orders the writes and `install_annotation` re-annotates every mutation afterwards. It is about
the calls. A breseq folder, a `.gd` or a VCF that lands now was *called* against the reference
as it stands, with each IS insertion as two junctions -- which is exactly what running ISEScan
first is for, and which re-annotating the genome cannot turn back into a MOB. mutint-breseq's
launcher holds its own button the same way, by listening to `mutint:annotation-status`; the
shared script deliberately touches no button itself, since it loads on pages core does not own.

**Busy is the queue's answer and never a component's claim**, and the escape hatches follow
from it. `jobs.annotation_jobs` treats its rows as candidates and asks `status_of` about each,
so a worker killed outright -- which `./mutint start`'s own shutdown does -- cannot hold an
experiment for ever; a cancel-requested job drops out immediately, which is what makes Cancel
mean something when no worker is running at all; and the panel carries `/jobs/`'s own stalled
hedge, which earns its place here more than there because here it explains a button being off.

**There is deliberately no `pending(experiment)` callable on the registry**, and the refusal is
the interesting part. It was the obvious design. But once the queue is the authority, every id
such a callable could return is already a `Job` row carrying `experiment` -- so the only thing
a component contributes is one bit, and a registration parameter, an entry key, per-annotator
isolation and a contract to carry one bit is ceremony. The bit is a column, beside `cancellable`
which is a flag of exactly the same shape, and it is declared at the **enqueue site**, the only
place that can be wrong and right at the same moment. Deriving it from `Job.component` instead
needs no migration and is correct only while mutint-isescan happens to enqueue nothing else.

**Options travel by input name and are decided by the component.** The page collects every
`name=` input in a fieldset into `{name: value}` -- checkboxes as booleans -- and posts them
with the finalize (and with the confirm-rename re-post, which is the same import). `enabled`
is the one key core owns. `clean_selections` refuses an unknown name or a non-mapping outright
and hands the rest to the component's `clean`, whose `ValueError` becomes a 400 naming the
annotator's label -- before the download and the lock, so a bad form costs nothing and the
session stays open. `run` is expected to return promptly and to return a message; a tool that
takes minutes enqueues a job and says so. One annotator raising is an error on its own summary
row and the rest still run: the reference is already installed by then, and one component's
fault must not read as a failed import.

**`install_annotation` is the one write, and the plain Update Annotation drop goes through
it too.** `mutint_import.annotation.install_annotation(experiment, gff3_text, sequences)` is
`establish_or_check(update_annotation=True)` followed by what that call deliberately does not
do -- `clear_cache`, `reannotate_experiment`, `run_post_processing` -- so a replaced annotation
reaches every mutation's gene names and every derived table. It used to leave them stale until
somebody ran `./mutint reannotate`, which nobody did; `_ingest_reference` calls it now.
Reannotation is skipped when the reference was just created (nothing has mutations before a
reference) and when the stored digest did not change (the same annotation arrived again).
It takes no lock: a request holds the import lock through `finalize_upload` and the endpoint,
and a task takes it through **`import_lock.hold_waiting`** -- mutint-breseq's
`_wait_for_import_lock` promoted, a context manager that polls rather than refuses, with a
`check` callable so a cancelled job stops waiting. **It does not wait on a lock this process
holds**: under the immediate task backend the task runs inside the request that holds it --
every test, and the finalize and Run annotators paths both hold it around `run_annotators`
-- and the first version of this waited on itself for the whole timeout. The holder string
carries host and pid, so "held by this process" is answerable; a worker is another process.

**A partial IS element is a pseudo `mobile_element`, and the stored form carries it now.**
breseq's `flag_pseudo` marks one and `repeat_family_sequence` skips pseudo copies when picking
a family's consensus; `render_breseq_gff3` wrote `Pseudo` for genes alone, so a partial element
came back whole on reload and joined the vote. The GFF3 loader and renderer and the GenBank
loader carry it for `mobile_element` now, never for `repeat_region` (`NEVER_PSEUDO_TYPES`).
A stored GFF3 whose GenBank had `/pseudo` on a `mobile_element` renders differently and its
`gff3_sha256` changes; that column only decides "same annotation, skip".

**A partial end is named by coordinate, not by strand, in the model and in the stored GFF3.**
`FeatureLocation.start_is_indeterminate` is the low coordinate's `<` and `end_is_indeterminate`
the high coordinate's `>`, whatever the strand -- breseq's `cLocation`, its GenBank reader, its
GFF3 writer and `ReadGFF` all agree on that, and so do the GenBank loader, `_location_for` and
the GenBank export here. `render_breseq_gff3` writes `indeterminate_coordinate` the same way,
on every sublocation, with `start,end` as two values joined by an **unescaped** comma: the
loader splits on `,` before unescaping, breseq's rule, so `start%2Cend` is one value that
matches neither word. The `stranded_*` accessors are the annotator's question -- which end is
5' -- and are not the file's. `PartialEndsTestCase` holds the markers through GenBank ->
stored GFF3 -> GenBank. The writer named the ends by strand and escaped the comma until
October 2026, so a reference stored before then has minus-strand partial genes flagged at the
wrong end and both-ends genes flagged at neither; it is repaired by installing the original
annotation again (Update Annotation, or `./mutint reannotate --ref`), which the changed
`gff3_sha256` lets through rather than skipping.

**The stored GFF3 keeps what a GenBank said, not only what breseq annotates from.** The
model (`annotate/model.py`) has `Feature.attributes` -- `{key: [values]}`, every qualifier
that fed no field: `old_locus_tag`, `db_xref`, `protein_id`, `EC_number`, `GO_*`,
`inference`, `note`, `codon_start`, a bare `/ribosomal_slippage` as an empty value -- and
`AnnotatedSequence.metadata`, the record's DEFINITION (as `Note`, which is what breseq reads
a region row's Note as), organism, taxonomy, comment, date and the `source` feature's
qualifiers. Every feature type the file carries is loaded -- `regulatory`, `misc_feature`,
a `gene` with nothing under it -- kept in `features` and never in `gene_locations` or
`repeat_locations`, so the
annotator and every plugin that reads those lists see nothing new; the four places that walk
`features` unfiltered were checked, and mutint-isescan's `infer_strand` now takes genes only.
`render_breseq_gff3` writes the extras after `ATTRIBUTE_ORDER`, sorted by key, comma-joined
through `_escape_value`; the record level goes on the contig's `region` row, which is
written whenever topology *or* metadata is known, and `reference.with_topology` rewrites
only `Is_circular` and keeps the rest. breseq's `ReadGFF` keeps every attribute and writes
it back, and has no feature-type filter, so the file is still what a run is handed
untouched (verified with `CONVERT-REFERENCE`). Values are kept on one line: breseq's escape
table has no `%0A`, so a newline would come back from it as `%250A`.

Four rules make the round trip exact, and `test_reference_qualifiers.py` holds each:

- **`UNSTORABLE_ATTRIBUTES`** (in the model, applied by both loaders) are never kept as
  extras, because a loader -- ours or breseq's -- interprets them: `accession`,
  `locus_tag`, `gene`, `product`, the `ATTRIBUTE_ORDER` keys, `Is_circular`, and
  `translation`, which the export regenerates from the sequence, the table and
  `codon_start` and withholds where the reading has a stop inside it. Measured on a 3.3 Mb
  NCBI-annotated genome: all 3029 translations reproduced exactly, 42 slippage CDS included.
- **A `gene` is folded, not stored.** `fold_gene_features` puts a GenBank gene's symbol,
  locus tag and the qualifiers its child lacks onto the CDS or RNA at the same span and
  drops the row -- so the stored form still has one row per locus and
  `test_reference_upload`'s "no `gene` row" holds -- and keeps a gene with no feature under
  it as a `gene` row. The export writes a `gene` back over every feature with a locus tag
  (not a repeat, a regulatory element or a misc_feature), skipping a locus whose kept gene
  row already says so. That is NCBI's shape and an approximation of the file's own gene set,
  and the docs say so.
- **A GenBank and breseq's GFF3 of one genome no longer render byte-identically** when the
  GenBank has a header: the region row is the difference. The import's identity was never
  that -- it is `sequence_sha256` -- and `test_reference_upload` asserts the property that
  is load-bearing: same sequences, same feature rows, the header the one extra row.
  `write_genbank` in those tests writes no DEFINITION by default for that reason.
- **The loaders agree on fallbacks.** A repeat named only by breseq's own `/name` (what its
  GenBank writer emits for an ISEScan element) takes it, trimmed as the GFF3 loader trims a
  `Name`, so `IS3_176` is `IS3` both ways; a feature of any other type takes a name only
  from `gene`/`locus_tag` and a product only from `product`, with no `note` fallback,
  because that is what the stored row can say back.

A reference stored before this keeps its old, qualifier-less GFF3 until its annotation is
installed again, which the changed `gff3_sha256` lets through rather than skipping. The seam
for a view or an analysis that wants one of these fields is the loaded model, through
`annotation.reference_sequences_for(experiment)`; igv's gene track shows every attribute in
its popup with no further work.

### Steps on a sample's reads, and links from its page

Two registries exist for a component that works on the reads a sample is made from:
`mutint_common/read_step_registry.py` (the twelfth) and `sample_link_registry.py` (the
thirteenth). mutint-breseq is the producer, its own fastp trimming is the first step, and
mutint-fastqc's FastQC report is the second. `docs/plugin/read-steps.md` is the guide.

**Core owns the seam and runs nothing.** Core has no reads. A **producer** stores the step
names somebody ticked, checks them at launch with `clean_selection(check_available=True)`, and
in its task calls `run_read_steps(selected, ReadStepContext(...))`. Then it calls either
`attach_read_steps` or `discard_read_steps`. The loop, the order and the endings live here
rather than in the producer, so a second producer, such as another variant caller, gets them by
calling the same functions instead of copying mutint-breseq's task.

Four things about it are load-bearing:

- **Two stages, and the stage decides order, not the app.** Every `inspect` step, which only
  looks and whose return value is ignored, runs before every `transform` step, which may hand
  back a replacement read list. A QC report therefore describes what was uploaded rather than
  what trimming left, whichever app loads first. This is the third registry that takes an
  order, after `import_registry` and `rebuild_registry`, for their reason: what a step sees
  depends on what ran before it.
- **The sample does not exist while the steps run.** A step keys what it keeps by
  `ctx.producer`, a string naming the producer's run, and is later told either
  `attach(producer, sample)` or `discard(producer)`. Both are isolated per step and logged,
  never raised: by then the producer's run has already succeeded or failed, and a consumer's
  bookkeeping must not change which.
- **A step's failure is the producer's only when the step says so.** `ReadStepFailed` fails the
  run; trimming raises it. An advisory step catches its own trouble and calls `ctx.note`.
  `Cancelled`, `TimeoutExpired` and `OSError` propagate, so a producer maps them the way it maps
  its own tool's. `run_read_steps` polls the cancellation flag between steps and after the
  last one, raising the same `Cancelled` as `run_tool`.
- **`ctx.run_tool` is `run_tool` bound to the run**, with its log, deadline and flag, so a
  step's tool is cancellable and its output appears in the job's log while it runs, for free.

**`sample_link_registry` is links, not panels.** A callable `(sample, request) -> [(label,
url, title)]` is drawn by `{% sample_links sample %}` in `sample/_inputs.html`, which is the
box at the top of the Mutations page and the sample edit page. A sample's page is its
mutations, and a component adds a way to something else. A provider that raises is dropped
with a logged warning, the posture `panel_registry` takes. Core registers through it too:
`mutint_sample.sample_links` puts breseq's report, its summary and a curation check's report
in that box, which is why the Mutations page's crosslink row no longer carries them.

**`tools.tool_environment()` is the one environment every component runs a tool under** --
breseq, fastp, ISEScan, sendsketch and FastQC alike. It puts `<tools>/bin` first on PATH and,
where bioconda's `openjdk` put a JVM at `lib/jvm/bin`, adds that directory and sets
`JAVA_HOME` and `JAVA_LD_LIBRARY_PATH`. A Java tool otherwise runs on the host's java: the
developer's Mac has one, and a clean machine has none. One function is what makes that true
of a Java tool added to any component, rather than of the ones whose author remembered.

### Staging a drop that is not an import

`mutint_import/staging.py` is the same upload machinery opened for a **component** rather than
for the import registry. It exists because `mutint-breseq` takes FASTQ reads, which are not a
mutation file at all: they are the input to a job whose *output* is imported hours later, and
which needs a sample name and a command line beside them. `handle(experiment, staged_root,
paths, user)` can carry neither, and the Import data page has no box to put either in.

Registering an import handler anyway would have been the smaller change and is the wrong one
— a tab that cannot carry what the entry needs. So the split is made one level
down, and core keeps only the half that is about **bytes arriving safely**: the permission
check, the manifest, path containment, the chunk endpoint and the TTL reaper. What the bytes
are *for* belongs to the component.

Three things about it are load-bearing:

- **`claim` is the handover, and after it nothing in core deletes that directory.** Before it,
  an abandoned session is reaped on the TTL like any other. The asymmetry is the whole reason
  `claimed` is a fourth state: a breseq run is hours, so a component's work legitimately
  outlives the TTL, and a reaper deleting the files out from under it would be a failure
  nobody could reproduce. The cost is that a claim nobody finishes leaks a directory — which
  is why the documented shape is claim, move the files somewhere the component reaps itself,
  `close`.
- **`finalize_upload` refuses a session with a `consumer`**, with a 409 naming it. Not
  tidiness: such a session carries no `import_type`, so `run_import` would fall through to
  auto-detect and hand the files to whichever registered handler claimed the suffix. FASTQ
  reads becoming an attempted reference import is a *wrong import* rather than an error, which
  is the failure mode worth spending a branch on. There is deliberately no
  `staging/<id>/finalize` for the same reason.
- **It is not a ninth registry**, because there is nothing for an app to contribute. Nobody
  enumerates staging sessions by component; a component calls a function. A registry whose
  entries are never iterated is a dictionary with ceremony.

`store.component_dir(component, key)` is the durable half — `<store>/components/<app>/<pk>/`,
the one function in `store.py` that does not name an artifact core owns, because core cannot
know what a component keeps. It still owns the *shape*, checking the component against an
app-label pattern and the key against an integer, so "no client-supplied path component
reaches the filesystem" still holds. Nothing reaps it; a `post_delete` receiver on the row it
is keyed by is the intended lifecycle, which for a row hanging off `Experiment` with `CASCADE`
means deleting the experiment reaches the files with nothing further written.

`docs/plugin/staging.md` is the guide; `mutint_import/tests/test_staging.py` pins the boundary.

**The uploader is shared JS now**, in `mutint_common/staticfiles/js/mutint_upload.js` and loaded
from `base.html`: `mutintUpload(entries, {experimentId, importType|consumer, onProgress})`,
plus `mutintCollectDropped` and `mutintFromFileList`. `mutintPostJson` and `mutintCsrfHeader`
live in `mutint_crud.js`, so **reading the CSRF cookie has one definition** — `mutintPost`
sends FormData and stringifies every value, so an endpoint taking a structure needs the JSON
sibling rather than a hand-rolled `fetch`.

### Reads by accession come from ENA

`mutint_import/sra.py` and `mutint_import/sra_fetch.py` fetch sequencing reads from the SRA by
accession -- a run, a sample, an experiment or a study -- and they are the reads counterpart
of `accessions.py` and `ncbi_fetch.py`: a pure module for the rules and a networked one for
the asking, `resolve` before anything is written, one `FetchError` because every caller shows
the sentence, every `requests` exception through `mutint_sample.ncbi.redact`. Core has no
page that uses them. The consumer is `mutint-breseq`, whose launch page takes accessions
beside or instead of a FASTQ drop, and the guide for the next consumer is **Reads by
accession** in `docs/plugin/staging.md`.

**ENA, over HTTPS, and no tool.** EBI's mirror of the archive answers one portal query with a
row per run for whichever kind of accession was asked about, and serves each run's reads as
plain `fastq.gz` with an MD5 and a size beside each -- so the whole cost is `requests`, which
was already here for NCBI. `sra-tools` would have been a conda package, a `prefetch` cache and
an SRA-to-FASTQ conversion as long as the download; it covers the runs ENA has not mirrored
or that were submitted as alignments, and those are refused with a sentence naming the run
instead. `library_layout` is carried for display and decides nothing: which files are mates
is breseq's filename rule, and ENA's names (`<run>_1.fastq.gz`, `_2`) already pair under it.

**A shape check is safe here where `accessions.kind()` says it is not.** An SRA accession is
a fixed prefix and digits in a namespace NCBI controls; a token fitting none of the four
shapes is not going to be found under any of them, so refusing it by shape costs nothing a
lookup would have recovered and buys a sentence naming the kinds instead of ENA's empty `[]`.

**Resolve is where the refusals live, because refusing there costs nothing.** An accession
ENA does not know, a run with no FASTQ, one run reached by two tokens (a study and one of its
runs -- it would download one filename twice and, in a mode naming a sample per accession,
name two samples for one set of reads), and the two caps: `MUTINT_SRA_MAX_RUNS` and
`MUTINT_SRA_MAX_BYTES`, which are what stop a pasted BioProject from becoming a day of
downloads and a hundred breseq runs. Both name themselves in the sentence.

**The download is written for a worker, not a request**, which is the one way it differs
from `ncbi_fetch`: a reference is kilobytes inside a finalize, a run is gigabytes and hours.
It streams to `<name>.part`, hashes as it goes, and renames only when MD5 and size both match;
a failure or a cancellation unlinks the part-file so nothing that looks like a whole read file
is left where a tool could pick it up, while completed files stay because a failed run keeps
everything. `report=` is for `logs.write`, `is_cancelled=` is asked between chunks at most
every `CANCEL_POLL_SECONDS` and raises `mutint_jobs.processes.Cancelled` -- the class the
tool runner raises, so a task downloading and a task shelling out are cancelled the same way.
No `Range` resume: nothing re-enters a failed run and a cancelled one deletes its reads
directory anyway. `MUTINT_SRA_TIMEOUT` bounds *silence* per socket read, not the transfer.

**Which runs are one sample is decided in `sra.samples_in`**: every run under a sample or
experiment accession is one sample with several read files (a lane split, in effect), and a
study is one sample per BioSample in it. `sra.sample_name_for` names it by ENA's
`sample_alias` -- the submitter's own name, `REL768A` for the LTEE's clones -- falling back to
the accession when the alias is blank or fails the `usable` test the consumer passes, because
what may be a sample name is the consumer's rule and this module has none. A sample records
the **run** as its input, one `KIND_SRA` entry per run, which is what `inputs.py` promised
the day the kind was reserved; the NCBI link that constant carries works for a run and for a
BioSample.

### Seeing and stopping background work

`mutint_jobs` is `/jobs/`: your queued and running work, everyone's if you are a superuser, with
a Cancel button on anything that can take one. It exists because `django_tasks_db` records a
status against a UUID nobody sees — no user column, no label, and no metadata field to put
either in. That is enough for a worker and not for a person, and `mutint-breseq` puts
twelve-hour jobs on the queue.

**`Job` is a side record, not a second queue**, and the distinction is the design:

- **It stores no status.** Status is asked of the queue every time a row renders, through the
  *standard* API (`task.get_result(id).status`), so the two cannot drift and the page survives
  `TASKS` being pointed at Redis or Celery. A row here claiming `running` an hour after the
  worker finished is exactly the failure that makes a jobs page worse than none.
- **It stores the one thing the queue has no opinion about**: that somebody asked this to stop.

**Cancelling a running task can only be cooperative, and that is the library's property rather
than a choice.** There is no cancel API and no cancelled status — `TaskResultStatus` is READY,
RUNNING, SUCCESSFUL, FAILED — and the worker calls `task.call(...)` and looks at nothing again
until it returns. `TaskContext` hands the task no cancellation token either. So core supplies a
flag and the task polls it.

**The queue row is never touched, and this is the trap worth knowing.** The tempting
optimisation is that a job which has not started could have its row deleted so it never runs.
Two independent reasons not to:

- **Deleting a claimed row kills the worker.** Django 6.1 raises `Model.NotUpdated` on a
  zero-row `save(update_fields=...)`; `set_successful` retries three times and re-raises,
  `set_failed` raises again from inside the except block, and that escapes `run_task`, escapes
  the run loop, and takes the process down along with every other job it would have run. The
  race is real: the worker claims inside `SELECT ... FOR UPDATE SKIP LOCKED`, so a delete can
  read READY, block on the lock, and delete a row that has since become RUNNING.
- **Writing a status instead is silently undone**, because `set_successful` / `set_failed`
  write `status` back blindly when the task finishes.

So the flag is the whole mechanism, and it behaves the same whether the job had been claimed or
not. The honest cost: a job cancelled before a worker reaches it is still picked up later and
returns having done nothing, and with no worker running it stays on the queue indefinitely. The
`Job` says cancelled either way, which is the question that was actually asked.

**`annotates_reference` is the second flag, and it is a different kind of statement.**
`cancellable` is a **promise about behaviour** -- this task polls -- and the task is what keeps
it. This is a **claim about effect** -- this job rewrites the experiment's annotation through
`install_annotation` -- and the task does nothing with it at all; core reads it, to draw the
Import data page's annotation panel and hold every Import button on that experiment. Named for
the effect rather than for core's policy: `blocks_import` would put one page's decision into a
flag the producer sets, and the producer knows what it writes, not what somebody else will do
about it. `jobs.annotation_jobs(experiment)` is the query, capped, and it asks the queue about
every candidate rather than trusting a stored status -- see **Reference annotators run on the
reference after it lands**.

**`jobs.finished(status)` and `jobs.row(job, user=...)` are public**, having been `views._row`
and `views._finished` until a second surface needed them. `row` takes `user` as a **required**
keyword and gates two of its keys on it, and the reason is worth keeping because it looks like
belt and braces on this page: `/jobs/` lists `for_user(user)`, so `may_cancel` and `may_view`
are no-ops there. They are load-bearing on the annotation panel, which shows a viewer somebody
*else's* job.

**That panel is a deliberate widening of `may_view`'s rule, and it belongs stated here.** The
rule is that standing to read a job comes from having asked for it, and that is right for a
log, which is a tool's account of work. It is wrong for the *existence* of a job that is
switching a button off in front of somebody: a disabled control with no reason beside it is a
dead end. So a colleague who can edit the experiment sees the job's label, its status and whose
it is, and gets neither the log nor the Cancel button. `for_user` is deliberately not used
there -- it would show the owner a busy panel and everybody else a disabled button beside an
empty one, which is the worst of both.

**`cancellable` is a promise the task makes**, defaulting to False. A task that does not poll
cannot be stopped, and the page renders a button only where pressing it would do something.
`/jobs/<pk>/cancel` refuses a non-cancellable job with a 409 rather than accepting and quietly
ignoring it, and answers **404 rather than 403** for a job the caller may not touch, so the
endpoint cannot be used to discover which job ids exist.

**Two places the backend is named, and both are deliberate.** `queue.unattributed()` reads
`DBTaskResult` directly because *"what else is on the queue"* is not expressible in the standard
API — which can only answer about a result id you already hold — and it returns `[]` rather than
raising under any other backend. Everything else goes through `get_result`. The unattributed
section is superusers-only (with no owner and no label there is nothing to tell anybody else)
and capped, because the only index on `status` is partial on READY and there is none on
`enqueued_at`.

**Coverage derivation is attributed**: `mutint_import/breseq_folder.py` enqueues it through
`jobs.enqueue`, with the importing user, a label naming the sample, and `cancellable=True`. A
bare `task.enqueue` creates no `Job`, and a job with no `Job` appears only in the
superuser-only unattributed panel, with no owner, no label and no Cancel button -- invisible
to the person whose import queued it.

**That last flag needs `@task(takes_context=True)` to be honest.** `jobs.is_cancelled` takes
the queue's own id, and `build_coverage(sample_id)` has no other way to know its own --
unlike `mutint-breseq`, whose `BreseqRun` row stores `task_result_id`. Django 6.1 hands a
`TaskContext` whose `task_result.id` is exactly that. The check is polled **once, at entry**,
which is the only place it would mean anything: the derivation is a single `build_for` call
with no loop to check inside, and `request_cancel` deliberately never touches the queue row, so
a job cancelled while queued is handed to a worker anyway.

**`is_cancelled` cannot raise**, the posture `queue.status_of` takes beside it: a database
with no `mutint_jobs_job` table would otherwise fail every coverage task with an
`UndefinedTable` that says nothing about coverage. "Cannot tell" means *not cancelled*, and
that direction is deliberate: the cost is a cancellation ignored, which the person can see and
ask for again, where the other way silently skips work nobody cancelled.

**The unattributed list is two queries**: unfinished rows first, then `UNATTRIBUTED_LIMIT`
of the most recent finished ones. One global `order_by("-enqueued_at")[:50]` would push a
stranded READY row from last month off the list behind this morning's successes -- and for
work enqueued without a `Job`, that panel is the only place it is visible at all. The split is
cheaper as well as correct: the unfinished half rides `tasks_db_new_ordering_idx`, which is
partial on READY, while a global sort on `enqueued_at` has no index behind it.

**Deleting a queue row is dangerous, and `./mutint reap_jobs` is the one thing that does it.**
The worker claims inside `SELECT ... FOR UPDATE SKIP LOCKED`, so a plain
`.filter(status=READY).delete()` can read a row as READY, block on the worker's lock, and
delete one that has since become RUNNING -- after which `set_successful` raises
`Model.NotUpdated` on its zero-row `save(update_fields=...)`, `set_failed` raises again from
inside the except block, and the exception escapes the run loop and **takes the worker process
down** with every other job it would have run. `queue.reap_stranded_rows` collects ids under
`select_for_update(skip_locked=True)` in one transaction and deletes exactly those, which
passes over anything a live worker holds. There is a test asserting the `skip_locked`, because
this is a failure nothing else would catch until it happened in production.

It removes only the `Job` rows whose queue row it just removed. A `Job` whose result the
library's pruner already discarded is not litter -- it is the ordinary end of a finished job,
which `STATUS_UNKNOWN` exists to render, and deleting it would throw away the installation's
record of work it did, which is what every `SET_NULL` on that model is there to preserve.

**A job's log is a file, and `/jobs/<pk>/log` is where it is read.** `mutint_jobs.logs` owns
it and `mutint_jobs.processes.run_tool` writes it: a command's stdout and stderr go straight
into an open file rather than into a `PIPE`, which is what makes a running job's output
readable at all. The page renders the **whole** log in a viewport-tall box that opens scrolled
to the end, with Refresh, Top, Bottom, a download, and an **Auto-refresh** checkbox that
follows a running job.

Four things about it are load-bearing:

- **It is keyed by the queue's result id, not by `Job.pk`.** A `Job` row is created *after*
  `task.enqueue` returns, so under an immediate backend -- which the whole test suite runs on
  -- the task executes before its row exists, and a pk-keyed log would be written nowhere,
  silently. `store.component_dir` therefore takes a generated id as well as a primary key,
  under a pattern with no separator in it; the type check beside that pattern is not
  redundant, because `str(None)` is `"None"` and would otherwise be a perfectly good directory
  name shared by every caller that lost its key.
- **A task learns its own id from `TaskContext`**, for the same reason -- its own row's copy
  is not set yet. `mutint_breseq.tasks._queue_id` prefers the context and falls back to the
  row; `build_coverage` has taken the context all along.
- **`task_finished` gzips it**, one receiver in `mutint_jobs/receivers.py` covering every job
  with no line in any task. It fires on the failure path too, and under `ImmediateBackend`. A
  worker killed outright never fires it, so every reader accepts an uncompressed file as well.
- **The cost of keying by the queue's id** is that work enqueued with a bare `task.enqueue`
  leaves a log no `post_delete` can reach. `logs.orphans` finds those and `./mutint reap_jobs`
  sweeps them, which is the command that already exists for exactly that class of litter.

**It follows a running job, and the two rules that make that bearable are the design.** This
page was deliberately *not* polled for a long while, on the argument that a page moving under
a reader is worse than a Refresh they press. The argument was right and the conclusion was
wrong: watching a three-hour breseq run meant reloading the whole page every minute and losing
your place each time. What replaces it is not "poll anyway" but two guards --

- **Append, never repaint.** The page holds a byte `offset` and each poll asks
  `logs.read_since` for what is new after it, so only the new text reaches the DOM. A
  selection inside the log survives, nothing below the fold reflows, and an idle poll
  transfers an empty string rather than re-sending what the reader already has. `reset` is
  the server's word for the two cases where appending is not possible -- the log was replaced,
  or the gap was past `MAX_RENDER_BYTES` -- and is the only thing that repaints.
- **Follow only from the bottom.** Whether the box was scrolled to the end is measured
  *before* the DOM is touched and re-pinned after only if it was. Scrolled up, a pure append is
  still applied (it lands below the fold and moves nothing) but a *repaint* is deferred -- that
  being the one case that would move the page under somebody reading it. **The offset is not
  advanced when a repaint is deferred**, so the next poll taken at the bottom brings the same
  content and applies it; advancing it would skip that text for good.

Three smaller things, each a bug avoided rather than a preference:

- **The page tracks a byte offset, never the text it holds.** Comparing a response against
  `box.textContent` is the version of this that was written first, and it has to reckon with
  the HTML parser -- which folds CR into LF and NUL into U+FFFD -- so a log carrying either
  failed the comparison and repainted for the life of the page. An offset is the server's own
  count and nothing in the DOM can perturb it. It also settles what the reader actually
  asked for: a log is no longer capped at the size of one response, so watching a long run
  stops throwing away the scrollback. `logs.read_since` holds back a trailing partial UTF-8
  sequence so the next read starts on a character boundary; splitting one would decode to a
  replacement character on each side of the seam, which no later read could repair.
- **`TAIL_BYTES` and `MAX_RENDER_BYTES` are different questions.** The first is what a *row*
  stores as its own copy (`BreseqRun.log`, `IsescanRun.log`, through `read_tail`, from the end
  because that is where a failure says why). The second is the ceiling on one response, and so
  on what the box holds -- 8 MB, against a complete REL606 run measured at 63 KB, because its
  job is to stop a runaway tool taking the browser down rather than to trim ordinary output.
  Past it the page repaints from the end and says so, and the notice is sticky: a dropped
  front does not come back on a later poll.
- **The box and the script are rendered whenever the job is unfinished**, not only when a log
  already exists. `has_log` alone is the obvious gate and is exactly wrong -- a page opened the
  second a run is launched has no log, so it would get no box, no script and no poll, which is
  the one case live tailing is for.
- **The status is read before the log, in both readers.** A job can finish between the two, and
  this order means any final write is already in the text being returned; the other order stops
  the page polling on a log missing its last lines, with nothing to say so.

`_finished(status)` is shared by the rows and by both log readers rather than spelled three
times, which is how the log page and `/jobs/` are kept from disagreeing about when a job
stopped. The poll answers 200 with empty text for a job that has printed nothing -- unlike the
download, which 404s -- because a job that has not started must still be pollable.

How promptly output appears is the **child's** choice: a tool whose stdout is not a terminal
block-buffers, and a refresh shows what it has flushed. A pipe would behave identically -- the
buffering is on the far side of it -- and only a pty would change that.

**Both readers prefer the plain log to the gzip, and that is not arbitrary.** Two files can
exist at once in two ways: while `compress` runs -- where the plain one is complete and
untouched until the gzip beside it is finished -- and when a job **writes again** after being
compressed, which opens a new plain file beside the old gzip. Preferring the gzip was right for
the first and wrong for the second: it showed the previous run's log and hid the one in
progress. Preferring the plain file is correct for both.

**`queue.STATUS_LABELS` is what a status is called in front of a person**, and the log page
renders through it. `jobs/list.html` carries the same mapping in JavaScript because it builds
its rows client-side; the two are kept in step by hand, and the failure to avoid is one
surface calling a status `unknown` while the other calls it "No longer on the queue".

**The sidebar link is in `base.html`'s account block, not `nav_registry`.** That registry's one
per-user gate is `requires_edit` — write access to the selected experiment's project — and this
is not that question: a registered entry would render for anonymous visitors and lead to a 403,
the dead end `project/list.html`'s comment refuses. It reads as an account entry anyway: these
are the jobs *you* asked for, beside the password *you* change. Adding `visible_to=` for one
entry would be a mechanism with a single producer, which is the reasoning already recorded for
the account block itself.

**A trap when testing:** `ImmediateBackend.supports_get_result` is False, so under the suite's
own settings every job's status reads as unknown and the page shows "no longer on the queue".
That is correct — an immediate backend keeps no results — and it is why every test about
queueing overrides `TASKS` to the database backend. `mutint_jobs/tests/test_jobs.py` pins both.

#### A log page links back, and on to the result

`/jobs/<pk>/log` was a dead end: opened from a run list, it could be left only by the
browser's Back button. Its controls row now leads with **← Jobs**, then **← \<the page that
started it\>**, then a green **\<the result\> →** once the job is over. The last two come from
`mutint_common/job_link_registry.py`, the fifteenth registry, where a component registers a
callable per **task** (`register_job_links(self, tasks.run_breseq, fn)`) answering
`{"origin": job_link(label, url), "result": ...}` for a `Job`.

Three things about it are load-bearing:

- **Computed at render from the component's own rows, never stored on `Job`.** A run is
  found by its `task_result_id`, so jobs from before the registry have links, a renamed
  sample is linked by its new name, and a deleted run or sample is linked nowhere. The result
  is not known at enqueue time anyway.
- **The result waits for the queue to say the job is over**, whatever the callable answers.
  The view withholds it while the job runs, and `job_log_tail` asks the registry only on the
  poll that reports `finished`, so the button appears live without asking on every poll of a
  three-hour run. The button is rendered `hidden` so that poll has somewhere to put it.
- **An origin that is the same page as the result is dropped**, because two buttons to one
  page read as two places: ISEScan's panel and Identify Reference's tab are both.

Core's own producer is coverage (`mutint_import/job_links.py`). It keeps no row, so the sample
comes from the queue's record of the call, `queue.args_of`. It has **no origin**, because a
coverage job is enqueued by whichever import made the sample: a Results Folder drop, the CLI,
or a *breseq* run.

### Running workers with the dev server

`./mutint start` spawns `db_worker` processes alongside `runserver`, so in development the
queue drains on its own. Two real hazards had to be answered first: *runserver re-executes this
whole command line on every code change, so a spawned one becomes an orphan-management
problem*, and *a background worker that dies silently is worse than one you can see*.

**How many is `MUTINT_WORKERS`**, defaulting to half the machine's cores capped at four, with
`--workers N` on the command line beating it and `--no-worker` beating both; zero anywhere is
the same as `--no-worker`. `base_settings.default_workers()` computes it and `start.py` clamps
it again, because an assembled project can assign the setting straight into its own settings
dict without passing through that read. The cap is on the *guess*, not on a number somebody
gave; `MAX_WORKERS` is what stops a typo, and the number that makes it matter is the cluster's
`max_connections`, which `pg.py` leaves at initdb's default 100.

**The ceiling on what a pool buys is `import_lock`**, which is one lock for the whole database:
several workers finishing runs together queue up to install their results, and a worker waiting
on `hold_waiting` is taking nothing else off the queue meanwhile. The fix when it bites needs
no library change -- `db_worker` has `--queue-name` and `--exclude-queues`, so one worker on an
import queue and the rest excluding it would settle it -- but that means giving `@task` call
sites a queue name, which is a design of its own.

The first is answered by `is_first_launch()`, the `RUN_MAIN` gate this module already carries
for `migrate`: we are the reloader's *parent*, and it re-executes only the child. The second is
answered three ways, below.

**Why `start.py` and not the entry script**, which is where the other long-lived child lives:
the two constraints point opposite ways. `pg.py` is in the entry script because there is no
alternative -- settings cannot connect to a cluster that is not up. A worker has the reverse
problem: `db_worker`'s loop opens with `DBTaskResult.objects.ready()`, and on a fresh checkout
that table does not exist until `migrate --run-syncdb` has run. A missing relation raises
`ProgrammingError`, which the worker loop does **not** catch -- it catches `OperationalError`
only -- so an entry-script spawn would die in its first second on precisely the clone-and-run
path this suite is built around. `test_start_command` asserts `migrate` precedes the spawn for
that reason, rather than leaving it to a comment.

**`--no-reload`, passed explicitly, is the least obvious decision here.** Its default is
`settings.DEBUG`, so leaving it alone means *on* in dev, and `db_worker`'s own help says why
not: *"tasks may not be stopped cleanly."* Django's reloader exits from the main thread while
the worker loop is a daemon thread, so saving a file guillotines the task in flight -- for a
breseq run that is a stranded row **and** an orphaned breseq process group nothing will ever
signal, because `runner.py` deliberately put it in a session of its own. Saving a file would
saturate the machine indefinitely. The cost is that the worker runs the code as of launch,
which the startup banner says out loud.

**`--port N` is what lets two installations run at once**, 8000 by default and loopback only
whatever it is. `port_problem` binds the port the way `runserver` will, before anything is
migrated or spawned, because `runserver` finds a taken port only after both and after the
banner and the browser have announced somebody else's server. The reloader's child never
checks, and a launch `/update/` asked for waits up to `RESTART_PORT_WAIT_SECONDS`, since the
process it replaced may be a moment from letting go. Which is why the no-browser note is read
at the top of the launch. **The two installations still share cookies**, because a browser
scopes those to a host and not a port: at `127.0.0.1` on both, signing in to one signs you out
of the other, and `docs/using/commands.md` says to open one as `localhost`.

**The browser is opened through `mutint_common.browser`, which decides per platform.**
`start.py` ran macOS's `open` and nothing else, so under WSL and on Linux no browser appeared
and -- with the output captured -- nothing said why. `browser_command(url)` answers `open` on
a Mac; under WSL, detected from `microsoft` in `/proc/sys/kernel/osrelease`, `wslview` (wslu,
on the Ubuntu images) or PowerShell's `Start-Process` over the interop PATH, because the
browser to open is Windows'; `xdg-open` where it exists and `DISPLAY` or `WAYLAND_DISPLAY` is
set; and None otherwise, which the banner turns into "open that address yourself". **Not the
stdlib `webbrowser` module**: headless, it falls back to `lynx` or `w3m` and would start one in
the terminal running the server. `test_browser.py` pins the table.

#### The deadman pipe

`atexit` covers more than it looks like -- `run_with_reloader` installs `SIGTERM ->
sys.exit(0)` and ends `except KeyboardInterrupt: pass`, so Ctrl-C, SIGTERM and a closed
terminal all exit normally and run the hook. What no hook can cover is `kill -9`. So
`mutint_jobs/supervisor.py` sits between `start` and the workers, holding the read end of a
pipe whose write end only `start` has: when `start` dies **for any reason**, the kernel closes
it, the read returns EOF, and the supervisor stops every worker and the cluster.

- **The write end must stay non-inheritable**, and this is the detail that would disable the
  whole thing *silently*. `restart_with_reloader` spawns runserver with `close_fds=False`, so
  anything inheritable is handed to a process that lives as long as the server -- and the read
  would then never return. PEP 446 makes `os.pipe()` fds non-inheritable by default and only
  the supervisor's read end is passed, via `pass_fds`. That is a property of the standard
  library rather than of this code, which is why `DeadmanPipeTestCase` pins it.
- **The supervisor imports nothing from Django** and is launched **by path**. Under an
  assembled project `mutint_jobs` is importable only because `config/settings.py` puts the
  submodule directories on `sys.path`, which a process that never loads settings has not done.
  It loads `pg.py` by path for the same reason, and can only do so because `pg.py` is
  standard-library-only -- a property it has for the entry script's sake that happens to be
  exactly what is needed here.
- **The cluster half is armed only when `start` owns the cluster**, which it can answer
  directly because `os.execv` preserved the pid, so its process *is* the owner.
  `Cluster.stop_if_owner_is(pid)` takes `_FileLock` -- the same lock `ensure` holds across its
  check-start-adopt sequence, without which another invocation can find the pid dead and adopt
  while we stop the cluster underneath it -- and refuses when the owner file names somebody
  else, when the pid is alive, or when the cluster is unowned (`./mutint db start` creates
  those deliberately so a server outlives one command). **Adoption stays**, demoted to the
  backstop for a supervisor that is itself killed.
- **`atexit` is LIFO and that ordering is load-bearing.** The entry script registers the
  cluster's hook first, so `start`'s worker hook -- registered later -- runs first: workers
  down, then cluster. Reversed, `pg_ctl stop` drops the connection under a live worker, whose
  next query raises into `run_task`'s handler, whose `set_failed` then writes to the database
  that has just gone away. Every Ctrl-C would end in a traceback with no apparent cause.
- **The same ordering is why the pool is N children of one supervisor**, rather than `start`
  spawning N supervisors. Inside the supervisor the order is workers, then the parent's group,
  then the cluster, for exactly the reason above -- and N supervisors would make that a
  per-process rule: the first to finish its worker would stop the cluster while another was
  still waiting out its own grace period. Arming only one of them with `--pg-dir` does not
  help, because that one cannot see the other N-1 workers.
- **The supervisor catches SIGTERM, and must.** `_stop_worker` signals the whole group;
  without a handler the supervisor would die on the default action, so `start`'s
  `wait(timeout=...)` would return at once and its SIGKILL fallback would never fire -- while
  the workers, which answer SIGTERM by *finishing the task in hand*, went on holding database
  connections into the cluster shutdown. `WORKER_STOP_GRACE_SECONDS` is therefore larger than
  the supervisor's `GRACE_SECONDS`: the two nest, and equal would mean SIGKILLing the group
  while the supervisor was still being polite.
- **One grace period for the pool, not one each.** `_stop_all` signals every worker before
  waiting on any of them. Serially, four workers that ignore SIGTERM would be forty seconds
  before the cluster is stopped -- forty seconds of the orphaned runserver child holding port
  8000, which is the symptom `_stop_group` exists to prevent.

#### "Dies silently", answered three ways

- **The child's output is inherited, never captured.** `db_worker.configure_logging` attaches
  a StreamHandler at INFO when nothing else has, so its lines land in the same terminal as
  runserver's. Redirecting them anywhere is precisely what the objection means, and it is
  exactly the sort of thing a later tidy-up "improves" -- so a test asserts `stdout` and
  `stderr` are absent from the `Popen` kwargs.
- **The supervisor announces each death**, naming the worker and how many are left, and
  **replaces none of them**. With a pool this is the case that would otherwise be invisible: a
  partial death leaves a terminal that looks entirely normal and a queue that drains slower.
  The worker ids are ours (`mutint-<supervisor pid>-<n>`) rather than `db_worker`'s 32 random
  characters, which only matters because the output is inherited -- N workers logging into one
  terminal is unreadable otherwise. They reach `DBTaskResult.worker_ids` and so `/jobs/` too.
- **A watcher thread says so** when the *last* worker has gone -- that is when the supervisor
  itself exits -- gated on a `threading.Event` the shutdown hook sets first, or every Ctrl-C
  would print it.
- **`/jobs/` says so too**, and this is the only honest form the question can take: the queue
  keeps no worker registry and no heartbeat, only `worker_ids` written onto rows already
  claimed. So `queue.oldest_ready()` reports when the row a worker *would claim next* started
  waiting, and past `STALLED_SECONDS` (60, not 5 -- a page loaded a second after an import
  would otherwise accuse a worker about to claim the row) the page states the observation and
  **hedges the conclusion**, because workers halfway through twelve-hour breseq runs look
  identical from here. A pool makes the hedge more necessary, not less: "every worker is busy"
  and "no worker is running" are still indistinguishable, and now the first is likelier.

Two designs were rejected and are worth not re-proposing. **A worker pid file** knows only
about workers `start` itself launched, while the likeliest real failure is a `db_worker`
started outside `./mutint` -- a file saying "no worker" while one runs elsewhere is a lie in
the direction that makes people start a second one and stop trusting the indicator. **A queue
line in `./mutint db status`** would destroy that command's stated virtue of answering on a
tree where nothing is provisioned, since `db` is entry-script-dispatched and pre-venv.

**A pool is not process supervision, and this must not grow into it.** `MUTINT_WORKERS`
chooses how many workers run; nothing restarts one that dies, nothing tracks their health, and
there is no supervision tree. The reason the count is here at all is that `./mutint start` is
what an *install* runs -- `install.sh` ends in `exec ./mutint start`, and so does `MutInt.app`
-- so on a machine installed by cloning there is nothing else that could own a pool. A
**deployment** still does not use `start`: it runs `db_worker` under systemd, supervisor or a
container restart policy, which already exist and are better at it.

### Pluggable App Slots

Some functionality is designed to be swapped by changing `INSTALLED_APPS`:

**Auth slot** — any app with `auth_app = True` in its `AppConfig` and `app_name = 'accounts'` in
its `urls.py` is auto-discovered by `config/urls.py`. `mutint_accounts` is the only
occupant, and the resolver takes the **first** match, so a second installed one is ambiguous
rather than additive.

**Limiting sign-in attempts is not the slot's job**: the `login_lockout` guard does it from
an authentication backend, whatever occupies the slot (see **Guards**). Anything that
replaces the occupant inherits the routes below rather than restating them.

**The routes and templates are shared, and the slot is not where they live.**
`mutint_common/account_urls.py` holds all four — login, logout, `password/` and
`password/done/` — and an auth app's `urls.py` is three lines that serve that list. The
templates are `mutint_common/templates/accounts/`. Both sit outside the slot so that whatever
occupies it next inherits them, rather than being expected to write them again.

Two hand-written route lists drift into bugs nothing exercises, because nothing installs the
second. `mutint_common/tests/test_accounts.py` asserts the *mechanism* instead: exactly one app
declares the slot, and what it declares is what `/accounts/` actually reverses to.

**Experiment context providers** — registered via `mutint_common.context_registry.register_experiment_context_provider()` in `AppConfig.ready()`. Used by `mutint_bibliome` to inject publication data into experiment views without a hard dependency.

### Settings Structure

- `config/defaults.py` — Delegates to `mutint_common.base_settings.get_base_settings()`; adds `ROOT_URLCONF` and `WSGI_APPLICATION`.
- `config/settings_local.py` — Local dev: `DEBUG = True` on top of the defaults. Committed; what `./mutint` selects.
- `config/settings_private.py` — adds `LoginRequiredMiddleware`, and nothing else.
- `./mutint serve` selects the settings without `DEBUG = True` and turns hosted mode on; see
  **Hosted mode** above.
- Select with `DJANGO_SETTINGS_MODULE`. (A `settings_public` and four production/staging
  variants were here, selected by nothing; they are gone.)

### Data Flow: Importing an experiment

1. `./mutint import <path> --experiment-id <pk>` (or `--project`/`--experiment`/`--owner`)
   calls `mutint_import.experiments.resolve_experiment()` then `import_paths()`
2. Hands each breseq folder to `mutint_import.breseq_folder`, which parses via
   `mutint_import.gd_import` / the `genomediff` package -- the same route a web drop takes,
   through the same `import_registry` handlers
3. Creates `mutint_experiment` and `mutint_sample` model instances
4. Ends in `gd_import.run_post_processing`, which asks the rebuild registry to recompute
   everything derived -- whatever the installed components registered, then the
   dashboard's installation-wide totals. See **Derived data and rebuilds** in the suite
   `CLAUDE.md`; none of it is the Django cache framework, which this repo does not use.

### Infrastructure (production)

- Database: **PostgreSQL**, and only PostgreSQL. Either the cluster the entry script manages
  under `env/`, or one you run yourself by exporting `MUTINT_DB_HOST`. See **The database** in
  the suite `CLAUDE.md`.
- File storage: `MUTINT_STORE_DIR`, keyed by database id (`mutint_common/store.py`)
- Background work: **`./mutint start` runs them; everywhere else they have to be run.**
  `TASKS` names `django_tasks_db.DatabaseBackend`, and `./mutint db_worker` is what executes
  what has been enqueued. The dev server spawns `MUTINT_WORKERS` of them alongside itself (see
  **Running workers with the dev server** above), so a developer's queue drains on its own and
  drains in parallel; a deployment does not use
  `start` and runs its own under whatever supervises its web server. The only thing *this repo* enqueues is coverage
  derivation, whose degraded state is benign: an installation with no worker running imports
  correctly and simply has no coverage tracks until `./mutint coverage` is run. **A plugin's
  task need not be so forgiving** -- `mutint-breseq` enqueues an hours-long breseq run that
  nothing backfills, so with no worker it never happens at all. See **Background work** in the
  suite `CLAUDE.md`.

There is **no broker and no scheduler**; `./mutint nightly` runs `reap_uploads`, `reap_jobs`,
`clearsessions` and the backup, and a server's timer runs it.

**`reap_jobs` clears queue rows nothing will ever finish**, and it exists because nothing else
can. `django_tasks_db` ships `prune_db_task_results`, and it filters
`DBTaskResult.objects.finished()` -- SUCCESSFUL or FAILED -- so **a row no worker ever claimed
is immortal by construction**.

Two shapes qualify, both meaning "a worker was supposed to deal with this and never will":
READY past the window, by `enqueued_at`; and RUNNING past it, by `started_at`, which
`./mutint start`'s shutdown produces when it kills a worker mid-task rather than waiting out a
twelve-hour breseq run. The delete is taken under `select_for_update(skip_locked=True)` and
**that is not optional** -- see **Seeing and stopping background work** in
`mutint-core/CLAUDE.md` for what deleting a claimed row does to the worker.

There is no ASGI server, no Channels, no nginx configuration and no Redis in this repo. The
queue work is half done: the seam and the first task exist, and the enqueue-instead-of-call
for the *rest* of `run_post_experiment_hooks` does not. **The suite `CLAUDE.md` carries the
list of what is still on the request path.**
