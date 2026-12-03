# -*- coding: utf-8 -*-
"""📦 Country pack import module.

Reverses country_pack.py: given a country pack GeoPackage (built by
build_country_pack()) and an empty working directory, reconstructs a
fully configured GeoE3 project there - study_area/study_area.gpkg, the
study area's own raster masks and combined_mask.vrt, every configured
input the model points at, every already-computed result, and
model.json itself - ready to open as a project with no further setup.

The pack's own PROJECT_MODEL_TABLE_NAME table is the starting point: it
is a verbatim copy of the exporting project's model.json, including
every indicator's original (now stale, pointing at the exporting
machine) source-field values. Those same values are what
indicator_source()/project_level_sources()/result_sources() used to
decide what to write into the pack and under what layer name - so
walking the model with the exact same field-mapping constants recovers,
for each layer name in the pack, which field on which node to overwrite
with a freshly-extracted local path. A table name starting with
STUDY_AREA_MASK_TABLE_PREFIX is one of study_area_mask_sources()'s
per-part raster masks (extracted to study_area/{area_name}.tif, then
combined_mask.vrt is rebuilt locally from whichever of them survived -
see _rebuild_combined_mask_vrt()). Every other table name that doesn't
match one of the three model-driven categories (and isn't one of the
two fixed metadata tables) is assumed to be a study_area.gpkg layer,
bundled wholesale on export - see study_area_sources()'s docstring for
why that's a safe assumption today.

Styles embedded in the pack's layer_styles table (see country_pack.py's
_apply_style()) are intentionally not restored here - out of scope for
"the project is configured and ready to run."

Every function here does its own file I/O (GDAL/OGR) and never touches
QgsProject.instance() - safe to call from a QgsTask worker thread, same
as country_pack.py.
"""

import json
import os
from typing import Callable, Dict, List, Optional

from osgeo import gdal, ogr
from qgis.core import Qgis, QgsRasterLayer

from geest.core.country_pack import (
    INDEX_SCORE_TABLE_NAME,
    PROJECT_LEVEL_SOURCES,
    PROJECT_MODEL_TABLE_NAME,
    RESULT_SUFFIX,
    S2S_VECTOR_FIELD_BY_MODE,
    STUDY_AREA_MASK_TABLE_PREFIX,
    TOP_LEVEL_RESULT_RASTER_FIELDS,
    TOP_LEVEL_SUBNATIONAL_AGGREGATION_FIELDS,
    _indicator_source_field,
    _iter_result_nodes,
    _project_level_source_field,
)
from geest.utilities import log_message, resources_path

#: Suffixes a configured-input field can end in, each stripped to get
#: the "widget_key"-style prefix the matching datasource widget uses
#: for its companion "already-loaded-layer" fields (_layer_name/
#: _layer_provider_type/_layer_crs/_layer_wkb_type/_layer_id - see
#: VectorDataSourceWidget/RasterDataSourceWidget.update_attributes(),
#: confirmed against real model.json field names). Order matters -
#: "_layer_source" must be checked before the generic "_source" would
#: ever be (it isn't, but keeps the intent obvious).
_LAYER_FIELD_SUFFIXES = ("_layer_source", "_shapefile", "_raster")


def _layer_field_prefix(field_name: str) -> Optional[str]:
    """The widget-key prefix a configured-input field's companion layer-metadata fields use.

    Args:
        field_name: A field name resolved by _indicator_source_field()/
            _project_level_source_field() (e.g. "multi_buffer_point_
            layer_source", "aggregation_layer_source", "raster_mask_
            raster").

    Returns:
        The prefix to use for "{prefix}_layer_id" etc, or None if this
        field has no such companions (road_network_layer_path and the
        CSV/ACLED field don't - confirmed against real model.json, see
        AcledCsvDataSourceWidget.update_attributes()).
    """
    for suffix in _LAYER_FIELD_SUFFIXES:
        if field_name.endswith(suffix):
            return field_name[: -len(suffix)]
    return None


def sync_layer_metadata_fields(node: dict, field_name: str, layer) -> None:
    """Point a configured input's "already-loaded-layer" companion fields at a freshly loaded QgsMapLayer.

    VectorDataSourceWidget/RasterDataSourceWidget restore their combo
    box selection by looking up "{prefix}_layer_id" in the currently
    open QgsProject - a layer_id copied verbatim from the exporting
    machine's QGIS session never matches anything in a freshly loaded
    project, so the widget would show no selection even though the
    underlying file is correctly referenced. Call this once the
    corresponding layer has actually been added to QgsProject.instance()
    so those fields point at it instead.

    Args:
        node: The indicator dict, or the top-level model dict for a
            project-level source.
        field_name: The field _indicator_source_field()/
            _project_level_source_field() resolved for this source.
        layer: The QgsMapLayer just added to the project for this source.
    """
    prefix = _layer_field_prefix(field_name)
    if not prefix:
        return
    node[f"{prefix}_layer_name"] = layer.name()
    node[f"{prefix}_layer_provider_type"] = layer.providerType()
    node[f"{prefix}_layer_crs"] = layer.crs().authid()
    node[f"{prefix}_layer_id"] = layer.id()
    if hasattr(layer, "wkbType"):
        node[f"{prefix}_layer_wkb_type"] = layer.wkbType()


