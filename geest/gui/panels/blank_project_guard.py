# -*- coding: utf-8 -*-
"""📦 Blank project guard module.

This module contains functionality for making sure a blank QGIS
project is open before an action - importing a country pack - that
would otherwise silently mix a different project's data into whatever
is already open.
"""

from qgis.core import QgsProject
from qgis.PyQt.QtWidgets import QFileDialog, QMessageBox, QWidget

from geest.utilities import log_message


def is_qgis_project_blank() -> bool:
    """Whether the currently open QGIS project is blank.

    Returns:
        True if QgsProject.instance() has no filename and no layers.
    """
    project = QgsProject.instance()
    return not project.fileName() and not project.mapLayers()


def _save_current_project_via_dialog(parent: QWidget) -> bool:
    """Save the current QGIS project, prompting for a path if it has none.

    Args:
        parent: Widget to parent the Save As dialog to.

    Returns:
        True if saved successfully, False if the user cancelled the Save
        As dialog or the write itself failed.
    """
    project = QgsProject.instance()
    path = project.fileName()
    if not path:
        path, _ = QFileDialog.getSaveFileName(parent, "Save Project As", "", "QGIS Project (*.qgz *.qgs)")
        if not path:
            return False
    if not project.write(path):
        QMessageBox.critical(parent, "Save failed", f"Could not save the current project to '{path}'.")
        return False
    return True


def ensure_blank_qgis_project(parent: QWidget) -> bool:
    """Make sure a blank QGIS project is open, prompting to save first if needed.

    Args:
        parent: Widget to parent the save/cancel dialogs to.

    Returns:
        True once a blank project is open and it's safe to proceed,
        False if the user cancelled, or a save attempt failed.
    """
    if is_qgis_project_blank():
        return True

    reply = QMessageBox.question(
        parent,
        "Save current project?",
        "This starts a new, blank QGIS project. Save your current project first?",
        QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
        QMessageBox.StandardButton.Save,
    )
    if reply == QMessageBox.StandardButton.Cancel:
        return False

    if reply == QMessageBox.StandardButton.Save and not _save_current_project_via_dialog(parent):
        return False

    # clear() emits `cleared`, which the dock also listens to in order to
    # reset itself to onboarding for an organic File > New - harmless here:
    # the caller (e.g. Import Country Pack) always sets its own panel/
    # working directory immediately afterwards, synchronously, before
    # anything repaints.
    QgsProject.instance().clear()
    log_message("Started a new, blank QGIS project.", tag="GeoE3")
    return True


def ensure_current_qgis_project_saved(parent: QWidget) -> bool:
    """Make sure unsaved changes in the current QGIS project aren't lost.

    Used before switching to a *different* existing QGIS project (as
    opposed to ensure_blank_qgis_project(), which is for starting a blank
    one) - the incoming project replaces the current one's content either
    way, so this only prompts when there are actual unsaved changes to lose.

    Args:
        parent: Widget to parent the save/cancel dialogs to.

    Returns:
        True once it's safe to proceed (no unsaved changes, changes were
        saved, or the user chose to discard them), False if the user
        cancelled or a save attempt failed.
    """
    if not QgsProject.instance().isDirty():
        return True

    reply = QMessageBox.question(
        parent,
        "Save current project?",
        "Switching to a different QGIS project. Save unsaved changes first?",
        QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
        QMessageBox.StandardButton.Save,
    )
    if reply == QMessageBox.StandardButton.Cancel:
        return False

    if reply == QMessageBox.StandardButton.Save:
        return _save_current_project_via_dialog(parent)

    return True
