# -*- coding: utf-8 -*-
"""
Recalage d'un cliche ancien sur l'ortho actuelle, en numpy pur.

Entre un cliche de 1950 et l'ortho d'aujourd'hui, la radiometrie n'a rien de
commun et une bonne partie du paysage a change. On ne compare donc pas des
niveaux de gris mais l'ORIENTATION DES CONTOURS : chaque pixel devient un
nombre complexe exp(2i.theta) pondere par la force du gradient. Le doublement
de l'angle rend la mesure insensible a l'inversion de contraste, et la
correlation se calcule par FFT.

Deux temps :

  1. recherche globale (rotation, echelle, decalage) a basse resolution ;
  2. appariement de vignettes, puis ajustement robuste d'une similitude.

Le resultat n'est accepte que si suffisamment de vignettes s'accordent sur la
meme similitude ; sinon on le dit, et le calage initial est conserve.

Le modele s'exprime terrain -> terrain : une matrice 2x3 qui corrige les
coordonnees issues du calage initial.
"""

import math

import numpy as np
from osgeo import gdal

# echantillonnage de la recherche globale
COARSE_FACTOR = 3
ANGLES = (-4.0, -2.0, 0.0, 2.0, 4.0)
SCALES = (0.92, 0.96, 1.0, 1.04, 1.08)

# Acceptation. Valeurs etablies en comparant, sur sept cliches, la bonne ortho
# et une ortho prise volontairement 6 km a cote : la contre-epreuve sur le
# cliche entier vaut 7,6 a 23 quand le calage est juste, au plus 3,6 quand il
# est faux.
CONTRAST_MIN = 6.5


class Grid(object):
    """Grille nord en haut : origine (xmin, ymax), pas res, taille (w, h)."""

    def __init__(self, xmin, ymin, xmax, ymax, res):
        self.res = float(res)
        self.xmin = float(xmin)
        self.ymax = float(ymax)
        self.w = max(8, int(math.ceil((xmax - xmin) / self.res)))
        self.h = max(8, int(math.ceil((ymax - ymin) / self.res)))

    def bounds(self):
        return (self.xmin, self.ymax - self.h * self.res,
                self.xmin + self.w * self.res, self.ymax)


# --------------------------------------------------------------------------
# similitudes 2x3
# --------------------------------------------------------------------------
def similarity(angle_deg=0.0, scale=1.0, shift=(0.0, 0.0), centre=(0.0, 0.0)):
    """Rotation (sens trigo) et homothetie autour de `centre`, puis decalage."""
    a = math.radians(angle_deg)
    c, s = scale * math.cos(a), scale * math.sin(a)
    cx, cy = centre
    return np.array([[c, -s, cx - c * cx + s * cy + shift[0]],
                     [s, c, cy - s * cx - c * cy + shift[1]]])


def apply(T, pts):
    pts = np.asarray(pts, dtype=np.float64)
    return pts.dot(T[:, :2].T) + T[:, 2]


def compose(A, B):
    """A o B : B d'abord, puis A."""
    M = np.vstack([A, [0, 0, 1]]).dot(np.vstack([B, [0, 0, 1]]))
    return M[:2, :]


def fit_similarity(src, dst):
    """Similitude aux moindres carres src -> dst (au moins 2 points)."""
    src = np.asarray(src, dtype=np.float64)
    dst = np.asarray(dst, dtype=np.float64)
    ms, md = src.mean(axis=0), dst.mean(axis=0)
    s, d = src - ms, dst - md
    den = float((s ** 2).sum())
    if den <= 0:
        return None
    a = float((s * d).sum()) / den
    b = float((s[:, 0] * d[:, 1] - s[:, 1] * d[:, 0]).sum()) / den
    M = np.array([[a, -b], [b, a]])
    t = md - M.dot(ms)
    return np.array([[a, -b, t[0]], [b, a, t[1]]])


