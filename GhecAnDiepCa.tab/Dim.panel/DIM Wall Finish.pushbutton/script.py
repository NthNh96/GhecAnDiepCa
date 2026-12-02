# -*- coding: utf-8 -*-
from System.Collections.Generic import List

from Autodesk.Revit.DB import (
    Color,
    DatumExtentType,
    ElementId,
    FillPatternElement,
    FillPatternTarget,
    FilteredElementCollector,
    Grid,
    HostObjectUtils,
    Line,
    LocationCurve,
    OverrideGraphicSettings,
    Reference,
    ReferenceArray,
    ShellLayerType,
    Transaction,
    ViewPlan,
    ViewSection,
    ViewType,
    Wall,
    XYZ,
)
from Autodesk.Revit.Exceptions import OperationCanceledException
from pyrevit import forms, revit, script

doc = revit.doc
uidoc = revit.uidoc
active_view = doc.ActiveView
output = script.get_output()


def is_supported_view(view):
    """Kiểm tra view hiện tại là Floor/Structural Plan hoặc Section."""
    if isinstance(view, ViewPlan):
        return True
    if isinstance(view, ViewSection) and view.ViewType == ViewType.Section:
        return True
    return False


def get_solid_fill_pattern_id(document):
    """Tìm FillPatternElement dạng Solid Fill (ưu tiên Drafting, fallback Model)."""
    drafting_solid = ElementId.InvalidElementId
    model_solid = ElementId.InvalidElementId

    for fp in FilteredElementCollector(document).OfClass(FillPatternElement):
        pattern = fp.GetFillPattern()
        if pattern is not None and pattern.IsSolidFill:
            if pattern.Target == FillPatternTarget.Drafting and drafting_solid == ElementId.InvalidElementId:
                drafting_solid = fp.Id
            elif pattern.Target == FillPatternTarget.Model and model_solid == ElementId.InvalidElementId:
                model_solid = fp.Id

    if drafting_solid != ElementId.InvalidElementId:
        return drafting_solid
    return model_solid


def build_selection_override(document):
    """Tạo OverrideGraphicSettings màu RGB(0, 59, 189) giống Selection mặc định."""
    ogs = OverrideGraphicSettings()
    sel_color = Color(0, 59, 189)
    solid_id = get_solid_fill_pattern_id(document)

    try:
        ogs.SetProjectionLineColor(sel_color)
    except Exception:
        pass

    try:
        ogs.SetCutLineColor(sel_color)
    except Exception:
        pass

    if solid_id != ElementId.InvalidElementId:
        try:
            ogs.SetSurfaceForegroundPatternId(solid_id)
            ogs.SetSurfaceForegroundPatternColor(sel_color)
        except Exception:
            pass
        try:
            ogs.SetCutForegroundPatternId(solid_id)
            ogs.SetCutForegroundPatternColor(sel_color)
        except Exception:
            pass

    try:
        ogs.SetSurfaceTransparency(50)
    except Exception:
        pass

    return ogs


def set_revit_selection(elem_ids):
    """Đồng bộ danh sách ElementId vào Selection của Revit."""
    net_ids = List[ElementId]()
    for eid in elem_ids:
        if eid is not None and eid != ElementId.InvalidElementId:
            net_ids.Add(eid)
    try:
        uidoc.Selection.SetElementIds(net_ids)
    except Exception:
        pass


def apply_highlights(view, active_ids, ogs):
    """Bật highlight cho toàn bộ tường đang được chọn."""
    if not active_ids:
        return
    with Transaction(doc, "Highlight Selected Walls") as t:
        t.Start()
        for wid in active_ids:
            try:
                view.SetElementOverrides(wid, ogs)
            except Exception:
                pass
        t.Commit()

    set_revit_selection(active_ids)

    try:
        uidoc.RefreshActiveView()
    except Exception:
        pass


