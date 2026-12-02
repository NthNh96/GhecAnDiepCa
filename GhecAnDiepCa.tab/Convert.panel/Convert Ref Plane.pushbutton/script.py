# -*- coding: utf-8 -*-
__title__ = "Link RefPlane\nto Host"
__doc__ = "Vẽ và đồng bộ Reference Plane từ file Link sang Host, đảm bảo mỗi vị trí chỉ có 1 Reference Plane (không overlap)."

import math
import System
from pyrevit import revit, DB, UI, forms, script

doc = revit.doc
uidoc = revit.uidoc
active_view = doc.ActiveView

SCHEMA_GUID = System.Guid("8B4C2E9A-3F1D-4A7B-9C2E-5D1F8A6B3E40")
SCHEMA_NAME = "LinkRefPlaneSyncData"
FIELD_REF_UID = "LinkRefPlaneUniqueId"
FIELD_LINK_UID = "LinkInstanceUniqueId"
TOL_FEET = 0.05  # ~15mm trên mặt bằng để nhận diện cùng vị trí và chống overlap


class LinkedRefPlaneFilter(UI.Selection.ISelectionFilter):
    """Chỉ cho bắt ReferencePlane thuộc file Link được chọn."""

    def __init__(self, target_link_id, link_document):
        self.target_link_id = target_link_id
        self.link_doc = link_document

    def AllowElement(self, elem):
        return elem.Id == self.target_link_id

    def AllowReference(self, reference, position):
        if reference.LinkedElementId == DB.ElementId.InvalidElementId:
            return False
        linked_elem = self.link_doc.GetElement(reference.LinkedElementId)
        return isinstance(linked_elem, DB.ReferencePlane)


def get_loaded_links(document):
    links = (
        DB.FilteredElementCollector(document)
        .OfClass(DB.RevitLinkInstance)
        .ToElements()
    )
    return [lk for lk in links if lk.GetLinkDocument() is not None]


def get_id_val(elem_id):
    return elem_id.IntegerValue if hasattr(elem_id, "IntegerValue") else elem_id.Value


def get_or_create_schema():
    schema = DB.ExtensibleStorage.Schema.Lookup(SCHEMA_GUID)
    if schema is not None:
        return schema

    builder = DB.ExtensibleStorage.SchemaBuilder(SCHEMA_GUID)
    builder.SetReadAccessLevel(DB.ExtensibleStorage.AccessLevel.Public)
    builder.SetWriteAccessLevel(DB.ExtensibleStorage.AccessLevel.Public)
    builder.SetSchemaName(SCHEMA_NAME)
    builder.AddSimpleField(FIELD_REF_UID, System.String)
    builder.AddSimpleField(FIELD_LINK_UID, System.String)
    return builder.Finish()


def tag_host_refplane(host_rp, schema, link_uid, ref_uid):
    try:
        entity = DB.ExtensibleStorage.Entity(schema)
        entity.Set[System.String](FIELD_REF_UID, str(ref_uid))
        entity.Set[System.String](FIELD_LINK_UID, str(link_uid))
        host_rp.SetEntity(entity)
    except Exception:
        pass


def read_host_refplane_tag(host_rp, schema):
    try:
        entity = host_rp.GetEntity(schema)
        if entity is None or not entity.IsValid():
            return None, None
        ref_uid = entity.Get[System.String](FIELD_REF_UID)
        link_uid = entity.Get[System.String](FIELD_LINK_UID)
        return link_uid, ref_uid
    except Exception:
        return None, None


def get_view_z(view):
    if view.GenLevel is not None:
        return view.GenLevel.Elevation
    if view.SketchPlane is not None:
        return view.SketchPlane.GetPlane().Origin.Z
    return 0.0


def xy_point(pt, z_val=0.0):
    return DB.XYZ(pt.X, pt.Y, z_val)


def compute_host_endpoints(link_rp, transform, z_val):
    p1 = transform.OfPoint(link_rp.BubbleEnd)
    p2 = transform.OfPoint(link_rp.FreeEnd)
    return xy_point(p1, z_val), xy_point(p2, z_val)


