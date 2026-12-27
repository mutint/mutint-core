"""`{{ value|italicize }}`, `|italicize_organism` and `|italicize_names`: see `mutint_common.typography`. A template builtin, so no template
loads it."""

from django import template

from mutint_common.typography import italicize as _italicize
from mutint_common.typography import italicize_organism as _italicize_organism

register = template.Library()


@register.filter
def italicize(value):
    return _italicize(value)


@register.filter
def italicize_organism(value):
    return _italicize_organism(value)


@register.filter
def italicize_names(value):
    from mutint_import.organism import italicize_names as _italicize_names
    return _italicize_names(value)
