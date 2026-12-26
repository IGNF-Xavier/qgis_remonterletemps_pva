# -*- coding: utf-8 -*-
"""
Reconstitution de la prise de vue a partir de points d'appui en trois
dimensions, en numpy pur.

La correction du relief de georef.py suppose une prise de vue parfaitement
verticale et cherche la seule hauteur de vol. Ici on resout la camera complete
(position, les trois angles et, au choix, la focale) par les equations de
colinearite. Les points d'appui sont pris AU SOL : le LiDAR HD dit ou sont les
batiments et les arbres, qu'on ecarte, et quelle est l'altitude du reste.

Repere image : x vers la droite, y vers le haut, origine au point principal.
"""

import math

import numpy as np
from osgeo import gdal

from . import georef, matching

# focales des chambres aeriennes utilisees par l'IGN, en metres
FOCALS = (0.088, 0.125, 0.152, 0.210, 0.300)

# une prise de vue verticale ne penche jamais davantage (degres)
MAX_TILT = 6.0

# au-dela de cette hauteur au-dessus du sol, un pixel n'est pas "au sol"
GROUND_MAX_HEIGHT = 2.0


class Camera(object):
    """
    centre : (X, Y, Z) du point de vue ; angles : (omega, phi, kappa) en
    radians ; f : focale en pixels de l'image ; pp : point principal (u, v).
    """

    def __init__(self, centre, angles, f, pp):
        self.centre = np.array(centre, dtype=np.float64)
        self.angles = np.array(angles, dtype=np.float64)
        self.f = float(f)
        self.pp = (float(pp[0]), float(pp[1]))

    def rotation(self):
        """Matrice camera -> terrain : Rz(kappa) Ry(phi) Rx(omega)."""
        o, p, k = self.angles
        rx = np.array([[1, 0, 0], [0, math.cos(o), -math.sin(o)],
                       [0, math.sin(o), math.cos(o)]])
        ry = np.array([[math.cos(p), 0, math.sin(p)], [0, 1, 0],
                       [-math.sin(p), 0, math.cos(p)]])
        rz = np.array([[math.cos(k), -math.sin(k), 0],
                       [math.sin(k), math.cos(k), 0], [0, 0, 1]])
        return rz.dot(ry).dot(rx)

    def project(self, x, y, z):
        """Coordonnees image (u, v) des points terrain."""
        r = self.rotation()
        dx = np.asarray(x, dtype=np.float64) - self.centre[0]
        dy = np.asarray(y, dtype=np.float64) - self.centre[1]
        dz = np.asarray(z, dtype=np.float64) - self.centre[2]
        qx = r[0, 0] * dx + r[1, 0] * dy + r[2, 0] * dz
        qy = r[0, 1] * dx + r[1, 1] * dy + r[2, 1] * dz
        depth = -(r[0, 2] * dx + r[1, 2] * dy + r[2, 2] * dz)
        depth = np.maximum(depth, 1.0)
        return (self.pp[0] + self.f * qx / depth,
                self.pp[1] - self.f * qy / depth)

    def params(self, free_focal):
        base = list(self.centre) + list(self.angles)
        return np.array(base + ([math.log(self.f)] if free_focal else []))

    def with_params(self, p):
        f = math.exp(p[6]) if len(p) > 6 else self.f
        return Camera(p[:3], p[3:6], f, self.pp)


def initial_camera(affine, pp, f_px, ground_z):
    """
    Camera verticale reproduisant une affine pixel -> terrain.
    affine : 2x3 ; pp : point principal ; ground_z : altitude moyenne.
    """
    scale = math.sqrt(abs(np.linalg.det(affine[:, :2])))
    kappa = math.atan2(affine[1, 0], affine[0, 0])
    nadir = matching.apply(affine, [pp])[0]
    return Camera((nadir[0], nadir[1], ground_z + scale * f_px),
                  (0.0, 0.0, kappa), f_px, pp)


# --------------------------------------------------------------------------
# resolution
# --------------------------------------------------------------------------
_STEPS = (0.5, 0.5, 0.5, 1e-4, 1e-4, 1e-4, 1e-4)
_TILT_SIGMA = math.radians(2.0)    # une prise de vue IGN est quasi verticale


