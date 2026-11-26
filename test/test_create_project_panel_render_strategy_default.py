# -*- coding: utf-8 -*-
"""Unit tests for CreateProjectPanel._default_render_strategy_for_small_grid.

CreateProjectPanel is a heavy QWidget that needs a loaded .ui file to
construct, so these tests call the unbound method against a lightweight
stand-in object instead of a real panel (same pattern as
test_tree_panel_road_network.py).
"""
import json
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock

from geest.gui.panels.create_project_panel import CreateProjectPanel


def _make_gpkg_with_cell_count(path, count):
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE study_area_grid (id INTEGER PRIMARY KEY)")
    connection.executemany("INSERT INTO study_area_grid (id) VALUES (?)", [(i,) for i in range(count)])
    connection.commit()
    connection.close()


class TestDefaultRenderStrategyForSmallGrid(unittest.TestCase):
    def setUp(self):
        self.working_dir = tempfile.mkdtemp(prefix="test_render_strategy_default_")
        self.panel = MagicMock()
        self.panel.working_dir = self.working_dir
        self.panel.SMALL_GRID_VECTOR_DEFAULT_THRESHOLD = CreateProjectPanel.SMALL_GRID_VECTOR_DEFAULT_THRESHOLD
        self.gpkg_path = os.path.join(self.working_dir, "study_area.gpkg")
        self.model_path = os.path.join(self.working_dir, "model.json")

    def _write_model(self, model):
        with open(self.model_path, "w") as f:
            json.dump(model, f)

    def _read_model(self):
        with open(self.model_path) as f:
            return json.load(f)

    def test_small_grid_defaults_to_vector(self):
        _make_gpkg_with_cell_count(self.gpkg_path, 100)
        self._write_model({"analysis_name": "Test"})

        CreateProjectPanel._default_render_strategy_for_small_grid(self.panel, self.gpkg_path)

        self.assertEqual(self._read_model()["render_strategy"], "vector")

    def test_large_grid_stays_unset(self):
        _make_gpkg_with_cell_count(self.gpkg_path, 50000)
        self._write_model({"analysis_name": "Test"})

        CreateProjectPanel._default_render_strategy_for_small_grid(self.panel, self.gpkg_path)

        self.assertNotIn("render_strategy", self._read_model())

    def test_existing_choice_is_not_overridden(self):
        _make_gpkg_with_cell_count(self.gpkg_path, 10)
        self._write_model({"analysis_name": "Test", "render_strategy": "raster"})

        CreateProjectPanel._default_render_strategy_for_small_grid(self.panel, self.gpkg_path)

        self.assertEqual(self._read_model()["render_strategy"], "raster")

    def test_unreadable_grid_is_left_alone(self):
        # No gpkg file at all - grid_cell_count() returns -1.
        self._write_model({"analysis_name": "Test"})

        CreateProjectPanel._default_render_strategy_for_small_grid(self.panel, self.gpkg_path)

        self.assertNotIn("render_strategy", self._read_model())


if __name__ == "__main__":
    unittest.main()
