# -*- coding: utf-8 -*-
"""
Compatibilite QGIS 3 (Qt5) / QGIS 4 (Qt6).

Qt6 n'expose les enumerations que sous leur nom complet
(Qt.ItemDataRole.UserRole). Le code du plugin les ecrit toujours ainsi, ce que
PyQt5 accepte aussi ; il ne reste ici que ce qui a change de place cote QGIS.
"""

from qgis.core import Qgis, QgsWkbTypes
from qgis.gui import QgsRubberBand


def _first(*getters):
    for getter in getters:
        try:
            return getter()
        except AttributeError:
            continue
    raise AttributeError("enumeration introuvable")


INFO = _first(lambda: Qgis.MessageLevel.Info, lambda: Qgis.Info)
WARNING = _first(lambda: Qgis.MessageLevel.Warning, lambda: Qgis.Warning)
CRITICAL = _first(lambda: Qgis.MessageLevel.Critical, lambda: Qgis.Critical)
SUCCESS = _first(lambda: Qgis.MessageLevel.Success, lambda: Qgis.Success)

POLYGON_GEOMETRY = _first(lambda: Qgis.GeometryType.Polygon,
                          lambda: QgsWkbTypes.PolygonGeometry)
LINE_GEOMETRY = _first(lambda: Qgis.GeometryType.Line,
                       lambda: QgsWkbTypes.LineGeometry)
POINT_GEOMETRY = _first(lambda: Qgis.GeometryType.Point,
                        lambda: QgsWkbTypes.PointGeometry)

ICON_CIRCLE = _first(lambda: QgsRubberBand.IconType.ICON_CIRCLE,
                     lambda: QgsRubberBand.ICON_CIRCLE)
ICON_CROSS = _first(lambda: QgsRubberBand.IconType.ICON_CROSS,
                    lambda: QgsRubberBand.ICON_CROSS)
