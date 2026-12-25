# -*- coding: utf-8 -*-
"""Remonter le Temps - PVA IGN : plugin QGIS."""

import sys


class _NullStream(object):
    def write(self, _text):
        return 0

    def flush(self):
        pass


def classFactory(iface):
    # QGIS demarre sans console sous Windows : sys.stderr peut valoir None, et
    # la moindre ecriture d'avertissement leverait alors une erreur qui
    # masquerait le message reel.
    for name in ("stdout", "stderr"):
        if not hasattr(getattr(sys, name, None), "write"):
            setattr(sys, name, _NullStream())

    # numpy et GDAL ne sont importes qu'ici : si l'environnement Python est
    # incoherent, on charge une extension de repli qui explique le probleme
    # au lieu de laisser remonter une trace illisible.
    try:
        from .plugin import RltPlugin
        return RltPlugin(iface)
    except Exception:  # noqa: BLE001
        import traceback
        from .plugin_broken import BrokenPlugin
        return BrokenPlugin(iface, traceback.format_exc())
