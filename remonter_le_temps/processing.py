# -*- coding: utf-8 -*-
"""
Ce qu'on fabrique a partir d'un document : apercu, fichier a telecharger,
image calee. Aucune dependance a l'interface : tout peut tourner dans une
tache de fond ou hors de QGIS.
"""

import csv
import json
import math
import os

import numpy as np
from osgeo import gdal

from . import camera, crop, focales, georef, ign_api, lidar, margins, matching
from .ign_api import Canceled

gdal.UseExceptions()

WORK_WIDTH = 2000            # vignette de travail : recalage et apercu carte
SEARCH_PAD = 350.0           # marge de l'ortho de reference (m)
# hauteur de vol cherchee autour de la valeur nominale, quand la focale est connue
HEIGHT_LOW, HEIGHT_HIGH = 0.85, 1.15

# produits
SCAN = "scan"                # fichier TIFF d'origine
JPEG = "jpeg"
PNG = "png"
PLACED = "placed"            # positionne d'apres les metadonnees IGN
MATCHED = "matched"          # recale sur l'ortho actuelle
RELIEF = "relief"            # recale puis corrige du relief (MNT)

LEVEL_LABELS = {PLACED: u"position IGN", MATCHED: u"recalé sur l'ortho",
                RELIEF: u"recalé et corrigé du relief"}


class Reporter(object):
    """Messages, avancement et annulation."""

    def __init__(self, say=None, progress=None, canceled=None):
        self._say = say
        self._progress = progress
        self._canceled = canceled
        self.base = 0.0
        self.span = 100.0
        self.record = {}          # ce qui a ete releve sur le cliche

    def say(self, message):
        if self._say:
            self._say(message)

    def canceled(self):
        return bool(self._canceled and self._canceled())

    def check(self):
        if self.canceled():
            raise Canceled()

    def step(self, base, span):
        """Portion de la barre reservee a l'etape qui commence."""
        self.check()
        self.base, self.span = base, span
        self.progress(0)

    def progress(self, percent):
        if self._progress:
            self._progress(self.base + self.span * percent / 100.0)
        return not self.canceled()


class Options(object):
    def __init__(self, outdir, product=MATCHED, max_size=4000, res=None,
                 keep_scan=False, north_up=True, focal=None, focals=None):
        self.outdir = outdir
        self.product = product
        self.max_size = max_size          # JPEG / PNG, 0 = taille d'origine
        self.res = res                    # calage : taille du pixel (m)
        self.keep_scan = keep_scan
        self.north_up = north_up          # JPEG / PNG : quarts de tour
        self.focal = focal                # focale imposee a tous (mm)
        self.focals = focals or {}        # ou cliche par cliche

    def forced_focal(self, ident):
        return self.focals.get(ident) or self.focal or None


# --------------------------------------------------------------------------
# vignette de travail
# --------------------------------------------------------------------------
def work_image(item, cache_dir, local=None, rep=None):
    """
    Vue reduite du scan, lue a distance (ou depuis le fichier local), mise en
    cache. Retourne (chemin, infos) ; infos : width, height, pitch.
    """
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, item.file_stem() + ".tif")
    meta = os.path.join(cache_dir, item.file_stem() + ".json")
    if os.path.exists(path) and os.path.exists(meta):
        with open(meta, encoding="utf-8") as fh:
            return path, json.load(fh)
    if rep:
        rep.say(u"  lecture de la vue réduite…")
    with ign_api.gdal_http():
        src = gdal.Open(local or ign_api.vsicurl_path(item))
        info = {"width": src.RasterXSize, "height": src.RasterYSize,
                "pitch": georef.scan_pitch(src)}
        width = min(WORK_WIDTH, src.RasterXSize)
        tmp = path + ".part.tif"
        gdal.Translate(tmp, src, width=width, height=0,
                       resampleAlg="average",
                       creationOptions=["COMPRESS=DEFLATE"])
        src = None
    os.replace(tmp, path)
    with open(meta, "w", encoding="utf-8") as fh:
        json.dump(info, fh)
    return path, info


# --------------------------------------------------------------------------
# positionnement d'apres les metadonnees
# --------------------------------------------------------------------------
class Placement(object):
    pass


