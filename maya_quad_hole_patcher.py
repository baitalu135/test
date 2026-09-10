"""
Maya Quad Hole Patcher

Select a closed border edge loop on one polygon mesh, then run:

    import maya_quad_hole_patcher as qhp
    qhp.show_ui()

Optional corner control:
Select the border edges and exactly four border vertices. The four vertices are
used as patch corners in loop order. If no vertices are selected, corners are
estimated from boundary curvature.

This script is intentionally dependency-free and uses maya.cmds so it can run
from Maya's Script Editor or from a shelf button.
"""

from __future__ import print_function

import math
import re

import maya.cmds as cmds
import maya.api.OpenMaya as om


WINDOW_NAME = "quadHolePatcherWindow"
LAST_OPERATION = None


def _node_exists(node):
    return bool(node) and cmds.objExists(node)


def _delete_node_if_exists(node):
    if _node_exists(node):
        cmds.delete(node)


def _unique_backup_name(mesh):
    return "{0}_qhpBefore".format(_safe_node_name(mesh))


def _remove_last_backup():
    global LAST_OPERATION
    if LAST_OPERATION and _node_exists(LAST_OPERATION.get("backup")):
        _delete_node_if_exists(LAST_OPERATION.get("backup"))
    LAST_OPERATION = None


def _start_tracked_operation(mesh, mode, selection):
    global LAST_OPERATION
    _remove_last_backup()
    backup = cmds.duplicate(mesh, name=_unique_backup_name(mesh), returnRootsOnly=True)[0]
    cmds.hide(backup)
    try:
        cmds.setAttr(backup + ".template", 1)
    except Exception:
        pass
    LAST_OPERATION = {
        "backup": backup,
        "mesh": mesh,
        "mesh_leaf": mesh.split("|")[-1],
        "mode": mode,
        "selection": list(selection),
        "result": None,
    }
    if selection:
        cmds.select(selection, replace=True)


def _finish_tracked_operation(result):
    if LAST_OPERATION is not None:
        LAST_OPERATION["result"] = result


def restore_last_patch(select_restored=True):
    """Delete the last generated result and restore the hidden pre-run mesh copy."""
    global LAST_OPERATION
    if not LAST_OPERATION:
        cmds.warning("No Quad Hole Patcher operation is available to restore.")
        return None

    operation = dict(LAST_OPERATION)
    LAST_OPERATION = None
    result = operation.get("result")
    backup = operation.get("backup")
    mesh = operation.get("mesh")
    mesh_leaf = operation.get("mesh_leaf")
    restored = None

    if _node_exists(result):
        _delete_node_if_exists(result)

    if _node_exists(mesh):
        _delete_node_if_exists(backup)
        restored = mesh
    elif _node_exists(backup):
        try:
            cmds.setAttr(backup + ".template", 0)
        except Exception:
            pass
        cmds.showHidden(backup)
        restored = cmds.rename(backup, mesh_leaf)

    if restored and select_restored and _node_exists(restored):
        cmds.select(restored, replace=True)

    print("Quad Hole Patcher: restored the mesh state before the last patch.")
    return operation


def _safe_node_name(name):
    cleaned = name.split("|")[-1]
    cleaned = cleaned.replace(":", "_").replace(".", "_")
    cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", cleaned)
    return cleaned or "mesh"


def _component_mesh_name(component):
    return component.split(".")[0]


def _edge_id(component):
    match = re.search(r"\.e\[(\d+)\]$", component)
    if not match:
        raise ValueError("Not an edge component: {0}".format(component))
    return int(match.group(1))


def _vertex_id(component):
    match = re.search(r"\.vtx\[(\d+)\]$", component)
    if not match:
        raise ValueError("Not a vertex component: {0}".format(component))
    return int(match.group(1))


def _face_id(component):
    match = re.search(r"\.f\[(\d+)\]$", component)
    if not match:
        raise ValueError("Not a face component: {0}".format(component))
    return int(match.group(1))


def _edge_vertices(mesh, edge_id):
    info = cmds.polyInfo("{0}.e[{1}]".format(mesh, edge_id), edgeToVertex=True)
    if not info:
        raise RuntimeError("Could not query edge vertices for edge {0}".format(edge_id))
    values = [int(v) for v in re.findall(r"\d+", info[0])]
    return values[-2], values[-1]