def _residuals(camera, p, ground, pixels, weights):
    cam = camera.with_params(p)
    u, v = cam.project(ground[:, 0], ground[:, 1], ground[:, 2])
    res = np.concatenate([(u - pixels[:, 0]) * weights,
                          (v - pixels[:, 1]) * weights])
    # rappel discret vers la verticale, exprime en "pixels"
    return np.concatenate([res, p[3:5] / _TILT_SIGMA * 2.0])


def _levenberg(camera, ground, pixels, weights, free_focal, iterations=25):
    p = camera.params(free_focal)
    r = _residuals(camera, p, ground, pixels, weights)
    cost = float(r.dot(r))
    damping = 1e-3
    for _ in range(iterations):
        jac = np.empty((r.size, p.size))
        for i in range(p.size):
            q = p.copy()
            q[i] += _STEPS[i]
            jac[:, i] = (_residuals(camera, q, ground, pixels, weights) - r) / _STEPS[i]
        a = jac.T.dot(jac)
        g = jac.T.dot(r)
        try:
            delta = np.linalg.solve(a + damping * np.diag(np.diag(a) + 1e-9), -g)
        except np.linalg.LinAlgError:
            break
        q = p + delta
        r2 = _residuals(camera, q, ground, pixels, weights)
        cost2 = float(r2.dot(r2))
        if cost2 < cost:
            converged = cost - cost2 < 1e-6 * cost
            p, r, cost = q, r2, cost2
            damping = max(damping / 3.0, 1e-7)
            if converged:
                break
        else:
            damping *= 5.0
            if damping > 1e6:
                break
    return camera.with_params(p)


def tilt(camera):
    """Ecart a la verticale, en degres."""
    return math.degrees(float(np.hypot(*camera.angles[:2])))


def errors(camera, ground, pixels):
    u, v = camera.project(ground[:, 0], ground[:, 1], ground[:, 2])
    return np.hypot(u - pixels[:, 0], v - pixels[:, 1])


def resect(camera, ground, pixels, tol, free_focal=False, trials=300):
    """
    Camera la plus consensuelle (RANSAC puis moindres carres reponderes).
    ground : (n, 3) ; pixels : (n, 2) ; tol : ecart admis en pixels.
    Retourne (camera, masque des points retenus) ou (None, None).
    """
    n = len(ground)
    if n < 8:
        return None, None
    ground = np.asarray(ground, dtype=np.float64)
    pixels = np.asarray(pixels, dtype=np.float64)
    rng = np.random.RandomState(1)          # resultat reproductible
    best, best_score = None, None
    for _ in range(trials):
        pick = rng.choice(n, 4, replace=False)
        cam = _levenberg(camera, ground[pick], pixels[pick], np.ones(4), False, 8)
        if tilt(cam) > MAX_TILT:
            continue                        # tirage sur de faux appuis
        err = errors(cam, ground, pixels)
        inl = err < tol
        score = float(np.minimum(err / tol, 1.0).sum())
        if best_score is None or score < best_score:
            best, best_score = (cam, inl), score
    if best is None:
        return None, None
    cam, inl = best
    for _ in range(4):
        if inl.sum() < 8:
            return None, None
        err = errors(cam, ground[inl], pixels[inl])
        weights = np.minimum(1.0, (tol / 2.0) / np.maximum(err, 1e-9)) ** 0.5
        cam = _levenberg(cam, ground[inl], pixels[inl], weights, free_focal)
        new = errors(cam, ground, pixels) < tol
        if np.array_equal(new, inl):
            break
        inl = new
    return cam, inl


# --------------------------------------------------------------------------
# images
# --------------------------------------------------------------------------
def sample_image(band, u, v):
    """Lecture bilineaire ; retourne (valeurs, masque des points dans l'image)."""
    h, w = band.shape
    u = u - 0.5
    v = v - 0.5
    valid = (u >= 0) & (u <= w - 1) & (v >= 0) & (v <= h - 1)
    u0 = np.clip(np.floor(u), 0, w - 2).astype(np.int32)
    v0 = np.clip(np.floor(v), 0, h - 2).astype(np.int32)
    du = np.clip(u - u0, 0, 1).astype(np.float32)
    dv = np.clip(v - v0, 0, 1).astype(np.float32)
    value = (band[v0, u0] * (1 - du) * (1 - dv) + band[v0, u0 + 1] * du * (1 - dv) +
             band[v0 + 1, u0] * (1 - du) * dv + band[v0 + 1, u0 + 1] * du * dv)
    return value.astype(np.float32), valid


