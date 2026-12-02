# -*- coding: utf-8 -*-
"""DIM liên tục 4 phía (Trên - Dưới - Trái - Phải) cho Ref. Plane & Detail Line
(host, Group) + Ref. Plane & Model Line trong file Link.
Tự động bắt vào Grid nếu Detail Line trùng Grid (không dim vào Detail Line).
Highlight RGB(0,255,0), Ctrl/Shift & hộp chọn nhanh phía tạo DIM (Revit 2024 - pyRevit 7.0)."""

import ctypes
import math
import clr
from pyrevit import revit, forms, script
from Autodesk.Revit.DB import (
    ReferencePlane,
    CurveElement,
    DetailLine,
    Group,
    Grid,
    Reference,
    ReferenceArray,
    FilteredElementCollector,
    OverrideGraphicSettings,
    BuiltInCategory,
    ElementId,
    Color,
    Line,
    Transaction,
    UnitUtils,
    UnitTypeId,
    RevitLinkInstance,
)
from Autodesk.Revit.UI.Selection import PickBoxStyle
from Autodesk.Revit.Exceptions import OperationCanceledException

clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

import System.Windows as wpf
from System.Windows import Window, Thickness, GridLength, GridUnitType, HorizontalAlignment, VerticalAlignment
from System.Windows.Controls import Grid as WpfGrid, RowDefinition, ColumnDefinition, CheckBox, Button, StackPanel
from System.Windows.Media import Brushes

doc = revit.doc
uidoc = revit.uidoc
view = doc.ActiveView
output = script.get_output()
cfg = script.get_config()

HIGHLIGHT_COLOR = Color(0, 255, 0)
OST_LINES_ID = int(BuiltInCategory.OST_Lines)
INCLUDE_LINKS = True  # False = chỉ DIM đối tượng của file hiện hành

# Sai số nhận diện Detail Line trùng Grid (mm -> internal feet)
GRID_TOL_MM = 1.0
GRID_TOL_FT = UnitUtils.ConvertToInternalUnits(GRID_TOL_MM, UnitTypeId.Millimeters)
ANG_TOL = 1e-4

# Id các Detail Line tạm dùng để highlight đối tượng trong Link
TEMP_IDS = set()

user32 = ctypes.windll.user32
VK_SHIFT = 0x10
VK_CONTROL = 0x11


def is_shift_down():
    return bool(user32.GetKeyState(VK_SHIFT) & 0x8000)


def is_ctrl_down():
    return bool(user32.GetKeyState(VK_CONTROL) & 0x8000)


def get_saved_offset_str():
    try:
        val = getattr(cfg, "last_offset_mm", "1500")
        num = float(str(val).strip())
        if num >= 0:
            return "{:g}".format(num)
    except Exception:
        pass
    return "1500"


def save_offset_mm(offset_mm):
    try:
        cfg.last_offset_mm = "{:g}".format(offset_mm)
        script.save_config()
    except Exception:
        pass


class Item(object):
    """Bọc 1 phần tử (host hoặc link) + Transform của link nếu có."""

    def __init__(self, elem, link_inst=None):
        self.elem = elem
        self.link = link_inst
        self.xf = link_inst.GetTotalTransform() if link_inst is not None else None
        link_id = link_inst.Id.IntegerValue if link_inst is not None else 0
        self.key = (link_id, elem.Id.IntegerValue)

    def pt(self, p):
        return self.xf.OfPoint(p) if self.xf is not None else p

    def vec(self, v):
        return self.xf.OfVector(v) if self.xf is not None else v


def is_target_element(elem, in_link=False):
    """Host: Ref Plane + Detail Line. Link: Ref Plane + Model Line."""
    if elem is None or not elem.IsValidObject:
        return False
    if isinstance(elem, ReferencePlane):
        return True
    if isinstance(elem, CurveElement):
        cat = elem.Category
        if cat is not None and cat.Id.IntegerValue == OST_LINES_ID:
            is_model_line = elem.GetType().Name == "ModelLine"
            if in_link:
                return is_model_line
            return not is_model_line
    return False


