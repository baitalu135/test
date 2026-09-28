"""
ZBrush-like Divide tool for Autodesk Maya.

How to use:
1. In Maya, open Script Editor > Python tab.
2. Execute this file, or paste and run:

   import sys
   sys.path.append(r"C:\\Users\\atoyr\\Documents\\Codex\\2026-08-16\\new-chat\\outputs")
   import zbrush_divide_maya
   zbrush_divide_maya.show()

What it does:
- Tags the selected polygon mesh as SDiv level 1.
- Recreates a missing ZDiv group when an already-tagged committed mesh is initialized again.
- Divide creates a new higher-resolution mesh level.
- Smt ON uses Maya polySmooth continuity 1.0 and allows hard edges to smooth.
- Smt OFF uses Maya polySmooth continuity 0.0 and preserves hard edges.
- Lower/Higher/SDiv switch visibility between stored mesh levels.
- Delete Lower/Delete Higher remove stored levels around the active level.
- Commit Current SDiv removes level-history meshes while optionally retaining
  the original lowest level as a hidden pre-Divide model, then removes the
  ZDiv management group and resets the committed mesh to SDiv level 1.
- Keep Previous SDiv Levels can be disabled to reduce memory and scene weight.
- Crease selected edges with a Maya crease value and a ZBrush-like CreaseLvl.
- Select all creased edges on the selected mesh.
- Feature-aware decimation protects high-curvature silhouette features while
  reducing flatter areas first.
- Smart Remesh uses Maya Retopologize to rebuild the mesh while preserving
  silhouette features, with quad or triangle output.
- Smart Remesh automatically limits processing to selected faces and locks the
  shared boundary; object selection processes the complete mesh.
- Optimize Planar Topology removes redundant coplanar edges, triangulates any
  resulting n-gons, and merges compatible triangle pairs back into quads.

Limitations:
- This is a practical Maya approximation, not ZBrush's internal sculpting
  multiresolution engine. Edits made on one level are not automatically
  propagated as sculpt deltas to other levels.
"""

import time

import maya.cmds as cmds
try:
    import maya.api.OpenMaya as om
except Exception:
    om = None


WINDOW_NAME = "zbrushDivideForMayaWindow"
DIVIDE_WARNING_FACES = 2000000
ATTR_ASSET_ID = "zdivAssetId"
ATTR_LEVEL = "zdivLevel"
ATTR_GROUP = "zdivGroup"
ATTR_CREASE_LEVEL = "zdivCreaseLevel"
ZDIV_ATTRS = (
    ATTR_ASSET_ID,
    ATTR_LEVEL,
    ATTR_GROUP,
    ATTR_CREASE_LEVEL,
)

_OPERATION_STARTED = False
_SMART_COUNT_STATE = {
    "current": None,
    "target": 5000,
    "result": None,
    "scope": "No mesh selected",
}


def _open_operation_chunk(name):
    global _OPERATION_STARTED
    cmds.undoInfo(openChunk=True, chunkName="ZDivTool_{0}".format(name))
    _OPERATION_STARTED = True


def _close_operation_chunk():
    cmds.undoInfo(closeChunk=True)


def _long_name(node):
    matches = cmds.ls(node, long=True) or []
    return matches[0] if matches else node


def _selected_transform():
    selection = cmds.ls(selection=True, long=True) or []
    if not selection:
        raise RuntimeError("ポリゴンメッシュを1つ選択してください。")

    objects = cmds.ls(selection, objectsOnly=True, long=True) or []
    node = objects[0] if objects else selection[0].split(".", 1)[0]
    if cmds.nodeType(node) == "mesh":
        parents = cmds.listRelatives(node, parent=True, fullPath=True) or []
        if not parents:
            raise RuntimeError("選択メッシュのtransformが見つかりません。")
        node = parents[0]

    shapes = cmds.listRelatives(node, shapes=True, noIntermediate=True, fullPath=True) or []
    mesh_shapes = [shape for shape in shapes if cmds.nodeType(shape) == "mesh"]
    if not mesh_shapes:
        raise RuntimeError("ポリゴンメッシュのtransformを選択してください。")

    return _long_name(node)


def _has_attr(node, attr):
    return cmds.objExists("{0}.{1}".format(node, attr))


def _get_string_attr(node, attr):
    if not _has_attr(node, attr):
        return None
    return cmds.getAttr("{0}.{1}".format(node, attr))


def _get_int_attr(node, attr):
    if not _has_attr(node, attr):
        return None
    return int(cmds.getAttr("{0}.{1}".format(node, attr)))


def _ensure_string_attr(node, attr, value):
    if not _has_attr(node, attr):
        cmds.addAttr(node, longName=attr, dataType="string")
    cmds.setAttr("{0}.{1}".format(node, attr), value, type="string")


def _ensure_int_attr(node, attr, value):
    if not _has_attr(node, attr):
        cmds.addAttr(node, longName=attr, attributeType="long")
    cmds.setAttr("{0}.{1}".format(node, attr), int(value))


def _mesh_shapes(node):
    shapes = cmds.listRelatives(node, shapes=True, noIntermediate=True, fullPath=True) or []
    return [shape for shape in shapes if cmds.nodeType(shape) == "mesh"]


def _selected_edges():
    selection = cmds.ls(selection=True, flatten=True, long=True) or []
    edges = cmds.filterExpand(selection, selectionMask=32, fullPath=True) or []
    return edges


def _all_edges(node):
    edges = cmds.polyListComponentConversion(node, toEdge=True) or []
    return cmds.filterExpand(edges, selectionMask=32, fullPath=True) or []


def _clear_all_creases_and_hard_edges(node):
    edges = _all_edges(node)
    if not edges:
        return

    previous_selection = cmds.ls(selection=True, long=True) or []
    try:
        try:
            cmds.polyCrease(edges, value=0.0, constructionHistory=False)
        except Exception:
            pass
        cmds.select(edges, replace=True)
        cmds.polySoftEdge(angle=180, constructionHistory=False)
    finally:
        if previous_selection:
            cmds.select(previous_selection, replace=True)


def _point_key(point):
    return (
        round(float(point.x), 6),
        round(float(point.y), 6),
        round(float(point.z), 6),
    )


def _edge_geometry_key(point_a, point_b):
    endpoints = sorted((_point_key(point_a), _point_key(point_b)))
    return tuple(endpoints)


def _capture_authored_edge_state(node):
    if om is None:
        return {}
    dag_path = _dag_path_for_mesh(node)
    mesh_fn = om.MFnMesh(dag_path)
    edge_iter = om.MItMeshEdge(dag_path)
    points = mesh_fn.getPoints(om.MSpace.kObject)
    try:
        crease_ids, crease_values = mesh_fn.getCreaseEdges()
    except Exception:
        crease_ids, crease_values = [], []
    crease_by_id = {
        int(edge_id): float(value)
        for edge_id, value in zip(crease_ids, crease_values)
    }
    state = {}
    while not edge_iter.isDone():
        edge_id = int(edge_iter.index())
        try:
            smooth = bool(mesh_fn.isEdgeSmooth(edge_id))
        except Exception:
            smooth = True
        crease = crease_by_id.get(edge_id, 0.0)
        if not smooth or crease > 0.0:
            key = _edge_geometry_key(
                points[edge_iter.vertexId(0)],
                points[edge_iter.vertexId(1)],
            )
            state[key] = {"hard": not smooth, "crease": crease}
        edge_iter.next()
    return state


def _restore_authored_edge_state(node, state):
    _clear_all_creases_and_hard_edges(node)
    if not state or om is None:
        return

    dag_path = _dag_path_for_mesh(node)
    mesh_fn = om.MFnMesh(dag_path)
    edge_iter = om.MItMeshEdge(dag_path)
    points = mesh_fn.getPoints(om.MSpace.kObject)
    node_name = _long_name(node)
    hard_edges = []
    crease_edges = []
    while not edge_iter.isDone():
        edge_id = int(edge_iter.index())
        key = _edge_geometry_key(
            points[edge_iter.vertexId(0)],
            points[edge_iter.vertexId(1)],
        )
        authored = state.get(key)
        if authored:
            component = "{0}.e[{1}]".format(node_name, edge_id)
            if authored["hard"]:
                hard_edges.append(component)
            if authored["crease"] > 0.0:
                crease_edges.append((component, authored["crease"]))
        edge_iter.next()

    if hard_edges:
        cmds.polySoftEdge(hard_edges, angle=0, constructionHistory=False)
    for component, crease_value in crease_edges:
        cmds.polyCrease(component, value=crease_value, constructionHistory=False)


