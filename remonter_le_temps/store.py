# -*- coding: utf-8 -*-
"""
Selections enregistrees (rangees en dossiers), documents deja consultes, et
exports : GeoPackage et jeu de donnees pour Pompei.
"""

import json
import os

from osgeo import ogr
from qgis.core import QgsSettings

from . import georef
from .catalog import Item

PREFIX = "remonter_le_temps/"
DEFAULT_FOLDER = u"Ma sélection"
MAX_VIEWED = 5000


def french_number(value):
    """209.94 -> « 209,94 »."""
    return (u"%g" % round(value, 2)).replace(u".", u",") if value else u"–"


class Store(object):

    def __init__(self, settings=None):
        self.settings = settings or QgsSettings()
        self.folders = {}
        self.viewed = []
        self.readings = {}      # cliche -> ce qui a ete releve (focale...)
        self.forced = {}        # cliche -> focale imposee (mm)
        self._load()

    # -- persistance ------------------------------------------------------
    def _read(self, key, default):
        try:
            return json.loads(self.settings.value(PREFIX + key, "") or "") or default
        except (TypeError, ValueError):
            return default

    def _load(self):
        for name, entries in self._read("selections", {}).items():
            items = []
            for data in entries:
                try:
                    items.append(Item.from_dict(data))
                except TypeError:
                    continue
            self.folders[name] = items
        if not self.folders:
            self.folders[DEFAULT_FOLDER] = []
        self.viewed = self._read("viewed", [])
        self.readings = self._read("readings", {})
        self.forced = self._read("forced", {})
        self._viewed_set = set(self.viewed)

    def save(self):
        data = {name: [i.to_dict() for i in items]
                for name, items in self.folders.items()}
        self.settings.setValue(PREFIX + "selections", json.dumps(data))
        self.settings.setValue(PREFIX + "viewed", json.dumps(self.viewed))

    # -- releves sur les cliches ------------------------------------------
    def set_readings(self, readings):
        """readings : {identifiant du cliche: releve}."""
        if readings:
            self.readings.update(readings)
            self.settings.setValue(PREFIX + "readings",
                                   json.dumps(self.readings))

    def set_forced(self, ident, value):
        """La focale (mm) que la personne impose a ce cliche ; None : aucune."""
        if value:
            self.forced[ident] = value
        else:
            self.forced.pop(ident, None)
        self.settings.setValue(PREFIX + "forced", json.dumps(self.forced))

    def to_check(self, ident):
        """La focale du film contredit-elle la table, sans choix fait ?"""
        record = self.readings.get(ident) or {}
        return (ident not in self.forced
                and (record.get("source") or u"").endswith(u"discordant"))

    def focal_text(self, ident):
        """Phrase courte sur la focale d'un cliche, ou u""."""
        record = self.readings.get(ident) or {}
        source = record.get("source") or u""
        forced = self.forced.get(ident)
        if forced:
            done = (source == u"imposée"
                    and abs((record.get("focale") or 0) - forced) < 0.005)
            return (u"focale %s mm, imposée" if done else
                    u"focale %s mm imposée : à recalculer") % french_number(forced)
        if not record.get("focale"):
            return u""
        value = french_number(record["focale"])
        film, table = record.get("focale_film"), record.get("focale_pompei")
        if self.to_check(ident):
            return (u"⚠ focale à vérifier : film %s, Pompéi %s"
                    % (french_number(film), french_number(table)))
        if source == u"film":
            return u"focale %s mm, lue sur le film" % value
        if source == u"Pompéi":
            return u"focale %s mm (Pompéi)" % value
        if source == u"imposée":        # le choix a ete retire depuis
            return u"focale %s mm au dernier calcul" % value
        return u"focale %s mm, estimée" % value

    # -- dossiers ---------------------------------------------------------
    def names(self):
        return sorted(self.folders)

    def items(self, folder):
        return self.folders.get(folder, [])

    def add(self, folder, items):
        target = self.folders.setdefault(folder, [])
        present = {i.key for i in target}
        added = 0
        for item in items:
            if item.key not in present:
                target.append(item)
                present.add(item.key)
                added += 1
        if added:
            self.save()
        return added

    def remove(self, folder, keys):
        self.folders[folder] = [i for i in self.items(folder)
                                if i.key not in keys]
        self.save()

    def create(self, name):
        name = name.strip()
        if name and name not in self.folders:
            self.folders[name] = []
            self.save()
        return name

    def rename(self, old, new):
        new = new.strip()
        if old in self.folders and new and new not in self.folders:
            self.folders[new] = self.folders.pop(old)
            self.save()
            return new
        return old

    def delete(self, name):
        self.folders.pop(name, None)
        if not self.folders:
            self.folders[DEFAULT_FOLDER] = []
        self.save()

    def selected_keys(self):
        return {i.key for items in self.folders.values() for i in items}

    # -- consultes --------------------------------------------------------
    def mark_viewed(self, item):
        if item.key in self._viewed_set:
            return
        self.viewed.append(item.key)
        del self.viewed[:-MAX_VIEWED]
        self._viewed_set = set(self.viewed)
        self.settings.setValue(PREFIX + "viewed", json.dumps(self.viewed))

    def is_viewed(self, item):
        return item.key in self._viewed_set


