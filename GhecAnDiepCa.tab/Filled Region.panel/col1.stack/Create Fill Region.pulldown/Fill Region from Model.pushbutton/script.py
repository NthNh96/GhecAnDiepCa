# -*- coding: utf-8 -*-
__title__ = "Fill Region from Model"
__doc__ = "Tao 1 Filled Region duy nhat bam sat bien dang cac doi tuong duoc chon tren Floor Plan va Section"

from Autodesk.Revit.DB import (
    Transaction,
    Options,
    ViewType,
    BuiltInCategory,
    BuiltInParameter,
    Plane,
    Line,
    Arc,
    CurveLoop,
    XYZ,
    Solid,
    PlanarFace,
    FilledRegion,
    FilledRegionType,
    FilteredElementCollector,
    GeometryInstance,
)
from Autodesk.Revit.UI.Selection import ObjectType, ISelectionFilter
from Autodesk.Revit.Exceptions import OperationCanceledException
from pyrevit import revit, forms, script

doc = revit.doc
uidoc = revit.uidoc


def _get_blocked_cat_ids():
    blocked_names = [
        "OST_FilledRegion",
        "OST_Grids",
        "OST_Levels",
        "OST_Dimensions",
        "OST_Cameras",
        "OST_Viewers",
        "OST_ElevationMarks",
        "OST_SectionBox",
    ]
    result = set()
    for name in blocked_names:
        bic = getattr(BuiltInCategory, name, None)
        if bic is not None:
            try:
                result.add(int(bic))
            except Exception:
                try:
                    result.add(int(bic.value__))
                except Exception:
                    pass
    return result


BLOCKED_CAT_IDS = _get_blocked_cat_ids()


class ValidBoundaryElementFilter(ISelectionFilter):
    """Loc cac doi tuong co the trich xuat hinh hoc theo chuan Revit API."""

    def AllowElement(self, elem):
        if elem is None:
            return False
        cat = elem.Category
        if cat is None:
            return False
        try:
            cat_id_val = int(cat.Id.Value)
        except AttributeError:
            cat_id_val = int(cat.Id.IntegerValue)
        return cat_id_val not in BLOCKED_CAT_IDS

    def AllowReference(self, reference, position):
        return True


def get_active_view_plane(view):
    """Tao mat phang lam viec cua view (ho tro Floor Plan, Section, Detail, Elevation...)."""
    origin = view.Origin
    normal = view.ViewDirection.Normalize()
    return Plane.CreateByNormalAndOrigin(normal, origin)


def project_point_to_plane(pt, plane):
    """Chieu 1 diem 3D vuong goc len mat phang plane."""
    v = pt - plane.Origin
    dist = v.DotProduct(plane.Normal)
    return pt - plane.Normal * dist


def project_curve_to_plane(curve, plane):
    """Chieu Line hoac Arc (hoac chia nho Curve khac) len mat phang plane."""
    if not curve.IsBound:
        return None

    tol = 1e-6
    if isinstance(curve, Line):
        p0 = project_point_to_plane(curve.GetEndPoint(0), plane)
        p1 = project_point_to_plane(curve.GetEndPoint(1), plane)
        if p0.DistanceTo(p1) <= tol:
            return None
        return Line.CreateBound(p0, p1)

    if isinstance(curve, Arc):
        p0 = project_point_to_plane(curve.GetEndPoint(0), plane)
        p1 = project_point_to_plane(curve.GetEndPoint(1), plane)
        mid_raw = curve.Evaluate(0.5, True)
        pm = project_point_to_plane(mid_raw, plane)
        if p0.DistanceTo(p1) <= tol or p0.DistanceTo(pm) <= tol or pm.DistanceTo(p1) <= tol:
            return None
        try:
            return Arc.Create(p0, p1, pm)
        except Exception:
            if p0.DistanceTo(p1) > tol:
                return Line.CreateBound(p0, p1)
            return None

    try:
        pts = curve.Tessellate()
        lines = []
        for i in range(len(pts) - 1):
            a = project_point_to_plane(pts[i], plane)
            b = project_point_to_plane(pts[i + 1], plane)
            if a.DistanceTo(b) > tol:
                lines.append(Line.CreateBound(a, b))
        return lines
    except Exception:
        return None


