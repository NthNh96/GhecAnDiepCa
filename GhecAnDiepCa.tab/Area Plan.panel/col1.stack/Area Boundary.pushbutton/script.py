# -*- coding: utf-8 -*-
__title__ = "Lines to Area\nBoundary"
__doc__ = "Chuyển Line hoặc Group chứa line được chọn thành Area Boundary Line trên Area Plan hiện hành và xóa line gốc."

from pyrevit import revit, DB, UI, forms, script

doc = revit.doc
uidoc = revit.uidoc
active_view = doc.ActiveView
output = script.get_output()


class LineOrGroupSelectionFilter(UI.Selection.ISelectionFilter):
    """Cho phép chọn Line (CurveElement) hoặc Group chứa line theo thao tác Revit chuẩn."""

    def AllowElement(self, elem):
        if isinstance(elem, DB.CurveElement):
            return True
        if isinstance(elem, DB.Group):
            return True
        return False

    def AllowReference(self, reference, position):
        return False


def get_element_id_val(elem_id):
    return elem_id.IntegerValue if hasattr(elem_id, "IntegerValue") else elem_id.Value


def collect_curve_elements(elem, document, curve_elems_out, seen_ids):
    """Thu thập các DB.CurveElement hợp lệ (bao gồm cả bên trong Group)."""
    if elem is None or not elem.IsValidObject:
        return

    eid_val = get_element_id_val(elem.Id)
    if isinstance(elem, DB.CurveElement):
        geom_curve = elem.GeometryCurve
        if geom_curve is not None and geom_curve.Length > 1e-6:
            if eid_val not in seen_ids:
                seen_ids.add(eid_val)
                curve_elems_out.append(elem)
        return

    if isinstance(elem, DB.Group):
        for mid in elem.GetMemberIds():
            member = document.GetElement(mid)
            collect_curve_elements(member, document, curve_elems_out, seen_ids)


def project_curve_to_z(curve, z_val):
    """Đưa curve về cao độ Z của mặt bằng (giữ nguyên tọa độ XY)."""
    if curve is None:
        return None
    if isinstance(curve, DB.Line):
        p0 = curve.GetEndPoint(0)
        p1 = curve.GetEndPoint(1)
        a = DB.XYZ(p0.X, p0.Y, z_val)
        b = DB.XYZ(p1.X, p1.Y, z_val)
        if a.DistanceTo(b) < 1e-6:
            return None
        return DB.Line.CreateBound(a, b)

    if isinstance(curve, DB.Arc):
        if curve.IsClosed:
            center = curve.Center
            c_xy = DB.XYZ(center.X, center.Y, z_val)
            plane = DB.Plane.CreateByNormalAndOrigin(DB.XYZ.BasisZ, c_xy)
            return DB.Arc.Create(plane, curve.Radius, 0.0, 2.0 * 3.141592653589793)
        p0 = curve.GetEndPoint(0)
        p1 = curve.GetEndPoint(1)
        pm = curve.Evaluate(0.5, True)
        a = DB.XYZ(p0.X, p0.Y, z_val)
        b = DB.XYZ(p1.X, p1.Y, z_val)
        m = DB.XYZ(pm.X, pm.Y, z_val)
        if a.DistanceTo(b) < 1e-6:
            return None
        return DB.Arc.Create(a, b, m)

    pts = curve.Tessellate()
    if not pts or len(pts) < 2:
        return None
    flat_pts = [DB.XYZ(p.X, p.Y, z_val) for p in pts]
    clean_pts = [flat_pts[0]]
    for pt in flat_pts[1:]:
        if pt.DistanceTo(clean_pts[-1]) > 1e-6:
            clean_pts.append(pt)
    if len(clean_pts) < 2:
        return None
    return DB.PolyLine.Create(clean_pts)


