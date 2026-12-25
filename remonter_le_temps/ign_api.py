# -*- coding: utf-8 -*-
"""
Acces aux services publics de la Geoplateforme IGN, les memes que ceux du site
remonterletemps.ign.fr :

  * WFS   pva:dataset, pva:image, cartes_anciennes:dataset, cartes_anciennes:image
  * scans https://data.geopf.fr/telechargement/download/<famille>/<serie>/<nom>.tif
          (GeoTIFF optimises pour le nuage : on peut en lire une vue reduite
          sans telecharger le fichier)
  * geocodage, ortho actuelle et MNT (WMS-raster)

Les geometries sont manipulees en EPSG:3857.
"""

import contextlib
import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from .catalog import CARD, PHOTO, Collection, Item

WFS_URL = "https://data.geopf.fr/wfs/ows"
FILE_URL = "https://data.geopf.fr/telechargement/download/{kind}/{ds}/{name}.tif"
# meme fichier, point d'entree prevu pour la lecture par morceaux
CHUNK_URL = "https://data.geopf.fr/chunk/telechargement/download/{kind}/{ds}/{name}.tif"
WMS_URL = "https://data.geopf.fr/wms-r/wms"
GEOCODE_URL = "https://data.geopf.fr/geocodage/completion"

LAYER_ORTHO = "ORTHOIMAGERY.ORTHOPHOTOS"
LAYER_MNT = "ELEVATION.ELEVATIONGRIDCOVERAGE.HIGHRES"

PAGE_SIZE = 5000
MAX_ITEMS = 30000
USER_AGENT = "QGIS-RemonterLeTemps"

R_EARTH = 6378137.0
HALF_WORLD = math.pi * R_EARTH


class IgnError(Exception):
    pass


class Canceled(Exception):
    pass


# --------------------------------------------------------------------------
# bas niveau
# --------------------------------------------------------------------------
def _open(url, timeout=120, tries=4):
    """Ouvre une URL, en patientant si le service demande de ralentir."""
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code not in (429, 500, 502, 503, 504):
                break
        except Exception as exc:  # noqa: BLE001
            last = exc
        if attempt < tries - 1:
            time.sleep(1.5 * (attempt + 1))
    if getattr(last, "code", None) == 404:
        raise IgnError(u"Fichier introuvable sur le service IGN.")
    raise IgnError(u"Service IGN injoignable (%s)" % last)


def _get_json(url):
    with _open(url) as resp:
        raw = resp.read()
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError:
        text = raw[:300].decode("utf-8", "replace")
        raise IgnError(u"Réponse inattendue du service : %s" % text)


def wfs(typename, cql, properties=None, is_canceled=None):
    """Toutes les entites repondant au filtre, page par page."""
    features = []
    start = 0
    while True:
        if is_canceled and is_canceled():
            raise Canceled()
        params = {
            "service": "WFS", "version": "2.0.0", "request": "GetFeature",
            "typename": typename, "outputFormat": "application/json",
            "srsname": "EPSG:3857", "cql_filter": cql,
            "count": PAGE_SIZE, "startIndex": start,
        }
        if properties:
            params["propertyName"] = ",".join(properties)
        data = _get_json(WFS_URL + "?" + urllib.parse.urlencode(params))
        page = data.get("features", [])
        features.extend(page)
        total = data.get("totalFeatures")
        if isinstance(total, int) and total > MAX_ITEMS:
            raise IgnError(u"%d documents dans cette zone : réduisez le rayon "
                           u"ou la période." % total)
        if len(page) < PAGE_SIZE:
            return features
        start += PAGE_SIZE


def _quote(value):
    return "'%s'" % str(value).replace("'", "''")


def _in(column, values):
    return "%s IN (%s)" % (column, ",".join(_quote(v) for v in values))


def _chunks(values, size=80):
    values = list(values)
    for i in range(0, len(values), size):
        yield values[i:i + size]


