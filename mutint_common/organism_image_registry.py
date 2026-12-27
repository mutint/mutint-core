"""Registry of pictures of organisms.

An app calls `register_organism_images()` from its `AppConfig.ready()` with two callables: the
picture that goes with an organism, and every picture it has. Core decides where they are drawn
-- the Organism box on an experiment's Overview is one place -- so a new place needs nothing
from the plugin, and with no plugin installed each place simply has no picture.

A picture is a dict:

    taxon        what it is a picture of, "Escherichia coli"
    path         its static path, for `{% static %}`
    creator, license, license_url, page, source
                 who made it, on what terms, and where it came from: `page` is the picture's
                 own page at `source`, "PhyloPic"
    standing_in  from `image_for` only: "" when it is of the species asked about, else what it
                 is instead, "from the same genus". The page says so.

**A template draws one with its credit, never alone**: `{% organism_picture organism lineage %}`
for an organism, or `{% include "organism_picture.html" with picture=picture %}` for one of
`{% organism_pictures as pictures %}`. Most licenses require the credit. The tags are in
`{% load organism_images %}` and the styles in css/overview.css.

The first app with a picture is used, in INSTALLED_APPS order. One that raises is logged and
passed over: a picture is decoration, and the page is not.
"""

import logging

logger = logging.getLogger(__name__)

#: [{'app', 'image_for', 'images'}], in registration order.
_sources = []


def register_organism_images(app_config, image_for, images):
    """Register a source of pictures.

    app_config  the AppConfig itself, `self` at the call site. Registering again replaces.
    image_for   callable(organism, lineage) -> a picture or None. `organism` and `lineage` are
                `Experiment`'s columns; see mutint_import/organism.py. Called while a page
                renders, so it must not go to the network.
    images      callable() -> every picture, as a list.
    """
    unregister_organism_images(app_config.name)
    _sources.append({'app': app_config.name, 'image_for': image_for, 'images': images})


def unregister_organism_images(app_name):
    """Remove an app's pictures. For tests; nothing in the product unregisters."""
    _sources[:] = [source for source in _sources if source['app'] != app_name]


def image_for(organism, lineage=()):
    """The picture that goes with an organism, or None."""
    if not organism:
        return None
    for source in _sources:
        try:
            picture = source['image_for'](organism, lineage or [])
        except Exception:
            logger.exception("%s could not picture %s", source['app'], organism)
            continue
        if picture:
            return picture
    return None


def images():
    """Every picture from every source."""
    found = []
    for source in _sources:
        try:
            found.extend(source['images']())
        except Exception:
            logger.exception("%s could not list its pictures", source['app'])
    return found
