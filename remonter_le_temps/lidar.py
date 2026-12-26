# -*- coding: utf-8 -*-
"""
Altitudes du LiDAR HD de l'IGN : sol (MNT) et hauteur au-dessus du sol (MNH).
"""

import numpy as np
from osgeo import gdal

from . import ign_api

_LAYER = "IGNF_LIDAR-HD_%s_ELEVATION.ELEVATIONGRIDCOVERAGE.LAMB93"


def _read(layer, grid, dest):
    ign_api._fetch_grid(_LAYER % layer, grid.bounds(), "EPSG:2154", grid.w, grid.h,
                        dest, "image/geotiff")
    ds = gdal.Open(dest)
    values = ds.GetRasterBand(1).ReadAsArray().astype(np.float32)
    gt = ds.GetGeoTransform()
    ds = None
    return values, gt


def fetch(grid, mnt_path, mnh_path):
    """
    (mnt, geotransform, mnh) sur la grille, ou None si le LiDAR HD ne couvre pas
    au moins les 95 % de la zone.
    """
    mnt, gt = _read("MNT", grid, mnt_path)
    valid = np.isfinite(mnt) & (mnt > -500) & (mnt < 5000) & (mnt != 0)
    if valid.mean() < 0.95:
        return None
    if not valid.all():
        mnt[~valid] = np.median(mnt[valid])
    mnh, _gt = _read("MNH", grid, mnh_path)
    mnh[~np.isfinite(mnh) | (mnh < 0) | (mnh > 500)] = 0
    return mnt, gt, mnh