# --------------------------------------------------------------------------
# geometrie
# --------------------------------------------------------------------------
def to_mercator(lon, lat):
    lat = max(-85.0, min(85.0, lat))
    return (math.radians(lon) * R_EARTH,
            math.log(math.tan(math.pi / 4 + math.radians(lat) / 2)) * R_EARTH)


def circle_ring(lon, lat, radius_m, segments=48):
    """Cercle de rayon terrain `radius_m`, en EPSG:3857."""
    x, y = to_mercator(lon, lat)
    r = radius_m / math.cos(math.radians(lat))
    ring = [(x + r * math.cos(2 * math.pi * i / segments),
             y + r * math.sin(2 * math.pi * i / segments))
            for i in range(segments)]
    return ring + [ring[0]]


def polygon_wkt(ring):
    return "POLYGON((%s))" % ",".join("%.1f %.1f" % (p[0], p[1]) for p in ring)


def _outer_ring(geometry):
    if not geometry:
        return []
    coords = geometry.get("coordinates") or []
    if geometry.get("type") == "MultiPolygon":
        coords = coords[0] if coords else []
    return [(c[0], c[1]) for c in coords[0]] if coords else []


# --------------------------------------------------------------------------
# recherche
# --------------------------------------------------------------------------
def _photo_item(feature):
    p = feature.get("properties", {})
    return Item(PHOTO, p.get("image_identifier"), p.get("dataset_identifier"),
                date=p.get("date_cliche"), number=p.get("numero_image"),
                orientation=p.get("orientation"), x=p.get("x"), y=p.get("y"),
                ring=_outer_ring(feature.get("geometry")))


def _describe_photos(items, is_canceled=None):
    """Regroupe les cliches par mission et leur recopie ses caracteristiques."""
    by_id = {}
    for item in items:
        by_id.setdefault(item.dataset, []).append(item)
    meta = {}
    props = ("dataset_identifier", "resolution", "couleur", "support",
             "oblique", "date_mission", "dataset_idta")
    for chunk in _chunks(sorted(by_id)):
        for f in wfs("pva:dataset", _in("dataset_identifier", chunk), props,
                     is_canceled):
            meta[f["properties"]["dataset_identifier"]] = f["properties"]
    collections = []
    for ident, members in by_id.items():
        m = meta.get(ident, {})
        col = Collection(PHOTO, ident, name=ident, scale=m.get("resolution"),
                         colour=m.get("couleur") or u"",
                         support=m.get("support") or u"",
                         oblique=m.get("oblique"))
        for item in members:
            item.scale, item.colour = col.scale, col.colour
            item.support, item.oblique = col.support, col.oblique
            item.series = m.get("dataset_idta") or ident
        members.sort(key=lambda i: (i.date, i.number or 0, i.ident))
        col.items = members
        col.date_min = members[0].date
        col.date_max = members[-1].date
        collections.append(col)
    collections.sort(key=lambda c: (c.date_min, c.ident))
    return collections


def search_photos(ring, year_min=None, year_max=None, is_canceled=None):
    cql = "INTERSECTS(geom,%s)" % polygon_wkt(ring)
    if year_min:
        cql += " AND date_cliche>='%04d-01-01'" % year_min
    if year_max:
        cql += " AND date_cliche<='%04d-12-31'" % year_max
    items = [_photo_item(f) for f in wfs("pva:image", cql,
                                         is_canceled=is_canceled)]
    return _describe_photos(items, is_canceled)


def neighbours(item, is_canceled=None):
    """Cliches de la meme mission qui recouvrent celui-ci (couples stereo)."""
    cql = "INTERSECTS(geom,%s) AND dataset_identifier=%s" % (
        polygon_wkt(item.ring), _quote(item.dataset))
    items = [_photo_item(f) for f in wfs("pva:image", cql,
                                         is_canceled=is_canceled)]
    items = [i for i in items if i.ident != item.ident]
    return _describe_photos(items, is_canceled)


