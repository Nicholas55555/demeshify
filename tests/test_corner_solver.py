"""Regressions for the corner solver and the rolling-ball fillets of the STL-surface route (v0.5.13 work):
where two corner loci meet, the pipe between two cylinders and its exact surface, and the bookkeeping that lets a
patch draw corners on straight edges for small flat faces and take them back, and two-circle bands as cones."""

import math
import types
import unittest

import numpy as np
import trimesh

from flatface.rebuild_patches import MIN_MEET, _meet, _on_locus, _State, _through_plane
from flatface.rebuild_pipes import EXACT_PIPE_MM, Pipe, pipe_surface, touching


def unit(*values):
    vector = np.asarray(values, dtype=float)
    return vector / np.linalg.norm(vector)


class CornerLociTest(unittest.TestCase):
    def test_lines_meet_where_they_cross(self):
        spot = np.array([1.0, 2.0, 3.0])
        one = ('line', spot - 4 * unit(1, 0, 0), unit(1, 0, 0))
        two = ('line', spot + 2 * unit(1, 1, 0), unit(1, 1, 0))
        met = _meet(one, two, spot + 0.01)
        self.assertIsNotNone(met)
        self.assertLess(float(np.linalg.norm(met - spot)), 1e-12)

    def test_lines_at_a_shallow_angle_do_not_meet(self):
        lean = 0.5 * MIN_MEET                              # sine of the angle between them
        one = ('line', np.zeros(3), unit(1, 0, 0))
        two = ('line', np.zeros(3), unit(1, lean, 0))
        self.assertIsNone(_meet(one, two, np.zeros(3)))

    def test_skew_lines_do_not_meet(self):
        one = ('line', np.zeros(3), unit(1, 0, 0))
        two = ('line', np.array([0.0, 0.0, 1e-6]), unit(0, 1, 0))
        self.assertIsNone(_meet(one, two, np.zeros(3)))

    def test_line_meets_a_circle_where_it_goes_through_its_plane(self):
        circle = ('circle', np.zeros(3), unit(0, 0, 1), 2.0)
        spot = np.array([2.0 * math.cos(0.3), 2.0 * math.sin(0.3), 0.0])
        line = ('line', spot + unit(0.2, 0, 1), unit(0.2, 0, 1))
        met = _meet(circle, line, spot)
        self.assertIsNotNone(met)
        self.assertLess(float(np.linalg.norm(met - spot)), 1e-12)
        self.assertTrue(_on_locus(circle, met) and _on_locus(line, met))

    def test_crossing_circles_meet_and_touching_ones_do_not(self):
        first = ('circle', np.zeros(3), unit(0, 0, 1), 2.0)
        second = ('circle', np.array([3.0, 0.0, 0.0]), unit(0, 0, 1), 2.0)
        near = np.array([1.5, 1.0, 0.0])
        met = _meet(first, second, near)
        self.assertIsNotNone(met)
        self.assertLess(float(np.linalg.norm(met - np.array([1.5, math.sqrt(4 - 2.25), 0.0]))), 1e-12)
        # a fillet tangent to the surface it rounds: its circle touches the other's, and the place is ill-defined
        touching_circle = ('circle', np.array([4.0, 0.0, 0.0]), unit(0, 0, 1), 2.0)
        self.assertIsNone(_meet(first, touching_circle, np.array([2.0, 0.0, 0.0])))

    def test_circles_in_crossing_planes_meet(self):
        first = ('circle', np.zeros(3), unit(0, 0, 1), 1.0)
        second = ('circle', np.array([1.0, 0.0, 1.0]), unit(0, 1, 0), 1.0)      # through (1, 0, 0), square to the first
        met = _meet(first, second, np.array([0.9, 0.0, 0.0]))
        self.assertIsNotNone(met)
        self.assertLess(float(np.linalg.norm(met - np.array([1.0, 0.0, 0.0]))), 1e-12)
        self.assertTrue(_on_locus(first, met) and _on_locus(second, met))

    def test_a_circle_goes_through_a_plane(self):
        circle = ('circle', np.zeros(3), unit(0, 0, 1), 3.0)
        spot = _through_plane(circle, unit(1, 0, 0), np.array([1.0, 0.0, 0.0]), np.array([1.0, 3.0, 0.0]))
        self.assertIsNotNone(spot)
        self.assertLess(float(np.linalg.norm(spot - np.array([1.0, math.sqrt(8.0), 0.0]))), 1e-12)
        self.assertIsNone(_through_plane(circle, unit(0, 0, 1), np.zeros(3), np.zeros(3)))   # its own plane


