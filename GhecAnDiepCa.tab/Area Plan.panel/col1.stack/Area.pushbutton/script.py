# -*- coding: utf-8 -*-
__title__ = "Auto Area"
__doc__ = "Tự động đặt Area đúng tâm ô hình học kín trong Area Plan hiện hành (bỏ qua ô đã có Area)."

from pyrevit import revit, DB, forms

doc = revit.doc
active_view = doc.ActiveView


def is_point_in_polygon(x, y, poly):
    inside = False
    n = len(poly)
    if n < 3:
        return False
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


def get_area_polygons(area):
    opts = DB.SpatialElementBoundaryOptions()
    opts.SpatialElementBoundaryLocation = DB.SpatialElementBoundaryLocation.Center
    polys = []
    try:
        for loop in area.GetBoundarySegments(opts):
            pts = []
            for seg in loop:
                tess = seg.GetCurve().Tessellate()
                for p in tess[:-1]:
                    pts.append((p.X, p.Y))
            if len(pts) >= 3:
                polys.append(pts)
    except Exception:
        pass
    return polys


def get_cell_center(polys, fallback_pt):
    """
    Tính tâm ô hình học từ các đa giác biên của Area.
    Nếu trọng tâm nằm trong đa giác lớn nhất -> trả về trọng tâm.
    Nếu đa giác lõm khiến trọng tâm nằm ngoài -> tìm điểm bên trong gần tâm bounding box nhất.
    """
    if not polys:
        return fallback_pt

    main_poly = max(polys, key=lambda p: len(p))
    n = len(main_poly)
    if n < 3:
        return fallback_pt

    cx = sum(p[0] for p in main_poly) / float(n)
    cy = sum(p[1] for p in main_poly) / float(n)
    if is_point_in_polygon(cx, cy, main_poly):
        return (cx, cy)

    xs = [p[0] for p in main_poly]
    ys = [p[1] for p in main_poly]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)

    best_pt = fallback_pt
    best_dist_sq = float("inf")

    steps = 20
    for i in range(1, steps):
        px = min_x + (max_x - min_x) * (i / float(steps))
        for j in range(1, steps):
            py = min_y + (max_y - min_y) * (j / float(steps))
            if is_point_in_polygon(px, py, main_poly):
                d2 = (px - cx) ** 2 + (py - cy) ** 2
                if d2 < best_dist_sq:
                    best_dist_sq = d2
                    best_pt = (px, py)

    return best_pt


def move_area_to_center(area, center_xy):
    """Dời LocationPoint của Area về đúng tâm ô (nếu hợp lệ)."""
    if not center_xy:
        return
    loc = area.Location
    if isinstance(loc, DB.LocationPoint):
        curr_pt = loc.Point
        target_pt = DB.XYZ(center_xy[0], center_xy[1], curr_pt.Z)
        try:
            loc.Point = target_pt
            doc.Regenerate()
            if area.Area <= 0:
                loc.Point = curr_pt
                doc.Regenerate()
        except Exception:
            try:
                loc.Point = curr_pt
                doc.Regenerate()
            except Exception:
                pass


def get_existing_areas(view):
    scheme_id = view.AreaScheme.Id
    level_id = view.GenLevel.Id

    areas = (
        DB.FilteredElementCollector(doc)
        .OfCategory(DB.BuiltInCategory.OST_Areas)
        .WhereElementIsNotElementType()
        .ToElements()
    )

    existing = []
    for a in areas:
        if a.AreaScheme and a.AreaScheme.Id == scheme_id and a.LevelId == level_id and a.Area > 0:
            loc_pt = None
            if isinstance(a.Location, DB.LocationPoint):
                p = a.Location.Point
                loc_pt = (p.X, p.Y)
            polys = get_area_polygons(a)
            existing.append((a, loc_pt, polys))
    return existing


def get_boundary_bounds(view):
    lines = (
        DB.FilteredElementCollector(doc)
        .OfCategory(DB.BuiltInCategory.OST_AreaSchemeLines)
        .WhereElementIsNotElementType()
        .ToElements()
    )

    min_x = min_y = float("inf")
    max_x = max_y = float("-inf")
    count = 0

    for ln in lines:
        if view.GenLevel and ln.LevelId != DB.ElementId.InvalidElementId:
            if ln.LevelId != view.GenLevel.Id:
                continue

        bb = ln.get_BoundingBox(view) or ln.get_BoundingBox(None)
        if bb:
            count += 1
            min_x = min(min_x, bb.Min.X)
            min_y = min(min_y, bb.Min.Y)
            max_x = max(max_x, bb.Max.X)
            max_y = max(max_y, bb.Max.Y)

    return count, min_x, min_y, max_x, max_y


