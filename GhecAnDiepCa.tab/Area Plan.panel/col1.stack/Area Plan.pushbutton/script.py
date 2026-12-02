# -*- coding: utf-8 -*-
__title__ = "Area Plan\nfrom Lines"
__doc__ = "Chọn View Type (Area Scheme), tạo Area Plan, ưu tiên vẽ Area Boundary từ line Floor Plan, chia hình chữ nhật không overlap và đặt Area vào tâm."

import math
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


def extract_curves_from_element(elem, document, curves_out):
    """Trích xuất DB.Curve từ CurveElement hoặc đệ quy bên trong Group."""
    if elem is None or not elem.IsValidObject:
        return

    if isinstance(elem, DB.CurveElement):
        geom_curve = elem.GeometryCurve
        if geom_curve is not None and geom_curve.Length > 1e-6:
            curves_out.append(geom_curve)
        return

    if isinstance(elem, DB.Group):
        for mid in elem.GetMemberIds():
            member = document.GetElement(mid)
            extract_curves_from_element(member, document, curves_out)


def pick_area_plan_view_type(document):
    """Hiển thị bảng chọn View Type (AreaScheme) khi mới bấm addin."""
    schemes = list(
        DB.FilteredElementCollector(document)
        .OfClass(DB.AreaScheme)
        .ToElements()
    )
    if not schemes:
        return None

    if len(schemes) == 1:
        return schemes[0]

    scheme_map = {}
    for sc in schemes:
        label = "{} [Id: {}]".format(sc.Name, get_element_id_val(sc.Id))
        scheme_map[label] = sc

    chosen = forms.SelectFromList.show(
        sorted(scheme_map.keys()),
        title="Chọn Area Plan View Type",
        multiselect=False,
    )
    if not chosen:
        return None
    return scheme_map[chosen]


def get_or_create_area_plan(document, level, chosen_scheme):
    """Lấy AreaPlan hiện có theo level & scheme hoặc tạo mới AreaPlan tương ứng tầng."""
    if chosen_scheme is None:
        return None

    existing_plans = (
        DB.FilteredElementCollector(document)
        .OfClass(DB.ViewPlan)
        .ToElements()
    )
    for vp in existing_plans:
        if not vp.IsTemplate and vp.ViewType == DB.ViewType.AreaPlan:
            if vp.GenLevel is not None and vp.GenLevel.Id == level.Id:
                vp_scheme = getattr(vp, "AreaScheme", None)
                if vp_scheme is not None and vp_scheme.Id == chosen_scheme.Id:
                    return vp

    return DB.ViewPlan.CreateAreaPlan(document, chosen_scheme.Id, level.Id)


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


def get_override_settings_for_split_line(document):
    """Tạo OverrideGraphicSettings: Pattern '3HA01' (hoặc nét đứt dự phòng), Color Black, Weight <By Object Style>."""
    ogs = DB.OverrideGraphicSettings()
    ogs.SetProjectionLineColor(DB.Color(0, 0, 0))

    pattern_id = DB.ElementId.InvalidElementId
    patterns = (
        DB.FilteredElementCollector(document)
        .OfClass(DB.LinePatternElement)
        .ToElements()
    )
    for pat in patterns:
        pname = (pat.Name or "").strip().lower()
        if pname == "3ha01":
            pattern_id = pat.Id
            break

    if pattern_id == DB.ElementId.InvalidElementId:
        for pat in patterns:
            pname = (pat.Name or "").strip().lower()
            if "3ha01" in pname or "dash" in pname or "hidden" in pname:
                pattern_id = pat.Id
                break

    if pattern_id != DB.ElementId.InvalidElementId:
        ogs.SetProjectionLinePatternId(pattern_id)

    return ogs