class PipeTest(unittest.TestCase):
    """A ball of radius 0.5 rolling between a horizontal cylinder (axis x, radius 5) and a vertical one (axis z at
    x 20, radius 2), outside both: its centre runs where the two cylinders offset by 0.5 cross."""

    def setUp(self):
        self.pipe = Pipe((unit(1, 0, 0), np.zeros(3), 5.0), (unit(0, 0, 1), np.array([20.0, 0.0, 0.0]), 2.0), (1, 1), 0.5)

    def test_spine_and_contacts(self):
        centre = self.pipe.spine_point(np.array([17.6, 0.1, 5.4]))
        self.assertIsNotNone(centre)
        self.assertAlmostEqual(math.hypot(centre[1], centre[2]), 5.5, places=12)
        self.assertAlmostEqual(math.hypot(centre[0] - 20.0, centre[1]), 2.5, places=12)
        for which, (axis, point, size) in enumerate(self.pipe.supports):
            spot = self.pipe.contact(centre, which)
            self.assertAlmostEqual(float(np.linalg.norm(spot - centre)), 0.5, places=12)
            offset = spot - point
            self.assertAlmostEqual(float(np.linalg.norm(offset - (offset @ axis) * axis)), size, places=12)
        self.assertLess(abs(float(self.pipe.distance(self.pipe.contact(centre, 0))[0])), 1e-9)

    def test_a_straight_fillet_continuing_the_pipe_touches_its_spine(self):
        # along the horizontal cylinder the spine runs along x where it passes x 20, at y 2.5
        height = math.sqrt(5.5 ** 2 - 2.5 ** 2)
        centre = touching(self.pipe, unit(1, 0, 0), np.array([0.0, 2.5, height]))
        self.assertIsNotNone(centre)
        self.assertLess(float(np.linalg.norm(centre - np.array([20.0, 2.5, height]))), 1e-9)
        self.assertGreater(abs(float(self.pipe.tangent(centre) @ unit(1, 0, 0))), 1 - 1e-9)
        # a fillet beside the pipe, not on it, does not
        self.assertIsNone(touching(self.pipe, unit(1, 0, 0), np.array([0.0, 2.5, height + 0.01])))

    def test_its_surface_is_exact(self):
        guesses = [np.array([17.6, 0.1, 5.4]), np.array([18.6, 1.6, 5.2]), np.array([19.9, 2.4, 4.9])]
        centres = [self.pipe.spine_point(guess) for guess in guesses]
        outline = [self.pipe.contact(centre, which) for centre in centres for which in (0, 1)]
        geometry = pipe_surface(self.pipe, outline)
        self.assertIsNotNone(geometry)
        self.assertLessEqual(geometry.error, EXACT_PIPE_MM)
        surface = geometry.surface
        low, high, _, _ = surface.Bounds()
        for u in np.linspace(low, high, 7):
            for w in (0.0, 0.25, 0.5, 0.75, 1.0):
                spot = np.array(surface.Value(float(u), float(w)).Coord())
                self.assertLess(abs(float(self.pipe.distance(spot)[0])), 1e-7)
            for which, w in ((0, 0.0), (1, 1.0)):    # its edges across are the curves of contact
                axis, point, size = self.pipe.supports[which]
                offset = np.array(surface.Value(float(u), w).Coord()) - point
                self.assertLess(abs(float(np.linalg.norm(offset - (offset @ axis) * axis)) - size), 1e-7)


