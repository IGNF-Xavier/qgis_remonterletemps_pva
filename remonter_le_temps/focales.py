# -*- coding: utf-8 -*-
"""
Focale de la chambre, par mission.

Les services de la Geoplateforme ne publient que l'echelle. L'IGN diffuse la
focale de chaque mission avec Pompei ; l'extension en embarque une copie
(data/focales.csv.gz, construite par scripts/build_focales.py).
"""

import csv
import gzip
import io
import os

# version de la table embarquee (voir data/LISEZMOI.txt)
VERSION = u"e9a77be4416e du 19 février 2026"

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "data", "focales.csv.gz")
_table = None


class Mission(object):
    def __init__(self, focal, ground_pixel, pitch):
        self.focal = focal                  # m
        self.ground_pixel = ground_pixel    # m, ou 0
        self.pitch = pitch                  # m sur le film, ou 0

    def flight_height(self, scale=None):
        """Hauteur de vol nominale au-dessus du sol (m), ou None."""
        if self.ground_pixel and self.pitch:
            return self.ground_pixel / self.pitch * self.focal
        return scale * self.focal if scale else None


def _load():
    table = {}
    try:
        with gzip.open(_PATH, "rb") as raw:
            reader = csv.reader(io.TextIOWrapper(raw, encoding="utf-8"),
                                delimiter=";")
            next(reader)
            for name, focal, ground, pitch in reader:
                table[name] = (float(focal) / 1000.0, float(ground),
                               float(pitch) / 1000.0)
    except (OSError, ValueError, StopIteration):
        return {}                   # sans la table, la focale sera estimee
    return table


def lookup(series):
    """series : code de mission IGN (« 1965_CDP 5278_P_8000 »). Mission ou None."""
    global _table
    if _table is None:
        _table = _load()
    found = _table.get((series or u"").strip())
    return Mission(*found) if found else None