def collect_solids_from_geometry(geom_elem, tf, solids):
    """Duyet de quy GeometryElement de lay tat ca Solid."""
    if geom_elem is None:
        return
    for obj in geom_elem:
        if isinstance(obj, Solid):
            if obj.Volume > 1e-9 and obj.Faces.Size > 0:
                solids.append((obj, tf))
        elif isinstance(obj, GeometryInstance):
            inst_tf = tf.Multiply(obj.Transform) if tf is not None else obj.Transform
            collect_solids_from_geometry(obj.GetInstanceGeometry(), inst_tf, solids)


def extract_curves_from_element(elem, view, plane):
    """Lay danh sach curve 2D (da chieu len plane cua view) tu 1 element."""
    opts = Options()
    opts.View = view
    opts.ComputeReferences = False
    opts.IncludeNonVisibleObjects = False

    geom_elem = elem.get_Geometry(opts)
    if geom_elem is None:
        return []

    solids = []
    collect_solids_from_geometry(geom_elem, None, solids)

    raw_curves = []
    view_normal = plane.Normal

    for solid, tf in solids:
        for face in solid.Faces:
            if isinstance(face, PlanarFace):
                n = face.FaceNormal
                if tf is not None:
                    n = tf.OfVector(n).Normalize()
                if abs(n.DotProduct(view_normal)) > 0.2:
                    for loop in face.GetEdgesAsCurveLoops():
                        for c in loop:
                            if tf is not None:
                                c = c.CreateTransformed(tf)
                            proj = project_curve_to_plane(c, plane)
                            if isinstance(proj, list):
                                raw_curves.extend(proj)
                            elif proj is not None:
                                raw_curves.append(proj)
            else:
                for loop in face.GetEdgesAsCurveLoops():
                    for c in loop:
                        if tf is not None:
                            c = c.CreateTransformed(tf)
                        proj = project_curve_to_plane(c, plane)
                        if isinstance(proj, list):
                            raw_curves.extend(proj)
                        elif proj is not None:
                            raw_curves.append(proj)

    return raw_curves


def build_closed_loops(curves, tol=1e-4):
    """Noi cac curve thanh cac CurveLoop khep kin rieng biet theo tung bien dang."""
    if not curves:
        return []

    unused = list(curves)
    closed_loops = []

    while unused:
        current_loop = CurveLoop()
        first_curve = unused.pop(0)
        try:
            current_loop.Append(first_curve)
        except Exception:
            continue

        loop_start = first_curve.GetEndPoint(0)
        loop_end = first_curve.GetEndPoint(1)
        closed = False

        progress = True
        while progress and not closed:
            progress = False
            for c in list(unused):
                p0 = c.GetEndPoint(0)
                p1 = c.GetEndPoint(1)

                if loop_end.DistanceTo(p0) <= tol:
                    c_fixed = c
                    if isinstance(c, Line) and loop_end.DistanceTo(p0) > 1e-9:
                        c_fixed = Line.CreateBound(loop_end, p1)
                    try:
                        current_loop.Append(c_fixed)
                        unused.remove(c)
                        loop_end = c_fixed.GetEndPoint(1)
                        progress = True
                        if loop_end.DistanceTo(loop_start) <= tol and current_loop.NumberOfCurves() >= 2:
                            closed = True
                        break
                    except Exception:
                        continue

                elif loop_end.DistanceTo(p1) <= tol:
                    try:
                        rev = c.CreateReversed()
                        if isinstance(rev, Line) and loop_end.DistanceTo(rev.GetEndPoint(0)) > 1e-9:
                            rev = Line.CreateBound(loop_end, rev.GetEndPoint(1))
                        current_loop.Append(rev)
                        unused.remove(c)
                        loop_end = rev.GetEndPoint(1)
                        progress = True
                        if loop_end.DistanceTo(loop_start) <= tol and current_loop.NumberOfCurves() >= 2:
                            closed = True
                        break
                    except Exception:
                        continue

        if closed:
            try:
                if not current_loop.IsOpen():
                    closed_loops.append(current_loop)
            except Exception:
                pass

    return closed_loops