def grid_axes(grid):
    xs = grid.xmin + (np.arange(grid.w) + 0.5) * grid.res
    ys = grid.ymax - (np.arange(grid.h) + 0.5) * grid.res
    return np.meshgrid(xs, ys)


def rectify(band, camera, z, grid, box):
    """
    Cliche redresse sur la grille. z : altitudes aux noeuds de la grille ;
    box : (u0, v0, u1, v1), partie utile du cliche (sans les bords du film).
    Retourne (niveaux de gris, masque).
    """
    x, y = grid_axes(grid)
    u, v = camera.project(x, y, z)
    value, valid = sample_image(band, u, v)
    valid &= (u >= box[0]) & (u <= box[2]) & (v >= box[1]) & (v <= box[3])
    value[~valid] = 0
    return value, valid


def _between(nodes, step, rows, cols):
    """Interpolation bilineaire d'une grille de noeuds espaces de `step` pixels."""
    fy = np.arange(rows, dtype=np.float32) / step
    fx = np.arange(cols, dtype=np.float32) / step
    y0, x0 = fy.astype(np.int32), fx.astype(np.int32)
    fy, fx = (fy - y0)[:, None], fx - x0
    top = nodes[y0][:, x0] * (1 - fx) + nodes[y0][:, x0 + 1] * fx
    low = nodes[y0 + 1][:, x0] * (1 - fx) + nodes[y0 + 1][:, x0 + 1] * fx
    return top * (1 - fy) + low * fy


def orthorectify(src, camera, dem, dem_gt, box, dest_path, res, bounds, wkt,
                 block=512, progress=None):
    """
    Ortho du cliche par la camera reconstituee. camera : exprimee dans les
    pixels de `src` ; box : partie utile de `src` ; la sortie porte une bande
    alpha.
    """
    nb = src.RasterCount
    bands = [src.GetRasterBand(i + 1).ReadAsArray() for i in range(nb)]
    xmin, ymin, xmax, ymax = bounds
    ow = int(math.ceil((xmax - xmin) / res))
    oh = int(math.ceil((ymax - ymin) / res))
    if ow <= 0 or oh <= 0:
        raise ValueError(u"Emprise de sortie vide.")
    out = gdal.GetDriverByName("GTiff").Create(
        dest_path, ow, oh, nb + 1, gdal.GDT_Byte,
        options=["COMPRESS=DEFLATE", "TILED=YES", "BIGTIFF=IF_SAFER",
                 "ALPHA=YES"])
    out.SetProjection(wkt)
    out.SetGeoTransform((xmin, res, 0.0, ymin + oh * res, 0.0, -res))

    # la projection est calculee a peu pres tous les metres, soit la maille du
    # relief, puis interpolee : la faire a chaque pixel ne precise rien
    step = max(1, int(1.0 / res))
    for y0 in range(0, oh, block):
        y1 = min(oh, y0 + block)
        nx = xmin + (np.arange(0, ow + step, step) + 0.5) * res
        ny = (ymin + oh * res) - (np.arange(y0, y1 + step, step) + 0.5) * res
        x, y = np.meshgrid(nx, ny)
        nu, nv = camera.project(x, y, georef.sample_dem(dem, dem_gt, x, y))
        u = _between(nu, step, y1 - y0, ow)
        v = _between(nv, step, y1 - y0, ow)
        inside = (u >= box[0]) & (u <= box[2]) & (v >= box[1]) & (v <= box[3])
        for index, band in enumerate(bands):
            value, valid = sample_image(band, u, v)
            out.GetRasterBand(index + 1).WriteArray(
                np.where(valid & inside, value, 0).astype(np.uint8), 0, y0)
        out.GetRasterBand(nb + 1).WriteArray(
            np.where(valid & inside, 255, 0).astype(np.uint8), 0, y0)
        if progress and progress(100.0 * y1 / oh) is False:
            break

    out.FlushCache()
    out = None
    return dest_path


def footprint(camera, box, z):
    """Emprise au sol de la partie utile du cliche, sur le plan d'altitude z."""
    r = camera.rotation()
    xs, ys = [], []
    for u, v in ((box[0], box[1]), (box[2], box[1]), (box[2], box[3]),
                 (box[0], box[3])):
        ray = r.dot([u - camera.pp[0], camera.pp[1] - v, -camera.f])
        t = (z - camera.centre[2]) / ray[2]
        xs.append(camera.centre[0] + t * ray[0])
        ys.append(camera.centre[1] + t * ray[1])
    return (min(xs), min(ys), max(xs), max(ys))


