"""How a CON or INT names its donor, and what tells two of them apart."""

from django.test import SimpleTestCase

from mutint_import.annotate.donor import DonorRegion, donor_description, donor_region


class DonorRegionTestCase(SimpleTestCase):

    def test_direction_and_wrapping(self):
        """breseq's `get_donor_region`, case for case."""
        for region, strand, expected in (
                ("p:5-9", None, DonorRegion("p", 5, 9, 1, False)),
                ("p:9-5", None, DonorRegion("p", 5, 9, -1, False)),
                ("p:5-5", None, DonorRegion("p", 5, 5, 1, False)),
                ("p:5-9", -1, DonorRegion("p", 5, 9, -1, False)),
                ("p:9-5", 1, DonorRegion("p", 9, 5, 1, True)),
                ("p:9-5", "-1", DonorRegion("p", 9, 5, -1, True)),
                ("nonsense", 1, None)):
            with self.subTest(region=region, strand=strand):
                self.assertEqual(expected, donor_region(region, strand))


class DonorDescriptionTestCase(SimpleTestCase):

    def describe(self, region="p:5-9", **keys):
        return donor_description(dict(keys, region=region))

    def test_an_entry_with_no_keys_is_its_region(self):
        """What every row stored before the keys existed holds, so a re-import finds it."""
        for region in ("p:5-9", "p:9-5", "nonsense"):
            self.assertEqual(region, self.describe(region))

    def test_one_donor_written_two_ways_is_one_string(self):
        self.assertEqual(self.describe("p:9-5"), self.describe("p:5-9", strand=-1))
        self.assertEqual(self.describe("p:5-9"), self.describe("p:5-9", strand=1))
        self.assertEqual(self.describe(), self.describe(delete=0))

    def test_every_key_that_changes_the_genome_tells_two_apart(self):
        described = [self.describe("p:9-5"), self.describe("p:9-5", strand=1),
                     self.describe("p:9-5", strand=-1), self.describe("p:5-5"),
                     self.describe("p:5-5", strand=-1), self.describe(),
                     self.describe(delete=1), self.describe(mediated="IS1", mediated_strand=1),
                     self.describe(mediated="IS1", mediated_strand=-1)]
        self.assertEqual(len(described), len(set(described)))

    def test_an_unreadable_strand_does_not_raise(self):
        """The importer meets whatever a file holds."""
        self.assertEqual("p:5-9", self.describe(strand="x"))
