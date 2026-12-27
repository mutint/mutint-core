"""Pictures of organisms: the first source with one is used, and a broken one costs only itself."""

from types import SimpleNamespace
from unittest import mock

from django.template import Context, Template
from django.test import SimpleTestCase

from mutint_common import organism_image_registry as registry


class OrganismImageRegistryTestCase(SimpleTestCase):

    def setUp(self):
        patched = mock.patch.object(registry, "_sources", [])
        patched.start()
        self.addCleanup(patched.stop)

    def register(self, name, picture):
        registry.register_organism_images(
            SimpleNamespace(name=name), image_for=lambda organism, lineage: picture,
            images=lambda: [picture] if picture else [])

    def test_the_first_source_with_a_picture_is_used(self):
        self.register("a", None)
        self.register("b", {"taxon": "B"})
        self.register("c", {"taxon": "C"})
        self.assertEqual("B", registry.image_for("Escherichia coli")["taxon"])
        self.assertEqual(["B", "C"], [picture["taxon"] for picture in registry.images()])
        self.assertIsNone(registry.image_for(""))

    def test_a_source_that_raises_is_passed_over(self):
        registry.register_organism_images(SimpleNamespace(name="a"), image_for=lambda *_: 1 / 0,
                                          images=lambda: 1 / 0)
        self.register("b", {"taxon": "B"})
        with self.assertLogs(registry.logger, "ERROR"):
            self.assertEqual("B", registry.image_for("Escherichia coli")["taxon"])
            self.assertEqual(1, len(registry.images()))

    def test_with_no_source_nothing_is_drawn(self):
        drawn = Template("{% load organism_images %}{% organism_picture 'Escherichia coli' %}")
        self.assertEqual("", drawn.render(Context()).strip())