# --------------------------------------------------------------------------
# points d'appui
# --------------------------------------------------------------------------
def control_points(rect, mask, reference, ground, grid, tile, step, search,
                   min_sharp=1.04, offset=0, is_canceled=None):
    """
    Compare le cliche redresse a l'ortho, fenetre par fenetre, sur les seuls
    contours au sol. Retourne (vu, vrai) : position des points dans le cliche
    redresse et position des memes points dans l'ortho, en coordonnees terrain.
    """
    ft = matching.features(rect, mask)
    fr = matching.features(reference)
    if ground is not None:
        ft = ft * ground
        fr = fr * ground
    seen, true = [], []
    start = search + offset
    for iy in range(start, grid.h - tile - search, step):
        if is_canceled and is_canceled():
            break
        for ix in range(start, grid.w - tile - search, step):
            tpl = ft[iy:iy + tile, ix:ix + tile]
            energy = np.abs(tpl)
            if (energy > 0.05).mean() < 0.12 or mask[iy:iy + tile, ix:ix + tile].mean() < 0.9:
                continue
            window = fr[iy - search:iy + tile + search, ix - search:ix + tile + search]
            surface = matching.Reference.from_features(window).correlate_full(tpl)
            if surface is None:
                continue
            x, y, _peak, sharp = matching.best_peak(surface)
            if sharp < min_sharp or min(x, y) < 1 or max(x, y) > 2 * search - 1:
                continue
            total = float(energy.sum())
            cx = float((energy.sum(axis=0) * np.arange(tile)).sum()) / total
            cy = float((energy.sum(axis=1) * np.arange(tile)).sum()) / total
            sx = grid.xmin + (ix + cx + 0.5) * grid.res
            sy = grid.ymax - (iy + cy + 0.5) * grid.res
            seen.append((sx, sy))
            true.append((sx + (x - search) * grid.res, sy - (y - search) * grid.res))
    return np.array(seen).reshape(-1, 2), np.array(true).reshape(-1, 2)


def ground_mask(height_above_ground):
    """Vrai au sol, avec une marge d'un pixel autour de ce qui en depasse."""
    above = height_above_ground > GROUND_MAX_HEIGHT
    grown = above.copy()
    grown[1:, :] |= above[:-1, :]
    grown[:-1, :] |= above[1:, :]
    grown[:, 1:] |= above[:, :-1]
    grown[:, :-1] |= above[:, 1:]
    return ~grown


# --------------------------------------------------------------------------
# zones de controle
# --------------------------------------------------------------------------
ZONE = 200.0                 # cote d'une zone, en metres
ENOUGH = 30                  # fenetres de controle pour pouvoir comparer
MARGIN = 2.0                 # points de pourcentage a gagner pour changer


def control_zone(x, y):
    """Vrai dans une zone sur quatre : elle juge, elle ne sert pas a ajuster."""
    return (np.floor(x / ZONE) + 2 * np.floor(y / ZONE)) % 4 == 1


def score(found, grid):
    """
    found : {nom: (vu, vrai)} mesures de plusieurs images sur la meme grille.
    Retourne ({nom: part en % des fenetres de controle a moins de 3 m}, nombre
    de fenetres). Une fenetre qu'une image ne sait pas apparier compte contre
    elle.
    """
    errors_by_window = {}
    for name, (seen, true) in found.items():
        keep = control_zone(true[:, 0], true[:, 1])
        for s, t in zip(seen[keep], true[keep]):
            key = (int(round((s[0] - grid.xmin) / (48 * grid.res))),
                   int(round((grid.ymax - s[1]) / (48 * grid.res))))
            errors_by_window.setdefault(key, {})[name] = float(np.hypot(*(t - s)))
    total = len(errors_by_window)
    share = dict((name, 100.0 * sum(1 for w in errors_by_window.values()
                                    if w.get(name, 1e9) < 3.0) / max(1, total))
                 for name in found)
    return share, total


def measure(image, mask, scene):
    """Fenetres au sol d'une image posee sur la grille : (vu, vrai)."""
    return control_points(image, mask, scene.ortho, scene.ground, scene.grid,
                          96, 48, 30, offset=19)