def _edge_face_count(mesh, edge_id):
    info = cmds.polyInfo("{0}.e[{1}]".format(mesh, edge_id), edgeToFace=True)
    if not info:
        raise RuntimeError("Could not query edge faces for edge {0}".format(edge_id))
    values = [int(v) for v in re.findall(r"\d+", info[0])]
    return max(0, len(values) - 1)


def _edge_faces(mesh, edge_id):
    info = cmds.polyInfo("{0}.e[{1}]".format(mesh, edge_id), edgeToFace=True)
    if not info:
        raise RuntimeError("Could not query edge faces for edge {0}".format(edge_id))
    values = [int(v) for v in re.findall(r"\d+", info[0])]
    return values[1:]


def _face_vertices(mesh, face_id):
    info = cmds.polyInfo("{0}.f[{1}]".format(mesh, face_id), faceToVertex=True)
    if not info:
        raise RuntimeError("Could not query face vertices for face {0}".format(face_id))
    values = [int(v) for v in re.findall(r"\d+", info[0])]
    return values[1:]


def _edge_direction_in_face(mesh, face_id, start_vertex, end_vertex):
    vertices = _face_vertices(mesh, face_id)
    count = len(vertices)
    for index, vertex_id in enumerate(vertices):
        next_vertex = vertices[(index + 1) % count]
        if vertex_id == start_vertex and next_vertex == end_vertex:
            return 1
        if vertex_id == end_vertex and next_vertex == start_vertex:
            return -1
    return 0


def _point(mesh, vertex_id):
    return cmds.pointPosition("{0}.vtx[{1}]".format(mesh, vertex_id), world=True)


def _bbox_size(points):
    mins = [min(point[i] for point in points) for i in range(3)]
    maxs = [max(point[i] for point in points) for i in range(3)]
    return [maxs[i] - mins[i] for i in range(3)]


def _v_add(a, b):
    return [a[0] + b[0], a[1] + b[1], a[2] + b[2]]


def _v_sub(a, b):
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]


def _v_mul(a, s):
    return [a[0] * s, a[1] * s, a[2] * s]


def _v_len(a):
    return math.sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2])


def _v_dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _v_cross(a, b):
    return [
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    ]


def _v_normalize(a):
    length = _v_len(a)
    if length <= 1e-8:
        return [0.0, 0.0, 0.0]
    return [a[0] / length, a[1] / length, a[2] / length]


def _v_lerp(a, b, t):
    return [
        a[0] + (b[0] - a[0]) * t,
        a[1] + (b[1] - a[1]) * t,
        a[2] + (b[2] - a[2]) * t,
    ]


def _distance(a, b):
    return _v_len(_v_sub(a, b))


def _point_is_near_any(point, candidates, tolerance):
    tolerance_sq = tolerance * tolerance
    for candidate in candidates:
        delta = _v_sub(point, candidate)
        if _v_dot(delta, delta) <= tolerance_sq:
            return True
    return False


def _ordered_loop_from_edges(mesh, edge_ids):
    adjacency = {}
    for edge_id in edge_ids:
        a, b = _edge_vertices(mesh, edge_id)
        adjacency.setdefault(a, []).append(b)
        adjacency.setdefault(b, []).append(a)

    bad_vertices = [v for v, neighbors in adjacency.items() if len(neighbors) != 2]
    if bad_vertices:
        raise RuntimeError(
            "Selected edges must form one closed border loop. "
            "Found non-loop vertices: {0}".format(bad_vertices[:8])
        )

    start = min(adjacency)
    loop = [start]
    previous = None
    current = start

    for _ in range(len(adjacency) + 1):
        candidates = adjacency[current]
        next_vertex = candidates[0] if candidates[0] != previous else candidates[1]
        if next_vertex == start:
            break
        loop.append(next_vertex)
        previous, current = current, next_vertex
    else:
        raise RuntimeError("Could not close the selected edge loop.")

    if len(loop) != len(adjacency):
        raise RuntimeError("Selection appears to contain multiple loops or branches.")

    return loop