# --------------------------------------------------------------------------
# exports
# --------------------------------------------------------------------------
def export_geopackage(items, path):
    """Emprises et attributs des documents, en Lambert 93 ou Web Mercator."""
    driver = ogr.GetDriverByName("GPKG")
    if os.path.exists(path):
        driver.DeleteDataSource(path)
    ds = driver.CreateDataSource(path)
    layer = ds.CreateLayer("selection", georef.spatial_ref("EPSG:3857"),
                           ogr.wkbPolygon)
    fields = (("famille", ogr.OFTString), ("serie", ogr.OFTString),
              ("identifiant", ogr.OFTString), ("libelle", ogr.OFTString),
              ("date", ogr.OFTString), ("echelle", ogr.OFTInteger),
              ("orientation", ogr.OFTReal))
    for name, kind in fields:
        layer.CreateField(ogr.FieldDefn(name, kind))
    for item in items:
        if len(item.ring) < 4:
            continue
        ring = ogr.Geometry(ogr.wkbLinearRing)
        for x, y in item.ring:
            ring.AddPoint_2D(float(x), float(y))
        ring.CloseRings()
        polygon = ogr.Geometry(ogr.wkbPolygon)
        polygon.AddGeometry(ring)
        feature = ogr.Feature(layer.GetLayerDefn())
        values = (item.kind, item.dataset, item.ident, item.label(), item.date,
                  item.scale, item.orientation)
        for (name, _kind), value in zip(fields, values):
            if value is not None:
                feature.SetField(name, value)
        feature.SetGeometry(polygon)
        layer.CreateFeature(feature)
    ds = None
    return path


def export_pompei(items, folder):
    """
    Un fichier de selection par mission, au format attendu par
    pompei/scripts/get_images.py (colonne `id` = "image.<identifiant>",
    geometries en EPSG:3857), et les commandes a lancer.
    Retourne la liste des missions exportees.
    """
    os.makedirs(folder, exist_ok=True)
    missions = {}
    for item in items:
        if item.is_photo and len(item.ring) >= 4:
            missions.setdefault(item.dataset, []).append(item)
    commands = [
        u"# Pompéi (IGN) : https://github.com/IGNF/Pompei",
        u"# Traitement photogrammétrique complet, à exécuter dans le conteneur "
        u"Docker de Pompéi.",
        u"# Une commande par mission, depuis le dossier pompei/ :",
        u"",
    ]
    for dataset, members in sorted(missions.items()):
        name = "".join(c if c.isalnum() or c in "-_" else "_" for c in dataset)
        collection = {
            "type": "FeatureCollection",
            "crs": {"type": "name",
                    "properties": {"name": "urn:ogc:def:crs:EPSG::3857"}},
            "features": [{
                "type": "Feature",
                "properties": {"id": "image." + i.ident,
                               "dataset_identifier": i.dataset,
                               "date_cliche": i.date,
                               "numero_image": i.number},
                "geometry": {"type": "Polygon",
                             "coordinates": [[[x, y] for x, y in i.ring]]},
            } for i in members],
        }
        filename = "selection_%s.geojson" % name
        with open(os.path.join(folder, filename), "w", encoding="utf-8") as fh:
            json.dump(collection, fh)
        lon, lat = members[0].lonlat()
        commands.append(
            u'python scripts/get_images.py --selection %s --id "%s" --epsg %d '
            u'--outdir chantier_%s'
            % (filename, dataset, georef.metric_epsg(lon, lat), name))
        if len(members) < 2:
            commands.append(u"# attention : un seul cliché, Pompéi a besoin de "
                            u"clichés qui se recouvrent")
    with open(os.path.join(folder, "commandes_pompei.txt"), "w",
              encoding="utf-8") as fh:
        fh.write(u"\n".join(commands) + u"\n")
    return sorted(missions)
