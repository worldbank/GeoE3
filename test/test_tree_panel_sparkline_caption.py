# -*- coding: utf-8 -*-
"""Regression test for TreePanel._on_sparkline_requested()'s caption text.

TreePanel is a heavy QWidget that needs a loaded .ui file to construct,
so this calls the unbound method against a lightweight MagicMock
stand-in, matching the pattern in test_tree_panel_road_network.py.

The "aggregate" stop is one row per subnational zone (a vector layer's
own "_majority" field), not one row per study_area_grid cell like
every other stop - captioning it "N grid cells scored" regardless made
a single-zone project's genuinely correct "1 zone" read as a drastic
undercount next to the ~32k grid cells every other stop reports
(worldbank/GeoE3 field report, 2026-12-02).
"""
import unittest
from unittest.mock import MagicMock, patch

import numpy

from geest.gui.panels.tree_panel import TreePanel


class TestSparklineCaption(unittest.TestCase):
    def setUp(self):
        self.panel = MagicMock()
        self.panel.working_directory = "/fake/working/dir"
        self.panel._current_item = MagicMock()

    def test_aggregate_stop_captions_zones_not_grid_cells(self):
        self.panel._sparkline_source_for_output.return_value = (numpy.array([3.0, 4.0]), "likert")

        TreePanel._on_sparkline_requested(self.panel, "aggregate")

        caption = self.panel.item_info_panel.set_sparkline_data.call_args[0][2]
        self.assertEqual(caption, "2 zones scored")

    def test_single_zone_is_singular_not_plural(self):
        self.panel._sparkline_source_for_output.return_value = (numpy.array([3.0]), "likert")

        TreePanel._on_sparkline_requested(self.panel, "aggregate")

        caption = self.panel.item_info_panel.set_sparkline_data.call_args[0][2]
        self.assertEqual(caption, "1 zone scored")

    def test_no_zones_yet_message_says_zones_not_cells(self):
        self.panel._sparkline_source_for_output.return_value = (numpy.array([]), "likert")

        TreePanel._on_sparkline_requested(self.panel, "aggregate")

        self.panel.item_info_panel.set_sparkline_unavailable.assert_called_once_with("No scored zones yet.")

    @patch("geest.gui.panels.tree_panel.sparkline_data.read_grid_column_values")
    def test_plain_indicator_stop_still_captions_grid_cells(self, mock_read_grid_column_values):
        mock_read_grid_column_values.return_value = numpy.array([1.0, 2.0, 3.0, 4.0, 5.0])

        TreePanel._on_sparkline_requested(self.panel, "")

        caption = self.panel.item_info_panel.set_sparkline_data.call_args[0][2]
        self.assertEqual(caption, "5 grid cells scored")


if __name__ == "__main__":
    unittest.main()
