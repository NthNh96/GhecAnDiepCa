# -*- coding: utf-8 -*-
__title__ = "Fill Region from Model (Link)"
__doc__ = "Ve 1 Filled Region duy nhat chong len cac doi tuong file Link duoc chon tren Section View."

import clr
from System.Collections.Generic import List

clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")

from Autodesk.Revit import DB
from Autodesk.Revit.UI.Selection import ObjectType, ISelectionFilter
from pyrevit import revit, forms

uidoc = __revit__.ActiveUIDocument
doc = uidoc.Document
view = doc.ActiveView

SHOW_TOAST = False


class LinkedElementSelectionFilter(ISelectionFilter):
    """Chi cho phep chon doi tuong thuoc RevitLinkInstance."""

    def __init__(self, host_doc):
        self.host_doc = host_doc

    def AllowElement(self, elem):
        return isinstance(elem, DB.RevitLinkInstance)

    def AllowReference(self, reference, position):
        if reference is None or reference.LinkedElementId == DB.ElementId.InvalidElementId:
            return False
        link_inst = self.host_doc.GetElement(reference.ElementId)
        if not isinstance(link_inst, DB.RevitLinkInstance):
            return False
        link_doc = link_inst.GetLinkDocument()
        if link_doc is None:
            return False
        return link_doc.GetElement(reference.LinkedElementId) is not None


def _project_point_to_plane(pt, plane):
    """Chieu diem 3D vuong goc len mat phang plane."""
    vec = pt - plane.Origin
    dist = vec.DotProduct(plane.Normal)
    return pt - plane.Normal.Multiply(dist)


def _signed_dist_to_plane(pt, plane):
    """Khoang cach co dau tu diem toi mat phang plane."""
    return (pt - plane.Origin).DotProduct(plane.Normal)


def _intersect_segment_with_plane(p1, p2, plane, eps=1e-9):
    """Tim giao diem (neu co) giua doan thang p1-p2 va mat phang plane."""
    d1 = _signed_dist_to_plane(p1, plane)
    d2 = _signed_dist_to_plane(p2, plane)

    pts = []
    if abs(d1) <= eps:
        pts.append(_project_point_to_plane(p1, plane))
    if abs(d2) <= eps:
        pts.append(_project_point_to_plane(p2, plane))

    if (d1 < -eps and d2 > eps) or (d1 > eps and d2 < -eps):
        t = abs(d1) / (abs(d1) + abs(d2))
        inter = p1 + (p2 - p1).Multiply(t)
        pts.append(_project_point_to_plane(inter, plane))

    return pts


def _collect_section_profile_points(elem, transform, section_view, section_plane):
    """Lay cac diem bien dang tren mat phang Section tu doi tuong Link."""
    tf = transform if transform is not None else DB.Transform.Identity

    opt = DB.Options()
    opt.View = section_view
    opt.IncludeNonVisibleObjects = False
    opt.ComputeReferences = False

    geom_elem = elem.get_Geometry(opt)
    if geom_elem is None:
        opt.View = None
        geom_elem = elem.get_Geometry(opt)

    cut_pts = []
    all_tess_pts = []

    def _process_curve(crv, cur_tf):
        t_crv = crv.CreateTransformed(cur_tf) if not cur_tf.IsIdentity else crv
        tess = list(t_crv.Tessellate())
        if not tess:
            return
        for p in tess:
            all_tess_pts.append(p)
        for i in range(len(tess) - 1):
            cut_pts.extend(_intersect_segment_with_plane(tess[i], tess[i + 1], section_plane))

    def _walk_geom(g_elem, cur_tf):
        if g_elem is None:
            return
        for obj in g_elem:
            if isinstance(obj, DB.Solid):
                if obj.Volume > 1e-9 and obj.Edges.Size > 0:
                    for edge in obj.Edges:
                        try:
                            _process_curve(edge.AsCurve(), cur_tf)
                        except Exception:
                            pass
            elif isinstance(obj, DB.Curve):
                try:
                    _process_curve(obj, cur_tf)
                except Exception:
                    pass
            elif isinstance(obj, DB.GeometryInstance):
                inst_tf = cur_tf.Multiply(obj.Transform) if cur_tf else obj.Transform
                _walk_geom(obj.GetInstanceGeometry(), inst_tf)
            elif isinstance(obj, DB.GeometryElement):
                _walk_geom(obj, cur_tf)

    _walk_geom(geom_elem, tf)

    if len(cut_pts) >= 2:
        return cut_pts

    if all_tess_pts:
        dists = [abs(_signed_dist_to_plane(p, section_plane)) for p in all_tess_pts]
        min_d = min(dists)
        near_pts = [
            p for p, d in zip(all_tess_pts, dists)
            if abs(d - min_d) <= 1e-4
        ]
        if len(near_pts) >= 2:
            return near_pts
        return all_tess_pts

    return []