def point_to_infinite_line_dist_2d(pt, line_p1, line_p2):
    """Khoảng cách 2D (XY) từ điểm pt tới đường thẳng đi qua line_p1 - line_p2."""
    dx = line_p2.X - line_p1.X
    dy = line_p2.Y - line_p1.Y
    denom = math.hypot(dx, dy)
    if denom < 1e-9:
        return math.hypot(pt.X - line_p1.X, pt.Y - line_p1.Y)
    # | (x2-x1)*(y1-y0) - (x1-x0)*(y2-y1) | / hypot(dx, dy)
    cross = abs(dx * (line_p1.Y - pt.Y) - (line_p1.X - pt.X) * dy)
    return cross / denom


def is_same_refplane_2d(host_rp, target_p1, target_p2, tol=TOL_FEET):
    """Kiểm tra 2 ReferencePlane có nằm cùng một đường tham chiếu trên mặt bằng (2D XY) không."""
    h1 = host_rp.BubbleEnd
    h2 = host_rp.FreeEnd

    # Khoảng cách 2 đầu target tới đường thẳng của host_rp
    d1 = point_to_infinite_line_dist_2d(target_p1, h1, h2)
    d2 = point_to_infinite_line_dist_2d(target_p2, h1, h2)

    # Khoảng cách 2 đầu host_rp tới đường thẳng của target
    d3 = point_to_infinite_line_dist_2d(h1, target_p1, target_p2)
    d4 = point_to_infinite_line_dist_2d(h2, target_p1, target_p2)

    return max(d1, d2, d3, d4) <= tol


def find_matching_host_refplane(host_planes, target_p1, target_p2, tol=TOL_FEET):
    """Tìm ReferencePlane trên Host đang nằm tại vị trí trùng với target_p1 - target_p2."""
    for rp in host_planes:
        if not rp.IsValidObject:
            continue
        if is_same_refplane_2d(rp, target_p1, target_p2, tol=tol):
            return rp
    return None


def update_host_refplane_position(host_rp, target_start, target_end):
    """Cập nhật vị trí ReferencePlane trên Host tới vị trí mới."""
    delta = target_start - host_rp.BubbleEnd
    if delta.GetLength() > 1e-7:
        DB.ElementTransformUtils.MoveElement(doc, host_rp.Id, delta)

    if host_rp.BubbleEnd.DistanceTo(target_start) > 1e-5 or host_rp.FreeEnd.DistanceTo(target_end) > 1e-5:
        host_rp.BubbleEnd = target_start
        host_rp.FreeEnd = target_end


def deduplicate_host_refplanes(host_planes, tol=TOL_FEET):
    """Nếu trên Host đang có nhiều ReferencePlane bị overlap tại cùng 1 vị trí, chỉ giữ lại 1 cái."""
    kept = []
    removed_ids = []
    for rp in host_planes:
        if not rp.IsValidObject:
            continue
        dup = find_matching_host_refplane(kept, rp.BubbleEnd, rp.FreeEnd, tol=tol)
        if dup is not None:
            removed_ids.append(rp.Id)
        else:
            kept.append(rp)
    return kept, removed_ids