def ground_pixel(item, info, srs):
    """Taille au sol (m) d'un pixel du scan d'origine."""
    if item.scale:
        if item.digital:
            return item.scale / 100.0
        if info.get("pitch"):
            return info["pitch"] * item.scale
    # a defaut : surface de l'emprise IGN rapportee au nombre de pixels
    ring = georef.transform_points(item.ring, "EPSG:3857", srs)
    if len(ring) < 3:
        raise ValueError(u"ni échelle ni emprise pour ce document")
    x = np.array([p[0] for p in ring])
    y = np.array([p[1] for p in ring])
    area = 0.5 * abs(float(np.dot(x, np.roll(y, 1)) - np.dot(y, np.roll(x, 1))))
    return math.sqrt(area / (info["width"] * info["height"]))


def place(item, work_path, info, srs=None):
    """Positionne la vignette de travail ; rien n'est lu sur le reseau."""
    if not item.is_photo:
        raise ValueError(u"Le calage ne concerne que les photos aériennes.")
    lon, lat = item.lonlat()
    out = Placement()
    out.srs = srs or "EPSG:%d" % georef.metric_epsg(lon, lat)
    full = gdal.Open(work_path)
    sw, sh = full.RasterXSize, full.RasterYSize
    box = (0.0, 0.0, 1.0, 1.0)
    if not item.digital:
        box = crop.content_box(matching.read_gray(full))
    xoff, yoff, xs, ys = crop.to_pixels(box, sw, sh)
    out.box = box
    out.src = gdal.Translate("", full, format="MEM",
                             srcWin=[xoff, yoff, xs, ys])
    out.full_gsd = ground_pixel(item, info, out.srs)
    out.gsd = out.full_gsd * info["width"] / float(sw)
    out.centre = georef.transform_points([(item.x, item.y)], "EPSG:3857",
                                         out.srs)[0]
    north = item.north_angle()
    out.north = 0.0 if north is None else north
    out.quarters = (0, 1, 2, 3) if north is None else (0,)
    out.gcps = georef.gcps_from_metric((xs, ys), out.centre, out.gsd,
                                       out.north, (xoff, yoff), (sw, sh))
    qx = [g.GCPX for g in out.gcps[:4]]
    qy = [g.GCPY for g in out.gcps[:4]]
    out.footprint = (min(qx), min(qy), max(qx), max(qy))
    return out


def register(item, placement, cache_dir, rep):
    """Recalage sur l'ortho actuelle. Retourne un matching.Result."""
    xmin, ymin, xmax, ymax = placement.footprint
    size = max(xmax - xmin, ymax - ymin)
    res = max(1.2, round(size / 1100.0, 1))
    grid = matching.Grid(xmin - SEARCH_PAD, ymin - SEARCH_PAD,
                         xmax + SEARCH_PAD, ymax + SEARCH_PAD, res)
    ref = os.path.join(cache_dir, "%s_ortho_%d_%d_%s.tif"
                       % (item.file_stem(), grid.w, grid.h,
                          placement.srs.split(":")[-1]))
    if not os.path.exists(ref):
        rep.say(u"  extraction de l'ortho actuelle…")
        tmp = ref + ".part.tif"
        ign_api.fetch_ortho(grid.bounds(), placement.srs, grid.w, grid.h, tmp)
        os.replace(tmp, ref)
    rep.say(u"  recherche des correspondances…")
    def attempt(quarters):
        found = matching.match(
            placement.src, placement.gcps, placement.centre,
            georef.spatial_ref(placement.srs).ExportToWkt(), ref, grid,
            placement.footprint, quarters=quarters, feedback=rep.say,
            is_canceled=rep.canceled, progress=rep.progress)
        rep.check()
        return found

    result = attempt(placement.quarters)
    if not result.ok and placement.quarters == (0,):
        # l'orientation fournie par l'IGN est parfois fausse d'un quart de tour
        # ou d'un demi-tour : essayer les trois autres avant d'abandonner
        rep.say(u"  nouvel essai en tournant le cliché d'un quart de tour…")
        turned = attempt((1, 2, 3))
        if turned.ok:
            result = turned
            rep.say(u"  orientation donnée par l'IGN corrigée de %d°"
                    % ((90 * turned.quarter + 180) % 360 - 180))
    if result.ok:
        rep.say(u"  calage %s : correction de %.0f m, rotation %.1f°"
                % (result.quality, result.shift, result.angle))
    else:
        rep.say(u"  recalage non retenu : %s. La position IGN est conservée."
                % result.reason)
    return result


