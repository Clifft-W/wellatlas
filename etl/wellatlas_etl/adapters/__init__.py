"""Adapter registry: maps a registry `adapter.type` to a reader function.

Every reader yields `Well` objects. To add a new source type, write a module
with `read_layer(region, source, cfg)` and register it here.
"""
from . import ab_st37, arcgis, csv_points, overpass, shapefile, socrata, tx_rrc, wfs, xlsx_points

READERS = {
    "arcgis": arcgis.read_layer,
    "csv": csv_points.read_layer,
    "shapefile": shapefile.read_layer,
    "ab_st37": ab_st37.read_layer,
    "tx_rrc": tx_rrc.read_layer,
    "wfs": wfs.read_layer,
    "socrata": socrata.read_layer,
    "xlsx": xlsx_points.read_layer,
    "overpass": overpass.read_layer,
}
