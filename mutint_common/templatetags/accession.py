"""`{% accession obj.accession %}`: a permanent number as small muted text by a name.

Nothing at all when there is none, or when the site shows none (`MUTINT_ACCESSIONS`). A template
builtin, so no template loads it. `{% accessions_shown as numbered %}` says whether a table draws
its Accession column."""

from django import template
from django.utils.html import format_html

register = template.Library()


@register.simple_tag
def accessions_shown():
    from mutint_experiment import accessions

    return accessions.enabled()


@register.simple_tag
def accession(value):
    from mutint_experiment import accessions

    if not value or not accessions.enabled():
        return ""
    return format_html(' <span class="mutint-accession">{}</span>', value)