def _validate_border_edges(mesh, edge_ids):
    non_border = [edge_id for edge_id in edge_ids if _edge_face_count(mesh, edge_id) != 1]
    if non_border:
        raise RuntimeError(
            "Selected edges must be open border edges around a hole. "
            "These edges are not border edges: {0}".format(non_border[:8])
        )


def _mesh_dag_path(mesh):
    selection = om.MSelectionList()
    selection.add(mesh)
    dag = selection.getDagPath(0)
    if dag.node().hasFn(om.MFn.kTransform):
        dag.extendToShape()
    return dag


def _average_face_normal(mesh, face_ids):
    if not face_ids:
        return [0.0, 0.0, 0.0]
    mesh_fn = om.MFnMesh(_mesh_dag_path(mesh))
    normal = om.MVector()
    for face_id in sorted(set(face_ids)):
        try:
            normal += mesh_fn.getPolygonNormal(face_id, om.MSpace.kWorld)
        except Exception:
            pass
    return _v_normalize([normal.x, normal.y, normal.z])


def _face_count(mesh):
    return int(cmds.polyEvaluate(mesh, face=True))


def _face_components(mesh, face_ids):
    return ["{0}.f[{1}]".format(mesh, face_id) for face_id in face_ids]


def _reverse_faces_if_opposite(mesh, face_ids, target_normal):
    if not face_ids or _v_len(target_normal) <= 1e-8:
        return False
    current_normal = _average_face_normal(mesh, face_ids)
    if _v_len(current_normal) <= 1e-8:
        return False
    if _v_dot(current_normal, target_normal) >= 0.0:
        return False
    cmds.polyNormal(_face_components(mesh, face_ids), normalMode=0, userNormalMode=0, constructionHistory=False)
    return True


def _average_border_neighbor_normal(mesh, edge_ids):
    face_ids = []
    for edge_id in edge_ids:
        face_ids.extend(_edge_faces(mesh, edge_id))
    return _average_face_normal(mesh, face_ids)


def _edge_id_map(mesh, edge_ids):
    result = {}
    for edge_id in edge_ids:
        a, b = _edge_vertices(mesh, edge_id)
        result[frozenset((a, b))] = edge_id
    return result


def _should_reverse_for_manifold_winding(mesh, edge_ids, loop, ignored_face_ids=None):
    ignored = set(ignored_face_ids or [])
    edge_map = _edge_id_map(mesh, edge_ids)
    score = 0
    checked = 0

    for index, start_vertex in enumerate(loop):
        end_vertex = loop[(index + 1) % len(loop)]
        edge_id = edge_map.get(frozenset((start_vertex, end_vertex)))
        if edge_id is None:
            continue

        neighbor_faces = [face_id for face_id in _edge_faces(mesh, edge_id) if face_id not in ignored]
        if len(neighbor_faces) != 1:
            continue

        direction = _edge_direction_in_face(mesh, neighbor_faces[0], start_vertex, end_vertex)
        if direction == 0:
            continue

        # The patch boundary initially follows loop direction. A manifold-oriented
        # neighbor must traverse the shared edge in the opposite direction.
        score += direction
        checked += 1

    if checked == 0:
        return None
    return score > 0


def _path_between_indices(loop, start_index, end_index):
    if end_index >= start_index:
        return loop[start_index : end_index + 1]
    return loop[start_index:] + loop[: end_index + 1]


def _polyline_length(points):
    return sum(_distance(points[i], points[i + 1]) for i in range(len(points) - 1))


def _resample_polyline(points, segments):
    if segments < 1:
        raise ValueError("segments must be greater than zero")
    if len(points) < 2:
        raise ValueError("polyline must have at least two points")

    lengths = [0.0]
    for i in range(1, len(points)):
        lengths.append(lengths[-1] + _distance(points[i - 1], points[i]))

    total = lengths[-1]
    if total <= 1e-8:
        return [points[0] for _ in range(segments + 1)]

    result = []
    cursor = 0
    for sample in range(segments + 1):
        target = total * (float(sample) / float(segments))
        while cursor < len(lengths) - 2 and lengths[cursor + 1] < target:
            cursor += 1
        span = lengths[cursor + 1] - lengths[cursor]
        t = 0.0 if span <= 1e-8 else (target - lengths[cursor]) / span
        result.append(_v_lerp(points[cursor], points[cursor + 1], t))
    return result


