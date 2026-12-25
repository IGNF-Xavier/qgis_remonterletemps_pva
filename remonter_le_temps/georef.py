# -*- coding: utf-8 -*-
"""
Geometrie du calage.

  * calage metrique : la taille du pixel au sol, le centre et l'orientation
    du cliche sont connus, on en deduit les points de calage ;
  * correction du relief : a partir des points d'appui du recalage sur
    l'ortho et du MNT RGE ALTI.

Le recalage sur l'ortho actuelle est dans matching.py.

La distorsion de l'objectif n'est pas modelisee. Pour une chaine
photogrammetrique complete (reperes de fond de chambre, aerotriangulation,
MNS), voir l'outil de l'IGN : https://github.com/IGNF/Pompei
"""

import math

import numpy as np
from osgeo import gdal, osr

gdal.UseExceptions()


# --------------------------------------------------------------------------
# systemes de coordonnees
# --------------------------------------------------------------------------
def spatial_ref(definition):
    srs = osr.SpatialReference()
    srs.SetFromUserInput(definition)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return srs


def transform_points(points, src_srs, dst_srs):
    ct = osr.CoordinateTransformation(spatial_ref(src_srs), spatial_ref(dst_srs))
    return [tuple(ct.TransformPoint(float(p[0]), float(p[1]))[:2]) for p in points]


