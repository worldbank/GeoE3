# Troubleshooting

GeoE3 performs various checks things before it lets you load a project, run the
analysis, run incomplete indicators, or run a single
indicator.

- The project folder must be writable.
- The study area grid must have been properly prepared.
- The network layer must be configured.
- Each indicator my be properly configured and have its datasource set.

If a checks fail, you will see a message like the
ones below in the info panel at the bottom of the tree.

| Icon                                                                               | Looks like        | Situation                                                                                                | What it means                                                                                                                                         | What to do                                                                                                                                                                                                                                                       |
| ---------------------------------------------------------------------------------- | ----------------- | -------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| ![Working directory problem](images/icons/integrity-working-dir.svg){ width="20" } | Red circle, "W"   | **"The analysis folder at `/path/to/project` is not writable"** (or "no longer exists")                  | GeoE3 can't read or write your project's files - the folder was moved, deleted, or you no longer have permission to write to it.                      | Restore the folder, or re-open the project from its new location.                                                                                                                                                                                                |
| ![Grid incomplete](images/icons/integrity-grid-incomplete.svg){ width="20" }       | Red circle, "G"   | **"Your study area grid is not complete"**                                                               | The analysis grid covering your study area is empty, or missing cells for one or more of its areas - usually because grid generation was interrupted. | Re-run study area creation for this project.                                                                                                                                                                                                                     |
| ![Network layer missing](images/icons/integrity-network-layer.svg){ width="20" }   | Amber circle, "N" | **"Your network layer is not set. Click here to configure."**                                            | At least one indicator you're about to run needs a road network layer, and none is set (or the one that was set can no longer be found).              | Open the Network Layer panel and load or choose a network layer. This blocks the indicators that need a network layer.                                                                                                                                           |
| ![Model corrupted](images/icons/integrity-model-corrupt.svg){ width="20" }         | Red circle, "X"   | **"The data model for this study area is corrupted and no backup could be used to repair it"**           | `model.json` - the file holding your whole project's configuration - couldn't be read, and no usable backup was found either.                         | This is rare: GeoE3 keeps a backup (`model.json.bak`) of your configuration every time it saves. If you see this message, your project folder's `model.json` and `model.json.bak` are both unusable - restore either file from your own backups if you have one. |
| ![Model repaired](images/icons/integrity-model-repaired.svg){ width="20" }         | Green circle, "R" | **"The data model for this project was corrupted. We restored your last automatically-saved backup..."** | `model.json` couldn't be read, so GeoE3 restored it from `model.json.bak` - the copy it kept from your last successful save.                          | Check your indicator configuration - anything you changed _after_ that last save won't be in the restored copy. This is informational, not blocking: your project is usable again.                                                                               |

For single indicators issues you will see a QGIS message bar reading
**"'&lt;Indicator&gt;' was skipped. Configure its data source and run it
again"**, and that indicator's status icon in the tree will show the
ordinary red "Workflow failed" icon (red circle, "!" - see [The
Interface](training/interface.md)). Only that indicator is skipped - the rest of
the run should continue normally.

!!! note
We differentiate between whether GeoE3 can run at all and whether
an indicator is _configured_. A healthy project can still
show indicators as "Not yet configured" or "Disabled" in the tree;
see [The Interface](training/interface.md) for those status icons.
