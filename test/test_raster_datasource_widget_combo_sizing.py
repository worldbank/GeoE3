# -*- coding: utf-8 -*-
"""Regression test: the raster layer combo box must expand to fill
available space, not sit capped at a fixed width with a large empty
gap after it.

A prior fix (worldbank/GeoE3 commit d9b0d7f3) stopped the source link
label from greedily consuming all extra space in the row, but capped
the combo box itself at 420px instead of making IT the element that
grows - leaving that space unclaimed by anything (worldbank/GeoE3
field report, 2026-12-02).
"""
import unittest

from qgis.PyQt.QtWidgets import QSizePolicy

from geest.gui.widgets.datasource_widgets.raster_datasource_widget import RasterDataSourceWidget


class TestRasterLayerComboExpandsToFillSpace(unittest.TestCase):
    def test_combo_has_expanding_horizontal_size_policy(self):
        widget = RasterDataSourceWidget(widget_key="environmental_hazards", attributes={})

        self.assertEqual(
            widget.raster_layer_combo.sizePolicy().horizontalPolicy(),
            QSizePolicy.Policy.Expanding,
        )

    def test_combo_has_no_maximum_width_cap(self):
        widget = RasterDataSourceWidget(widget_key="environmental_hazards", attributes={})

        # QWIDGETSIZE_MAX is Qt's "no limit set" sentinel.
        self.assertGreaterEqual(widget.raster_layer_combo.maximumWidth(), 16777215)

    def test_combo_is_added_with_a_stretch_factor(self):
        widget = RasterDataSourceWidget(widget_key="environmental_hazards", attributes={})

        index = widget.layout.indexOf(widget.raster_layer_combo)
        self.assertGreater(widget.layout.stretch(index), 0)


if __name__ == "__main__":
    unittest.main()
