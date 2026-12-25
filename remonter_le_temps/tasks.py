# -*- coding: utf-8 -*-
"""Travaux en arriere-plan : une tache generique et le chargement des vignettes."""

import hashlib
import os
import traceback

import numpy as np
from osgeo import gdal
from qgis.core import QgsTask
from qgis.PyQt.QtCore import pyqtSignal
from qgis.PyQt.QtGui import QImage

from . import ign_api, processing

THUMB_SIZE = 640


class WorkTask(QgsTask):
    """
    Execute work(reporter) hors du fil principal, puis appelle
    done(resultat, erreur, annule) dans le fil principal.
    """

    message = pyqtSignal(str)

    def __init__(self, title, work, done):
        super().__init__(title, QgsTask.Flag.CanCancel)
        self._work = work
        self._done = done
        self.result = None
        self.error = None
        self.details = u""

    def run(self):
        reporter = processing.Reporter(say=self.message.emit,
                                       progress=self.setProgress,
                                       canceled=self.isCanceled)
        try:
            self.result = self._work(reporter)
        except ign_api.Canceled:
            return False
        except Exception as exc:  # noqa: BLE001
            self.error = str(exc) or exc.__class__.__name__
            self.details = traceback.format_exc()
            return False
        return True

    def finished(self, ok):
        self._done(self.result, self.error, not ok and self.error is None)


def _cache_name(item):
    return hashlib.sha1(item.key.encode("utf-8")).hexdigest()[:20] + ".png"


def load_thumbnail(item, cache_dir):
    """Vignette (QImage, orientation du scan), prise dans le cache ou a distance."""
    path = os.path.join(cache_dir, _cache_name(item))
    if os.path.exists(path):
        image = QImage(path)
        if not image.isNull():
            return image
    with ign_api.gdal_http():
        ds = gdal.Open(ign_api.vsicurl_path(item))
        w, h = ds.RasterXSize, ds.RasterYSize
        ratio = THUMB_SIZE / float(max(w, h))
        ow, oh = max(1, int(w * ratio)), max(1, int(h * ratio))
        count = 3 if ds.RasterCount >= 3 else 1
        arrays = [ds.GetRasterBand(i + 1).ReadAsArray(buf_xsize=ow,
                                                      buf_ysize=oh)
                  for i in range(count)]
        ds = None
    if count == 1:
        data = np.ascontiguousarray(arrays[0], dtype=np.uint8)
        fmt, step = QImage.Format.Format_Grayscale8, ow
    else:
        data = np.ascontiguousarray(np.dstack(arrays), dtype=np.uint8)
        fmt, step = QImage.Format.Format_RGB888, ow * 3
    image = QImage(data.tobytes(), ow, oh, step, fmt).copy()
    os.makedirs(cache_dir, exist_ok=True)
    image.save(path, "PNG")
    return image


class ThumbTask(QgsTask):
    """Charge les vignettes une par une, pour menager le service."""

    ready = pyqtSignal(str, QImage)
    failed = pyqtSignal(str)

    def __init__(self, items, cache_dir):
        super().__init__(u"Vignettes IGN", QgsTask.Flag.CanCancel)
        self._items = list(items)
        self._cache = cache_dir

    def run(self):
        errors = 0
        for i, item in enumerate(self._items):
            if self.isCanceled():
                return False
            try:
                self.ready.emit(item.key, load_thumbnail(item, self._cache))
                errors = 0
            except Exception:  # noqa: BLE001
                errors += 1
                self.failed.emit(item.key)
                if errors >= 5:      # service indisponible : inutile d'insister
                    return False
            self.setProgress(100.0 * (i + 1) / len(self._items))
        return True
