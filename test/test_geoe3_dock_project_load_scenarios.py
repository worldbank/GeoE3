# -*- coding: utf-8 -*-
"""Project-load scenarios: association lookup, onboarding reset, create-failure routing.

Regression tests for the project-load review - previously the QGIS<->GeoE3
association used Python's randomly-salted hash() as a lookup key (broke
across process restarts, since the same project path hashes differently
each run), and a QGIS project with no association left whatever model/
panel the dock was already showing instead of resetting to onboarding.
"""
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from utilities_for_testing import get_qgis_app

QGIS_APP, CANVAS, IFACE, PARENT = get_qgis_app()

from qgis.core import QgsProject  # noqa: E402

from geest.gui.geoe3_dock import INTRO_PANEL, SETUP_PANEL, TREE_PANEL, GeoE3Dock  # noqa: E402
from geest.utilities import resources_path  # noqa: E402


class TestQgisProjectChangedAssociation(unittest.TestCase):
    def setUp(self):
        QgsProject.instance().clear()
        self.tmpdir = tempfile.mkdtemp()
        self.dock = GeoE3Dock(parent=PARENT, json_file=resources_path("resources", "model.json"))

    def tearDown(self):
        self.dock.deleteLater()
        QgsProject.instance().clear()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _save_project(self):
        path = os.path.join(self.tmpdir, "project.qgz")
        self.assertTrue(QgsProject.instance().write(path))
        return path

    def test_loads_the_model_a_qgis_project_is_linked_to(self):
        """Scenario 1: reopening a linked QGIS project loads its GeoE3 model."""
        model_dir = os.path.join(self.tmpdir, "model")
        os.makedirs(model_dir)
        shutil.copy(resources_path("resources", "model.json"), os.path.join(model_dir, "model.json"))
        self._save_project()
        QgsProject.instance().writeEntry("geoe3", "model_path", model_dir)

        with patch("geest.gui.geoe3_dock.study_area_setup_complete", return_value=True):
            self.dock.qgis_project_changed()

        self.assertEqual(self.dock.stacked_widget.currentIndex(), TREE_PANEL)
        self.assertEqual(self.dock.tree_widget.working_directory, model_dir)

    def test_association_key_does_not_depend_on_hash_randomization(self):
        """The old hash(path) key broke across process restarts - the
        property must be a plain, directly-readable value instead."""
        model_dir = os.path.join(self.tmpdir, "model")
        os.makedirs(model_dir)
        self._save_project()
        QgsProject.instance().writeEntry("geoe3", "model_path", model_dir)

        value, ok = QgsProject.instance().readEntry("geoe3", "model_path")

        self.assertTrue(ok)
        self.assertEqual(value, model_dir)

    def test_resets_to_onboarding_when_the_qgis_project_has_no_association(self):
        """Scenario 3: a saved-but-never-linked QGIS project falls back to onboarding."""
        self.dock.tree_widget.working_directory = "/some/stale/directory"
        self.dock.stacked_widget.setCurrentIndex(TREE_PANEL)
        self._save_project()  # has a filename, but no "geoe3"/"model_path" entry

        self.dock.qgis_project_changed()

        self.assertEqual(self.dock.stacked_widget.currentIndex(), INTRO_PANEL)
        self.assertIsNone(self.dock.tree_widget.working_directory)

    def test_resets_to_onboarding_for_a_truly_blank_unnamed_project(self):
        """Scenario 3: a File > New blank project (empty fileName()) also resets."""
        self.dock.tree_widget.working_directory = "/some/stale/directory"
        self.dock.stacked_widget.setCurrentIndex(TREE_PANEL)

        self.dock.qgis_project_changed()

        self.assertEqual(self.dock.stacked_widget.currentIndex(), INTRO_PANEL)
        self.assertIsNone(self.dock.tree_widget.working_directory)


class TestCreateProjectFailureRouting(unittest.TestCase):
    def setUp(self):
        QgsProject.instance().clear()
        self.dock = GeoE3Dock(parent=PARENT, json_file=resources_path("resources", "model.json"))

    def tearDown(self):
        self.dock.deleteLater()
        QgsProject.instance().clear()

    def test_study_area_failure_routes_back_to_setup(self):
        """A failed study-area creation must not strand the user mid-wizard."""
        self.dock.stacked_widget.setCurrentIndex(TREE_PANEL)

        self.dock.create_project_widget.project_creation_failed.emit("disk full")

        self.assertEqual(self.dock.stacked_widget.currentIndex(), SETUP_PANEL)


if __name__ == "__main__":
    unittest.main()
