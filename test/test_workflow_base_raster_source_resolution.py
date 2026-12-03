# -*- coding: utf-8 -*-
"""Regression test for WorkflowBase._resolve_raster_source_for_processing().

A raster source isn't always a plain filesystem path - a raster table
stored inside a GeoPackage (GPKG:path:table, the shape a country-pack
import or a layer picked straight from a .gpkg produces) is a GDAL
subdataset URI. os.path.exists() can never recognise that syntax - it
always returns False, rejecting a perfectly valid, openable raster and
failing the whole workflow with "Raster file '...' does not exist"
even though the file and the table inside it are both fine (worldbank/
GeoE3 field report, 2026-12-02: a country-pack-imported "Fire" hazard
raster).
"""
import os
import tempfile
import unittest
from unittest.mock import MagicMock

from osgeo import gdal
from qgis.core import QgsProcessingException, QgsRasterLayer
from utilities_for_testing import get_qgis_app

from geest.core.workflows.workflow_base import WorkflowBase

QGIS_APP, CANVAS, IFACE, PARENT = get_qgis_app()

TEST_DATA = os.path.join(os.path.dirname(__file__), "test_data")


class TestResolveRasterSourceForProcessing(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="test_raster_source_resolution_")

    def tearDown(self):
        import shutil

        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _fake_self(self, raster_layer):
        fake = MagicMock()
        fake.raster_layer = raster_layer
        fake.workflow_name = "use_environmental_hazards"
        return fake

    def _make_gpkg_raster_table(self, gpkg_path, table_name="Fire"):
        """Write env_fire_hazard.tif into gpkg_path as a raster table.

        The GPKG raster driver only supports Byte/Int16/UInt16/Float32
        (the fixture is Float64) - outputType converts it the same way
        country_pack.py's own write_raster_source() does for a real
        hazard raster.
        """
        gdal.Translate(
            gpkg_path,
            os.path.join(TEST_DATA, "rasters", "env_fire_hazard.tif"),
            format="GPKG",
            outputType=gdal.GDT_Float32,
            creationOptions=[f"RASTER_TABLE={table_name}"],
        )

    def test_gpkg_raster_subdataset_string_is_accepted(self):
        gpkg_path = os.path.join(self.temp_dir, "fire.gpkg")
        self._make_gpkg_raster_table(gpkg_path)
        source = f"GPKG:{gpkg_path}:Fire"

        resolved = WorkflowBase._resolve_raster_source_for_processing(self._fake_self(source))

        self.assertEqual(resolved, source)

    def test_plain_missing_file_path_still_raises(self):
        missing_path = os.path.join(self.temp_dir, "does_not_exist.tif")

        with self.assertRaises(QgsProcessingException):
            WorkflowBase._resolve_raster_source_for_processing(self._fake_self(missing_path))

    def test_qgsrasterlayer_wrapping_the_same_gpkg_subdataset_is_accepted(self):
        gpkg_path = os.path.join(self.temp_dir, "fire2.gpkg")
        self._make_gpkg_raster_table(gpkg_path)
        source = f"GPKG:{gpkg_path}:Fire"
        layer = QgsRasterLayer(source, "Fire")
        self.assertTrue(layer.isValid(), "fixture setup must produce a valid layer")

        resolved = WorkflowBase._resolve_raster_source_for_processing(self._fake_self(layer))

        self.assertEqual(resolved, source)


if __name__ == "__main__":
    unittest.main()