def clear_all_highlights(view, tracked_ids, clear_ogs):
    """Xóa toàn bộ override và selection tạm thời khi kết thúc lệnh."""
    set_revit_selection([])
    if not tracked_ids:
        return
    with Transaction(doc, "Clear Wall Highlight") as t:
        t.Start()
        for wid in tracked_ids:
            try:
                view.SetElementOverrides(wid, clear_ogs)
            except Exception:
                pass
        t.Commit()

    try:
        uidoc.RefreshActiveView()
    except Exception:
        pass


def pick_walls_by_rectangle(view, ogs):
    """
    Quét vùng rectangle chọn tường (cộng dồn từng lần quét):
    - Kéo chuột quét vùng rồi thả chuột để thêm tường và bật highlight.
    - Nhấn Esc để kết thúc chọn và chạy Dim.
    """
    selected_ids = []
    existing_set = set()

    while True:
        prompt = (
            "Quet vung chon tuong (Dang chon: {} tuong) | Nhan Esc de chay Dim"
        ).format(len(selected_ids))

        try:
            picked_elems = uidoc.Selection.PickElementsByRectangle(prompt)
        except OperationCanceledException:
            break

        if not picked_elems:
            continue

        newly_added = []
        for e in picked_elems:
            if isinstance(e, Wall):
                wid = e.Id
                if wid.IntegerValue not in existing_set:
                    existing_set.add(wid.IntegerValue)
                    selected_ids.append(wid)
                    newly_added.append(wid)

        if newly_added:
            apply_highlights(view, selected_ids, ogs)

    walls = [doc.GetElement(wid) for wid in selected_ids if isinstance(doc.GetElement(wid), Wall)]
    return walls, selected_ids


def get_grid_line_in_view(grid, view):
    """Lấy đường thẳng đại diện của Grid (ưu tiên curve trong view, fallback curve gốc)."""
    try:
        curves = grid.GetCurvesInView(DatumExtentType.ViewSpecific, view)
        if curves and curves.Count > 0 and isinstance(curves[0], Line):
            return curves[0]
    except Exception:
        pass

    if isinstance(grid.Curve, Line):
        return grid.Curve
    return None


def get_finish_face_and_ref(wall):
    """Lấy (Face, Reference) của mặt lớp hoàn thiện ngoài (ưu tiên Exterior, fallback Interior)."""
    for layer_type in (ShellLayerType.Exterior, ShellLayerType.Interior):
        refs = HostObjectUtils.GetSideFaces(wall, layer_type)
        if refs:
            for r in refs:
                geo_obj = wall.GetGeometryObjectFromReference(r)
                if geo_obj is not None:
                    return geo_obj, r
    return None, None


def get_wall_mid_point(wall, wall_line, view):
    """Lấy điểm giữa đoạn tường phù hợp với ViewPlan hoặc ViewSection."""
    mid = wall_line.Evaluate(0.5, True)
    bb = None
    try:
        bb = wall.get_BoundingBox(view)
    except Exception:
        bb = None
    if bb is None:
        try:
            bb = wall.get_BoundingBox(None)
        except Exception:
            bb = None

    if isinstance(view, ViewSection) and bb is not None:
        mid_z = 0.5 * (bb.Min.Z + bb.Max.Z)
        return XYZ(mid.X, mid.Y, mid_z)

    return mid


def project_point_onto_plane(pt, plane_origin, plane_normal):
    """Chiếu vuông góc điểm pt lên mặt phẳng xác định bởi origin và normal."""
    vec = pt - plane_origin
    dist = vec.DotProduct(plane_normal)
    return pt - plane_normal.Multiply(dist)


def find_nearest_parallel_grid_plan(grid_items, wall_line, wall_mid):
    """Tìm Grid song song với tường có khoảng cách gần nhất (chế độ Floor Plan)."""
    wall_dir = wall_line.Direction.Normalize()
    candidates = []

    for g, g_line in grid_items:
        g_dir = g_line.Direction.Normalize()
        dot = abs(wall_dir.DotProduct(g_dir))
        if dot > 0.95:
            proj_res = g_line.Project(wall_mid)
            if proj_res is not None:
                proj_pt = proj_res.XYZPoint
                dist = proj_pt.DistanceTo(wall_mid)
                candidates.append((dist, g, proj_pt))

    if not candidates:
        return None, None

    candidates.sort(key=lambda item: item[0])
    _, nearest_grid, proj_on_grid = candidates[0]
    return nearest_grid, proj_on_grid