def _collect_group_members(group_elem, collected):
    for member_id in group_elem.GetMemberIds():
        member = doc.GetElement(member_id)
        if member is None or not member.IsValidObject:
            continue
        if isinstance(member, Group):
            _collect_group_members(member, collected)
        elif is_target_element(member):
            collected[(0, member.Id.IntegerValue)] = Item(member)


def _collect_link_items(active_view, collected):
    """Lấy Ref Plane & Model Line từ tất cả file Link đang hiển thị trong view."""
    links = FilteredElementCollector(doc, active_view.Id).OfClass(RevitLinkInstance)
    for link_inst in links:
        link_doc = link_inst.GetLinkDocument()
        if link_doc is None:
            continue
        for elem in FilteredElementCollector(link_doc).WhereElementIsNotElementType():
            if is_target_element(elem, in_link=True):
                item = Item(elem, link_inst)
                collected[item.key] = item


def get_all_candidate_elements(active_view):
    candidates = {}

    collector = FilteredElementCollector(doc, active_view.Id).WhereElementIsNotElementType()
    for elem in collector:
        if elem.Id.IntegerValue in TEMP_IDS:
            continue
        if isinstance(elem, Group):
            _collect_group_members(elem, candidates)
        elif is_target_element(elem):
            candidates[(0, elem.Id.IntegerValue)] = Item(elem)

    if INCLUDE_LINKS:
        _collect_link_items(active_view, candidates)

    return list(candidates.values())


def _to_2d_coords(p1_3d, p2_3d, active_view):
    origin = active_view.Origin
    right_dir = active_view.RightDirection.Normalize()
    up_dir = active_view.UpDirection.Normalize()
    v1 = p1_3d - origin
    v2 = p2_3d - origin
    return (
        (v1.DotProduct(right_dir), v1.DotProduct(up_dir)),
        (v2.DotProduct(right_dir), v2.DotProduct(up_dir)),
    )


def _norm_dir_2d(dx, dy):
    length = math.hypot(dx, dy)
    if length < 1e-9:
        return None
    nx, ny = dx / length, dy / length
    if abs(nx) > 1e-6:
        if nx < 0:
            nx, ny = -nx, -ny
    else:
        if ny < 0:
            nx, ny = -nx, -ny
    return (nx, ny)


def _are_dirs_parallel_2d(d1, d2):
    if d1 is None or d2 is None:
        return False
    cross_z = d1[0] * d2[1] - d1[1] * d2[0]
    dot = d1[0] * d2[0] + d1[1] * d2[1]
    angle = abs(math.atan2(abs(cross_z), dot))
    return angle <= ANG_TOL


def collect_grids_2d(active_view):
    """Thu thập Grid trong view (host + link nếu bật) kèm tọa độ 2D và hướng."""
    grids_2d = []

    def _add_grid(grid_elem, link_inst=None):
        if grid_elem is None or not grid_elem.IsValidObject:
            return
        curve = grid_elem.Curve
        if not isinstance(curve, Line):
            return
        xf = link_inst.GetTotalTransform() if link_inst is not None else None
        p1 = xf.OfPoint(curve.GetEndPoint(0)) if xf is not None else curve.GetEndPoint(0)
        p2 = xf.OfPoint(curve.GetEndPoint(1)) if xf is not None else curve.GetEndPoint(1)
        (x1, y1), (x2, y2) = _to_2d_coords(p1, p2, active_view)
        direction = _norm_dir_2d(x2 - x1, y2 - y1)
        if direction is None:
            return
        normal = (-direction[1], direction[0])
        perp_coord = x1 * normal[0] + y1 * normal[1]
        grids_2d.append(
            {
                "grid": grid_elem,
                "link": link_inst,
                "dir": direction,
                "normal": normal,
                "perp_coord": perp_coord,
                "p1_2d": (x1, y1),
                "p2_2d": (x2, y2),
            }
        )

    for g in FilteredElementCollector(doc, active_view.Id).OfClass(Grid):
        _add_grid(g, None)

    if INCLUDE_LINKS:
        for link_inst in FilteredElementCollector(doc, active_view.Id).OfClass(RevitLinkInstance):
            link_doc = link_inst.GetLinkDocument()
            if link_doc is None:
                continue
            for g in FilteredElementCollector(link_doc).OfClass(Grid):
                _add_grid(g, link_inst)

    return grids_2d