def _sample_side_points(side_points, segments):
    current_segments = len(side_points) - 1
    if current_segments == segments:
        return [list(point) for point in side_points]
    return _resample_polyline(side_points, segments)


def _corner_score(points, index):
    count = len(points)
    prev_point = points[(index - 1) % count]
    point = points[index]
    next_point = points[(index + 1) % count]
    a = _v_sub(prev_point, point)
    b = _v_sub(next_point, point)
    la = _v_len(a)
    lb = _v_len(b)
    if la <= 1e-8 or lb <= 1e-8:
        return 0.0
    dot = max(-1.0, min(1.0, (a[0] * b[0] + a[1] * b[1] + a[2] * b[2]) / (la * lb)))
    angle = math.acos(dot)
    return abs(math.pi - angle)


def _auto_corner_indices(points):
    count = len(points)
    if count < 4:
        raise RuntimeError("The border loop needs at least four vertices.")

    scores = [_corner_score(points, i) for i in range(count)]
    candidates = sorted(range(count), key=lambda i: scores[i], reverse=True)
    min_gap = max(1, count // 8)
    chosen = []

    for candidate in candidates:
        if all(min((candidate - c) % count, (c - candidate) % count) >= min_gap for c in chosen):
            chosen.append(candidate)
            if len(chosen) == 4:
                break

    if len(chosen) < 4:
        step = count / 4.0
        chosen = [int(round(i * step)) % count for i in range(4)]

    return sorted(chosen)


def _selected_edges_and_corners():
    selection = cmds.ls(selection=True, flatten=True) or []
    edges = cmds.filterExpand(selection, selectionMask=32, expand=True) or []
    vertices = cmds.filterExpand(selection, selectionMask=31, expand=True) or []

    if not edges:
        raise RuntimeError("Select the hole border edges directly. Border mode no longer converts objects or faces.")

    meshes = sorted({_component_mesh_name(edge) for edge in edges})
    if len(meshes) != 1:
        raise RuntimeError("Select edges from exactly one mesh.")

    mesh = meshes[0]
    edge_ids = sorted({_edge_id(edge) for edge in edges})
    corner_ids = []
    for vertex in vertices:
        if _component_mesh_name(vertex) == mesh:
            corner_ids.append(_vertex_id(vertex))

    return mesh, edge_ids, sorted(set(corner_ids))


def _build_grid_points(mesh, loop, corner_ids, spans_u, spans_v):
    boundary_points = [_point(mesh, vertex_id) for vertex_id in loop]
    return _build_grid_points_from_loop_points(loop, boundary_points, corner_ids, spans_u, spans_v)


def _build_grid_points_from_loop_points(loop, boundary_points, corner_ids, spans_u, spans_v):

    if corner_ids:
        if len(corner_ids) != 4:
            raise RuntimeError("Select either zero corner vertices or exactly four corner vertices.")
        corner_indices = []
        for corner_id in corner_ids:
            if corner_id not in loop:
                raise RuntimeError("Corner vertex {0} is not on the selected border loop.".format(corner_id))
            corner_indices.append(loop.index(corner_id))
        corner_indices = sorted(corner_indices)
    else:
        corner_indices = _auto_corner_indices(boundary_points)

    side_vertex_ids = []
    side_points = []
    for i in range(4):
        start = corner_indices[i]
        end = corner_indices[(i + 1) % 4]
        ids = _path_between_indices(loop, start, end)
        side_vertex_ids.append(ids)
        side_points.append([boundary_points[loop.index(vertex_id)] for vertex_id in ids])

    original_spans_u = spans_u
    original_spans_v = spans_v
    if spans_u < 1:
        spans_u = max(len(side_vertex_ids[0]) - 1, len(side_vertex_ids[2]) - 1, 1)
    if spans_v < 1:
        spans_v = max(len(side_vertex_ids[1]) - 1, len(side_vertex_ids[3]) - 1, 1)

    bottom = _sample_side_points(side_points[0], spans_u)
    right = _sample_side_points(side_points[1], spans_v)
    top = list(reversed(_sample_side_points(side_points[2], spans_u)))
    left = list(reversed(_sample_side_points(side_points[3], spans_v)))

    p00 = bottom[0]
    p10 = bottom[-1]
    p11 = top[-1]
    p01 = top[0]

    grid = []
    for y in range(spans_v + 1):
        v = float(y) / float(spans_v)
        row = []
        for x in range(spans_u + 1):
            u = float(x) / float(spans_u)
            c_bottom_top = _v_add(_v_mul(bottom[x], 1.0 - v), _v_mul(top[x], v))
            c_left_right = _v_add(_v_mul(left[y], 1.0 - u), _v_mul(right[y], u))
            blend = _v_add(
                _v_add(_v_mul(p00, (1.0 - u) * (1.0 - v)), _v_mul(p10, u * (1.0 - v))),
                _v_add(_v_mul(p01, (1.0 - u) * v), _v_mul(p11, u * v)),
            )
            row.append(_v_sub(_v_add(c_bottom_top, c_left_right), blend))
        grid.append(row)

    # For simple 4-sided holes with auto spans, preserve boundary vertex positions exactly.
    # This avoids tiny resampling differences from preventing a clean merge.
    if original_spans_u < 1:
        for x, point in enumerate(bottom):
            grid[0][x] = list(point)
        for x, point in enumerate(top):
            grid[-1][x] = list(point)
    if original_spans_v < 1:
        for y, point in enumerate(left):
            grid[y][0] = list(point)
        for y, point in enumerate(right):
            grid[y][-1] = list(point)

    return grid, corner_indices, spans_u, spans_v


def _relax_grid(grid, iterations, strength):
    if iterations <= 0 or strength <= 0.0:
        return grid

    height = len(grid)
    width = len(grid[0])
    current = [[list(p) for p in row] for row in grid]

    for _ in range(iterations):
        next_grid = [[list(p) for p in row] for row in current]
        for y in range(1, height - 1):
            for x in range(1, width - 1):
                average = _v_mul(
                    _v_add(
                        _v_add(current[y - 1][x], current[y + 1][x]),
                        _v_add(current[y][x - 1], current[y][x + 1]),
                    ),
                    0.25,
                )
                next_grid[y][x] = _v_lerp(current[y][x], average, strength)
        current = next_grid

    return current


def _assign_default_shader(mesh):
    if cmds.objExists("initialShadingGroup"):
        try:
            cmds.sets(mesh, edit=True, forceElement="initialShadingGroup")
        except Exception:
            pass


def _clean_mesh_display(mesh):
    try:
        _assign_default_shader(mesh)
        cmds.polySoftEdge(mesh, angle=180, constructionHistory=False)
        cmds.polyMergeVertex(mesh, distance=0.0001, alwaysMergeTwoVertices=False, constructionHistory=False)
        cmds.delete(mesh, constructionHistory=True)
    except Exception as exc:
        cmds.warning("Mesh cleanup skipped: {0}".format(exc))


def _grid_boundary_points(grid):
    points = []
    width = len(grid[0])
    height = len(grid)

    for x in range(width):
        points.append(grid[0][x])
    for y in range(1, height):
        points.append(grid[y][width - 1])
    if height > 1:
        for x in range(width - 2, -1, -1):
            points.append(grid[height - 1][x])
    if width > 1:
        for y in range(height - 2, 0, -1):
            points.append(grid[y][0])

    unique = []
    for point in points:
        if not _point_is_near_any(point, unique, 1e-8):
            unique.append(point)
    return unique


def _warn_if_patch_boundary_unmerged(mesh, grid, tolerance=0.0002):
    boundary_points = _grid_boundary_points(grid)
    if not boundary_points:
        return

    unmatched_edges = []
    edge_count = int(cmds.polyEvaluate(mesh, edge=True))
    for edge_id in range(edge_count):
        try:
            if _edge_face_count(mesh, edge_id) != 1:
                continue
            a, b = _edge_vertices(mesh, edge_id)
            pa = _point(mesh, a)
            pb = _point(mesh, b)
            if _point_is_near_any(pa, boundary_points, tolerance) and _point_is_near_any(pb, boundary_points, tolerance):
                unmatched_edges.append(edge_id)
        except Exception:
            continue

    if unmatched_edges:
        message = (
            "Quad Hole Patcher: {0} patch boundary edge(s) appear unmerged. "
            "Check merge distance, border selection, or overlapping vertices. Edge examples: {1}".format(
                len(unmatched_edges), unmatched_edges[:12]
            )
        )
        cmds.warning(message)
        cmds.confirmDialog(
            title="Quad Hole Patcher Warning",
            message=message,
            button=["OK"],
            defaultButton="OK",
            icon="warning",
        )


def _grid_average_normal(grid):
    spans_v = len(grid) - 1
    spans_u = len(grid[0]) - 1
    normal = [0.0, 0.0, 0.0]
    for y in range(spans_v):
        for x in range(spans_u):
            a = grid[y][x]
            b = grid[y][x + 1]
            d = grid[y + 1][x]
            face_normal = _v_cross(_v_sub(b, a), _v_sub(d, a))
            normal = _v_add(normal, face_normal)
    return _v_normalize(normal)


def _should_reverse_grid_winding(grid, target_normal):
    patch_normal = _grid_average_normal(grid)
    if _v_len(patch_normal) <= 1e-8 or _v_len(target_normal) <= 1e-8:
        return False
    return _v_dot(patch_normal, target_normal) < 0.0


def _create_patch_mesh(name, grid, reverse_winding=False):
    spans_v = len(grid) - 1
    spans_u = len(grid[0]) - 1

    vertices = []
    for row in grid:
        vertices.extend(row)

    mesh_vertices = om.MPointArray()
    for vertex in vertices:
        mesh_vertices.append(om.MPoint(vertex[0], vertex[1], vertex[2]))

    face_counts = om.MIntArray()
    face_connects = om.MIntArray()
    faces = []
    for y in range(spans_v):
        for x in range(spans_u):
            a = y * (spans_u + 1) + x
            b = a + 1
            c = a + (spans_u + 1) + 1
            d = a + (spans_u + 1)
            if reverse_winding:
                faces.append([a, d, c, b])
            else:
                faces.append([a, b, c, d])
    for face in faces:
        face_counts.append(4)
        for vertex_id in face:
            face_connects.append(vertex_id)

    mesh_fn = om.MFnMesh()
    mesh_object = mesh_fn.create(mesh_vertices, face_counts, face_connects)
    dag = om.MDagPath.getAPathTo(mesh_object)
    transform = dag.transform()
    transform_fn = om.MFnDagNode(transform)
    created = transform_fn.fullPathName()
    created = cmds.rename(created, name)
    _clean_mesh_display(created)
    return created


def patch_selected_border(spans_u=0, spans_v=0, relax_iterations=2, relax_strength=0.35, merge_to_source=True):
    """Patch the currently selected border edge loop with a quad grid."""
    mesh, edge_ids, corner_ids = _selected_edges_and_corners()
    _validate_border_edges(mesh, edge_ids)
    loop = _ordered_loop_from_edges(mesh, edge_ids)
    grid, corner_indices, final_u, final_v = _build_grid_points(mesh, loop, corner_ids, spans_u, spans_v)
    target_normal = _average_border_neighbor_normal(mesh, edge_ids)
    reverse_for_manifold = _should_reverse_for_manifold_winding(mesh, edge_ids, loop)
    return _patch_grid_to_mesh(
        mesh,
        grid,
        corner_indices,
        final_u,
        final_v,
        relax_iterations,
        relax_strength,
        merge_to_source,
        target_normal,
        reverse_for_manifold,
    )


def _patch_grid_to_mesh(
    mesh,
    grid,
    corner_indices,
    final_u,
    final_v,
    relax_iterations,
    relax_strength,
    merge_to_source,
    target_normal=None,
    reverse_for_manifold=None,
):
    grid = _relax_grid(grid, int(relax_iterations), float(relax_strength))
    source_name = _safe_node_name(mesh)
    patch_name = "{0}_quadPatch".format(source_name)
    if reverse_for_manifold is None:
        reverse_winding = _should_reverse_grid_winding(grid, target_normal or [0.0, 0.0, 0.0])
    else:
        reverse_winding = bool(reverse_for_manifold)
    patch = _create_patch_mesh(patch_name, grid, reverse_winding=reverse_winding)
    patch_face_count = _face_count(patch)
    patch_face_ids = list(range(patch_face_count))
    if reverse_for_manifold is None:
        _reverse_faces_if_opposite(patch, patch_face_ids, target_normal or [0.0, 0.0, 0.0])

    result = patch
    if merge_to_source:
        source_face_count = _face_count(mesh)
        result = cmds.polyUnite(mesh, patch, constructionHistory=False, mergeUVSets=True, name=source_name + "_patched")[0]
        _clean_mesh_display(result)
        merged_patch_face_ids = list(range(source_face_count, source_face_count + patch_face_count))
        if reverse_for_manifold is None:
            _reverse_faces_if_opposite(result, merged_patch_face_ids, target_normal or [0.0, 0.0, 0.0])
        _clean_mesh_display(result)
        _warn_if_patch_boundary_unmerged(result, grid)

    cmds.select(result, replace=True)
    print(
        "Quad Hole Patcher: created {0}x{1} quad patch. Corners at loop indices {2}.".format(
            final_u, final_v, corner_indices
        )
    )
    return result


def patch_selected_faces(spans_u=0, spans_v=0, relax_iterations=2, relax_strength=0.35, merge_to_source=True):
    """Delete the selected face island, then quad-patch its border."""
    selection = cmds.ls(selection=True, flatten=True) or []
    faces = cmds.filterExpand(selection, selectionMask=34, expand=True) or []
    vertices = cmds.filterExpand(selection, selectionMask=31, expand=True) or []
    if not faces:
        raise RuntimeError("Select one face island first.")

    meshes = sorted({_component_mesh_name(face) for face in faces})
    if len(meshes) != 1:
        raise RuntimeError("Select faces from exactly one mesh.")
    mesh = meshes[0]
    selected_face_ids = sorted({_face_id(face) for face in faces})
    target_normal = _average_face_normal(mesh, selected_face_ids)

    border_edges = cmds.polyListComponentConversion(faces, toEdge=True, border=True) or []
    border_edges = cmds.filterExpand(border_edges, selectionMask=32, expand=True) or []
    if not border_edges:
        raise RuntimeError("Could not find a border around the selected faces.")

    edge_ids = sorted({_edge_id(edge) for edge in border_edges if _component_mesh_name(edge) == mesh})
    loop = _ordered_loop_from_edges(mesh, edge_ids)
    reverse_for_manifold = _should_reverse_for_manifold_winding(
        mesh, edge_ids, loop, ignored_face_ids=selected_face_ids
    )
    boundary_points = [_point(mesh, vertex_id) for vertex_id in loop]
    corner_ids = []
    for vertex in vertices:
        if _component_mesh_name(vertex) == mesh:
            corner_ids.append(_vertex_id(vertex))
    corner_ids = sorted(set(corner_ids))
    grid, corner_indices, final_u, final_v = _build_grid_points_from_loop_points(
        loop, boundary_points, corner_ids, spans_u, spans_v
    )

    cmds.delete(faces)
    return _patch_grid_to_mesh(
        mesh,
        grid,
        corner_indices,
        final_u,
        final_v,
        relax_iterations,
        relax_strength,
        merge_to_source,
        target_normal,
        reverse_for_manifold,
    )


def _ui_values():
    return {
        "spans_u": cmds.intFieldGrp("qhpSpansU", query=True, value1=True),
        "spans_v": cmds.intFieldGrp("qhpSpansV", query=True, value1=True),
        "relax_iterations": cmds.intFieldGrp("qhpRelaxIterations", query=True, value1=True),
        "relax_strength": cmds.floatSliderGrp("qhpRelaxStrength", query=True, value=True),
        "merge_to_source": cmds.checkBoxGrp("qhpMergeToSource", query=True, value1=True),
    }


def _selected_face_mesh():
    selection = cmds.ls(selection=True, flatten=True) or []
    faces = cmds.filterExpand(selection, selectionMask=34, expand=True) or []
    if not faces:
        raise RuntimeError("Select one face island first.")
    meshes = sorted({_component_mesh_name(face) for face in faces})
    if len(meshes) != 1:
        raise RuntimeError("Select faces from exactly one mesh.")
    return meshes[0]


def _run_border_operation(selection=None):
    values = _ui_values()
    if selection:
        cmds.select(selection, replace=True)
    current_selection = cmds.ls(selection=True, flatten=True) or []
    mesh, _, _ = _selected_edges_and_corners()
    _start_tracked_operation(mesh, "border", current_selection)
    result = patch_selected_border(**values)
    _finish_tracked_operation(result)
    return result


def _run_faces_operation(selection=None):
    values = _ui_values()
    if selection:
        cmds.select(selection, replace=True)
    current_selection = cmds.ls(selection=True, flatten=True) or []
    mesh = _selected_face_mesh()
    _start_tracked_operation(mesh, "faces", current_selection)
    result = patch_selected_faces(**values)
    _finish_tracked_operation(result)
    return result


def _run_from_ui(*_):
    try:
        cmds.undoInfo(openChunk=True)
        _run_border_operation()
    except Exception as exc:
        _remove_last_backup()
        cmds.warning(str(exc))
        raise
    finally:
        cmds.undoInfo(closeChunk=True)


def _run_faces_from_ui(*_):
    try:
        cmds.undoInfo(openChunk=True)
        _run_faces_operation()
    except Exception as exc:
        _remove_last_backup()
        cmds.warning(str(exc))
        raise
    finally:
        cmds.undoInfo(closeChunk=True)


def _restore_from_ui(*_):
    try:
        cmds.undoInfo(openChunk=True)
        restore_last_patch(select_restored=True)
    finally:
        cmds.undoInfo(closeChunk=True)


def _rebuild_from_ui(*_):
    global LAST_OPERATION
    if not LAST_OPERATION:
        cmds.warning("No Quad Hole Patcher operation is available to rebuild.")
        return None

    operation = dict(LAST_OPERATION)
    try:
        cmds.undoInfo(openChunk=True)
        restore_last_patch(select_restored=False)
        selection = operation.get("selection") or []
        mode = operation.get("mode")
        if mode == "faces":
            return _run_faces_operation(selection)
        return _run_border_operation(selection)
    except Exception as exc:
        _remove_last_backup()
        cmds.warning(str(exc))
        raise
    finally:
        cmds.undoInfo(closeChunk=True)


def show_ui():
    if cmds.window(WINDOW_NAME, exists=True):
        cmds.deleteUI(WINDOW_NAME)

    window = cmds.window(WINDOW_NAME, title="Quad Hole Patcher", sizeable=False)
    cmds.columnLayout(adjustableColumn=True, rowSpacing=8, columnAttach=("both", 10))
    cmds.text(label="Select one closed border edge loop. Optionally also select exactly four corner vertices.")
    cmds.separator(height=8, style="in")
    cmds.intFieldGrp("qhpSpansU", label="U spans (0 = auto)", value1=0)
    cmds.intFieldGrp("qhpSpansV", label="V spans (0 = auto)", value1=0)
    cmds.intFieldGrp("qhpRelaxIterations", label="Relax iterations", value1=0)
    cmds.floatSliderGrp(
        "qhpRelaxStrength",
        label="Relax strength",
        field=True,
        minValue=0.0,
        maxValue=1.0,
        fieldMinValue=0.0,
        fieldMaxValue=1.0,
        value=0.0,
    )
    cmds.checkBoxGrp("qhpMergeToSource", label="Merge to source mesh", value1=True)
    cmds.separator(height=8, style="in")
    cmds.button(label="Patch Selected Border", height=34, command=_run_from_ui)
    cmds.button(label="Delete Selected Faces and Patch", height=34, command=_run_faces_from_ui)
    cmds.separator(height=8, style="in")
    cmds.button(
        label="Rebuild Last Patch With Current Settings",
        height=34,
        command=_rebuild_from_ui,
        backgroundColor=(0.42, 0.86, 0.68),
        enableBackground=True,
    )
    cmds.button(
        label="Restore/Delete Last Patch",
        height=34,
        command=_restore_from_ui,
        backgroundColor=(0.86, 0.24, 0.24),
        enableBackground=True,
    )
    cmds.setParent("..")
    cmds.showWindow(window)
    return window


if __name__ == "__main__":
    show_ui()
