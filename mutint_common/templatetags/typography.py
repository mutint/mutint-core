"""`{{ value|italicize }}`: see `mutint_common.typography`. A template builtin, so no template
loads it."""

from django import template

from mutint_common.typography import italicize as _italicize

register = template.Library()


@register.filter
def italicize(value):
    return _italicize(value)
