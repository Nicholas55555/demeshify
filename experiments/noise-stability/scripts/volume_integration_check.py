"""How far OpenCascade's default volume integration is off on faces like the engine's, before and after a STEP trip.

    python -I volume_integration_check.py ENGINE_ROOT

Synthetic solids with known volume: a cylinder cut by slanted planes (ellipse edges, as where a flat face cuts a
cylinder at a slant), shifted along the plane so its outline differs by nanometres between variants. For each: the
volume by BRepGProp.VolumeProperties_s as volume_exact._volume calls it (no accuracy asked), and with the Eps overload
(adaptive, 1e-9 relative), on the solid and on the solid written to STEP and read back as rebuild._read_step does.
"""
import io
import math
import sys

sys.path.insert(0, sys.argv[1])

from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut  # noqa: E402
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace  # noqa: E402
from OCP.BRepGProp import BRepGProp  # noqa: E402
from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakeHalfSpace  # noqa: E402
from OCP.GProp import GProp_GProps  # noqa: E402
from OCP.gp import gp_Ax2, gp_Dir, gp_Pln, gp_Pnt  # noqa: E402

from flatface.rebuild import _read_step, _unchecked_step_bytes  # noqa: E402
from flatface.volume_exact import _volume  # noqa: E402


def precise(shape):
    properties = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, properties, 1e-9, False, False)
    return properties.Mass()


def slanted_cylinder(radius, height, tilt_deg, centre, shift):
    axis = gp_Ax2(gp_Pnt(*centre), gp_Dir(0, 0, 1))
    body = BRepPrimAPI_MakeCylinder(axis, radius, height).Shape()
    for z, sign in ((0.7 * height + shift, 1.0), (0.3 * height - shift, -1.0)):
        normal = gp_Dir(math.sin(math.radians(tilt_deg)), 0.3 * math.sin(math.radians(tilt_deg)),
                        sign * math.cos(math.radians(tilt_deg)))
        plane = gp_Pln(gp_Pnt(centre[0], centre[1], centre[2] + z), normal)
        face = BRepBuilderAPI_MakeFace(plane, -1e3, 1e3, -1e3, 1e3).Face()
        outside = gp_Pnt(centre[0], centre[1], centre[2] + z + sign * 10 * height)
        cutter = BRepPrimAPI_MakeHalfSpace(face, outside).Solid()
        body = BRepAlgoAPI_Cut(body, cutter).Shape()
    exact = math.pi * radius ** 2 * (0.4 * height + 2 * shift)
    return body, exact


def main():
    for tilt in (20.0, 35.0, 50.0):
        for shift in (0.0, 3e-6, 7e-6):
            body, exact = slanted_cylinder(5.0, 40.0, tilt, (103.0, 57.0, 9.0), shift)
            reopened = _read_step(_unchecked_step_bytes(body, 'probe'))
            default_before, default_after = _volume(body), _volume(reopened)
            precise_before, precise_after = precise(body), precise(reopened)
            print(f'tilt {tilt:4.1f} shift {shift:.0e}: exact {exact:.6f}  default {default_before - exact:+.2e} '
                  f'-> reopened {default_after - exact:+.2e} (change {default_after - default_before:+.2e})  '
                  f'Eps {precise_before - exact:+.2e} -> {precise_after - exact:+.2e} '
                  f'(change {precise_after - precise_before:+.2e}); check margin 1e-6 V = {1e-6 * exact:.1e}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
