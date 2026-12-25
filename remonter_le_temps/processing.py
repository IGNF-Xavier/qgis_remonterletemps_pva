# -*- coding: utf-8 -*-
"""
Ce qu'on fabrique a partir d'un document : apercu, fichier a telecharger,
image calee. Aucune dependance a l'interface : tout peut tourner dans une
tache de fond ou hors de QGIS.
"""

import json
import math
import os

import numpy as np
from osgeo import gdal

from . import crop, georef, ign_api, matching
from .ign_api import Canceled

gdal.UseExceptions()

WORK_WIDTH = 2000            # vignette de travail : recalage et apercu carte
SEARCH_PAD = 350.0           # marge de l'ortho de reference (m)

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
                 keep_scan=False, north_up=True):
        self.outdir = outdir
        self.product = product
        self.max_size = max_size          # JPEG / PNG, 0 = taille d'origine
        self.res = res                    # calage : taille du pixel (m)
        self.keep_scan = keep_scan
        self.north_up = north_up          # JPEG / PNG : quarts de tour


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


def _relief(item, placement, result, source, gcps_level1, dest, opt, rep):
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

    # hauteur de vol : echelle x focale, focales des chambres IGN de 85 a 305 mm
    if item.digital or not item.scale:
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


def georeference(item, opt, rep):
    """Cliche cale en pleine resolution. Retourne (chemin, niveau)."""
    cache = os.path.join(opt.outdir, "_cache")
    rep.step(0, 35)
    scan, existed = _download_scan(item, opt, rep)
    rep.step(35, 10)
    work, info = work_image(item, cache, local=scan, rep=rep)
    placement = place(item, work, info)
    rep.say(u"  échelle %s, pixel au sol %.2f m, nord à %.0f° du haut du scan"
            % (item.scale or u"?", placement.full_gsd, placement.north))

    result = None
    if opt.product in (MATCHED, RELIEF):
        rep.step(45, 20)
        result = register(item, placement, cache, rep)

    rep.step(65, 35)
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

    out = None
    if opt.product == RELIEF and level == MATCHED:
        dest = os.path.join(folder, "%s_%s.tif" % (item.file_stem(), RELIEF))
        out = _relief(item, placement, result, cropped, gcps, dest, opt, rep)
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
    georef.build_overviews(out)
    cropped = None
    source = None
    if not opt.keep_scan and not existed:
        try:
            os.remove(scan)
        except OSError:
            pass
    return out, level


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