# --------------------------------------------------------------------------
# apercu rapide sur la carte
# --------------------------------------------------------------------------
def map_preview(item, cache_dir, adjust=False, rep=None):
    """
    Image legere (2000 px) posee sur la carte sans telecharger le scan.
    Retourne (chemin, niveau).
    """
    rep = rep or Reporter()
    rep.step(0, 30)
    work, info = work_image(item, cache_dir, rep=rep)
    placement = place(item, work, info)
    level, gcps = PLACED, placement.gcps
    if adjust:
        rep.step(30, 55)
        result = register(item, placement, cache_dir, rep)
        if result.ok:
            level, gcps = MATCHED, matching._moved(gcps, result.T)
    rep.step(85, 15)
    dest = os.path.join(cache_dir, "%s_%s.tif" % (item.file_stem(), level))
    georef.warp_with_gcps(placement.src, dest, gcps, placement.srs,
                          progress=rep.progress, resample="bilinear")
    return dest, level


# --------------------------------------------------------------------------
# production
# --------------------------------------------------------------------------
def _scan_dir(opt):
    return os.path.join(opt.outdir, "scans")


def _scan_path(item, opt):
    return os.path.join(_scan_dir(opt), item.file_stem() + ".tif")


def _download_scan(item, opt, rep):
    os.makedirs(_scan_dir(opt), exist_ok=True)
    dest = _scan_path(item, opt)
    existed = os.path.exists(dest) and os.path.getsize(dest) > 0
    if not existed:
        rep.say(u"  téléchargement du scan…")
    ign_api.download_item(item, dest, rep.progress, rep.canceled)
    return dest, existed


def export_image(item, opt, rep):
    """JPEG ou PNG a la taille voulue, sans telecharger le fichier complet."""
    ext = ".jpg" if opt.product == JPEG else ".png"
    folder = os.path.join(opt.outdir, "images")
    os.makedirs(folder, exist_ok=True)
    suffix = "" if not opt.max_size else "_%d" % opt.max_size
    dest = os.path.join(folder, item.file_stem() + suffix + ext)

    rep.step(0, 80)
    local = _scan_path(item, opt)
    with ign_api.gdal_http():
        src = gdal.Open(local if os.path.exists(local)
                        else ign_api.vsicurl_path(item))
        w, h = src.RasterXSize, src.RasterYSize
        ratio = 1.0
        if opt.max_size and max(w, h) > opt.max_size:
            ratio = opt.max_size / float(max(w, h))
        ow, oh = int(round(w * ratio)), int(round(h * ratio))
        rep.say(u"  lecture de l'image (%d × %d)…" % (ow, oh))
        bands = 3 if src.RasterCount >= 3 else 1

        def callback(fraction, _message, _data):
            return 1 if rep.progress(100.0 * fraction) else 0

        mem = gdal.Translate("", src, format="MEM", width=ow, height=oh,
                             bandList=list(range(1, bands + 1)),
                             resampleAlg="average", callback=callback)
        src = None
    rep.step(80, 20)

    turns = 0
    north = item.north_angle()
    if opt.north_up and item.is_photo and north is not None:
        turns = int(round(north / 90.0)) % 4
    if turns:
        arr = [np.rot90(mem.GetRasterBand(i + 1).ReadAsArray(), turns)
               for i in range(bands)]
        nh, nw = arr[0].shape
        mem = gdal.GetDriverByName("MEM").Create("", nw, nh, bands,
                                                 gdal.GDT_Byte)
        for i in range(bands):
            mem.GetRasterBand(i + 1).WriteArray(np.ascontiguousarray(arr[i]))

    driver = "JPEG" if opt.product == JPEG else "PNG"
    options = ["QUALITY=90"] if opt.product == JPEG else []
    previous = gdal.GetThreadLocalConfigOption("GDAL_PAM_ENABLED")
    gdal.SetThreadLocalConfigOption("GDAL_PAM_ENABLED", "NO")
    try:
        out = gdal.GetDriverByName(driver).CreateCopy(dest, mem,
                                                      options=options)
        out = None
    finally:
        gdal.SetThreadLocalConfigOption("GDAL_PAM_ENABLED", previous)
    return dest