# --------------------------------------------------------------------------
# estimation complete
# --------------------------------------------------------------------------
# (vignette, pas, recherche) en pixels de la grille, ecart admis en metres
PASSES = ((160, 80, 60, 10.0), (96, 48, 24, 5.0), (80, 40, 10, 3.0),
          (64, 32, 8, 3.0))

class Scene(object):
    """
    band : cliche en niveaux de gris ; box : sa partie utile ; grid : grille au
    sol ; ortho : ortho actuelle sur cette grille ; dem, dem_gt : altitudes du
    sol ; ground : masque du sol sur la grille (ou None).
    """

    def __init__(self, band, box, grid, ortho, dem, dem_gt, ground=None):
        self.band, self.box, self.grid = band, box, grid
        self.ortho, self.dem, self.dem_gt, self.ground = ortho, dem, dem_gt, ground
        x, y = grid_axes(grid)
        self.z = georef.sample_dem(dem, dem_gt, x, y)
        self.z_ref = float(np.median(self.z))

    def points(self, camera, tile, step, search, offset=0, is_canceled=None):
        """Points d'appui vus par cette camera : (terrain (n, 3), pixels (n, 2))."""
        rect, mask = rectify(self.band, camera, self.z, self.grid, self.box)
        seen, true = control_points(rect, mask, self.ortho, self.ground, self.grid,
                                    tile, step, search, offset=offset,
                                    is_canceled=is_canceled)
        if not len(seen):
            return np.empty((0, 3)), np.empty((0, 2))
        zs = georef.sample_dem(self.dem, self.dem_gt, seen[:, 0], seen[:, 1])
        pixels = np.stack(camera.project(seen[:, 0], seen[:, 1], zs), axis=1)
        zt = georef.sample_dem(self.dem, self.dem_gt, true[:, 0], true[:, 1])
        return np.column_stack([true, zt]), pixels


class Estimate(object):
    camera = None
    focal = 0.0          # m
    points = 0
    kept = 0
    median = 0.0         # m
    height = 0.0         # m au-dessus du sol moyen


def _other_focal(camera, f_px, z_ref):
    """Meme image au sol, autre focale : la hauteur suit en proportion."""
    centre = camera.centre.copy()
    centre[2] = z_ref + (centre[2] - z_ref) * f_px / camera.f
    return Camera(centre, camera.angles, f_px, camera.pp)


def estimate(scene, affine, pp, pitch, focals=FOCALS, is_canceled=None,
             progress=None):
    """
    Camera du cliche. affine : pixel -> terrain du calage de depart ; pitch :
    taille d'un pixel du cliche sur le film (m). A chaque passe, toutes les
    focales sont essayees sur les memes points et la plus coherente est gardee.
    Retourne un Estimate, ou None.
    """
    start = focals[0] if len(focals) == 1 else 0.210
    camera = initial_camera(affine, pp, start / pitch, scene.z_ref)
    out = None
    for index, (tile, step, search, tol) in enumerate(PASSES):
        if is_canceled and is_canceled():
            return None
        ground, pixels = scene.points(camera, tile, step, search,
                                      offset=7 if tile <= 64 else 0,
                                      is_canceled=is_canceled)
        gsd = (camera.centre[2] - scene.z_ref) / camera.f
        best = None
        for focal in focals:
            start = _other_focal(camera, focal / pitch, scene.z_ref)
            found, inliers = resect(start, ground, pixels, tol / gsd, trials=120)
            if found is None:
                continue
            err = errors(found, ground, pixels) * gsd
            cost = float(np.minimum(err / tol, 1.0).sum())
            if best is None or cost < best[0]:
                best = (cost, focal, found, inliers, err)
        if best is None:
            return None
        _cost, focal, camera, inliers, err = best
        out = Estimate()
        out.camera, out.focal = camera, focal
        out.points, out.kept = len(ground), int(inliers.sum())
        out.median = float(np.median(err[inliers]))
        out.height = float(camera.centre[2] - scene.z_ref)
        if progress:
            progress(100.0 * (index + 1) / len(PASSES))
    return out


def reliable(found, scale):
    """La camera est-elle assez etayee et plausible pour remplacer le calage ?"""
    if found is None:
        return False
    nominal = found.focal * scale if scale else found.height
    return (found.kept >= max(60, 0.2 * found.points) and found.median <= 2.2
            and tilt(found.camera) < MAX_TILT
            and 0.75 < found.height / nominal < 1.3)