#: Extra top-level composite product field -> its QML style filename
#: under geest/resources/qml/ - confirmed directly from each product's
#: own computation code, not guessed: wee_by_population_score_processor.py,
#: opportunities_by_wee_score_processor.py,
#: opportunities_by_wee_score_population_processor.py,
#: opportunities_mask_processor.py and subnational_aggregation_processor.py
#: each write exactly these source_qml files next to their own output.
RESULT_QML_BY_FIELD = {
    "geoe3_score_ghsl_masked_result_file": "analysis.qml",
    "geoe3_by_population": "geoe3_by_population_score.qml",
    "geoe3_score_by_population_ghsl_masked_result_file": "geoe3_by_population_score.qml",
    "opportunities_mask_result_file": "mask.qml",
    "geoe3_score_subnational_aggregation": "geoe3_score_vector.qml",
    "geoe3_score_ghsl_masked_subnational_aggregation": "geoe3_score_vector.qml",
    "geoe3_by_population_subnational_aggregation": "geoe3_by_population_vector_score.qml",
    "geoe3_score_by_population_ghsl_masked_subnational_aggregation": "geoe3_by_population_vector_score.qml",
}

#: "role" (as workflow_base.py's _combine_rasters_to_vrt() calls it,
#: matching JsonTreeItem.role) -> its QML style filename.
_ROLE_QML = {
    "dimension": "dimension.qml",
    "factor": "factor.qml",
    "indicator": "indicator.qml",
    "analysis": "analysis.qml",
}

#: PROJECT_LEVEL_SOURCES output layer name -> the model.json field that
#: holds its *original* display name, if one is tracked.
#: sync_layer_metadata_fields() writes "{prefix}_layer_name" (= the live
#: layer's own .name()) whenever that project-level input was loaded
#: into a project at some point - confirmed against a real model.json
#: ("population_layer_name", "aggregation_layer_name", etc). road_network
#: has no companion field at all (road_network_layer_path matches none of
#: _LAYER_FIELD_SUFFIXES - see _layer_field_prefix()), so it's absent
#: here and keeps its fixed "road_network" name on import; there is no
#: better name recorded anywhere for it.
PROJECT_LEVEL_DISPLAY_NAME_FIELD = {
    "population": "population_layer_name",
    "point_mask": "point_mask_layer_name",
    "polygon_mask": "polygon_mask_layer_name",
    "raster_mask": "raster_mask_layer_name",
    "aggregation_boundary": "aggregation_layer_name",
}

#: TOP_LEVEL_RESULT_RASTER_FIELDS/TOP_LEVEL_SUBNATIONAL_AGGREGATION_FIELDS
#: field name -> the exact label tree_panel.py's own "Add ... to Map"
#: actions use for that same layer in a live run (confirmed against
#: tree_panel.py directly, not guessed), so an imported pack's legend
#: reads the same as a live run's would.
TOP_LEVEL_RESULT_DISPLAY_NAMES = {
    "geoe3_score_ghsl_masked_result_file": "Masked GeoE3 Score",
    "geoe3_by_population": "GeoE3 by Population",
    "geoe3_score_by_population_ghsl_masked_result_file": "Masked GeoE3 by Population Score",
    "opportunities_mask_result_file": "Job Opportunities Mask",
    "geoe3_score_subnational_aggregation": "GeoE3 Score Aggregate",
    "geoe3_score_ghsl_masked_subnational_aggregation": "GeoE3 Score GHSL Masked Aggregate",
    "geoe3_by_population_subnational_aggregation": "GeoE3 by Population Aggregate",
    "geoe3_score_by_population_ghsl_masked_subnational_aggregation": "GeoE3 Score by Population GHSL Masked Aggregate",
}

#: Label the top-level analysis result gets added to the map under in a
#: live run (see tree_panel.py's own add_to_map(..., layer_name="GeoE3
#: Score", ...) calls) - not analysis_name, which the live tree view
#: itself doesn't use for this either.
TOP_LEVEL_ANALYSIS_DISPLAY_NAME = "GeoE3 Score"