def ransac_similarity(src, dst, tol, max_scale=0.12, max_angle=10.0):
    """
    Similitude la plus consensuelle. Les hypotheses sont toutes les paires de
    points (au plus quelques milliers) : le resultat est donc deterministe.
    Retourne (T, masque_inliers) ou (None, None).
    """
    n = len(src)
    if n < 3:
        return None, None
    src = np.asarray(src, dtype=np.float64)
    dst = np.asarray(dst, dtype=np.float64)
    best, best_score = None, None
    for i in range(n - 1):
        for j in range(i + 1, n):
            T = fit_similarity(src[[i, j]], dst[[i, j]])
            if T is None:
                continue
            scale = math.hypot(T[0, 0], T[1, 0])
            angle = math.degrees(math.atan2(T[1, 0], T[0, 0]))
            if abs(scale - 1.0) > max_scale or abs(angle) > max_angle:
                continue
            err = np.linalg.norm(apply(T, src) - dst, axis=1)
            inl = err < tol
            score = (int(inl.sum()), -float(err[inl].sum()))
            if best_score is None or score > best_score:
                best, best_score = inl, score
    if best is None or best.sum() < 3:
        return None, None
    for _ in range(3):
        T = fit_similarity(src[best], dst[best])
        err = np.linalg.norm(apply(T, src) - dst, axis=1)
        new = err < tol
        if new.sum() < 3 or np.array_equal(new, best):
            break
        best = new
    return fit_similarity(src[best], dst[best]), best


# --------------------------------------------------------------------------
# images
# --------------------------------------------------------------------------
def warp_to_grid(src_ds, gcps, srs_wkt, grid):
    """
    Projette l'image (pixels + GCP) sur la grille.
    Retourne (niveaux de gris float32, masque booleen).
    """
    vrt = gdal.Translate("", src_ds, format="VRT", GCPs=gcps, outputSRS=srs_wkt)
    out = gdal.Warp("", vrt, format="MEM", dstSRS=srs_wkt, outputBounds=grid.bounds(),
                    width=grid.w, height=grid.h, resampleAlg="bilinear",
                    polynomialOrder=1, dstAlpha=True)
    arr = out.GetRasterBand(1).ReadAsArray().astype(np.float32)
    alpha = out.GetRasterBand(out.RasterCount).ReadAsArray()
    return arr, alpha > 127


def read_gray(path_or_ds):
    ds = gdal.Open(path_or_ds) if isinstance(path_or_ds, str) else path_or_ds
    arr = ds.GetRasterBand(1).ReadAsArray().astype(np.float32)
    if ds.RasterCount >= 3:
        for b in (2, 3):
            arr += ds.GetRasterBand(b).ReadAsArray().astype(np.float32)
        arr /= 3.0
    return arr


def _box(a, r):
    """Moyenne glissante (2r+1) x (2r+1) par image integrale."""
    if r < 1:
        return a
    k = 2 * r + 1
    p = np.pad(a, ((r + 1, r), (r + 1, r)), mode="edge")
    c = p.cumsum(axis=0, dtype=np.float64).cumsum(axis=1)
    s = c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]
    return (s / (k * k)).astype(np.float32)


def features(img, mask=None, smooth=1):
    """Champ complexe des orientations de contour."""
    a = _box(img.astype(np.float32), smooth)
    gy, gx = np.gradient(a)
    g = gx + 1j * gy
    mag2 = (g.real ** 2 + g.imag ** 2)
    valid = mag2 if mask is None else mag2[mask]
    t2 = float(np.median(valid)) + 1e-6 if valid.size else 1.0
    f = (g * g) / (mag2 + t2)
    f = f.astype(np.complex64)
    if mask is not None:
        # on rogne le bord du cliche : son contour serait le gradient le plus
        # net de l'image et n'existe pas sur le terrain
        core = _box(mask.astype(np.float32), 4) > 0.999
        f[~core] = 0
    return f


