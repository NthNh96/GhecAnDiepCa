# -*- coding: utf-8 -*-
__title__ = "Core\nCenterLine\nSection"
__doc__ = "Ve Detail Line tim lop Structure cho View Section, gop doan thang hang noi lien, trim/extend giao diem va chon Line Style."

import math
from Autodesk.Revit.DB import (
    BuiltInCategory,
    BuiltInParameter,
    FilteredElementCollector,
    GraphicsStyle,
    GraphicsStyleType,
    Line,
    LocationCurve,
    MaterialFunctionAssignment,
    Transaction,
    ViewType,
    Wall,
    XYZ,
)
from pyrevit import forms, revit, script

doc = revit.doc
logger = script.get_logger()

TOL_DIST = 1e-4       # feet (~0.03 mm) cho cung duong thang (khoang cach vuong goc)
TOL_ANGLE = 1e-4      # radian cho phep thang hang
JOIN_GAP_TOL = 0.5    # feet (~152 mm): gop cac doan thang hang cach nhau toi da
SNAP_TOL = 0.5        # feet (~152 mm): nguong toi da de trim/extend dau line ve giao diem


def get_line_styles(document):
    """Lay danh sach tat ca Line Style (GraphicsStyle cua cac subcategory thuoc OST_Lines)."""
    styles = {}
    lines_cat = document.Settings.Categories.get_Item(BuiltInCategory.OST_Lines)
    if lines_cat is not None:
        for subcat in lines_cat.SubCategories:
            gs = subcat.GetGraphicsStyle(GraphicsStyleType.Projection)
            if gs is not None and subcat.Name:
                styles[subcat.Name] = gs

    if not styles:
        target_parent_id = lines_cat.Id.IntegerValue if lines_cat else int(BuiltInCategory.OST_Lines)
        for gs in FilteredElementCollector(document).OfClass(GraphicsStyle):
            if gs.GraphicsStyleType == GraphicsStyleType.Projection:
                cat = gs.GraphicsStyleCategory
                if cat and cat.Parent and cat.Parent.Id.IntegerValue == target_parent_id and gs.Name:
                    styles[gs.Name] = gs

    return dict(sorted(styles.items(), key=lambda item: item[0].lower()))


def get_visible_walls_in_view(document, view):
    """Lay danh sach Wall hien thi thuc su trong view (loai tru Hide in View & Temporary Hide/Isolate)."""
    collector = (
        FilteredElementCollector(document, view.Id)
        .OfCategory(BuiltInCategory.OST_Walls)
        .WhereElementIsNotElementType()
    )

    visible_walls = []
    for el in collector:
        if not isinstance(el, Wall):
            continue
        if el.IsHidden(view):
            continue
        if el.get_BoundingBox(view) is None:
            continue
        visible_walls.append(el)
    return visible_walls


def get_structure_layer_offset_along_orientation(wall):
    """
    Tinh khoang cach (feet) doc theo huong wall.Orientation (huong ra mat Exterior)
    tu LocationCurve (tim tong chieu day tuong) toi tam lop Structure.
    """
    wall_type = wall.WallType
    cs = wall_type.GetCompoundStructure() if wall_type else None
    if cs is None:
        return 0.0

    layer_count = cs.LayerCount
    if layer_count <= 0:
        return 0.0

    cursor = 0.0
    layer_spans = []
    for i in range(layer_count):
        w = cs.GetLayerWidth(i)
        fn = cs.GetLayerFunction(i)
        layer_spans.append((cursor, cursor + w, fn))
        cursor += w

    total_width = cursor
    if total_width <= 1e-9:
        return 0.0

    wall_center_from_ext = 0.5 * total_width
    struct_spans = [sp for sp in layer_spans if sp[2] == MaterialFunctionAssignment.Structure]

    if struct_spans:
        s_start = min(sp[0] for sp in struct_spans)
        s_end = max(sp[1] for sp in struct_spans)
        target_from_ext = 0.5 * (s_start + s_end)
    else:
        try:
            c1 = cs.GetCoreBoundaryLayerIndex(True)
            c2 = cs.GetCoreBoundaryLayerIndex(False)
            if 0 <= c1 < layer_count and 0 <= c2 < layer_count:
                mid1 = 0.5 * (layer_spans[c1][0] + layer_spans[c1][1])
                mid2 = 0.5 * (layer_spans[c2][0] + layer_spans[c2][1])
                target_from_ext = 0.5 * (mid1 + mid2)
            else:
                target_from_ext = wall_center_from_ext
        except Exception:
            target_from_ext = wall_center_from_ext

    return target_from_ext - wall_center_from_ext