def _loop_signature(loop, plane):
    """Tao chu ky dinh/tam de loai bo loop trung nhau hoac giao nhau."""
    pts = []
    for c in loop:
        p0 = c.GetEndPoint(0) - plane.Origin
        pts.append((
            round(p0.DotProduct(plane.XVec), 4),
            round(p0.DotProduct(plane.YVec), 4),
        ))
    if not pts:
        return None
    cx = round(sum(p[0] for p in pts) / float(len(pts)), 4)
    cy = round(sum(p[1] for p in pts) / float(len(pts)), 4)
    return (cx, cy, len(pts))


def filter_compatible_loops_for_single_region(doc, fr_type_id, view_id, loops, plane):
    """
    Loc ra tap hop cac CurveLoop hop le de tao 1 FilledRegion duy nhat.
    Neu co loop bi trung/giao nhau khien Revit tu choi khi gop chung, se loai bo loop gay xung dot.
    """
    unique_loops = []
    seen_sigs = set()
    for lp in loops:
        sig = _loop_signature(lp, plane)
        if sig and sig not in seen_sigs:
            seen_sigs.add(sig)
            unique_loops.append(lp)

    accepted = []
    for lp in unique_loops:
        candidate = accepted + [lp]
        sub_t = Transaction(doc, "_test_loop")
        sub_t.Start()
        try:
            fr = FilledRegion.Create(doc, fr_type_id, view_id, candidate)
            doc.Delete(fr.Id)
            sub_t.RollBack()
            accepted = candidate
        except Exception:
            sub_t.RollBack()
            continue

    return accepted


def pick_filled_region_type(doc):
    """Chon FilledRegionType."""
    types = list(FilteredElementCollector(doc).OfClass(FilledRegionType))
    if not types:
        forms.alert("Project chua co Filled Region Type nao.", exitscript=True)
    if len(types) == 1:
        return types[0]

    names = {}
    for t in types:
        param = t.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
        t_name = param.AsString() if param and param.AsString() else ("Type " + str(t.Id.IntegerValue))
        names[t_name] = t

    selected_name = forms.SelectFromList.show(
        sorted(names.keys()),
        title="Chon loai Filled Region Type",
        multiselect=False,
    )
    if not selected_name:
        script.exit()
    return names[selected_name]


def main():
    view = doc.ActiveView
    supported_types = {
        ViewType.FloorPlan,
        ViewType.CeilingPlan,
        ViewType.AreaPlan,
        ViewType.Section,
        ViewType.Elevation,
        ViewType.Detail,
    }
    if view is None or view.ViewType not in supported_types:
        forms.alert(
            "Vui long mo view Floor Plan, Section, Detail hoac Elevation truoc khi chay lenh.",
            exitscript=True,
        )

    try:
        refs = uidoc.Selection.PickObjects(
            ObjectType.Element,
            ValidBoundaryElementFilter(),
            "Quet/Click chon doi tuong (Ctrl: them, Shift: bot), roi bam Finish tren Options Bar",
        )
    except OperationCanceledException:
        script.exit()

    if not refs:
        script.exit()

    fr_type = pick_filled_region_type(doc)
    plane = get_active_view_plane(view)

    all_curves = []
    for r in refs:
        elem = doc.GetElement(r)
        if elem is not None:
            all_curves.extend(extract_curves_from_element(elem, view, plane))

    loops = build_closed_loops(all_curves)
    if not loops:
        forms.alert(
            "Khong tao duoc duong bien khep kin hop le tu cac doi tuong da chon trong view nay.",
            exitscript=True,
        )

    compatible_loops = filter_compatible_loops_for_single_region(
        doc, fr_type.Id, view.Id, loops, plane
    )
    if not compatible_loops:
        forms.alert(
            "Khong gop duoc cac duong bien thanh 1 Filled Region hop le.",
            exitscript=True,
        )

    with Transaction(doc, "Create Single Filled Region Around Selected Elements") as t:
        t.Start()
        try:
            FilledRegion.Create(doc, fr_type.Id, view.Id, compatible_loops)
        except Exception as ex:
            t.RollBack()
            forms.alert(
                "Khong the tao Filled Region:\n{}".format(ex),
                exitscript=True,
            )
        t.Commit()


if __name__ == "__main__":
    main()