def _chamber(item, scan, pitch, outdir, rep, forced=None):
    """
    Chambre du cliche : la focale inscrite sur le film si elle se lit et
    s'accorde avec ce qu'on attend, sinon celle de la table (Pompei). Une valeur
    lue qui contredit la table est signalee et consignee, jamais utilisee.
    Retourne une focales.Mission ou None, et note le releve dans rep.record.

    forced : focale (mm) imposee par la personne, qui l'emporte sur tout.
    """
    if item.digital or not item.is_photo:
        return None
    mission = focales.lookup(item.series)
    table = _table_focal(item)
    rep.say(u"  lecture de la focale dans les marges du cliché…")
    reading = _reading(item, scan, pitch, table, outdir, rep)
    rep.record = _record(item, scan, pitch, reading, table, outdir, rep)
    value = rep.record["focale_film"]
    read = value if reading and reading.agrees else None
    if forced:
        edges = u"captures/%s_bords.jpg" % item.file_stem()
        capture = rep.record["capture"]
        if not capture and os.path.isfile(os.path.join(outdir, edges)):
            capture = edges
        rep.record.update(focale=forced, source=u"imposée", capture=capture)
        rep.say(u"  focale imposée : %.2f mm (film : %s, Pompéi : %s)"
                % (forced, u"%.2f" % value if value else u"non lue",
                   u"%g" % table if table else u"mission absente"))
        return focales.Mission(forced / 1000.0,
                               mission.ground_pixel if mission else 0,
                               mission.pitch if mission else 0)
    _verdict(rep, value, read, table)
    if not read:
        return mission
    return focales.Mission(read / 1000.0, mission.ground_pixel if mission else 0,
                           mission.pitch if mission else 0)


def _reading(item, scan, pitch, table, outdir, rep, bands=None):
    """
    Lecture de la focale, gardee dans _cache : les bords lus seuls (ou par le
    modele) ne sont pas relus par le traitement complet.
    """
    if not pitch:
        return None
    path = os.path.join(outdir, "_cache", "%s_focale.json" % item.file_stem())
    key = [1, table, round(pitch * 1000, 4)]
    try:
        with open(path, encoding="utf-8") as fh:
            stored = json.load(fh)
        if stored["key"] == key:
            found = stored["reading"]
            return margins.Reading(*found) if found else None
    except (OSError, ValueError, KeyError, TypeError):
        pass
    if bands is None:
        reading = margins.read_focal(scan, pitch * 1000, table, rep.canceled)
    else:
        reading = margins.read_bands(bands, table, rep.canceled)
    rep.check()
    if margins.models() is not None:
        found = None if reading is None else [
            float(reading.value), bool(reading.agrees), int(reading.band),
            [int(v) for v in reading.box], int(reading.quarters)]
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"key": key, "reading": found}, fh)
        except OSError:
            pass
    return reading


def _table_focal(item):
    """La focale (mm) de la table des missions, ou None."""
    mission = focales.lookup(item.series)
    return round(mission.focal * 1000, 2) if mission else None


def _record(item, scan, pitch, reading, table, outdir, rep):
    """Releve d'un cliche, avec la capture de ce qui a ete lu."""
    value = reading.value if reading else None
    read = value if reading and reading.agrees else None
    capture = u""
    if reading:
        name = "%s_focale.jpg" % item.file_stem()
        try:
            os.makedirs(os.path.join(outdir, "captures"), exist_ok=True)
            if margins.snapshot(scan, pitch * 1000, reading,
                                os.path.join(outdir, "captures", name)):
                capture = u"captures/" + name
        except (OSError, RuntimeError):
            rep.say(u"  la capture de la focale n'a pas pu être écrite.")
    return {"focale": read or table, "focale_film": value,
            "focale_pompei": table, "capture": capture,
            "source": u"film" if read else
            u"Pompéi, film discordant" if value else
            u"Pompéi" if table else u""}


def _verdict(rep, value, read, table):
    """Dit ce que donne la lecture du film."""
    if value and not read:
        rep.say(u"  ATTENTION, focale à vérifier : le film porte %.2f mm, "
                u"Pompéi donne %g mm. Celle de Pompéi est conservée."
                % (value, table))
    elif read and table:
        rep.say(u"  focale lue sur le film : %.2f mm (Pompéi : %g mm, écart "
                u"%+.2f mm)" % (read, table, read - table))
    elif read:
        rep.say(u"  focale lue sur le film : %.2f mm (mission absente de "
                u"Pompéi)" % read)
    elif table:
        rep.say(u"  focale non lue sur le film : celle de Pompéi, %g mm" % table)
    else:
        rep.say(u"  focale non lue et mission absente de Pompéi : elle sera "
                u"estimée")