def get_wall_z_range(wall, view):
    """Lay cao do (z_min, z_max) cua tuong trong view."""
    bb = wall.get_BoundingBox(view)
    if bb is not None and (bb.Max.Z - bb.Min.Z) > TOL_DIST:
        return bb.Min.Z, bb.Max.Z

    bb_model = wall.get_BoundingBox(None)
    if bb_model is not None and (bb_model.Max.Z - bb_model.Min.Z) > TOL_DIST:
        return bb_model.Min.Z, bb_model.Max.Z

    loc = wall.Location
    z0 = loc.Curve.GetEndPoint(0).Z if isinstance(loc, LocationCurve) else 0.0
    h_param = wall.get_Parameter(BuiltInParameter.WALL_USER_HEIGHT_PARAM)
    h_val = h_param.AsDouble() if h_param else 0.0
    return z0, z0 + h_val


def project_point_to_view_plane(pt, view):
    """Chieu diem 3D len mat phang sketch plane cua Section view."""
    origin = view.Origin
    normal = view.ViewDirection.Normalize()
    vec = pt - origin
    dist_along_normal = vec.DotProduct(normal)
    return pt - normal.Multiply(dist_along_normal)


def intersect_xy_line_with_plane(p0, p1, plane_origin, plane_normal_xy):
    """
    Tim giao diem 3D cua doan thang [p0, p1] voi mat phang cat theo huong nam ngang plane_normal_xy.
    Tra ve (pt_hit, t_param) voi t_param in [0, 1] neu cat, nguoc lai None.
    """
    seg = p1 - p0
    denom = seg.X * plane_normal_xy.X + seg.Y * plane_normal_xy.Y
    if abs(denom) < 1e-9:
        return None
    diff = plane_origin - p0
    num = diff.X * plane_normal_xy.X + diff.Y * plane_normal_xy.Y
    t = num / denom
    if -1e-6 <= t <= 1.0 + 1e-6:
        t_clamped = max(0.0, min(1.0, t))
        return p0 + seg.Multiply(t_clamped), t_clamped
    return None


def get_wall_structure_line_in_section(wall, view):
    """
    Trich xuat Line tam lop Structure cua tuong trong View Section:
    - Neu tuong bi cat qua boi mat cat Section: tao line thang dung tu z_min den z_max tai giao diem tam Structure.
    - Neu tuong khong bi cat (nhin doc theo chieu dai): tao line ngang tai cao do giua tuong.
    """
    loc = wall.Location
    if not isinstance(loc, LocationCurve):
        return None

    curve = loc.Curve
    if not isinstance(curve, Line):
        return None

    p0 = curve.GetEndPoint(0)
    p1 = curve.GetEndPoint(1)

    offset_dist = get_structure_layer_offset_along_orientation(wall)
    if abs(offset_dist) > 1e-9:
        ori = wall.Orientation
        ori_xy = XYZ(ori.X, ori.Y, 0.0)
        if ori_xy.GetLength() > 1e-9:
            ext_dir = ori_xy.Normalize()
            shift_vec = -ext_dir.Multiply(offset_dist)
            p0 = p0 + shift_vec
            p1 = p1 + shift_vec

    z_min, z_max = get_wall_z_range(wall, view)
    if (z_max - z_min) <= TOL_DIST:
        return None

    v_dir = view.ViewDirection
    v_dir_xy = XYZ(v_dir.X, v_dir.Y, 0.0)
    if v_dir_xy.GetLength() <= 1e-9:
        return None
    v_dir_xy = v_dir_xy.Normalize()

    p0_xy = XYZ(p0.X, p0.Y, 0.0)
    p1_xy = XYZ(p1.X, p1.Y, 0.0)
    v_orig_xy = XYZ(view.Origin.X, view.Origin.Y, 0.0)

    hit = intersect_xy_line_with_plane(p0_xy, p1_xy, v_orig_xy, v_dir_xy)
    if hit is not None:
        pt_hit, _ = hit
        pt_bot = project_point_to_view_plane(XYZ(pt_hit.X, pt_hit.Y, z_min), view)
        pt_top = project_point_to_view_plane(XYZ(pt_hit.X, pt_hit.Y, z_max), view)
        if pt_bot.DistanceTo(pt_top) > TOL_DIST:
            return Line.CreateBound(pt_bot, pt_top)
        return None

    # Truong hop tuong khong cat ngang mat phang Section: lay line ngang tai cao do giua tuong
    z_mid = 0.5 * (z_min + z_max)
    pt_a = project_point_to_view_plane(XYZ(p0.X, p0.Y, z_mid), view)
    pt_b = project_point_to_view_plane(XYZ(p1.X, p1.Y, z_mid), view)
    if pt_a.DistanceTo(pt_b) > TOL_DIST:
        return Line.CreateBound(pt_a, pt_b)

    return None