def collect_sample_uv_points(curves, grid_steps=25):
    """Sinh các điểm UV mẫu bên trong vùng bao của các curve đã vẽ boundary."""
    min_x = min(min(p.X for p in c.Tessellate()) for c in curves)
    max_x = max(max(p.X for p in c.Tessellate()) for c in curves)
    min_y = min(min(p.Y for p in c.Tessellate()) for c in curves)
    max_y = max(max(p.Y for p in c.Tessellate()) for c in curves)

    dx = (max_x - min_x) / float(grid_steps)
    dy = (max_y - min_y) / float(grid_steps)
    if dx < 1e-4 or dy < 1e-4:
        return []

    uv_list = []
    for i in range(1, grid_steps):
        for j in range(1, grid_steps):
            uv_list.append(DB.UV(min_x + i * dx, min_y + j * dy))
    return uv_list


def point_in_polygon_2d(x, y, poly_pts):
    """Kiểm tra điểm (x, y) có nằm trong đa giác 2D [(x, y), ...] không."""
    inside = False
    n = len(poly_pts)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = poly_pts[i]
        xj, yj = poly_pts[j]
        denom = (yj - yi) if abs(yj - yi) > 1e-12 else 1e-12
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / denom + xi):
            inside = not inside
        j = i
    return inside


def polygon_area_2d(poly_pts):
    """Tính diện tích đa giác 2D (Shoelace)."""
    n = len(poly_pts)
    if n < 3:
        return 0.0
    total = 0.0
    for i in range(n):
        x1, y1 = poly_pts[i]
        x2, y2 = poly_pts[(i + 1) % n]
        total += (x1 * y2 - x2 * y1)
    return abs(total) * 0.5


def is_axis_aligned_rectangle(poly_pts, tol=1e-3):
    """Kiểm tra đa giác kín 2D có phải hình chữ nhật thẳng hàng trục X/Y không."""
    if not poly_pts or len(poly_pts) < 4:
        return False
    xs = [p[0] for p in poly_pts]
    ys = [p[1] for p in poly_pts]
    xmin, xmax = min(xs), max(xs)
    ymin, ymax = min(ys), max(ys)
    w = xmax - xmin
    h = ymax - ymin
    if w < 1e-4 or h < 1e-4:
        return False

    rect_area = w * h
    poly_area = polygon_area_2d(poly_pts)
    if abs(rect_area - poly_area) > max(tol * max(w, h), 1e-4):
        return False

    corners = [(xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax)]
    for px, py in poly_pts:
        if min(math.hypot(px - cx, py - cy) for cx, cy in corners) > 0.05:
            return False
    return True


def decompose_polygon_to_rectangles(poly_pts):
    """Chia đa giác 2D (như vùng chữ L) thành các hình chữ nhật (xmin, ymin, xmax, ymax)."""
    if not poly_pts or len(poly_pts) < 3:
        return []

    if is_axis_aligned_rectangle(poly_pts):
        xs = [p[0] for p in poly_pts]
        ys = [p[1] for p in poly_pts]
        return [(min(xs), min(ys), max(xs), max(ys))]

    ys_sorted = sorted(set(round(p[1], 5) for p in poly_pts))
    rects = []

    for idx in range(len(ys_sorted) - 1):
        y0 = ys_sorted[idx]
        y1 = ys_sorted[idx + 1]
        if (y1 - y0) < 1e-4:
            continue

        ymid = 0.5 * (y0 + y1)
        x_hits = []
        n = len(poly_pts)
        for i in range(n):
            x1, y_a = poly_pts[i]
            x2, y_b = poly_pts[(i + 1) % n]
            if (y_a <= ymid < y_b) or (y_b <= ymid < y_a):
                if abs(y_b - y_a) > 1e-12:
                    t = (ymid - y_a) / (y_b - y_a)
                    x_hits.append(x1 + t * (x2 - x1))

        x_hits.sort()
        for k in range(0, len(x_hits) - 1, 2):
            xa = x_hits[k]
            xb = x_hits[k + 1]
            if (xb - xa) < 1e-4:
                continue
            xmid = 0.5 * (xa + xb)
            if point_in_polygon_2d(xmid, ymid, poly_pts):
                merged = False
                for r_idx in range(len(rects) - 1, -1, -1):
                    rx0, ry0, rx1, ry1 = rects[r_idx]
                    if (
                        abs(ry1 - y0) < 1e-4
                        and abs(rx0 - xa) < 1e-4
                        and abs(rx1 - xb) < 1e-4
                    ):
                        rects[r_idx] = (rx0, ry0, rx1, y1)
                        merged = True
                        break
                if not merged:
                    rects.append((xa, y0, xb, y1))

    if not rects:
        xs = [p[0] for p in poly_pts]
        ys = [p[1] for p in poly_pts]
        rects.append((min(xs), min(ys), max(xs), max(ys)))

    return rects