def find_nearest_grid_section(view, grid_items, wall_mid):
    """
    Tìm Grid đứng gần nhất trong ViewSection tại đúng cao độ giữa đoạn tường.
    """
    view_origin = view.Origin
    view_dir = view.ViewDirection.Normalize()
    right_dir = view.RightDirection.Normalize()
    up_dir = view.UpDirection.Normalize()

    mid_on_plane = project_point_onto_plane(wall_mid, view_origin, view_dir)
    candidates = []

    for g, g_line in grid_items:
        p_start = project_point_onto_plane(g_line.GetEndPoint(0), view_origin, view_dir)
        p_end = project_point_onto_plane(g_line.GetEndPoint(1), view_origin, view_dir)

        if p_start.DistanceTo(p_end) < 1e-6:
            continue

        trace_dir = (p_end - p_start).Normalize()
        if abs(trace_dir.DotProduct(up_dir)) > 0.90:
            delta_h = (mid_on_plane - p_start).DotProduct(up_dir)
            pt_on_grid_plane = p_start + up_dir.Multiply(delta_h)
            horiz_dist = abs((pt_on_grid_plane - mid_on_plane).DotProduct(right_dir))
            candidates.append((horiz_dist, g, pt_on_grid_plane))

    if not candidates:
        return None, None

    candidates.sort(key=lambda item: item[0])
    _, nearest_grid, pt_on_grid = candidates[0]
    return nearest_grid, pt_on_grid


def get_point_on_face(face, ref_pt, fallback_pt):
    """Chiếu điểm từ trục Grid lên mặt ngoài lớp Finish."""
    if face is None or ref_pt is None:
        return None

    proj_res = face.Project(ref_pt)
    if proj_res is None or proj_res.XYZPoint is None:
        proj_res = face.Project(fallback_pt)

    if proj_res is None or proj_res.XYZPoint is None:
        return None

    return proj_res.XYZPoint


def build_dim_line_for_view(view, pt_grid, pt_face, wall_mid):
    """Dựng đường Dimension nằm giữa đoạn tường cho cả ViewPlan và ViewSection."""
    if isinstance(view, ViewPlan):
        view_z = view.GenLevel.Elevation if view.GenLevel else wall_mid.Z
        p1 = XYZ(pt_grid.X, pt_grid.Y, view_z)
        p2 = XYZ(pt_face.X, pt_face.Y, view_z)
        if p1.DistanceTo(p2) < 1e-4:
            return None
        return Line.CreateBound(p1, p2)

    if isinstance(view, ViewSection):
        view_origin = view.Origin
        view_dir = view.ViewDirection.Normalize()
        right_dir = view.RightDirection.Normalize()
        up_dir = view.UpDirection.Normalize()

        g_plane = project_point_onto_plane(pt_grid, view_origin, view_dir)
        f_plane = project_point_onto_plane(pt_face, view_origin, view_dir)
        mid_plane = project_point_onto_plane(wall_mid, view_origin, view_dir)

        dx = (g_plane - mid_plane).DotProduct(right_dir)
        dy = (f_plane - mid_plane).DotProduct(right_dir)
        z_level = mid_plane.DotProduct(up_dir)

        p1 = mid_plane + right_dir.Multiply(dx) + up_dir.Multiply(z_level - mid_plane.DotProduct(up_dir))
        p2 = mid_plane + right_dir.Multiply(dy) + up_dir.Multiply(z_level - mid_plane.DotProduct(up_dir))

        if p1.DistanceTo(p2) < 1e-4:
            return None
        return Line.CreateBound(p1, p2)

    return None


