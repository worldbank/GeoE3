# -*- coding: utf-8 -*-
"""Regression test for add_to_map() not styling a result raster layer.

A computed result's own workflow (_combine_rasters_to_vrt()) leaves a
same-basename .qml sidecar next to the raster on disk, but add_to_map()
never looked for it - neither when building a fresh QgsRasterLayer (a
tree node whose layer wasn't already open, or wasn't found by the
source-matching reuse check), nor when reusing an already-open one
(clicking the tree node again after something else restyled it). Both
cases left the layer showing something other than the real colour scale
(worldbank/GeoE3 issue #531). Every layer add_to_map() manages is a
GeoE3 result by definition, so both paths must enforce the style, not
just the fresh-build one.
"""
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from qgis.core import QgsLayerTreeLayer, QgsProject, QgsSingleBandGrayRenderer
from utilities_for_testing import get_qgis_app

from geest.core import JsonTreeItem
from geest.core.utilities import add_to_map
from geest.utilities import resources_path

QGIS_APP, CANVAS, IFACE, PARENT = get_qgis_app()

TEST_DATA = os.path.join(os.path.dirname(__file__), "test_data")


def _indicator_item(result_file):
    dimension = JsonTreeItem(["Dimension", "Configured", 1.0, {"id": "dim1"}], role="dimension", parent=None)
    factor = JsonTreeItem(["Factor", "Configured", 1.0, {"id": "fac1"}], role="factor", parent=dimension)
    indicator = JsonTreeItem(
        ["Indicator", "Configured", 1.0, {"id": "ind1", "result_file": result_file}],
        role="indicator",
        parent=factor,
    )
    factor.appendChild(indicator)
    dimension.appendChild(factor)
    return indicator


class TestAddToMapRasterStyle(unittest.TestCase):
    def setUp(self):
        QgsProject.instance().clear()
        self.work_dir = tempfile.mkdtemp(prefix="test_add_to_map_style_")

    def tearDown(self):
        QgsProject.instance().clear()
        shutil.rmtree(self.work_dir, ignore_errors=True)

    def _copy_raster(self, with_sidecar_qml):
        raster_path = os.path.join(self.work_dir, "result.tif")
        shutil.copyfile(os.path.join(TEST_DATA, "rasters", "raster.tif"), raster_path)
        if with_sidecar_qml:
            shutil.copyfile(
                resources_path("resources", "qml", "indicator.qml"),
                os.path.splitext(raster_path)[0] + ".qml",
            )
        return raster_path

    @patch("geest.core.utilities.iface")
    def test_sidecar_qml_is_applied_to_a_freshly_built_raster_layer(self, _mock_iface):
        raster_path = self._copy_raster(with_sidecar_qml=True)
        item = _indicator_item(raster_path)

        add_to_map(item)

        layers = list(QgsProject.instance().mapLayers().values())
        self.assertEqual(len(layers), 1)
        self.assertEqual(layers[0].renderer().type(), "singlebandpseudocolor")

    @patch("geest.core.utilities.iface")
    def test_no_sidecar_qml_falls_back_to_default_styling_without_crashing(self, _mock_iface):
        raster_path = self._copy_raster(with_sidecar_qml=False)
        item = _indicator_item(raster_path)

        add_to_map(item)

        layers = list(QgsProject.instance().mapLayers().values())
        self.assertEqual(len(layers), 1)
        self.assertNotEqual(layers[0].renderer().type(), "singlebandpseudocolor")

    @patch("geest.core.utilities.iface")
    def test_reusing_an_already_open_layer_still_reapplies_the_style(self, _mock_iface):
        """Clicking the tree node a second time must restore the GeoE3
        style even if something else (the user, a different tool) left
        the already-open layer showing a different renderer - the reuse
        path only reloaded the data before, it never touched styling."""
        raster_path = self._copy_raster(with_sidecar_qml=True)
        item = _indicator_item(raster_path)
        add_to_map(item)

        layer = next(iter(QgsProject.instance().mapLayers().values()))
        layer.setRenderer(QgsSingleBandGrayRenderer(layer.dataProvider(), 1))
        self.assertEqual(layer.renderer().type(), "singlebandgray")

        add_to_map(item)

        layers = list(QgsProject.instance().mapLayers().values())
        self.assertEqual(len(layers), 1, "the second click must reuse the layer, not add a duplicate")
        self.assertEqual(layers[0].renderer().type(), "singlebandpseudocolor")

    @patch("geest.core.utilities.iface")
    def test_a_dangling_tree_node_does_not_crash_the_existing_layer_search(self, _mock_iface):
        """Regression test for a real crash: a tree node whose own layer
        has been removed from the project (e.g. by a mask-mode change
        invalidating a stale result) without the leftover node itself
        being pruned left child.layer() returning None - calling
        .source() on that crashed Run Item outright with 'NoneType'
        object has no attribute 'source' (worldbank/GeoE3 issue #541).
        """
        raster_path = self._copy_raster(with_sidecar_qml=True)
        item = _indicator_item(raster_path)

        root = QgsProject.instance().layerTreeRoot()
        geoe3_group = root.insertGroup(0, "GeoE3")
        dim_group = geoe3_group.addGroup("Dimension")
        fac_group = dim_group.addGroup("Factor")
        # A node referencing a layer id the project never registered -
        # the same shape a leftover/unsynced tree entry has in practice.
        fac_group.addChildNode(QgsLayerTreeLayer("missing-layer-id", "Stale Indicator"))

        add_to_map(item)

        layers = list(QgsProject.instance().mapLayers().values())
        self.assertEqual(len(layers), 1)
        self.assertEqual(layers[0].renderer().type(), "singlebandpseudocolor")


if __name__ == "__main__":
    unittest.main()