def _asset_id_for(node):
    return _get_string_attr(node, ATTR_ASSET_ID)


def _level_for(node):
    return _get_int_attr(node, ATTR_LEVEL)


def _group_for(node):
    group_name = _get_string_attr(node, ATTR_GROUP)
    if group_name and cmds.objExists(group_name):
        return _long_name(group_name)
    return None


def _candidate_zdiv_transforms():
    pattern = "*.{}".format(ATTR_ASSET_ID)
    try:
        nodes = cmds.ls(pattern, objectsOnly=True, long=True) or []
        if nodes:
            return nodes
    except Exception:
        pass
    return cmds.ls(type="transform", long=True) or []


def _levels_for_asset(asset_id):
    transforms = _candidate_zdiv_transforms()
    levels = []
    for transform in transforms:
        if _asset_id_for(transform) != asset_id:
            continue
        level = _level_for(transform)
        if level is None:
            continue
        levels.append((level, transform))
    levels.sort(key=lambda item: item[0])
    return levels


def _active_level_node(asset_id):
    levels = _levels_for_asset(asset_id)
    visible = [item for item in levels if cmds.getAttr("{0}.visibility".format(item[1]))]
    if visible:
        return visible[-1]
    if levels:
        return levels[-1]
    return None


def _unique_asset_id():
    return "zdiv_{0}".format(int(time.time() * 1000))


def _face_count(node):
    try:
        return max(0, int(cmds.polyEvaluate(node, face=True)))
    except Exception:
        return 0


def _estimated_divide_face_count(node):
    if om is not None:
        try:
            mesh_fn = om.MFnMesh(_dag_path_for_mesh(node))
            return max(0, int(mesh_fn.numFaceVertices))
        except Exception:
            pass
    return _face_count(node) * 4


def _confirm_heavy_divide(node):
    estimated = _estimated_divide_face_count(node)
    if estimated < DIVIDE_WARNING_FACES or cmds.about(batch=True):
        return estimated
    choice = cmds.confirmDialog(
        title="Heavy Divide",
        message=(
            "Divide後のフェース数は約 {0:,} です。\n"
            "処理時間とメモリ使用量が大きくなる可能性があります。"
        ).format(estimated),
        button=["Continue", "Cancel"],
        defaultButton="Cancel",
        cancelButton="Cancel",
        dismissString="Cancel",
    )
    if choice != "Continue":
        raise RuntimeError("Divideをキャンセルしました。")
    return estimated


def initialize_selected():
    node = _selected_transform()
    asset_id = _asset_id_for(node)

    if asset_id:
        level = _level_for(node) or 1
        existing_group = _group_for(node)
        if existing_group:
            return asset_id, level, node

        short = node.split("|")[-1]
        base_name = short.rsplit("_SDiv", 1)[0]
        parent = cmds.listRelatives(node, parent=True, fullPath=True) or []
        group = cmds.group(empty=True, name="{0}_ZDiv".format(base_name))
        if parent:
            group = cmds.parent(group, parent[0])[0]
        group = _long_name(group)
        node = cmds.parent(node, group)[0]
        node = _long_name(node)
        _ensure_string_attr(node, ATTR_GROUP, group)
        cmds.select(node, replace=True)
        return asset_id, level, node

    asset_id = _unique_asset_id()
    short = node.split("|")[-1]
    group = cmds.group(empty=True, name="{0}_ZDiv".format(short))
    parent = cmds.listRelatives(node, parent=True, fullPath=True)
    if parent:
        group = cmds.parent(group, parent[0])[0]
    node = cmds.parent(node, group)[0]
    node = _long_name(node)
    group = _long_name(group)

    _ensure_string_attr(node, ATTR_ASSET_ID, asset_id)
    _ensure_int_attr(node, ATTR_LEVEL, 1)
    _ensure_string_attr(node, ATTR_GROUP, group)
    _ensure_int_attr(node, ATTR_CREASE_LEVEL, 0)
    cmds.rename(node, "{0}_SDiv01".format(short))
    node = _long_name("{0}|{1}_SDiv01".format(group, short))

    cmds.select(node, replace=True)
    return asset_id, 1, node


def _set_active_level(asset_id, target_level):
    levels = _levels_for_asset(asset_id)
    if not levels:
        raise RuntimeError("SDivレベルが見つかりません。")

    target_node = None
    for level, node in levels:
        is_target = level == target_level
        cmds.setAttr("{0}.visibility".format(node), bool(is_target))
        if is_target:
            target_node = node

    if not target_node:
        raise RuntimeError("SDiv {0} が見つかりません。".format(target_level))

    cmds.select(target_node, replace=True)
    _refresh_ui()
    return target_node


def current_state(initialize_if_missing=True):
    node = _selected_transform()
    asset_id = _asset_id_for(node)
    if not asset_id:
        if not initialize_if_missing:
            return None
        asset_id, _, node = initialize_selected()

    active = _active_level_node(asset_id)
    if not active:
        raise RuntimeError("アクティブなSDivレベルが見つかりません。")

    levels = _levels_for_asset(asset_id)
    return {
        "asset_id": asset_id,
        "active_level": active[0],
        "active_node": active[1],
        "min_level": levels[0][0],
        "max_level": levels[-1][0],
        "levels": levels,
    }


def divide(smooth=True, keep_previous=True):
    preview_node = _selected_transform()
    if _asset_id_for(preview_node):
        preview_state = current_state(initialize_if_missing=False)
        if preview_state:
            preview_node = preview_state["levels"][-1][1]
    _confirm_heavy_divide(preview_node)

    _open_operation_chunk("Divide")
    try:
        asset_id, _, node = initialize_selected()
        state = current_state()
    except Exception:
        _close_operation_chunk()
        raise

    cmds.refresh(suspend=True)
    try:
        if state["active_level"] != state["max_level"]:
            cmds.warning("ZBrushと同様、Divideは最高SDivで実行してください。最高SDivへ切り替えます。")
            node = _set_active_level(asset_id, state["max_level"])
            state = current_state()

        source = state["active_node"]
        next_level = state["max_level"] + 1
        group = _group_for(source)
        source_short = source.split("|")[-1].rsplit("_SDiv", 1)[0]

        duplicate = cmds.duplicate(source, name="{0}_SDiv{1:02d}".format(source_short, next_level))[0]
        if group:
            current_parent = cmds.listRelatives(duplicate, parent=True, fullPath=True)
            if not current_parent or _long_name(current_parent[0]) != group:
                duplicate = cmds.parent(duplicate, group)[0]
        duplicate = _long_name(duplicate)

        _ensure_string_attr(duplicate, ATTR_ASSET_ID, asset_id)
        _ensure_int_attr(duplicate, ATTR_LEVEL, next_level)
        _ensure_string_attr(duplicate, ATTR_GROUP, group or "")

        crease_level = _get_int_attr(source, ATTR_CREASE_LEVEL) or 0
        preserve_crease_level = smooth and crease_level > 0 and state["active_level"] < crease_level
        _ensure_int_attr(duplicate, ATTR_CREASE_LEVEL, crease_level)
        if smooth and crease_level > 0 and not preserve_crease_level:
            _clear_all_creases_and_hard_edges(duplicate)
        continuity = 1.0 if smooth else 0.0
        keep_hard_edge = True if (preserve_crease_level or not smooth) else False
        cmds.polySmooth(
            duplicate,
            divisions=1,
            continuity=continuity,
            keepBorder=True,
            keepHardEdge=keep_hard_edge,
            keepSelectionBorder=False,
            keepTessellation=True,
            constructionHistory=False,
        )

        if keep_previous:
            for _, level_node in state["levels"]:
                if cmds.objExists(level_node):
                    cmds.setAttr("{0}.visibility".format(level_node), False)
        else:
            old_levels = [level_node for _, level_node in state["levels"] if cmds.objExists(level_node)]
            if old_levels:
                cmds.delete(old_levels)

        cmds.setAttr("{0}.visibility".format(duplicate), True)
        cmds.select(duplicate, replace=True)
        _refresh_ui()
        return duplicate
    finally:
        cmds.refresh(suspend=False)
        _close_operation_chunk()