def _consign(item, path, opt, rep):
    """Ecrit la focale retenue dans le GeoTIFF et dans focales.csv."""
    record = rep.record
    if not record.get("focale"):
        return
    image = gdal.Open(path, gdal.GA_Update)
    if image is not None:
        for key, value in (("FOCALE_MM", record["focale"]),
                           ("FOCALE_SOURCE", record["source"]),
                           ("FOCALE_FILM_MM", record.get("focale_film")),
                           ("FOCALE_POMPEI_MM", record.get("focale_pompei"))):
            if value:
                image.SetMetadataItem(key, u"%s" % value)
        image = None
    _register(item, record, opt.outdir, rep)


def _register(item, record, outdir, rep=None, keep_forced=False):
    """
    Remplace la ligne du cliche dans focales.csv (record None : la retire).
    keep_forced : une valeur imposee deja notee n'est pas remplacee.
    """
    table = os.path.join(outdir, "focales.csv")
    header = [u"cliche", u"mission", u"date", u"focale_mm", u"source",
              u"focale_film_mm", u"focale_pompei_mm", u"capture", u"adresse"]
    rows = []
    if os.path.exists(table):
        with open(table, encoding="utf-8-sig", newline="") as fh:
            rows = [r for r in csv.reader(fh, delimiter=";")][1:]
    if keep_forced and any(r and r[0] == item.ident and len(r) > 4
                           and r[4] == u"imposée" for r in rows):
        return
    rows = [r for r in rows if r and r[0] != item.ident]
    if record:
        rows.append([item.ident, item.series, item.date or u"",
                     record["focale"], record["source"],
                     record.get("focale_film") or u"",
                     record.get("focale_pompei") or u"",
                     record.get("capture") or u"", ign_api.file_url(item)])
    try:
        with open(table, "w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh, delimiter=";")
            writer.writerow(header)
            writer.writerows(rows)
    except OSError:             # ouvert dans un tableur
        if rep:
            rep.say(u"  focales.csv n'a pas pu être écrit (fichier ouvert ?).")


def _noted(item, outdir):
    """La ligne du cliche dans focales.csv, en dictionnaire, ou {}."""
    try:
        with open(os.path.join(outdir, "focales.csv"), encoding="utf-8-sig",
                  newline="") as fh:
            for row in csv.DictReader(fh, delimiter=";"):
                if row.get("cliche") == item.ident:
                    return row
    except OSError:
        pass
    return {}


def note_choice(item, forced, outdir):
    """
    Reporte dans focales.csv le choix fait a la main, pour qu'il puisse etre
    signale sans refabriquer l'image. forced None : retour au choix automatique.
    """
    previous = _noted(item, outdir)
    table = _table_focal(item)
    try:
        film = float(previous.get("focale_film_mm") or 0) or None
    except ValueError:
        film = None
    capture = previous.get("capture") or u""
    if not capture:
        edges = u"captures/%s_bords.jpg" % item.file_stem()
        capture = edges if os.path.isfile(os.path.join(outdir, edges)) else u""
    row = {"focale_film": film, "focale_pompei": table, "capture": capture}
    if forced:
        row.update(focale=forced, source=u"imposée")
    elif film:
        agrees = not table or abs(film - table) <= margins.TOLERANCE * table
        row.update(focale=film if agrees else table,
                   source=u"film" if agrees else u"Pompéi, film discordant")
    else:
        row = None
    if row or previous:
        os.makedirs(outdir, exist_ok=True)
        _register(item, row, outdir)


def _relief(item, placement, result, source, gcps_level1, dest, opt, rep,
            mission):
    """Corrige le relief. Retourne le chemin, ou None si les appuis manquent."""
    if len(result.ties) < 10:
        rep.say(u"  relief non corrigé : moins de 10 points d'appui.")
        return None
    nadir = matching.apply(result.T, [placement.centre])[0]
    moved = matching._moved(gcps_level1, result.T)
    xs = [g.GCPX for g in moved[:4]]
    ys = [g.GCPY for g in moved[:4]]
    bounds = (min(xs), min(ys), max(xs), max(ys))

    rep.say(u"  extraction du MNT RGE ALTI…")
    pad = 150.0
    res = 5.0
    width = int((bounds[2] - bounds[0] + 2 * pad) / res)
    height = int((bounds[3] - bounds[1] + 2 * pad) / res)
    dem_path = os.path.splitext(dest)[0] + "_mnt.tif"
    ign_api.fetch_dem((bounds[0] - pad, bounds[1] - pad,
                       bounds[0] - pad + width * res,
                       bounds[1] - pad + height * res),
                      placement.srs, width, height, dem_path)
    dem, dem_gt = georef.read_dem(dem_path)

    initial = np.array([a for a, _ in result.ties])
    true = np.array([b for _, b in result.ties])
    z = georef.sample_dem(dem, dem_gt, true[:, 0], true[:, 1])
    z0 = float(np.median(z))
    relief = float(np.percentile(dem, 98) - np.percentile(dem, 2))

    # hauteur de vol : echelle x focale. Focale de la mission connue, il reste
    # a ajuster autour de la valeur nominale ; sinon, les chambres IGN vont de
    # 85 a 305 mm
    nominal = mission.flight_height(item.scale) if mission else None
    if nominal:
        low, high = nominal * HEIGHT_LOW, nominal * HEIGHT_HIGH
    elif item.digital or not item.scale:
        low, high = 800.0, 9000.0
    else:
        low, high = item.scale * 0.085, item.scale * 0.305
    best = None
    for h in np.linspace(low, high, 60):
        flat = georef.flatten(true, z, nadir, h, z0)
        fit = matching.fit_similarity(initial, flat)
        err = np.linalg.norm(matching.apply(fit, initial) - flat, axis=1)
        score = float(np.median(err))
        if best is None or score < best[0]:
            best = (score, h, fit)
    score, flight, fit = best
    rep.say(u"  dénivelé %.0f m, hauteur de vol estimée %.0f m, écart médian "
            u"aux appuis %.1f m" % (relief, flight, score))

    a1, a1_inv = georef.affine_from_gcps(gcps_level1)
    # terrain (plan de reference) -> pixel du cliche
    ground_to_initial = np.linalg.inv(np.vstack([fit, [0, 0, 1]]))[:2, :]
    ground_to_pixel = matching.compose(a1_inv, ground_to_initial)
    res_out = opt.res or placement.full_gsd
    georef.orthorectify(source, dem_path, ground_to_pixel, nadir, flight, z0,
                        dest, res_out, bounds, placement.srs,
                        progress=rep.progress)
    rep.check()
    try:
        os.remove(dem_path)
    except OSError:
        pass
    return dest


def _camera(item, placement, result, scan, pitch, previous, dest, opt, rep,
            mission):
    """
    Reconstitue la prise de vue (position, angles, focale) avec le LiDAR HD et la
    compare a `previous`, image deja produite, sur des zones de controle. Ecrit
    dest et la retourne si elle fait mieux ; sinon retourne None.
    """
    if placement.srs != "EPSG:2154" or item.digital or item.oblique or not pitch:
        return None

    source = gdal.Open(scan)
    width, height = source.RasterXSize, source.RasterYSize
    small = gdal.Translate("", source, format="MEM", width=min(4000, width),
                           height=0, resampleAlg="average")
    band = matching.read_gray(small)
    small = None

    # calage de depart, dans les pixels de l'image reduite
    work = gdal.Open(placement.work)
    sw, sh = work.RasterXSize, work.RasterYSize
    work = None
    xoff, yoff, xs, ys = crop.to_pixels(placement.box, sw, sh)
    k = band.shape[1] / float(sw)
    cut, _ = georef.affine_from_gcps(matching._moved(placement.gcps, result.T))
    start = cut.copy()
    start[:, :2] /= k
    start[:, 2] = cut[:, 2] - cut[:, :2].dot([xoff, yoff])
    box = (xoff * k, yoff * k, (xoff + xs) * k, (yoff + ys) * k)
    pp = ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)

    corners = matching.apply(start, [(box[0], box[1]), (box[2], box[1]),
                                     (box[2], box[3]), (box[0], box[3])])
    bounds = (corners[:, 0].min() - 150, corners[:, 1].min() - 150,
              corners[:, 0].max() + 150, corners[:, 1].max() + 150)
    res = max(1.0, round(max(bounds[2] - bounds[0],
                             bounds[3] - bounds[1]) / 2500.0, 1))
    grid = matching.Grid(*bounds, res)

    stem = os.path.splitext(dest)[0]
    temporary = [stem + "_mnt.tif", stem + "_mnh.tif", stem + "_ortho.tif"]
    try:
        rep.say(u"  LiDAR HD : sol, sursol et ortho de la zone…")
        heights = lidar.fetch(grid, temporary[0], temporary[1])
        if heights is None:
            rep.say(u"  pas de LiDAR HD ici : la correction précédente est "
                    u"conservée.")
            return None
        dem, dem_gt, mnh = heights
        rep.check()
        ign_api.fetch_ortho(grid.bounds(), "EPSG:2154", grid.w, grid.h,
                            temporary[2])
        ortho = matching.read_gray(temporary[2])
        ground = camera.ground_mask(mnh)
        x, y = camera.grid_axes(grid)
        fit = ground & ~camera.control_zone(x, y)

        rep.step(72, 14)
        rep.say(u"  reconstitution de la prise de vue…")
        scene = camera.Scene(band, box, grid, ortho, dem, dem_gt, fit)
        found = camera.estimate(
            scene, start, pp, pitch * width / float(band.shape[1]),
            focals=(mission.focal,) if mission else camera.FOCALS,
            is_canceled=rep.canceled, progress=rep.progress)
        rep.check()
        if not camera.reliable(found, item.scale):
            rep.say(u"  prise de vue non retrouvée de façon fiable : la "
                    u"correction précédente est conservée.")
            return None

        # les deux images, jugees sur les zones que l'appareil n'a pas vues
        scene.ground = ground
        rectified, mask = camera.rectify(band, found.camera, scene.z, grid, box)
        before = gdal.Warp("", previous, format="MEM", outputBounds=grid.bounds(),
                           width=grid.w, height=grid.h, resampleAlg="average",
                           dstAlpha=True)
        old = matching.read_gray(before)
        old_mask = before.GetRasterBand(before.RasterCount).ReadAsArray() > 127
        before = None
        share, total = camera.score(
            {"before": camera.measure(old, old_mask, scene),
             "camera": camera.measure(rectified, mask, scene)}, grid)
        rep.check()
        if total < camera.ENOUGH:
            rep.say(u"  trop peu de zones de contrôle pour comparer : la "
                    u"correction précédente est conservée.")
            return None
        better = share["camera"] > share["before"] + camera.MARGIN
        rep.say(u"  zones de contrôle à moins de 3 m : %.0f %% avec l'appareil "
                u"reconstitué, %.0f %% sans : %s."
                % (share["camera"], share["before"],
                   u"l'appareil reconstitué est retenu" if better
                   else u"la correction précédente est conservée"))
        if not better:
            return None
        if not mission:
            rep.record = {"focale": round(found.focal * 1000, 1),
                          "source": u"estimation"}

        ratio = width / float(band.shape[1])
        full = camera.Camera(found.camera.centre, found.camera.angles,
                             found.camera.f * ratio,
                             (found.camera.pp[0] * ratio,
                              found.camera.pp[1] * ratio))
        full_box = tuple(v * ratio for v in box)
        low, high = (camera.footprint(full, full_box, float(z))
                     for z in np.percentile(dem, (2, 98)))
        extent = (min(low[0], high[0]), min(low[1], high[1]),
                  max(low[2], high[2]), max(low[3], high[3]))
        rep.say(u"  focale %.0f mm, hauteur de vol %.0f m : écriture de l'image…"
                % (found.focal * 1000, found.height))
        rep.step(86, 14)
        camera.orthorectify(source, full, dem, dem_gt, full_box, dest,
                            opt.res or placement.full_gsd, extent,
                            georef.spatial_ref("EPSG:2154").ExportToWkt(),
                            progress=rep.progress)
        if rep.canceled():
            os.remove(dest)                 # image incomplete
        rep.check()
        return dest
    except (ign_api.IgnError, RuntimeError) as exc:
        rep.say(u"  LiDAR HD non exploitable (%s) : la correction précédente est "
                u"conservée." % exc)
        return None
    finally:
        source = None
        for path in temporary:
            for name in (path, path + ".aux.xml"):
                if os.path.exists(name):
                    os.remove(name)