def result_layer_roles(model: dict) -> Dict[str, str]:
    """layer_name -> "role" (dimension/factor/indicator/analysis) for every result_sources() output.

    Walks the exact same nodes _iter_result_nodes() does, so a role can
    never disagree with how result_sources() named the layer in the
    first place - unlike guessing the role back out of the layer name's
    "dim_"/"fac_" prefix, this also correctly distinguishes the
    top-level analysis node (by identity, "node is model") from a
    coincidentally-similarly-named indicator.

    Args:
        model: The parsed model.json document.

    Returns:
        One entry per "{name}_result" layer result_sources() would
        produce for this model.
    """
    roles = {}
    for name, node in _iter_result_nodes(model):
        if not node.get("result_file"):
            continue
        if node is model:
            role = "analysis"
        elif name.startswith("dim_"):
            role = "dimension"
        elif name.startswith("fac_"):
            role = "factor"
        else:
            role = "indicator"
        roles[f"{name}{RESULT_SUFFIX}"] = role
    return roles


def result_qml_path(layer_name: str, result_roles: Dict[str, str]) -> Optional[str]:
    """The QML style file to apply to a result_sources() layer, if any.

    Args:
        layer_name: A layer name produced by result_sources().
        result_roles: result_layer_roles(model)'s output.

    Returns:
        Absolute path to a file under geest/resources/qml/, or None if
        this layer isn't a recognised result_sources() output.
    """
    role = result_roles.get(layer_name)
    filename = RESULT_QML_BY_FIELD.get(layer_name) or (_ROLE_QML.get(role) if role else None)
    return resources_path("resources", "qml", filename) if filename else None


def layer_display_names(
    model: dict,
    indicator_targets: Dict[str, tuple],
    project_targets: Dict[str, tuple],
) -> Dict[str, str]:
    """layer_name -> the human-friendly name the QGIS legend should show for it.

    source.layer_name (an indicator's "id" slug, a fixed project-level
    key like "road_network", or a "{name}_result" technical key) is a
    stable machine key, not what the original project's Layers panel
    showed - importing a country pack must not surface that key
    verbatim as the layer's display name. This resolves, for every
    layer_name this import pipeline can produce, the pretty title
    model.json already carries next to that key (an indicator's
    "indicator" field, a factor/dimension's "name" field, a project-
    level input's own tracked "{prefix}_layer_name", or the fixed label
    a live run's own "Add ... to Map" actions use for a top-level
    composite product - see TOP_LEVEL_RESULT_DISPLAY_NAMES/
    TOP_LEVEL_ANALYSIS_DISPLAY_NAME).

    Args:
        model: The parsed model.json document.
        indicator_targets: _indicator_import_targets(model, pack_path)'s
            output - reused rather than recomputed, the caller already
            has it.
        project_targets: _project_level_import_targets(model)'s output -
            reused rather than recomputed, the caller already has it.

    Returns:
        One entry per layer_name a pretty name could be resolved for.
        Callers should fall back to the layer_name itself for anything
        missing (study_area.gpkg layers, and project-level road_network -
        the two categories with no original display name tracked
        anywhere in model.json).
    """
    names: Dict[str, str] = {}

    for layer_name, (indicator, _field_name, _kind) in indicator_targets.items():
        title = indicator.get("indicator")
        if title:
            names[layer_name] = title

    for output_layer_name, display_field in PROJECT_LEVEL_DISPLAY_NAME_FIELD.items():
        if output_layer_name not in project_targets:
            continue
        title = model.get(display_field)
        if title:
            names[output_layer_name] = title

    for layer_name, (node, _field_name, _kind) in _result_import_targets(model).items():
        if layer_name in TOP_LEVEL_RESULT_DISPLAY_NAMES:
            names[layer_name] = TOP_LEVEL_RESULT_DISPLAY_NAMES[layer_name]
        elif node is model:
            names[layer_name] = TOP_LEVEL_ANALYSIS_DISPLAY_NAME
        elif layer_name.startswith("dim_") or layer_name.startswith("fac_"):
            title = node.get("name")
            if title:
                names[layer_name] = title
        else:
            title = node.get("indicator")
            if title:
                names[layer_name] = title

    return names