def crease_selected_edges(crease_value=10.0, crease_level=2):
    node = _selected_transform()
    edges = _selected_edges()
    if not edges:
        raise RuntimeError("Creaseを設定するエッジを選択してください。")

    _ensure_int_attr(node, ATTR_CREASE_LEVEL, int(crease_level))
    try:
        cmds.polyCrease(edges, value=float(crease_value))
    except Exception as exc:
        raise RuntimeError("MayaのpolyCreaseに失敗しました: {0}".format(exc))

    _refresh_ui()


def uncrease_selected_edges():
    edges = _selected_edges()
    if not edges:
        raise RuntimeError("Creaseを解除するエッジを選択してください。")

    try:
        cmds.polyCrease(edges, value=0.0)
    except Exception as exc:
        raise RuntimeError("MayaのpolyCrease解除に失敗しました: {0}".format(exc))

    _refresh_ui()


def select_creased_edges():
    node = _selected_transform()
    if om is None:
        raise RuntimeError("maya.api.OpenMaya が使えないためCreaseエッジを取得できません。")

    dag_path = _dag_path_for_mesh(node)
    mesh_fn = om.MFnMesh(dag_path)
    edge_ids, crease_values = mesh_fn.getCreaseEdges()
    edges = [
        "{0}.e[{1}]".format(node, int(edge_id))
        for edge_id, value in zip(edge_ids, crease_values)
        if float(value) > 0.0
    ]

    if not edges:
        cmds.select(node, replace=True)
        cmds.warning("選択モデルにCrease設定されたエッジはありません。")
        return []

    cmds.select(edges, replace=True)
    return edges


def set_crease_level(crease_level):
    node = _selected_transform()
    _ensure_int_attr(node, ATTR_CREASE_LEVEL, int(crease_level))
    _refresh_ui()


def _strip_zdiv_attrs(node):
    for attr in ZDIV_ATTRS:
        if _has_attr(node, attr):
            try:
                cmds.deleteAttr("{0}.{1}".format(node, attr))
            except Exception:
                pass


def _dag_path_for_mesh(node):
    if om is None:
        return None

    shapes = _mesh_shapes(node)
    target = shapes[0] if shapes else node
    selection = om.MSelectionList()
    selection.add(target)
    dag_path = selection.getDagPath(0)
    if dag_path.node().hasFn(om.MFn.kTransform):
        dag_path.extendToShape()
    return dag_path


def _feature_edges_by_normal_angle(node, sensitivity=0.55):
    if om is None:
        cmds.warning("maya.api.OpenMaya が使えないため、特徴エッジ解析をスキップします。")
        return []

    sensitivity = max(0.0, min(1.0, float(sensitivity)))
    threshold_degrees = 80.0 - (sensitivity * 72.0)
    threshold_radians = threshold_degrees * 3.141592653589793 / 180.0

    dag_path = _dag_path_for_mesh(node)
    if dag_path is None:
        return []

    mesh_fn = om.MFnMesh(dag_path)
    edge_iter = om.MItMeshEdge(dag_path)
    protected = []
    node_name = _long_name(node)

    while not edge_iter.isDone():
        edge_index = edge_iter.index()
        faces = edge_iter.getConnectedFaces()
        if len(faces) == 2:
            try:
                normal_a = mesh_fn.getPolygonNormal(faces[0], om.MSpace.kWorld)
                normal_b = mesh_fn.getPolygonNormal(faces[1], om.MSpace.kWorld)
                if normal_a.angle(normal_b) >= threshold_radians:
                    protected.append("{0}.e[{1}]".format(node_name, edge_index))
            except Exception:
                pass
        elif len(faces) < 2:
            protected.append("{0}.e[{1}]".format(node_name, edge_index))
        edge_iter.next()

    return protected


def _protect_feature_edges(edges, preserve_strength=1.0):
    if not edges:
        return

    preserve_strength = max(0.0, min(1.0, float(preserve_strength)))
    crease_value = max(0.0, min(10.0, preserve_strength * 10.0))
    previous_selection = cmds.ls(selection=True, long=True) or []
    try:
        cmds.select(edges, replace=True)
        cmds.polySoftEdge(angle=0, constructionHistory=False)
        if crease_value > 0.0:
            try:
                cmds.polyCrease(edges, value=crease_value, constructionHistory=False)
            except Exception:
                pass
    finally:
        if previous_selection:
            cmds.select(previous_selection, replace=True)


def _exception_text(exc):
    message = str(exc).strip()
    return message if message else type(exc).__name__


def _run_poly_reduce(
    node,
    mode,
    reduce_percent,
    target_vertices,
    target_triangles,
    preserve_topology=True,
    keep_border=True,
    keep_uv_border=True,
    keep_hard_edge=True,
    keep_crease_edge=True,
    preserve_strength=1.0,
):
    mode = mode or "Percentage"
    preserve_strength = max(0.0, min(1.0, float(preserve_strength)))

    kwargs = {
        "version": 1,
        "preserveTopology": bool(preserve_topology),
        "keepBorder": bool(keep_border),
        "keepMapBorder": bool(keep_uv_border),
        "keepHardEdge": bool(keep_hard_edge),
        "keepCreaseEdge": bool(keep_crease_edge),
        "keepBorderWeight": preserve_strength,
        "keepMapBorderWeight": preserve_strength,
        "keepHardEdgeWeight": preserve_strength,
        "keepCreaseEdgeWeight": preserve_strength,
        "constructionHistory": False,
    }

    if mode == "Target Vertices":
        kwargs.update({"termination": 1, "vertexCount": max(1, int(target_vertices))})
    elif mode == "Target Triangles":
        kwargs.update({"termination": 2, "triangleCount": max(1, int(target_triangles))})
    else:
        kwargs.update({"termination": 0, "percentage": max(0.0, min(100.0, float(reduce_percent)))})

    try:
        return cmds.polyReduce(node, **kwargs)
    except Exception:
        # Older Maya builds expose fewer flags. Fall back to the stable core.
        fallback = {
            "version": 1,
            "constructionHistory": False,
        }
        if mode == "Target Vertices":
            fallback.update({"termination": 1, "vertexCount": max(1, int(target_vertices))})
        elif mode == "Target Triangles":
            fallback.update({"termination": 2, "triangleCount": max(1, int(target_triangles))})
        else:
            fallback.update({"termination": 0, "percentage": max(0.0, min(100.0, float(reduce_percent)))})
        return cmds.polyReduce(node, **fallback)


def feature_aware_decimate(
    mode="Percentage",
    reduce_percent=70.0,
    target_vertices=5000,
    target_triangles=10000,
    sensitivity=0.55,
    preserve_strength=1.0,
    duplicate_before=True,
    preserve_topology=True,
    keep_border=True,
    keep_uv_border=True,
    keep_hard_edge=True,
    keep_crease_edge=True,
):
    source = _selected_transform()

    _open_operation_chunk("Decimate")
    cmds.refresh(suspend=True)
    try:
        if duplicate_before:
            base = source.split("|")[-1]
            target = cmds.duplicate(source, name="{0}_DECIMATED".format(base))[0]
            target = _long_name(target)
            _strip_zdiv_attrs(target)
        else:
            target = source

        authored_edge_state = _capture_authored_edge_state(target)
        feature_edges = _feature_edges_by_normal_angle(target, sensitivity)
        _protect_feature_edges(feature_edges, preserve_strength)

        _run_poly_reduce(
            target,
            mode,
            reduce_percent,
            target_vertices,
            target_triangles,
            preserve_topology=preserve_topology,
            keep_border=keep_border,
            keep_uv_border=keep_uv_border,
            keep_hard_edge=keep_hard_edge,
            keep_crease_edge=keep_crease_edge,
            preserve_strength=preserve_strength,
        )
        _restore_authored_edge_state(target, authored_edge_state)

        cmds.select(target, replace=True)
        _refresh_ui()
        return target
    finally:
        cmds.refresh(suspend=False)
        _close_operation_chunk()