def georeference(item, opt, rep):
    """Cliche cale en pleine resolution. Retourne (chemin, niveau)."""
    cache = os.path.join(opt.outdir, "_cache")
    rep.step(0, 35)
    scan, existed = _download_scan(item, opt, rep)
    rep.step(35, 10)
    work, info = work_image(item, cache, local=scan, rep=rep)
    placement = place(item, work, info)
    placement.work = work
    rep.say(u"  échelle %s, pixel au sol %.2f m, nord à %.0f° du haut du scan"
            % (item.scale or u"?", placement.full_gsd, placement.north))

    result = None
    if opt.product in (MATCHED, RELIEF):
        rep.step(45, 20)
        result = register(item, placement, cache, rep)

    rep.step(65, 7 if opt.product == RELIEF else 35)
    source = gdal.Open(scan)
    width, height = source.RasterXSize, source.RasterYSize
    xoff, yoff, xs, ys = crop.to_pixels(placement.box, width, height)
    cropped = gdal.Translate("", source, format="VRT",
                             srcWin=[xoff, yoff, xs, ys])
    gcps = georef.gcps_from_metric((xs, ys), placement.centre,
                                   placement.full_gsd, placement.north,
                                   (xoff, yoff), (width, height))
    folder = os.path.join(opt.outdir, "calages")
    os.makedirs(folder, exist_ok=True)

    level = PLACED
    if result is not None and result.ok:
        level = MATCHED

    forced = opt.forced_focal(item.ident)
    mission = _chamber(item, scan, info.get("pitch"), opt.outdir, rep, forced)
    # une image refaite avec une focale imposee prend un autre nom : on peut la
    # comparer a la precedente, encore ouverte dans le projet
    suffix = u"_f%d" % int(round(forced * 100)) if forced else u""

    out = None
    if opt.product == RELIEF and level == MATCHED:
        dest = os.path.join(folder, "%s_%s%s.tif"
                            % (item.file_stem(), RELIEF, suffix))
        out = _relief(item, placement, result, cropped, gcps, dest, opt, rep,
                      mission)
        if out:
            level = RELIEF
    if out is None:
        out = os.path.join(folder, "%s_%s.tif" % (item.file_stem(), level))
        if level == MATCHED:
            gcps = matching._moved(gcps, result.T)
        rep.say(u"  écriture de l'image calée…")
        georef.warp_with_gcps(cropped, out, gcps, placement.srs, res=opt.res,
                              progress=rep.progress)
        rep.check()
    cropped = None
    source = None
    if opt.product == RELIEF and result is not None and result.ok:
        dest = os.path.join(folder, "%s_%s%s_lidar.tif"
                            % (item.file_stem(), RELIEF, suffix))
        better = _camera(item, placement, result, scan, info.get("pitch"), out,
                         dest, opt, rep, mission)
        if better:
            final = os.path.join(folder, "%s_%s%s.tif"
                                 % (item.file_stem(), RELIEF, suffix))
            if out != final:
                os.remove(out)
            os.replace(better, final)
            out, level = final, RELIEF
    _consign(item, out, opt, rep)
    georef.build_overviews(out)
    if not opt.keep_scan and not existed:
        try:
            os.remove(scan)
        except OSError:
            pass
    return out, level