def layer_group_paths(model: dict) -> Dict[str, List[str]]:
    """layer_name -> the pretty-named subgroup path that layer's own group should nest under.

    Mirrors JsonTreeItem.getDisplayPaths()[:-1] (the groups ABOVE an
    item's own layer, named by pretty display title rather than id
    slug) for every layer_name this import pipeline can produce, so an
    imported project's Layers panel is organised the same way a live
    run's add_to_map()/add_grid_layer_to_map() would - not flat buckets
    with correctly-named layers but no hierarchy (worldbank/GeoE3 issue
    #543).

    Args:
        model: The parsed model.json document.

    Returns:
        layer_name -> [dimension_name] for a factor's own input/result
        layer, or [dimension_name, factor_name] for an indicator's own
        input/result layer. A layer_name absent here sits flat in its
        own top-level group - a dimension's own result, the top-level
        analysis result, a project-level input, and a study_area.gpkg
        layer have no dimension/factor path to nest under in a live run
        either - same as a dimension/factor with neither "name" nor
        "id" set, which would otherwise nest under a blank group name.
    """
    paths: Dict[str, List[str]] = {}
    for dimension in model.get("dimensions", []):
        dimension_name = dimension.get("name") or dimension.get("id", "")
        for factor in dimension.get("factors", []):
            factor_name = factor.get("name") or factor.get("id", "")
            factor_id = factor.get("id")
            if dimension_name and factor_id:
                paths[f"fac_{factor_id}{RESULT_SUFFIX}"] = [dimension_name]
            if not (dimension_name and factor_name):
                continue
            for indicator in factor.get("indicators", []):
                indicator_id = indicator.get("id")
                if not indicator_id:
                    continue
                group_path = [dimension_name, factor_name]
                paths[indicator_id] = group_path
                paths[f"{indicator_id}{RESULT_SUFFIX}"] = group_path
    return paths


def _all_table_names(pack_path: str) -> set:
    """Every table name a country pack GeoPackage contains, vector and raster alike.

    Args:
        pack_path: Path to the country pack GeoPackage.

    Returns:
        Every table name gpkg_contents lists, or an empty set if the
        file can't be opened at all.
    """
    dataset = gdal.OpenEx(pack_path, gdal.OF_ALL)
    if dataset is None:
        return set()
    names = set()
    result = dataset.ExecuteSQL("SELECT table_name FROM gpkg_contents")
    for feature in result:
        names.add(feature.GetField("table_name"))
    dataset.ReleaseResultSet(result)
    dataset = None
    return names


def _read_project_model(pack_path: str) -> dict:
    """Read the pack's PROJECT_MODEL_TABLE_NAME table back into a dict.

    Args:
        pack_path: Path to the country pack GeoPackage.

    Returns:
        The parsed model.json document the pack was built from.

    Raises:
        RuntimeError: If the pack can't be opened or has no
            PROJECT_MODEL_TABLE_NAME table (i.e. isn't a country pack,
            or predates this feature).
    """
    dataset = gdal.OpenEx(pack_path, gdal.OF_ALL)
    if dataset is None:
        raise RuntimeError(f"Could not open country pack '{pack_path}'")
    layer = dataset.GetLayerByName(PROJECT_MODEL_TABLE_NAME)
    if layer is None:
        dataset = None
        raise RuntimeError(
            f"'{pack_path}' has no {PROJECT_MODEL_TABLE_NAME} table - "
            "it isn't a country pack, or was built before this feature existed."
        )
    feature = layer.GetNextFeature()
    model = json.loads(feature.GetField("model_json"))
    dataset = None
    return model


def _pack_table_kind(pack_path: str, table_name: str) -> str:
    """Whether a table actually bundled in the pack is raster- or vector-backed.

    Ground truth, unlike _s2s_field_kind(): that helper opens the
    indicator's *original*, exporting-machine source path to guess its
    kind - which fails (now handled, see its docstring) when that path
    doesn't exist on the importing machine. Here the pack itself is
    opened instead, which always exists (it's the file being imported),
    so this is immune to that whole class of problem.

    Args:
        pack_path: Path to the country pack GeoPackage.
        table_name: Name of the table to check.

    Returns:
        "raster" if the table opens as a raster subdataset, "vector"
        otherwise.
    """
    try:
        dataset = gdal.Open(f"GPKG:{pack_path}:{table_name}")
    except RuntimeError:
        dataset = None
    kind = "raster" if dataset is not None else "vector"
    dataset = None
    return kind