def _build_rect_loop_on_section(pts, section_plane, tol=1e-5):
    """Tao CurveLoop hinh chu nhat sat bien dang tren mat phang Section."""
    if not pts or len(pts) < 2:
        return None

    origin = section_plane.Origin
    u_axis = section_plane.XVec.Normalize()
    v_axis = section_plane.YVec.Normalize()

    u_vals = []
    v_vals = []
    for p in pts:
        rel = p - origin
        u_vals.append(rel.DotProduct(u_axis))
        v_vals.append(rel.DotProduct(v_axis))

    u_min, u_max = min(u_vals), max(u_vals)
    v_min, v_max = min(v_vals), max(v_vals)

    if (u_max - u_min) <= tol or (v_max - v_min) <= tol:
        return None

    def _pt_uv(u_val, v_val):
        raw = origin + u_axis.Multiply(u_val) + v_axis.Multiply(v_val)
        return _project_point_to_plane(raw, section_plane)

    p0 = _pt_uv(u_min, v_min)
    p1 = _pt_uv(u_max, v_min)
    p2 = _pt_uv(u_max, v_max)
    p3 = _pt_uv(u_min, v_max)

    loop = DB.CurveLoop()
    try:
        loop.Append(DB.Line.CreateBound(p0, p1))
        loop.Append(DB.Line.CreateBound(p1, p2))
        loop.Append(DB.Line.CreateBound(p2, p3))
        loop.Append(DB.Line.CreateBound(p3, p0))
    except Exception:
        return None

    if loop.IsOpen():
        return None
    try:
        _ = loop.GetPlane()
        return loop
    except Exception:
        return None


def _pick_linked_elements(ui_doc):
    sel = ui_doc.Selection
    sel_filter = LinkedElementSelectionFilter(ui_doc.Document)
    prompt = (
        "Quet chon hoac click doi tuong trong file Link "
        "(Ctrl: them, Shift: bot) roi bam Finish"
    )
    try:
        refs = sel.PickObjects(ObjectType.LinkedElement, sel_filter, prompt)
        return list(refs) if refs else []
    except DB.Exceptions.OperationCanceledException:
        return None


def _get_fill_region_type(host_doc):
    fill_types = list(DB.FilteredElementCollector(host_doc).OfClass(DB.FilledRegionType))
    if not fill_types:
        forms.alert("Du an chua co Filled Region Type nao.", exitscript=True)
    if len(fill_types) == 1:
        return fill_types[0]

    fill_types.sort(key=lambda t: DB.Element.Name.GetValue(t) or "")
    names = [DB.Element.Name.GetValue(t) or "Unnamed" for t in fill_types]
    selected = forms.SelectFromList.show(
        names,
        title="Chon Filled Region Type",
        multiselect=False
    )
    if not selected:
        return None

    for ft in fill_types:
        if (DB.Element.Name.GetValue(ft) or "Unnamed") == selected:
            return ft
    return fill_types[0]


def main():
    if not isinstance(view, DB.ViewSection):
        forms.alert(
            "Vui long mo mot Section View truoc khi chay tool nay.",
            exitscript=True
        )

    picked_refs = _pick_linked_elements(uidoc)
    if picked_refs is None:
        return
    if not picked_refs:
        forms.alert("Chua co doi tuong nao trong file Link duoc chon.", exitscript=True)

    unique_refs = []
    seen = set()
    for r in picked_refs:
        key = (r.ElementId.IntegerValue, r.LinkedElementId.IntegerValue)
        if key not in seen:
            seen.add(key)
            unique_refs.append(r)

    section_plane = DB.Plane.CreateByOriginAndBasis(
        view.Origin,
        view.RightDirection.Normalize(),
        view.UpDirection.Normalize()
    )

    all_loops = []
    skipped = 0

    for r in unique_refs:
        link_inst = doc.GetElement(r.ElementId)
        if not isinstance(link_inst, DB.RevitLinkInstance):
            skipped += 1
            continue
        link_doc = link_inst.GetLinkDocument()
        if link_doc is None:
            skipped += 1
            continue
        linked_elem = link_doc.GetElement(r.LinkedElementId)
        if linked_elem is None:
            skipped += 1
            continue

        tf = link_inst.GetTotalTransform()
        pts = _collect_section_profile_points(linked_elem, tf, view, section_plane)
        rect_loop = _build_rect_loop_on_section(pts, section_plane)
        if rect_loop is None:
            skipped += 1
            continue

        all_loops.append(rect_loop)

    if not all_loops:
        forms.alert(
            "Khong lay duoc bien dang cua doi tuong da chon tren Section View.",
            exitscript=True
        )

    fill_type = _get_fill_region_type(doc)
    if fill_type is None:
        return

    created_regions = 0

    with revit.Transaction("Gop Fill Region chong doi tuong Link tren Section", doc):
        if view.SketchPlane is None:
            try:
                view.SketchPlane = DB.SketchPlane.Create(doc, section_plane)
            except Exception:
                pass

        combined_list = List[DB.CurveLoop]()
        for lp in all_loops:
            combined_list.Add(lp)

        try:
            # Gop tat ca CurveLoop thanh 1 FilledRegion duy nhat
            DB.FilledRegion.Create(doc, fill_type.Id, view.Id, combined_list)
            created_regions = 1
        except Exception:
            # Neu cac bien dang giao nhau khien Revit khong cho gop chung 1 region,
            # tao rieng tung loop de van giu duoc ket qua
            for lp in all_loops:
                single_list = List[DB.CurveLoop]()
                single_list.Add(lp)
                try:
                    DB.FilledRegion.Create(doc, fill_type.Id, view.Id, single_list)
                    created_regions += 1
                except Exception:
                    skipped += 1

    if SHOW_TOAST:
        msg = "Da tao {} Filled Region (bo qua/loi: {}).".format(
            created_regions, skipped
        )
        forms.toast(msg, title="Fill Over Link")


if __name__ == "__main__":
    main()