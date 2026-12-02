# -*- coding: utf-8 -*-
__title__ = "Core\nCenterLine\n(Plan)"
__doc__ = "Ve Detail Line trung tam lop Structure, gop doan thang hang noi lien (ke ca Disallow Join), trim/extend giao diem va chon Line Style."

import math
from Autodesk.Revit.DB import (
    BuiltInCategory,
    FilteredElementCollector,
    GraphicsStyle,
    GraphicsStyleType,
    Line,
    LocationCurve,
    MaterialFunctionAssignment,
    Transaction,
    Wall,
    XYZ,
)
from pyrevit import forms, revit, script

doc = revit.doc
logger = script.get_logger()

TOL_DIST = 1e-4       # feet (~0.03 mm) cho cung duong thang (khoang cach vuong goc)
TOL_ANGLE = 1e-5      # radian cho phep thang hang
JOIN_GAP_TOL = 0.5    # feet (~152 mm): gop cac doan thang hang cach nhau toi da do Disallow Join / giao tuong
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


def get_wall_structure_centerline(wall, view):
    """Tra ve Line tai dung tam lop Structure cua tuong trong view."""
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

    z_val = p0.Z
    try:
        if view.GenLevel is not None:
            z_val = view.GenLevel.Elevation
    except Exception:
        pass

    p0_flat = XYZ(p0.X, p0.Y, z_val)
    p1_flat = XYZ(p1.X, p1.Y, z_val)

    if p0_flat.DistanceTo(p1_flat) < TOL_DIST:
        return None

    return Line.CreateBound(p0_flat, p1_flat)


def canonical_direction(vec):
    """Chuan hoa vector huong 2D de gop cac doan thang hang."""
    v = XYZ(vec.X, vec.Y, 0.0)
    if v.GetLength() < 1e-9:
        return XYZ(1.0, 0.0, 0.0)
    v = v.Normalize()
    if v.X < -1e-7 or (abs(v.X) <= 1e-7 and v.Y < 0.0):
        v = -v
    return v


def merge_collinear_connected_lines(lines):
    """
    Gop cac doan Line thang hang tren cung 1 duong truc va noi lien nhau
    (bao gom ca truong hop dau tuong bi Disallow Join hoac ho ngan trong JOIN_GAP_TOL).
    """
    if not lines:
        return []

    groups = []
    for ln in lines:
        c_dir = canonical_direction(ln.Direction)
        matched_group = None

        for grp in groups:
            g_dir = grp["dir"]
            if abs(c_dir.DotProduct(g_dir)) >= math.cos(TOL_ANGLE):
                ref_p = grp["lines"][0].GetEndPoint(0)
                test_p = ln.GetEndPoint(0)
                diff = test_p - ref_p
                perp = diff - g_dir.Multiply(diff.DotProduct(g_dir))
                perp_2d = XYZ(perp.X, perp.Y, 0.0)
                if perp_2d.GetLength() <= TOL_DIST:
                    matched_group = grp
                    break

        if matched_group is not None:
            matched_group["lines"].append(ln)
        else:
            groups.append({"dir": c_dir, "lines": [ln]})

    merged_lines = []
    for grp in groups:
        u = grp["dir"]
        origin = grp["lines"][0].GetEndPoint(0)
        z_coord = origin.Z

        intervals = []
        for ln in grp["lines"]:
            s0 = (ln.GetEndPoint(0) - origin).DotProduct(u)
            s1 = (ln.GetEndPoint(1) - origin).DotProduct(u)
            intervals.append([min(s0, s1), max(s0, s1)])

        intervals.sort(key=lambda item: item[0])

        merged_intervals = [intervals[0][:]]
        for curr_min, curr_max in intervals[1:]:
            last = merged_intervals[-1]
            # Cho phep noi lien ca khi co khoang ho nho do Disallow Join (trong JOIN_GAP_TOL)
            if curr_min <= last[1] + JOIN_GAP_TOL:
                if curr_max > last[1]:
                    last[1] = curr_max
            else:
                merged_intervals.append([curr_min, curr_max])

        for t_min, t_max in merged_intervals:
            p_start = origin + u.Multiply(t_min)
            p_end = origin + u.Multiply(t_max)
            p_start = XYZ(p_start.X, p_start.Y, z_coord)
            p_end = XYZ(p_end.X, p_end.Y, z_coord)
            if p_start.DistanceTo(p_end) > TOL_DIST:
                merged_lines.append(Line.CreateBound(p_start, p_end))

    return merged_lines


