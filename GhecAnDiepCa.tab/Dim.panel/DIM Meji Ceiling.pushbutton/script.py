# -*- coding: utf-8 -*-
__title__ = "DIM Meji\nCeiling"
__doc__ = "Dat ky hieu chia tran vao tam hinh chu nhat lon nhat cua tran va tu dong dim vao mep bien tran."

import math
from System.Collections.Generic import List
from Autodesk.Revit.DB import (
    FilteredElementCollector,
    BuiltInCategory,
    BuiltInParameter,
    ViewType,
    ElementId,
    FillPatternElement,
    FamilySymbol,
    ReferenceArray,
    Options,
    Solid,
    PlanarFace,
    XYZ,
    Line,
    Transaction
)
from pyrevit import revit, forms, script

doc = revit.doc
active_view = doc.ActiveView
output = script.get_output()

TARGET_FAMILY_NAME = u"d注釈_記号_図面_天井割付"
TARGET_TYPE_NAME = u"4方向"


def is_valid_id(elem_id):
    if not elem_id or elem_id == ElementId.InvalidElementId:
        return False
    try:
        return elem_id.Value > 0
    except AttributeError:
        return elem_id.IntegerValue > 0


def is_90_deg_crosshatch(ceiling):
    """Kiem tra tran co vat lieu chua hatch luoi dan nhau 90 do khong."""
    mat_ids = ceiling.GetMaterialIds(False)
    for mat_id in mat_ids:
        mat = doc.GetElement(mat_id)
        if not mat:
            continue
        for pat_id in [mat.SurfaceForegroundPatternId, mat.SurfaceBackgroundPatternId]:
            if is_valid_id(pat_id):
                pat_elem = doc.GetElement(pat_id)
                if isinstance(pat_elem, FillPatternElement):
                    grids = pat_elem.GetFillPattern().GetFillGrids()
                    if grids and len(grids) >= 2:
                        angle_diff = abs(grids[0].Angle - grids[1].Angle)
                        if abs(angle_diff - (math.pi / 2.0)) < 1e-3 or abs(angle_diff - (3.0 * math.pi / 2.0)) < 1e-3:
                            return True
    return False


def get_target_family_symbol():
    """Tim FamilySymbol d注釈_記号_図面_天井割付 - 4方向 trong du an."""
    symbols = FilteredElementCollector(doc).OfClass(FamilySymbol).OfCategory(BuiltInCategory.OST_GenericAnnotation)
    for sym in symbols:
        fam_name = sym.Family.Name
        type_param = sym.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
        type_name = type_param.AsString() if type_param else ""
        if fam_name == TARGET_FAMILY_NAME and type_name == TARGET_TYPE_NAME:
            return sym
    return None


def get_ceiling_bottom_face(ceiling):
    """Trich xuat mat day ngang thap nhat cua Solid chinh thuoc Ceiling."""
    opt = Options()
    opt.ComputeReferences = True
    opt.IncludeNonVisibleObjects = False
    geom_elem = ceiling.get_Geometry(opt)
    if not geom_elem:
        return None

    main_solid = None
    max_vol = -1.0
    for geom_obj in geom_elem:
        if isinstance(geom_obj, Solid) and geom_obj.Volume > max_vol:
            max_vol = geom_obj.Volume
            main_solid = geom_obj

    if not main_solid:
        return None

    bottom_face = None
    min_z = float("inf")
    for face in main_solid.Faces:
        if isinstance(face, PlanarFace) and abs(face.FaceNormal.Z) > 0.99:
            if face.Origin.Z < min_z:
                min_z = face.Origin.Z
                bottom_face = face

    return bottom_face


def point_in_polygon_2d(x, y, poly):
    """Kiem tra diem (x, y) co nam trong da giac 2D khong (Ray Casting)."""
    inside = False
    n = len(poly)
    p1x, p1y = poly[0]
    for i in range(1, n + 1):
        p2x, p2y = poly[i % n]
        if y > min(p1y, p2y):
            if y <= max(p1y, p2y):
                if x <= max(p1x, p2x):
                    if p1y != p2y:
                        xinters = (y - p1y) * (p2x - p1x) / (p2y - p1y) + p1x
                    if p1x == p2x or x <= xinters:
                        inside = not inside
        p1x, p1y = p2x, p2y
    return inside