def edges(item, outdir, rep):
    """
    Les quatre marges du film, sans le reste du traitement : ecrit leur image,
    y lit la focale et la note. Retourne (chemin de l'image, releve).
    """
    local = os.path.join(outdir, "scans", item.ident + ".tif")
    path = os.path.join(outdir, "captures", "%s_bords.jpg" % item.file_stem())
    os.makedirs(os.path.dirname(path), exist_ok=True)
    table = _table_focal(item)
    with ign_api.gdal_http():
        source = local if os.path.exists(local) else ign_api.vsicurl_path(item)
        image = gdal.Open(source)
        if image is None:
            raise ign_api.IgnError(u"Scan illisible : %s" % item.ident)
        pitch = georef.scan_pitch(image) or 2.1e-5
        image = None
        bands = list(margins.bands(source, pitch * 1000))
        if not margins.contact_sheet(source, pitch * 1000, path, bands):
            raise ign_api.IgnError(u"Image des bords impossible à écrire.")
        rep.check()
        rep.say(u"  lecture de la focale dans les marges du cliché…")
        reading = _reading(item, source, pitch, table, outdir, rep, bands)
        record = _record(item, source, pitch, reading, table, outdir, rep)
    value = record["focale_film"]
    _verdict(rep, value, value if reading and reading.agrees else None, table)
    if value:
        _register(item, record, outdir, rep, keep_forced=True)
    return path, record


def produce(item, opt, rep):
    """Fabrique le produit demande. Retourne (chemin, niveau ou None)."""
    if opt.product == SCAN:
        rep.step(0, 100)
        return _download_scan(item, opt, rep)[0], None
    if opt.product in (JPEG, PNG):
        return export_image(item, opt, rep), None
    if not item.is_photo:
        rep.say(u"  carte : seul le fichier d'origine est récupéré.")
        rep.step(0, 100)
        return _download_scan(item, opt, rep)[0], None
    return georeference(item, opt, rep)