def main():
    if not is_supported_view(active_view):
        forms.alert(
            "Vui lòng mở khung nhìn mặt bằng (Floor/Structural Plan) hoặc mặt cắt (Section) trước khi chạy.",
            exitscript=True,
        )

    ogs = build_selection_override(doc)
    clear_ogs = OverrideGraphicSettings()

    tracked_ids = []
    try:
        walls, tracked_ids = pick_walls_by_rectangle(active_view, ogs)
        if not walls:
            return

        all_grids = list(FilteredElementCollector(doc).OfClass(Grid))
        grid_items = []
        for g in all_grids:
            g_line = get_grid_line_in_view(g, active_view)
            if g_line is not None:
                grid_items.append((g, g_line))

        if not grid_items:
            forms.alert("Không tìm thấy Grid nào trong dự án.", exitscript=True)

        created = 0
        logs = []

        with Transaction(doc, "Dim Grid to Wall Finish") as t:
            t.Start()

            hidden_grid_ids = List[ElementId]()
            for g in all_grids:
                try:
                    if g.IsHidden(active_view):
                        hidden_grid_ids.Add(g.Id)
                except Exception:
                    pass

            if hidden_grid_ids.Count > 0:
                try:
                    active_view.UnhideElements(hidden_grid_ids)
                except Exception:
                    pass

            for wall in walls:
                wid = wall.Id.IntegerValue

                loc = getattr(wall, "Location", None)
                if not isinstance(loc, LocationCurve) or not isinstance(loc.Curve, Line):
                    logs.append("Wall ID {}: Không phải tường thẳng có LocationCurve.".format(wid))
                    continue

                wall_line = loc.Curve
                wall_mid = get_wall_mid_point(wall, wall_line, active_view)

                if isinstance(active_view, ViewPlan):
                    nearest_grid, pt_on_grid = find_nearest_parallel_grid_plan(
                        grid_items, wall_line, wall_mid
                    )
                else:
                    nearest_grid, pt_on_grid = find_nearest_grid_section(
                        active_view, grid_items, wall_mid
                    )

                if nearest_grid is None or pt_on_grid is None:
                    logs.append("Wall ID {}: Không tìm thấy Grid phù hợp gần nhất.".format(wid))
                    continue

                finish_face, finish_ref = get_finish_face_and_ref(wall)
                if finish_face is None or finish_ref is None:
                    logs.append("Wall ID {}: Không lấy được mặt/reference lớp Finish.".format(wid))
                    continue

                pt_on_face = get_point_on_face(finish_face, pt_on_grid, wall_mid)
                if pt_on_face is None:
                    logs.append("Wall ID {}: Không chiếu được điểm lên mặt Finish.".format(wid))
                    continue

                dim_line = build_dim_line_for_view(active_view, pt_on_grid, pt_on_face, wall_mid)
                if dim_line is None:
                    logs.append(
                        "Wall ID {}: Khoảng cách giữa Grid và mặt Finish quá nhỏ hoặc không hợp lệ.".format(wid)
                    )
                    continue

                ref_array = ReferenceArray()
                ref_array.Append(Reference(nearest_grid))
                ref_array.Append(finish_ref)

                try:
                    doc.Create.NewDimension(active_view, dim_line, ref_array)
                    created += 1
                except Exception as ex:
                    logs.append(
                        "Wall ID {} (Grid '{}'): Lỗi NewDimension -> {}".format(
                            wid, nearest_grid.Name, str(ex)
                        )
                    )

            if hidden_grid_ids.Count > 0:
                try:
                    active_view.HideElements(hidden_grid_ids)
                except Exception:
                    pass

            t.Commit()

        output.print_md("**Hoàn tất:** Đã tạo **{}** đường dimension.".format(created))
        if logs:
            output.print_md("### Chi tiết các tường chưa tạo được dim:")
            for item in logs:
                output.print_md("* {}".format(item))

    finally:
        try:
            clear_all_highlights(active_view, tracked_ids, clear_ogs)
        except Exception:
            pass


if __name__ == "__main__":
    main()