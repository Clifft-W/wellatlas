"""Adapter registry: maps a registry `adapter.type` to a reader function.

Every reader yields `Well` objects. To add a new source type, write a module
with `read_layer(region, source, cfg)` and register it here.
"""
from . import arcgis, csv_points, shapefile

READERS = {
    "arcgis": arcgis.read_layer,
    "csv": csv_points.read_layer,
    "shapefile": shapefile.read_layer,
}