def find_matching_grid(item, active_view, grids_2d):
    """Nếu line trùng Grid (trong GRID_TOL_FT), trả về dict Grid đó."""
    if not grids_2d:
        return None
    (x1, y1), (x2, y2) = get_item_endpoints_2d(item, active_view)
    item_dir = _norm_dir_2d(x2 - x1, y2 - y1)
    if item_dir is None:
        return None

    item_normal = (-item_dir[1], item_dir[0])
    item_coord = x1 * item_normal[0] + y1 * item_normal[1]

    best_grid = None
    best_dist = GRID_TOL_FT

    for g_info in grids_2d:
        if not _are_dirs_parallel_2d(item_dir, g_info["dir"]):
            continue
        gx, gy = g_info["p1_2d"]
        g_coord = gx * item_normal[0] + gy * item_normal[1]
        dist = abs(item_coord - g_coord)
        if dist <= best_dist:
            best_dist = dist
            best_grid = g_info

    return best_grid


def get_item_endpoints_3d(item):
    """Hai đầu của đối tượng, đã đổi về tọa độ host."""
    elem = item.elem
    if isinstance(elem, ReferencePlane):
        try:
            p1 = elem.BubbleEnd
            p2 = elem.FreeEnd
        except Exception:
            plane = elem.GetPlane()
            p1 = plane.Origin
            p2 = plane.Origin + plane.XVec
    else:
        curve = elem.GeometryCurve
        p1 = curve.GetEndPoint(0)
        p2 = curve.GetEndPoint(1)
    return item.pt(p1), item.pt(p2)


def get_item_endpoints_2d(item, active_view):
    p1, p2 = get_item_endpoints_3d(item)
    return _to_2d_coords(p1, p2, active_view)


def get_item_view_normal(item, active_view):
    view_dir = active_view.ViewDirection.Normalize()

    if isinstance(item.elem, ReferencePlane):
        n = item.vec(item.elem.Normal)
        if n.GetLength() < 1e-9:
            return None
        return n.Normalize()

    p1, p2 = get_item_endpoints_3d(item)
    tangent_vec = p2 - p1
    if tangent_vec.GetLength() < 1e-9:
        return None
    normal = tangent_vec.Normalize().CrossProduct(view_dir)
    if normal.GetLength() < 1e-9:
        return None
    return normal.Normalize()


def get_dimension_reference(item, active_view=None, grids_2d=None):
    """Nếu DetailLine trùng Grid -> trả về Reference của Grid, không dim vào DetailLine."""
    elem = item.elem
    try:
        if isinstance(elem, DetailLine) and active_view is not None and grids_2d:
            matched_grid = find_matching_grid(item, active_view, grids_2d)
            if matched_grid is not None:
                g_elem = matched_grid["grid"]
                g_link = matched_grid["link"]
                g_ref = Reference(g_elem)
                if g_link is not None:
                    g_ref = g_ref.CreateLinkReference(g_link)
                return g_ref

        if isinstance(elem, ReferencePlane):
            ref = elem.GetReference()
        else:
            curve = elem.GeometryCurve
            ref = curve.Reference if curve is not None else None
        if ref is None:
            return None
        if item.link is not None:
            ref = ref.CreateLinkReference(item.link)
        return ref
    except Exception:
        return None


