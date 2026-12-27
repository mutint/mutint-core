"""Pictures of organisms, each with its credit. See `mutint_common.organism_image_registry`."""

from django import template

from mutint_common import organism_image_registry

register = template.Library()


@register.inclusion_tag("organism_picture.html")
def organism_picture(organism, lineage=()):
    """The picture that goes with an organism; nothing at all when there is none."""
    return {"picture": organism_image_registry.image_for(organism, lineage)}


@register.simple_tag
def organism_pictures():
    """Every picture there is, for a page that shows a collection."""
    return organism_image_registry.images()
