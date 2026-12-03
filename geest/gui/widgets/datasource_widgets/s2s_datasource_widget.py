# -*- coding: utf-8 -*-
"""Space2Stats datasource widget."""

import json
import os
from typing import List, Optional

from qgis.core import (
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsGeometry,
    QgsLayerTreeGroup,
    QgsProject,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QSettings
from qgis.PyQt.QtWidgets import QLabel, QLineEdit, QMessageBox, QSizePolicy

from geest.core import S2STaskGate
from geest.core.tasks import S2SDownloaderTask

from .download_task_controls import DownloadTaskControls
from .vector_datasource_widget import VectorDataSourceWidget


class S2SDataSourceWidget(VectorDataSourceWidget):
    """Vector datasource widget with optional Space2Stats download support."""

    S3_LAYERS_GROUP_NAME = "S3 Layers"

    def add_internal_widgets(self) -> None:
        """Build base vector controls and append S2S controls."""
        super().add_internal_widgets()

        self.s2s_fields_line_edit = QLineEdit()
        self.s2s_fields_line_edit.setPlaceholderText("S2S fields (comma separated)")
        self.s2s_fields_line_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        initial_fields = self.attributes.get("s2s_fields", [])
        if isinstance(initial_fields, list) and initial_fields:
            self.s2s_fields_line_edit.setText(",".join(str(field) for field in initial_fields))
        elif isinstance(self.attributes.get("s2s_field"), str):
            self.s2s_fields_line_edit.setText(self.attributes.get("s2s_field"))
        self.s2s_fields_line_edit.textChanged.connect(self.update_attributes)
        self.layout.addWidget(self.s2s_fields_line_edit)

        self.s2s_controls = DownloadTaskControls(
            button_text="Download from S2S",
            tooltip="Download data from Space2Stats",
            click_handler=self.fetch_from_s2s,
        )
        self.s2s_fetch_button = self.s2s_controls.button
        self.layout.addWidget(self.s2s_controls.container)

        self.s2s_status_label = QLabel()
        self.s2s_status_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.s2s_status_label.setMinimumWidth(90)
        self.s2s_status_label.setMaximumWidth(170)
        self.layout.addWidget(self.s2s_status_label)

        self.layout.setStretchFactor(self.layer_combo, 4)
        self.layout.setStretchFactor(self.shapefile_line_edit, 4)
        self.layout.setStretchFactor(self.s2s_fields_line_edit, 3)

        self._s2s_error_handled = False
        self.s2s_task = None
        self._s2s_gate_token = None
        self.s2s_output_path = self.attributes.get("s2s_output_path", "")
        self._load_existing_s2s_output()

    # ------------------------------------------------------------------
    # Configuration hooks — subclasses override these to customise behaviour
    # ------------------------------------------------------------------

    def _get_s2s_filename(self) -> str:
        """Return the output filename stem (without extension)."""
        return f"s2s_{self.widget_key}"

    def _get_gate_label(self) -> str:
        """Return the S2S gate label used for serialising concurrent downloads."""
        return f"widget:{self.widget_key}"

    def _get_s2s_fields(self) -> List[str]:
        """Return the list of S2S fields to fetch."""
        return self._parse_fields(self.s2s_fields_line_edit.text())

    def _get_s2s_output_path(self, working_directory: str) -> str:
        """Return the full output path for the S2S GeoPackage."""
        return os.path.join(working_directory, "study_area", f"{self._get_s2s_filename()}.gpkg")

    def _resolve_default_s2s_output_path(self, working_directory: str) -> str:
        """Return the default S2S output path for auto-load (may differ from _get_s2s_output_path)."""
        return self._get_s2s_output_path(working_directory)

    def _get_s2s_field_name(self) -> str:
        """Return a human-readable field name for UI messages."""
        return "S2S data"

    def _get_s2s_success_message(self) -> str:
        """Return the status text shown on successful download."""
        return "S2S download complete"

    def _get_empty_fields_error(self) -> str:
        """Return the error message when no fields are entered."""
        return "Please enter at least one S2S field (comma separated)."

    def _get_missing_field_error(self) -> str:
        """Return the error message when a required field is not configured."""
        return f"No S2S {self._get_s2s_field_name()} field is configured."

    def _validate_required_fields(self, fields: List[str]) -> str:
        """Validate fields and return an error message, or empty string if valid."""
        return ""

    # ------------------------------------------------------------------
    # Template methods
    # ------------------------------------------------------------------

    def fetch_from_s2s(self) -> None:
        """Template method: start a background task to fetch S2S data for the study area."""
        settings = QSettings()
        working_directory = settings.value("last_working_directory", "")
        if not working_directory or not os.path.exists(working_directory):
            QMessageBox.warning(
                self,
                "No Working Directory",
                "No valid working directory found. Please create or open a project first.",
            )
            return

        study_area_gpkg = os.path.join(working_directory, "study_area", "study_area.gpkg")
        if not os.path.exists(study_area_gpkg):
            QMessageBox.warning(
                self,
                "Study Area Required",
                "Study area GeoPackage not found. Please create a project first.",
            )
            return

        fields = self._get_s2s_fields()
        if not fields:
            QMessageBox.warning(
                self,
                "S2S Fields Required",
                self._get_empty_fields_error(),
            )
            return

        missing_field_error = self._validate_required_fields(fields)
        if missing_field_error:
            QMessageBox.warning(self, "S2S Field Required", missing_field_error)
            return

        aoi_layer = QgsVectorLayer(f"{study_area_gpkg}|layername=study_area_bboxes", "study_area_bboxes", "ogr")
        if not aoi_layer.isValid() or aoi_layer.featureCount() == 0:
            QMessageBox.warning(
                self,
                "Invalid Study Area",
                "Could not load study_area_bboxes from study_area.gpkg.",
            )
            return

        aoi_feature = self._build_aoi_feature(aoi_layer)
        if not aoi_feature:
            QMessageBox.warning(
                self,
                "Invalid AOI",
                "Failed to build AOI feature from study area geometry.",
            )
            return

        filename = self._get_s2s_filename()
        self.s2s_output_path = self._get_s2s_output_path(working_directory)

        gate_label = self._get_gate_label()
        token = S2STaskGate.acquire(gate_label)
        if not token:
            active = S2STaskGate.active_label() or "another panel"
            QMessageBox.information(
                self,
                "S2S Busy",
                f"Another S2S download is currently running ({active}). Please wait for it to finish.",
            )
            return
        self._s2s_gate_token = token

        self.s2s_controls.set_running()
        self.s2s_status_label.setText("Fetching S2S data...")

        self._s2s_error_handled = False
        self.s2s_task = S2SDownloaderTask(
            aoi=aoi_feature,
            fields=fields,
            working_dir=working_directory,
            filename=filename,
            spatial_join_method="centroid",
            geometry="point",
            delete_existing=True,
        )

        self.s2s_task.progress_updated.connect(self._on_s2s_progress)
        self.s2s_task.error_occurred.connect(self._on_s2s_error)
        self.s2s_task.taskCompleted.connect(self._on_s2s_completed)
        self.s2s_task.taskTerminated.connect(self._on_s2s_terminated)
        QgsApplication.taskManager().addTask(self.s2s_task)

    def _on_s2s_progress(self, message: str) -> None:
        """Update S2S status text from task progress."""
        self.s2s_status_label.setText(message)
        self.s2s_controls.update_progress(message)

    def _on_s2s_error(self, message: str) -> None:
        """Handle S2S task errors."""
        self._s2s_error_handled = True
        self._release_s2s_gate()
        self.s2s_status_label.setText("S2S download failed")
        self.s2s_controls.set_download_failed(message)
        friendly_message = self._humanize_s2s_error(message)
        QMessageBox.warning(self, "S2S Download Failed", friendly_message)

    def _on_s2s_terminated(self) -> None:
        """Handle cancelled/terminated S2S tasks."""
        self._release_s2s_gate()
        if self._s2s_error_handled:
            return
        self.s2s_status_label.setText("S2S task terminated")
        self.s2s_controls.set_cancelled()

    def _on_s2s_completed(self) -> None:
        """Load output layer after successful S2S task completion."""
        self._release_s2s_gate()
        self.s2s_controls.reset()

        if not self.s2s_output_path or not os.path.exists(self.s2s_output_path):
            self.s2s_status_label.setText("S2S output not found")
            self.s2s_controls.set_not_found(self.s2s_output_path)
            return

        layer_name = os.path.splitext(os.path.basename(self.s2s_output_path))[0]
        output_layer = self._load_or_reuse_vector_layer(self.s2s_output_path, layer_name)
        if output_layer is None:
            self.s2s_status_label.setText("S2S output invalid")
            self.s2s_controls.set_load_failed(self.s2s_output_path)
            QMessageBox.warning(self, "Invalid S2S Output", "S2S output file exists but could not be loaded.")
            return

        self._switch_to_layer_mode(output_layer)
        self.s2s_status_label.setText(self._get_s2s_success_message())
        self.s2s_controls.set_downloaded()
        self.update_attributes()

    def _release_s2s_gate(self) -> None:
        """Release global S2S gate lock for this widget task."""
        if getattr(self, "_s2s_gate_token", None):
            S2STaskGate.release(self._s2s_gate_token)
            self._s2s_gate_token = None

    def _load_existing_s2s_output(self) -> None:
        """Auto-select existing S2S output when available."""
        if not self.s2s_output_path or not os.path.exists(self.s2s_output_path):
            return

        layer_name = os.path.splitext(os.path.basename(self.s2s_output_path))[0]
        output_layer = self._load_or_reuse_vector_layer(self.s2s_output_path, layer_name)
        if output_layer is None:
            self.s2s_status_label.setText("S2S output invalid")
            return

        self._switch_to_layer_mode(output_layer)
        self.s2s_controls.set_downloaded()

    def _switch_to_layer_mode(self, output_layer: QgsVectorLayer) -> None:
        """Select downloaded layer and reset manual path input mode."""
        self.shapefile_line_edit.clear()
        self.shapefile_line_edit.setVisible(False)
        self.layer_combo.setVisible(True)
        self.layer_combo.setLayer(output_layer)

    @classmethod
    def _get_or_create_s3_layers_group(cls) -> QgsLayerTreeGroup:
        """Return the 'S3 Layers' group at the bottom of the layer tree, creating it if needed."""
        root = QgsProject.instance().layerTreeRoot()
        group = root.findGroup(cls.S3_LAYERS_GROUP_NAME)
        if group is None:
            group = root.addGroup(cls.S3_LAYERS_GROUP_NAME)
        return group

    @classmethod
    def _load_or_reuse_vector_layer(cls, layer_path: str, layer_name: str) -> Optional[QgsVectorLayer]:
        """Load a vector layer once, reusing an existing project layer when possible."""
        target_path = os.path.normpath(os.path.abspath(layer_path))
        for existing_layer in QgsProject.instance().mapLayers().values():
            if not isinstance(existing_layer, QgsVectorLayer):
                continue
            source = existing_layer.source() or ""
            source_path = os.path.normpath(os.path.abspath(source.split("|")[0]))
            if source_path != target_path:
                continue
            return existing_layer

        output_layer = QgsVectorLayer(f"{layer_path}|layername={layer_name}", layer_name, "ogr")
        if not output_layer.isValid():
            output_layer = QgsVectorLayer(layer_path, layer_name, "ogr")
        if not output_layer.isValid():
            return None

        QgsProject.instance().addMapLayer(output_layer, False)
        group = cls._get_or_create_s3_layers_group()
        layer_node = group.addLayer(output_layer)
        layer_node.setItemVisibilityChecked(False)
        return output_layer

    def update_attributes(self):
        """Update base layer attributes and S2S metadata attributes."""
        super().update_attributes()
        if not hasattr(self, "s2s_fields_line_edit"):
            return
        fields = self._parse_fields(self.s2s_fields_line_edit.text())
        self.attributes["s2s_fields"] = fields
        self.attributes["s2s_fields_text"] = self.s2s_fields_line_edit.text()
        self.attributes["s2s_spatial_join_method"] = "centroid"
        if self.s2s_output_path:
            self.attributes["s2s_output_path"] = self.s2s_output_path

    @staticmethod
    def _parse_fields(raw_text: str) -> List[str]:
        """Parse comma-separated field names into a de-duplicated list."""
        fields = [token.strip() for token in raw_text.split(",") if token.strip()]
        unique_fields = []
        for field in fields:
            if field not in unique_fields:
                unique_fields.append(field)
        return unique_fields

    @staticmethod
    def _build_aoi_feature(layer: QgsVectorLayer) -> dict:
        """Build a GeoJSON feature from AOI geometry in EPSG:4326."""
        geometries = []
        source_crs = layer.crs()
        target_crs = QgsCoordinateReferenceSystem("EPSG:4326")
        transform = None

        if source_crs.isValid() and source_crs != target_crs:
            transform = QgsCoordinateTransform(source_crs, target_crs, QgsProject.instance())

        for feature in layer.getFeatures():
            geometry = feature.geometry()
            if not geometry or geometry.isEmpty():
                continue
            transformed_geometry = QgsGeometry(geometry)
            if transform is not None:
                transformed_geometry.transform(transform)
            geometries.append(transformed_geometry)

        if not geometries:
            return {}

        union_geometry = QgsGeometry.unaryUnion(geometries)
        if not union_geometry or union_geometry.isEmpty():
            return {}

        return {
            "type": "Feature",
            "geometry": json.loads(union_geometry.asJson()),
            "properties": {},
        }

    @staticmethod
    def _humanize_s2s_error(message: str) -> str:
        """Convert low-level S2S errors into user-friendly text."""
        lowered = str(message).lower()
        if "503" in lowered or "service temporarily unavailable" in lowered or "server error (503)" in lowered:
            return (
                "The Space2Stats service is temporarily unavailable (503). " "Please wait a few minutes and try again."
            )
        if "exterior must be valid" in lowered or "coordinate" in lowered:
            return (
                "The study area geometry sent to S2S is invalid in WGS84 coordinates. "
                "Please recreate or repair the study area and try again."
            )
        if "fields are unavailable" in lowered:
            return "The selected S2S field is unavailable. Please refresh available fields and try again."
        return message