def segments_intersect_or_inside(a1, a2, b1, b2):
    min_x = min(b1[0], b2[0])
    max_x = max(b1[0], b2[0])
    min_y = min(b1[1], b2[1])
    max_y = max(b1[1], b2[1])

    def point_in_box(pt):
        return (min_x <= pt[0] <= max_x) and (min_y <= pt[1] <= max_y)

    if point_in_box(a1) or point_in_box(a2):
        return True

    seg_min_x, seg_max_x = min(a1[0], a2[0]), max(a1[0], a2[0])
    seg_min_y, seg_max_y = min(a1[1], a2[1]), max(a1[1], a2[1])
    if seg_max_x < min_x or seg_min_x > max_x or seg_max_y < min_y or seg_min_y > max_y:
        return False

    def ccw(p, q, r):
        return (r[1] - p[1]) * (q[0] - p[0]) > (q[1] - p[1]) * (r[0] - p[0])

    def seg_cross(p1, p2, q1, q2):
        return (ccw(p1, q1, q2) != ccw(p2, q1, q2)) and (ccw(p1, p2, q1) != ccw(p1, p2, q2))

    box_corners = [(min_x, min_y), (max_x, min_y), (max_x, max_y), (min_x, max_y)]
    for i in range(4):
        if seg_cross(a1, a2, box_corners[i], box_corners[(i + 1) % 4]):
            return True
    return False


def pick_box_elements(active_view, prompt_msg):
    try:
        picked_box = uidoc.Selection.PickBox(PickBoxStyle.Crossing, prompt_msg)
    except OperationCanceledException:
        return None, False, False

    shift_pressed = is_shift_down()
    ctrl_pressed = is_ctrl_down()

    origin = active_view.Origin
    right_dir = active_view.RightDirection.Normalize()
    up_dir = active_view.UpDirection.Normalize()
    view_dir = active_view.ViewDirection.Normalize()

    v_min = picked_box.Min - origin
    v_max = picked_box.Max - origin

    box_p1 = (v_min.DotProduct(right_dir), v_min.DotProduct(up_dir))
    box_p2 = (v_max.DotProduct(right_dir), v_max.DotProduct(up_dir))

    matched = []
    for item in get_all_candidate_elements(active_view):
        normal = get_item_view_normal(item, active_view)
        if normal is None:
            continue
        if isinstance(item.elem, ReferencePlane) and abs(normal.DotProduct(view_dir)) > 0.95:
            continue
        a1, a2 = get_item_endpoints_2d(item, active_view)
        if segments_intersect_or_inside(a1, a2, box_p1, box_p2):
            matched.append(item)

    return matched, shift_pressed, ctrl_pressed


def _make_temp_line(item, active_view):
    """Tạo Detail Line tạm trên view host để highlight đối tượng nằm trong Link."""
    origin = active_view.Origin
    right_dir = active_view.RightDirection.Normalize()
    up_dir = active_view.UpDirection.Normalize()
    (x1, y1), (x2, y2) = get_item_endpoints_2d(item, active_view)
    p1 = origin + right_dir * x1 + up_dir * y1
    p2 = origin + right_dir * x2 + up_dir * y2
    if p1.DistanceTo(p2) < 1e-6:
        return None
    return doc.Create.NewDetailCurve(active_view, Line.CreateBound(p1, p2))


def _remove_highlight(active_view, key, tracked, ogs_clear):
    temp_id = tracked.get(key)
    if temp_id is None:
        elem = doc.GetElement(ElementId(key[1]))
        if elem is not None and elem.IsValidObject:
            active_view.SetElementOverrides(elem.Id, ogs_clear)
    else:
        try:
            doc.Delete(temp_id)
        except Exception:
            pass
        TEMP_IDS.discard(temp_id.IntegerValue)
    tracked.pop(key, None)


def sync_highlight_overrides(active_view, selected_dict, tracked):
    ogs_green = OverrideGraphicSettings()
    ogs_green.SetProjectionLineColor(HIGHLIGHT_COLOR)
    ogs_green.SetProjectionLineWeight(4)
    ogs_clear = OverrideGraphicSettings()

    with Transaction(doc, "Preview Highlight Ref Planes & Lines") as t:
        t.Start()

        for key in list(tracked.keys()):
            if key not in selected_dict:
                _remove_highlight(active_view, key, tracked, ogs_clear)

        for key, item in selected_dict.items():
            if key in tracked:
                continue
            if item.link is None:
                if item.elem is not None and item.elem.IsValidObject:
                    active_view.SetElementOverrides(item.elem.Id, ogs_green)
                    tracked[key] = None
            else:
                try:
                    temp = _make_temp_line(item, active_view)
                    if temp is not None:
                        active_view.SetElementOverrides(temp.Id, ogs_green)
                        tracked[key] = temp.Id
                        TEMP_IDS.add(temp.Id.IntegerValue)
                except Exception:
                    pass

        t.Commit()

    uidoc.RefreshActiveView()


