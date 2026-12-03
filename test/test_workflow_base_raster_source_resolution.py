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
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from osgeo import gdal
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsGeometry,
    QgsProcessingException,
    QgsRasterLayer,
    QgsRectangle,
)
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


class TestSubsetRasterLayerWarpOutputValidation(unittest.TestCase):
    """_subset_raster_layer() chains gdal:warpreproject into native:fillnodata.

    processing.run() can return a result dict without actually raising,
    even when the underlying GDAL call silently wrote nothing - the
    fillnodata step then fails on its own INPUT with an opaque "source
    layer not found", which doesn't say warpreproject is the real cause
    (worldbank/GeoE3 field report, 2026-12-03: a GPKG-sourced "Fire"
    hazard raster on Windows). _subset_raster_layer() now checks the
    warp's own OUTPUT before chaining into fillnodata.
    """

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="test_subset_raster_layer_")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _fake_self(self, raster_source):
        fake = MagicMock()
        fake.raster_layer = raster_source
        fake.workflow_name = "use_environmental_hazards"
        fake.cell_size_m = 100
        fake.workflow_directory = self.temp_dir
        fake.layer_id = "fire"
        fake.target_crs = QgsCoordinateReferenceSystem("EPSG:4326")
        fake.context = MagicMock()
        fake._resolve_raster_source_for_processing = lambda: WorkflowBase._resolve_raster_source_for_processing(fake)
        return fake

    def _bbox(self):
        return QgsGeometry.fromRect(QgsRectangle(0, 0, 1, 1))

    def test_a_warp_that_writes_nothing_raises_instead_of_reaching_fillnodata(self):
        source = os.path.join(TEST_DATA, "rasters", "env_fire_hazard.tif")

        def fake_run(alg, params, context=None, feedback=None):
            if alg == "gdal:warpreproject":
                # Simulate the real-world failure: processing.run()
                # returns normally, but OUTPUT was never actually written.
                return {"OUTPUT": params["OUTPUT"]}
            raise AssertionError(f"should never reach '{alg}' - warp output was invalid")

        with patch("geest.core.workflows.workflow_base.processing.run", side_effect=fake_run):
            with self.assertRaises(QgsProcessingException):
                WorkflowBase._subset_raster_layer(self._fake_self(source), self._bbox(), 0)

    def test_warpreproject_is_given_the_raster_layer_object_not_a_bare_string(self):
        # A GPKG raster-table subdataset URI (GPKG:path:table) round-trips
        # through the GDAL provider's own connection-string parsing when
        # passed as a plain string INPUT - passing the already-validated
        # layer object instead sidesteps that entirely.
        gpkg_path = os.path.join(self.temp_dir, "fire.gpkg")
        gdal.Translate(
            gpkg_path,
            os.path.join(TEST_DATA, "rasters", "env_fire_hazard.tif"),
            format="GPKG",
            outputType=gdal.GDT_Float32,
            creationOptions=["RASTER_TABLE=Fire"],
        )
        source = f"GPKG:{gpkg_path}:Fire"
        captured = {}

        def fake_run(alg, params, context=None, feedback=None):
            if alg == "gdal:warpreproject":
                captured["input_param"] = params["INPUT"]
            # Both steps just need to look like they produced real output.
            shutil.copyfile(os.path.join(TEST_DATA, "rasters", "env_fire_hazard.tif"), params["OUTPUT"])
            return {"OUTPUT": params["OUTPUT"]}

        with patch("geest.core.workflows.workflow_base.processing.run", side_effect=fake_run):
            WorkflowBase._subset_raster_layer(self._fake_self(source), self._bbox(), 0)

        self.assertIsInstance(captured["input_param"], QgsRasterLayer)
        self.assertEqual(captured["input_param"].source(), source)


if __name__ == "__main__":
    unittest.main()