def _indicator_import_targets(model: dict, pack_path: str) -> Dict[str, tuple]:
    """layer_name -> (indicator, field_name, kind) for every indicator's configured input.

    Mirrors indicator_source()'s own traversal and field resolution (via
    _indicator_source_field()) so a layer name found in the pack maps
    back to the exact field that produced it.

    Args:
        model: The parsed model.json document.
        pack_path: Path to the country pack GeoPackage - used to confirm
            the real kind of an S2S_VECTOR_FIELD_BY_MODE field directly
            against the bundled table (see _pack_table_kind()), since
            _indicator_source_field()'s own guess for that field can
            only be based on the indicator's stale, exporting-machine
            path.

    Returns:
        One entry per indicator that has a file-based input configured.
    """
    targets = {}
    for dimension in model.get("dimensions", []):
        for factor in dimension.get("factors", []):
            for indicator in factor.get("indicators", []):
                layer_name = indicator.get("id")
                if not layer_name:
                    continue
                resolved = _indicator_source_field(indicator)
                if resolved:
                    field_name, kind, _, _ = resolved
                    if field_name in S2S_VECTOR_FIELD_BY_MODE.values():
                        kind = _pack_table_kind(pack_path, layer_name)
                    targets[layer_name] = (indicator, field_name, kind)
    return targets


def _project_level_import_targets(model: dict) -> Dict[str, tuple]:
    """layer_name -> (field_name, kind) for every project-level configured input.

    Args:
        model: The parsed model.json document.

    Returns:
        One entry per project-level input (road network, population,
        masks, aggregation boundary) that's actually configured.
    """
    targets = {}
    for layer_name, field_names, kind in PROJECT_LEVEL_SOURCES:
        field_name = _project_level_source_field(model, field_names)
        if not field_name:
            continue
        actual_kind = kind or ("raster" if model.get("population_source") == "raster" else "vector")
        targets[layer_name] = (field_name, actual_kind)
    return targets


def _result_import_targets(model: dict) -> Dict[str, tuple]:
    """layer_name -> (node, field_name, kind) for every already-computed result.

    Args:
        model: The parsed model.json document.

    Returns:
        One entry per indicator/factor/dimension/top-level node that has
        a result_file configured, keyed by result_sources()'s own
        "{name}_result" naming, plus one entry per configured extra
        top-level composite product (TOP_LEVEL_RESULT_RASTER_FIELDS/
        TOP_LEVEL_SUBNATIONAL_AGGREGATION_FIELDS), keyed by their own
        field name directly (see result_sources()'s docstring - these
        don't need dim_/fac_ prefixing, their names are already unique).
    """
    targets = {
        f"{name}{RESULT_SUFFIX}": (node, "result_file", "raster")
        for name, node in _iter_result_nodes(model)
        if node.get("result_file")
    }
    for field in TOP_LEVEL_RESULT_RASTER_FIELDS:
        if model.get(field):
            targets[field] = (model, field, "raster")
    for field in TOP_LEVEL_SUBNATIONAL_AGGREGATION_FIELDS:
        if model.get(field):
            targets[field] = (model, field, "vector")
    return targets


def _sync_s2s_output_path(indicator: dict) -> None:
    """Point a Space2Stats indicator's s2s_output_path at its new, already-rewritten layer_source file.

    s2s_output_path duplicates the SAME GeoPackage environmental_
    hazards_layer_source/nighttime_lights_layer_source references (just
    without the "|layername=" suffix) - confirmed on a real regional-
    scale project. Only the layer_source field is rewritten by the main
    import loop (it's the field indicator_source() actually reads);
    this keeps the duplicate in sync so it doesn't keep pointing at the
    exporting machine's path.

    Args:
        indicator: One (already-rewritten) indicator object from the
            reconstructed model.
    """
    if not indicator.get("s2s_output_path"):
        return
    for field_name in S2S_VECTOR_FIELD_BY_MODE.values():
        value = indicator.get(field_name)
        if value:
            indicator["s2s_output_path"] = value.split("|layername=")[0]
            return


def _extract_raster(pack_path: str, table_name: str, out_dir: str) -> str:
    """Pull one raster table out of the pack as a standalone GeoTIFF.

    Args:
        pack_path: Path to the country pack GeoPackage.
        table_name: Name of the raster table to extract.
        out_dir: Directory to write the GeoTIFF into (created if needed).

    Returns:
        Path to the written GeoTIFF.

    Raises:
        RuntimeError: If the translate fails.
    """
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, f"{table_name}.tif")
    result = gdal.Translate(out_path, f"GPKG:{pack_path}:{table_name}", format="GTiff")
    if result is None:
        raise RuntimeError(f"Failed to extract raster '{table_name}': {gdal.GetLastErrorMsg()}")
    result = None  # noqa: F841 - closes/flushes the dataset
    # gdal.Translate() returning a dataset handle isn't proof the file it
    # points at is actually usable - the same "didn't raise, but wrote
    # nothing real" failure mode confirmed for gdal:warpreproject (see
    # WorkflowBase._subset_raster_layer()) is worth guarding against
    # here too, rather than letting a broken extraction surface as a
    # confusing failure the next time something tries to open it.
    if QgsRasterLayer(out_path).isValid() is False:
        raise RuntimeError(f"Extracted raster '{table_name}' is not a usable raster: '{out_path}'.")
    return out_path