def clear_all_highlights(active_view, tracked):
    if not tracked:
        return
    ogs_clear = OverrideGraphicSettings()
    with Transaction(doc, "Clear Highlight") as t:
        t.Start()
        for key in list(tracked.keys()):
            _remove_highlight(active_view, key, tracked, ogs_clear)
        t.Commit()
    uidoc.RefreshActiveView()


def classify_and_sort(items, active_view):
    right_dir = active_view.RightDirection.Normalize()
    up_dir = active_view.UpDirection.Normalize()

    vertical_items = []
    horizontal_items = []

    for item in items:
        normal = get_item_view_normal(item, active_view)
        if normal is None:
            continue

        dot_right = abs(normal.DotProduct(right_dir))
        dot_up = abs(normal.DotProduct(up_dir))

        (x1, y1), (x2, y2) = get_item_endpoints_2d(item, active_view)
        mid_x = 0.5 * (x1 + x2)
        mid_y = 0.5 * (y1 + y2)

        if dot_right >= dot_up and dot_right >= 0.7:
            vertical_items.append((mid_x, min(y1, y2), max(y1, y2), item))
        elif dot_up > dot_right and dot_up >= 0.7:
            horizontal_items.append((mid_y, min(x1, x2), max(x1, x2), item))

    vertical_items.sort(key=lambda it: it[0])
    horizontal_items.sort(key=lambda it: it[0])
    return vertical_items, horizontal_items