def _fft_size(n):
    best = 1 << int(math.ceil(math.log2(max(2, n))))
    for m in (3 * best // 4, 5 * best // 8, 9 * best // 16):
        if n <= m < best:
            best = m
    return best


class Reference(object):
    """Reference preparee : sa FFT et son energie sont reutilisees."""

    def __init__(self, img):
        self._set(features(img))

    @classmethod
    def from_features(cls, f):
        """Reference a partir d'un champ deja calcule (et eventuellement masque)."""
        ref = cls.__new__(cls)
        ref._set(f)
        return ref

    def _set(self, f):
        self.f = f
        self.h, self.w = f.shape
        self._cache = {}

    def _spectra(self, shape):
        if shape not in self._cache:
            self._cache[shape] = (
                np.fft.fft2(self.f, s=shape),
                np.fft.fft2(np.abs(self.f) ** 2, s=shape))
        return self._cache[shape]

    def correlate_full(self, tpl):
        """
        Comme correlate, pour un gabarit presque entierement rempli : l'energie
        de la reference se lit alors dans une image integrale, ce qui epargne
        la moitie des transformees.
        """
        th, tw = tpl.shape
        if th > self.h or tw > self.w:
            return None
        energy = float((np.abs(tpl) ** 2).sum())
        if energy <= 0:
            return None
        shape = (_fft_size(self.h), _fft_size(self.w))
        spectrum = np.fft.fft2(self.f, s=shape)
        num = np.fft.ifft2(spectrum * np.conj(np.fft.fft2(tpl, s=shape))).real
        total = np.zeros((self.h + 1, self.w + 1))
        total[1:, 1:] = (np.abs(self.f) ** 2).cumsum(axis=0, dtype=np.float64).cumsum(axis=1)
        den = (total[th:, tw:] - total[:-th, tw:] - total[th:, :-tw] + total[:-th, :-tw])
        nh, nw = self.h - th + 1, self.w - tw + 1
        return num[:nh, :nw] / np.sqrt(np.maximum(den, 1e-3) * energy)

    def correlate(self, tpl):
        """
        Score normalise pour chaque position du coin haut-gauche de `tpl`
        entierement contenu dans la reference. Retourne un tableau 2D reel.
        """
        th, tw = tpl.shape
        if th > self.h or tw > self.w:
            return None
        shape = (_fft_size(self.h), _fft_size(self.w))
        F, E = self._spectra(shape)
        T = np.fft.fft2(tpl, s=shape)
        M = np.fft.fft2((np.abs(tpl) > 0).astype(np.float32), s=shape)
        num = np.fft.ifft2(F * np.conj(T)).real
        den = np.fft.ifft2(E * np.conj(M)).real
        nh, nw = self.h - th + 1, self.w - tw + 1
        energy = float((np.abs(tpl) ** 2).sum())
        if energy <= 0:
            return None
        return (num[:nh, :nw] /
                np.sqrt(np.maximum(den[:nh, :nw], 1e-3) * energy))


def best_peak(score, exclude=6):
    """(x, y, valeur, netteté) avec precision sous-pixel. netteté = pic / 2e pic."""
    iy, ix = np.unravel_index(int(np.argmax(score)), score.shape)
    peak = float(score[iy, ix])
    other = score.copy()
    other[max(0, iy - exclude):iy + exclude + 1,
          max(0, ix - exclude):ix + exclude + 1] = -np.inf
    second = float(other.max()) if np.isfinite(other.max()) else 0.0
    sharp = peak / max(second, 1e-6) if peak > 0 else 0.0

    def sub(a, b, c):
        d = a - 2 * b + c
        return 0.0 if abs(d) < 1e-12 else max(-0.5, min(0.5, 0.5 * (a - c) / d))

    dx = dy = 0.0
    if 0 < ix < score.shape[1] - 1:
        dx = sub(score[iy, ix - 1], peak, score[iy, ix + 1])
    if 0 < iy < score.shape[0] - 1:
        dy = sub(score[iy - 1, ix], peak, score[iy + 1, ix])
    return ix + dx, iy + dy, peak, sharp


# --------------------------------------------------------------------------
# recalage
# --------------------------------------------------------------------------
class Result(object):
    def __init__(self):
        self.ok = False
        self.T = None             # correction terrain -> terrain
        self.ties = []            # [((x, y) initial), ((x, y) corrige)]
        self.inliers = 0
        self.tested = 0
        self.rms = 0.0
        self.shift = 0.0          # deplacement du centre (m)
        self.angle = 0.0
        self.scale = 1.0
        self.contrast = 0.0       # contre-epreuve sur le cliche entier
        self.quarter = 0          # quart de tour ajoute (orientation absente)
        self.reason = u""

    @property
    def quality(self):
        if not self.ok:
            return u"non fiable"
        if self.inliers >= max(16, 0.5 * self.tested) or self.contrast >= 12.0:
            return u"bon"
        return u"correct"


def _moved(gcps, T):
    out = []
    for g in gcps:
        x, y = apply(T, [(g.GCPX, g.GCPY)])[0]
        out.append(gdal.GCP(float(x), float(y), 0.0, g.GCPPixel, g.GCPLine))
    return out


def match(src_ds, gcps, centre, srs_wkt, ref_path, ref_grid, footprint,
          quarters=(0,), feedback=None, is_canceled=None, progress=None):
    """
    src_ds    : vignette du cliche (pixels bruts, sans georeferencement)
    gcps      : calage initial de cette vignette
    centre    : centre du cliche (CRS projete)
    ref_path  : ortho de reference couvrant ref_grid
    footprint : (xmin, ymin, xmax, ymax) du calage initial
    quarters  : quarts de tour a essayer (0,) si l'orientation est connue
    """
    res_out = Result()
    say = feedback or (lambda _m: None)
    stop = is_canceled or (lambda: False)
    prog = progress or (lambda _v: None)

    ref_full = read_gray(ref_path)
    if ref_full.shape != (ref_grid.h, ref_grid.w):
        res_out.reason = u"ortho de reference inattendue"
        return res_out
    r = ref_grid.res

    # ---- 1. recherche globale ----------------------------------------------
    f = COARSE_FACTOR
    h, w = (ref_grid.h // f) * f, (ref_grid.w // f) * f
    small_ref = ref_full[:h, :w].reshape(h // f, f, w // f, f).mean(axis=(1, 3))
    coarse = Reference(small_ref)
    cres = r * f

    def try_pose(angle, scale, quarter):
        T = similarity(angle + 90.0 * quarter, scale, centre=centre)
        xmin, ymin, xmax, ymax = footprint
        corners = apply(T, [(xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax)])
        g = Grid(corners[:, 0].min(), corners[:, 1].min(),
                 corners[:, 0].max(), corners[:, 1].max(), cres)
        img, mask = warp_to_grid(src_ds, _moved(gcps, T), srs_wkt, g)
        score = coarse.correlate(features(img, mask))
        if score is None:
            return None
        x, y, peak, sharp = best_peak(score)
        # decalage terrain entre la position trouvee et la position supposee
        dx = ref_grid.xmin + x * cres - g.xmin
        dy = (ref_grid.ymax - y * cres) - g.ymax
        return (peak, sharp, angle, scale, quarter, dx, dy)

    poses = []
    total = len(quarters) * (len(ANGLES) * len(SCALES))
    done = 0
    for quarter in quarters:
        for angle in ANGLES:
            for scale in SCALES:
                if stop():
                    res_out.reason = u"annule"
                    return res_out
                p = try_pose(angle, scale, quarter)
                if p is not None:
                    poses.append(p)
                done += 1
                prog(60.0 * done / total)
    if not poses:
        res_out.reason = u"cliche plus grand que la zone de recherche"
        return res_out

    poses.sort(key=lambda p: -p[0])
    candidates = [poses[0]]
    for p in poses[1:]:
        if len(candidates) >= 3:
            break
        if all(abs(p[2] - c[2]) > 2 or abs(p[3] - c[3]) > 0.04 or
               p[4] != c[4] or
               math.hypot(p[5] - c[5], p[6] - c[6]) > 10 * cres
               for c in candidates):
            candidates.append(p)

    # ---- 2. vignettes ------------------------------------------------------
    best = None
    for rank, (peak, sharp, angle, scale, quarter, dx, dy) in enumerate(candidates):
        if stop():
            res_out.reason = u"annule"
            return res_out
        T0 = similarity(angle + 90.0 * quarter, scale, (dx, dy), centre)
        out = _tiles(src_ds, gcps, T0, footprint, srs_wkt, ref_full, ref_grid)
        prog(60.0 + 40.0 * (rank + 1) / len(candidates))
        if out is None:
            continue
        T, src, dst, inl, tested = out
        key = (int(inl.sum()), peak)
        if best is None or key > best[0]:
            best = (key, T, src, dst, inl, tested, quarter, peak, sharp)
        # consensus net : inutile d'essayer les autres hypotheses
        if inl.sum() >= 10 and inl.sum() >= 0.35 * tested:
            break

    if best is None:
        res_out.reason = u"trop peu de details communs avec l'ortho actuelle"
        return res_out

    _key, T, src, dst, inl, tested, quarter, peak, sharp = best

    # seconde passe depuis la pose trouvee : un calage juste y gagne des
    # vignettes (moins de distorsion entre elles), un calage faux n'en gagne pas
    again = _tiles(src_ds, gcps, T, footprint, srs_wkt, ref_full, ref_grid,
                   search_m=30.0)
    if again is not None and int(again[3].sum()) >= int(inl.sum()):
        T, src, dst, inl, tested = again

    res_out.inliers = int(inl.sum())
    res_out.tested = tested
    res_out.quarter = quarter
    err = np.linalg.norm(apply(T, src[inl]) - dst[inl], axis=1)
    res_out.rms = float(math.sqrt((err ** 2).mean())) if len(err) else 0.0
    res_out.T = T
    res_out.ties = list(zip(map(tuple, src[inl]), map(tuple, dst[inl])))
    moved = apply(T, [centre])[0]
    res_out.shift = float(math.hypot(moved[0] - centre[0], moved[1] - centre[1]))
    res_out.angle = math.degrees(math.atan2(T[1, 0], T[0, 0])) - 90.0 * quarter
    res_out.angle = (res_out.angle + 180.0) % 360.0 - 180.0
    res_out.scale = float(math.hypot(T[0, 0], T[1, 0]))

    res_out.contrast, off = _verify(src_ds, gcps, T, footprint, srs_wkt,
                                    ref_full, ref_grid)
    need = max(8, int(0.2 * tested))
    spread = _spread(dst[inl], footprint)
    say(u"  appariement : %d vignettes concordantes sur %d, ecart type %.1f m, "
        u"contraste %.1f (decalage %.0f m)"
        % (res_out.inliers, tested, res_out.rms, res_out.contrast, off))
    if res_out.inliers < need:
        res_out.reason = (u"seulement %d vignettes concordantes (il en faut %d)"
                          % (res_out.inliers, need))
    elif spread < 0.12:
        res_out.reason = u"les points d'appui sont tous au meme endroit"
    elif (res_out.contrast < CONTRAST_MIN and
          res_out.inliers < max(16, 0.5 * tested)):
        res_out.reason = (u"la contre-epreuve ne confirme pas le calage "
                          u"(contraste %.1f)" % res_out.contrast)
    else:
        res_out.ok = True
    return res_out


def _spread(pts, footprint):
    """Part de l'emprise couverte par le rectangle englobant les points."""
    if len(pts) < 3:
        return 0.0
    xmin, ymin, xmax, ymax = footprint
    area = max((xmax - xmin) * (ymax - ymin), 1e-6)
    ext = pts.max(axis=0) - pts.min(axis=0)
    return float(ext[0] * ext[1] / area)


def _tiles(src_ds, gcps, T0, footprint, srs_wkt, ref, ref_grid,
           count=8, search_m=60.0):
    """Appariement de vignettes autour de la pose T0."""
    r = ref_grid.res
    xmin, ymin, xmax, ymax = footprint
    centre_box = apply(T0, [(xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax)])
    x0, y0 = centre_box.min(axis=0)
    x1, y1 = centre_box.max(axis=0)
    g = Grid(x0, y0, x1, y1, r)
    img, mask = warp_to_grid(src_ds, _moved(gcps, T0), srs_wkt, g)
    f_img = features(img, mask)

    size = int(min(g.w, g.h) / 5.0)
    size = max(64, min(256, size))
    if size >= min(g.w, g.h):
        return None
    reach = int(math.ceil(search_m / r))

    # position de la grille du cliche dans celle de la reference
    off_x = (g.xmin - ref_grid.xmin) / r
    off_y = (ref_grid.ymax - g.ymax) / r

    def one(position):
        iy, ix = position
        tpl = f_img[iy:iy + size, ix:ix + size]
        if (np.abs(tpl) > 0).mean() < 0.85:
            return None
        rx = int(round(off_x + ix)) - reach
        ry = int(round(off_y + iy)) - reach
        if rx < 0 or ry < 0 or rx + size + 2 * reach > ref.shape[1] \
                or ry + size + 2 * reach > ref.shape[0]:
            return None
        window = ref[ry:ry + size + 2 * reach, rx:rx + size + 2 * reach]
        if window.std() < 4:
            return None
        score = Reference(window).correlate_full(tpl)
        if score is None:
            return None
        px, py, peak, sharp = best_peak(score)
        if sharp < 1.04 or peak <= 0:
            return None
        u, v = ix + size / 2.0, iy + size / 2.0
        approx = (g.xmin + u * r, g.ymax - v * r)          # apres T0
        true = (ref_grid.xmin + (rx + px + size / 2.0) * r,
                ref_grid.ymax - (ry + py + size / 2.0) * r)
        return approx, true

    positions = [(iy, ix)
                 for iy in np.linspace(0, g.h - size, count).astype(int)
                 for ix in np.linspace(0, g.w - size, count).astype(int)]
    # un seul fil, volontairement : reparti sur plusieurs, ce calcul faisait
    # planter QGIS des que du code Python s'executait en meme temps dans
    # l'interface
    found = [hit for hit in map(one, positions) if hit is not None]

    if len(found) < 3:
        return None
    after = np.array([a for a, _ in found])
    dst = np.array([t for _, t in found])
    # ce qui reste a corriger apres T0 doit etre petit : borner la rotation et
    # l'echelle residuelles ecarte les consensus de hasard
    R, inl = ransac_similarity(after, dst, tol=max(6.0, 2.5 * r),
                               max_scale=0.06, max_angle=4.0)
    if R is None:
        return None
    inv = np.linalg.inv(np.vstack([T0, [0, 0, 1]]))[:2, :]
    return compose(R, T0), apply(inv, after), dst, inl, len(found)


def _verify(src_ds, gcps, T, footprint, srs_wkt, ref, ref_grid, margin_m=150.0):
    """
    Contre-epreuve independante des vignettes : le cliche ENTIER, place par T,
    doit correler avec l'ortho nettement mieux la qu'a cote.

    Retourne (contraste, ecart_m) : le contraste est la hauteur du pic au
    voisinage de la position testee, en ecarts types du bruit de fond.
    """
    r = ref_grid.res
    xmin, ymin, xmax, ymax = footprint
    box = apply(T, [(xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax)])
    x0, y0 = box.min(axis=0)
    x1, y1 = box.max(axis=0)
    g = Grid(x0, y0, x1, y1, r)
    img, mask = warp_to_grid(src_ds, _moved(gcps, T), srs_wkt, g)
    tpl = features(img, mask)

    reach = int(math.ceil(margin_m / r))
    off_x = int(round((g.xmin - ref_grid.xmin) / r))
    off_y = int(round((ref_grid.ymax - g.ymax) / r))
    wide = np.zeros((g.h + 2 * reach, g.w + 2 * reach), dtype=np.float32)
    ys, xs = max(0, off_y - reach), max(0, off_x - reach)
    ye = min(ref.shape[0], off_y - reach + wide.shape[0])
    xe = min(ref.shape[1], off_x - reach + wide.shape[1])
    if ye <= ys or xe <= xs:
        return 0.0, 0.0
    part = ref[ys:ye, xs:xe]
    wide[:] = float(part.mean())
    wide[ys - (off_y - reach):ye - (off_y - reach),
         xs - (off_x - reach):xe - (off_x - reach)] = part
    score = Reference(wide).correlate(tpl)
    if score is None:
        return 0.0, 0.0

    near = 6
    c = reach
    centre = score[c - near:c + near + 1, c - near:c + near + 1]
    iy, ix = np.unravel_index(int(np.argmax(centre)), centre.shape)
    peak = float(centre[iy, ix])
    iy, ix = iy + c - near, ix + c - near
    rest = np.ones(score.shape, dtype=bool)
    rest[max(0, iy - near):iy + near + 1, max(0, ix - near):ix + near + 1] = False
    back = score[rest]
    contrast = (peak - float(np.median(back))) / (float(back.std()) + 1e-9)
    return contrast, math.hypot(ix - c, iy - c) * r
