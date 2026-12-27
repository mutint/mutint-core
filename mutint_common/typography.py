"""Names the UI sets in italics, and the one function that sets them.

**breseq is written in italics** wherever a page names it, the way its own documentation
and papers write it. Prose in a template says `<i>breseq</i>` itself; this module is for
text that is not written in a template -- a registry's label, a job's title, an error a
task stored -- which reaches the page as data and would otherwise render upright.

`italicize(text)` escapes plain text and then wraps each name, so it is safe on anything a
user or a tool wrote. Text already marked safe is returned untouched: it is markup somebody
composed on purpose, and a name inside one of its attributes (`title="breseq report"`)
must not grow a tag. `{{ value|italicize }}` is the template form, registered as a builtin
so no template has to load it, and `window.mutintItalicize` in
`staticfiles/js/mutint_typography.js` is the browser's, with the same rule.

**An organism's name is italic as far as its species**, and its subspecies too; the strain is
upright. `italicize_organism(name)` is for text that is an organism's name, and
`window.mutintOrganismHtml` is the browser's. Text that may *mention* one, a project's name or
a description, goes through `{{ value|italicize_names }}` instead, which knows only the
organisms this installation has experiments on: see `mutint_import.organism.italicize_names`.

Where markup cannot go -- a `<title>`, a tooltip, an `<option>`, a confirm dialog, a CSV --
the name stays upright, and nothing here tries.
"""

import re

from django.utils.html import escape
from django.utils.safestring import SafeData, mark_safe

ITALIC_NAMES = ("breseq",)

# A word, not a fragment of an identifier or a path: not `breseq_table`, `breseq-report`,
# `/mutations/breseq` or `breseq.css` -- but a sentence may end on it.
NAME_PATTERN = re.compile(r"(?<![\w/.\-])(%s)(?![\w\-/]|\.\w)" % "|".join(ITALIC_NAMES))


def italicize(text):
    """`text`, escaped, with each name in `ITALIC_NAMES` wrapped in `<i>`; a SafeString as is."""
    if text is None:
        return ""
    if isinstance(text, SafeData):
        return text
    return mark_safe(NAME_PATTERN.sub(r"<i>\1</i>", escape(text)))


#: The italic parts of an organism's name: "Escherichia coli" of "Escherichia coli B str. REL606",
#: "Synechocystis" of "Synechocystis sp. PCC 6803". The same pattern is in mutint_typography.js.
ORGANISM_PATTERN = re.compile(r"^([A-Z][a-z]+ [a-z][a-z-]{2,}|[A-Z][a-z]+(?= sp\.))(?![\w.])"
                              r"(?:( (?:subsp|var|pv)\. )([a-z-]+))?")
#: A virus's name is not a binomial.
NOT_A_BINOMIAL = re.compile(r"phage|virus", re.I)


def italicize_organism(name):
    """An organism's name, escaped, with its genus, species and subspecies in `<i>`."""
    name = str(name or "")
    match = None if NOT_A_BINOMIAL.search(name) else ORGANISM_PATTERN.match(name)
    if not match:
        return mark_safe(escape(name))
    species, between, subspecies = match.groups()
    marked = "<i>%s</i>" % species
    if subspecies:
        marked += "%s<i>%s</i>" % (between, subspecies)
    return mark_safe(marked + escape(name[match.end():]))
