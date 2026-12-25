# -*- coding: utf-8 -*-
"""
Les objets manipules par le plugin : un document (photo aerienne ou carte
ancienne) et la mission ou la serie dont il fait partie.

Aucune dependance a QGIS ni a GDAL : ces objets se serialisent en JSON pour
les selections enregistrees.
"""

import math

PHOTO = "pva"
CARD = "cartes_anciennes"

_COLOURS = {"P": u"noir et blanc", "C": u"couleur", "IRC": u"infrarouge couleur",
            "IR": u"infrarouge"}
_SUPPORTS = {"Ag": u"argentique", "Nu": u"numérique"}


def colour_label(code):
    return _COLOURS.get(code, code or u"")


def support_label(code):
    return _SUPPORTS.get(code, code or u"")


class Collection(object):
    """Une mission aerienne, ou une serie cartographique."""

    FIELDS = ("kind", "ident", "name", "scale", "colour", "support", "oblique",
              "date_min", "date_max")

    def __init__(self, kind, ident, name=u"", scale=None, colour=u"",
                 support=u"", oblique=False, date_min=u"", date_max=u""):
        self.kind = kind
        self.ident = ident
        self.name = name or ident
        self.scale = scale
        self.colour = colour
        self.support = support
        self.oblique = bool(oblique)
        self.date_min = date_min
        self.date_max = date_max
        self.items = []

    @property
    def digital(self):
        return self.support == "Nu"

    def years(self):
        years = sorted({i.year for i in self.items if i.year})
        if not years:
            return u"?"
        if years[0] == years[-1]:
            return str(years[0])
        return u"%s–%s" % (years[0], years[-1])

    def scale_label(self):
        """Pour les prises de vue numeriques, le service donne la taille du
        pixel au sol en centimetres a la place du denominateur d'echelle."""
        if not self.scale:
            return u""
        if self.kind == PHOTO and self.digital:
            return u"pixel %d cm" % self.scale
        return u"1/%s" % "{:,}".format(int(self.scale)).replace(",", u" ")

    def details(self):
        parts = [self.scale_label(), colour_label(self.colour),
                 support_label(self.support)]
        if self.oblique:
            parts.append(u"oblique")
        return u" · ".join(p for p in parts if p)


class Item(object):
    """Un cliche ou une feuille de carte."""

    FIELDS = ("kind", "ident", "dataset", "date", "title", "number",
              "orientation", "x", "y", "ring", "scale", "colour", "support",
              "oblique", "series")

    def __init__(self, kind, ident, dataset, date=u"", title=u"", number=None,
                 orientation=None, x=None, y=None, ring=None, scale=None,
                 colour=u"", support=u"", oblique=False, series=u""):
        self.kind = kind
        self.ident = ident
        self.dataset = dataset
        self.date = (date or u"").rstrip("Zz")
        self.title = title
        self.number = number
        self.orientation = orientation
        self.x = x                      # centre, EPSG:3857
        self.y = y
        self.ring = ring or []          # emprise, EPSG:3857
        self.scale = scale
        self.colour = colour
        self.support = support
        self.oblique = bool(oblique)
        self.series = series

    @property
    def key(self):
        return u"%s/%s/%s" % (self.kind, self.dataset, self.ident)

    @property
    def is_photo(self):
        return self.kind == PHOTO

    @property
    def year(self):
        text = self.date[:4]
        return int(text) if text.isdigit() else None

    @property
    def digital(self):
        return self.support == "Nu"

    def label(self):
        if self.is_photo:
            return u"Cliché %s" % (self.number if self.number is not None
                                   else self.ident[-6:])
        return (self.title or self.ident).strip()

    def lonlat(self):
        if self.x is None or self.y is None:
            return None
        lon = self.x / 20037508.342789244 * 180.0
        lat = math.degrees(2 * math.atan(math.exp(self.y / 6378137.0))) - 90.0
        return lon, lat

    def north_angle(self):
        """
        Position du nord sur le scan, en degres depuis le haut, sens horaire.
        Tourner l'image de l'oppose met le nord en haut ; c'est la convention
        du site officiel (rotation de 180 - orientation).
        """
        if self.orientation is None:
            return None
        return (float(self.orientation)) % 360.0 - 180.0

    def to_dict(self):
        return {name: getattr(self, name) for name in self.FIELDS}

    @classmethod
    def from_dict(cls, data):
        return cls(**{k: data[k] for k in cls.FIELDS if k in data})

    def file_stem(self):
        keep = "-_."
        return "".join(c if c.isalnum() or c in keep else "_" for c in self.ident)


def collections_from(items):
    """
    Regroupe des documents deja decrits en missions ou series, dans leur ordre
    d'arrivee : l'inverse de ce que fait une couche de resultats.
    """
    by_dataset = {}
    for item in items:
        by_dataset.setdefault(item.dataset, []).append(item)
    collections = []
    for ident, members in by_dataset.items():
        first = members[0]
        col = Collection(first.kind, ident,
                         name=ident if first.is_photo else (first.series or ident),
                         scale=first.scale, colour=first.colour,
                         support=first.support, oblique=first.oblique,
                         date_min=first.date, date_max=members[-1].date)
        col.items = members
        collections.append(col)
    return collections
