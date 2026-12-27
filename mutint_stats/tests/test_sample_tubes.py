"""The Tubes view's geometry: circles that overlap by the mutations their samples share."""

import math

from django.test import SimpleTestCase

from mutint_stats.sample_tubes import (
    DARKEST, LEAST_RADIUS, LIGHTEST, arrange, distance_for, largest_scale, lay_out, overlap_area, shade,
    side_for, tube,
)

SIDE = 150


def drawn(mutations, scale=None):
    return tube(mutations, lay_out(mutations), SIDE, scale)


def drawn_overlap(one, two):
    return overlap_area(one[2], two[2], math.dist(one[:2], two[:2]))


class OverlapTestCase(SimpleTestCase):

    def test_the_distance_for_an_overlap_gives_that_overlap(self):
        for a, b, shared in ((5, 5, 20), (9, 3, 10), (9, 3, 27), (2, 2, .5)):
            self.assertAlmostEqual(shared, overlap_area(a, b, distance_for(a, b, shared)), places=2)

    def test_nothing_shared_touches_and_everything_shared_is_inside(self):
        self.assertEqual(12, distance_for(9, 3, 0))
        self.assertEqual(6, distance_for(9, 3, math.pi * 9))
        self.assertEqual(0, overlap_area(9, 3, 12))
        self.assertAlmostEqual(math.pi * 9, overlap_area(9, 3, 1))


class ArrangeTestCase(SimpleTestCase):

    def test_area_is_the_mutations_and_overlap_the_shared_ones(self):
        one, two = arrange([set(range(100)), set(range(60, 200))])
        self.assertAlmostEqual(100, math.pi * one[2] ** 2)
        self.assertAlmostEqual(140, math.pi * two[2] ** 2)
        self.assertAlmostEqual(40, drawn_overlap(one, two), delta=1)

    def test_a_lineage_nests_and_a_stranger_stays_apart(self):
        early, late, other = arrange([set(range(20)), set(range(90)), set(range(500, 550))])
        self.assertAlmostEqual(20, drawn_overlap(early, late), delta=1)
        self.assertAlmostEqual(0, drawn_overlap(early, other), delta=1)
        self.assertAlmostEqual(0, drawn_overlap(late, other), delta=2)

    def test_two_branches_off_one_trunk(self):
        trunk = set(range(30))
        circles = arrange([trunk, trunk | set(range(100, 150)), trunk | set(range(200, 250))])
        # More than 30, since a round trunk does not fill the lens its branches share.
        self.assertAlmostEqual(30, drawn_overlap(circles[1], circles[2]), delta=8)
        self.assertGreater(drawn_overlap(circles[0], circles[1]), 25)
        self.assertGreater(drawn_overlap(circles[0], circles[2]), 25)


class TubeTestCase(SimpleTestCase):

    #: A lineage with a branch, a repeat, a stranger, a mutator and a sample with nothing.
    MIXED = [set(range(3)), set(), set(range(12)), set(range(12)), set(range(8)) | {90, 91},
             set(range(200, 206)), set(range(4000))]

    def test_every_circle_is_within_the_square(self):
        for mutations in (self.MIXED, [set()], [{1}], [{1}] * 30, [set(range(n)) for n in range(1, 60)]):
            for scale in (None, .01, 1, 100):
                circles = drawn(mutations, scale)
                self.assertEqual(len(mutations), len(circles))
                for x, y, radius in circles:
                    self.assertGreater(radius, 0)
                    for value in (x, y):
                        self.assertGreaterEqual(value - radius, 0)
                        self.assertLessEqual(value + radius, SIDE)

    def test_at_one_scale_area_compares_between_populations_and_without_one_each_fills(self):
        small, large = [set(range(100))], [set(range(400))]
        scale = min(largest_scale(m, lay_out(m), SIDE) for m in (small, large))
        self.assertAlmostEqual(2, drawn(large, scale)[0][2] / drawn(small, scale)[0][2], places=2)
        self.assertEqual(drawn(large), drawn(small))
        self.assertEqual(drawn(large), drawn(large, scale))

    def test_the_same_mutations_draw_the_same_picture(self):
        self.assertEqual(drawn(self.MIXED), drawn([set(ids) for ids in self.MIXED]))

    def test_samples_alike_are_not_drawn_as_one(self):
        circles = drawn([set(range(10))] * 4)
        self.assertEqual(4, len(set(circles)))
        for i, one in enumerate(circles):
            for two in circles[:i]:
                self.assertGreater(math.dist(one[:2], two[:2]), 2)

    def test_a_sample_with_no_mutations_is_a_dot_along_the_bottom(self):
        circles = drawn([set(), {1, 2}, set()])
        self.assertEqual([LEAST_RADIUS] * 2, [circles[0][2], circles[2][2]])
        self.assertEqual(circles[0][1], circles[2][1])
        self.assertLess(circles[1][1] + circles[1][2], circles[0][1])
        self.assertNotEqual(circles[0][0], circles[2][0])


class LookTestCase(SimpleTestCase):

    def test_squares_shrink_as_populations_multiply_within_limits(self):
        self.assertEqual([240, 150, 75, 75], [side_for(n) for n in (1, 12, 113, 1000)])
        self.assertEqual(240, side_for(0))

    def test_shades_run_light_to_dark(self):
        shades = [shade(i, 4) for i in range(4)]
        self.assertEqual([LIGHTEST, DARKEST], [shades[0], shades[-1]])
        self.assertEqual(sorted(shades, reverse=True), shades)
        self.assertEqual(LIGHTEST, shade(0, 1))