def find_largest_inscribed_rectangle_center(bottom_face, right_dir, up_dir):
    """Tim tam hinh chu nhat noi tiep lon nhat ben trong mat day tran (he toa do View)."""
    edge_loops = bottom_face.EdgeLoops
    if edge_loops.IsEmpty:
        return None

    outer_loop = None
    max_len = -1.0
    for loop in edge_loops:
        length = sum(edge.ApproximateLength for edge in loop)
        if length > max_len:
            max_len = length
            outer_loop = loop

    if not outer_loop:
        return None

    poly_uv = []
    for edge in outer_loop:
        pts = edge.Tessellate()
        for pt in pts[:-1]:
            u = pt.DotProduct(right_dir)
            v = pt.DotProduct(up_dir)
            poly_uv.append((u, v))

    if len(poly_uv) < 3:
        return None

    us = sorted(list(set(round(p[0], 4) for p in poly_uv)))
    vs = sorted(list(set(round(p[1], 4) for p in poly_uv)))

    if len(us) < 2 or len(vs) < 2:
        return None

    num_cols = len(us) - 1
    num_rows = len(vs) - 1

    heights = [0.0] * num_cols
    best_area = -1.0
    best_rect = None

    for r in range(num_rows):
        v_mid = 0.5 * (vs[r] + vs[r + 1])
        row_h = vs[r + 1] - vs[r]

        for c in range(num_cols):
            u_mid = 0.5 * (us[c] + us[c + 1])
            if point_in_polygon_2d(u_mid, v_mid, poly_uv):
                heights[c] += row_h
            else:
                heights[c] = 0.0

        for c1 in range(num_cols):
            if heights[c1] <= 0.0:
                continue
            min_h = heights[c1]
            for c2 in range(c1, num_cols):
                if heights[c2] <= 0.0:
                    break
                if heights[c2] < min_h:
                    min_h = heights[c2]
                width = us[c2 + 1] - us[c1]
                area = width * min_h
                if area > best_area:
                    best_area = area
                    u_min = us[c1]
                    u_max = us[c2 + 1]
                    v_max = vs[r + 1]
                    v_min = v_max - min_h
                    best_rect = (u_min, u_max, v_min, v_max)

    if not best_rect:
        return None

    center_u = 0.5 * (best_rect[0] + best_rect[1])
    center_v = 0.5 * (best_rect[2] + best_rect[3])

    center_xyz = (right_dir * center_u) + (up_dir * center_v)
    return XYZ(center_xyz.X, center_xyz.Y, 0.0)


def find_boundary_edge_references(bottom_face, center_pt, right_dir, up_dir):
    """
    Tim Reference cua 4 canh bien (Trai, Phai, Tren, Duoi) tu EdgeLoops cua mat day tran.
    - Canh dung (doc theo up_dir) dung cho Dim ngang (Trai <-> Tam <-> Phai)
    - Canh ngang (doc theo right_dir) dung cho Dim doc (Duoi <-> Tam <-> Tren)
    """
    c_u = center_pt.DotProduct(right_dir)
    c_v = center_pt.DotProduct(up_dir)

    left_ref, right_ref, up_ref, down_ref = None, None, None, None
    min_dist_left = float("inf")
    min_dist_right = float("inf")
    min_dist_up = float("inf")
    min_dist_down = float("inf")

    for loop in bottom_face.EdgeLoops:
        for edge in loop:
            if not edge.Reference:
                continue
            pts = edge.Tessellate()
            if len(pts) < 2:
                continue

            us = [p.DotProduct(right_dir) for p in pts]
            vs = [p.DotProduct(up_dir) for p in pts]
            u_min, u_max = min(us), max(us)
            v_min, v_max = min(vs), max(vs)

            du = u_max - u_min
            dv = v_max - v_min

            # Canh thang dung (chay theo phuong up_dir) -> mep bien Trai hoac Phai
            if dv > du and du < 1e-4:
                if (v_min - 1e-3) <= c_v <= (v_max + 1e-3):
                    edge_u = 0.5 * (u_min + u_max)
                    if edge_u < c_u - 1e-3:
                        dist = c_u - edge_u
                        if dist < min_dist_left:
                            min_dist_left = dist
                            left_ref = edge.Reference
                    elif edge_u > c_u + 1e-3:
                        dist = edge_u - c_u
                        if dist < min_dist_right:
                            min_dist_right = dist
                            right_ref = edge.Reference

            # Canh nam ngang (chay theo phuong right_dir) -> mep bien Tren hoac Duoi
            elif du > dv and dv < 1e-4:
                if (u_min - 1e-3) <= c_u <= (u_max + 1e-3):
                    edge_v = 0.5 * (v_min + v_max)
                    if edge_v > c_v + 1e-3:
                        dist = edge_v - c_v
                        if dist < min_dist_up:
                            min_dist_up = dist
                            up_ref = edge.Reference
                    elif edge_v < c_v - 1e-3:
                        dist = c_v - edge_v
                        if dist < min_dist_down:
                            min_dist_down = dist
                            down_ref = edge.Reference

    return left_ref, right_ref, up_ref, down_ref


def create_center_axis_references(center_pt, right_dir, up_dir):
    """Tao 2 DetailCurve ngan qua tam Family de lay Reference truc doc va truc ngang."""
    half_len = 0.1
    vert_axis_line = Line.CreateBound(center_pt - up_dir * half_len, center_pt + up_dir * half_len)
    horiz_axis_line = Line.CreateBound(center_pt - right_dir * half_len, center_pt + right_dir * half_len)

    vert_curve = doc.Create.NewDetailCurve(active_view, vert_axis_line)
    horiz_curve = doc.Create.NewDetailCurve(active_view, horiz_axis_line)
    doc.Regenerate()

    ref_vert_axis = vert_curve.GeometryCurve.Reference
    ref_horiz_axis = horiz_curve.GeometryCurve.Reference

    return ref_vert_axis, ref_horiz_axis, [vert_curve.Id, horiz_curve.Id]