def main():
    if not isinstance(active_view, DB.ViewPlan) or active_view.ViewType != DB.ViewType.AreaPlan:
        forms.alert(
            "Vui lòng mở một khung nhìn Area Plan trước khi chạy addin.",
            exitscript=True,
        )

    level = active_view.GenLevel
    if level is None:
        forms.alert(
            "Khung nhìn hiện tại không có Associated Level (GenLevel).",
            exitscript=True,
        )

    preselected_ids = list(uidoc.Selection.GetElementIds())
    sel_filter = LineOrGroupSelectionFilter()
    valid_elements = []

    for eid in preselected_ids:
        el = doc.GetElement(eid)
        if el is not None and sel_filter.AllowElement(el):
            valid_elements.append(el)

    if not valid_elements:
        try:
            picked_refs = uidoc.Selection.PickObjects(
                UI.Selection.ObjectType.Element,
                sel_filter,
                "Chọn Line hoặc Group chứa line (Shift: bỏ, Ctrl: thêm) rồi bấm Finish",
            )
        except Exception:
            script.exit()

        if not picked_refs:
            script.exit()

        seen_pick_ids = set()
        for r in picked_refs:
            el = doc.GetElement(r.ElementId)
            eid_val = get_element_id_val(el.Id)
            if eid_val not in seen_pick_ids:
                seen_pick_ids.add(eid_val)
                valid_elements.append(el)

    curve_elements = []
    seen_curve_ids = set()
    for el in valid_elements:
        collect_curve_elements(el, doc, curve_elements, seen_curve_ids)

    if not curve_elements:
        forms.alert(
            "Không tìm thấy đoạn line/curve hợp lệ nào trong các đối tượng đã chọn.",
            exitscript=True,
        )

    z_lvl = level.Elevation
    # Lưu cặp (curve_element, projected_curve) để xóa đúng line đã chuyển thành boundary
    items_to_process = []
    for cel in curve_elements:
        pc = project_curve_to_z(cel.GeometryCurve, z_lvl)
        if pc is not None:
            items_to_process.append((cel, pc))

    if not items_to_process:
        forms.alert("Không thể chiếu các line đã chọn về cao độ tầng.", exitscript=True)

    boundary_count = 0
    failed_boundaries = 0
    deleted_count = 0
    skipped_delete_in_group = 0

    with revit.Transaction("Lines to Area Boundary and Delete Lines"):
        sketch_plane = active_view.SketchPlane
        if sketch_plane is None:
            plane = DB.Plane.CreateByNormalAndOrigin(DB.XYZ.BasisZ, DB.XYZ(0.0, 0.0, z_lvl))
            sketch_plane = DB.SketchPlane.Create(doc, plane)
            active_view.SketchPlane = sketch_plane

        for cel, pc in items_to_process:
            created_any = False
            if isinstance(pc, DB.PolyLine):
                pts = pc.GetPoints()
                for idx in range(len(pts) - 1):
                    if pts[idx].DistanceTo(pts[idx + 1]) > 1e-6:
                        seg = DB.Line.CreateBound(pts[idx], pts[idx + 1])
                        try:
                            doc.Create.NewAreaBoundaryLine(sketch_plane, seg, active_view)
                            boundary_count += 1
                            created_any = True
                        except Exception:
                            failed_boundaries += 1
            else:
                try:
                    doc.Create.NewAreaBoundaryLine(sketch_plane, pc, active_view)
                    boundary_count += 1
                    created_any = True
                except Exception:
                    failed_boundaries += 1

            if created_any and cel is not None and cel.IsValidObject:
                # Line nằm trong Group không thể xóa lẻ trực tiếp bằng doc.Delete nếu không phá Group
                group_id = getattr(cel, "GroupId", DB.ElementId.InvalidElementId)
                if group_id is not None and group_id != DB.ElementId.InvalidElementId:
                    skipped_delete_in_group += 1
                else:
                    try:
                        doc.Delete(cel.Id)
                        deleted_count += 1
                    except Exception:
                        pass

    msg = (
        "Hoàn tất!\n"
        "- Khung nhìn: {}\n"
        "- Area Boundary đã tạo: {} (Lỗi/bỏ qua: {})\n"
        "- Line gốc đã xóa: {}".format(
            active_view.Name,
            boundary_count,
            failed_boundaries,
            deleted_count,
        )
    )
    if skipped_delete_in_group > 0:
        msg += "\n- Line nằm trong Group giữ nguyên (không xóa lẻ): {}".format(skipped_delete_in_group)

    forms.alert(msg, title="Kết quả")


if __name__ == "__main__":
    main()