def get_area_outer_loop_2d(area, boundary_opts):
    """Lấy vòng biên ngoài 2D của một Area."""
    try:
        loops = area.GetBoundarySegments(boundary_opts)
        if not loops:
            return None
        best_loop = []
        best_area = -1.0
        for seg_list in loops:
            pts_2d = []
            for seg in seg_list:
                c = seg.GetCurve()
                if c is not None:
                    for p in c.Tessellate():
                        if not pts_2d or ((p.X - pts_2d[-1][0]) ** 2 + (p.Y - pts_2d[-1][1]) ** 2) > 1e-8:
                            pts_2d.append((p.X, p.Y))
            if len(pts_2d) >= 3:
                a = polygon_area_2d(pts_2d)
                if a > best_area:
                    best_area = a
                    best_loop = pts_2d
        return best_loop if len(best_loop) >= 3 else None
    except Exception:
        return None


def subtract_intervals_1d(start_val, end_val, blocked_intervals):
    """Trừ các khoảng bị chặn [b0, b1] khỏi đoạn 1D [start_val, end_val], trả về các đoạn trống."""
    if end_val <= start_val:
        return []
    active = [(start_val, end_val)]
    for b0, b1 in blocked_intervals:
        if b1 <= b0:
            continue
        next_active = []
        for a0, a1 in active:
            if b1 <= a0 or b0 >= a1:
                next_active.append((a0, a1))
            else:
                if b0 > a0:
                    next_active.append((a0, b0))
                if b1 < a1:
                    next_active.append((b1, a1))
        active = next_active
        if not active:
            break
    return [(s, e) for (s, e) in active if (e - s) > 1e-3]


def subtract_existing_segments_2d(p_a, p_b, existing_segments_2d, tol=0.03):
    """
    Cắt bỏ các phần nằm trùng hoặc đè lên existing_segments_2d (ưu tiên line Floor Plan)
    cho đoạn thẳng 2D p_a -> p_b (ngang hoặc dọc). Trả về danh sách cặp điểm (DB.XYZ, DB.XYZ).
    """
    z_val = p_a.Z
    dx = p_b.X - p_a.X
    dy = p_b.Y - p_a.Y

    if abs(dy) <= 1e-5 and abs(dx) > 1e-4:
        y_line = 0.5 * (p_a.Y + p_b.Y)
        x0, x1 = (p_a.X, p_b.X) if p_a.X <= p_b.X else (p_b.X, p_a.X)
        blocked = []
        for (ex1, ey1, ex2, ey2) in existing_segments_2d:
            if abs(ey2 - ey1) <= 1e-4:
                ey = 0.5 * (ey1 + ey2)
                if abs(ey - y_line) <= tol:
                    bx0, bx1 = (ex1, ex2) if ex1 <= ex2 else (ex2, ex1)
                    blocked.append((bx0 - tol, bx1 + tol))
        rem = subtract_intervals_1d(x0, x1, blocked)
        return [(DB.XYZ(s, y_line, z_val), DB.XYZ(e, y_line, z_val)) for (s, e) in rem]

    if abs(dx) <= 1e-5 and abs(dy) > 1e-4:
        x_line = 0.5 * (p_a.X + p_b.X)
        y0, y1 = (p_a.Y, p_b.Y) if p_a.Y <= p_b.Y else (p_b.Y, p_a.Y)
        blocked = []
        for (ex1, ey1, ex2, ey2) in existing_segments_2d:
            if abs(ex2 - ex1) <= 1e-4:
                ex = 0.5 * (ex1 + ex2)
                if abs(ex - x_line) <= tol:
                    by0, by1 = (ey1, ey2) if ey1 <= ey2 else (ey2, ey1)
                    blocked.append((by0 - tol, by1 + tol))
        rem = subtract_intervals_1d(y0, y1, blocked)
        return [(DB.XYZ(x_line, s, z_val), DB.XYZ(x_line, e, z_val)) for (s, e) in rem]

    for (ex1, ey1, ex2, ey2) in existing_segments_2d:
        if math.hypot(ex1 - p_a.X, ey1 - p_a.Y) <= tol and math.hypot(ex2 - p_b.X, ey2 - p_b.Y) <= tol:
            return []
        if math.hypot(ex1 - p_b.X, ey1 - p_b.Y) <= tol and math.hypot(ex2 - p_a.X, ey2 - p_a.Y) <= tol:
            return []
    return [(p_a, p_b)]