def metric_epsg(lon, lat):
    """Systeme metrique de travail adapte au lieu."""
    if -5.5 <= lon <= 10.0 and 41.0 <= lat <= 51.5:
        return 2154                     # Lambert 93
    zone = int((lon + 180.0) // 6) + 1
    return (32600 if lat >= 0 else 32700) + zone


# --------------------------------------------------------------------------
# calage metrique
# --------------------------------------------------------------------------
def scan_pitch(ds):
    """
    Pas de numerisation en metres sur le film, lu dans les balises TIFF
    (unite 2 : pouce, 3 : centimetre). None si les balises manquent.
    """
    xres = ds.GetMetadataItem("TIFFTAG_XRESOLUTION")
    unit = ds.GetMetadataItem("TIFFTAG_RESOLUTIONUNIT") or "2"
    try:
        value = float(xres)
        code = int(str(unit).strip()[0])
    except (TypeError, ValueError, IndexError):
        return None
    if code == 3:
        dpi = value * 2.54
    elif code == 2:
        dpi = value
    else:
        return None
    return 0.0254 / dpi if dpi > 0 else None


def north_vectors(north_deg):
    """
    Vecteurs terrain des axes de l'image, pour un nord situe a `north_deg`
    degres du haut du cliche, positif dans le sens horaire.
    """
    a = math.radians(north_deg)
    right = (math.cos(a), math.sin(a))     # axe des colonnes
    up = (-math.sin(a), math.cos(a))       # axe des lignes, vers le haut
    return right, up


def gcps_from_metric(img_size, centre_ground, gsd, north_deg,
                     crop_offset=(0, 0), full_size=None):
    """
    img_size     : taille de l'image decoupee (px)
    centre_ground: centre du cliche dans le CRS de sortie
    gsd          : taille du pixel au sol (m)
    north_deg    : orientation du nord dans le repere image
    crop_offset  : origine de la decoupe dans l'image entiere
    full_size    : taille de l'image entiere, pour situer le point principal
    """
    right, up = north_vectors(north_deg)
    full = full_size or img_size
    cu = full[0] / 2.0 - crop_offset[0]
    cv = full[1] / 2.0 - crop_offset[1]
    w, h = img_size
    gcps = []
    for (u, v) in ((0.5, 0.5), (w - 0.5, 0.5), (w - 0.5, h - 0.5),
                   (0.5, h - 0.5), (w / 2.0, h / 2.0)):
        du = (u - cu) * gsd
        dv = (cv - v) * gsd
        x = centre_ground[0] + du * right[0] + dv * up[0]
        y = centre_ground[1] + du * right[1] + dv * up[1]
        gcps.append(gdal.GCP(x, y, 0.0, u, v))
    return gcps


def affine_from_gcps(gcps):
    """Affine pixel -> terrain ajustee sur des GCP, et son inverse (2x3)."""
    src = np.array([[g.GCPPixel, g.GCPLine, 1.0] for g in gcps])
    dst = np.array([[g.GCPX, g.GCPY] for g in gcps])
    a, *_ = np.linalg.lstsq(src, dst, rcond=None)
    a = a.T
    inv = np.linalg.inv(np.vstack([a, [0.0, 0.0, 1.0]]))
    return a, inv[:2, :]


def warp_with_gcps(src, dest_path, gcps, srs, res=None, progress=None,
                   resample="cubic"):
    """Applique les points de calage et ecrit un GeoTIFF nord en haut."""
    wkt = spatial_ref(srs).ExportToWkt()
    vrt = gdal.Translate("", src, format="VRT", GCPs=gcps, outputSRS=wkt)

    def callback(fraction, _message, _data):
        if progress:
            return 0 if progress(100.0 * fraction) is False else 1
        return 1

    kwargs = dict(format="GTiff", dstSRS=wkt, resampleAlg=resample,
                  polynomialOrder=1, dstAlpha=True, multithread=True,
                  warpMemoryLimit=256,
                  creationOptions=["COMPRESS=DEFLATE", "TILED=YES",
                                   "BIGTIFF=IF_SAFER"],
                  callback=callback)
    if res:
        kwargs.update(xRes=res, yRes=res)
    gdal.Warp(dest_path, vrt, **kwargs)
    return dest_path


def build_overviews(path, levels=(2, 4, 8, 16, 32)):
    ds = gdal.Open(path, gdal.GA_Update)
    ds.BuildOverviews("AVERAGE", list(levels))
    ds = None


# --------------------------------------------------------------------------
# correction du relief sur MNT
#
# Sur une prise de vue verticale, un point situe `dz` metres au-dessus du plan
# de reference est repousse loin du nadir : on le voit la ou serait, sur ce
# plan, le point N + (P - N) * H / (H - dz). H, la hauteur de vol, est le seul
# inconnu ; on le choisit entre des bornes physiques pour minimiser l'ecart aux
# points d'appui. Sur terrain plat la correction tend vers zero d'elle-meme.
# --------------------------------------------------------------------------
def flatten(points, z, nadir, height, z0):
    """Position sur le plan de reference des points (x, y) d'altitude z."""
    points = np.asarray(points, dtype=np.float64)
    factor = height / (height - (np.asarray(z, dtype=np.float64) - z0))
    return nadir + (points - nadir) * factor[:, None]


def orthorectify(src, dem_path, ground_to_pixel, nadir, height, z0, dest_path,
                 res, bounds, srs, block=512, progress=None):
    """
    Pour chaque pixel de sortie : lit Z dans le MNT, ramene le point sur le
    plan de reference, puis applique `ground_to_pixel` (affine 2x3).
    La sortie porte une bande alpha.
    """
    nb = src.RasterCount
    iw, ih = src.RasterXSize, src.RasterYSize
    bands = [src.GetRasterBand(i + 1).ReadAsArray() for i in range(nb)]

    xmin, ymin, xmax, ymax = bounds
    ow = int(math.ceil((xmax - xmin) / res))
    oh = int(math.ceil((ymax - ymin) / res))
    if ow <= 0 or oh <= 0:
        raise ValueError(u"Emprise de sortie vide.")
    wkt = spatial_ref(srs).ExportToWkt()

    # le MNT reste a sa resolution : on l'interpole au passage, bloc par bloc
    dem, dem_gt = read_dem(dem_path)

    out = gdal.GetDriverByName("GTiff").Create(
        dest_path, ow, oh, nb + 1, gdal.GDT_Byte,
        options=["COMPRESS=DEFLATE", "TILED=YES", "BIGTIFF=IF_SAFER",
                 "ALPHA=YES"])
    out.SetProjection(wkt)
    out.SetGeoTransform((xmin, res, 0.0, ymin + oh * res, 0.0, -res))

    a = ground_to_pixel
    xs = xmin + (np.arange(ow) + 0.5) * res
    for y0 in range(0, oh, block):
        y1 = min(oh, y0 + block)
        ys = (ymin + oh * res) - (np.arange(y0, y1) + 0.5) * res
        x = np.tile(xs, (y1 - y0, 1))
        y = np.repeat(ys[:, None], ow, axis=1)
        z = sample_dem(dem, dem_gt, x, y)

        factor = height / (height - (z - z0))
        fx = nadir[0] + (x - nadir[0]) * factor
        fy = nadir[1] + (y - nadir[1]) * factor
        u = a[0, 0] * fx + a[0, 1] * fy + a[0, 2] - 0.5
        v = a[1, 0] * fx + a[1, 1] * fy + a[1, 2] - 0.5

        valid = (u >= 0) & (u <= iw - 1) & (v >= 0) & (v <= ih - 1)
        u0 = np.clip(np.floor(u), 0, iw - 2).astype(np.int32)
        v0 = np.clip(np.floor(v), 0, ih - 2).astype(np.int32)
        du = np.clip(u - u0, 0, 1).astype(np.float32)
        dv = np.clip(v - v0, 0, 1).astype(np.float32)

        for index, band in enumerate(bands):
            value = (band[v0, u0] * (1 - du) * (1 - dv) +
                     band[v0, u0 + 1] * du * (1 - dv) +
                     band[v0 + 1, u0] * (1 - du) * dv +
                     band[v0 + 1, u0 + 1] * du * dv)
            out.GetRasterBand(index + 1).WriteArray(
                np.where(valid, value, 0).astype(np.uint8), 0, y0)
        out.GetRasterBand(nb + 1).WriteArray(
            np.where(valid, 255, 0).astype(np.uint8), 0, y0)

        if progress and progress(100.0 * y1 / oh) is False:
            break

    out.FlushCache()
    out = None
    return dest_path


def read_dem(path):
    """(altitudes float32 sans trous, geotransform)."""
    ds = gdal.Open(path)
    dem = ds.GetRasterBand(1).ReadAsArray().astype(np.float32)
    nodata = ds.GetRasterBand(1).GetNoDataValue()
    gt = ds.GetGeoTransform()
    ds = None
    bad = ~np.isfinite(dem) | (dem < -1000)
    if nodata is not None:
        bad |= dem == nodata
    if bad.any():
        dem[bad] = np.median(dem[~bad]) if (~bad).any() else 0.0
    return dem, gt


def sample_dem(dem, gt, x, y):
    """Altitude interpolee (bilineaire) aux coordonnees x, y."""
    h, w = dem.shape
    col = np.clip((np.asarray(x) - gt[0]) / gt[1] - 0.5, 0, w - 1.001)
    row = np.clip((np.asarray(y) - gt[3]) / gt[5] - 0.5, 0, h - 1.001)
    c0 = col.astype(np.int32)
    r0 = row.astype(np.int32)
    dc = col - c0
    dr = row - r0
    return (dem[r0, c0] * (1 - dc) * (1 - dr) + dem[r0, c0 + 1] * dc * (1 - dr) +
            dem[r0 + 1, c0] * (1 - dc) * dr + dem[r0 + 1, c0 + 1] * dc * dr)