def _extract_study_area_mask(pack_path: str, table_name: str, study_area_dir: str) -> str:
    """Pull one study-area mask raster table out of the pack into study_area/{area_name}.tif.

    Args:
        pack_path: Path to the country pack GeoPackage.
        table_name: Name of the mask raster table (STUDY_AREA_MASK_TABLE_
            PREFIX + area_name - see country_pack.py's
            study_area_mask_sources()).
        study_area_dir: The reconstructed project's study_area directory
            (created if needed).

    Returns:
        Path to the written GeoTIFF.

    Raises:
        RuntimeError: If the translate fails.
    """
    os.makedirs(study_area_dir, exist_ok=True)
    area_name = table_name[len(STUDY_AREA_MASK_TABLE_PREFIX) :]
    out_path = os.path.join(study_area_dir, f"{area_name}.tif")
    result = gdal.Translate(out_path, f"GPKG:{pack_path}:{table_name}", format="GTiff")
    if result is None:
        raise RuntimeError(f"Failed to extract study area mask '{table_name}': {gdal.GetLastErrorMsg()}")
    result = None  # noqa: F841 - closes/flushes the dataset
    return out_path


def _rebuild_combined_mask_vrt(study_area_dir: str, mask_paths: List[str]) -> None:
    """Rebuild study_area/combined_mask.vrt from the restored mask GeoTIFFs.

    Mirrors StudyAreaProcessingTask.create_raster_vrt()'s own gdal.
    BuildVRT call exactly. Rebuilding locally rather than bundling and
    restoring the VRT's XML verbatim, since BuildVRT already produces a
    portable result (relativeToVRT="1" with bare sibling filenames, no
    absolute paths - confirmed against real generated VRTs) and
    regenerating is simpler than keeping a separate text blob in sync
    with however many of the original mask tables actually survived the
    round trip.

    Args:
        study_area_dir: The reconstructed project's study_area directory.
        mask_paths: Paths to the restored mask GeoTIFFs. A no-op if empty
            (nothing was bundled, or every mask table was skipped).

    Raises:
        RuntimeError: If the VRT build fails.
    """
    if not mask_paths:
        return
    vrt_path = os.path.join(study_area_dir, "combined_mask.vrt")
    result = gdal.BuildVRT(vrt_path, mask_paths, separate=False)
    if result is None:
        raise RuntimeError(f"Failed to rebuild combined_mask.vrt: {gdal.GetLastErrorMsg()}")
    result = None  # noqa: F841 - closes/flushes the dataset


def _extract_csv(pack_path: str, table_name: str, out_dir: str) -> str:
    """Pull one vector table out of the pack as a standalone CSV.

    The one CSV-sourced indicator type (FCV/ACLED) keeps its "longitude"/
    "latitude" columns as plain attribute fields even once reprojected
    into the pack as a point layer (X_POSSIBLE_NAMES/Y_POSSIBLE_NAMES
    only affects geometry interpretation on read, not the source
    columns) - so translating straight back to CSV recovers them as
    ordinary columns, no special handling needed.

    Args:
        pack_path: Path to the country pack GeoPackage.
        table_name: Name of the vector table to extract.
        out_dir: Directory to write the CSV into (created if needed).

    Returns:
        Path to the written CSV.

    Raises:
        RuntimeError: If the translate fails.
    """
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, f"{table_name}.csv")
    # pack_path on its own, with table_name as a trailing positional
    # selector - not "pack_path|layername=table_name" - see
    # _extract_vector_into()'s matching comment for why.
    options = gdal.VectorTranslateOptions(format="CSV", options=[table_name])
    result = gdal.VectorTranslate(out_path, pack_path, options=options)
    if result is None:
        raise RuntimeError(f"Failed to extract CSV '{table_name}': {gdal.GetLastErrorMsg()}")
    result = None  # noqa: F841 - closes/flushes the dataset
    return out_path


