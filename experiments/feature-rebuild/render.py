"""Picture of a STEP file, faces coloured by surface kind (plane grey, cylinder blue, cone green, torus orange,
sphere purple, B-spline red), edges black.

usage: python -I render.py <step> <out.png> <view dx,dy,dz> [<up ux,uy,uz>] [<zoom>] [<focus x,y,z>]
"""
import sys

import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Surface, BRepAdaptor_Curve
from OCP.TopAbs import TopAbs_FACE, TopAbs_EDGE

sys.path.insert(0, __file__.replace('\\', '/').rsplit('/', 1)[0])
import frlib as fl  # noqa: E402

COLOURS = {'plane': (0.78, 0.78, 0.78), 'cylinder': (0.45, 0.6, 0.9), 'cone': (0.4, 0.8, 0.45),
           'torus': (0.95, 0.6, 0.25), 'sphere': (0.7, 0.45, 0.85), 'bspline': (0.9, 0.3, 0.3),
           'revolution': (0.95, 0.85, 0.3)}


def main():
    step, png = sys.argv[1], sys.argv[2]
    view = np.array([float(v) for v in sys.argv[3].split(',')])
    up = np.array([float(v) for v in sys.argv[4].split(',')]) if len(sys.argv) > 4 else np.array([0, 0, 1.0])
    zoom = float(sys.argv[5]) if len(sys.argv) > 5 else 1.0
    focus = np.array([float(v) for v in sys.argv[6].split(',')]) if len(sys.argv) > 6 else None
    import vtk
    shape = fl.read_step(step)
    p, t, owner = fl.tessellate(shape, 0.01, 0.2)
    faces = fl.items(shape, TopAbs_FACE)
    kinds = [fl.KINDS.get(BRepAdaptor_Surface(f).GetType(), 'other') for f in faces]
    pts = vtk.vtkPoints()
    for q in p:
        pts.InsertNextPoint(*q)
    polys = vtk.vtkCellArray()
    colours = vtk.vtkUnsignedCharArray()
    colours.SetNumberOfComponents(3)
    for tri, k in zip(t, owner):
        polys.InsertNextCell(3)
        for v in tri:
            polys.InsertCellPoint(int(v))
        c = COLOURS.get(kinds[k], (0.5, 0.5, 0.5))
        colours.InsertNextTuple3(*(int(255 * x) for x in c))
    poly = vtk.vtkPolyData()
    poly.SetPoints(pts)
    poly.SetPolys(polys)
    poly.GetCellData().SetScalars(colours)
    mapper = vtk.vtkPolyDataMapper()
    mapper.SetInputData(poly)
    actor = vtk.vtkActor()
    actor.SetMapper(mapper)
    # edges
    epts = vtk.vtkPoints()
    lines = vtk.vtkCellArray()
    for e in fl.items(shape, TopAbs_EDGE):
        c = BRepAdaptor_Curve(e)
        a, b = c.FirstParameter(), c.LastParameter()
        n = 24
        ids = []
        for s in np.linspace(a, b, n):
            q = fl.xyz(c.Value(s))
            ids.append(epts.InsertNextPoint(*q))
        lines.InsertNextCell(len(ids))
        for i in ids:
            lines.InsertCellPoint(i)
    lp = vtk.vtkPolyData()
    lp.SetPoints(epts)
    lp.SetLines(lines)
    lm = vtk.vtkPolyDataMapper()
    lm.SetInputData(lp)
    la = vtk.vtkActor()
    la.SetMapper(lm)
    la.GetProperty().SetColor(0.05, 0.05, 0.05)
    la.GetProperty().SetLineWidth(1.2)
    ren = vtk.vtkRenderer()
    ren.AddActor(actor)
    ren.AddActor(la)
    ren.SetBackground(1, 1, 1)
    win = vtk.vtkRenderWindow()
    win.SetOffScreenRendering(1)
    win.AddRenderer(ren)
    win.SetSize(1400, 900)
    cam = ren.GetActiveCamera()
    centre = p.mean(axis=0) if focus is None else focus
    size = np.linalg.norm(p.max(axis=0) - p.min(axis=0))
    cam.SetFocalPoint(*centre)
    cam.SetPosition(*(centre + view / np.linalg.norm(view) * size * 2.0))
    cam.SetViewUp(*up)
    ren.ResetCameraClippingRange()
    cam.Zoom(zoom)
    ren.ResetCameraClippingRange()
    win.Render()
    w2i = vtk.vtkWindowToImageFilter()
    w2i.SetInput(win)
    w2i.Update()
    writer = vtk.vtkPNGWriter()
    writer.SetFileName(png)
    writer.SetInputConnection(w2i.GetOutputPort())
    writer.Write()
    print('wrote', png)


if __name__ == '__main__':
    main()
