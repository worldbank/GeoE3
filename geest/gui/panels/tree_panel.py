# -*- coding: utf-8 -*-
"""📦 Tree Panel module.

This module contains functionality for tree panel.
"""

import copy
import json
import os
import shutil
import traceback
from functools import partial
from logging import getLogger
from typing import Optional

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsFeedback,
    QgsLayerTreeGroup,
    QgsProcessingContext,
    QgsProject,
    QgsTask,
    QgsVectorLayer,
)
from qgis.gui import QgsMessageBar
from qgis.PyQt import sip
from qgis.PyQt.QtCore import QModelIndex, QPoint, QSettings, Qt, QTimer, QUrl, pyqtSignal, pyqtSlot
from qgis.PyQt.QtGui import QDesktopServices, QMovie
from qgis.PyQt.QtWidgets import (
    QAction,
    QApplication,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QTreeView,
    QVBoxLayout,
    QWidget,
)
from qgis.PyQt.QtXml import QDomDocument
from qgis.utils import iface

from geest.core import JsonTreeItem, WorkflowQueueManager, sparkline_data
from geest.core.algorithms import (
    OpportunitiesByWeeScorePopulationProcessingTask,
    OpportunitiesByWeeScoreProcessingTask,
    OpportunitiesMaskProcessor,
    PopulationRasterProcessingTask,
    PopulationVectorProcessingTask,
    SubnationalAggregationProcessingTask,
    WEEByPopulationScoreProcessingTask,
)
from geest.core.analysis_outputs import ANALYSIS_OUTPUT_STOPS
from geest.core.constants import DEFAULT_S2S_POPULATION_FIELD, is_unconfigured_analysis_mode
from geest.core.country_pack import all_sources
from geest.core.i18n import tr
from geest.core.integrity_checks import (
    check_grid_completeness,
    check_network_layer,
    check_working_directory,
    load_model_json_with_repair,
    save_model_json_atomically,
)
from geest.core.reports import AnalysisReport, StudyAreaReport
from geest.core.settings import set_setting, setting
from geest.core.tasks import AnalysisReportTask, CountryPackTask
from geest.core.utilities import add_grid_layer_to_map, add_to_map, validate_network_layer
from geest.core.women_considerations import resolve_women_enabling_for_factor
from geest.gui.dialogs import (
    AnalysisAggregationDialog,
    DimensionAggregationDialog,
    FactorAggregationDialog,
)
from geest.gui.views import JsonTreeModel, JsonTreeView
from geest.gui.widgets import ItemInfoPanel, SolidMenu
from geest.utilities import log_message, open_with_system_handler, resources_path, theme_stylesheet

#: GeoE3's published documentation site (mkdocs, GitHub Pages).
HELP_URL = "https://worldbank.github.io/GeoE3/"