def _ensure_empty_gpkg(path: str) -> None:
    """Pre-create an empty, valid destination GeoPackage if it doesn't exist yet.

    _extract_vector_into() below decides "append" vs "create" purely by
    os.path.exists(out_gpkg) - the very first vector write into a given
    destination is the one case where GDAL has to create that GPKG from
    scratch while simultaneously reading pack_path. Confirmed live: on
    one Windows/GDAL build, that exact combination ("Error retrieving
    the source layer definition") failed for the first table into each
    of inputs.gpkg/study_area.gpkg/results.gpkg - three different
    destinations, same failure, every time it was the first write into
    a brand-new file - while every subsequent append into an
    already-existing destination succeeded. Pre-creating the (empty)
    destination up front means every real extraction is always an
    append, never a create, removing that one differing codepath
    entirely rather than chasing the exact GDAL/OS quirk behind it.

    Args:
        path: Destination GeoPackage path.
    """
    if os.path.exists(path):
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    driver = ogr.GetDriverByName("GPKG")
    data_source = driver.CreateDataSource(path)
    if data_source is None:
        raise RuntimeError(f"Failed to create '{path}': {gdal.GetLastErrorMsg()}")
    data_source = None  # noqa: F841 - closes/flushes the dataset


def _extract_vector_into(pack_path: str, table_name: str, out_gpkg: str) -> str:
    """Pull one vector table out of the pack and append it into a local GeoPackage.

    Args:
        pack_path: Path to the country pack GeoPackage.
        table_name: Name of the vector table to extract.
        out_gpkg: Path to the destination GeoPackage (created on first
            call, appended to thereafter).

    Returns:
        A "{out_gpkg}|layername={table_name}" URI for the new layer.

    Raises:
        RuntimeError: If the translate fails.
    """
    os.makedirs(os.path.dirname(out_gpkg), exist_ok=True)
    # Re-checked fresh on every call, not tracked across calls - see
    # build_country_pack()'s matching comment for the exact failure mode
    # ("append" meaning "have I written this KIND before" let a raster
    # write wipe an already-written vector layer) this avoids repeating.
    append = os.path.exists(out_gpkg)
    # pack_path on its own, with table_name as a trailing positional
    # selector in "options" - GDAL's Python API doesn't understand
    # QGIS's "path|layername=X" convention as a source string (see
    # country_pack.py's _split_source_uri() docstring: passed straight
    # through, it fails with "ERROR 1: hSrcDS == NULL"). This is the
    # same selector mechanism write_vector_source() already uses to
    # pick one layer out of a multi-layer source.
    options = gdal.VectorTranslateOptions(
        format="GPKG",
        layerName=table_name,
        accessMode="append" if append else None,
        options=[table_name],
    )
    result = gdal.VectorTranslate(out_gpkg, pack_path, options=options)
    if result is None:
        raise RuntimeError(f"Failed to extract vector '{table_name}': {gdal.GetLastErrorMsg()}")
    result = None  # noqa: F841 - closes/flushes the dataset
    return f"{out_gpkg}|layername={table_name}"