def intersect_infinite_lines_2d(p1, d1, p2, d2):
    """Tim giao diem 2D cua 2 duong thang vo han (p1 + t*d1) va (p2 + s*d2)."""
    denom = d1.X * d2.Y - d1.Y * d2.X
    if abs(denom) < 1e-9:
        return None

    dx = p2.X - p1.X
    dy = p2.Y - p1.Y
    t = (dx * d2.Y - dy * d2.X) / denom
    s = (dx * d1.Y - dy * d1.X) / denom

    ix = p1.X + t * d1.X
    iy = p1.Y + t * d1.Y
    return XYZ(ix, iy, p1.Z), t, s


def trim_and_extend_intersections(lines):
    """
    Chinh cac dau line giao nhau:
    - Neu dau line loi qua giao diem (trong nguong SNAP_TOL) -> cat (trim) ve giao diem.
    - Neu dau line thieu chua toi giao diem (trong nguong SNAP_TOL) -> keo dai (extend) toi giao diem.
    """
    if len(lines) < 2:
        return lines

    segments = []
    for ln in lines:
        a = ln.GetEndPoint(0)
        b = ln.GetEndPoint(1)
        seg_vec = b - a
        seg_len = seg_vec.GetLength()
        if seg_len <= TOL_DIST:
            continue
        u = XYZ(seg_vec.X / seg_len, seg_vec.Y / seg_len, 0.0)
        segments.append({"a": a, "b": b, "u": u, "len": seg_len, "z": a.Z})

    for i, s1 in enumerate(segments):
        p1_a = s1["a"]
        p1_b = s1["b"]
        d1 = s1["u"]
        len1 = s1["len"]

        best_a = None
        best_b = None

        for j, s2 in enumerate(segments):
            if i == j:
                continue

            res = intersect_infinite_lines_2d(p1_a, d1, s2["a"], s2["u"])
            if res is None:
                continue

            pt_int, t_on_1, s_on_2 = res
            pt_2d = XYZ(pt_int.X, pt_int.Y, s1["z"])

            if s_on_2 < -SNAP_TOL or s_on_2 > s2["len"] + SNAP_TOL:
                continue

            dist_a = abs(t_on_1)
            if dist_a <= SNAP_TOL:
                if best_a is None or dist_a < best_a[0]:
                    best_a = (dist_a, pt_2d)

            dist_b = abs(t_on_1 - len1)
            if dist_b <= SNAP_TOL:
                if best_b is None or dist_b < best_b[0]:
                    best_b = (dist_b, pt_2d)

        if best_a is not None:
            s1["a"] = best_a[1]
        if best_b is not None:
            s1["b"] = best_b[1]

    result_lines = []
    for seg in segments:
        if seg["a"].DistanceTo(seg["b"]) > TOL_DIST:
            result_lines.append(Line.CreateBound(seg["a"], seg["b"]))

    return result_lines


def main():
    active_view = doc.ActiveView
    if active_view is None:
        forms.alert("Khong tim thay Active View.", exitscript=True)

    line_styles = get_line_styles(doc)
    if not line_styles:
        forms.alert("Khong tim thay Line Style nao trong project.", exitscript=True)

    selected_style_name = forms.SelectFromList.show(
        list(line_styles.keys()),
        title="Structure CenterLine - Chon Line Style",
        button_name="Chon & Ve",
        multiselect=False,
    )
    if not selected_style_name:
        script.exit()

    chosen_style = line_styles[selected_style_name]

    visible_walls = get_visible_walls_in_view(doc, active_view)
    if not visible_walls:
        forms.alert("Khong co tuong nao hien thi trong view hien tai.", exitscript=True)

    raw_centerlines = []
    for wall in visible_walls:
        cl = get_wall_structure_centerline(wall, active_view)
        if cl is not None:
            raw_centerlines.append(cl)

    if not raw_centerlines:
        forms.alert("Khong trich xuat duoc line tim Structure nao tu cac tuong hien thi.", exitscript=True)

    merged_lines = merge_collinear_connected_lines(raw_centerlines)
    final_lines = trim_and_extend_intersections(merged_lines)

    created_count = 0
    t = Transaction(doc, "Draw Structure CenterLines")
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
        forms.alert("Loi khi ve Detail Line: {}".format(ex), exitscript=True)

    forms.alert(
        "Hoan tat!\n- Tuong hien thi: {}\n- Detail Line da ve: {}\n- Line Style: {}".format(
            len(visible_walls), created_count, selected_style_name
        )
    )


if __name__ == "__main__":
    main()