class SparingTest(unittest.TestCase):
    """A patch may draw a corner on straight edges so that a small flat face beside it keeps its triangles; before it
    is eased any further, or where the self-check finds the surface meeting itself, it gives those corners back."""

    def setUp(self):
        self.mesh = trimesh.creation.box()
        self.state = _State(self.mesh, [])
        self.surface = types.SimpleNamespace(axis=unit(0, 0, 1), point=np.zeros(3), radius=1.0)
        self.state.candidates = [('cylinder', self.surface, np.array([0, 1]))]
        self.state.whole = True
        self.state.recognised = {id(self.surface)}

    def test_corners_are_given_back_before_the_patch_is_eased(self):
        state = self.state
        self.assertTrue(state.may_spare(0, 3))
        state.give_up(0, 'a small flat face beside it would lose its triangles at a corner', at=[3], spare=True)
        self.assertEqual(dict(state.meshed[0]), {3: 1})
        self.assertIn(0, state.fresh)
        state.fresh.clear()
        state.give_up(0, 'one of its corners is held somewhere else by another surface', at=[7])
        self.assertEqual(dict(state.meshed[0]), {3: 1, 7: 1})   # another corner on straight edges keeps the first
        state.fresh.clear()
        state.give_up(0, 'the kernel did not accept its face')
        self.assertEqual(dict(state.meshed[0]), {7: 1})
        self.assertIn(0, state.unspared)
        self.assertNotIn(0, state.loose)
        state.fresh.clear()
        self.assertFalse(state.may_spare(0, 3))
        state.give_up(0, 'the kernel did not accept its face')
        self.assertIn(0, state.loose)                      # now eased as it was before

    def test_a_clash_gives_spared_corners_back_first(self):
        state = self.state
        state.give_up(0, 'a small flat face beside it would lose its triangles at a corner', at=[0], spare=True)
        state.fresh.clear()
        owner = np.zeros(len(self.mesh.faces), dtype=int)          # every triangle in the patch
        bands = [types.SimpleNamespace(number=0)]
        self.assertTrue(state.release([], bands, owner, [0], 'the surface met itself beside it'))
        self.assertIn(0, state.unspared)
        self.assertFalse(state.frozen[0])                  # nothing else given up in that round
        self.assertNotIn(0, state.exact)
        state.fresh.clear()
        self.assertFalse(state.release([], bands, owner, [0], 'the surface met itself beside it'))
        self.assertTrue(state.frozen[0])
        self.assertIn(0, state.exact)

    def test_no_more_corners_than_allowed(self):
        from flatface.rebuild_patches import MAX_MESHED

        state = self.state
        for vertex in range(MAX_MESHED):
            state.meshed[0][100 + vertex] = 1
        self.assertFalse(state.may_spare(0, 3))
        self.assertTrue(state.may_spare(0, 100))


class BandTest(unittest.TestCase):
    """A narrow band whose vertices lie on only two circles about an axis is the cone through them, not a torus."""

    @staticmethod
    def band(rings):
        angles = np.radians(np.linspace(0.0, 60.0, 7))
        vertices = np.array([[radius * math.cos(a), radius * math.sin(a), height] for height, radius in rings
                             for a in angles])
        faces = []
        for ring in range(len(rings) - 1):
            for step in range(len(angles) - 1):
                a, b = ring * len(angles) + step, ring * len(angles) + step + 1
                c, d = a + len(angles), b + len(angles)
                faces += [[a, b, d], [a, d, c]]
        return types.SimpleNamespace(vertices=vertices, faces=np.array(faces)), np.arange(len(faces))

    def setUp(self):
        from flatface.rebuild_recognise import Revolved

        # the torus blend search named on arm's chamfer corner: through radius 5.0 at z 0 and 5.5 at z 0.5
        self.torus = Revolved('torus', unit(0, 0, 1), np.array([0.0, 0.0, -3.37918]), [8.87918, 5.14458])

    def test_a_two_circle_band_is_the_cone_through_them(self):
        from flatface.rebuild_blends import _bands_as_cones

        namer, ids = self.band([(0.0, 5.0), (0.5, 5.5)])
        self.assertLess(float(np.abs(self.torus.distance(namer.vertices)).max()), 1e-4)
        [(kind, cone, chosen)] = _bands_as_cones(namer, [('torus', self.torus, ids)])
        self.assertEqual(kind, 'cone')
        self.assertAlmostEqual(math.degrees(cone.numbers[0]), 45.0, places=6)
        self.assertLess(float(np.linalg.norm(cone.point - np.array([0.0, 0.0, -5.0]))), 1e-6)   # its apex
        self.assertLess(float(np.abs(cone.distance(namer.vertices)).max()), 1e-9)
        self.assertTrue(np.array_equal(chosen, ids))

    def test_a_band_with_a_ring_between_stays_a_torus(self):
        from flatface.rebuild_blends import _bands_as_cones

        middle = 8.87918 - math.sqrt(5.14458 ** 2 - (3.37918 + 0.25) ** 2)        # the torus's radius at z 0.25
        namer, ids = self.band([(0.0, 5.0), (0.25, middle), (0.5, 5.5)])
        [(kind, surface, _)] = _bands_as_cones(namer, [('torus', self.torus, ids)])
        self.assertEqual(kind, 'torus')


if __name__ == '__main__':
    unittest.main()