class TreePanel(QWidget):
    """🎯 Tree Panel.

    Attributes:
        active_model: Active model.
        help_button: Help button.
        items_to_run: Items to run.
        json_data: Json data.
        json_file: Json file.
    """

    switch_to_next_tab = pyqtSignal()  # Signal to notify the parent to switch tabs
    switch_to_setup_tab = pyqtSignal()
    switch_to_previous_tab = pyqtSignal()  # Signal to notify the parent to switch tabs
    switch_to_network_tab = pyqtSignal()  # Signal to open the road network tab
    switch_to_ors_tab = pyqtSignal()  # Signal to open the ORS setup tab

    def __init__(self, parent=None, json_file=None):
        """🏗️ Initialize the instance.

        Args:
            parent: Parent.
            json_file: Json file.
        """
        super().__init__(parent)

        # Initialize the QueueManager
        self.working_directory = None
        # Pass None to enable dynamic reading of concurrent_tasks setting.
        # This allows users to change the setting without restarting QGIS.
        self.queue_manager = WorkflowQueueManager(pool_size=None)
        self.json_file = json_file
        self.tree_view_visible = True
        self.run_only_incomplete = True  # saves time by not running models that have already been run
        self.items_to_run = 0  # Count of items that need to be run
        # keyed by item.guid, not a single shared pair of attributes - with
        # concurrent_tasks > 1 (or just two items' start/stop events racing),
        # a single shared QMovie meant stopping one item's spinner could
        # silently stop a DIFFERENT, still-running item's spinner instead,
        # freezing it on its last rendered frame (worldbank/GeoE3 field
        # report, 2026-10-24).
        self._item_spinners = {}  # guid -> [QMovie, ...] (item's own, plus parent's if an indicator)

        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 8)
        if json_file:
            # Load JSON data
            self.load_json()
        else:
            self.json_data = {"dimensions": []}

        # Inline warning banner (hidden by default)
        self.warning_widget = QWidget()
        self.warning_widget.setObjectName("warningBanner")
        self.warning_widget.setVisible(False)
        warning_layout = QHBoxLayout(self.warning_widget)
        warning_layout.setContentsMargins(12, 10, 12, 10)
        warning_layout.setSpacing(12)

        warning_icon = QLabel("⚠️")
        warning_icon.setStyleSheet("font-size: 18px;")
        warning_layout.addWidget(warning_icon)

        self.warning_message_label = QLabel()
        self.warning_message_label.setWordWrap(True)
        self.warning_message_label.setStyleSheet("color: #856404; font-size: 13px;")
        warning_layout.addWidget(self.warning_message_label, 1)

        self.configure_network_button = QPushButton("Configure")
        self.configure_network_button.clicked.connect(self._on_configure_clicked)
        self.configure_network_button.setStyleSheet(
            """
            QPushButton {
                background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 #3E799B, stop:1 #2d5a75);
                color: #ffffff;
                border: 1px solid #2d5a75;
                border-radius: 3px;
                padding: 4px 12px;
            }
            QPushButton:hover {
                background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 #4a8bb0, stop:1 #3E799B);
            }
            QPushButton:pressed {
                background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 #2d5a75, stop:1 #3E799B);
            }
        """
        )
        warning_layout.addWidget(self.configure_network_button)

        close_warning_button = QPushButton("✕")
        close_warning_button.setFixedSize(24, 24)
        close_warning_button.setStyleSheet(
            """
            QPushButton {
                border: none;
                color: #856404;
                background: transparent;
                font-size: 16px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: rgba(0, 0, 0, 0.1);
                border-radius: 3px;
            }
        """
        )
        close_warning_button.clicked.connect(self.hide_validation_warning)
        warning_layout.addWidget(close_warning_button)

        self.warning_widget.setStyleSheet(
            """
            QWidget#warningBanner {
                background-color: #fff3cd;
                border-left: 4px solid #ffc107;
                border-radius: 3px;
            }
        """
        )

        layout.addWidget(self.warning_widget)

        # Create a CustomTreeView widget to handle editing and reverts
        self.treeView = JsonTreeView()
        self.treeView.setDragDropMode(QTreeView.DragDropMode.InternalMove)
        self.treeView.setDefaultDropAction(Qt.DropAction.MoveAction)

        # Create a model for the QTreeView using custom JsonTreeModel
        self.model = JsonTreeModel(self.json_data)
        self.active_model = "default"  # or "promotion"
        self.treeView.setModel(self.model)  # Simple model where we allow single childred

        # Connect signals to track changes in the model and save automatically
        self.model.dataChanged.connect(self.save_json_to_working_directory)
        self.model.rowsInserted.connect(self.save_json_to_working_directory)
        self.model.rowsRemoved.connect(self.save_json_to_working_directory)

        self.treeView.setRootIsDecorated(True)  # Ensures tree branches are visible
        self.treeView.setItemsExpandable(True)
        self.treeView.setUniformRowHeights(True)

        # Hide the third column (index 2)
        # Hide the weights column for now - I think later we will remove it completely
        # see https://github.com/kartoza/GEEST2/issues/370
        self.treeView.header().hideSection(2)

        # Enable custom context menu
        self.treeView.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.treeView.customContextMenuRequested.connect(self.open_context_menu)

        # Expand the whole tree by default
        self.treeView.expandAll()

        # Size the status column to its contents ONCE, then freeze it. Left
        # on ResizeToContents, this column's width tracked whatever was
        # currently showing there - a status string one moment, a running
        # item's spinner widget the next - so it kept shrinking and
        # growing as items started and finished throughout a run, and that
        # alone changed the tree view's sizeHint (independent of, and in
        # addition to, the status_label-in-button_bar issue fixed
        # separately) - the panel kept resizing for the run's entire
        # duration, not just when it started. A floor of 90px keeps the
        # spinner (scaled to one row's height, so well under that) and a
        # short status string both comfortably on-screen even if this
        # measurement runs before any real status text has been loaded.
        self.treeView.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.treeView.header().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.treeView.resizeColumnToContents(1)
        self.treeView.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.treeView.header().resizeSection(1, max(self.treeView.header().sectionSize(1), 90))

        # Expand the first column to use the remaining space and resize with the dialog
        self.treeView.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.treeView.header().setStretchLastSection(False)
        # Now hide the header
        self.treeView.header().hide()
        # Action fow when we double click an item
        self.treeView.setExpandsOnDoubleClick(False)  # Prevent double-click from collapsing the tree view
        self.treeView.doubleClicked.connect(self.on_item_double_clicked)  # Will show properties dialogs

        # Show the item on the map if it is already generated and the
        # user clicks it
        self.treeView.clicked.connect(self.on_item_clicked)

        # Set layout
        layout.addWidget(self.treeView)

        # Explains whatever tree item is currently selected, with a
        # slide-over to the methodology behind an indicator's score -
        # replaces the old map-canvas overlay (removed; a dock panel
        # next to the controls beats a floating label on the map). Also
        # hosts the status text and the two progress bars for an active
        # run, on their own stack page - they used to live in button_bar
        # below (status_label at a fixed 200px alongside two more
        # 200px-fixed progress bars, plus buttons that hide during a
        # run), where the row's required minimum width jumped between
        # "idle" and "running" states as widgets toggled visibility,
        # which is what made the whole panel keep resizing during
        # analysis execution (worldbank/GeoE3 field report, 2026-10-24).
        self.item_info_panel = ItemInfoPanel()
        layout.addWidget(self.item_info_panel)
        self.status_label = self.item_info_panel.status_label
        self.overall_progress_bar = self.item_info_panel.overall_progress_bar
        self.workflow_progress_bar = self.item_info_panel.workflow_progress_bar
        # The item currently shown in item_info_panel - needed so the
        # carousel's outputChanged signal (which only carries the stop's
        # key, not the item) knows which analysis item to load a layer for.
        self._current_item = None
        self.item_info_panel.outputChanged.connect(self._on_analysis_output_changed)
        self.item_info_panel.sparklineRequested.connect(self._on_sparkline_requested)
        self.item_info_panel.openReportRequested.connect(self.generate_analysis_report)

        button_bar = QHBoxLayout()

        # Create the split tool button
        self.prepare_analysis_button = QToolButton()
        self.prepare_analysis_button.setText("▶️ Run all")
        self.prepare_analysis_button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)

        # Connect the main button click to run all
        self.prepare_analysis_button.clicked.connect(self.run_all)

        # Create the menu for additional options
        prepare_analysis_menu = SolidMenu(self.prepare_analysis_button)

        # Add "Run all" action
        run_all_action = QAction("Run all", self)
        run_all_action.triggered.connect(self.run_all)
        prepare_analysis_menu.addAction(run_all_action)

        # Add "Run incomplete" action
        run_incomplete_action = QAction("Run incomplete", self)
        run_incomplete_action.triggered.connect(self.run_incomplete)
        prepare_analysis_menu.addAction(run_incomplete_action)

        # Set the menu on the tool button
        self.prepare_analysis_button.setMenu(prepare_analysis_menu)

        # Add the button to the button bar
        button_bar.addWidget(self.prepare_analysis_button)

        # Its own button, deliberately never gated by
        # _update_run_all_button_state() - downloading is often how an
        # indicator gets configured in the first place, so disabling it
        # alongside Run All would lock the user out of the one action
        # that could resolve why Run All is disabled.
        self.download_all_resources_button = QPushButton("⬇️ Download all")
        self.download_all_resources_button.setToolTip("Download all resources this project's indicators need")
        self.download_all_resources_button.clicked.connect(self.download_all_resources)
        button_bar.addWidget(self.download_all_resources_button)

        self.project_button = QPushButton("Project")
        self.project_button.clicked.connect(self.switch_to_setup_tab)
        button_bar.addWidget(self.project_button)

        self.help_button = QPushButton("?")
        self.help_button.setToolTip("Help")
        self.help_button.setAccessibleName("Help")
        self.help_button.setFixedWidth(28)
        self.help_button.clicked.connect(self.open_help)
        button_bar.addWidget(self.help_button)
        # The two progress bars live inside item_info_panel now (see
        # above) - aliased onto self so the ~30 existing
        # setValue()/setFormat()/setVisible() call sites throughout this
        # file keep working unchanged.

        self.treeView.setEditTriggers(QTreeView.EditTrigger.NoEditTriggers)

        layout.addLayout(button_bar)
        self.setLayout(layout)

        # Connect the working directory changed signal to the slot
        # Workflows need to be run in batches: first indicators, then factors, then dimensions
        # to prevent race conditions
        self.workflow_queue = []
        self.workflow_scope_item = None
        # Set by run_all so a successful complete run ends with the analysis
        # report being generated and opened for the user.
        self._open_report_when_done = False
        self.queue_manager.processing_completed.connect(self.run_next_workflow_queue)
        self.queue_manager.processing_error.connect(self.on_processing_error)

    def on_item_double_clicked(self, index):
        """⚙️ On item double clicked.

        Args:
            index: Index.
        """
        # Action to trigger on double-click
        item = index.internalPointer()

        # Don't allow interaction with disabled items
        if not item.is_enabled():
            return

        if item.role == "indicator":
            self.edit_factor_aggregation(item.parent(), selected_guids=[item.guid])
        elif item.role == "factor":
            self.edit_factor_aggregation(item)
        elif item.role == "dimension":
            self.edit_dimension_aggregation(item)
        elif item.role == "analysis":
            self.edit_analysis_aggregation(item)

    def on_item_clicked(self, index: QModelIndex):
        """
        Slot that runs whenever an item in the tree is clicked.

        Args:
            index: QModelIndex of the clicked item.
        """
        item = index.internalPointer()
        if not item or not item.is_enabled():
            return

        show_layer_on_click = setting(key="show_layer_on_click", default=True)
        if show_layer_on_click:
            analysis_raster_key = "result_file"
            if item.role == "dimension":
                column_name = f"dim_{item.attribute('id').lower().replace(' ', '_').replace('-', '_')}"
            elif item.role == "factor":
                column_name = f"fac_{item.attribute('id').lower().replace(' ', '_').replace('-', '_')}"
            elif item.role == "indicator":
                column_name = item.attribute("id").lower().replace(" ", "_").replace("-", "_")
            elif item.role == "analysis":
                column_name = "geoe3"  # Analysis aggregation uses geoe3 column
            else:
                column_name = None

            if column_name is None or self._get_render_strategy() == "raster":
                if item.role == "analysis":
                    add_to_map(item, key=analysis_raster_key, layer_name="GeoE3 Score", group="GeoE3")
                else:
                    add_to_map(item)
            else:
                add_grid_layer_to_map(item, column_name, self.working_directory)
        self._current_item = item
        self.item_info_panel.show_item(item)
        self.item_info_panel.set_analysis_outputs(
            self._build_analysis_output_stops(item) if item.role == "analysis" else None
        )
        show_pie = setting(key="show_pie_overlay", default=False)
        if show_pie:
            # TODO - calculate the pie data
            QSettings().setValue("geoe3/pie_data", item.data(0))

    def _grid_column_exists(self, column_name: str) -> bool:
        """Whether a column exists in study_area_grid, with no warning logged if not.

        Args:
            column_name: The column to look for.

        Returns:
            True if study_area_grid can be opened and has this column.
        """
        if not self.working_directory:
            return False
        gpkg_path = os.path.join(self.working_directory, "study_area", "study_area.gpkg")
        layer = QgsVectorLayer(f"{gpkg_path}|layername=study_area_grid", "study_area_grid", "ogr")
        if not layer.isValid():
            return False
        return column_name in [field.name() for field in layer.fields()]

    def _ghsl_settlements_available(self) -> bool:
        """Whether the GHSL settlements layer exists in study_area.gpkg.

        Mirrors add_ghsl_settlements_to_map()'s own existence checks,
        without the message-bar feedback that method shows on failure -
        this is only used to decide the carousel's dimmed/not-dimmed state.

        Returns:
            True if the layer can be found.
        """
        if not self.working_directory:
            return False
        gpkg_path = os.path.join(self.working_directory, "study_area", "study_area.gpkg")
        if not os.path.exists(gpkg_path):
            return False
        from osgeo import ogr

        ds = ogr.Open(gpkg_path, 0)
        if ds is None:
            return False
        exists = ds.GetLayerByName("ghsl_settlements") is not None
        ds = None
        return exists

    def _build_analysis_output_stops(self, item) -> list:
        """Attach an "available" flag to each ANALYSIS_OUTPUT_STOPS entry for this item.

        Checks the exact same things the existing menu handlers already
        silently check before giving up (a non-empty model.json raster
        attribute, or the matching study_area_grid column) - whichever
        the current render strategy would actually load.

        Args:
            item: The analysis tree item.

        Returns:
            A list of stop dicts (copies of ANALYSIS_OUTPUT_STOPS entries,
            each with "available" added).
        """
        raster = self._get_render_strategy() == "raster"
        availability = {
            # Always the plain (unmasked) product, never auto-switched to
            # the masked variant just because mask_mode is active -
            # "Masked Scores" is its own explicit stop/toggle now, so the
            # plain "GeoE3 Score"/"GeoE3 by Population" stops silently
            # also going masked made that separate concept take over this
            # one too, surprising users expecting the non-masked product
            # (confirmed live).
            "score": bool(item.attribute("result_file", "")) if raster else self._grid_column_exists("geoe3"),
            "by_population": (
                bool(item.attribute("geoe3_by_population", ""))
                if raster
                else self._grid_column_exists("geoe3_by_population")
            ),
            "aggregate": any(
                item.attribute(field, "")
                for field in (
                    "geoe3_score_subnational_aggregation",
                    "geoe3_by_population_subnational_aggregation",
                    "geoe3_score_ghsl_masked_subnational_aggregation",
                    "geoe3_score_by_population_ghsl_masked_subnational_aggregation",
                )
            ),
            "masked": (
                bool(item.attribute("geoe3_score_ghsl_masked_result_file", ""))
                or bool(item.attribute("geoe3_score_by_population_ghsl_masked_result_file", ""))
                if raster
                else (
                    self._grid_column_exists("geoe3_masked") or self._grid_column_exists("geoe3_by_population_masked")
                )
            ),
            "opportunities_mask": (
                bool(item.attribute("opportunities_mask_result_file", ""))
                if raster
                else self._grid_column_exists("opportunities_mask")
            ),
            "ghsl_settlements": self._ghsl_settlements_available(),
        }
        return [{**stop, "available": availability.get(stop["key"], False)} for stop in ANALYSIS_OUTPUT_STOPS]

    def _find_layer_tree_node(self, item=None, group: str = "GeoE3", match_uri: str = None, match_name: str = None):
        """Find an already-added layer's tree node under a group, by source URI or display name.

        Mirrors add_to_map()/add_grid_layer_to_map()'s own group-nesting
        resolution (item.getDisplayPaths(), truncating the item's own
        leaf) and dedup keys (source URI for add_to_map(), display name
        for add_grid_layer_to_map()) - this just stops short of actually
        adding/reloading anything, so a caller can decide to merely
        reveal what's already there instead.

        Args:
            item: The tree item whose subgroup under `group` to search,
                or None to search `group` itself directly (no per-item
                subgroup nesting - e.g. add_ghsl_settlements_to_map()'s
                flat "GeoE3 Study Area" group).
            group: The top-level layer-tree group name.
            match_uri: The layer source URI to look for, or None.
            match_name: The layer's display name to look for, or None.

        Returns:
            The matching QgsLayerTreeLayer node, or None if no group or
            no match exists yet.
        """
        root = QgsProject.instance().layerTreeRoot()
        parent_group = root.findGroup(group)
        if parent_group is None:
            return None
        for path in item.getDisplayPaths()[:-1] if item is not None else []:
            parent_group = parent_group.findGroup(path)
            if parent_group is None:
                return None
        for child in parent_group.children():
            if isinstance(child, QgsLayerTreeGroup):
                continue
            layer = child.layer()
            if layer is None:
                continue
            if (match_uri is not None and layer.source() == match_uri) or (
                match_name is not None and layer.name() == match_name
            ):
                return child
        return None

    def _reveal_or_load(
        self, item, loader, group: str = "GeoE3", match_uri: str = None, match_name: str = None
    ) -> None:
        """Show an already-added carousel layer, or load it fresh if it isn't there yet.

        Cycling back to a carousel stop already visited this session
        should just reveal what's already loaded - toggling visibility,
        which the group's own mutual exclusivity (set when the group is
        first created, see add_to_map()) already turns the previous
        stop's layer off for - rather than re-running add_to_map()'s/
        add_grid_layer_to_map()'s full reload/restyle pipeline on every
        single carousel click once a layer has been seen once.

        Args:
            item: The analysis tree item, or None for a flat (non-
                per-item-subgrouped) group - see _find_layer_tree_node().
            loader: Zero-arg callable that adds the layer the normal way
                (an add_to_map()/add_grid_layer_to_map() call, or any
                equivalent custom loader) - only invoked if no existing
                match is found.
            group: The top-level layer-tree group name.
            match_uri: The layer source URI to look for, or None.
            match_name: The layer's display name to look for, or None.
        """
        existing = self._find_layer_tree_node(item, group=group, match_uri=match_uri, match_name=match_name)
        if existing is None:
            loader()
            return
        current_group = existing.parent()
        while current_group is not None:
            current_group.setExpanded(True)
            current_group.setItemVisibilityChecked(True)
            current_group = current_group.parent()
        existing.setItemVisibilityChecked(True)

    def _load_analysis_output(self, item, stop_key: str) -> None:
        """Load the layer(s) for one analysis-output carousel stop.

        One dispatcher shared by the carousel (ItemInfoPanel.outputChanged,
        connected in _build_ui()) and the "Add GeoE3 Score to Map" context-
        menu action - the only one of the six outputs that still has a
        dedicated menu entry (see open_context_menu()).

        Args:
            item: The analysis tree item.
            stop_key: One of ANALYSIS_OUTPUT_STOPS' "key" values.
        """
        raster = self._get_render_strategy() == "raster"
        if stop_key == "score":
            if raster:
                self._reveal_or_load(
                    item,
                    lambda: add_to_map(item, key="result_file", layer_name="GeoE3 Score", group="GeoE3"),
                    match_uri=item.attribute("result_file", ""),
                )
            else:
                self._reveal_or_load(
                    item,
                    lambda: add_grid_layer_to_map(
                        item, "geoe3", self.working_directory, layer_name="GeoE3 Score (Grid)"
                    ),
                    match_name="GeoE3 Score (Grid)",
                )
        elif stop_key == "by_population":
            if raster:
                self._reveal_or_load(
                    item,
                    lambda: add_to_map(
                        item, key="geoe3_by_population", layer_name="GeoE3 by Population", group="GeoE3"
                    ),
                    match_uri=item.attribute("geoe3_by_population", ""),
                )
            else:
                self._reveal_or_load(
                    item,
                    lambda: add_grid_layer_to_map(
                        item,
                        column_name="geoe3_by_population",
                        working_directory=self.working_directory,
                        layer_name="GeoE3 by Population (Grid)",
                        group="GeoE3",
                    ),
                    match_name="GeoE3 by Population (Grid)",
                )
        elif stop_key == "aggregate":
            self.add_aggregates_to_map(item)
        elif stop_key == "masked":
            if raster:
                self._reveal_or_load(
                    item,
                    lambda: add_to_map(
                        item,
                        key="geoe3_score_ghsl_masked_result_file",
                        layer_name="Masked GeoE3 Score",
                        group="GeoE3",
                    ),
                    match_uri=item.attribute("geoe3_score_ghsl_masked_result_file", ""),
                )
                self._reveal_or_load(
                    item,
                    lambda: add_to_map(
                        item,
                        key="geoe3_score_by_population_ghsl_masked_result_file",
                        layer_name="Masked GeoE3 by Population Score",
                        group="GeoE3",
                    ),
                    match_uri=item.attribute("geoe3_score_by_population_ghsl_masked_result_file", ""),
                )
            else:
                self.add_masked_scores_to_map(item)
        elif stop_key == "opportunities_mask":
            if raster:
                self._reveal_or_load(
                    item,
                    lambda: add_to_map(
                        item,
                        key="opportunities_mask_result_file",
                        layer_name="Job Opportunities Mask",
                        group="GeoE3",
                    ),
                    match_uri=item.attribute("opportunities_mask_result_file", ""),
                )
            else:
                self.add_opportunities_mask_to_map(item)
        elif stop_key == "ghsl_settlements":
            self.add_ghsl_settlements_to_map()

    def _on_analysis_output_changed(self, stop_key: str) -> None:
        """⚙️ Slot for ItemInfoPanel.outputChanged - load the carousel's current stop.

        Args:
            stop_key: One of ANALYSIS_OUTPUT_STOPS' "key" values.
        """
        if self._current_item is not None:
            self._load_analysis_output(self._current_item, stop_key)

    def _sparkline_source_for_output(self, item, stop_key: str):
        """⚙️ Resolve the study_area_grid column (or aggregation field) backing one analysis-output carousel stop's Sparkline.

        Mirrors _load_analysis_output()'s own mask_mode-aware column
        choice for "score"/"by_population" - a masked stop's Sparkline
        should reflect the exact same product the map canvas is showing.
        "masked" always reads the plain GHSL-masked score (not the by-
        population-masked variant too - same simplification already
        applied to "Aggregate", picking one representative dataset
        rather than every one of several a stop happens to load).

        Args:
            item: The analysis tree item.
            stop_key: One of ANALYSIS_OUTPUT_STOPS' "key" values.

        Returns:
            (values, palette) - values is a numpy array (empty if the
            product isn't configured/computed yet), palette is "likert"
            or "by_population". (None, None) if this stop has no
            Sparkline at all (ANALYSIS_OUTPUT_STOPS already says so via
            "sparkline": False - defensive, since the panel shouldn't
            request one for those stops in the first place).
        """
        gpkg_path = os.path.join(self.working_directory, "study_area", "study_area.gpkg")
        if stop_key == "score":
            mask_mode = item.attribute("mask_mode", "None")
            use_masked = mask_mode not in ("", "None", "none") and bool(
                item.attribute("geoe3_score_ghsl_masked_result_file", "")
            )
            column = "geoe3_masked" if use_masked else "geoe3"
            return sparkline_data.read_grid_column_values(gpkg_path, column), "likert"
        if stop_key == "by_population":
            mask_mode = item.attribute("mask_mode", "None")
            use_masked = mask_mode not in ("", "None", "none") and bool(
                item.attribute("geoe3_score_by_population_ghsl_masked_result_file", "")
            )
            column = "geoe3_by_population_masked" if use_masked else "geoe3_by_population"
            return sparkline_data.read_grid_column_values(gpkg_path, column), "by_population"
        if stop_key == "masked":
            return sparkline_data.read_grid_column_values(gpkg_path, "geoe3_masked"), "likert"
        if stop_key == "aggregate":
            layer_uri = item.attribute("geoe3_score_subnational_aggregation", "")
            if not layer_uri:
                return [], "likert"
            layer = QgsVectorLayer(layer_uri, "sparkline_aggregate", "ogr")
            if not layer.isValid():
                return [], "likert"
            return sparkline_data.read_vector_field_values(layer, "_majority"), "likert"
        return None, None

    def _on_sparkline_requested(self, stop_key: str) -> None:
        """⚙️ Slot for ItemInfoPanel.sparklineRequested - resolve and push the current context's score-distribution data.

        Args:
            stop_key: One of ANALYSIS_OUTPUT_STOPS' "key" values for an
                "analysis" item, or "" for every other role.
        """
        item = self._current_item
        if item is None or not self.working_directory:
            self.item_info_panel.set_sparkline_unavailable("No project loaded.")
            return

        if stop_key:
            values, palette = self._sparkline_source_for_output(item, stop_key)
            if values is None:
                self.item_info_panel.set_sparkline_unavailable("Not available for this product.")
                return
        else:
            gpkg_path = os.path.join(self.working_directory, "study_area", "study_area.gpkg")
            values = sparkline_data.read_grid_column_values(gpkg_path, item.gridColumnName())
            palette = "likert"

        # "aggregate" is one row per subnational zone, not one per grid
        # cell (see _sparkline_source_for_output()) - a project with a
        # single aggregation boundary feature genuinely has "1 zone
        # scored", but captioning it "1 grid cells scored" reads as a
        # drastic undercount against the ~32k grid cells every other
        # stop reports, when it's actually just a different unit
        # entirely (worldbank/GeoE3 field report, 2026-12-02).
        unit = "zone" if stop_key == "aggregate" else "grid cell"
        if len(values) == 0:
            self.item_info_panel.set_sparkline_unavailable(f"No scored {unit}s yet.")
            return
        counts, colors = sparkline_data.histogram_and_colors(values, palette)
        self.item_info_panel.set_sparkline_data(
            counts, colors, f"{len(values):,} {unit}{'s' if len(values) != 1 else ''} scored"
        )

    def on_previous_button_clicked(self):
        """⚙️ On previous button clicked."""
        self.item_info_panel.clear()
        QSettings().setValue("geoe3/pie_data", "")
        self.switch_to_previous_tab.emit()

    def on_next_button_clicked(self):
        """⚙️ On next button clicked."""
        self.item_info_panel.clear()
        QSettings().setValue("geoe3/pie_data", "")
        self.switch_to_next_tab.emit()

    def open_help(self):
        """⚙️ Open the published GeoE3 documentation in the default browser."""
        QDesktopServices.openUrl(QUrl(HELP_URL))

    def clear_item(self):
        """Clear the outputs for a single item (non-recursive).

        Besides resetting the item's own status/result attributes, this
        also removes its on-disk outputs (masked rasters etc.), blanks its
        own study_area_grid column, and removes its own map layer(s) from
        the legend/registry. Children are left completely untouched -
        their own results, grid columns, rasters, and layers/groups stay
        exactly as they were - matching "clear this item, then re-run it
        trusting its already-complete children".

        A factor with exactly one child indicator is hidden from the tree
        view entirely - JsonTreeModel.data() promotes that indicator's row
        to display in the factor's place (labeled with the factor's name),
        so the one row the user sees and clicks really represents TWO tree
        items sharing a single visible row. Clearing "that row" must clear
        both, or the factor's own column/rasters/layer silently survive
        untouched while the user believes the whole thing was cleared.
        """
        index = self.treeView.currentIndex()
        item = index.internalPointer()

        self._clear_single_item_outputs(item)

        # Normally the cascade starts at item's own parent, since only
        # item itself was fully cleared. In the fused-row case the factor
        # was ALSO just fully cleared above (own outputs deleted, result
        # set to "Not Run") - start the cascade one level higher so that
        # doesn't get overwritten by the lighter invalidation below.
        invalidation_start = item
        if item.role == "indicator":
            parent = item.parentItem
            if parent and parent.role == "factor" and not parent.is_visible():
                self._clear_single_item_outputs(parent)
                invalidation_start = parent

        # Every ancestor's cached aggregate was computed including this
        # item's now-deleted result, so it's stale too - same reasoning as
        # on_workflow_completed(), just triggered by the user clearing an
        # item rather than re-running one.
        invalidation_start.invalidateAncestors()
        self._invalidate_analysis_report_cache()

        self.save_json_to_working_directory()

    # The analysis item's own outputs are spread across several top-level
    # directories (one per product) rather than a single directory
    # matching its place in the tree hierarchy the way every other role
    # gets from item.getPaths() - see _clear_single_item_outputs(). Names
    # confirmed against each processor's own self.output_dir/
    # self.workflow_directory (analysis_aggregation_workflow.py,
    # wee_by_population_score_processor.py,
    # opportunities_by_wee_score_processor.py,
    # opportunities_by_wee_score_population_processor.py,
    # opportunities_mask_processor.py, subnational_aggregation_processor.py).
    ANALYSIS_OUTPUT_DIRECTORIES = (
        "geoe3_score",
        "geoe3_by_population_score",
        "geoe3_score_ghsl_masked",
        "geoe3_score_by_population_ghsl_masked",
        "opportunity_masks",
        "subnational_aggregation",
    )
    # Mirrors ANALYSIS_OUTPUT_DIRECTORIES - the study_area_grid columns the
    # analysis item's own products write to (indicator/factor/dimension
    # columns belong to those items, not the analysis item, and are left
    # untouched here).
    ANALYSIS_GRID_COLUMNS = (
        "geoe3",
        "geoe3_by_population",
        "geoe3_masked",
        "geoe3_by_population_masked",
        "opportunities_mask",
    )

    def _clear_single_item_outputs(self, item):
        """Clear one item's own outputs/attributes - see clear_item()."""
        from geest.core.grid_column_utils import clear_grid_column, clear_grid_columns
        from geest.core.utilities import remove_from_map

        # Remove only the files directly inside this item's own workflow
        # director{y,ies} - never recurse into subdirectories, which
        # belong to this item's children (e.g. a factor's indicators).
        #
        # item.getPaths() only knows how to build a path for
        # indicator/factor/dimension hierarchies - it returns [] for the
        # analysis item itself, which previously resolved the directory
        # to clear down to self.working_directory (the whole project
        # folder) rather than anywhere any of its outputs actually live,
        # so "Clear Item" on the Analysis node silently deleted nothing.
        # A later "Run Item Workflow" then found the stale per-area
        # rasters from the earlier run still on disk and skipped
        # reprocessing those areas as "already done", while areas without
        # a leftover file got freshly (and correctly) regenerated -
        # leaving an inconsistent mix of stale and fresh areas with no
        # error ever raised (worldbank/GeoE3 field report, 2026-10-24).
        if self.working_directory:
            if item.role == "analysis":
                item_directories = [
                    os.path.join(self.working_directory, name) for name in TreePanel.ANALYSIS_OUTPUT_DIRECTORIES
                ]
            else:
                item_directories = [os.path.join(self.working_directory, *item.getPaths())]

            for item_directory in item_directories:
                if not os.path.isdir(item_directory):
                    continue
                for filename in os.listdir(item_directory):
                    file_path = os.path.join(item_directory, filename)
                    if os.path.isfile(file_path) or os.path.islink(file_path):
                        try:
                            os.unlink(file_path)
                        except OSError as error:
                            log_message(
                                f"Failed to delete {file_path}: {error}",
                                tag="GeoE3",
                                level=Qgis.Warning,
                            )

        # Blank this item's own study_area_grid column(s) (not its
        # children's). item.gridColumnName() falls through to
        # item.attribute("id", "") for any role without its own prefix
        # convention (dim_/fac_) - the analysis item has no "id"
        # attribute at all, so that call always resolved to "", the same
        # root cause as the directory bug above, and reached clear_grid_column()
        # with a blank column name.
        if self.working_directory:
            gpkg_path = os.path.join(self.working_directory, "study_area", "study_area.gpkg")
            if os.path.exists(gpkg_path):
                if item.role == "analysis":
                    # One combined open/transaction/WAL-checkpoint for all
                    # 5 columns instead of 5 separate ones - see
                    # clear_grid_columns()'s own docstring for why that
                    # mattered enough to be worth a dedicated function.
                    clear_grid_columns(gpkg_path, list(TreePanel.ANALYSIS_GRID_COLUMNS))
                else:
                    clear_grid_column(gpkg_path, item.gridColumnName())

        # Remove this item's own layer(s) from the legend/registry, keeping
        # the group that holds its children's layers (if any) intact.
        remove_from_map(item)

        item.clear(recursive=False)

    def clear_workflows(self):
        """
        Recursively mark workflows as not done, delete their working directories and their file_paths.

        It will reset the self.run_only_incomplete flag to only clear incomplete workflows if requested.

        :param parent_item: The parent item to process. If none, start from the root.
        """
        msg_box = QMessageBox(self)
        msg_box.setIcon(QMessageBox.Icon.Warning)
        msg_box.setStyleSheet(theme_stylesheet())
        msg_box.setWindowTitle("Clear Workflows")
        msg_box.setText(
            f"This action will DELETE all files and folders in the working directory ({self.working_directory}). Do you want to continue?"
        )
        msg_box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        open_folder_button = msg_box.addButton("Open Folder", QMessageBox.ButtonRole.ActionRole)
        msg_box.setDefaultButton(QMessageBox.StandardButton.No)

        reply = msg_box.exec()

        if msg_box.clickedButton() == open_folder_button:
            if self.working_directory:
                open_with_system_handler(self.working_directory)
                return

        if reply == QMessageBox.StandardButton.No or reply == QMessageBox.DialogCode.Rejected:
            return
        self.run_only_incomplete = False
        # Remove every file in self.working_directory except
        # mode.json and the study_area folder
        exceptions = [
            "model.json",
            "study_area",
            "study_area_report.pdf",
            "road_network.gpkg",
            "settlements.gpkg",
        ]
        # A country-pack-imported project keeps its configured indicator/
        # project-level inputs here (see import_country_pack()'s inputs_dir/
        # inputs_gpkg) - the same durability class as road_network.gpkg/
        # settlements.gpkg above, just inside this one folder alongside
        # "results" (already-computed outputs, which clearing workflows is
        # supposed to wipe). Wiping the whole folder orphaned every one of
        # those indicators' model.json fields, which still point inside it -
        # confirmed live re-running an imported St Lucia project.
        country_pack_imports_exceptions = ["inputs", "inputs.gpkg"]
        if self.working_directory is None:
            log_message(
                "No working directory set, cannot clear workflows.",
                tag="GeoE3",
                level=Qgis.Warning,
            )
            return
        for filename in os.listdir(self.working_directory):
            file_path = os.path.join(self.working_directory, filename)
            if filename == "country_pack_imports":
                for sub_filename in os.listdir(file_path):
                    if sub_filename in country_pack_imports_exceptions:
                        continue
                    sub_path = os.path.join(file_path, sub_filename)
                    try:
                        if os.path.isfile(sub_path) or os.path.islink(sub_path):
                            os.unlink(sub_path)
                        elif os.path.isdir(sub_path):
                            shutil.rmtree(sub_path)
                    except Exception as e:
                        log_message(
                            f"Failed to delete {sub_path}. Reason: {e}",
                            level=Qgis.Critical,
                        )
                continue
            if filename not in exceptions:
                try:
                    if os.path.isfile(file_path) or os.path.islink(file_path):
                        os.unlink(file_path)
                    elif os.path.isdir(file_path):
                        shutil.rmtree(file_path)
                except Exception as e:
                    log_message(
                        f"Failed to delete {file_path}. Reason: {e}",
                        level=Qgis.Critical,
                    )
        root = QgsProject.instance().layerTreeRoot()
        for child in root.children():
            if child.name() == "GeoE3":
                root.removeChildNode(child)
        # Mark all items in the data model as not run
        item = self.model.rootItem
        item.clear(recursive=True)  # sets status to not run and blanks file path

        self.save_json_to_working_directory()

    @pyqtSlot(str)
    def working_directory_changed(self, new_directory):
        """Change the working directory and load the model.json if available.

        Args:
            new_directory: Path to the new working directory.
        """
        log_message(
            f"Working directory changed to {new_directory}",
            tag="GeoE3",
            level=Qgis.Info,
        )
        self.working_directory = new_directory
        # Verify (and self-heal if needed) the study area GeoPackage before
        # the user starts working with this project.
        self.check_study_area_gpkg_health(reason="project open")
        # Offer to sweep orphaned layers (registry entries hidden from the
        # legend, typically left behind by interrupted runs).
        # ⚠️ Deferred: this handler runs inside the project-load signal —
        # showing a modal dialog here re-enters the event loop mid-load, and
        # removing layers at that point deletes layers the loader has
        # registered but not yet attached to the legend (segfault, and every
        # loading layer misdetects as an orphan). Wait until the load has
        # fully settled.
        QTimer.singleShot(3000, self.prompt_remove_orphaned_layers)
        model_path = os.path.join(new_directory, "model.json")

        project_path = QgsProject.instance().fileName()
        if project_path:
            checksum = hash(project_path)
        else:
            checksum = None

        if os.path.exists(model_path):
            try:
                self.json_file = model_path
                self.load_json()  # sets the class member json_data
                self.model.loadJsonData(self.json_data)
                self.apply_women_considerations_logic()  # Hide factors based on women considerations
                # Hide factors that have only a single indicator (indicator shown in their place)
                self.model.toggle_single_child_factors_visibility(hide_single_child=True)
                self.treeView.expandAll()
                log_message(f"Loaded model.json from {model_path}")
                self._restore_completed_layers_to_map()

                # If this is a first time use of the analysis project lets set some things up
                analysis_item = self.model.get_analysis_item()
                analysis_data = analysis_item.attributes()
                log_message(analysis_item.attributesAsMarkdown())
                if analysis_data.get("working_folder", "Not Set"):
                    analysis_data["working_folder"] = self.working_directory
                else:
                    if not os.path.exists(analysis_data["working_folder"]):
                        analysis_data["working_folder"] = self.working_directory
                # Use the last dir in the working directory path as the analysis name
                if analysis_data.get("analysis_name", "Not Set"):
                    analysis_name = os.path.basename(self.working_directory)
                    analysis_data["analysis_name"] = f"Women's Economic Empowerment - {analysis_name}"
                # analysis_item.setData(0, analysis_data.get("analysis_name", "Analysis"))
                analysis_item.setData(0, "GeoE3 Score")
                settings = QSettings()
                # This is the top level folder for work files
                settings.setValue("last_working_directory", self.working_directory)
                # Use QGIS internal settings for the association between model path and QGIS project
                set_setting(str(checksum), self.working_directory, store_in_project=True)

            except Exception as e:
                log_message(
                    f"Error loading model.json: {str(e)}",
                    tag="GeoE3",
                    level=Qgis.Critical,
                )
        else:
            log_message(
                f"No model.json found in {new_directory}, using default.",
                tag="GeoE3",
                level=Qgis.Warning,
            )
            # copy the default model.json to the working directory
            master_model_path = resources_path("resources", "model.json")
            if os.path.exists(master_model_path):
                try:
                    shutil.copy(master_model_path, model_path)
                    log_message(f"Copied master model.json to {model_path}")
                except Exception as e:
                    log_message(
                        f"Error copying master model.json: {str(e)}",
                        tag="GeoE3",
                        level=Qgis.Critical,
                    )
            self.load_json()
            self.model.loadJsonData(self.json_data)
            self.apply_women_considerations_logic()  # Hide factors based on women considerations
            # Hide factors that have only a single indicator (indicator shown in their place)
            self.model.toggle_single_child_factors_visibility(hide_single_child=True)
            self.treeView.expandAll()
        # Collapse any factors that have only a single indicator
        self.treeView.collapse_single_nodes()

        # load_json() may have had to repair model.json from its backup -
        # a one-time, non-blocking notice (no button is disabled for it),
        # shown here so the user sees it without having to click anything.
        load_problems = getattr(self, "_model_load_problems", [])
        if load_problems:
            title = (
                "Your project could not be loaded"
                if any(p.key == "model_json_corrupt" for p in load_problems)
                else "Your project needed repair"
            )
            self.item_info_panel.show_blocked(title, "", [(p.message, p.icon) for p in load_problems])
        self._update_run_all_button_state()

    def check_study_area_gpkg_health(self, reason: str = "") -> None:
        """Run a GeoPackage health check (with in-place self-heal) in the background.

        Checks the study area GeoPackage for corruption (stale WAL journals,
        duplicated schema objects from historic write races, structural btree
        damage) and repairs it in place when possible. Runs as a QgsTask so
        the UI never blocks, even on very large GeoPackages.

        Args:
            reason: Short description of what triggered the check (for logs).
        """
        if not self.working_directory:
            return
        gpkg_path = os.path.join(self.working_directory, "study_area", "study_area.gpkg")
        if not os.path.exists(gpkg_path):
            return

        def _check(task) -> bool:
            from geest.core.gpkg_doctor import heal_geopackage
            from geest.core.grid_column_utils import grid_cell_count

            # Breadcrumb for grid-truncation forensics: every health check
            # records the cell count so logs bracket any loss of grid data.
            log_message(
                f"GeoPackage health check ({reason}): analysis grid has {grid_cell_count(gpkg_path)} cells",
                tag="GeoE3",
                level=Qgis.Info,
            )
            report = heal_geopackage(
                gpkg_path,
                log=lambda message: log_message(message, tag="GeoE3", level=Qgis.Warning),
            )
            if report.was_corrupt:
                log_message(
                    f"GeoPackage health check ({reason}): {report.summary()}",
                    tag="GeoE3",
                    level=Qgis.Warning if report.healthy else Qgis.Critical,
                )
            else:
                log_message(
                    f"GeoPackage health check ({reason}): {os.path.basename(gpkg_path)} is healthy",
                    tag="GeoE3",
                    level=Qgis.Info,
                )
            self._last_gpkg_health_report = report
            return report.healthy

        def _finished(exception, healthy=None) -> None:
            report = getattr(self, "_last_gpkg_health_report", None)
            if exception is not None or report is None:
                return
            if report.was_corrupt and report.healthy:
                try:
                    iface.messageBar().pushMessage(
                        tr("GeoE3"),
                        tr(
                            "The study area GeoPackage was corrupted and has been "
                            "repaired. Please reload the project layers."
                        ),
                        level=Qgis.Warning,
                        duration=15,
                    )
                except Exception:  # nosec B110 — headless/test environments have no iface
                    pass
            elif report.was_corrupt and not report.healthy:
                try:
                    iface.messageBar().pushMessage(
                        tr("GeoE3"),
                        tr(
                            "The study area GeoPackage is corrupted and could not "
                            "be repaired automatically. Re-create the study area "
                            "or restore from a backup."
                        ),
                        level=Qgis.Critical,
                        duration=0,
                    )
                except Exception:  # nosec B110
                    pass

        task = QgsTask.fromFunction(
            f"GeoE3 GeoPackage health check ({reason})",
            _check,
            on_finished=_finished,
        )
        # Keep a reference so the task is not garbage collected mid-run.
        self._gpkg_health_task = task
        QgsApplication.taskManager().addTask(task)

    @pyqtSlot()
    def set_working_directory(self, working_directory):
        """⚙️ Set working directory.

        Args:
            working_directory: Working directory.
        """
        if working_directory:
            self.working_directory = working_directory
            self.item_info_panel.clear()
            QSettings().setValue("geoe3/pie_data", "")
            self.working_directory_changed(working_directory)

    @pyqtSlot(str)
    def set_road_network_layer_path(self, network_layer_path):
        """⚙️ Set road network layer path.

        Validates the layer before storing it. An empty/None path clears the
        previously stored value instead of being silently ignored, so a
        broken reference detected by the Road Network panel (e.g. the file
        was deleted outside GeoE3) doesn't linger forever in model.json.

        Args:
            network_layer_path: Network layer path, or empty/None to clear it.
        """
        if not self.working_directory:
            self.show_validation_error(
                "Road Network Issue",
                "No GeoE3 project is open yet, so this selection cannot be saved. "
                "Open or create a project, then select the road network layer again.",
            )
            log_message(
                "Refusing to set road_network_layer_path - no working directory open yet.",
                level=Qgis.Warning,
            )
            return
        analysis_item = self.model.rootItem.child(0)
        if network_layer_path:
            base_path = network_layer_path.split("|")[0] if "|" in network_layer_path else network_layer_path
            if not os.path.exists(base_path):
                self.show_validation_error(
                    "Road Network Issue",
                    f"Road network layer file not found: {base_path}. "
                    "Please select or download a road network layer again.",
                )
                log_message(
                    f"Refusing to set road_network_layer_path - file not found: {base_path}",
                    level=Qgis.Warning,
                )
                return
            log_message(f"Setting road_network_layer_path in model to {network_layer_path}")
            try:
                analysis_item.setAttribute("road_network_layer_path", network_layer_path)
                self.save_json_to_working_directory()
            except Exception as e:
                log_message(f"Error setting road network path: {str(e)}", level=Qgis.Critical)
        else:
            log_message("Clearing road_network_layer_path in model (no layer selected).")
            try:
                analysis_item.setAttribute("road_network_layer_path", "")
                self.save_json_to_working_directory()
            except Exception as e:
                log_message(f"Error clearing road network path: {str(e)}", level=Qgis.Critical)

    def qgis_project_path(self) -> Optional[str]:
        """Get the associated QGIS project path from the analysis item.

        Returns:
            str: The QGIS project path, or None if not set.
        """
        analysis_item = self.model.get_analysis_item()
        if analysis_item:
            return analysis_item.attribute("qgis_project_path")
        return None

    def set_qgis_project_path(self, qgis_path: str) -> None:
        """Set the associated QGIS project path in the analysis item.

        Args:
            qgis_path: The QGIS project path to store.
        """
        if qgis_path:
            log_message(f"Setting qgis_project_path in model to {qgis_path}")
            analysis_item = self.model.get_analysis_item()
            if analysis_item:
                try:
                    analysis_item.setAttribute("qgis_project_path", qgis_path)
                    self.save_json_to_working_directory()
                except Exception as e:
                    log_message(f"Error setting qgis project path: {str(e)}", level=Qgis.Critical)

    @pyqtSlot()
    def set_ghsl_layer_path(self, ghsl_layer_path: str):
        """⚙️ Set ghsl layer path.

        Args:
            ghsl_layer_path: GHSL layer path.
        """
        if ghsl_layer_path:
            log_message(f"Setting ghsl_layer_path in model to {ghsl_layer_path}")
            analysis_item = self.model.rootItem.child(0)
            try:
                analysis_item.setAttribute("ghsl_layer_path", ghsl_layer_path)
            except Exception as e:
                log_message(f"Error setting ghsl path: {str(e)}", level=Qgis.Critical)
        else:
            log_message("No ghsl layer path provided.")

    @pyqtSlot()
    def save_json_to_working_directory(self):
        """Automatically save the current JSON model to the working directory."""
        if not self.working_directory:
            log_message(
                "No working directory set, cannot save JSON.",
                tag="GeoE3",
                level=Qgis.Warning,
            )
            return
        try:
            json_data = self.model.to_json()
            save_path = os.path.join(self.working_directory, "model.json")
            save_model_json_atomically(save_path, json_data)
            log_message(f"Saved JSON model to {save_path}")
            self._update_run_all_button_state()
        except Exception as e:
            log_message(f"Error saving JSON: {str(e)}", level=Qgis.Critical)

    def load_json(self):
        """Load the JSON data from the file, repairing from its backup if the file is corrupted."""
        self.json_data, self._model_load_problems = load_model_json_with_repair(self.json_file)
        if self.json_data is None:
            raise ValueError(f"Could not load or repair {self.json_file}")
        log_message(f"Loaded JSON data from {self.json_file}")

    def reload_and_apply_women_considerations_logic(self):
        """Reload model.json and apply women considerations logic.

        This method should be called when women considerations settings change
        during runtime (e.g., checkbox toggled in OpenProjectPanel).
        """
        if not hasattr(self, "working_directory") or not self.working_directory:
            log_message(
                "reload_and_apply_women_considerations_logic: working_directory not set",
                tag="GeoE3",
                level=Qgis.Warning,
            )
            return

        model_path = os.path.join(self.working_directory, "model.json")
        if not os.path.exists(model_path):
            log_message(
                f"reload_and_apply_women_considerations_logic: model.json not found at {model_path}",
                tag="GeoE3",
                level=Qgis.Warning,
            )
            return

        self.json_file = model_path
        self.load_json()
        self.apply_women_considerations_logic()

    @staticmethod
    def _factor_is_manually_disabled(factor) -> bool:
        """True if a factor - or its promoted single indicator - was explicitly disabled.

        A single-indicator factor (e.g. FCV) is hidden from the tree in
        favour of its one child indicator (toggle_single_child_factors_
        visibility()), so disabling it from the UI actually disables that
        indicator, not the factor itself. Without this, the factor's own
        analysis_mode stays untouched and apply_women_considerations_logic()
        silently re-enabled it on every reload (worldbank/GeoE3 #540).
        """
        if factor.attribute("analysis_mode", "") == "Do Not Use":
            return True
        if factor.childCount() == 1:
            only_child = factor.child(0)
            if only_child and only_child.attribute("analysis_mode", "") == "Do Not Use":
                return True
        return False

    def apply_women_considerations_logic(self):
        """Apply factor enabled/disabled state based on women considerations setting.

        Uses the women_enabling attribute from model.json for each factor:
        - women_enabling = 1: Women-specific factors (enabled when women considerations ON)
        - women_enabling = 0: Generic factors (always enabled)
        - women_enabling = 2: EPLEX factors (enabled when women considerations OFF - inverse)
        """
        if not hasattr(self, "json_data") or self.json_data is None:
            return

        contextual_data = None
        for dimension in self.json_data.get("dimensions", []):
            if dimension.get("id", "").lower() == "contextual":
                contextual_data = dimension
                break

        if contextual_data is not None:
            women_considerations_enabled = contextual_data.get("women_considerations_enabled")
            eplex_score = contextual_data.get("eplex_score")
        else:
            women_considerations_enabled = None
            eplex_score = None

        if women_considerations_enabled is None:
            women_considerations_enabled = self.json_data.get("women_considerations_enabled", True)
        if eplex_score is None:
            eplex_score = self.json_data.get("eplex_score", 0.0)
        log_message(f"Women considerations enabled: {women_considerations_enabled}, EPLEX score: {eplex_score}")

        # Get all dimensions from the model
        root_item = self.model.get_analysis_item()
        if not root_item:
            return

        # Iterate through dimensions
        for dim_idx in range(root_item.childCount()):
            dimension = root_item.child(dim_idx)
            if not dimension:
                continue

            # Propagate settings to Contextual dimension item attributes
            if dimension.attribute("id", "").lower() == "contextual":
                dimension.setAttribute("women_considerations_enabled", women_considerations_enabled)
                dimension.setAttribute("eplex_score", eplex_score)

            # Iterate through factors in this dimension
            for factor_idx in range(dimension.childCount()):
                factor = dimension.child(factor_idx)
                if not factor:
                    continue

                women_enabling = resolve_women_enabling_for_factor(
                    factor.attribute("id", ""), factor.attribute("women_enabling", 0)
                )
                factor_name = factor.data(0)

                # Determine enabled state based on women_enabling value
                if women_enabling == 1:
                    # Women-specific factors: enabled when women considerations ON, disabled when OFF
                    enabled = women_considerations_enabled
                    log_message(f"Factor '{factor_name}' (women_enabling=1): enabled={enabled}")
                elif women_enabling == 2:
                    # EPLEX factors: enabled when women considerations OFF, disabled when ON (inverse)
                    enabled = not women_considerations_enabled
                    log_message(f"Factor '{factor_name}' (women_enabling=2): enabled={enabled}")
                else:
                    # Generic factors (women_enabling=0): always enabled
                    enabled = True

                # Apply enabled state to factor
                factor.set_enabled(enabled)

                # Also apply to all child indicators
                for indicator_idx in range(factor.childCount()):
                    indicator = factor.child(indicator_idx)
                    if indicator:
                        indicator.set_enabled(enabled)

            # Rebalance eligible factors, preserving factors explicitly
            # excluded by the user so they remain available to re-enable.
            enabled_factors = [
                dimension.child(idx)
                for idx in range(dimension.childCount())
                if dimension.child(idx)
                and dimension.child(idx).is_enabled()
                and not self._factor_is_manually_disabled(dimension.child(idx))
            ]
            if enabled_factors:
                equal_weight = 1.0 / len(enabled_factors)
            else:
                equal_weight = 0.0

            for factor_idx in range(dimension.childCount()):
                factor = dimension.child(factor_idx)
                if not factor:
                    continue
                is_manually_disabled = self._factor_is_manually_disabled(factor)
                new_weight = equal_weight if factor.is_enabled() and not is_manually_disabled else 0.0
                root_item.updateFactorWeighting(factor.guid, new_weight)

        # Force a complete refresh of the tree view
        self.model.beginResetModel()
        self.model.endResetModel()

        # Force viewport repaint
        self.treeView.viewport().update()
        self.treeView.update()

        self._update_run_all_button_state()

    #: getStatus() values that do not block Run All - anything else
    #: (chiefly "Required and not configured" and "Not configured
    #: (optional)") does, since the analysis can't produce a complete
    #: result around an indicator left in either of those states.
    #: "Workflow failed" is allowed through deliberately, so a user can
    #: still retry a failed run without first having to touch anything.
    RUN_ALL_ALLOWED_STATUSES = {
        "Configured, not run",
        "Excluded from analysis",
        "Completed successfully",
        "Workflow failed",
    }

    #: Statuses meaning an indicator was actually configured (so running
    #: it does something): already computed, waiting to compute, or
    #: attempted and failed (re-running makes sense). Deliberately
    #: narrower than RUN_ALL_ALLOWED_STATUSES, which also allows
    #: "Excluded from analysis" through for Run All's bulk gate - here,
    #: a factor whose indicators are all either disabled or unconfigured
    #: has nothing to run at all, even though neither alone blocks Run
    #: All.
    _USABLE_INDICATOR_STATUSES = {
        "Configured, not run",
        "Completed successfully",
        "Workflow failed",
    }

    #: Icon file (under geest/resources/icons/) matching each blocking
    #: status - the exact same icon JsonTreeItem.getStatusIcon() shows
    #: next to that indicator in the tree, so the info panel's hint
    #: matches what the user already sees there rather than introducing
    #: a second, different way of saying "this needs attention".
    _BLOCKER_ICON_BY_STATUS = {
        "Required and not configured": "required-not-configured.svg",
        "Not configured (optional)": "not-configured.svg",
    }

    def _collect_run_all_blockers(self):
        """Every indicator whose status would block Run All.

        Returns:
            list[tuple[str, str]]: (display name, status) for each
            blocking indicator.
        """
        root_item = self.model.get_analysis_item()
        if not root_item:
            return []
        blockers = []
        for dim_idx in range(root_item.childCount()):
            dimension = root_item.child(dim_idx)
            if not dimension:
                continue
            for factor_idx in range(dimension.childCount()):
                factor = dimension.child(factor_idx)
                if not factor:
                    continue
                for indicator_idx in range(factor.childCount()):
                    indicator = factor.child(indicator_idx)
                    if not indicator:
                        continue
                    status = indicator.getStatus()
                    if status not in TreePanel.RUN_ALL_ALLOWED_STATUSES:
                        name = indicator.data(0) or indicator.attribute("id", "Indicator")
                        blockers.append((name, status))
        return blockers

    def _collect_integrity_problems(self, indicator_items):
        """Preconditions that block any run outright - the working directory, the
        study area grid, and (only when something in scope actually needs it)
        the network layer.

        Separate from _collect_run_all_blockers() (per-indicator
        configuredness) since these apply regardless of whether any
        indicator is individually "configured" - a broken grid or an
        unwritable folder blocks everything, not just Run All.

        Args:
            indicator_items: JsonTreeItem indicators in scope for this run
                (used only for the network-layer check - whether any of
                them actually needs it).

        Returns:
            list[Problem]: see geest.core.integrity_checks.
        """
        return (
            check_working_directory(self.working_directory)
            + check_grid_completeness(self.working_directory)
            + check_network_layer(self.road_network_layer_path(), [item.attributes() for item in indicator_items])
        )

    def _update_run_all_button_state(self):
        """Enable Run All only once every indicator is configured, disabled, or complete,
        and nothing more fundamental (working directory, study area grid, network
        layer) is blocking every run outright.

        Surfaces which indicator(s) are blocking via a tooltip on the
        button and the item info panel, each shown with its own actual
        status icon - no separate action button, the fix is always
        "open that indicator and configure or disable it", which the
        tree itself already offers.
        """
        root_item = self.model.get_analysis_item()
        indicator_items = (
            root_item.getDescendantIndicators(include_completed=True, include_disabled=False) if root_item else []
        )
        integrity_problems = self._collect_integrity_problems(indicator_items)
        configuredness_blockers = self._collect_run_all_blockers()
        if integrity_problems or configuredness_blockers:
            names = ", ".join(name for name, _ in configuredness_blockers)
            self.prepare_analysis_button.setEnabled(False)
            self.prepare_analysis_button.setText("🚫 Run all")
            reasons = [p.message for p in integrity_problems]
            if names:
                reasons.append(f"not yet configured: {names}")
            self.prepare_analysis_button.setToolTip("Run All is disabled - " + "; ".join(reasons))
            rows = [(p.message, p.icon) for p in integrity_problems]
            rows += [
                (
                    name,
                    resources_path(
                        "resources", "icons", TreePanel._BLOCKER_ICON_BY_STATUS.get(status, "unspecified.svg")
                    ),
                )
                for name, status in configuredness_blockers
            ]
            self.item_info_panel.show_blocked(
                "Run All is disabled", "Not yet configured:" if configuredness_blockers else "", rows
            )
        else:
            self.prepare_analysis_button.setEnabled(True)
            self.prepare_analysis_button.setText("▶️ Run all")
            self.prepare_analysis_button.setToolTip("")
            if self.item_info_panel.item_heading_label.text() == "Run All is disabled":
                self.item_info_panel.clear()

    def load_json_from_file(self):
        """Prompt the user to load a JSON file and update the tree."""
        json_file, _ = QFileDialog.getOpenFileName(
            self, "Open JSON File", os.getcwd(), "JSON Files (*.json);;All Files (*)"
        )
        if json_file:
            self.json_file = json_file
            self.load_json()
            self.model.loadJsonData(self.json_data)
            self.apply_women_considerations_logic()  # Hide factors based on women considerations
            # Hide factors that have only a single indicator (indicator shown in their place)
            self.model.toggle_single_child_factors_visibility(hide_single_child=True)
            self.treeView.expandAll()

    def export_json_to_file(self):
        """Export the current tree data to a JSON file."""
        json_data = self.model.to_json()
        with open("export.json", "w") as f:
            json.dump(json_data, f, indent=4)
        QMessageBox.information(self, "Export Success", "Tree exported to export.json")

    def add_dimension(self):
        """Add a new dimension to the model."""
        self.model.add_dimension()

    @staticmethod
    def _item_has_a_result(item) -> bool:
        """Whether this item has an actual computed result worth showing on the map.

        Gates whether "Add to map"/"Add to map (Grid)"/"Add GeoE3 Score
        to Map" appear in the context menu at all - they used to stay
        clickable (and silently did nothing useful) for an item that was
        never configured, never run, or whose last run failed
        (worldbank/GeoE3 field report, 2026-11-25).
        """
        return item.getStatus() == "Completed successfully"

    @staticmethod
    def _item_has_clearable_output(item) -> bool:
        """Whether this item has anything "Clear Item" would actually change.

        Gates whether "Clear Item" appears in the context menu at all.
        Matches exactly what JsonTreeItem.clear() resets: result_file,
        error, and result (back to its "Not Run" default) - an item still
        at that default has nothing to clear.
        """
        attributes = item.attributes()
        result = attributes.get("result", "") or ""
        return (
            bool(attributes.get("result_file", ""))
            or bool(attributes.get("error", ""))
            or result
            not in (
                "",
                "Not Run",
            )
        )

    def open_context_menu(self, position: QPoint):
        """Handle right-click context menu.

        Args:
            position: Position where the context menu was requested.
        """

        index = self.treeView.indexAt(position)
        if not index.isValid():
            return

        item = index.internalPointer()

        # Don't show context menu for disabled items
        if not item.is_enabled():
            return
        show_json_attributes_action = QAction("Show Attributes", self)
        show_json_attributes_action.triggered.connect(lambda: self.show_attributes(item))
        # We disable items by setting their weight to 0
        if item.getStatus() == "Excluded from analysis":
            disable_action = QAction("Enable", self)
            disable_action.triggered.connect(lambda: self.enable_item(item))
        else:
            disable_action = QAction("Disable", self)
            disable_action.triggered.connect(lambda: self.disable_item(item))

        add_to_map_action = QAction("Add to map", self)
        add_to_map_action.triggered.connect(lambda: add_to_map(item))
        item_has_a_result = self._item_has_a_result(item)

        run_item_action = QAction("Run Item Workflow", self)

        # If shift is pressed, change the text to "Rerun Item Workflow", and
        # disable the action altogether if this item (or any descendant
        # that would actually run) fails an integrity check - the exact
        # same scope run_item() itself checks before starting, so clicking
        # a greyed-out action is never possible in the first place.
        def update_action_text():
            """🔄 Update action text and enabled state."""
            shift_pressed = bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)
            run_item_action.setText("Rerun Item Workflow" if shift_pressed else "Run Item Workflow")
            enabled, tooltip = self._run_item_action_state(item, shift_pressed)
            run_item_action.setEnabled(enabled)
            run_item_action.setToolTip(tooltip)

        # Update initially
        update_action_text()
        clear_item_action = QAction("Clear Item", self)
        clear_item_action.triggered.connect(self.clear_item)
        item_has_clearable_output = self._item_has_clearable_output(item)
        clear_results_action = QAction("Clear Results", self)
        clear_results_action.triggered.connect(self.clear_workflows)

        # Update when menu shows
        menu = SolidMenu(self)

        menu.aboutToShow.connect(update_action_text)
        # Add event filter to menu to update when shift is pressed while menu is open
        menu.installEventFilter(self)
        run_item_action.triggered.connect(
            lambda: self.run_item(
                item,
                shift_pressed=QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier,
            )
        )
        open_working_directory_action = QAction("Open Working Directory", self)
        open_working_directory_action.triggered.connect(lambda: self.open_working_directory(item))

        if item.role == "analysis":
            menu = SolidMenu(self)
            edit_analysis_action = QAction("🔘 Edit Weights and Settings", self)
            edit_analysis_action.triggered.connect(lambda: self.edit_analysis_aggregation(item))  # Connect to method
            set_network_layers_action = QAction("Set Network Layers")
            set_network_layers_action.triggered.connect(self.switch_to_network_tab)  # Connect to method
            set_ors_action = QAction("Set ORS Options")
            set_ors_action.triggered.connect(self.switch_to_ors_tab)
            remove_unused_layers_action = QAction("Clean Unused Layers from Project")
            remove_unused_layers_action.triggered.connect(self.clean_unused_layers)
            menu.addAction(edit_analysis_action)
            menu.addAction(set_network_layers_action)
            menu.addAction(set_ors_action)
            menu.addAction(show_json_attributes_action)
            if item_has_clearable_output:
                menu.addAction(clear_item_action)
            menu.addAction(clear_results_action)
            menu.addAction(run_item_action)
            menu.addAction(open_working_directory_action)
            menu.addAction(remove_unused_layers_action)

            # Add Animate Results action
            animate_results_action = QAction("Animate results", self)
            animate_results_action.triggered.connect(self.animate_results)
            menu.addAction(animate_results_action)

            # The other five analysis outputs (GeoE3 by Pop, Aggregates,
            # Masked Scores, Job Opportunities Mask, GHSL Settlements) are
            # reachable through the item info panel's carousel now (see
            # _build_analysis_output_stops()/_load_analysis_output()) -
            # this is the one entry kept here, both Raster/Grid variants
            # merged into one toggle-aware action (see the "Display"
            # setting in "Edit Weights and Settings").
            add_geoe3_score = QAction("Add GeoE3 Score to Map")
            add_geoe3_score.triggered.connect(lambda: self._load_analysis_output(item, "score"))
            if item_has_a_result:
                menu.addAction(add_geoe3_score)

            add_study_area_layers_action = QAction("Add Study Area to Map", self)
            add_study_area_layers_action.triggered.connect(self.add_study_area_to_map)
            menu.addAction(add_study_area_layers_action)

            add_analysis_report_action = QAction("Show Analysis Report", self)
            add_analysis_report_action.triggered.connect(self.generate_analysis_report)
            menu.addAction(add_analysis_report_action)

            build_country_pack_action = QAction("Bundle Input Data to GeoPackage", self)
            build_country_pack_action.triggered.connect(self.build_country_pack)
            menu.addAction(build_country_pack_action)

            add_study_area_report_action = QAction("Show Study Area Report", self)
            add_study_area_report_action.triggered.connect(self.generate_study_area_report)
            menu.addAction(add_study_area_report_action)

            open_log_file_action = QAction("Open Log File", self)
            open_log_file_action.triggered.connect(self.open_log_file)
            menu.addAction(open_log_file_action)
            open_log_file_action.triggered.connect(self.open_log_file)
            menu.addAction(open_log_file_action)
            menu.addAction(open_working_directory_action)

        # Check the role of the item directly from the stored role
        if item.role == "dimension":
            # Context menu for dimensions
            edit_aggregation_action = QAction("🔘 Edit Weights", self)
            edit_aggregation_action.triggered.connect(
                lambda: self.edit_dimension_aggregation(item)
            )  # Connect to method
            add_factor_action = QAction("Add Factor", self)
            remove_dimension_action = QAction("Remove Dimension", self)

            # Add grid layer action
            add_grid_to_map_action = QAction("Add to map (Grid)", self)
            column_name = f"dim_{item.attribute('id').lower().replace(' ', '_').replace('-', '_')}"
            add_grid_to_map_action.triggered.connect(
                lambda _, col=column_name, i=item: add_grid_layer_to_map(i, col, self.working_directory)
            )

            # Connect actions
            add_factor_action.triggered.connect(lambda: self.model.add_factor(item))
            remove_dimension_action.triggered.connect(lambda: self.model.remove_item(item))
            # Add actions to menu
            menu = SolidMenu(self)
            menu.addAction(edit_aggregation_action)
            menu.addAction(show_json_attributes_action)
            if item_has_clearable_output:
                menu.addAction(clear_item_action)
            if item_has_a_result:
                menu.addAction(add_to_map_action)
                menu.addAction(add_grid_to_map_action)
            menu.addAction(run_item_action)
            menu.addAction(open_working_directory_action)
            menu.addAction(disable_action)

        elif item.role == "factor":
            # Context menu for factors
            edit_aggregation_action = QAction("🔘 Edit Weights", self)  # New action for contextediting aggregation
            add_indicator_action = QAction("Add Indicator", self)
            remove_factor_action = QAction("Remove Factor", self)

            # Add grid layer action
            add_grid_to_map_action = QAction("Add to map (Grid)", self)
            column_name = f"fac_{item.attribute('id').lower().replace(' ', '_').replace('-', '_')}"
            add_grid_to_map_action.triggered.connect(
                lambda _, col=column_name, i=item: add_grid_layer_to_map(i, col, self.working_directory)
            )

            # Connect actions
            edit_aggregation_action.triggered.connect(lambda: self.edit_factor_aggregation(item))  # Connect to method
            add_indicator_action.triggered.connect(lambda: self.model.add_indicator(item))
            remove_factor_action.triggered.connect(lambda: self.model.remove_item(item))

            # Add actions to menu
            menu = SolidMenu(self)
            menu.addAction(edit_aggregation_action)
            menu.addAction(show_json_attributes_action)
            if item_has_clearable_output:
                menu.addAction(clear_item_action)
            if item_has_a_result:
                menu.addAction(add_to_map_action)
                menu.addAction(add_grid_to_map_action)
            menu.addAction(run_item_action)
            menu.addAction(open_working_directory_action)
            menu.addAction(disable_action)

        elif item.role == "indicator":
            # Context menu for layers
            # Editing an indicator will open the attributes dialog
            # of its parent factor...
            show_properties_action = QAction("🔘 Edit Weights", self)

            # Add grid layer action (indicators use raw ID without prefix)
            add_grid_to_map_action = QAction("Add to map (Grid)", self)
            column_name = item.attribute("id").lower().replace(" ", "_").replace("-", "_")
            add_grid_to_map_action.triggered.connect(
                lambda _, col=column_name, i=item: add_grid_layer_to_map(i, col, self.working_directory)
            )

            # Connect actions
            show_properties_action.triggered.connect(
                lambda: self.edit_factor_aggregation(item.parent(), selected_guids=[item.guid])
            )
            # Add actions to menu
            menu = SolidMenu(self)
            menu.addAction(show_properties_action)
            menu.addAction(show_json_attributes_action)
            if item_has_clearable_output:
                menu.addAction(clear_item_action)
            if item_has_a_result:
                menu.addAction(add_to_map_action)
                menu.addAction(add_grid_to_map_action)
            menu.addAction(run_item_action)
            menu.addAction(open_working_directory_action)
            menu.addAction(disable_action)

        # Show the menu at the cursor's position
        menu.exec(self.treeView.viewport().mapToGlobal(position))

    def _invalidate_analysis_report_cache(self) -> None:
        """Delete any already-generated analysis report so it rebuilds fresh next time.

        The PDF/QPT are a cached rendering of the analysis's current
        result - once any item's result changes (a rerun, a cleared
        item, an edited weighting), that cached pair no longer reflects
        the model and must not be handed back to the user as-is by
        generate_analysis_report()'s own cache check.
        """
        if not self.working_directory:
            return
        for filename in ("analysis_report.pdf", "analysis_report.qpt"):
            path = os.path.join(self.working_directory, filename)
            if os.path.exists(path):
                os.remove(path)

    def generate_analysis_report(self):
        """Show the analysis report, generating it first if nothing cached exists yet."""
        if not self.working_directory:
            log_message(
                "No working directory set, cannot generate analysis report.",
                tag="GeoE3",
                level=Qgis.Warning,
            )
            return

        pdf_path = os.path.join(self.working_directory, "analysis_report.pdf")
        if os.path.exists(pdf_path):
            open_with_system_handler(pdf_path)
            return

        # Show progress bar in indeterminate mode
        self.item_info_panel.show_progress("Generating analysis report...")
        self.overall_progress_bar.setVisible(True)
        self.overall_progress_bar.setMinimum(0)
        self.overall_progress_bar.setMaximum(0)  # Indeterminate/bouncing
        self.overall_progress_bar.setFormat("Generating analysis report...")

        # Start report generation in background
        model_path = os.path.join(self.working_directory, "model.json")
        self.analysis_report_task = AnalysisReportTask(self.working_directory, model_path)
        self.analysis_report_task.taskCompleted.connect(self.on_analysis_report_completed)
        self.analysis_report_task.taskTerminated.connect(self.on_analysis_report_failed)

        QgsApplication.taskManager().addTask(self.analysis_report_task)

    def on_analysis_report_completed(self):
        """Slot called when the task completes.

        AnalysisReportTask.run() is a deliberate no-op (the actual
        report generation moved to finished(), the only point in the
        task's lifecycle guaranteed to run on the main thread - see
        its docstring for why) - taskCompleted fires regardless of
        whether that real work succeeded, so check the task's own
        exception attribute to tell which.
        """
        if getattr(self.analysis_report_task, "exception", None) is not None:
            self.on_analysis_report_failed()
            return

        log_message("Analysis report generated successfully.", tag="GeoE3", level=Qgis.Info)

        self.overall_progress_bar.setMinimum(0)
        self.overall_progress_bar.setMaximum(100)
        self.overall_progress_bar.setValue(100)
        self.overall_progress_bar.setFormat("Report generated successfully!")
        self.overall_progress_bar.setVisible(False)
        self.item_info_panel.hide_progress()

    def on_analysis_report_failed(self):
        """Slot called when analysis report generation fails."""
        error_msg = (
            str(self.analysis_report_task.exception)
            if hasattr(self.analysis_report_task, "exception") and self.analysis_report_task.exception
            else "Unknown error"
        )

        log_message(f"Analysis report generation failed: {error_msg}", tag="GeoE3", level=Qgis.Critical)

        self.overall_progress_bar.setMinimum(0)
        self.overall_progress_bar.setMaximum(100)
        self.overall_progress_bar.setValue(0)
        self.overall_progress_bar.setFormat(f"Error: {error_msg}")
        self.overall_progress_bar.setVisible(False)
        self.item_info_panel.hide_progress()

    def _resolve_live_layer_styles(self, sources) -> dict:
        """Export style XML for any pack source currently loaded in the live project.

        Must run on the main thread - CountryPackTask's worker thread never
        touches QgsProject.instance() (see the module docstring on
        country_pack.py for why: reading the project's layer registry
        off-thread is the same hazard class that corrupted
        AnalysisReportTask before it was fixed).

        Args:
            sources: PackSource list from geest.core.country_pack.all_sources().

        Returns:
            Source path -> style XML, for sources that matched a layer
            currently loaded in the project.
        """
        source_paths = {source.path.split("|")[0] for source in sources}
        style_xml_by_path = {}
        for layer in QgsProject.instance().mapLayers().values():
            layer_path = layer.source().split("|")[0]
            if layer_path not in source_paths or layer_path in style_xml_by_path:
                continue
            doc = QDomDocument()
            error = layer.exportNamedStyle(doc)
            if not error:
                style_xml_by_path[layer_path] = doc.toString()
        return style_xml_by_path

    def build_country_pack(self):
        """Bundle every configured input dataset into a single GeoPackage."""
        if not self.working_directory:
            log_message(
                "No working directory set, cannot build a country pack.",
                tag="GeoE3",
                level=Qgis.Warning,
            )
            return

        model_path = os.path.join(self.working_directory, "model.json")
        with open(model_path, "r", encoding="utf-8") as f:
            model = json.load(f)

        sources = all_sources(model)
        if not sources:
            log_message(
                "No configured input data found - nothing to bundle.",
                tag="GeoE3",
                level=Qgis.Warning,
            )
            return

        country_name = AnalysisReport._admin0_name(self.working_directory) or "country"
        safe_name = "".join(c if c.isalnum() else "_" for c in country_name).strip("_") or "country"
        output_path = os.path.join(self.working_directory, f"{safe_name}_geoe3.gpkg")

        style_xml_by_path = self._resolve_live_layer_styles(sources)

        self.item_info_panel.show_progress("Building country pack...")
        self.overall_progress_bar.setVisible(True)
        self.overall_progress_bar.setMinimum(0)
        self.overall_progress_bar.setMaximum(100)
        self.overall_progress_bar.setFormat("Building country pack... %p%")

        self.country_pack_task = CountryPackTask(self.working_directory, model_path, output_path, style_xml_by_path)
        self.country_pack_task.progressChanged.connect(lambda value: self.overall_progress_bar.setValue(int(value)))
        self.country_pack_task.taskCompleted.connect(self.on_country_pack_completed)
        self.country_pack_task.taskTerminated.connect(self.on_country_pack_failed)

        QgsApplication.taskManager().addTask(self.country_pack_task)

    def on_country_pack_completed(self):
        """Slot called when country pack generation completes successfully."""
        summary = self.country_pack_task.summary
        log_message(
            f"Country pack generated: {len(summary['written'])} layers written, " f"{len(summary['skipped'])} skipped.",
            tag="GeoE3",
            level=Qgis.Info,
        )

        self.overall_progress_bar.setMinimum(0)
        self.overall_progress_bar.setMaximum(100)
        self.overall_progress_bar.setValue(100)
        self.overall_progress_bar.setFormat(f"Country pack ready ({len(summary['written'])} layers)")
        self.overall_progress_bar.setVisible(False)
        self.item_info_panel.hide_progress()

    def on_country_pack_failed(self):
        """Slot called when country pack generation fails."""
        error_msg = (
            str(self.country_pack_task.exception)
            if hasattr(self.country_pack_task, "exception") and self.country_pack_task.exception
            else "Unknown error"
        )

        log_message(f"Country pack generation failed: {error_msg}", tag="GeoE3", level=Qgis.Critical)

        self.overall_progress_bar.setMinimum(0)
        self.overall_progress_bar.setMaximum(100)
        self.overall_progress_bar.setValue(0)
        self.overall_progress_bar.setFormat(f"Error: {error_msg}")
        self.overall_progress_bar.setVisible(False)
        self.item_info_panel.hide_progress()

    def generate_study_area_report(self):
        """Show the study area report, generating it first if nothing cached exists yet."""
        study_area_report_path = os.path.join(self.working_directory, "study_area_report.pdf")
        if os.path.exists(study_area_report_path):
            open_with_system_handler(study_area_report_path)
            return

        gpkg_path = os.path.join(self.working_directory, "study_area", "study_area.gpkg")
        self.item_info_panel.show_progress("Generating study area report...")
        with StudyAreaReport(gpkg_path=gpkg_path, report_name="Study Area Summary") as report:
            self.overall_progress_bar.setVisible(True)
            self.overall_progress_bar.setValue(10)
            report.create_layout()
            self.overall_progress_bar.setValue(30)
            report.export_pdf(os.path.join(self.working_directory, "study_area_report.pdf"))
            self.overall_progress_bar.setValue(90)

        # Open the pdf using the system PDF viewer (detached — a blocking
        # call here freezes the QGIS event loop behind the viewer window).
        open_with_system_handler(os.path.join(self.working_directory, "study_area_report.pdf"))
        self.overall_progress_bar.setValue(100)
        self.overall_progress_bar.setVisible(False)
        self.item_info_panel.hide_progress()

    def add_masked_scores_to_map(self, item):
        """Add the masked scores to the map as grid layers.

        Args:
            item: The analysis item containing masked score data.
        """
        # Add GeoE3 masked score as grid layer
        self._reveal_or_load(
            item,
            lambda: add_grid_layer_to_map(
                item,
                column_name="geoe3_masked",
                working_directory=self.working_directory,
                layer_name="Masked GeoE3 Score (Grid)",
                group="GeoE3",
            ),
            match_name="Masked GeoE3 Score (Grid)",
        )
        # Add GeoE3 by population masked score as grid layer
        self._reveal_or_load(
            item,
            lambda: add_grid_layer_to_map(
                item,
                column_name="geoe3_by_population_masked",
                working_directory=self.working_directory,
                layer_name="Masked GeoE3 by Population Score (Grid)",
                group="GeoE3",
            ),
            match_name="Masked GeoE3 by Population Score (Grid)",
        )

    def add_opportunities_mask_to_map(self, item):
        """Add the opportunities mask to the map as a grid layer.

        Args:
            item: The analysis item containing opportunities mask configuration.
        """
        self._reveal_or_load(
            item,
            lambda: add_grid_layer_to_map(
                item,
                column_name="opportunities_mask",
                working_directory=self.working_directory,
                layer_name="Opportunities Mask (Grid)",
                group="GeoE3",
            ),
            match_name="Opportunities Mask (Grid)",
        )

    def add_ghsl_settlements_to_map(self):
        """Add the GHSL settlements layer from the study area GeoPackage to the map."""
        working_dir = self.working_directory
        if not working_dir:
            iface.messageBar().pushMessage(
                "GHSL Settlements",
                "No working directory set.",
                level=Qgis.Warning,
                duration=5,
            )
            return

        gpkg_path = os.path.join(working_dir, "study_area", "study_area.gpkg")
        if not os.path.exists(gpkg_path):
            iface.messageBar().pushMessage(
                "GHSL Settlements",
                "Study area GeoPackage not found. Create a project first.",
                level=Qgis.Warning,
                duration=5,
            )
            return

        layer_name = "ghsl_settlements"
        layer_path = f"{gpkg_path}|layername={layer_name}"

        # Already on the map from an earlier carousel visit - just reveal
        # it (the group's mutual exclusivity handles hiding whatever
        # other carousel stop was showing) rather than re-running the
        # GeoPackage-existence/layer-validity checks and reloading below.
        existing = self._find_layer_tree_node(group="GeoE3 Study Area", match_uri=layer_path)
        if existing is not None:
            current_group = existing.parent()
            while current_group is not None:
                current_group.setExpanded(True)
                current_group.setItemVisibilityChecked(True)
                current_group = current_group.parent()
            existing.setItemVisibilityChecked(True)
            return

        # Check if layer exists in the GeoPackage
        from osgeo import ogr

        ds = ogr.Open(gpkg_path, 0)
        if ds is None:
            iface.messageBar().pushMessage(
                "GHSL Settlements",
                "Could not open study area GeoPackage.",
                level=Qgis.Warning,
                duration=5,
            )
            return

        layer_exists = ds.GetLayerByName(layer_name) is not None
        ds = None

        if not layer_exists:
            iface.messageBar().pushMessage(
                "GHSL Settlements",
                "GHSL layer not found. It may not have been downloaded during project creation.",
                level=Qgis.Warning,
                duration=8,
            )
            return

        # Load the layer
        layer = QgsVectorLayer(layer_path, "GHSL Settlements", "ogr")
        if not layer.isValid():
            iface.messageBar().pushMessage(
                "GHSL Settlements",
                "Failed to load GHSL settlements layer.",
                level=Qgis.Warning,
                duration=5,
            )
            return

        # Without this, the layer kept QGIS's arbitrary default solid
        # fill, completely hiding whatever GeoE3 result is showing
        # underneath it - the real style is a 90% transparent white
        # fill, just enough to see the settlement extents without
        # blocking the layer it sits on top of.
        qml_path = resources_path("resources", "qml", "ghsl_settlements.qml")
        if os.path.exists(qml_path):
            error_message, success = layer.loadNamedStyle(qml_path)
            if not success:
                log_message(f"Could not style GHSL settlements layer: {error_message}", tag="GeoE3")

        # Add to map under Study Area group
        project = QgsProject.instance()
        root = project.layerTreeRoot()
        study_area_group = root.findGroup("GeoE3 Study Area")
        if study_area_group is None:
            study_area_group = root.insertGroup(0, "GeoE3 Study Area")

        project.addMapLayer(layer, False)
        layer_tree_layer = study_area_group.addLayer(layer)

        # Unlike add_to_map()/add_grid_layer_to_map(), this function never
        # re-enabled visibility on the layer or its parent groups - if
        # "GeoE3 Study Area" (or an ancestor) was ever unchecked for any
        # reason, "Layer added to map" would fire while nothing actually
        # rendered, with no self-healing re-check (worldbank/GeoE3 field
        # report, 2026-10-24).
        current_group = study_area_group
        while current_group is not None:
            current_group.setExpanded(True)
            current_group.setItemVisibilityChecked(True)
            current_group = current_group.parent()
        layer_tree_layer.setItemVisibilityChecked(True)

        iface.messageBar().pushMessage(
            "GHSL Settlements",
            "Layer added to map.",
            level=Qgis.Success,
            duration=3,
        )

    def add_aggregates_to_map(self, item):
        """Add all the aggregate products to the map.

        Args:
            item: The analysis item containing aggregate data.
        """
        for key, layer_name in (
            ("geoe3_score_subnational_aggregation", "GeoE3 Score Aggregate"),
            ("geoe3_by_population_subnational_aggregation", "GeoE3 by Population Aggregate"),
            ("geoe3_score_ghsl_masked_subnational_aggregation", "GeoE3 Score GHSL Masked Aggregate"),
            (
                "geoe3_score_by_population_ghsl_masked_subnational_aggregation",
                "GeoE3 Score by Population GHSL Masked Aggregate",
            ),
        ):
            self._reveal_or_load(
                item,
                lambda key=key, layer_name=layer_name: add_to_map(item, key=key, layer_name=layer_name, group="GeoE3"),
                match_uri=item.attribute(key, ""),
            )

    def open_working_directory(self, item: JsonTreeItem = None):
        """Open the working directory in the file explorer.

        If the analysis node is clicked, we open the top level working dir, otherwise
        we open the subfolder for the item.

        If item is none we assume that the working directory is the top level working directory.

        Args:
            item: The item to open the working directory for.
        """
        log_message("Opening working directory.")
        if item is None:
            working_directory = self.working_directory
        elif item.role == "analysis":
            working_directory = self.working_directory
        elif item.role == "dimension":
            working_directory = os.path.join(self.working_directory, item.data(0).lower())
        elif item.role == "factor":
            working_directory = os.path.join(
                self.working_directory,
                item.parent().data(0).lower(),
                item.data(0).lower().replace(" ", "_").replace("'", "_"),
            )
        elif item.role == "indicator":
            working_directory = os.path.join(
                self.working_directory,
                item.parent().parent().data(0).lower(),
                item.parent().data(0).lower().replace(" ", "_").replace("'", "_"),
                item.data(0).lower().replace(" ", "_").replace("/", "_"),
            )
        log_message(f"Opening working directory: {working_directory}")
        if working_directory:
            open_with_system_handler(working_directory)
        else:
            QMessageBox.warning(self, "No Working Directory", "The working directory is not set.")

    def open_log_file(self):
        """Open the log file in the default text editor."""
        logger = getLogger()
        log_file_path = logger.handlers[0].baseFilename

        if os.path.exists(log_file_path):
            open_with_system_handler(log_file_path)
        else:
            QMessageBox.warning(self, "Log File Not Found", "The log file does not exist.")

    def disable_item(self, item):
        """Disable the item and its children.

        Args:
            item: The item to disable.
        """
        item.disable()
        # item.disable() mutates the attributes dict directly, not
        # through the model's own edit flow - neither the save-on-change
        # hookup (self.model.dataChanged) nor the tree view's repaint
        # fires on its own for that, so both have to be driven explicitly
        # here (same pattern as _on_all_finished()'s save+refresh below) -
        # without this the context menu's "Disable" looked like a no-op:
        # the change was real but invisible and lost on the next reload.
        self.save_json_to_working_directory()
        self._refresh_tree_view()
        self._update_run_all_button_state()

    def enable_item(self, item):
        """Enable the item and its children.

        Args:
            item: The item to enable.
        """
        item.enable()
        self.save_json_to_working_directory()
        self._refresh_tree_view()
        self._update_run_all_button_state()

    def show_attributes(self, item):
        """Show the attributes of the item in a table.

        Args:
            item: The item whose attributes to display.
        """
        attributes = item.attributes()
        # Sort the data alphabetically by key name
        sorted_data = dict(sorted(attributes.items()))

        dialog = QDialog()
        dialog.setWindowState(Qt.WindowState.WindowMaximized)
        dialog.setWindowTitle("Attributes")
        dialog.resize(
            int(QApplication.primaryScreen().geometry().width() * 0.9),
            int(QApplication.primaryScreen().geometry().height() * 0.9),
        )

        layout = QVBoxLayout()
        dialog.setLayout(layout)

        # Create a table to display the data
        table = QTableWidget()
        table.setRowCount(len(sorted_data))
        table.setColumnCount(2)
        table.setHorizontalHeaderLabels(["Key", "Value"])
        table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )  # Only the second column stretches
        # Track if "error_file" exists
        error_file_content = None
        # Populate the table with the sorted data
        for row, (key, value) in enumerate(sorted_data.items()):
            key_item = QTableWidgetItem(key)
            key_item.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)
            table.setItem(row, 0, key_item)

            if isinstance(value, dict):
                # Create a nested table for dictionary values
                nested_table = self.create_nested_table(value)
                table.setCellWidget(row, 1, nested_table)
                # Adjust row height to fit nested table
                table.setRowHeight(row, nested_table.height() + 10)  # Add 10px padding
            else:
                value_item = QTableWidgetItem(str(value))
                value_item.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)
                table.setItem(row, 1, value_item)
            # Check if this row contains "error_file"
            if key == "error_file" and isinstance(value, str):
                try:
                    with open(value, "r") as file:
                        error_file_content = file.read()
                except (OSError, IOError):
                    error_file_content = f"Unable to read file: {value}"
                except Exception as e:
                    error_file_content = f"Error reading file: {e}"

        layout.addWidget(table)

        # Add buttons
        button_layout = QHBoxLayout()

        # Close button
        close_button = QPushButton("Close")
        close_button.clicked.connect(dialog.close)
        button_layout.addWidget(close_button)

        # Maximize button
        maximize_button = QPushButton("AutoSize Columns")
        maximize_button.clicked.connect(lambda: self.maximize_dialog(dialog, table))
        button_layout.addWidget(maximize_button)

        # Copy button
        copy_button = QPushButton("Copy to Clipboard")
        copy_button.clicked.connect(lambda: self.copy_to_clipboard_as_markdown(table))
        button_layout.addWidget(copy_button)

        # Show Error File button
        if error_file_content is not None:
            show_error_file_button = QPushButton("Show Error File")
            button_layout.addWidget(show_error_file_button)
            show_error_file_button.clicked.connect(lambda: self.show_error_file_popup(error_file_content))
        layout.addLayout(button_layout)

        # Enable custom context menu for the table
        table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        table.customContextMenuRequested.connect(lambda pos: self.show_context_menu(table, pos))
        log_message("----------------------")
        log_message("Showing descendant Dimensions.")
        log_message("----------------------")
        for child in item.getDescendantDimensions():
            log_message(child.data(0))
        log_message("----------------------")
        log_message("Showing descendant Factors.")
        log_message("----------------------")
        for child in item.getDescendantFactors():
            log_message(child.data(0))
        log_message("----------------------")
        log_message("Descendant Indicators:")
        log_message("----------------------")
        for child in item.getDescendantIndicators():
            log_message(child.data(0))
        log_message("----------------------")
        dialog.exec()

    def show_error_file_popup(self, error_file_content):
        """Show a popup message with the contents of the error file.

        Args:
            error_file_content: Content of the error file to display.
        """
        msg_box = QMessageBox()
        msg_box.setWindowTitle("Error File Contents")
        msg_box.setText(error_file_content)
        msg_box.setStandardButtons(QMessageBox.StandardButton.Ok)
        msg_box.exec()

    def copy_to_clipboard_as_markdown(self, table: QTableWidget):
        """Copy the table content as Markdown to the clipboard.

        Args:
            table: The table widget to copy.
        """
        headers = [table.horizontalHeaderItem(i).text() for i in range(table.columnCount())]
        markdown_lines = ["| " + " | ".join(headers) + " |"]
        markdown_lines.append("| " + " | ".join("---" for _ in headers) + " |")

        for row in range(table.rowCount()):
            row_data = []
            for col in range(table.columnCount()):
                item = table.item(row, col)
                if item:
                    row_data.append(item.text())
                else:
                    # Handle cell widgets like nested tables
                    cell_widget = table.cellWidget(row, col)
                    if isinstance(cell_widget, QTableWidget):
                        nested_headers = [
                            cell_widget.horizontalHeaderItem(i).text() for i in range(cell_widget.columnCount())
                        ]
                        nested_data = []
                        for nested_row in range(cell_widget.rowCount()):
                            nested_row_data = [
                                cell_widget.item(nested_row, nested_col).text()
                                for nested_col in range(cell_widget.columnCount())
                            ]
                            nested_data.append(", ".join(nested_row_data))
                        row_data.append(f"Nested: {', '.join(nested_headers)} ({'; '.join(nested_data)})")
                    else:
                        row_data.append("")
            markdown_lines.append("| " + " | ".join(row_data) + " |")

        # Copy the Markdown content to the clipboard
        clipboard = QApplication.clipboard()
        clipboard.setText("\n".join(markdown_lines))

        log_message("Table copied to clipboard as Markdown.")

    def create_nested_table(self, nested_data: dict) -> QTableWidget:
        """Create a QTableWidget to display nested dictionary data.

        Args:
            nested_data: Dictionary data to display in the table.

        Returns:
            QTableWidget configured to display the nested data.
        """
        nested_table = QTableWidget()
        nested_table.setRowCount(len(nested_data))
        nested_table.setColumnCount(2)
        nested_table.setHorizontalHeaderLabels(["Key", "Value"])
        nested_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)

        for row, (key, value) in enumerate(nested_data.items()):
            key_item = QTableWidgetItem(str(key))  # Convert key to string
            value_item = QTableWidgetItem(str(value))  # Convert value to string
            key_item.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)
            value_item.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)

            nested_table.setItem(row, 0, key_item)
            nested_table.setItem(row, 1, value_item)

        nested_table.setFixedHeight(len(nested_data) * 25)  # Adjust height based on the number of rows
        nested_table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        nested_table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        nested_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        return nested_table

    def maximize_dialog(self, dialog, table):
        """Maximize the dialog and adjust the table column widths.

        Args:
            dialog: The dialog to maximize.
            table: The table whose columns to adjust.
        """
        dialog.showMaximized()
        # Adjust the first column to fit its content
        table.resizeColumnToContents(0)

    def show_context_menu(self, table, pos):
        """Show a context menu with a copy option on right-click.

        Args:
            table: The table widget.
            pos: Position where the context menu was requested.
        """
        # Get the cell at the position where the right-click occurred
        item = table.itemAt(pos)
        if not item:
            return  # If no cell is clicked, do nothing

        # Create the context menu
        menu = SolidMenu()
        copy_action = menu.addAction("Copy")

        # Execute the menu at the position and check if an action was selected
        action = menu.exec(table.viewport().mapToGlobal(pos))
        if action == copy_action:
            # If "Copy" was selected, copy the cell's content to the clipboard
            clipboard = QApplication.clipboard()
            clipboard.setText(item.text())

    def _orphaned_layer_ids(self) -> list:
        """Registry layers that are not shown anywhere in the legend."""
        from qgis.core import QgsLayerTreeGroup, QgsLayerTreeLayer

        project = QgsProject.instance()

        def collect_layer_ids(node):
            ids = set()
            if isinstance(node, QgsLayerTreeLayer):
                layer = node.layer()
                if layer:
                    ids.add(layer.id())
            elif isinstance(node, QgsLayerTreeGroup):
                for child in node.children():
                    ids.update(collect_layer_ids(child))
            return ids

        layers_in_legend = collect_layer_ids(project.layerTreeRoot())
        return [layer_id for layer_id in project.mapLayers() if layer_id not in layers_in_legend]

    def _remove_orphaned_layers(self) -> int:
        """Remove all orphaned layers; returns how many were removed."""
        project = QgsProject.instance()
        orphans = self._orphaned_layer_ids()
        for layer_id in orphans:
            layer = project.mapLayer(layer_id)
            log_message(f"Removing orphaned layer: {layer.name() if layer else layer_id}")
            project.removeMapLayer(layer_id)
        return len(orphans)

    def clean_unused_layers(self):
        """Remove any layers from the project that are not in the QGIS legend."""
        removed_count = self._remove_orphaned_layers()
        # Show a message box to confirm completion and how many layers were removed
        QMessageBox.information(self, "Clean Unused Layers", f"Unused layers have been removed: {removed_count}")

    def prompt_remove_orphaned_layers(self) -> None:
        """Offer to sweep orphaned layers when a project is opened.

        Orphans (registry layers absent from the legend) accumulate from
        crashed runs and, once saved, persist inside the project file —
        so opening a project is the natural moment to offer a cleanup.
        """
        # This runs from a QTimer.singleShot, so the panel may have been
        # destroyed (plugin reload) before the timer fired.
        if sip.isdeleted(self):
            return
        # Never sweep while background tasks run: an in-flight analysis or
        # report task legitimately holds registry layers that are not in the
        # legend, and removing them mid-render crashes QGIS.
        if QgsApplication.taskManager().countActiveTasks() > 0:
            log_message("Skipping orphaned-layer sweep: background tasks are running")
            return
        orphan_count = len(self._orphaned_layer_ids())
        if not orphan_count:
            return
        answer = QMessageBox.question(
            self,
            tr("GeoE3"),
            tr(
                "This project contains {count} orphaned layer(s) — layers loaded in the "
                "project but not shown in the layers panel, usually left behind by an "
                "interrupted run.\n\nRemove them now?"
            ).format(count=orphan_count),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if answer == QMessageBox.StandardButton.Yes:
            removed = self._remove_orphaned_layers()
            try:
                iface.messageBar().pushMessage(
                    tr("GeoE3"),
                    tr("Removed {count} orphaned layer(s).").format(count=removed),
                    level=Qgis.Info,
                    duration=5,
                )
            except Exception:  # nosec B110 — headless/test environments have no iface
                pass

    def add_study_area_to_map(self):
        """Add the study area layers to the map.

        Note that the area grid layer can be slow to draw!.
        """
        gpkg_path = os.path.join(self.working_directory, "study_area", "study_area.gpkg")
        project = QgsProject.instance()

        # Check if 'GeoE3' group exists, otherwise create it
        root = project.layerTreeRoot()
        geoe3_group = root.findGroup("GeoE3 Study Area")
        if geoe3_group is None:
            geoe3_group = root.insertGroup(0, "GeoE3 Study Area")  # Insert at the top of the layers panel

        layers = [
            "ghsl_settlements",
            "study_area_polygons",
            "study_area_clip_polygons",
            "study_area_grid",
            "study_area_bboxes",
            "study_area_bbox",
            "study_area_creation_status",
            "chunks",
        ]
        for layer_name in layers:
            gpkg_layer_path = f"{gpkg_path}|layername={layer_name}"
            layer = QgsVectorLayer(gpkg_layer_path, layer_name, "ogr")

            if not layer.isValid():
                log_message(
                    f"Failed to add '{layer_name}' layer to the map.",
                    tag="GeoE3",
                    level=Qgis.Critical,
                )
                continue

            source_qml = resources_path("resources", "qml", f"{layer_name}.qml")
            # loadNamedStyle() returns (errorMessage, resultFlag), not
            # (success, error_message) - reading it the other way round
            # meant failures were silently ignored (an empty error string
            # is falsy) and layers kept QGIS's arbitrary auto-styling.
            error_message, success = layer.loadNamedStyle(source_qml)
            if success:
                log_message(f"Successfully applied QML style to layer '{layer_name}'")
            else:
                log_message(f"Failed to apply QML style: {error_message}")

            # Check if a layer with the same data source exists in the
            # correct group - a tree node's own layer can be None (see
            # utilities.add_to_map()'s own guard for why).
            existing_layer = None
            for child in geoe3_group.children():
                if isinstance(child, QgsLayerTreeGroup):
                    continue
                child_layer = child.layer()
                if child_layer is not None and child_layer.source() == gpkg_layer_path:
                    existing_layer = child_layer
                    break

            # If the layer exists, refresh it instead of removing and re-adding
            if existing_layer is not None:
                log_message(f"Refreshing existing layer: {existing_layer.name()}")
                existing_layer.reload()
            else:
                # Add the new layer to the appropriate subgroup
                QgsProject.instance().addMapLayer(layer, False)
                _ = geoe3_group.addLayer(layer)
                log_message(f"Added layer: {layer.name()} to group: {geoe3_group.name()}")

    #: Attribute keys that never affect whether a previously computed
    #: result is still valid. Weighting is applied during aggregation,
    #: after an indicator's own result already exists, and the rest are
    #: the bookkeeping fields this exact invalidation logic itself
    #: writes - a change to ONLY these never invalidates anything.
    _WEIGHTING_AND_BOOKKEEPING_KEYS = {
        "result",
        "result_file",
        "error",
        "error_file",
        "execution_start_time",
        "execution_end_time",
        "factor_weighting",
        "default_factor_weighting",
        "dimension_weighting",
        "default_dimension_weighting",
        "analysis_weighting",
        "default_analysis_weighting",
    }

    @staticmethod
    def _config_fingerprint(attributes: dict) -> dict:
        """Attributes relevant to whether a previously computed result is still valid.

        Besides the weighting/bookkeeping exclusions, drops any key
        holding an empty-ish value (None/""/0/"None"/"none") - several
        config dialogs unconditionally rewrite radio-button-backed
        fields (e.g. AnalysisAggregationDialog's mask_mode) on every OK
        click regardless of whether the user touched them, so a key
        that was simply absent before must fingerprint the same as that
        key now explicitly present with its default/empty value - never
        as "the configuration changed".

        Args:
            attributes: An item's attributes() dict.

        Returns:
            The subset relevant to result validity.
        """
        empty_values = (None, "", 0, 0.0, "None", "none")
        return {
            key: value
            for key, value in attributes.items()
            if key not in TreePanel._WEIGHTING_AND_BOOKKEEPING_KEYS and value not in empty_values
        }

    def _invalidate_if_config_changed(self, item, previous_attributes: dict) -> None:
        """Clear item's outputs and invalidate its ancestors if its own config changed since previous_attributes.

        Args:
            item: The tree item whose dialog just closed.
            previous_attributes: A deep copy of item.attributes() taken
                before the dialog was opened.
        """
        if self._config_fingerprint(previous_attributes) == self._config_fingerprint(item.attributes()):
            return
        self._clear_single_item_outputs(item)
        item.invalidateAncestors()
        self._invalidate_analysis_report_cache()

    def edit_analysis_aggregation(self, analysis_item):
        """Open the AnalysisAggregationDialog for editing the weightings of factors in the analysis.

        Args:
            analysis_item: The analysis item to edit.
        """
        previous_attributes = copy.deepcopy(analysis_item.attributes())
        dialog = AnalysisAggregationDialog(analysis_item, parent=self)
        if dialog.exec():  # If OK was clicked
            dialog.saveWeightingsToModel()
            self._invalidate_if_config_changed(analysis_item, previous_attributes)
            self.save_json_to_working_directory()  # Save changes to the JSON if necessary

    def edit_dimension_aggregation(self, dimension_item):
        """Open the DimensionAggregationDialog for editing the weightings of factors in a dimension.

        Args:
            dimension_item: The dimension item to edit.
        """
        previous_attributes = copy.deepcopy(dimension_item.attributes())
        dimension_name = dimension_item.data(0)
        dimension_data = dimension_item.attributes()
        if not dimension_data:
            dimension_data = {}
        dialog = DimensionAggregationDialog(dimension_name, dimension_data, dimension_item, parent=self)
        if dialog.exec():  # If OK was clicked
            dialog.saveWeightingsToModel()
            self._invalidate_if_config_changed(dimension_item, previous_attributes)
            self.save_json_to_working_directory()  # Save changes to the JSON if necessary

    def edit_factor_aggregation(self, factor_item, selected_guids=None):
        """Open the FactorAggregationDialog for editing the weightings of layers in a factor.

        Args:
            factor_item: The factor item to edit.
            selected_guids: Optional subset of indicator GUIDs to display in the dialog.
        """
        factor_name = factor_item.data(0)
        factor_data = factor_item.attributes()
        if not factor_data:
            factor_data = {}
        dialog = FactorAggregationDialog(
            factor_name,
            factor_data,
            factor_item,
            parent=self,
            selected_guids=selected_guids,
        )
        if dialog.exec():  # If OK was clicked
            dialog.save_weightings_to_model()
            # The dialog already cleared each changed indicator's
            # in-memory result (_clear_changed_indicator_results()) -
            # finish the job with the on-disk outputs/grid column it
            # can't reach from there, and invalidate every ancestor
            # whose cached aggregate included that indicator's old
            # result.
            for guid in dialog.changed_indicator_guids:
                indicator_item = factor_item.getItemByGuid(guid)
                if indicator_item is not None:
                    self._clear_single_item_outputs(indicator_item)
                    indicator_item.invalidateAncestors()
            if dialog.changed_indicator_guids:
                self._invalidate_analysis_report_cache()
            self.save_json_to_working_directory()  # Save changes to the JSON if necessary

    def start_workflows(self, workflow_type=None):
        """Start a workflow for each 'layer' node in the tree.

        We process in the order of layers, factors, and dimensions since there
        is a dependency between them. For example, a factor depends on its layers.

        Args:
            workflow_type: Type of workflow to start (indicators, factors, dimensions, analysis).
        """
        scope_item = self.workflow_scope_item or self.model.rootItem
        log_message("\n############################################")
        log_message(f"Starting {workflow_type} workflows")
        log_message("############################################\n")
        if workflow_type == "indicators":
            for item in scope_item.getDescendantIndicators(
                include_completed=not self.run_only_incomplete, include_disabled=False
            ):
                self.queue_workflow_task(item, item.role)
        elif workflow_type == "factors":
            for item in scope_item.getDescendantFactors(
                include_completed=not self.run_only_incomplete, include_disabled=False
            ):
                self.queue_workflow_task(item, item.role)
        elif workflow_type == "dimensions":
            for item in scope_item.getDescendantDimensions(
                include_completed=not self.run_only_incomplete, include_disabled=False
            ):
                self.queue_workflow_task(item, item.role)
        elif workflow_type == "analysis":
            analyses = scope_item.getDescendantAnalyses(include_completed=not self.run_only_incomplete)
            for analysis_item in analyses:
                log_message("############################################")
                log_message(f"Starting analysis workflow for {analysis_item.data(0)}")
                log_message("############################################")
                self.queue_workflow_task(analysis_item, analysis_item.role)

    def _count_workflows_to_run(self, parent_item=None):
        """
        Recursively count workflows that need to be run visiting each node in the tree.

        Args:
            parent_item: The parent item to process. If none, start from the root.
        """
        if parent_item is None:
            parent_item = self.model.rootItem

        count = parent_item.childCount(recursive=True)
        self.items_to_run = count

    def cell_size_m(self):
        """Get the cell size in meters from the analysis item.

        Returns:
            float: Cell size in meters.
        """
        cell_size_m = self.model.get_analysis_item().attributes().get("analysis_cell_size_m", 100.0)
        return cell_size_m

    def analysis_scale(self):
        """Get the analysis scale from the analysis item.

        Returns:
            str: Analysis scale (national or regional).
        """
        analysis_scale = self.model.get_analysis_item().attributes().get("analysis_scale", "national")
        return analysis_scale

    def _get_render_strategy(self) -> str:
        """Whether to display analysis results as raster or grid-column vector.

        An explicit per-analysis setting (AnalysisAggregationDialog's
        "Display" group), not a guess - defaults to "raster" for any
        analysis that has never visited that dialog (new projects, and
        every project saved before this setting existed).

        Returns:
            str: 'raster' or 'vector'
        """
        return self.model.get_analysis_item().attributes().get("render_strategy", "raster")

    def road_network_layer_path(self):
        """Get the layer used for network analysis.

        Returns:
            str: Path to the road network layer.
        """
        analysis_item = self.model.get_analysis_item()
        log_message(analysis_item.attributesAsMarkdown())
        road_network_layer_path = analysis_item.attributes().get("road_network_layer_path", "")
        log_message(f"Road Network layer path: {road_network_layer_path}")
        return road_network_layer_path

    def show_validation_error(self, title: str, message: str):
        """Show validation error in inline banner.

        Args:
            title: Title of the validation error.
            message: Error message to display.
        """
        self.warning_message_label.setText(f"<b>{title}:</b> {message}")
        self.warning_widget.setVisible(True)

    def hide_validation_warning(self):
        """Hide validation warning banner."""
        self.warning_widget.setVisible(False)
        self.warning_message_label.setText("")

    def _on_configure_clicked(self):
        """Navigate to network config panel and dismiss warning."""
        self.hide_validation_warning()
        self.switch_to_network_tab.emit()

    def ghsl_layer(self):
        """Get the layer used for ghsl analysis.

        Returns:
            QgsVectorLayer: The GHSL layer.
        """
        ghsl_layer = QgsVectorLayer(
            self.model.get_analysis_item().attributes().get("ghsl_layer", ""),
            "GHSL Layer",
            "ogr",
        )
        return ghsl_layer

    def ghsl_layer_path(self):
        """Get the layer used for ghsl analysis.

        Returns:
            str: Path to the GHSL layer.
        """
        analysis_item = self.model.get_analysis_item()
        log_message(analysis_item.attributesAsMarkdown())
        ghsl_layer_path = analysis_item.attributes().get("ghsl_layer_path", "")
        log_message(f"GHSL layer path: {ghsl_layer_path}")
        return ghsl_layer_path

    def queue_workflow_task(self, item, role):
        """Queue a workflow task based on the role of the item.

        ⭐️ These calls all pass a reference of the item to the workflow task.
            The task directly modifies the item's properties to update the tree.

        Args:
            item: The tree item to queue workflow for.
            role: The role of the item (indicator, factor, dimension, analysis).
        """
        task = None

        attributes = item.attributes()

        if role == "indicator" and is_unconfigured_analysis_mode(attributes.get("analysis_mode", "")):
            # Covers both "the user explicitly disabled this" (disable()
            # already zeroed its factor_weighting itself) and "it simply
            # hasn't been configured yet" (factor_weighting is still at
            # its normal default) - see is_unconfigured_analysis_mode()'s
            # docstring. Zeroing factor_weighting/marking it "Excluded
            # from analysis" here used to conflate the two - running a
            # factor whose children were merely unconfigured permanently
            # excluded them from the analysis instead of just skipping
            # this run, since getStatus() reads a zero factor_weighting
            # as "Excluded from analysis" rather than "Required and not
            # configured" (worldbank/GeoE3 field report, 2026-11-24).
            # Just skip queuing it; nothing else here needs to change.
            log_message(
                f"Skipping {item.attribute('id')} - no analysis mode configured.",
                tag="GeoE3",
                level=Qgis.Info,
            )
            return

        # apply_women_considerations_logic() only sets is_enabled() (greys out
        # the row, hides the context menu) - it never touches analysis_mode,
        # so without this check an EPLEX indicator stayed queued and actually
        # ran (producing a real result) even while women's mode had it
        # visibly disabled. aggregation_workflow_base.py already excludes
        # disabled children from the weighted combination the same way.
        if role == "indicator" and not item.is_enabled():
            attributes["factor_weighting"] = 0.0
            attributes["result"] = "Excluded from analysis"
            attributes["result_file"] = ""
            log_message(
                f"Skipping {item.attribute('id')} because it is disabled.",
                tag="GeoE3",
                level=Qgis.Info,
            )
            return

        # Validate road network layer if needed (skip for Regional scale - uses simple buffer)
        analysis_mode = attributes.get("analysis_mode", "")
        analysis_scale = self.model.get_analysis_item().attributes().get("analysis_scale", "national")
        needs_road_network = analysis_mode in ["use_multi_buffer_point"] and analysis_scale != "regional"
        road_network_path = self.road_network_layer_path()
        if needs_road_network:
            # Get expected CRS from study area
            study_area_gpkg = os.path.join(self.working_directory, "study_area", "study_area.gpkg")
            study_area_layer = QgsVectorLayer(f"{study_area_gpkg}|layername=study_area_polygons", "study_area", "ogr")
            expected_crs = study_area_layer.crs() if study_area_layer.isValid() else None

            if expected_crs:
                is_valid, error_msg = validate_network_layer(road_network_path, expected_crs)
                if not is_valid:
                    self.show_validation_error("Road Network Issue", error_msg)
                    return
        attributes["road_network_layer_path"] = road_network_path

        # Include the GHSL layer in the attributes by default
        attributes["ghsl_layer_path"] = self.ghsl_layer_path()

        if attributes.get("result_file", None) and self.run_only_incomplete:
            return
        if role == item.role and role == "factor":
            attributes["analysis_mode"] = "factor_aggregation"
        if role == item.role and role == "dimension":
            attributes["analysis_mode"] = "dimension_aggregation"
        if role == item.role and role == "analysis":
            attributes["analysis_mode"] = "analysis_aggregation"
        task = self.queue_manager.add_workflow(item, self.cell_size_m(), self.analysis_scale())
        if task is None:
            # The workflow declined the job (data source missing or broken).
            # The queue manager has already marked the item (failed icon and
            # error tooltip); repaint so that is visible, tell the user in
            # plain language, and let the rest of the run continue.
            reason = item.attribute("error", "") or tr("configure its data source and run it again.")
            self.treeView.viewport().update()
            try:
                iface.messageBar().pushMessage(
                    tr("GeoE3"),
                    tr("'{name}' was skipped — {reason}").format(name=item.attribute("id", item.guid), reason=reason),
                    level=Qgis.Warning,
                    duration=10,
                )
            except Exception:  # nosec B110 — headless/test environments have no iface
                pass
            return

        self.hide_validation_warning()

        # Connect workflow signals to TreePanel slots
        task.job_queued.connect(partial(self.on_workflow_created, item))
        task.job_started.connect(partial(self.on_workflow_started, item))
        task.job_canceled.connect(partial(self.on_workflow_completed, item, False))
        task.job_finished.connect(lambda success: self.on_workflow_completed(item, success))
        # Hook up the QTask feedback signal to the progress bar
        task.progressChanged.connect(self.task_progress_updated)
        # Hook up the status message signal to the status label
        task.status_message.connect(self.task_status_updated)

    def _block_run_if_needed(self, indicator_items, heading) -> bool:
        """Check integrity preconditions before a run starts, showing why in the info panel if blocked.

        Called before Run All, Run Incomplete, and a single-item run -
        before any of them shows the progress UI, so a blocked run never
        gets as far as starting at all.

        Args:
            indicator_items: JsonTreeItem indicators in scope for this run
                (only used for the network-layer check).
            heading: Info panel heading to show if blocked.

        Returns:
            True if the run must not start (the info panel already
            explains why); False if it's clear to proceed.
        """
        problems = self._collect_integrity_problems(indicator_items)
        if not problems:
            return False
        self.item_info_panel.show_blocked(heading, "", [(p.message, p.icon) for p in problems])
        return True

    def _run_item_action_state(self, item, shift_pressed: bool):
        """Whether the context menu's "Run Item Workflow" action should be enabled for this item.

        Same checks run_item() itself would make before starting -
        computed here too so the context menu action is already
        disabled, rather than letting the user click it and then
        showing why it didn't start (or, for the configuredness check,
        letting them click it and have nothing visibly happen at all -
        every indicator in scope gets silently skipped rather than run).

        Args:
            item: The tree item the context menu was opened on.
            shift_pressed: Whether Shift is held (a "rerun" includes
                already-completed descendant indicators in scope; a plain
                run doesn't).

        Returns:
            (enabled, tooltip) - tooltip is "" when enabled.
        """
        indicators_in_scope = item.getDescendantIndicators(include_completed=shift_pressed, include_disabled=False)
        problems = self._collect_integrity_problems(indicators_in_scope)
        if problems:
            return False, "; ".join(p.message for p in problems)
        if indicators_in_scope and not any(
            indicator.getStatus() in TreePanel._USABLE_INDICATOR_STATUSES for indicator in indicators_in_scope
        ):
            return False, f"'{item.data(0)}' has no configured indicators to run."
        return True, ""

    def run_item(self, item, shift_pressed):
        """Run the item and the ones below it.

        If the user holds shift whilst running the item, it will force the
        recalculation of all workflows under the item, regardless of their status.

        Args:
            item (TreeItem): The item to run.
            shift_pressed (bool): Whether the shift key is pressed.

        """
        indicators_in_scope = item.getDescendantIndicators(include_completed=shift_pressed, include_disabled=False)
        if self._block_run_if_needed(indicators_in_scope, f"Can't run '{item.data(0)}'"):
            return
        if indicators_in_scope and not any(
            indicator.getStatus() in TreePanel._USABLE_INDICATOR_STATUSES for indicator in indicators_in_scope
        ):
            # Belt and braces: the context menu action is already disabled
            # for this case (_run_item_action_state()), but run_item()
            # can also be reached via other paths (e.g. a keyboard
            # shortcut) - never silently queue a run that would skip
            # every single indicator in scope.
            self.item_info_panel.show_blocked(
                f"Can't run '{item.data(0)}'",
                "",
                [
                    (
                        f"'{item.data(0)}' has no configured indicators to run.",
                        resources_path("resources", "icons", "required-not-configured.svg"),
                    )
                ],
            )
            return

        self.items_to_run = 0
        self.workflow_scope_item = item
        self._open_report_when_done = False
        if shift_pressed:
            self.run_only_incomplete = False
        else:
            self.run_only_incomplete = True

        workflow_queue = []
        if item.role == "indicator":
            workflow_queue = ["indicators"]
        elif item.role == "factor":
            workflow_queue = ["indicators", "factors"]
        elif item.role == "dimension":
            workflow_queue = ["indicators", "factors", "dimensions"]
        elif item.role == "analysis":
            workflow_queue = ["indicators", "factors", "dimensions", "analysis"]
        self.item_info_panel.show_progress("Analysis in progress...")
        self.overall_progress_bar.setVisible(True)
        self.workflow_progress_bar.setVisible(True)
        self.status_label.setVisible(True)
        self.status_label.setText("Starting...")
        self.prepare_analysis_button.setVisible(False)
        self.help_button.setVisible(False)
        self.project_button.setVisible(False)
        self.overall_progress_bar.setValue(0)
        self.overall_progress_bar.setMaximum(self.items_to_run)
        self.workflow_progress_bar.setValue(0)

        items_to_run = 0
        if "indicators" in workflow_queue:
            items_to_run += len(
                item.getDescendantIndicators(include_completed=not self.run_only_incomplete, include_disabled=False)
            )
        if "factors" in workflow_queue:
            items_to_run += len(
                item.getDescendantFactors(include_completed=not self.run_only_incomplete, include_disabled=False)
            )
        if "dimensions" in workflow_queue:
            items_to_run += len(item.getDescendantDimensions(include_completed=not self.run_only_incomplete))
        if "analysis" in workflow_queue:
            items_to_run += len(item.getDescendantAnalyses(include_completed=not self.run_only_incomplete))
        self.items_to_run = items_to_run
        log_message(f"Total workflows to run: {self.items_to_run}")
        self.overall_progress_bar.setMaximum(self.items_to_run)

        if self.items_to_run == 0:
            # Everything in scope already has a result and run_only_incomplete
            # (a plain, non-Shift Run) skips it - without this, clicking Run
            # right after changing a setting (e.g. the analysis item's mask)
            # silently did nothing at all, with no indication why
            # (worldbank/GeoE3 #541).
            self.overall_progress_bar.setVisible(False)
            self.workflow_progress_bar.setVisible(False)
            self.status_label.setVisible(False)
            self.item_info_panel.hide_progress()
            self.prepare_analysis_button.setVisible(True)
            self.help_button.setVisible(True)
            self.project_button.setVisible(True)
            try:
                iface.messageBar().pushMessage(
                    tr("GeoE3"),
                    tr(
                        "Nothing to run - '{name}' already has a result. "
                        "Hold Shift and click Run to force a full re-run."
                    ).format(name=item.data(0)),
                    level=Qgis.Info,
                    duration=10,
                )
            except Exception:  # nosec B110 — headless/test environments have no iface
                pass
            return

        self.workflow_queue = workflow_queue
        self.run_next_workflow_queue()

    @pyqtSlot()
    def on_workflow_created(self, item):
        """
        Slot for handling when a workflow is created.
        Does nothing right now...

        Args:
            item: The workflow item that was created.
        """
        pass

    @staticmethod
    def _resolve_display_item(item):
        """Return the item whose row should actually carry the spinner.

        JsonTreeModel._findIndexByGuid() can resolve a visible item's own
        index, or resolve INTO a hidden item's children, but never a
        hidden item's own identity. A hidden item with exactly one child
        has that child promoted to display in its place
        (JsonTreeItem.get_effective_visible_children()), so redirect to
        that child. This covers both an indicator whose parent factor is
        hidden, and (worldbank/GeoE3 field report, 2026-10-24) a
        factor-level aggregation job whose own item IS the hidden factor -
        the latter previously hit the "index not found" bail-out below
        before ever reaching the indicator-specific parent-row handling,
        so no spinner showed at all for a single-indicator factor's own
        aggregation step.

        Args:
            item: The JsonTreeItem a workflow started/stopped on.

        Returns:
            The item itself, or its promoted child if item is a hidden
            single-child item.
        """
        if not item.is_visible() and len(item.childItems) == 1:
            return item.childItems[0]
        return item

    @pyqtSlot()
    def on_workflow_started(self, item):
        """
        Slot for handling when a workflow starts.
        Animate the tree item's own status icon (column 1, and its
        parent's, for an indicator) in place of the normal icon to
        indicate it's running - see
        JsonTreeItem.set_spinner_pixmap()/getStatusIcon(). Replacing the
        icon in place avoids a second tree column/widget, which was a
        source of unwanted panel resizing (worldbank/GeoE3 field report,
        2026-10-24).

        Args:
            item: The workflow item that was started.
        """
        item = TreePanel._resolve_display_item(item)
        node_index = self.model.itemIndex(item)
        if not node_index.isValid():
            log_message(
                f"Failed to find index for item {item} - animation not started",
                tag="GeoE3",
                level=Qgis.Warning,
            )
            return

        model = self.model

        def start_spinner(target_item):
            """Animate target_item's own status (column 1) icon, one throbber frame at a time."""
            movie = QMovie(resources_path("resources", "throbber.gif"))

            def _on_frame_changed(_frame_number):
                target_item.set_spinner_pixmap(movie.currentPixmap())
                target_index = model.itemIndex(target_item)
                if target_index.isValid():
                    status_index = model.index(target_index.row(), 1, target_index.parent())
                    model.dataChanged.emit(status_index, status_index, [Qt.ItemDataRole.DecorationRole])

            movie.frameChanged.connect(_on_frame_changed)
            movie.start()
            # frameChanged only fires once the Qt event loop actually
            # ticks - show the first frame immediately rather than
            # leaving the normal icon in place until that happens.
            _on_frame_changed(movie.currentFrameNumber())
            return movie

        # Kept local (not self.*) so two items' spinners can never clobber
        # each other; see _item_spinners.
        movies = [start_spinner(item)]

        # Also animate the parent factor/dimension's own icon, so an
        # ancestor visibly shows progress while a descendant indicator
        # runs. parent_index can be invalid even for a genuinely-running
        # indicator: JsonTreeModel._findIndexByGuid() can locate a HIDDEN
        # item's own children but never the hidden item itself, so a
        # single-child factor's own index is always unresolvable - there's
        # no separate row to animate there (its indicator's row already is
        # that row, via _resolve_display_item() above).
        if item.role == "indicator":
            parent_item = item.parent()
            if parent_item and model.itemIndex(parent_item).isValid():
                movies.append(start_spinner(parent_item))

        self._item_spinners[item.guid] = movies

    def task_progress_updated(self, progress):
        """Slot to be called when the task progress is updated.

        Args:
            progress: Progress value (0-100).
        """
        log_message(f"Task progress: {progress}")
        self.workflow_progress_bar.setValue(int(progress))

    def task_status_updated(self, status: str):
        """Slot to be called when the task status message is updated.

        Args:
            status: A short description of the current operation.
        """
        # Truncate long status messages to fit the label - generous now
        # that the label spans the full panel width, not a fixed 200px.
        max_len = 120
        if len(status) > max_len:
            status = status[: max_len - 3] + "..."
        self.status_label.setText(status)
        self.status_label.setToolTip(status)  # Show full text on hover

    def set_message_bar(self, message_bar: "QgsMessageBar") -> None:
        """Set the dock-level message bar used for error notifications.

        Args:
            message_bar: The QgsMessageBar embedded in the plugin dock widget.
        """
        self._message_bar = message_bar

    def on_processing_error(self, error_message: str):
        """Slot called when a workflow job reports an error.

        Updates the status label and pushes a visible error notification
        to the plugin's own message bar (top of the dock panel).

        Args:
            error_message: The error message from the failed workflow job.
        """
        log_message(f"Processing error: {error_message}", level=Qgis.Critical)
        # Update the status label (truncated, full text on hover) -
        # generous now that the label spans the full panel width.
        max_len = 120
        short = error_message if len(error_message) <= max_len else error_message[: max_len - 3] + "..."
        self.status_label.setText(short)
        self.status_label.setToolTip(error_message)
        # Push to the plugin-level message bar (top of dock), falling back to
        # the QGIS main window bar if set_message_bar() was never called.
        bar = getattr(self, "_message_bar", None) or iface.messageBar()
        bar.pushMessage(
            "GeoE3 Processing Error",
            error_message,
            level=Qgis.Critical,
            duration=0,  # stays until dismissed
        )

    @pyqtSlot(bool)
    def on_workflow_completed(self, item, success):
        """
        Slot for handling when a workflow is completed.
        Update the tree item to indicate success or failure.

        Args:
            item: The workflow item that was completed.
            success: Whether the workflow completed successfully.
        """
        queue_length = self.queue_manager.workflow_queue.active_queue_size()
        log_message(f"Queued {queue_length} workflows for processing.")
        self.overall_progress_bar.setValue(self.overall_progress_bar.value() + 1)
        self.overall_progress_bar.setMaximum(self.items_to_run - 1)
        self.workflow_progress_bar.setValue(0)

        # Every ancestor's cached aggregate was computed from this item's
        # PREVIOUS result - now stale, even though it may still show
        # "Completed successfully" (worldbank/GeoE3 field report,
        # 2026-10-23: a factor aggregated hours before its own child
        # indicator was re-run stayed stuck at a stale value forever,
        # since nothing ever told it to re-run). Only on a genuine
        # success - a failed run leaves the item's own prior data/result
        # untouched, so ancestors aren't actually any staler than before.
        if success:
            item.invalidateAncestors()
            self._invalidate_analysis_report_cache()
        else:
            # Mark every ancestor failed immediately, rather than leaving
            # them claiming "Completed successfully" until something
            # separately re-runs that aggregation stage (which a single
            # failed indicator's own run never does on its own) - see
            # JsonTreeItem.markAncestorsFailed()'s docstring.
            failed_id = item.attribute("id", item.guid)
            detail = item.attribute("error", "")
            reason = f"{failed_id} failed: {detail}" if detail else f"{failed_id} failed."
            item.markAncestorsFailed(reason)
            self._refresh_tree_view()

        self.save_json_to_working_directory()

        # For the analysis item run the post-processing insights first, so
        # masked products exist before we decide which layer to add to the map.
        if item.role == "analysis" and success:
            self.calculate_analysis_insights(item)

        # Add layer to map after workflow completes using auto-determined
        # strategy - always the plain (unmasked) product for "analysis",
        # same as on_item_clicked() and the carousel's "score" stop (see
        # _load_analysis_output()'s docstring for why).
        self._add_item_result_to_map(item)

        self._stop_item_spinner(item)

    def _add_item_result_to_map(self, item) -> None:
        """Add an item's computed layer to the map, using the render strategy for its role.

        Shared by on_workflow_completed() (layer just finished computing) and
        _restore_completed_layers_to_map() (project reopened - the geopackage
        already has the result, it just was never re-added to this session's
        QGIS project).
        """
        if item.role == "dimension":
            column_name = f"dim_{item.attribute('id').lower().replace(' ', '_').replace('-', '_')}"
        elif item.role == "factor":
            column_name = f"fac_{item.attribute('id').lower().replace(' ', '_').replace('-', '_')}"
        elif item.role == "indicator":
            column_name = item.attribute("id").lower().replace(" ", "_").replace("-", "_")
        elif item.role == "analysis":
            column_name = "geoe3"  # Analysis aggregation uses geoe3 column
        else:
            column_name = None

        if column_name is None or self._get_render_strategy() == "raster":
            add_to_map(item)
        else:
            add_grid_layer_to_map(item, column_name, self.working_directory)

    def _restore_completed_layers_to_map(self) -> None:
        """Re-add every already-completed item's output layer to the QGIS project.

        model.json records which items finished successfully, but closing
        and reopening QGIS only rebuilds this panel's own tree widget from
        that file - it never re-adds the matching output layers to
        QgsProject, so a reopened project showed green checkmarks here with
        an empty native Layers panel and nothing visible on the map.
        """
        analysis_item = self.model.get_analysis_item()
        if not analysis_item:
            return
        completed_items = [
            descendant
            for descendant in (
                analysis_item.getDescendantAnalyses()
                + analysis_item.getDescendantDimensions()
                + analysis_item.getDescendantFactors()
                + analysis_item.getDescendantIndicators()
            )
            if descendant.getStatus() == "Completed successfully"
        ]
        for completed_item in completed_items:
            self._add_item_result_to_map(completed_item)

    def _stop_item_spinner(self, item) -> None:
        """Stop the animated throbber on_workflow_started() placed on
        item's (and its parent's, for an indicator) own status icon
        (column 1), and restore the normal icon.

        Shared by on_workflow_completed() and download_all_resources() - any
        caller that started the spinner via on_workflow_started() must pair
        it with this to clear it, including the parent's icon for an
        indicator.
        """
        item = TreePanel._resolve_display_item(item)
        node_index = self.model.itemIndex(item)

        if not node_index.isValid():
            log_message(
                f"Failed to find index for item {item} - animation not started",
                tag="GeoE3",
                level=Qgis.Warning,
            )
            return

        # Pop this item's OWN movies - never touch another item's, which a
        # single shared self.child_movie/self.parent_movie pair used to do
        # whenever two items' spinners overlapped (concurrent_tasks > 1, or
        # just two sequential items racing).
        for movie in self._item_spinners.pop(item.guid, []):
            movie.stop()

        item.clear_spinner_pixmap()
        status_index = self.model.index(node_index.row(), 1, node_index.parent())
        self.model.dataChanged.emit(status_index, status_index, [Qt.ItemDataRole.DecorationRole])

        if item.role == "indicator":
            parent_item = item.parent()
            if parent_item:
                parent_item.clear_spinner_pixmap()
                parent_index = self.model.itemIndex(parent_item)
                if parent_index.isValid():
                    parent_status_index = self.model.index(parent_index.row(), 1, parent_index.parent())
                    self.model.dataChanged.emit(
                        parent_status_index, parent_status_index, [Qt.ItemDataRole.DecorationRole]
                    )

    def download_all_resources(self):
        """Walk every indicator, download missing resources, and wire up cached ones.

        Covers nighttime lights, environmental hazard rasters, and
        OSM-matched buffer-point indicators today - see
        geest.core.download_all_resources' module docstring for what's not
        covered yet and why. An indicator whose resource is already cached
        on disk but not yet set as its source (e.g. a duplicated
        indicator, or a resource a sibling indicator already downloaded)
        is configured immediately, with no download needed; only a
        genuinely missing resource is actually downloaded. The tree view
        is refreshed afterward so newly-configured indicators show their
        updated status immediately.
        """
        bar = getattr(self, "_message_bar", None) or iface.messageBar()

        if not self.working_directory:
            bar.pushMessage("Download All Resources", "No working directory set.", level=Qgis.Warning, duration=5)
            return

        from geest.core.download_all_resources import (
            DownloadAllResourcesController,
            collect_missing_resources,
            sync_cached_resource_attributes,
        )

        configured = sync_cached_resource_attributes(self.model.rootItem, self.working_directory)
        if configured:
            self.save_json_to_working_directory()
            self._refresh_tree_view()

        missing = collect_missing_resources(self.model.rootItem, self.working_directory)
        if not missing:
            message = (
                f"Configured {len(configured)} indicator(s) from already-cached files. " if configured else ""
            ) + "All downloadable resources are already cached."
            bar.pushMessage("Download All Resources", message, level=Qgis.Info, duration=5)
            return

        gpkg_path = os.path.join(self.working_directory, "study_area", "study_area.gpkg")
        bbox_layer = QgsVectorLayer(f"{gpkg_path}|layername=study_area_bboxes", "study_area_bboxes", "ogr")
        if not bbox_layer.isValid() or bbox_layer.featureCount() == 0:
            bar.pushMessage(
                "Download All Resources",
                "Could not load study_area_bboxes from study_area.gpkg.",
                level=Qgis.Warning,
                duration=5,
            )
            return
        extent = bbox_layer.extent()
        extent_crs_authid = bbox_layer.crs().authid()

        self.item_info_panel.show_progress("Downloading resources...")
        self.overall_progress_bar.setVisible(True)
        self.workflow_progress_bar.setVisible(True)
        self.status_label.setVisible(True)
        self.status_label.setText("Starting downloads...")
        self.prepare_analysis_button.setVisible(False)
        self.help_button.setVisible(False)
        self.project_button.setVisible(False)
        self.overall_progress_bar.setValue(0)
        self.overall_progress_bar.setMaximum(len(missing))
        self.workflow_progress_bar.setValue(0)

        def _on_item_started(item, spec):
            self.status_label.setText(f"Downloading {spec.label}...")
            self.status_label.setToolTip(spec.label)
            self.workflow_progress_bar.setValue(0)
            # Same animated throbber a normal single-indicator run shows on
            # its tree row - highlights which item is downloading without
            # touching the tree's structure/expand state.
            self.on_workflow_started(item)

        def _on_item_progress(item, spec, message):
            self.status_label.setText(message[:60])
            self.status_label.setToolTip(message)

        def _on_item_finished(item, spec, success, message):
            self._stop_item_spinner(item)
            self.overall_progress_bar.setValue(self.overall_progress_bar.value() + 1)
            self.workflow_progress_bar.setValue(100)
            if not success:
                log_message(f"Download failed for {spec.label}: {message}", tag="GeoE3", level=Qgis.Warning)

        def _on_all_finished(succeeded, failed):
            self.overall_progress_bar.setVisible(False)
            self.workflow_progress_bar.setVisible(False)
            self.status_label.setVisible(False)
            self.status_label.setText("")
            self.item_info_panel.hide_progress()
            self.prepare_analysis_button.setVisible(True)
            self.help_button.setVisible(True)
            self.project_button.setVisible(True)
            self.save_json_to_working_directory()
            self._refresh_tree_view()
            summary = f"Downloaded {len(succeeded)} resource(s)."
            if configured:
                summary += f" Configured {len(configured)} from already-cached files."
            if failed:
                failed_labels = ", ".join(spec.label for _item, spec in failed)
                summary += f" {len(failed)} failed: {failed_labels}"
                bar.pushMessage("Download All Resources", summary, level=Qgis.Warning, duration=10)
            else:
                bar.pushMessage("Download All Resources", summary, level=Qgis.Info, duration=5)

        self._download_all_resources_controller = DownloadAllResourcesController(
            items_and_specs=missing,
            working_directory=self.working_directory,
            extent=extent,
            extent_crs_authid=extent_crs_authid,
            on_item_started=_on_item_started,
            on_item_progress=_on_item_progress,
            on_item_finished=_on_item_finished,
            on_all_finished=_on_all_finished,
        )
        self._download_all_resources_controller.start()

    def _refresh_tree_view(self) -> None:
        """Repaint every item's status (e.g. "ready to run") without collapsing the tree.

        Attribute changes made directly on JsonTreeItem (not through the
        view's own edit flow) don't trigger a repaint on their own - the
        status column is computed live from attributes each time the view
        paints, but nothing tells it to paint again. Deliberately
        layoutChanged, not beginResetModel()/endResetModel(): a full model
        reset invalidates persistent indexes, which collapses every
        expanded node and clears the current selection/scroll position -
        needlessly disruptive here, since only item data changed, not the
        tree's structure. layoutChanged tells the view to re-read and
        repaint without touching expand state.
        """
        self.model.layoutChanged.emit()
        self.treeView.viewport().update()

    def calculate_analysis_insights(self, item: JsonTreeItem):
        """Calculate insights for the analysis.

        Post process the analysis aggregation and store the output in the item.

        Here we compute various other insights from the aggregated data:

        - GeoE3 x Population Score
        - Opportunities Mask
        - Subnational Aggregation

        Args:
            item: The analysis item to calculate insights for.
        """
        log_message("############################################")
        log_message("Calculating analysis insights")
        log_message("############################################")
        log_message(item.attributesAsMarkdown())
        gpkg_path = os.path.join(self.working_directory, "study_area", "study_area.gpkg")
        feedback = QgsFeedback()
        context = QgsProcessingContext()

        analysis_scale = item.attribute("analysis_scale", "national")
        s2s_pop_path = item.attribute("population_s2s_output_path", None)
        population_source = item.attribute("population_source", "raster")
        population_data = item.attribute("population_layer_source", None)
        population_path = str(population_data or "").split("|")[0]

        use_s2s = (
            analysis_scale == "regional"
            and population_source == "s2s"
            and s2s_pop_path
            and os.path.exists(s2s_pop_path)
        )
        use_population_raster = bool(population_path) and os.path.exists(population_path)
        compute_population_score = use_s2s or use_population_raster

        # GeoE3 x Population Score is optional - only compute it when the
        # user has actually configured a population input (raster or S2S
        # demographics) in the analysis weightings dialog, same as the
        # opportunities mask below.
        if not compute_population_score:
            log_message(
                "No population raster or S2S demographics configured - skipping GeoE3 x Population "
                "Score (optional).",
                tag="GeoE3",
                level=Qgis.Info,
            )
        elif use_s2s:
            s2s_field = item.attribute("population_s2s_field", "") or DEFAULT_S2S_POPULATION_FIELD
            log_message(
                f"Using S2S demographics for population processing: {s2s_field}",
                tag="GeoE3",
                level=Qgis.Info,
            )
            population_processor = PopulationVectorProcessingTask(
                s2s_output_path=s2s_pop_path,
                s2s_field=s2s_field,
                study_area_gpkg_path=gpkg_path,
                working_directory=self.working_directory,
                cell_size_m=self.cell_size_m(),
            )
            population_processor.run()
        else:
            population_processor = PopulationRasterProcessingTask(
                population_raster_path=population_path,
                working_directory=self.working_directory,
                study_area_gpkg_path=gpkg_path,
                cell_size_m=self.cell_size_m(),
                feedback=feedback,
                force_clear=True,
            )
            if not population_processor.run():
                self.on_processing_error("Population raster processing failed. Check the QGIS log for details.")
                return False

        if compute_population_score:
            geoe3_processor = WEEByPopulationScoreProcessingTask(
                study_area_gpkg_path=gpkg_path,
                working_directory=self.working_directory,
                force_clear=True,
            )
            if not geoe3_processor.run():
                self.on_processing_error("GeoE3 by population processing failed. Check the QGIS log for details.")
                return False
            # Shamelessly hard coded for now, needs to move to the geoe3 processor class
            output = os.path.join(
                self.working_directory,
                "geoe3_by_population_score",
                "geoe3_by_population_score.vrt",
            )
            if not os.path.exists(output):
                self.on_processing_error("GeoE3 by population processing did not create an output raster.")
                return False
            item.setAttribute("geoe3_by_population", output)

        # Prepare the polygon mask data if provided
        # The mask (job opportunities / GHSL) is optional - only run the
        # mask pipeline when the user has selected a mask source in the
        # analysis weightings dialog.
        mask_mode = item.attribute("mask_mode", "None")
        if mask_mode not in ("", "None", "none"):
            try:
                opportunities_mask_workflow = OpportunitiesMaskProcessor(
                    item=item,
                    study_area_gpkg_path=gpkg_path,
                    cell_size_m=self.cell_size_m(),
                    feedback=feedback,
                    context=context,
                    working_directory=self.working_directory,
                )
                opportunities_mask_workflow.run()

                # Now apply the opportunities mask to the GeoE3 Score and GeoE3 Score x Population
                # leaving us with 4 potential products:
                # GeoE3 Score Unmasked (already created above)
                # GeoE3 Score x Population Unmasked (already created above)
                # GeoE3 Score Masked by Job Opportunities
                # GeoE3 Score x Population masked by Job Opportunities
                mask_processor = OpportunitiesByWeeScoreProcessingTask(
                    item=item,
                    study_area_gpkg_path=gpkg_path,
                    working_directory=self.working_directory,
                    force_clear=False,
                )
                mask_processor.run()

                if compute_population_score:
                    mask_processor = OpportunitiesByWeeScorePopulationProcessingTask(
                        item=item,
                        study_area_gpkg_path=gpkg_path,
                        working_directory=self.working_directory,
                        force_clear=False,
                    )
                    mask_processor.run()
            except Exception as e:
                log_message(
                    f"Failed to run opportunities mask pipeline: {e}",
                    tag="GeoE3",
                    level=Qgis.Critical,
                )
                log_message(traceback.format_exc(), level=Qgis.Critical)
        else:
            log_message(
                f"No mask source selected (mask_mode={mask_mode!r}), skipping opportunities mask.",
                tag="GeoE3",
                level=Qgis.Info,
            )
        # Now prepare the aggregation layers if an aggregation polygon layer is provided
        # leaving us with 2 potential products:
        # Subnational Aggregation fpr GeoE3 Score x Population Unmasked
        # Subnational Aggregation for GeoE3 Score x Population masked by Job Opportunities
        try:
            subnational_processor = SubnationalAggregationProcessingTask(
                item,
                study_area_gpkg_path=gpkg_path,
                working_directory=self.working_directory,
                force_clear=False,
            )
            subnational_processor.run()
        except Exception as e:
            log_message(f"Failed to run subnational aggregation: {e}")
            log_message(traceback.format_exc())
        self.save_json_to_working_directory()
        log_message("############################################")
        log_message("END")
        log_message("############################################")

    def update_tree_item_status(self, item, status):
        """
        Update the tree item to show the workflow status.

        Args:
            item: The tree item representing the workflow.
            status: The status message or icon to display.
        """
        # Assuming column 1 is where status updates are shown
        item.setData(1, status)

    def _all_indicators(self, include_completed: bool):
        root_item = self.model.get_analysis_item()
        if not root_item:
            return []
        return root_item.getDescendantIndicators(include_completed=include_completed, include_disabled=False)

    def run_all(self):
        """Run all workflows in the tree, regardless of their status."""
        if self._block_run_if_needed(self._all_indicators(include_completed=True), "Can't run all"):
            return
        self.run_only_incomplete = False
        self.workflow_scope_item = None
        self._open_report_when_done = True
        self.clear_workflows()
        self._count_workflows_to_run()
        log_message(f"Total items to process: {self.items_to_run}")
        self._queue_workflows()

    def run_incomplete(self):
        """
        This function processes all nodes in the QTreeView that have the 'indicator' role.
        It iterates over the entire tree, collecting nodes with the 'indicator' role, and
        processes each one whilst showing an animated icon.
        """
        if self._block_run_if_needed(self._all_indicators(include_completed=False), "Can't run incomplete indicators"):
            return
        self.run_only_incomplete = True
        self.workflow_scope_item = None
        self._open_report_when_done = False
        self._count_workflows_to_run()
        self._queue_workflows()

    def _queue_workflows(self):
        """
        This function processes all nodes in the QTreeView working through them in
        logical order of indicators then factors then dimensions, then the whole analysis.
        """
        self.workflow_queue = ["indicators", "factors", "dimensions", "analysis"]
        self.item_info_panel.show_progress("Analysis in progress...")
        self.overall_progress_bar.setVisible(True)
        self.workflow_progress_bar.setVisible(True)
        self.status_label.setVisible(True)
        self.status_label.setText("Starting...")
        self.prepare_analysis_button.setVisible(False)
        self.help_button.setVisible(False)
        self.project_button.setVisible(False)
        self.overall_progress_bar.setValue(0)
        self.overall_progress_bar.setMaximum(self.items_to_run)
        self.workflow_progress_bar.setValue(0)
        self.run_next_workflow_queue()

    def run_next_workflow_queue(self):
        """
        Run the next group of workflows in the queue.
        If self.workflow_queue is empty, the function will return.
        """
        if len(self.workflow_queue) == 0:
            self.overall_progress_bar.setVisible(False)
            self.workflow_progress_bar.setVisible(False)
            self.status_label.setVisible(False)
            self.status_label.setText("")
            self.item_info_panel.hide_progress()
            self.prepare_analysis_button.setVisible(True)
            self.help_button.setVisible(True)
            self.project_button.setVisible(True)
            self.workflow_scope_item = None
            # All workflows have finished writing — verify the study area
            # GeoPackage is still sound and self-heal it if not.
            self.check_study_area_gpkg_health(reason="after workflows")
            open_report = self._open_report_when_done
            self._open_report_when_done = False
            if open_report:
                analysis_item = self.model.get_analysis_item()
                status = analysis_item.getStatus() if analysis_item else ""
                if status == "Completed successfully":
                    log_message("Complete analysis run succeeded — generating the analysis report")
                    self.generate_analysis_report()
                else:
                    log_message(
                        f"Analysis run finished with status '{status}' — skipping the automatic report",
                        tag="GeoE3",
                        level=Qgis.Warning,
                    )
            return
        # pop the first item from the queue
        next_workflow = self.workflow_queue.pop(0)
        self.start_workflows(workflow_type=next_workflow)

        debug_env = int(os.getenv("GEOE3_DEBUG") or os.getenv("GEEST_DEBUG", 0))
        if debug_env:
            self.queue_manager.start_processing_in_foreground()
        else:
            self.queue_manager.start_processing()

    def expand_all_nodes(self, index=None):
        """
        Recursively expand all nodes in the tree view starting from the root.

        Args:
            index: QModelIndex - if None the root index is used.
        """
        if self.treeView.model() is None:
            return
        else:
            model = self.treeView.model()
        if index is None:
            index = model.index(0, 0, QModelIndex())

        if not index.isValid():
            return

        self.treeView.expand(index)

        # Loop through all children and expand them as well
        row_count = self.treeView.model().rowCount(index)
        for row in range(row_count):
            child_index = self.treeView.model().index(row, 0, index)
            self.expand_all_nodes(child_index)

    def disable_widgets(self):
        """Disable all widgets in the panel."""
        for widget in self.findChildren(QWidget):
            widget.setEnabled(False)

    def enable_widgets(self):
        """Enable all widgets in the panel."""
        for widget in self.findChildren(QWidget):
            widget.setEnabled(True)

    def animate_results(self):
        """
        Animate the selection of tree items sequentially with a 2s pause on each.
        """
        from qgis.PyQt.QtCore import QTimer

        # If already animating, do nothing
        if getattr(self, "_is_animating", False):
            return
        self._is_animating = True

        # Get all items in the tree in a flat list (preorder traversal)
        def collect_items(item, items):
            """🔄 Collect items.

            Args:
                item: Item.
                items: Items.
            """
            items.append(item)
            for i in range(item.childCount()):
                collect_items(item.child(i), items)

        items = []
        collect_items(self.model.rootItem, items)
        # Remove the root item if you don't want to animate it
        if len(items) > 1:
            items = items[1:]

        self._animate_items = items
        self._animate_index = 0

        if hasattr(self, "_animate_timer") and self._animate_timer is not None:
            self._animate_timer.stop()

        self._animate_timer = QTimer(self)
        self._animate_timer.setInterval(1000)  # 1s
        self._animate_timer.timeout.connect(self._animate_next_item)
        self._animate_next_item()  # Start immediately
        self._animate_timer.start()

    def stop_animation(self):
        """Stop the animation if running."""
        if hasattr(self, "_animate_timer") and self._animate_timer is not None:
            self._animate_timer.stop()
        self._is_animating = False
        self._animate_items = []
        self._animate_index = 0

    def _animate_next_item(self):
        if not hasattr(self, "_animate_items") or self._animate_index >= len(self._animate_items):
            if hasattr(self, "_animate_timer"):
                self._animate_timer.stop()
            self._is_animating = False
            return
        item = self._animate_items[self._animate_index]
        index = self.model.itemIndex(item)
        if index.isValid():
            self.treeView.setCurrentIndex(index)
            self.treeView.scrollTo(index)
            # Call the item clicked logic for each item as it is selected
            self.on_item_clicked(index)
        self._animate_index += 1