class FourSidesDialog(Window):
    """Hộp thoại chọn 4 phía: Trên (trên), Dưới (dưới), Trái (trái), Phải (phải)."""

    def __init__(self, has_vertical, has_horizontal):
        super(FourSidesDialog, self).__init__()
        self.Title = "Chọn phía đặt DIM"
        self.Width = 360
        self.Height = 340
        self.WindowStartupLocation = wpf.WindowStartupLocation.CenterScreen
        self.ResizeMode = wpf.ResizeMode.NoResize
        self.Background = Brushes.White

        self.result_sides = set()

        root = WpfGrid()
        root.Margin = Thickness(16)

        r0 = RowDefinition()
        r0.Height = GridLength(1, GridUnitType.Star)
        r1 = RowDefinition()
        r1.Height = GridLength(1, GridUnitType.Star)
        r2 = RowDefinition()
        r2.Height = GridLength(1, GridUnitType.Star)
        r3 = RowDefinition()
        r3.Height = GridLength.Auto
        root.RowDefinitions.Add(r0)
        root.RowDefinitions.Add(r1)
        root.RowDefinitions.Add(r2)
        root.RowDefinitions.Add(r3)

        c0 = ColumnDefinition()
        c0.Width = GridLength(1, GridUnitType.Star)
        c1 = ColumnDefinition()
        c1.Width = GridLength(1, GridUnitType.Star)
        c2 = ColumnDefinition()
        c2.Width = GridLength(1, GridUnitType.Star)
        root.ColumnDefinitions.Add(c0)
        root.ColumnDefinitions.Add(c1)
        root.ColumnDefinitions.Add(c2)

        def _make_cb(label, enabled):
            cb = CheckBox()
            cb.Content = label
            cb.FontSize = 14
            cb.IsChecked = False
            cb.IsEnabled = enabled
            cb.HorizontalAlignment = HorizontalAlignment.Center
            cb.VerticalAlignment = VerticalAlignment.Center
            return cb

        self.cb_top = _make_cb("Trên", has_vertical)
        WpfGrid.SetRow(self.cb_top, 0)
        WpfGrid.SetColumn(self.cb_top, 1)
        root.Children.Add(self.cb_top)

        self.cb_left = _make_cb("Trái", has_horizontal)
        WpfGrid.SetRow(self.cb_left, 1)
        WpfGrid.SetColumn(self.cb_left, 0)
        root.Children.Add(self.cb_left)

        self.cb_right = _make_cb("Phải", has_horizontal)
        WpfGrid.SetRow(self.cb_right, 1)
        WpfGrid.SetColumn(self.cb_right, 2)
        root.Children.Add(self.cb_right)

        self.cb_bottom = _make_cb("Dưới", has_vertical)
        WpfGrid.SetRow(self.cb_bottom, 2)
        WpfGrid.SetColumn(self.cb_bottom, 1)
        root.Children.Add(self.cb_bottom)

        btn_panel = StackPanel()
        btn_panel.Orientation = wpf.Controls.Orientation.Horizontal
        btn_panel.HorizontalAlignment = HorizontalAlignment.Center
        btn_panel.Margin = Thickness(0, 14, 0, 0)
        WpfGrid.SetRow(btn_panel, 3)
        WpfGrid.SetColumnSpan(btn_panel, 3)

        btn_ok = Button()
        btn_ok.Content = "Tạo DIM"
        btn_ok.Width = 110
        btn_ok.Height = 32
        btn_ok.Margin = Thickness(0, 0, 10, 0)
        btn_ok.IsDefault = True
        btn_ok.Click += self._on_ok
        btn_panel.Children.Add(btn_ok)

        btn_cancel = Button()
        btn_cancel.Content = "Hủy"
        btn_cancel.Width = 90
        btn_cancel.Height = 32
        btn_cancel.IsCancel = True
        btn_cancel.Click += self._on_cancel
        btn_panel.Children.Add(btn_cancel)

        root.Children.Add(btn_panel)
        self.Content = root

    def _on_ok(self, sender, args):
        picked = set()
        if self.cb_top.IsChecked and self.cb_top.IsEnabled:
            picked.add("Trên")
        if self.cb_bottom.IsChecked and self.cb_bottom.IsEnabled:
            picked.add("Dưới")
        if self.cb_left.IsChecked and self.cb_left.IsEnabled:
            picked.add("Trái")
        if self.cb_right.IsChecked and self.cb_right.IsEnabled:
            picked.add("Phải")
        self.result_sides = picked
        self.DialogResult = True
        self.Close()

    def _on_cancel(self, sender, args):
        self.result_sides = set()
        self.DialogResult = False
        self.Close()


def ask_sides_to_create(has_vertical, has_horizontal):
    """Hộp chọn nhanh Trên / Dưới / Trái / Phải theo bố cục 4 phía trước khi tạo DIM."""
    dlg = FourSidesDialog(has_vertical, has_horizontal)
    ok = dlg.ShowDialog()
    if not ok:
        return set()
    return dlg.result_sides


def build_reference_array(items, active_view, grids_2d):
    ref_array = ReferenceArray()
    grid_matched_count = 0
    for it in items:
        item = it[-1]
        matched_grid = find_matching_grid(item, active_view, grids_2d) if isinstance(item.elem, DetailLine) else None
        if matched_grid is not None:
            grid_matched_count += 1
        dim_ref = get_dimension_reference(item, active_view, grids_2d)
        if dim_ref is not None:
            ref_array.Append(dim_ref)
    return ref_array, grid_matched_count


def _try_create_dim(active_view, p_start, p_end, ref_arr, label, errors):
    if ref_arr.Size < 2:
        return 0
    try:
        doc.Create.NewDimension(active_view, Line.CreateBound(p_start, p_end), ref_arr)
        return 1
    except Exception as ex:
        errors.append("{}: {}".format(label, ex))
        return 0