def is_same_region_as_existing(new_area, existing_areas):
    new_loc = new_area.Location.Point if isinstance(new_area.Location, DB.LocationPoint) else None
    new_polys = get_area_polygons(new_area)

    for _, old_loc, old_polys in existing_areas:
        if old_loc:
            for npoly in new_polys:
                if is_point_in_polygon(old_loc[0], old_loc[1], npoly):
                    return True

        if new_loc:
            for opoly in old_polys:
                if is_point_in_polygon(new_loc.X, new_loc.Y, opoly):
                    return True

        if old_loc and new_loc:
            dx = old_loc[0] - new_loc.X
            dy = old_loc[1] - new_loc.Y
            if dx * dx + dy * dy < 0.09:
                return True

    return False


def main():
    if not isinstance(active_view, DB.ViewPlan) or active_view.ViewType != DB.ViewType.AreaPlan:
        forms.alert("Vui lòng mở và kích hoạt một khung nhìn Area Plan trước khi chạy tool.", warn_icon=True)
        return

    if not active_view.AreaScheme or not active_view.GenLevel:
        forms.alert("View Area Plan hiện hành chưa có Area Scheme hoặc Level hợp lệ.", warn_icon=True)
        return

    line_count, min_x, min_y, max_x, max_y = get_boundary_bounds(active_view)
    if line_count == 0:
        forms.alert("Không tìm thấy Area Boundary Lines (OST_AreaSchemeLines) trên Level của view hiện hành.", warn_icon=True)
        return

    span_x = max_x - min_x
    span_y = max_y - min_y
    if span_x <= 1e-6 or span_y <= 1e-6:
        forms.alert("Phạm vi đường biên Area quá nhỏ hoặc không hợp lệ.", warn_icon=True)
        return

    nx = min(80, max(15, int(span_x / 1.0)))
    ny = min(80, max(15, int(span_y / 1.0)))
    dx = span_x / float(nx)
    dy = span_y / float(ny)

    existing_areas = get_existing_areas(active_view)

    created_count = 0
    skipped_existing_count = 0

    with revit.Transaction("Auto Create Areas"):
        for i in range(1, nx):
            px = min_x + i * dx
            for j in range(1, ny):
                py = min_y + j * dy

                already_inside_old = False
                for _, _, opolys in existing_areas:
                    for opoly in opolys:
                        if is_point_in_polygon(px, py, opoly):
                            already_inside_old = True
                            break
                    if already_inside_old:
                        break
                if already_inside_old:
                    continue

                new_area = None
                try:
                    new_area = doc.Create.NewArea(active_view, DB.UV(px, py))
                except Exception:
                    new_area = None

                if not new_area:
                    continue

                doc.Regenerate()

                if new_area.Area <= 0:
                    try:
                        doc.Delete(new_area.Id)
                    except Exception:
                        pass
                    continue

                if is_same_region_as_existing(new_area, existing_areas):
                    try:
                        doc.Delete(new_area.Id)
                    except Exception:
                        pass
                    skipped_existing_count += 1
                    continue

                polys = get_area_polygons(new_area)
                center_xy = get_cell_center(polys, (px, py))
                move_area_to_center(new_area, center_xy)

                updated_polys = get_area_polygons(new_area) or polys
                final_center = get_cell_center(updated_polys, center_xy)

                created_count += 1
                existing_areas.append((new_area, final_center, updated_polys))

        # Căn tâm cho các Area cũ (nếu cần)
        for old_area, old_loc, old_polys in existing_areas:
            center_xy = get_cell_center(old_polys, old_loc)
            if center_xy:
                move_area_to_center(old_area, center_xy)

    forms.alert(
        "Hoàn tất!\n"
        "- Area mới tạo: {}\n".format(
            created_count, skipped_existing_count
        ),
        title="Auto Area",
    )


if __name__ == "__main__":
    main()