def main():
    if not isinstance(active_view, DB.ViewPlan):
        forms.alert("Hãy mở một khung nhìn mặt bằng (Floor/Ceiling/Structural Plan) trước khi chạy lệnh.", exitscript=True)

    links = get_loaded_links(doc)
    if not links:
        forms.alert("Không tìm thấy file Link nào đang tải trong dự án.", exitscript=True)

    # 1. Chọn file Link
    if len(links) == 1:
        selected_link = links[0]
    else:
        link_map = {
            "{} [Id: {}]".format(lk.Name, get_id_val(lk.Id)): lk
            for lk in links
        }
        chosen = forms.SelectFromList.show(
            sorted(link_map.keys()),
            title="Chọn file Link",
            multiselect=False,
        )
        if not chosen:
            script.exit()
        selected_link = link_map[chosen]

    link_doc = selected_link.GetLinkDocument()
    transform = selected_link.GetTotalTransform()
    link_uid = selected_link.UniqueId
    schema = get_or_create_schema()

    # 2. Quét / pick Reference Plane trên mặt bằng
    sel_filter = LinkedRefPlaneFilter(selected_link.Id, link_doc)
    try:
        picked_refs = uidoc.Selection.PickObjects(
            UI.Selection.ObjectType.LinkedElement,
            sel_filter,
            "Quét/pick Reference Plane của file Link (Shift: bỏ, Ctrl: thêm) -> bấm Finish",
        )
    except Exception:
        script.exit()

    if not picked_refs:
        script.exit()

    picked_planes_by_uid = {}
    for ref in picked_refs:
        rp = link_doc.GetElement(ref.LinkedElementId)
        if isinstance(rp, DB.ReferencePlane):
            picked_planes_by_uid[rp.UniqueId] = rp

    z_view = get_view_z(active_view)
    all_host_planes = list(
        DB.FilteredElementCollector(doc)
        .OfClass(DB.ReferencePlane)
        .ToElements()
    )

    # Map theo LinkRefPlaneUniqueId nếu có tag
    tagged_by_link_uid = {}
    for rp in all_host_planes:
        _, r_uid = read_host_refplane_tag(rp, schema)
        if r_uid:
            tagged_by_link_uid[r_uid] = rp

    # Các RefPlane có tag mà bên Link đã xóa (và không nằm trong danh sách pick hiện tại)
    orphans_to_delete = []
    for r_uid, host_rp in tagged_by_link_uid.items():
        if not host_rp.IsValidObject:
            continue
        if r_uid not in picked_planes_by_uid:
            link_elem = link_doc.GetElement(r_uid)
            if link_elem is None or not isinstance(link_elem, DB.ReferencePlane):
                orphans_to_delete.append(host_rp)

    unchanged_count = 0
    moved_count = 0
    added_count = 0
    deleted_count = 0
    dedup_removed_count = 0

    with revit.Transaction("Sync Reference Planes Without Overlap"):
        # (a) Xóa các RefPlane cũ trên Host nếu bên Link đã xóa
        for host_rp in orphans_to_delete:
            if host_rp.IsValidObject:
                if host_rp in all_host_planes:
                    all_host_planes.remove(host_rp)
                doc.Delete(host_rp.Id)
                deleted_count += 1

        # (b) Dọn các RefPlane đang bị overlap chồng nhau trên Host trước để mỗi vị trí chỉ còn 1
        all_host_planes, dup_ids = deduplicate_host_refplanes(all_host_planes, tol=TOL_FEET)
        for did in dup_ids:
            try:
                doc.Delete(did)
                dedup_removed_count += 1
            except Exception:
                pass

        # (c) Đồng bộ từng ReferencePlane được chọn từ file Link
        for r_uid, link_rp in picked_planes_by_uid.items():
            target_start, target_end = compute_host_endpoints(link_rp, transform, z_view)
            if target_start.DistanceTo(target_end) < 1e-6:
                continue

            # Ưu tiên tìm theo UniqueId đã gắn trước; nếu chưa có thì tìm theo vị trí 2D trên Host
            matched_host_rp = tagged_by_link_uid.get(r_uid)
            if matched_host_rp is None or not matched_host_rp.IsValidObject:
                matched_host_rp = find_matching_host_refplane(all_host_planes, target_start, target_end, tol=TOL_FEET)

            if matched_host_rp is not None and matched_host_rp.IsValidObject:
                if is_same_refplane_2d(matched_host_rp, target_start, target_end, tol=TOL_FEET):
                    tag_host_refplane(matched_host_rp, schema, link_uid, r_uid)
                    unchanged_count += 1
                else:
                    update_host_refplane_position(matched_host_rp, target_start, target_end)
                    tag_host_refplane(matched_host_rp, schema, link_uid, r_uid)
                    moved_count += 1
            else:
                # Kiểm tra lần cuối xem đã có RefPlane nào ở đúng vị trí này chưa để tránh overlap
                already_there = find_matching_host_refplane(all_host_planes, target_start, target_end, tol=TOL_FEET)
                if already_there is not None and already_there.IsValidObject:
                    tag_host_refplane(already_there, schema, link_uid, r_uid)
                    unchanged_count += 1
                else:
                    new_rp = doc.Create.NewReferencePlane(target_start, target_end, DB.XYZ.BasisZ, active_view)
                    tag_host_refplane(new_rp, schema, link_uid, r_uid)
                    all_host_planes.append(new_rp)
                    added_count += 1

    forms.alert(
        "Hoàn tất đồng bộ (không overlap)!\n"
        "- Giữ nguyên: {}\n"
        "- Điều chỉnh vị trí: {}\n"
        "- Vẽ bổ sung: {}\n"
        "- Xóa do Link xóa: {}\n"
        "- Gộp bản trùng chồng lấn: {}".format(
            unchanged_count, moved_count, added_count, deleted_count, dedup_removed_count
        ),
        title="Kết quả đồng bộ",
    )


if __name__ == "__main__":
    main()