def add_curve_to_segments_2d(curve, segments_out):
    """Chuyển curve thành các đoạn thẳng 2D (x1, y1, x2, y2)."""
    if curve is None:
        return
    pts = curve.Tessellate()
    for i in range(len(pts) - 1):
        p1 = pts[i]
        p2 = pts[i + 1]
        if math.hypot(p2.X - p1.X, p2.Y - p1.Y) > 1e-6:
            segments_out.append((p1.X, p1.Y, p2.X, p2.Y))


def collect_existing_boundary_segments_2d(document, area_view):
    """Thu thập mọi AreaBoundaryLine hiện có trên area_view để ưu tiên bảo toàn."""
    segs_2d = []
    b_lines = (
        DB.FilteredElementCollector(document, area_view.Id)
        .OfCategory(DB.BuiltInCategory.OST_AreaSchemeLines)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    for bl in b_lines:
        loc = bl.Location
        if loc and hasattr(loc, "Curve") and loc.Curve is not None:
            add_curve_to_segments_2d(loc.Curve, segs_2d)
    return segs_2d


def main():
    if not isinstance(active_view, DB.ViewPlan) or active_view.ViewType != DB.ViewType.FloorPlan:
        forms.alert(
            "Vui lòng mở một khung nhìn Floor Plan trước khi chạy addin.",
            exitscript=True,
        )

    level = active_view.GenLevel
    if level is None:
        forms.alert(
            "Floor Plan hiện tại không có Associated Level (GenLevel).",
            exitscript=True,
        )

    # Bước 1: Chọn View Type (AreaScheme) ngay khi bấm addin
    chosen_scheme = pick_area_plan_view_type(doc)
    if chosen_scheme is None:
        script.exit()

    # Bước 2: Chọn Line hoặc Group trên Floor Plan như thao tác thông thường của Revit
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

        seen_ids = set()
        for r in picked_refs:
            el = doc.GetElement(r.ElementId)
            eid_val = get_element_id_val(el.Id)
            if eid_val not in seen_ids:
                seen_ids.add(eid_val)
                valid_elements.append(el)

    raw_curves = []
    for el in valid_elements:
        extract_curves_from_element(el, doc, raw_curves)

    if not raw_curves:
        forms.alert(
            "Không tìm thấy đoạn line/curve hợp lệ nào trong các đối tượng đã chọn.",
            exitscript=True,
        )

    z_lvl = level.Elevation
    projected_curves = []
    for c in raw_curves:
        pc = project_curve_to_z(c, z_lvl)
        if pc is not None:
            projected_curves.append(pc)

    if not projected_curves:
        forms.alert("Không thể chiếu các line đã chọn về cao độ tầng.", exitscript=True)

    boundary_count = 0
    split_boundary_count = 0
    area_count = 0
    failed_boundaries = 0
    area_view = None

    with revit.Transaction("Create Area Plan, Priority Boundaries and Split Rectangles"):
        area_view = get_or_create_area_plan(doc, level, chosen_scheme)
        if area_view is None:
            forms.alert("Không tìm thấy AreaScheme nào trong dự án để tạo Area Plan.", exitscript=True)

        sketch_plane = area_view.SketchPlane
        if sketch_plane is None:
            plane = DB.Plane.CreateByNormalAndOrigin(DB.XYZ.BasisZ, DB.XYZ(0.0, 0.0, z_lvl))
            sketch_plane = DB.SketchPlane.Create(doc, plane)
            area_view.SketchPlane = sketch_plane

        priority_segments_2d = collect_existing_boundary_segments_2d(doc, area_view)
        drawn_curves = []

        for pc in projected_curves:
            if isinstance(pc, DB.PolyLine):
                pts = pc.GetPoints()
                for idx in range(len(pts) - 1):
                    if pts[idx].DistanceTo(pts[idx + 1]) > 1e-6:
                        seg = DB.Line.CreateBound(pts[idx], pts[idx + 1])
                        try:
                            doc.Create.NewAreaBoundaryLine(sketch_plane, seg, area_view)
                            drawn_curves.append(seg)
                            add_curve_to_segments_2d(seg, priority_segments_2d)
                            boundary_count += 1
                        except Exception:
                            failed_boundaries += 1
            else:
                try:
                    doc.Create.NewAreaBoundaryLine(sketch_plane, pc, area_view)
                    drawn_curves.append(pc)
                    add_curve_to_segments_2d(pc, priority_segments_2d)
                    boundary_count += 1
                except Exception:
                    failed_boundaries += 1

        doc.Regenerate()

        all_protected_segments_2d = list(priority_segments_2d)

        boundary_opts = DB.SpatialElementBoundaryOptions()
        sample_uvs = collect_sample_uv_points(drawn_curves, grid_steps=25)
        initial_areas = []

        for uv in sample_uvs:
            already_inside = False
            for ar in initial_areas:
                if not ar.IsValidObject:
                    continue
                loop_pts = get_area_outer_loop_2d(ar, boundary_opts)
                if loop_pts and point_in_polygon_2d(uv.U, uv.V, loop_pts):
                    already_inside = True
                    break
            if already_inside:
                continue

            try:
                ar = doc.Create.NewArea(area_view, uv)
                if ar is not None:
                    doc.Regenerate()
                    if getattr(ar, "IsRedundant", False) or ar.Area <= 1e-6:
                        doc.Delete(ar.Id)
                    else:
                        initial_areas.append(ar)
            except Exception:
                pass

        doc.Regenerate()

        split_ogs = get_override_settings_for_split_line(doc)
        target_rectangles = []

        for ar in initial_areas:
            if not ar.IsValidObject:
                continue
            loop_pts = get_area_outer_loop_2d(ar, boundary_opts)
            if not loop_pts:
                loc = ar.Location
                if loc and hasattr(loc, "Point"):
                    pt = loc.Point
                    target_rectangles.append((pt.X - 0.1, pt.Y - 0.1, pt.X + 0.1, pt.Y + 0.1))
                continue

            if is_axis_aligned_rectangle(loop_pts):
                xs = [p[0] for p in loop_pts]
                ys = [p[1] for p in loop_pts]
                target_rectangles.append((min(xs), min(ys), max(xs), max(ys)))
            else:
                rects = decompose_polygon_to_rectangles(loop_pts)
                target_rectangles.extend(rects)

                seen_sub_keys = set()
                for (rx0, ry0, rx1, ry1) in rects:
                    cand_lines = [
                        (DB.XYZ(rx0, ry0, z_lvl), DB.XYZ(rx1, ry0, z_lvl)),
                        (DB.XYZ(rx0, ry1, z_lvl), DB.XYZ(rx1, ry1, z_lvl)),
                        (DB.XYZ(rx0, ry0, z_lvl), DB.XYZ(rx0, ry1, z_lvl)),
                        (DB.XYZ(rx1, ry0, z_lvl), DB.XYZ(rx1, ry1, z_lvl)),
                    ]
                    for p_a, p_b in cand_lines:
                        if p_a.DistanceTo(p_b) < 1e-4:
                            continue
                        mid_x = 0.5 * (p_a.X + p_b.X)
                        mid_y = 0.5 * (p_a.Y + p_b.Y)
                        if not point_in_polygon_2d(mid_x, mid_y, loop_pts):
                            continue

                        valid_pieces = subtract_existing_segments_2d(
                            p_a, p_b, all_protected_segments_2d, tol=0.03
                        )
                        for sub_a, sub_b in valid_pieces:
                            if sub_a.DistanceTo(sub_b) < 1e-3:
                                continue
                            s_key = (
                                round(min(sub_a.X, sub_b.X), 4),
                                round(min(sub_a.Y, sub_b.Y), 4),
                                round(max(sub_a.X, sub_b.X), 4),
                                round(max(sub_a.Y, sub_b.Y), 4),
                            )
                            if s_key in seen_sub_keys:
                                continue
                            seen_sub_keys.add(s_key)

                            try:
                                split_curve = DB.Line.CreateBound(sub_a, sub_b)
                                b_line = doc.Create.NewAreaBoundaryLine(sketch_plane, split_curve, area_view)
                                if b_line is not None and b_line.IsValidObject:
                                    area_view.SetElementOverrides(b_line.Id, split_ogs)
                                    all_protected_segments_2d.append(
                                        (sub_a.X, sub_a.Y, sub_b.X, sub_b.Y)
                                    )
                                    split_boundary_count += 1
                            except Exception:
                                pass

        for ar in initial_areas:
            if ar.IsValidObject:
                try:
                    doc.Delete(ar.Id)
                except Exception:
                    pass

        doc.Regenerate()

        placed_centers = []
        for (xmin, ymin, xmax, ymax) in target_rectangles:
            cx = 0.5 * (xmin + xmax)
            cy = 0.5 * (ymin + ymax)

            too_close = False
            for pcx, pcy in placed_centers:
                if math.hypot(cx - pcx, cy - pcy) < 0.05:
                    too_close = True
                    break
            if too_close:
                continue

            try:
                new_area = doc.Create.NewArea(area_view, DB.UV(cx, cy))
                if new_area is not None:
                    doc.Regenerate()
                    if getattr(new_area, "IsRedundant", False) or new_area.Area <= 1e-6:
                        doc.Delete(new_area.Id)
                    else:
                        placed_centers.append((cx, cy))
                        area_count += 1
            except Exception:
                pass

    if area_view is not None and area_view.IsValidObject and not doc.IsReadOnly:
        try:
            uidoc.RequestViewChange(area_view)
        except Exception:
            pass

    forms.alert(
        "Hoàn tất!\n"
        "- View Type (Area Scheme): {}\n"
        "- Area Plan: {}\n"
        "- Area Boundary ưu tiên (từ Floor Plan): {} (Lỗi/bỏ qua: {})\n"
        "- Area Boundary chia thêm (đã Override, không overlap): {}\n"
        "- Area đã đặt (tại tâm hình học): {}".format(
            chosen_scheme.Name,
            area_view.Name,
            boundary_count,
            failed_boundaries,
            split_boundary_count,
            area_count,
        ),
        title="Kết quả",
    )


if __name__ == "__main__":
    main()