def _run_poly_retopo(
    node,
    target_faces=5000,
    tolerance=10,
    preserve_hard_edges=True,
    topology_regular=0.35,
    face_uniformity=0.2,
    anisotropy=0.65,
    target_edge_deviation=0.2929,
):
    if not hasattr(cmds, "polyRetopo"):
        raise RuntimeError("このMayaには polyRetopo がありません。Maya 2020以降が必要です。")

    kwargs = {
        "replaceOriginal": True,
        "preserveHardEdges": bool(preserve_hard_edges),
        "targetFaceCount": max(0, int(target_faces)),
        "targetFaceCountTolerance": max(1, int(tolerance)),
        "topologyRegularity": max(0.0, min(1.0, float(topology_regular))),
        "faceUniformity": max(0.0, min(1.0, float(face_uniformity))),
        "anisotropy": max(0.0, min(1.0, float(anisotropy))),
        "targetEdgeDeviation": max(0.01, min(1.0, float(target_edge_deviation))),
        "constructionHistory": False,
    }

    try:
        return cmds.polyRetopo(node, **kwargs)
    except Exception:
        fallback = {
            "replaceOriginal": True,
            "preserveHardEdges": bool(preserve_hard_edges),
            "targetFaceCount": max(0, int(target_faces)),
            "targetFaceCountTolerance": max(1, int(tolerance)),
            "constructionHistory": False,
        }
        try:
            return cmds.polyRetopo(node, **fallback)
        except Exception:
            if not preserve_hard_edges:
                raise

            # Some meshes make Maya's Retopologize fail internally when hard-edge
            # preservation is enabled. Keep the operation usable as a last resort.
            cmds.warning(
                "Mayaが特徴エッジ保護付きRetopologizeを処理できなかったため、"
                "形状投影を維持した通常モードで再試行します。"
            )
            fallback["preserveHardEdges"] = False
            return cmds.polyRetopo(node, **fallback)


def _selected_face_indices(node):
    selected = cmds.ls(selection=True, flatten=True, long=True) or []
    faces = cmds.filterExpand(selected, selectionMask=34, fullPath=True) or []
    node = _long_name(node)
    indices = []
    for face in faces:
        component_node = face.split(".", 1)[0]
        if cmds.nodeType(component_node) == "mesh":
            parents = cmds.listRelatives(component_node, parent=True, fullPath=True) or []
            if not parents:
                continue
            component_node = parents[0]
        component_node = _long_name(component_node)
        if component_node != node:
            continue
        index_text = face.rsplit("[", 1)[-1].rstrip("]")
        indices.append(int(index_text))
    return sorted(set(indices))


def _selected_region_boundary_points(node, face_ids):
    dag_path = _dag_path_for_mesh(node)
    mesh_fn = om.MFnMesh(dag_path)
    selected_faces = set(face_ids)
    polygon_iter = om.MItMeshPolygon(dag_path)
    edge_iter = om.MItMeshEdge(dag_path)
    edge_ids = set()

    for face_id in face_ids:
        polygon_iter.setIndex(face_id)
        edge_ids.update(polygon_iter.getEdges())

    boundary_vertices = set()
    for edge_id in edge_ids:
        edge_iter.setIndex(edge_id)
        connected_faces = set(edge_iter.getConnectedFaces())
        if len(connected_faces) < 2 or not connected_faces.issubset(selected_faces):
            boundary_vertices.add(edge_iter.vertexId(0))
            boundary_vertices.add(edge_iter.vertexId(1))

    points = mesh_fn.getPoints(om.MSpace.kObject)
    return {vertex_id: om.MPoint(points[vertex_id]) for vertex_id in boundary_vertices}


def _restore_boundary_points(node, boundary_points):
    if not boundary_points:
        return
    dag_path = _dag_path_for_mesh(node)
    mesh_fn = om.MFnMesh(dag_path)
    points = mesh_fn.getPoints(om.MSpace.kObject)
    used_vertex_ids = set()
    for vertex_id, point in boundary_points.items():
        matched_id = None
        if vertex_id < len(points) and vertex_id not in used_vertex_ids:
            if (points[vertex_id] - point).length() <= 0.000001:
                matched_id = vertex_id
        if matched_id is None:
            best_distance = None
            for candidate_id, candidate_point in enumerate(points):
                if candidate_id in used_vertex_ids:
                    continue
                distance = (candidate_point - point).length()
                if best_distance is None or distance < best_distance:
                    best_distance = distance
                    matched_id = candidate_id
        if matched_id is not None:
            points[matched_id] = point
            used_vertex_ids.add(matched_id)
    mesh_fn.setPoints(points, om.MSpace.kObject)


def _selected_faces_area(node, face_ids):
    dag_path = _dag_path_for_mesh(node)
    polygon_iter = om.MItMeshPolygon(dag_path)
    area = 0.0
    for face_id in face_ids:
        polygon_iter.setIndex(face_id)
        area += polygon_iter.getArea(om.MSpace.kObject)
    return area


def _run_selected_face_remesh(node, face_ids, output_topology, target_faces):
    if not face_ids:
        raise RuntimeError("Smart Remeshを実行するフェースを選択してください。")

    boundary_points = _selected_region_boundary_points(node, face_ids)
    selected_area = max(0.000001, _selected_faces_area(node, face_ids))
    target_faces = max(1, int(target_faces))
    triangle_target = target_faces * 2 if output_topology == "Quads" else target_faces
    max_edge_length = max(
        0.000001,
        (4.0 * selected_area / (1.7320508075688772 * triangle_target)) ** 0.5,
    )
    components = ["{0}.f[{1}]".format(node, face_id) for face_id in face_ids]

    cmds.select(components, replace=True)
    try:
        cmds.polyRemesh(
            components,
            maxEdgeLength=max_edge_length,
            collapseThreshold=20.0,
            smoothStrength=0.0,
            interpolationType=2,
            tessellateBorders=False,
            constructionHistory=False,
        )
    except Exception:
        cmds.polyRemesh(
            components,
            refineThreshold=max_edge_length,
            reduceThreshold=20.0,
            smoothStrength=0.0,
            interpolationType=2,
            tessellateBorders=False,
            constructionHistory=False,
        )

    _restore_boundary_points(node, boundary_points)
    remeshed_faces = cmds.filterExpand(
        cmds.ls(selection=True, flatten=True, long=True) or [],
        selectionMask=34,
        fullPath=True,
    ) or []
    if output_topology == "Quads" and remeshed_faces:
        cmds.polyQuad(
            remeshed_faces,
            angle=180.0,
            keepGroupBorder=True,
            keepHardEdges=True,
            keepTextureBorders=True,
            constructionHistory=False,
        )
        _restore_boundary_points(node, boundary_points)


def _polygon_count(node, output_topology, face_ids=None):
    if om is None:
        raise RuntimeError("maya.api.OpenMaya が使えないためポリゴン数を取得できません。")

    dag_path = _dag_path_for_mesh(node)
    mesh_fn = om.MFnMesh(dag_path)
    if output_topology != "Triangles":
        return len(face_ids) if face_ids is not None else int(mesh_fn.numPolygons)

    polygon_iter = om.MItMeshPolygon(dag_path)
    if face_ids is not None:
        triangle_count = 0
        for face_id in face_ids:
            polygon_iter.setIndex(face_id)
            triangle_count += int(polygon_iter.numTriangles())
        return triangle_count

    triangle_counts, _ = mesh_fn.getTriangles()
    return int(sum(triangle_counts))


def _smart_target_polygon_count(node, output_topology):
    face_ids = _selected_face_indices(node)
    return _polygon_count(
        node,
        output_topology,
        face_ids=face_ids if face_ids else None,
    )


def _smart_topology_mode():
    if _ui_exists("zdivSmartTopologyMenu"):
        return cmds.optionMenu("zdivSmartTopologyMenu", query=True, value=True)
    return "Quads"


def _refresh_smart_count_text():
    if not _ui_exists("zdivSmartCountText"):
        return
    current = _SMART_COUNT_STATE["current"]
    result = _SMART_COUNT_STATE["result"]
    target = _SMART_COUNT_STATE["target"]
    current_text = "-" if current is None else "{0:,}".format(current)
    result_text = "-" if result is None else "{0:,}".format(result)
    reduction_text = ""
    if current and result is not None:
        reduction = (1.0 - (float(result) / float(current))) * 100.0
        reduction_text = "   Change: {0:+.1f}%".format(-reduction)
    cmds.text(
        "zdivSmartCountText",
        edit=True,
        label="Current: {0}   Target: {1:,}   Result: {2}{3}".format(
            current_text,
            int(target),
            result_text,
            reduction_text,
        ),
    )