def import_country_pack(
    pack_path: str,
    working_directory: str,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
) -> Dict[str, List[str]]:
    """Reconstruct a full GeoE3 project from a country pack GeoPackage.

    Args:
        pack_path: Path to the country pack GeoPackage to import.
        working_directory: An empty (no model.json yet) directory to
            reconstruct the project into.
        progress_callback: Optional callback(done_count, total_count,
            current_table_name), called after each table is processed.

    Returns:
        {"imported": [...], "skipped": [...]} - table names successfully
        extracted and wired into the reconstructed model.json, and names
        that failed to extract (logged, not fatal to the rest of the
        import - the same "one bad source shouldn't abort everything"
        policy as build_country_pack()).

    Raises:
        RuntimeError: If working_directory already has a model.json (to
            avoid clobbering an existing project), or pack_path isn't a
            country pack (no PROJECT_MODEL_TABLE_NAME table).
    """
    model_json_path = os.path.join(working_directory, "model.json")
    if os.path.exists(model_json_path):
        raise RuntimeError(f"'{working_directory}' already has a model.json - import needs an empty working directory.")

    model = _read_project_model(pack_path)
    indicator_targets = _indicator_import_targets(model, pack_path)
    project_targets = _project_level_import_targets(model)
    result_targets = _result_import_targets(model)

    reserved = {INDEX_SCORE_TABLE_NAME, PROJECT_MODEL_TABLE_NAME}
    table_names = _all_table_names(pack_path) - reserved
    mask_table_names = {name for name in table_names if name.startswith(STUDY_AREA_MASK_TABLE_PREFIX)}
    study_area_layer_names = (
        table_names - set(indicator_targets) - set(project_targets) - set(result_targets) - mask_table_names
    )

    imports_dir = os.path.join(working_directory, "country_pack_imports")
    inputs_dir = os.path.join(imports_dir, "inputs")
    results_dir = os.path.join(imports_dir, "results")
    other_rasters_dir = os.path.join(imports_dir, "other_rasters")
    inputs_gpkg = os.path.join(imports_dir, "inputs.gpkg")
    results_gpkg = os.path.join(imports_dir, "results.gpkg")
    study_area_dir = os.path.join(working_directory, "study_area")
    study_area_gpkg = os.path.join(study_area_dir, "study_area.gpkg")

    _ensure_empty_gpkg(inputs_gpkg)
    _ensure_empty_gpkg(results_gpkg)
    _ensure_empty_gpkg(study_area_gpkg)

    imported: List[str] = []
    skipped: List[str] = []
    mask_paths: List[str] = []
    ordered_names = sorted(table_names)

    for index, table_name in enumerate(ordered_names):
        if progress_callback:
            progress_callback(index, len(ordered_names), table_name)
        try:
            if table_name in indicator_targets:
                node, field_name, kind = indicator_targets[table_name]
                if kind == "raster":
                    node[field_name] = _extract_raster(pack_path, table_name, inputs_dir)
                elif kind == "csv":
                    node[field_name] = _extract_csv(pack_path, table_name, inputs_dir)
                else:
                    node[field_name] = _extract_vector_into(pack_path, table_name, inputs_gpkg)
            elif table_name in project_targets:
                field_name, kind = project_targets[table_name]
                if kind == "raster":
                    model[field_name] = _extract_raster(pack_path, table_name, inputs_dir)
                else:
                    model[field_name] = _extract_vector_into(pack_path, table_name, inputs_gpkg)
            elif table_name in result_targets:
                node, field_name, kind = result_targets[table_name]
                if kind == "raster":
                    node[field_name] = _extract_raster(pack_path, table_name, results_dir)
                else:
                    node[field_name] = _extract_vector_into(pack_path, table_name, results_gpkg)
            elif table_name in mask_table_names:
                mask_paths.append(_extract_study_area_mask(pack_path, table_name, study_area_dir))
            elif table_name in study_area_layer_names:
                # Everything landing here is assumed to be a plain
                # study_area.gpkg vector layer (see this module's own
                # docstring) - true for every table actually bundled by
                # study_area_sources(), but not a safe assumption for a
                # raster table that didn't match any of the three
                # model-driven target dicts above (a stale indicator id,
                # a schema this importer doesn't know about yet, etc.).
                # _extract_vector_into() would just fail trying to OGR-
                # open it, dropping it into "skipped" with no trace of
                # it ever having been a raster at all (worldbank/GeoE3
                # field report, 2026-12-03). Checked against the pack
                # itself, not guessed from a model field, for the same
                # reason _pack_table_kind() exists at all - there's no
                # stale-path problem here since it never consults one.
                if _pack_table_kind(pack_path, table_name) == "raster":
                    _extract_raster(pack_path, table_name, other_rasters_dir)
                    log_message(
                        f"'{table_name}' is a raster table not referenced by any configured "
                        "input/result/mask - extracted to country_pack_imports/other_rasters/ "
                        "but no model.json field points at it.",
                        tag="GeoE3",
                        level=Qgis.Warning,
                    )
                else:
                    _extract_vector_into(pack_path, table_name, study_area_gpkg)
            else:
                continue
            imported.append(table_name)
        except Exception as e:
            # Broad on purpose, matching build_country_pack()'s own
            # policy: one bad table (corrupted, an unsupported pixel
            # type on this GDAL build, whatever) shouldn't abort
            # reconstructing everything else.
            log_message(f"Skipping '{table_name}' on import: {e}", tag="GeoE3")
            skipped.append(table_name)

    if progress_callback:
        progress_callback(len(ordered_names), len(ordered_names), "")

    try:
        _rebuild_combined_mask_vrt(study_area_dir, mask_paths)
    except Exception as e:
        log_message(f"Skipping combined_mask.vrt rebuild: {e}", tag="GeoE3")

    # The model records its own working directory - stale after a move,
    # same as every other path rewritten above.
    if "working_folder" in model:
        model["working_folder"] = working_directory

    # qgis_project_path points at the exporting project's own .qgz,
    # whose layers reference the exporting machine's paths - unlike
    # every other field above, there's no local copy of it to rewrite
    # to, so it's cleared rather than left dangling. If it survived,
    # the dock's open_associated_qgis_project() would load that .qgz
    # wholesale the moment this import finishes, pulling layers
    # pointing outside the new working directory into what's supposed
    # to be a freshly started QGIS project.
    if "qgis_project_path" in model:
        model["qgis_project_path"] = ""

    for dimension in model.get("dimensions", []):
        for factor in dimension.get("factors", []):
            for indicator in factor.get("indicators", []):
                _sync_s2s_output_path(indicator)

    with open(model_json_path, "w", encoding="utf-8") as f:
        json.dump(model, f, indent=2)

    return {"imported": imported, "skipped": skipped}
