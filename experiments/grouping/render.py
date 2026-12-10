"""Offscreen pictures of a solid with chosen faces coloured.

render(shape, png, groups, view, focus=None, reach=None, kinds=None): groups is a list of face-index lists (each gets
its own colour), view a direction from the focus towards the camera.
"""
import colorsys
import math

from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
from OCP.TopExp import TopExp
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS
from OCP.TopTools import TopTools_IndexedMapOfShape

BASE = {'plane': (215, 215, 215), 'cylinder': (150, 170, 210), 'cone': (150, 200, 160), 'torus': (225, 190, 150),
        'sphere': (195, 165, 215), 'bspline': (240, 150, 200), 'revolution': (200, 200, 120), 'extrusion': (120, 200, 200)}


def colour(i):
    h = (i * 0.61803) % 1.0
    return tuple(int(255 * c) for c in colorsys.hsv_to_rgb(h, 0.8, 0.95))


def render(shape, png, groups, view, focus=None, reach=None, kinds=None, size=(1400, 950), edges=False, deflection=None):
    import vtk
    fmap = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, fmap)
    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box)
    diag = box.CornerMin().Distance(box.CornerMax())
    BRepMesh_IncrementalMesh(shape, deflection or diag * 0.0005, False, 0.1, True)
    colour_of = {}
    for gi, g in enumerate(groups):
        for fi in g:
            colour_of[fi] = colour(gi)
    pts, tris = vtk.vtkPoints(), vtk.vtkCellArray()
    cols = vtk.vtkUnsignedCharArray()
    cols.SetNumberOfComponents(3)
    lines = vtk.vtkCellArray()
    for i in range(1, fmap.Extent() + 1):
        f = TopoDS.Face_s(fmap.FindKey(i))
        loc = TopLoc_Location()
        mesh = BRep_Tool.Triangulation_s(f, loc)
        if mesh is None:
            continue
        c = colour_of.get(i - 1)
        if c is None:
            c = BASE.get(kinds[i - 1], (230, 220, 120)) if kinds else (220, 220, 220)
        tr = loc.Transformation()
        base = pts.GetNumberOfPoints()
        for k in range(1, mesh.NbNodes() + 1):
            p = mesh.Node(k).Transformed(tr)
            pts.InsertNextPoint(p.X(), p.Y(), p.Z())
        rev = f.Orientation() == TopAbs_REVERSED
        for k in range(1, mesh.NbTriangles() + 1):
            a, b, cc = mesh.Triangle(k).Get()
            if rev:
                b, cc = cc, b
            tris.InsertNextCell(3)
            for x in (a, b, cc):
                tris.InsertCellPoint(base + x - 1)
            cols.InsertNextTuple3(*c)
    poly = vtk.vtkPolyData()
    poly.SetPoints(pts)
    poly.SetPolys(tris)
    poly.GetCellData().SetScalars(cols)
    nm = vtk.vtkPolyDataNormals()
    nm.SetInputData(poly)
    nm.SplittingOff()
    nm.ComputeCellNormalsOn()
    mp = vtk.vtkPolyDataMapper()
    mp.SetInputConnection(nm.GetOutputPort())
    act = vtk.vtkActor()
    act.SetMapper(mp)
    act.GetProperty().SetAmbient(0.3)
    act.GetProperty().SetDiffuse(0.7)
    ren = vtk.vtkRenderer()
    ren.SetBackground(1, 1, 1)
    ren.AddActor(act)
    if edges:
        from OCP.TopAbs import TopAbs_EDGE
        from OCP.BRepAdaptor import BRepAdaptor_Curve
        from OCP.GCPnts import GCPnts_UniformDeflection
        emap = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(shape, TopAbs_EDGE, emap)
        epts = vtk.vtkPoints()
        ecells = vtk.vtkCellArray()
        for i in range(1, emap.Extent() + 1):
            e = TopoDS.Edge_s(emap.FindKey(i))
            if BRep_Tool.Degenerated_s(e):
                continue
            c = BRepAdaptor_Curve(e)
            n = 12
            ids = []
            for k in range(n + 1):
                t = c.FirstParameter() + (c.LastParameter() - c.FirstParameter()) * k / n
                p = c.Value(t)
                ids.append(epts.InsertNextPoint(p.X(), p.Y(), p.Z()))
            ecells.InsertNextCell(len(ids))
            for x in ids:
                ecells.InsertCellPoint(x)
        epoly = vtk.vtkPolyData()
        epoly.SetPoints(epts)
        epoly.SetLines(ecells)
        emp = vtk.vtkPolyDataMapper()
        emp.SetInputData(epoly)
        eact = vtk.vtkActor()
        eact.SetMapper(emp)
        eact.GetProperty().SetColor(0.1, 0.1, 0.1)
        eact.GetProperty().SetLineWidth(1.0)
        ren.AddActor(eact)
    win = vtk.vtkRenderWindow()
    win.SetOffScreenRendering(1)
    win.SetSize(*size)
    win.AddRenderer(ren)
    cam = ren.GetActiveCamera()
    if focus is None:
        focus = [(a + b) / 2 for a, b in zip(box.CornerMin().Coord(), box.CornerMax().Coord())]
    if reach is None:
        reach = diag * 1.25
    L = math.sqrt(sum(x * x for x in view))
    cam.SetFocalPoint(*focus)
    cam.SetPosition(*[f + reach * x / L for f, x in zip(focus, view)])
    up = (0, 0, 1) if abs(view[2]) / L < 0.95 else (0, 1, 0)
    cam.SetViewUp(*up)
    cam.SetViewAngle(30)
    ren.ResetCameraClippingRange()
    win.Render()
    g2 = vtk.vtkWindowToImageFilter()
    g2.SetInput(win)
    g2.Update()
    w = vtk.vtkPNGWriter()
    w.SetFileName(str(png))
    w.SetInputConnection(g2.GetOutputPort())
    w.Write()