def _refresh_smart_context_ui():
    if not cmds.window(WINDOW_NAME, exists=True):
        return

    partial = False
    try:
        source = _selected_transform()
        face_ids = _selected_face_indices(source)
        partial = bool(face_ids)
        mode = _smart_topology_mode()
        _SMART_COUNT_STATE["scope"] = (
            "Selected Faces: {0}".format(len(face_ids)) if partial else "Whole Mesh"
        )
        detected_current = _polygon_count(
            source,
            mode,
            face_ids=face_ids if partial else None,
        )
        if _SMART_COUNT_STATE["result"] is None:
            _SMART_COUNT_STATE["current"] = detected_current
    except Exception:
        _SMART_COUNT_STATE["scope"] = "No mesh selected"
        _SMART_COUNT_STATE["current"] = None

    if _ui_exists("zdivSmartScopeText"):
        cmds.text(
            "zdivSmartScopeText",
            edit=True,
            label="Target: {0}".format(_SMART_COUNT_STATE["scope"]),
        )
    advanced_controls = (
        "zdivSmartToleranceSlider",
        "zdivSmartSensitivitySlider",
        "zdivSmartRegularitySlider",
        "zdivSmartUniformitySlider",
        "zdivSmartAnisotropySlider",
        "zdivSmartEdgeDeviationSlider",
        "zdivSmartPreserveFeaturesCheck",
    )
    for control in advanced_controls:
        if _ui_exists(control):
            try:
                cmds.control(control, edit=True, enable=not partial)
            except Exception:
                pass
    if _ui_exists("zdivSmartTargetFacesField"):
        _SMART_COUNT_STATE["target"] = max(
            1,
            cmds.intFieldGrp(
                "zdivSmartTargetFacesField",
                query=True,
                value1=True,
            ),
        )
    _refresh_smart_count_text()


def calculate_smart_target_polygons(output_topology="Quads"):
    global _SMART_COUNT_STATE
    source = _selected_transform()
    count = max(1, _smart_target_polygon_count(source, output_topology))
    if _ui_exists("zdivSmartTargetFacesField"):
        cmds.intFieldGrp(
            "zdivSmartTargetFacesField",
            edit=True,
            value1=count,
        )
    _SMART_COUNT_STATE["current"] = count
    _SMART_COUNT_STATE["target"] = count
    _SMART_COUNT_STATE["result"] = None
    _refresh_smart_context_ui()
    return count


def adjust_smart_target_polygons(percent):
    if not _ui_exists("zdivSmartTargetFacesField"):
        raise RuntimeError("Smart RemeshのTarget Polygons UIが見つかりません。")
    current = cmds.intFieldGrp(
        "zdivSmartTargetFacesField",
        query=True,
        value1=True,
    )
    adjusted = max(1, int(round(float(current) * (1.0 + float(percent) / 100.0))))
    cmds.intFieldGrp(
        "zdivSmartTargetFacesField",
        edit=True,
        value1=adjusted,
    )
    _SMART_COUNT_STATE["target"] = adjusted
    _SMART_COUNT_STATE["result"] = None
    _refresh_smart_count_text()
    return adjusted


def _smart_target_field_changed(*_):
    if not _ui_exists("zdivSmartTargetFacesField"):
        return
    _SMART_COUNT_STATE["target"] = max(
        1,
        cmds.intFieldGrp(
            "zdivSmartTargetFacesField",
            query=True,
            value1=True,
        ),
    )
    _SMART_COUNT_STATE["result"] = None
    _refresh_smart_count_text()


def _smart_topology_changed(*_):
    try:
        calculate_smart_target_polygons(_smart_topology_mode())
    except Exception:
        _SMART_COUNT_STATE["result"] = None
        _refresh_smart_context_ui()


def _selection_changed():
    if _OPERATION_STARTED:
        return
    _SMART_COUNT_STATE["result"] = None
    _refresh_ui()