def main():
    if view.ViewType not in (
        revit.DB.ViewType.FloorPlan,
        revit.DB.ViewType.CeilingPlan,
        revit.DB.ViewType.EngineeringPlan,
        revit.DB.ViewType.Section,
        revit.DB.ViewType.Elevation,
        revit.DB.ViewType.Detail,
    ):
        forms.alert(
            "View hiện hành không hỗ trợ tạo Dimension cho Reference Plane / Detail Line.",
            exitscript=True,
        )

    default_offset_str = get_saved_offset_str()
    offset_str = forms.ask_for_string(
        default=default_offset_str,
        prompt="Nhập khoảng cách từ biên đối tượng đến đường DIM phía bên ngoài (mm):",
        title="DIM 4 Phía (Trên - Dưới - Trái - Phải)",
    )
    if offset_str is None:
        return

    try:
        offset_mm = float(offset_str.strip())
        if offset_mm < 0:
            raise ValueError()
    except ValueError:
        forms.alert("Vui lòng nhập một số không âm (đơn vị mm).", exitscript=True)
        return

    save_offset_mm(offset_mm)
    offset_ft = UnitUtils.ConvertToInternalUnits(offset_mm, UnitTypeId.Millimeters)

    selected_dict = {}
    tracked = {}

    try:
        initial_elems, _, _ = pick_box_elements(
            view,
            "Quét chọn các đối tượng Trên / Dưới / Trái / Phải (host, Group, Link) | Nhấn ESC để kết thúc...",
        )
        if initial_elems is None:
            return

        for item in initial_elems:
            selected_dict[item.key] = item

        sync_highlight_overrides(view, selected_dict, tracked)

        while True:
            box_items, shift_pressed, ctrl_pressed = pick_box_elements(
                view,
                "Giữ CTRL + quét để CHỌN THÊM | Giữ SHIFT + quét để BỎ CHỌN | Nhấn ESC để tạo DIM...",
            )

            if box_items is None:
                choice = forms.CommandSwitchWindow.show(
                    [
                        "Tạo DIM ngay",
                        "Tiếp tục quét (CTRL: thêm / SHIFT: bỏ chọn)",
                        "Hủy bỏ",
                    ],
                    message=(
                        "Đang highlight xanh RGB(0, 255, 0) cho {} đối tượng.\n"
                        "Bạn muốn tạo DIM ngay hay tiếp tục chỉnh sửa vùng chọn?"
                    ).format(len(selected_dict)),
                    title="Xác nhận tạo DIM",
                )
                if choice == "Tạo DIM ngay":
                    break
                elif choice == "Tiếp tục quét (CTRL: thêm / SHIFT: bỏ chọn)":
                    continue
                else:
                    clear_all_highlights(view, tracked)
                    return

            if shift_pressed and not ctrl_pressed:
                for item in box_items:
                    selected_dict.pop(item.key, None)
            elif ctrl_pressed and not shift_pressed:
                for item in box_items:
                    selected_dict[item.key] = item
            else:
                selected_dict = {item.key: item for item in box_items}

            sync_highlight_overrides(view, selected_dict, tracked)

        final_items = list(selected_dict.values())
        vertical_items, horizontal_items = classify_and_sort(final_items, view)
        grids_2d = collect_grids_2d(view)

        # Xóa highlight (kể cả line tạm) trước khi tạo DIM
        clear_all_highlights(view, tracked)

        has_vertical = len(vertical_items) >= 2
        has_horizontal = len(horizontal_items) >= 2

        if not has_vertical and not has_horizontal:
            forms.alert(
                "Cần ít nhất 2 Ref Plane hoặc Line cùng phương (ngang hoặc đứng) để tạo DIM liên tục.",
                exitscript=True,
            )
            return

        selected_sides = ask_sides_to_create(has_vertical, has_horizontal)
        if not selected_sides:
            return

        origin = view.Origin
        right_dir = view.RightDirection.Normalize()
        up_dir = view.UpDirection.Normalize()
        created_count = 0
        total_grid_refs = 0
        errors = []

        with Transaction(doc, "DIM Ref Planes & Lines") as t:
            t.Start()

            # 1 & 2. DIM ngang phía DƯỚI và phía TRÊN cho các đối tượng đứng
            if has_vertical and ("Dưới" in selected_sides or "Trên" in selected_sides):
                _, g_cnt_v = build_reference_array(vertical_items, view, grids_2d)
                total_grid_refs += g_cnt_v

                min_y_all = min(it[1] for it in vertical_items)
                max_y_all = max(it[2] for it in vertical_items)

                if "Dưới" in selected_sides:
                    ref_arr_bot, _ = build_reference_array(vertical_items, view, grids_2d)
                    dim_y_bottom = min_y_all - offset_ft
                    p_bot_1 = origin + right_dir * (vertical_items[0][0] - 1.0) + up_dir * dim_y_bottom
                    p_bot_2 = origin + right_dir * (vertical_items[-1][0] + 1.0) + up_dir * dim_y_bottom
                    created_count += _try_create_dim(view, p_bot_1, p_bot_2, ref_arr_bot, "DIM ngang dưới", errors)

                if "Trên" in selected_sides:
                    ref_arr_top, _ = build_reference_array(vertical_items, view, grids_2d)
                    dim_y_top = max_y_all + offset_ft
                    p_top_1 = origin + right_dir * (vertical_items[0][0] - 1.0) + up_dir * dim_y_top
                    p_top_2 = origin + right_dir * (vertical_items[-1][0] + 1.0) + up_dir * dim_y_top
                    created_count += _try_create_dim(view, p_top_1, p_top_2, ref_arr_top, "DIM ngang trên", errors)

            # 3 & 4. DIM đứng bên TRÁI và bên PHẢI cho các đối tượng ngang
            if has_horizontal and ("Trái" in selected_sides or "Phải" in selected_sides):
                _, g_cnt_h = build_reference_array(horizontal_items, view, grids_2d)
                total_grid_refs += g_cnt_h

                min_x_all = min(it[1] for it in horizontal_items)
                max_x_all = max(it[2] for it in horizontal_items)

                if "Trái" in selected_sides:
                    ref_arr_left, _ = build_reference_array(horizontal_items, view, grids_2d)
                    dim_x_left = min_x_all - offset_ft
                    p_left_1 = origin + right_dir * dim_x_left + up_dir * (horizontal_items[0][0] - 1.0)
                    p_left_2 = origin + right_dir * dim_x_left + up_dir * (horizontal_items[-1][0] + 1.0)
                    created_count += _try_create_dim(view, p_left_1, p_left_2, ref_arr_left, "DIM đứng trái", errors)

                if "Phải" in selected_sides:
                    ref_arr_right, _ = build_reference_array(horizontal_items, view, grids_2d)
                    dim_x_right = max_x_all + offset_ft
                    p_right_1 = origin + right_dir * dim_x_right + up_dir * (horizontal_items[0][0] - 1.0)
                    p_right_2 = origin + right_dir * dim_x_right + up_dir * (horizontal_items[-1][0] + 1.0)
                    created_count += _try_create_dim(view, p_right_1, p_right_2, ref_arr_right, "DIM đứng phải", errors)

            t.Commit()

        rp_count = sum(1 for i in final_items if isinstance(i.elem, ReferencePlane))
        link_count = sum(1 for i in final_items if i.link is not None)
        line_count = len(final_items) - rp_count
        output.print_md(
            "**Hoàn tất:** Đã tạo **{}** chuỗi Dimension ({}) từ **{}** đối tượng "
            "(**{}** Ref Plane, **{}** Line, **{}** bắt vào Grid trùng | trong Link: **{}** | Offset: **{} mm**).".format(
                created_count,
                ", ".join(sorted(selected_sides)),
                len(final_items),
                rp_count,
                line_count,
                total_grid_refs,
                link_count,
                offset_mm,
            )
        )
        for msg in errors:
            output.print_md(
                "⚠ Không tạo được {} (thường do Link bị xoay hoặc đối tượng không song song).".format(msg)
            )

    finally:
        try:
            if tracked:
                clear_all_highlights(view, tracked)
        except Exception:
            pass


if __name__ == "__main__":
    main()