def main():
    if active_view.ViewType != ViewType.CeilingPlan:
        forms.alert(u"Vui lòng mở mặt bằng trần (Reflected Ceiling Plan) trước khi chạy tool!", exitscript=True)

    symbol = get_target_family_symbol()
    if not symbol:
        forms.alert(
            u"Không tìm thấy Family '{}' - Type '{}' trong dự án.\nVui lòng Load Family vào dự án trước!".format(
                TARGET_FAMILY_NAME, TARGET_TYPE_NAME
            ),
            exitscript=True
        )

    ceilings = (
        FilteredElementCollector(doc, active_view.Id)
        .OfCategory(BuiltInCategory.OST_Ceilings)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    target_ceilings = [c for c in ceilings if is_90_deg_crosshatch(c)]

    if not target_ceilings:
        forms.alert(u"Không tìm thấy trần nào có hatch vật liệu đan nhau 90 độ trong view hiện tại!", exitscript=True)

    right_dir = active_view.RightDirection
    up_dir = active_view.UpDirection

    created_count = 0
    dim_count = 0
    temp_curve_ids = []

    with Transaction(doc, "DIM Meji Ceiling") as t:
        t.Start()

        if not symbol.IsActive:
            symbol.Activate()
            doc.Regenerate()

        for ceiling in target_ceilings:
            bottom_face = get_ceiling_bottom_face(ceiling)
            if not bottom_face:
                output.print_md(u"- Bỏ qua trần ID `{}`: không đọc được mặt đáy.".format(ceiling.Id))
                continue

            center_pt = find_largest_inscribed_rectangle_center(bottom_face, right_dir, up_dir)
            if not center_pt:
                output.print_md(u"- Bỏ qua trần ID `{}`: không tìm được tâm hình chữ nhật lớn nhất.".format(ceiling.Id))
                continue

            doc.Create.NewFamilyInstance(center_pt, symbol, active_view)
            doc.Regenerate()

            ref_vert_axis, ref_horiz_axis, c_ids = create_center_axis_references(center_pt, right_dir, up_dir)
            temp_curve_ids.extend(c_ids)

            ref_left, ref_right, ref_up, ref_down = find_boundary_edge_references(
                bottom_face, center_pt, right_dir, up_dir
            )

            # Dim ngang lien tuc: Mep trai <-> Truc tam Family <-> Mep phai
            if ref_left and ref_right and ref_vert_axis:
                try:
                    ref_array_horiz = ReferenceArray()
                    ref_array_horiz.Append(ref_left)
                    ref_array_horiz.Append(ref_vert_axis)
                    ref_array_horiz.Append(ref_right)

                    offset_y = 2.0 * (active_view.Scale / 100.0)
                    dim_pt_horiz = center_pt + (up_dir * offset_y)
                    dim_line_horiz = Line.CreateUnbound(dim_pt_horiz, right_dir)
                    doc.Create.NewDimension(active_view, dim_line_horiz, ref_array_horiz)
                    dim_count += 1
                except Exception as ex:
                    output.print_md(u"- Lỗi Dim ngang trần ID `{}`: {}".format(ceiling.Id, str(ex)))

            # Dim doc lien tuc: Mep duoi <-> Truc tam Family <-> Mep tren
            if ref_up and ref_down and ref_horiz_axis:
                try:
                    ref_array_vert = ReferenceArray()
                    ref_array_vert.Append(ref_down)
                    ref_array_vert.Append(ref_horiz_axis)
                    ref_array_vert.Append(ref_up)

                    offset_x = 2.0 * (active_view.Scale / 100.0)
                    dim_pt_vert = center_pt + (right_dir * offset_x)
                    dim_line_vert = Line.CreateUnbound(dim_pt_vert, up_dir)
                    doc.Create.NewDimension(active_view, dim_line_vert, ref_array_vert)
                    dim_count += 1
                except Exception as ex:
                    output.print_md(u"- Lỗi Dim dọc trần ID `{}`: {}".format(ceiling.Id, str(ex)))

            created_count += 1

        id_collection = List[ElementId]()
        for eid in temp_curve_ids:
            if doc.GetElement(eid) is not None:
                id_collection.Add(eid)
        if id_collection.Count > 0:
            doc.Delete(id_collection)

        t.Commit()

    forms.alert(
        u"Hoàn tất!\n- Đã đặt Family cho {} trần.\n- Đã tạo {} chuỗi Dim mép biên trần.".format(
            created_count, dim_count
        )
    )


if __name__ == "__main__":
    main()