def smart_remesh(
    output_topology="Quads",
    target_faces=5000,
    tolerance=10,
    sensitivity=0.55,
    preserve_features=True,
    duplicate_before=True,
    topology_regular=0.35,
    face_uniformity=0.2,
    anisotropy=0.65,
    target_edge_deviation=0.2929,
):
    source = _selected_transform()
    selected_face_ids = _selected_face_indices(source)
    selected_faces_only = bool(selected_face_ids)
    output_topology = output_topology or "Quads"
    target_faces = max(1, int(target_faces))
    _SMART_COUNT_STATE["current"] = _polygon_count(
        source,
        output_topology,
        face_ids=selected_face_ids if selected_faces_only else None,
    )
    _SMART_COUNT_STATE["target"] = target_faces
    _SMART_COUNT_STATE["result"] = None
    _refresh_smart_count_text()
    retopo_target_faces = target_faces
    if output_topology == "Triangles":
        retopo_target_faces = max(1, (target_faces + 1) // 2)

    _open_operation_chunk("SmartRemesh")
    cmds.refresh(suspend=True)
    try:
        if duplicate_before:
            base = source.split("|")[-1]
            target = cmds.duplicate(source, name="{0}_SMART_REMESH".format(base))[0]
            target = _long_name(target)
            _strip_zdiv_attrs(target)
        else:
            target = source

        if selected_faces_only:
            _run_selected_face_remesh(
                target,
                selected_face_ids,
                output_topology,
                target_faces,
            )
            result_face_ids = _selected_face_indices(target)
            _SMART_COUNT_STATE["result"] = _polygon_count(
                target,
                output_topology,
                face_ids=result_face_ids if result_face_ids else None,
            )
            try:
                cmds.delete(target, constructionHistory=True)
            except Exception:
                pass
            if result_face_ids:
                cmds.select(
                    ["{0}.f[{1}]".format(target, face_id) for face_id in result_face_ids],
                    replace=True,
                )
            else:
                cmds.select(target, replace=True)
            _refresh_ui()
            return target

        authored_edge_state = None
        if preserve_features:
            try:
                authored_edge_state = _capture_authored_edge_state(target)
            except Exception as exc:
                cmds.warning(
                    "エッジ状態を保存できないため、既存ハードエッジのみを保護します: {0}".format(
                        _exception_text(exc)
                    )
                )
            if authored_edge_state is not None:
                try:
                    feature_edges = _feature_edges_by_normal_angle(target, sensitivity)
                    _protect_feature_edges(feature_edges, 1.0)
                except Exception as exc:
                    cmds.warning(
                        "特徴エッジの一時設定をスキップします: {0}".format(
                            _exception_text(exc)
                        )
                    )

        try:
            _run_poly_retopo(
                target,
                target_faces=retopo_target_faces,
                tolerance=tolerance,
                preserve_hard_edges=preserve_features,
                topology_regular=topology_regular,
                face_uniformity=face_uniformity,
                anisotropy=anisotropy,
                target_edge_deviation=target_edge_deviation,
            )
        except Exception as exc:
            raise RuntimeError(
                "Maya Retopologizeに失敗しました: {0}".format(_exception_text(exc))
            )

        if not cmds.objExists(target):
            selected_after = cmds.ls(selection=True, long=True) or []
            if selected_after:
                target = selected_after[0].split(".", 1)[0]
        if cmds.objExists(target):
            if output_topology == "Triangles":
                cmds.polyTriangulate(target, constructionHistory=False)
            cmds.delete(target, constructionHistory=True)
            if preserve_features and authored_edge_state is not None:
                try:
                    _restore_authored_edge_state(target, authored_edge_state)
                except Exception as exc:
                    cmds.warning(
                        "Smart Remeshは完了しましたが、元のエッジ状態を完全には復元できませんでした: {0}".format(
                            _exception_text(exc)
                        )
                    )
            _SMART_COUNT_STATE["result"] = _polygon_count(target, output_topology)
            cmds.select(target, replace=True)
        _refresh_smart_count_text()
        _refresh_ui()
        return target
    finally:
        cmds.refresh(suspend=False)
        _close_operation_chunk()


def _coplanar_internal_edges(node, angle_tolerance_degrees=0.1):
    if om is None:
        raise RuntimeError("maya.api.OpenMaya が使えないため平面エッジを解析できません。")

    tolerance_radians = max(0.0, float(angle_tolerance_degrees)) * 3.141592653589793 / 180.0
    dag_path = _dag_path_for_mesh(node)
    mesh_fn = om.MFnMesh(dag_path)
    edge_iter = om.MItMeshEdge(dag_path)
    node_name = _long_name(node)
    removable = []

    while not edge_iter.isDone():
        faces = edge_iter.getConnectedFaces()
        if len(faces) == 2:
            normal_a = mesh_fn.getPolygonNormal(faces[0], om.MSpace.kObject)
            normal_b = mesh_fn.getPolygonNormal(faces[1], om.MSpace.kObject)
            if normal_a.angle(normal_b) <= tolerance_radians:
                removable.append("{0}.e[{1}]".format(node_name, edge_iter.index()))
        edge_iter.next()

    return removable


def _coplanar_triangle_pair_edges(node, angle_tolerance_degrees=0.1):
    if om is None:
        raise RuntimeError("maya.api.OpenMaya が使えないため平面エッジを解析できません。")

    tolerance_radians = max(0.0, float(angle_tolerance_degrees)) * 3.141592653589793 / 180.0
    dag_path = _dag_path_for_mesh(node)
    mesh_fn = om.MFnMesh(dag_path)
    edge_iter = om.MItMeshEdge(dag_path)
    node_name = _long_name(node)
    points = mesh_fn.getPoints(om.MSpace.kObject)
    candidates = []

    while not edge_iter.isDone():
        faces = edge_iter.getConnectedFaces()
        if len(faces) == 2:
            face_a, face_b = int(faces[0]), int(faces[1])
            vertices_a = mesh_fn.getPolygonVertices(face_a)
            vertices_b = mesh_fn.getPolygonVertices(face_b)
            if len(vertices_a) == 3 and len(vertices_b) == 3:
                normal_a = mesh_fn.getPolygonNormal(face_a, om.MSpace.kObject)
                normal_b = mesh_fn.getPolygonNormal(face_b, om.MSpace.kObject)
                merged_vertices = set(vertices_a) | set(vertices_b)
                if normal_a.angle(normal_b) <= tolerance_radians and len(merged_vertices) == 4:
                    vertex_a = edge_iter.vertexId(0)
                    vertex_b = edge_iter.vertexId(1)
                    edge_length = (points[vertex_a] - points[vertex_b]).length()
                    candidates.append((edge_length, edge_iter.index(), face_a, face_b))
        edge_iter.next()

    candidates.sort(key=lambda item: item[0], reverse=True)
    used_faces = set()
    removable = []
    for _, edge_id, face_a, face_b in candidates:
        if face_a in used_faces or face_b in used_faces:
            continue
        used_faces.add(face_a)
        used_faces.add(face_b)
        removable.append("{0}.e[{1}]".format(node_name, edge_id))

    return removable


def _ngon_faces(node):
    if om is None:
        raise RuntimeError("maya.api.OpenMaya が使えないためフェース構成を解析できません。")

    dag_path = _dag_path_for_mesh(node)
    mesh_fn = om.MFnMesh(dag_path)
    node_name = _long_name(node)
    return [
        "{0}.f[{1}]".format(node_name, face_id)
        for face_id in range(mesh_fn.numPolygons)
        if len(mesh_fn.getPolygonVertices(face_id)) > 4
    ]


def optimize_planar_topology(duplicate_before=True):
    source = _selected_transform()

    _open_operation_chunk("OptimizePlanar")
    cmds.refresh(suspend=True)
    try:
        if duplicate_before:
            base = source.split("|")[-1]
            target = cmds.duplicate(source, name="{0}_OPTIMIZED".format(base))[0]
            target = _long_name(target)
            _strip_zdiv_attrs(target)
        else:
            target = source

        changed = False
        removable_edges = _coplanar_internal_edges(target)
        if removable_edges:
            cmds.polyDelEdge(
                removable_edges,
                cleanVertices=True,
                constructionHistory=False,
            )
            changed = True

        ngon_faces = _ngon_faces(target)
        if ngon_faces:
            cmds.polyTriangulate(ngon_faces, constructionHistory=False)
            changed = True

        quad_pair_edges = _coplanar_triangle_pair_edges(target)
        if quad_pair_edges:
            cmds.polyDelEdge(
                quad_pair_edges,
                cleanVertices=True,
                constructionHistory=False,
            )
            changed = True

        # Degenerate or non-planar n-gons are kept valid as triangles.
        remaining_ngons = _ngon_faces(target)
        if remaining_ngons:
            cmds.polyTriangulate(remaining_ngons, constructionHistory=False)
            changed = True

        if not changed:
            cmds.warning("削除可能な同一平面エッジやNゴンは見つかりませんでした。")

        try:
            cmds.delete(target, constructionHistory=True)
        except Exception:
            pass
        cmds.select(target, replace=True)
        _refresh_ui()
        return target
    finally:
        cmds.refresh(suspend=False)
        _close_operation_chunk()


def lower_res():
    state = current_state()
    target = max(state["min_level"], state["active_level"] - 1)
    return _set_active_level(state["asset_id"], target)


def higher_res():
    state = current_state()
    target = min(state["max_level"], state["active_level"] + 1)
    return _set_active_level(state["asset_id"], target)


def set_sdiv(level):
    state = current_state()
    level = int(level)
    level = max(state["min_level"], min(state["max_level"], level))
    return _set_active_level(state["asset_id"], level)


def delete_lower():
    state = current_state()
    to_delete = [node for level, node in state["levels"] if level < state["active_level"]]
    if to_delete:
        cmds.delete(to_delete)
    _refresh_ui()


def delete_higher():
    state = current_state()
    to_delete = [node for level, node in state["levels"] if level > state["active_level"]]
    if to_delete:
        cmds.delete(to_delete)
    _refresh_ui()


def commit_current_sdiv(keep_pre_divide=False):
    state = current_state()
    asset_id = state["asset_id"]
    active_level = state["active_level"]
    active_node = state["active_node"]
    active_short_name = active_node.split("|")[-1]
    base_name = active_short_name.rsplit("_SDiv", 1)[0]
    group = _group_for(active_node)
    group_parent = None
    if group:
        parents = cmds.listRelatives(group, parent=True, fullPath=True) or []
        group_parent = parents[0] if parents else None

    lower_levels = [item for item in state["levels"] if item[0] < active_level]
    pre_divide_node = lower_levels[0][1] if keep_pre_divide and lower_levels else None
    keep_nodes = {active_node}
    if pre_divide_node:
        keep_nodes.add(pre_divide_node)

    to_delete = [
        node
        for _, node in state["levels"]
        if node not in keep_nodes and cmds.objExists(node)
    ]

    _open_operation_chunk("CommitSDiv")
    cmds.refresh(suspend=True)
    try:
        if to_delete:
            cmds.delete(to_delete)
        if pre_divide_node and cmds.objExists(pre_divide_node):
            _strip_zdiv_attrs(pre_divide_node)
            cmds.setAttr("{0}.visibility".format(pre_divide_node), False)
            cmds.rename(pre_divide_node, "{0}_PreDivide".format(base_name))

        if group and cmds.objExists(group):
            remaining_children = cmds.listRelatives(
                group,
                children=True,
                type="transform",
                fullPath=True,
            ) or []
            if remaining_children:
                if group_parent and cmds.objExists(group_parent):
                    cmds.parent(remaining_children, group_parent)
                else:
                    cmds.parent(remaining_children, world=True)
            cmds.delete(group)

        active_matches = [
            node
            for level, node in _levels_for_asset(asset_id)
            if level == active_level
        ]
        if not active_matches:
            raise RuntimeError("確定後のSDivモデルが見つかりません。")
        active_node = active_matches[0]
        _ensure_int_attr(active_node, ATTR_LEVEL, 1)
        _ensure_string_attr(active_node, ATTR_GROUP, "")
        active_node = cmds.rename(active_node, "{0}_SDiv01".format(base_name))
        active_node = _long_name(active_node)
        cmds.setAttr("{0}.visibility".format(active_node), True)
        cmds.select(active_node, replace=True)
        _refresh_ui()
        return active_node
    finally:
        cmds.refresh(suspend=False)
        _close_operation_chunk()


def _ui_exists(name):
    try:
        return cmds.control(name, exists=True)
    except Exception:
        return False


def _refresh_divide_estimate(state=None):
    if not _ui_exists("zdivDivideEstimateText"):
        return
    try:
        node = state["active_node"] if state else _selected_transform()
        current_faces = _face_count(node)
        next_faces = _estimated_divide_face_count(node)
        stored_levels = len(state["levels"]) if state else 0
        cmds.text(
            "zdivDivideEstimateText",
            edit=True,
            label="Current: {0:,}   Approx. Next: {1:,}   Stored: {2}".format(
                current_faces,
                next_faces,
                stored_levels,
            ),
        )
    except Exception:
        cmds.text(
            "zdivDivideEstimateText",
            edit=True,
            label="Current: -   Approx. Next: -   Stored: -",
        )


def _refresh_decimate_mode_ui(*_):
    if not _ui_exists("zdivDecimateModeMenu"):
        return
    mode = cmds.optionMenu("zdivDecimateModeMenu", query=True, value=True)
    controls = {
        "zdivDecimatePercentSlider": mode == "Percentage",
        "zdivTargetVerticesField": mode == "Target Vertices",
        "zdivTargetTrianglesField": mode == "Target Triangles",
    }
    for control, enabled in controls.items():
        if _ui_exists(control):
            try:
                cmds.control(control, edit=True, enable=enabled)
            except Exception:
                pass


def _refresh_ui():
    if not cmds.window(WINDOW_NAME, exists=True):
        return
    if _OPERATION_STARTED:
        return

    try:
        state = current_state(initialize_if_missing=False)
        if not state:
            cmds.text("zdivStatusText", edit=True, label="Not Initialized")
            cmds.intSliderGrp("zdivSlider", edit=True, enable=False, value=1)
            _refresh_divide_estimate()
            _refresh_smart_context_ui()
            return
        label = "SDiv {0} / {1}".format(state["active_level"], state["max_level"])
        cmds.text("zdivStatusText", edit=True, label=label)
        cmds.intSliderGrp(
            "zdivSlider",
            edit=True,
            minValue=state["min_level"],
            maxValue=state["max_level"],
            fieldMinValue=state["min_level"],
            fieldMaxValue=max(10, state["max_level"]),
            value=state["active_level"],
            enable=state["max_level"] > state["min_level"],
        )
        crease_level = _get_int_attr(state["active_node"], ATTR_CREASE_LEVEL) or 0
        if _ui_exists("zdivCreaseLevelSlider"):
            cmds.intSliderGrp("zdivCreaseLevelSlider", edit=True, value=crease_level)
        _refresh_divide_estimate(state)
    except Exception as exc:
        cmds.text("zdivStatusText", edit=True, label="No mesh selected")
        if _ui_exists("zdivSlider"):
            cmds.intSliderGrp("zdivSlider", edit=True, enable=False, value=1)
        _refresh_divide_estimate()
    _refresh_smart_context_ui()


def show():
    if cmds.window(WINDOW_NAME, exists=True):
        cmds.deleteUI(WINDOW_NAME)

    cmds.window(
        WINDOW_NAME,
        title="ZBrush Divide for Maya",
        sizeable=True,
        widthHeight=(440, 480),
    )
    cmds.scrollLayout(childResizable=True, horizontalScrollBarThickness=0)
    cmds.columnLayout(adjustableColumn=True, rowSpacing=6, columnOffset=("both", 8))

    # Divide / SDiv
    cmds.frameLayout(
        label="Divide / SDiv",
        collapsable=True,
        collapse=False,
        marginWidth=8,
        marginHeight=8,
    )
    cmds.columnLayout(adjustableColumn=True, rowSpacing=6)
    cmds.text("zdivStatusText", label="メッシュを選択して Initialize")
    cmds.text(
        "zdivDivideEstimateText",
        label="Current: -   Approx. Next: -   Stored: -",
    )
    cmds.button(label="Initialize Selected as SDiv 1", command=lambda *_: _run(initialize_selected))
    cmds.checkBox("zdivSmoothCheck", label="Smt: Smooth Divide", value=True)
    cmds.checkBox("zdivKeepPreviousCheck", label="Keep Previous SDiv Levels", value=True)
    cmds.button(
        label="Divide",
        height=34,
        command=lambda *_: _run(
            lambda: divide(
                cmds.checkBox("zdivSmoothCheck", query=True, value=True),
                cmds.checkBox("zdivKeepPreviousCheck", query=True, value=True),
            )
        ),
    )
    cmds.rowLayout(numberOfColumns=2, adjustableColumn=1, columnWidth2=(200, 200))
    cmds.button(label="Lower Res", command=lambda *_: _run(lower_res))
    cmds.button(label="Higher Res", command=lambda *_: _run(higher_res))
    cmds.setParent("..")
    cmds.intSliderGrp(
        "zdivSlider",
        label="SDiv",
        field=True,
        minValue=1,
        maxValue=1,
        value=1,
        enable=False,
        changeCommand=lambda value: _run(lambda: set_sdiv(value)),
    )
    cmds.rowLayout(numberOfColumns=2, adjustableColumn=1, columnWidth2=(200, 200))
    cmds.button(label="Delete Lower", command=lambda *_: _run(delete_lower))
    cmds.button(label="Delete Higher", command=lambda *_: _run(delete_higher))
    cmds.setParent("..")
    cmds.separator(height=6, style="in")
    cmds.checkBox(
        "zdivKeepPreDivideCheck",
        label="Keep Pre-Divide Model (Hidden)",
        value=False,
    )
    cmds.button(
        label="Commit Current SDiv",
        height=30,
        command=lambda *_: _run(
            lambda: commit_current_sdiv(
                cmds.checkBox("zdivKeepPreDivideCheck", query=True, value=True)
            )
        ),
    )
    cmds.setParent("..")
    cmds.setParent("..")

    # Crease
    cmds.frameLayout(
        label="Crease",
        collapsable=True,
        collapse=True,
        marginWidth=8,
        marginHeight=8,
    )
    cmds.columnLayout(adjustableColumn=True, rowSpacing=6)
    cmds.floatSliderGrp(
        "zdivCreaseValueSlider",
        label="Value",
        field=True,
        minValue=0.0,
        maxValue=10.0,
        fieldMinValue=0.0,
        fieldMaxValue=20.0,
        value=10.0,
        precision=2,
    )
    cmds.intSliderGrp(
        "zdivCreaseLevelSlider",
        label="CreaseLvl",
        field=True,
        minValue=0,
        maxValue=8,
        fieldMinValue=0,
        fieldMaxValue=32,
        value=2,
        changeCommand=lambda value: _run(lambda: set_crease_level(value)),
    )
    cmds.rowLayout(numberOfColumns=2, adjustableColumn=1, columnWidth2=(200, 200))
    cmds.button(
        label="Crease Selected Edges",
        command=lambda *_: _run(
            lambda: crease_selected_edges(
                cmds.floatSliderGrp("zdivCreaseValueSlider", query=True, value=True),
                cmds.intSliderGrp("zdivCreaseLevelSlider", query=True, value=True),
            )
        ),
    )
    cmds.button(label="Uncrease Selected", command=lambda *_: _run(uncrease_selected_edges))
    cmds.setParent("..")
    cmds.button(
        label="Select Creased Edges",
        command=lambda *_: _run(select_creased_edges),
    )
    cmds.setParent("..")
    cmds.setParent("..")

    # Feature-aware polygon reduction
    cmds.frameLayout(
        label="Feature Aware Decimation",
        collapsable=True,
        collapse=True,
        marginWidth=8,
        marginHeight=8,
    )
    cmds.columnLayout(adjustableColumn=True, rowSpacing=6)
    cmds.optionMenu(
        "zdivDecimateModeMenu",
        label="Mode",
        changeCommand=_refresh_decimate_mode_ui,
    )
    cmds.menuItem(label="Percentage")
    cmds.menuItem(label="Target Vertices")
    cmds.menuItem(label="Target Triangles")
    cmds.floatSliderGrp(
        "zdivDecimatePercentSlider",
        label="Reduce %",
        field=True,
        minValue=0.0,
        maxValue=98.0,
        fieldMinValue=0.0,
        fieldMaxValue=99.9,
        value=70.0,
        precision=1,
    )
    cmds.intFieldGrp("zdivTargetVerticesField", label="Target Verts", value1=5000)
    cmds.intFieldGrp("zdivTargetTrianglesField", label="Target Tris", value1=10000)
    cmds.floatSliderGrp(
        "zdivFeatureSensitivitySlider",
        label="Sensitivity",
        field=True,
        minValue=0.0,
        maxValue=1.0,
        fieldMinValue=0.0,
        fieldMaxValue=1.0,
        value=0.55,
        precision=2,
    )
    cmds.floatSliderGrp(
        "zdivPreserveStrengthSlider",
        label="Preserve",
        field=True,
        minValue=0.0,
        maxValue=1.0,
        fieldMinValue=0.0,
        fieldMaxValue=1.0,
        value=1.0,
        precision=2,
    )
    cmds.checkBox("zdivDecimateDuplicateCheck", label="Duplicate Before Decimate", value=True)
    cmds.checkBox("zdivPreserveTopologyCheck", label="Preserve Topology", value=True)
    cmds.checkBox("zdivKeepBorderCheck", label="Keep Mesh Border", value=True)
    cmds.checkBox("zdivKeepUvBorderCheck", label="Keep UV Border", value=True)
    cmds.checkBox("zdivKeepHardEdgeCheck", label="Keep Hard Edge", value=True)
    cmds.checkBox("zdivKeepCreaseEdgeCheck", label="Keep Crease Edge", value=True)
    cmds.button(
        label="Decimate Feature Aware",
        command=lambda *_: _run(
            lambda: feature_aware_decimate(
                cmds.optionMenu("zdivDecimateModeMenu", query=True, value=True),
                cmds.floatSliderGrp("zdivDecimatePercentSlider", query=True, value=True),
                cmds.intFieldGrp("zdivTargetVerticesField", query=True, value1=True),
                cmds.intFieldGrp("zdivTargetTrianglesField", query=True, value1=True),
                cmds.floatSliderGrp("zdivFeatureSensitivitySlider", query=True, value=True),
                cmds.floatSliderGrp("zdivPreserveStrengthSlider", query=True, value=True),
                cmds.checkBox("zdivDecimateDuplicateCheck", query=True, value=True),
                cmds.checkBox("zdivPreserveTopologyCheck", query=True, value=True),
                cmds.checkBox("zdivKeepBorderCheck", query=True, value=True),
                cmds.checkBox("zdivKeepUvBorderCheck", query=True, value=True),
                cmds.checkBox("zdivKeepHardEdgeCheck", query=True, value=True),
                cmds.checkBox("zdivKeepCreaseEdgeCheck", query=True, value=True),
            )
        ),
    )
    cmds.setParent("..")
    cmds.setParent("..")

    # Smart retopology with quad or triangle output
    cmds.frameLayout(
        label="Smart Remesh",
        collapsable=True,
        collapse=True,
        marginWidth=8,
        marginHeight=8,
    )
    cmds.columnLayout(adjustableColumn=True, rowSpacing=6)
    cmds.optionMenu(
        "zdivSmartTopologyMenu",
        label="Output",
        changeCommand=_smart_topology_changed,
    )
    cmds.menuItem(label="Quads")
    cmds.menuItem(label="Triangles")
    cmds.text("zdivSmartScopeText", label="Target: No mesh selected")
    cmds.text(
        "zdivSmartCountText",
        label="Current: -   Target: 5,000   Result: -",
    )
    cmds.intFieldGrp(
        "zdivSmartTargetFacesField",
        label="Target Polygons",
        value1=5000,
        changeCommand=_smart_target_field_changed,
    )
    cmds.button(
        label="Calculate From Selection",
        annotation="Count polygons on the selected faces, or on the complete selected mesh.",
        command=lambda *_: _run(
            lambda: calculate_smart_target_polygons(
                cmds.optionMenu("zdivSmartTopologyMenu", query=True, value=True)
            )
        ),
    )
    cmds.rowLayout(
        numberOfColumns=3,
        adjustableColumn=3,
        columnWidth3=(132, 132, 132),
    )
    cmds.button(
        label="-50%",
        command=lambda *_: _run(lambda: adjust_smart_target_polygons(-50)),
    )
    cmds.button(
        label="-30%",
        command=lambda *_: _run(lambda: adjust_smart_target_polygons(-30)),
    )
    cmds.button(
        label="-10%",
        command=lambda *_: _run(lambda: adjust_smart_target_polygons(-10)),
    )
    cmds.setParent("..")
    cmds.rowLayout(
        numberOfColumns=3,
        adjustableColumn=3,
        columnWidth3=(132, 132, 132),
    )
    cmds.button(
        label="+10%",
        command=lambda *_: _run(lambda: adjust_smart_target_polygons(10)),
    )
    cmds.button(
        label="+30%",
        command=lambda *_: _run(lambda: adjust_smart_target_polygons(30)),
    )
    cmds.button(
        label="+50%",
        command=lambda *_: _run(lambda: adjust_smart_target_polygons(50)),
    )
    cmds.setParent("..")
    cmds.intSliderGrp(
        "zdivSmartToleranceSlider",
        label="Tolerance %",
        field=True,
        minValue=1,
        maxValue=50,
        fieldMinValue=1,
        fieldMaxValue=100,
        value=10,
    )
    cmds.floatSliderGrp(
        "zdivSmartSensitivitySlider",
        label="Feature Sens",
        field=True,
        minValue=0.0,
        maxValue=1.0,
        fieldMinValue=0.0,
        fieldMaxValue=1.0,
        value=0.55,
        precision=2,
    )
    cmds.floatSliderGrp(
        "zdivSmartRegularitySlider",
        label="Regularity",
        field=True,
        minValue=0.0,
        maxValue=1.0,
        fieldMinValue=0.0,
        fieldMaxValue=1.0,
        value=0.35,
        precision=2,
    )
    cmds.floatSliderGrp(
        "zdivSmartUniformitySlider",
        label="Uniformity",
        field=True,
        minValue=0.0,
        maxValue=1.0,
        fieldMinValue=0.0,
        fieldMaxValue=1.0,
        value=0.2,
        precision=2,
    )
    cmds.floatSliderGrp(
        "zdivSmartAnisotropySlider",
        label="Anisotropy",
        field=True,
        minValue=0.0,
        maxValue=1.0,
        fieldMinValue=0.0,
        fieldMaxValue=1.0,
        value=0.65,
        precision=2,
    )
    cmds.floatSliderGrp(
        "zdivSmartEdgeDeviationSlider",
        label="Edge Dev",
        field=True,
        minValue=0.01,
        maxValue=1.0,
        fieldMinValue=0.01,
        fieldMaxValue=1.0,
        value=0.2929,
        precision=3,
    )
    cmds.checkBox("zdivSmartDuplicateCheck", label="Duplicate Before Processing", value=True)
    cmds.checkBox("zdivSmartPreserveFeaturesCheck", label="Preserve Silhouette Features", value=True)
    cmds.button(
        label="Smart Remesh",
        height=32,
        command=lambda *_: _run(
            lambda: smart_remesh(
                cmds.optionMenu("zdivSmartTopologyMenu", query=True, value=True),
                cmds.intFieldGrp("zdivSmartTargetFacesField", query=True, value1=True),
                cmds.intSliderGrp("zdivSmartToleranceSlider", query=True, value=True),
                cmds.floatSliderGrp("zdivSmartSensitivitySlider", query=True, value=True),
                cmds.checkBox("zdivSmartPreserveFeaturesCheck", query=True, value=True),
                cmds.checkBox("zdivSmartDuplicateCheck", query=True, value=True),
                cmds.floatSliderGrp("zdivSmartRegularitySlider", query=True, value=True),
                cmds.floatSliderGrp("zdivSmartUniformitySlider", query=True, value=True),
                cmds.floatSliderGrp("zdivSmartAnisotropySlider", query=True, value=True),
                cmds.floatSliderGrp("zdivSmartEdgeDeviationSlider", query=True, value=True),
            )
        ),
    )
    cmds.separator(height=6, style="in")
    cmds.checkBox(
        "zdivOptimizeDuplicateCheck",
        label="Duplicate Before Optimize",
        value=True,
    )
    cmds.button(
        label="Optimize Planar Topology",
        height=32,
        annotation="Optimize coplanar regions, then remove resulting n-gons.",
        command=lambda *_: _run(
            lambda: optimize_planar_topology(
                cmds.checkBox("zdivOptimizeDuplicateCheck", query=True, value=True)
            )
        ),
    )
    cmds.setParent("..")
    cmds.setParent("..")

    cmds.showWindow(WINDOW_NAME)
    cmds.scriptJob(
        event=["SelectionChanged", _selection_changed],
        parent=WINDOW_NAME,
        protected=True,
    )
    _refresh_decimate_mode_ui()
    _refresh_ui()


def _run(function):
    global _OPERATION_STARTED
    _OPERATION_STARTED = False
    cmds.waitCursor(state=True)
    try:
        result = function()
        _OPERATION_STARTED = False
        _refresh_ui()
        return result
    except Exception as exc:
        if _OPERATION_STARTED:
            try:
                cmds.undo()
            except Exception:
                pass
        _OPERATION_STARTED = False
        cmds.warning("ZBrush Divide Tool: {0}".format(_exception_text(exc)))
        _refresh_ui()
        return None
    finally:
        cmds.waitCursor(state=False)


if __name__ == "__main__":
    show()