def to_view_2d(pt, origin, right_dir, up_dir):
    """Chuyen diem 3D tren mat phang view ve toa do 2D (u, v) theo (RightDirection, UpDirection)."""
    rel = pt - origin
    return rel.DotProduct(right_dir), rel.DotProduct(up_dir)


def from_view_2d(u, v, origin, right_dir, up_dir):
    """Chuyen toa do 2D (u, v) cua view tro lai diem 3D tren mat phang view."""
    return origin + right_dir.Multiply(u) + up_dir.Multiply(v)


def canonical_dir_2d(du, dv):
    """Chuan hoa vector 2D ve huong xac dinh duy nhat de gop cac doan thang hang."""
    length = math.hypot(du, dv)
    if length < 1e-9:
        return 1.0, 0.0
    ux = du / length
    uy = dv / length
    if ux < -1e-7 or (abs(ux) <= 1e-7 and uy < 0.0):
        ux = -ux
        uy = -uy
    return ux, uy


def merge_collinear_connected_lines_2d(lines, origin, right_dir, up_dir):
    """Gop cac doan Line thang hang va noi lien nhau (hoac cach nhau trong JOIN_GAP_TOL) trong view 2D."""
    if not lines:
        return []

    segs_2d = []
    for ln in lines:
        u0, v0 = to_view_2d(ln.GetEndPoint(0), origin, right_dir, up_dir)
        u1, v1 = to_view_2d(ln.GetEndPoint(1), origin, right_dir, up_dir)
        if math.hypot(u1 - u0, v1 - v0) > TOL_DIST:
            segs_2d.append((u0, v0, u1, v1))

    groups = []
    for u0, v0, u1, v1 in segs_2d:
        c_ux, c_uy = canonical_dir_2d(u1 - u0, v1 - v0)
        matched_group = None

        for grp in groups:
            g_ux, g_uy = grp["dir"]
            dot = abs(c_ux * g_ux + c_uy * g_uy)
            if dot >= math.cos(TOL_ANGLE):
                ref_u, ref_v, _, _ = grp["segs"][0]
                du_p = u0 - ref_u
                dv_p = v0 - ref_v
                proj = du_p * g_ux + dv_p * g_uy
                perp_u = du_p - proj * g_ux
                perp_v = dv_p - proj * g_uy
                if math.hypot(perp_u, perp_v) <= TOL_DIST:
                    matched_group = grp
                    break

        if matched_group is not None:
            matched_group["segs"].append((u0, v0, u1, v1))
        else:
            groups.append({"dir": (c_ux, c_uy), "segs": [(u0, v0, u1, v1)]})

    merged_lines = []
    for grp in groups:
        ux, uy = grp["dir"]
        orig_u, orig_v, _, _ = grp["segs"][0]

        intervals = []
        for u0, v0, u1, v1 in grp["segs"]:
            s0 = (u0 - orig_u) * ux + (v0 - orig_v) * uy
            s1 = (u1 - orig_u) * ux + (v1 - orig_v) * uy
            intervals.append([min(s0, s1), max(s0, s1)])

        intervals.sort(key=lambda item: item[0])

        merged_intervals = [intervals[0][:]]
        for curr_min, curr_max in intervals[1:]:
            last = merged_intervals[-1]
            if curr_min <= last[1] + JOIN_GAP_TOL:
                if curr_max > last[1]:
                    last[1] = curr_max
            else:
                merged_intervals.append([curr_min, curr_max])

        for t_min, t_max in merged_intervals:
            su = orig_u + t_min * ux
            sv = orig_v + t_min * uy
            eu = orig_u + t_max * ux
            ev = orig_v + t_max * uy
            if math.hypot(eu - su, ev - sv) > TOL_DIST:
                p_start = from_view_2d(su, sv, origin, right_dir, up_dir)
                p_end = from_view_2d(eu, ev, origin, right_dir, up_dir)
                merged_lines.append(Line.CreateBound(p_start, p_end))

    return merged_lines


def intersect_infinite_2d(au, av, du, dv, bu, bv, dbu, dbv):
    """Giao diem 2 duong thang vo han trong he toa do (u, v)."""
    denom = du * dbv - dv * dbu
    if abs(denom) < 1e-9:
        return None
    diff_u = bu - au
    diff_v = bv - av
    t = (diff_u * dbv - diff_v * dbu) / denom
    s = (diff_u * dv - diff_v * du) / denom
    return au + t * du, av + t * dv, t, s