def search_cards(ring, year_min=None, year_max=None, is_canceled=None):
    cql = "INTERSECTS(geometry,%s)" % polygon_wkt(ring)
    items = []
    for f in wfs("cartes_anciennes:image", cql, is_canceled=is_canceled):
        p = f.get("properties", {})
        item = Item(CARD, p.get("image_identifier"), p.get("dataset_identifier"),
                    date=str(p.get("date") or u""), title=p.get("titre") or u"",
                    x=p.get("x"), y=p.get("y"),
                    ring=_outer_ring(f.get("geometry")))
        if item.year:
            if year_min and item.year < year_min:
                continue
            if year_max and item.year > year_max:
                continue
        items.append(item)

    by_id = {}
    for item in items:
        by_id.setdefault(item.dataset, []).append(item)
    meta = {}
    for chunk in _chunks(sorted(by_id)):
        for f in wfs("cartes_anciennes:dataset",
                     _in("dataset_identifier", chunk),
                     ("dataset_identifier", "nom", "echelle"), is_canceled):
            meta[f["properties"]["dataset_identifier"]] = f["properties"]
    collections = []
    for ident, members in by_id.items():
        m = meta.get(ident, {})
        col = Collection(CARD, ident, name=m.get("nom") or ident,
                         scale=m.get("echelle"))
        members.sort(key=lambda i: (i.date, i.label()))
        for item in members:
            item.scale = col.scale
            item.series = col.name
        col.items = members
        col.date_min = members[0].date
        col.date_max = members[-1].date
        collections.append(col)
    collections.sort(key=lambda c: (c.date_min, c.name))
    return collections


def geocode(text, limit=8):
    """[(libelle, lon, lat)] pour un nom de lieu ou une adresse."""
    params = {"text": text, "type": "PositionOfInterest,StreetAddress",
              "maximumResponses": limit}
    data = _get_json(GEOCODE_URL + "?" + urllib.parse.urlencode(params))
    out = []
    for r in data.get("results", []):
        if r.get("x") is None or r.get("y") is None:
            continue
        label = r.get("fulltext") or u"?"
        if any(label.lower() == other[0].lower() for other in out):
            continue        # le service repete un meme lieu (adresse et point d'interet)
        out.append((label, float(r["x"]), float(r["y"])))
    return out


def rlt_permalink(lon, lat, year=None, mission=None, zoom=14):
    url = ("https://remonterletemps.ign.fr/telecharger/?lon=%.6f&lat=%.6f"
           "&z=%s&layer=pva" % (lon, lat, zoom))
    if year:
        url += "&year=%s" % year
    if mission:
        url += "&mission=%s" % urllib.parse.quote(str(mission))
    return url


# --------------------------------------------------------------------------
# fichiers
# --------------------------------------------------------------------------
def _fill(template, item):
    return template.format(kind=item.kind,
                           ds=urllib.parse.quote(item.dataset),
                           name=urllib.parse.quote(item.ident))


def file_url(item):
    return _fill(FILE_URL, item)


def vsicurl_path(item):
    return "/vsicurl/" + _fill(CHUNK_URL, item)


_GDAL_HTTP = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif",   # pas de sondes .aux/.ovr
    "GDAL_HTTP_USERAGENT": USER_AGENT,
    "GDAL_HTTP_MAX_RETRY": "4",
    "GDAL_HTTP_RETRY_DELAY": "1.5",
    "GDAL_HTTP_MULTIPLEX": "YES",
    "GDAL_HTTP_MERGE_CONSECUTIVE_RANGES": "YES",
    "VSI_CACHE": "TRUE",
}