def trim_and_extend_intersections_2d(lines, origin, right_dir, up_dir):
    """Trim / extend cac dau line giao nhau trong mat phang Section 2D."""
    if len(lines) < 2:
        return lines

    segments = []
    for ln in lines:
        au, av = to_view_2d(ln.GetEndPoint(0), origin, right_dir, up_dir)
        bu, bv = to_view_2d(ln.GetEndPoint(1), origin, right_dir, up_dir)
        seg_len = math.hypot(bu - au, bv - av)
        if seg_len <= TOL_DIST:
            continue
        du = (bu - au) / seg_len
        dv = (bv - av) / seg_len
        segments.append({"au": au, "av": av, "bu": bu, "bv": bv, "du": du, "dv": dv, "len": seg_len})

    for i, s1 in enumerate(segments):
        best_a = None
        best_b = None

        for j, s2 in enumerate(segments):
            if i == j:
                continue

            res = intersect_infinite_2d(
                s1["au"], s1["av"], s1["du"], s1["dv"],
                s2["au"], s2["av"], s2["du"], s2["dv"]
            )
            if res is None:
                continue

            iu, iv, t_on_1, s_on_2 = res
            if s_on_2 < -SNAP_TOL or s_on_2 > s2["len"] + SNAP_TOL:
                continue

            dist_a = abs(t_on_1)
            if dist_a <= SNAP_TOL:
                if best_a is None or dist_a < best_a[0]:
                    best_a = (dist_a, (iu, iv))

            dist_b = abs(t_on_1 - s1["len"])
            if dist_b <= SNAP_TOL:
                if best_b is None or dist_b < best_b[0]:
                    best_b = (dist_b, (iu, iv))

        if best_a is not None:
            s1["au"], s1["av"] = best_a[1]
        if best_b is not None:
            s1["bu"], s1["bv"] = best_b[1]

    result_lines = []
    for seg in segments:
        if math.hypot(seg["bu"] - seg["au"], seg["bv"] - seg["av"]) > TOL_DIST:
            p_a = from_view_2d(seg["au"], seg["av"], origin, right_dir, up_dir)
            p_b = from_view_2d(seg["bu"], seg["bv"], origin, right_dir, up_dir)
            result_lines.append(Line.CreateBound(p_a, p_b))

    return result_lines


def main():
    active_view = doc.ActiveView
    if active_view is None:
        forms.alert("Khong tim thay Active View.", exitscript=True)

    if active_view.ViewType != ViewType.Section:
        forms.alert("Tool nay danh cho View Section. Hay mo mot Section view roi chay lai.", exitscript=True)

    line_styles = get_line_styles(doc)
    if not line_styles:
        forms.alert("Khong tim thay Line Style nao trong project.", exitscript=True)

    selected_style_name = forms.SelectFromList.show(
        list(line_styles.keys()),
        title="Core CenterLine (Section) - Chon Line Style",
        button_name="Chon & Ve",
        multiselect=False,
    )
    if not selected_style_name:
        script.exit()

    chosen_style = line_styles[selected_style_name]

    visible_walls = get_visible_walls_in_view(doc, active_view)
    if not visible_walls:
        forms.alert("Khong co tuong nao hien thi trong Section view hien tai.", exitscript=True)

    raw_lines = []
    for wall in visible_walls:
        ln = get_wall_structure_line_in_section(wall, active_view)
        if ln is not None:
            raw_lines.append(ln)

    if not raw_lines:
        forms.alert("Khong trich xuat duoc line tim Structure nao trong Section view.", exitscript=True)

    origin = active_view.Origin
    right_dir = active_view.RightDirection.Normalize()
    up_dir = active_view.UpDirection.Normalize()

    merged_lines = merge_collinear_connected_lines_2d(raw_lines, origin, right_dir, up_dir)
    final_lines = trim_and_extend_intersections_2d(merged_lines, origin, right_dir, up_dir)

    created_count = 0
    t = Transaction(doc, "Draw Core CenterLines in Section")
    t.Start()
    try:
        for ln in final_lines:
            detail_curve = doc.Create.NewDetailCurve(active_view, ln)
            if detail_curve is not None:
                try:
                    detail_curve.LineStyle = chosen_style
                except Exception as ex:
                    logger.debug("Khong gan duoc LineStyle {}: {}".format(selected_style_name, ex))
                created_count += 1
        t.Commit()
    except Exception as ex:
        if t.HasStarted():
            t.RollBack()
        forms.alert("Loi khi ve Detail Line trong Section: {}".format(ex), exitscript=True)

    forms.alert(
        "Hoan tat!\n- View: {}\n- Tuong hien thi: {}\n- Detail Line da ve: {}\n- Line Style: {}".format(
            active_view.Name, len(visible_walls), created_count, selected_style_name
        )
    )


if __name__ == "__main__":
    main()