@contextlib.contextmanager
def gdal_http():
    """
    Reglages de lecture distante, limites au fil d'execution courant : on ne
    modifie pas la configuration GDAL du reste de QGIS.
    """
    from osgeo import gdal

    previous = {k: gdal.GetThreadLocalConfigOption(k) for k in _GDAL_HTTP}
    for key, value in _GDAL_HTTP.items():
        gdal.SetThreadLocalConfigOption(key, value)
    try:
        yield
    finally:
        for key, value in previous.items():
            gdal.SetThreadLocalConfigOption(key, value)


def download(url, dest, progress=None, is_canceled=None):
    """Telechargement atomique, avec avancement (0-100) et annulation."""
    part = dest + ".part"
    try:
        with _open(url, timeout=300) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            with open(part, "wb") as out:
                while True:
                    if is_canceled and is_canceled():
                        raise Canceled()
                    block = resp.read(1 << 19)
                    if not block:
                        break
                    out.write(block)
                    done += len(block)
                    if progress and total:
                        progress(100.0 * done / total)
        if total and done != total:
            raise IgnError(u"Téléchargement incomplet (%d/%d octets)"
                           % (done, total))
        os.replace(part, dest)
    finally:
        if os.path.exists(part):
            try:
                os.remove(part)
            except OSError:
                pass
    return dest


def download_item(item, dest, progress=None, is_canceled=None):
    if os.path.exists(dest) and os.path.getsize(dest) > 0:
        return dest
    return download(file_url(item), dest, progress, is_canceled)


def _wms(layer, bounds, srs, width, height, fmt, dest, style=""):
    params = {
        "SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetMap",
        "LAYERS": layer, "STYLES": style, "CRS": srs, "FORMAT": fmt,
        "BBOX": ",".join("%.3f" % v for v in bounds),
        "WIDTH": int(width), "HEIGHT": int(height),
    }
    with _open(WMS_URL + "?" + urllib.parse.urlencode(params), timeout=180) as r:
        data = r.read()
    if data[:5] in (b"<?xml", b"<Serv"):
        raise IgnError(data[:300].decode("utf-8", "replace"))
    with open(dest, "wb") as fh:
        fh.write(data)
    return dest


def _fetch_grid(layer, bounds, srs, width, height, dest, fmt, block=2048):
    """WMS en tuiles puis mosaique georeferencee (limite de taille du service).

    Les bornes sont dans l'ordre x, y : valable pour les CRS projetes.
    """
    from osgeo import gdal

    xmin, ymin, xmax, ymax = bounds
    px = (xmax - xmin) / float(width)
    py = (ymax - ymin) / float(height)
    parts = []
    base = os.path.splitext(dest)[0]
    for row, y0 in enumerate(range(0, height, block)):
        h = min(block, height - y0)
        for col, x0 in enumerate(range(0, width, block)):
            w = min(block, width - x0)
            box = (xmin + x0 * px, ymax - (y0 + h) * py,
                   xmin + (x0 + w) * px, ymax - y0 * py)
            raw = "%s_%d_%d.raw" % (base, row, col)
            _wms(layer, box, srs, w, h, fmt, raw)
            part = "%s_%d_%d.tif" % (base, row, col)
            gdal.Translate(part, raw, format="GTiff", outputSRS=srs,
                           outputBounds=(box[0], box[3], box[2], box[1]))
            os.remove(raw)
            parts.append(part)
    vrt = gdal.BuildVRT("", parts)
    gdal.Translate(dest, vrt, creationOptions=["COMPRESS=DEFLATE", "TILED=YES"])
    vrt = None
    for part in parts:
        try:
            os.remove(part)
        except OSError:
            pass
    return dest


def fetch_ortho(bounds, srs, width, height, dest):
    # en JPEG : dix fois plus leger, sans effet sur le recalage
    return _fetch_grid(LAYER_ORTHO, bounds, srs, width, height, dest,
                       "image/jpeg")


def fetch_dem(bounds, srs, width, height, dest):
    return _fetch_grid(LAYER_MNT, bounds, srs, width, height, dest,
                       "image/geotiff")
