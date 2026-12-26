# -*- coding: utf-8 -*-
"""
Focale inscrite sur le film, lue dans les marges du scan.

Beaucoup de chambres IGN photographient leur focale a cote de l'image : sur le
cartouche du compteur de vues (« 209,94 »), sur une reglette (« UAgI 6022
153,28 ») ou autour du niveau a bulle (« c=152,83 »). La lecture est du
traitement d'image classique, avec numpy et GDAL : marques contrastees,
composantes connexes, suites de caracteres droites ou en arc de cercle, puis
comparaison de chaque caractere a des modeles de chiffres (data/chiffres.npz).

Une valeur est dite concordante si elle s'accorde avec la focale de la table de
la mission, ou a defaut avec celle d'une chambre connue. Une valeur discordante
n'est signalee que si sa lecture est franche ; elle n'est jamais utilisee pour
le calcul.
"""

import collections
import math
import os

import numpy as np
from osgeo import gdal

PIXEL = 0.05            # mm sur le film par pixel de travail
SIDE = 0.12             # profondeur des bandes examinees, en part du cote
HEIGHT = (22, 70)       # hauteur d'un caractere, en pixels de travail
GLYPH = (36, 24)        # hauteur, largeur des modeles
SCORE = 0.60            # correlation minimale de chaque chiffre
# (rayon du voisinage, contraste relatif, contraste minimal, gamma, negatif) :
# le cartouche peut etre bien expose, colle a un bord sombre, delave, assombri,
# surexpose, ou grave en clair sur fond noir
PASSES = ((30, 0.20, 14.0, 1.0, False), (30, 0.32, 24.0, 1.0, False),
          (30, 0.10, 9.0, 1.0, False), (15, 0.15, 10.0, 1.0, False),
          (15, 0.18, 14.0, 0.5, False), (15, 0.10, 12.0, 3.0, False),
          (30, 0.20, 14.0, 1.0, True))
ARC_PASSES = (0, 3, 6)   # reglages de PASSES ou chercher les textes en arc
SURE = 0.80             # lecture assez franche pour ne pas essayer d'autres passes
CHAMBERS = (88.0, 125.0, 152.0, 153.2, 210.0, 305.0)    # mm
TOLERANCE, BLIND = 0.03, 0.015      # ecart admis avec la table, sans la table

# valeur lue (mm), concordante ou non, et ou elle se trouve : numero de bande,
# boite dans la bande, quarts de tour qui la remettent droite
Reading = collections.namedtuple("Reading", "value agrees band box quarters")

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "data", "chiffres.npz")
_models = None


def _local_mean(a, r):
    pad = np.pad(a.astype(np.float64), ((r + 1, r), (r + 1, r)), mode="edge")
    s = pad.cumsum(axis=0).cumsum(axis=1)
    k = 2 * r + 1
    total = s[k:, k:] - s[:-k, k:] - s[k:, :-k] + s[:-k, :-k]
    return total / float(k * k)


def marks(band, radius=30, ratio=0.20, floor=14.0):
    """Pixels nettement plus sombres que leur voisinage clair."""
    mean = _local_mean(band, radius)
    return (band < mean - np.maximum(floor, ratio * mean)) & (mean > 30)


def characters(band, settings):
    """Composantes d'une bande pour un reglage de PASSES."""
    radius, ratio, floor, gamma, negative = settings
    if negative:
        band = 255.0 - band
    if gamma != 1.0:
        band = 255.0 * (band / 255.0) ** gamma
    return components(marks(band, radius, ratio, floor))


def components(mask):
    """
    Composantes 8-connexes assez grandes pour etre un caractere.
    Retourne une liste de (x0, y0, x1, y1, image booleenne de la composante).
    """
    h, w = mask.shape
    edges = np.diff(np.pad(mask.astype(np.int8), ((0, 0), (1, 1))), axis=1)
    rows, starts = np.nonzero(edges == 1)
    _r, ends = np.nonzero(edges == -1)          # memes rangees, meme ordre
    parent = np.arange(len(rows)).tolist()

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first = np.searchsorted(rows, np.arange(h + 1)).tolist()
    s, e = starts.tolist(), ends.tolist()
    for y in range(1, h):
        i, j = first[y - 1], first[y]
        while i < first[y] and j < first[y + 1]:
            if s[i] <= e[j] and s[j] <= e[i]:
                a, b = find(i), find(j)
                if a != b:
                    parent[a] = b
            if e[i] < e[j]:
                i += 1
            else:
                j += 1
    groups = {}
    for i in range(len(rows)):
        groups.setdefault(find(i), []).append(i)

    low, high = HEIGHT[0], HEIGHT[1]
    out = []
    for runs in groups.values():
        y0, y1 = int(rows[runs[0]]), int(rows[runs[-1]]) + 1
        if y1 - y0 > high:
            continue
        x0 = min(s[i] for i in runs)
        x1 = max(e[i] for i in runs)
        side = max(y1 - y0, x1 - x0)
        if side < low or x1 - x0 > high:
            continue
        image = np.zeros((y1 - y0, x1 - x0), dtype=bool)
        for i in runs:
            image[rows[i] - y0, s[i] - x0:e[i] - x0] = True
        out.append((x0, y0, x1, y1, image))
    return out


def turned(parts, shape, quarters):
    """Les composantes apres `quarters` quarts de tour (sens de np.rot90)."""
    h, w = shape
    out = []
    for x0, y0, x1, y1, image in parts:
        if quarters == 1:
            box = (y0, w - x1, y1, w - x0)
        elif quarters == 2:
            box = (w - x1, h - y1, w - x0, h - y0)
        elif quarters == 3:
            box = (h - y1, x0, h - y0, x1)
        else:
            box = (x0, y0, x1, y1)
        out.append(box + (np.rot90(image, quarters),))
    return out


def lines(parts):
    """Suites de caracteres de meme hauteur, alignes et rapproches."""
    glyphs = []
    for part in parts:
        x0, y0, x1, y1, image = part
        h, w = y1 - y0, x1 - x0
        if HEIGHT[0] <= h <= HEIGHT[1] and 0.12 * h <= w <= 1.0 * h \
                and 0.12 <= image.mean() <= 0.85:
            glyphs.append(part)
    glyphs.sort(key=lambda p: p[0])
    used = set()
    out = []
    for i, part in enumerate(glyphs):
        if i in used:
            continue
        chain, last = [part], part
        for j in range(i + 1, len(glyphs)):
            x0, y0, x1, y1, _image = glyphs[j]
            h = last[3] - last[1]
            if x0 - last[2] > 1.3 * h:
                break
            if (j in used or x0 < last[2] - 0.15 * h
                    or abs((y0 + y1) - (last[1] + last[3])) > 0.5 * h
                    or not 0.8 <= (y1 - y0) / float(h) <= 1.25):
                continue
            chain.append(glyphs[j])
            used.add(j)
            last = glyphs[j]
        if len(chain) >= 5:
            out.append(chain)
    return out


def straightened(image, dx, dy):
    """Le caractere tourne pour que la direction (dx, dy) devienne horizontale."""
    norm = math.hypot(dx, dy)
    c, s = dx / norm, dy / norm
    h, w = image.shape
    half = int(math.ceil(math.hypot(h, w) / 2.0))
    v, u = np.mgrid[-half:half + 1, -half:half + 1].astype(np.float64)
    x = np.rint((w - 1) / 2.0 + u * c - v * s).astype(int)
    y = np.rint((h - 1) / 2.0 + u * s + v * c).astype(int)
    inside = (x >= 0) & (x < w) & (y >= 0) & (y < h)
    out = np.zeros(u.shape, dtype=bool)
    out[inside] = image[y[inside], x[inside]]
    rows, cols = np.nonzero(out.any(axis=1))[0], np.nonzero(out.any(axis=0))[0]
    return out[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]


def arcs(parts):
    """
    Suites de caracteres qui se suivent le long d'une courbe reguliere (texte
    autour d'un disque), chaque caractere redresse selon la courbe. Les deux
    sens de lecture sont rendus, au format de lines().
    """
    glyphs, centers, sizes = [], [], []
    for part in parts:
        x0, y0, x1, y1, image = part
        small, large = sorted((y1 - y0, x1 - x0))
        if HEIGHT[0] <= large <= HEIGHT[1] and small >= 6 \
                and 0.12 <= image.mean() <= 0.85:
            ys, xs = np.nonzero(image)
            glyphs.append(part)
            centers.append((x0 + xs.mean(), y0 + ys.mean()))
            sizes.append(math.hypot(x1 - x0, y1 - y0) * 0.85)
    cell = HEIGHT[1] * 2
    grid = {}
    for i, (x, y) in enumerate(centers):
        grid.setdefault((int(x // cell), int(y // cell)), []).append(i)

    cache = {}

    def near(i):
        if i in cache:
            return cache[i]
        cx, cy = int(centers[i][0] // cell), int(centers[i][1] // cell)
        found = []
        for gx in (cx - 1, cx, cx + 1):
            for gy in (cy - 1, cy, cy + 1):
                for j in grid.get((gx, gy), ()):
                    d = math.hypot(centers[j][0] - centers[i][0],
                                   centers[j][1] - centers[i][1])
                    if j != i and 0.35 * sizes[i] <= d <= 1.6 * sizes[i] \
                            and 0.7 <= sizes[j] / sizes[i] <= 1.4:
                        found.append((d, j))
        cache[i] = [j for _d, j in sorted(found)]
        return cache[i]

    def turn(a, b, c):
        one = math.atan2(centers[b][1] - centers[a][1],
                         centers[b][0] - centers[a][0])
        two = math.atan2(centers[c][1] - centers[b][1],
                         centers[c][0] - centers[b][0])
        return abs(math.atan2(math.sin(two - one), math.cos(two - one)))

    seen, linked, out = set(), set(), []
    for i in range(len(glyphs)):
        for j in near(i)[:3]:
            if (i, j) in linked:        # deja parcouru dans une autre suite
                continue
            chain = [i, j]
            for _side in range(2):
                while len(chain) < 24:
                    following = next((k for k in near(chain[-1])
                                      if k not in chain and
                                      turn(chain[-2], chain[-1], k) < 0.6),
                                     None)
                    if following is None:
                        break
                    chain.append(following)
                chain.reverse()
            for a, b in zip(chain, chain[1:]):
                linked.update(((a, b), (b, a)))
            key = frozenset(chain)
            if len(chain) < 5 or key in seen:
                continue
            seen.add(key)
            for order in (chain, chain[::-1]):
                upright = []
                for n, k in enumerate(order):
                    a = centers[order[max(0, n - 1)]]
                    b = centers[order[min(len(order) - 1, n + 1)]]
                    image = straightened(glyphs[k][4], b[0] - a[0], b[1] - a[1])
                    upright.append(glyphs[k][:4] + (image,))
                out.append(upright)
    return out


def chains(parts, shape, curved=False):
    """
    Les suites de caracteres d'une bande, droites ou courbes. Rend (suite
    redressee, boites d'origine, quarts de tour qui la remettent droite).
    """
    for quarters in () if curved else range(4):
        rotated = turned(parts, shape, quarters)
        origin = {id(new): old[:4] for old, new in zip(parts, rotated)}
        for chain in lines(rotated):
            yield chain, [origin[id(p)] for p in chain], quarters
    for chain in arcs(parts) if curved else ():
        first, last = chain[0], chain[-1]
        angle = math.atan2(last[1] + last[3] - first[1] - first[3],
                           last[0] + last[2] - first[0] - first[2])
        yield chain, [p[:4] for p in chain], \
            int(round(angle / (math.pi / 2))) % 4


def normalise(image):
    """Caractere ramene a la taille des modeles, proportions conservees."""
    height, width = GLYPH
    h, w = image.shape
    k = height / float(h)
    nw = max(1, min(width, int(round(w * k))))
    ys = ((np.arange(height * 3) + 0.5) * h / (height * 3.0)).astype(int)
    xs = ((np.arange(nw * 3) + 0.5) * w / (nw * 3.0)).astype(int)
    big = image[np.ix_(ys, xs)].astype(np.float32)
    small = big.reshape(height, 3, nw, 3).mean(axis=(1, 3))
    out = np.zeros(GLYPH, dtype=np.float32)
    left = (width - nw) // 2
    out[:, left:left + nw] = small
    return out


def _unit(stack):
    stack = stack.reshape(len(stack), -1).astype(np.float32)
    stack = stack - stack.mean(axis=1, keepdims=True)
    norm = np.linalg.norm(stack, axis=1, keepdims=True)
    return stack / np.maximum(norm, 1e-6)


def models():
    """(vecteurs unitaires des modeles, chiffre de chacun), ou None."""
    global _models
    if _models is None:
        try:
            with np.load(_PATH) as data:
                _models = (_unit(data["images"].astype(np.float32)),
                           data["digits"])
        except (OSError, KeyError, ValueError):
            return None
    return _models


def read_line(chain, known):
    """
    Les (valeur, note, rang du premier) de cinq caracteres consecutifs d'une
    ligne lus comme « ddd,dd ». note : la plus faible des cinq correlations.
    """
    vectors, digits = known
    glyphs = _unit(np.array([normalise(p[4]) for p in chain]))
    scores = glyphs.dot(vectors.T)
    best = scores.argmax(axis=1)
    notes = scores[np.arange(len(chain)), best]
    out = []
    for start in range(len(chain) - 4):
        note = float(notes[start:start + 5].min())
        if note >= SCORE:
            text = "".join(str(int(digits[i])) for i in best[start:start + 5])
            out.append((int(text) / 100.0, note, start))
    return out


def accepted(value, expected):
    """La valeur lue (mm) s'accorde-t-elle avec ce qu'on attend ?"""
    if expected:
        return abs(value - expected) <= TOLERANCE * expected
    return any(abs(value - c) <= BLIND * c for c in CHAMBERS)


def _windows(width, height):
    """Les quatre marges du scan (x, y, largeur, hauteur) : haut, bas, cotes."""
    across, down = int(width * SIDE), int(height * SIDE)
    return ((0, 0, width, down), (0, height - down, width, down),
            (0, 0, across, height), (width - across, 0, across, height))


def bands(scan, pitch):
    """Les quatre bandes de marge, a PIXEL mm par pixel. pitch en mm."""
    source = gdal.Open(scan)
    w, h = source.RasterXSize, source.RasterYSize
    k = max(1.0, PIXEL / pitch)
    for window in _windows(w, h):
        part = gdal.Translate("", source, format="MEM", srcWin=list(window),
                              bandList=[1], width=int(window[2] / k),
                              height=int(window[3] / k),
                              resampleAlg="average")
        yield part.ReadAsArray()


def snapshot(scan, pitch, reading, path, margin=8.0):
    """
    Enregistre en JPEG, a la resolution du scan, l'inscription lue et `margin`
    mm autour, remise droite. Retourne True si le fichier est ecrit.
    """
    source = gdal.Open(scan)
    width, height = source.RasterXSize, source.RasterYSize
    left, top, w, h = _windows(width, height)[reading.band]
    k = max(1.0, PIXEL / pitch)
    fx, fy = w / float(int(w / k)), h / float(int(h / k))
    pad = margin / PIXEL
    x0 = max(0, left + int((reading.box[0] - pad) * fx))
    y0 = max(0, top + int((reading.box[1] - pad) * fy))
    x1 = min(width, left + int((reading.box[2] + pad) * fx))
    y1 = min(height, top + int((reading.box[3] + pad) * fy))
    data = source.GetRasterBand(1).ReadAsArray(x0, y0, x1 - x0, y1 - y0)
    data = np.ascontiguousarray(np.rot90(data, reading.quarters))
    image = gdal.GetDriverByName("MEM").Create("", data.shape[1],
                                               data.shape[0], 1, gdal.GDT_Byte)
    image.GetRasterBand(1).WriteArray(data)
    return gdal.GetDriverByName("JPEG").CreateCopy(
        path, image, options=["QUALITY=90"]) is not None


def contact_sheet(scan, pitch, path, margin_bands=None):
    """Les quatre marges du scan, couchees et empilees, en JPEG."""
    rows = [b if b.shape[1] >= b.shape[0] else np.rot90(b, 3)
            for b in (margin_bands or bands(scan, pitch))]
    width = max(r.shape[1] for r in rows)
    sheet = np.full((sum(r.shape[0] + 16 for r in rows) - 16, width), 160,
                    dtype=np.uint8)
    top = 0
    for row in rows:
        sheet[top:top + row.shape[0], :row.shape[1]] = row
        top += row.shape[0] + 16
    image = gdal.GetDriverByName("MEM").Create("", width, sheet.shape[0], 1,
                                               gdal.GDT_Byte)
    image.GetRasterBand(1).WriteArray(sheet)
    return gdal.GetDriverByName("JPEG").CreateCopy(
        path, image, options=["QUALITY=90"]) is not None


def read_focal(scan, pitch, expected=None, canceled=None):
    """
    scan     : chemin du scan d'origine, marges comprises
    pitch    : pas de numerisation (mm)
    expected : focale attendue (mm) ou None
    Retourne un Reading, ou None si rien n'est lu.
    """
    if models() is None or not pitch:
        return None
    return read_bands(list(bands(scan, pitch)), expected, canceled)


def read_bands(margin_bands, expected=None, canceled=None, known=None):
    """Comme read_focal, a partir des bandes de marge deja lues."""
    known = known or models()
    if known is None:
        return None
    found, others = [], []
    # les lignes droites d'abord ; les arcs, plus longs a suivre, seulement si
    # elles n'ont rien donne
    for curved in (False, True):
        for number, settings in enumerate(PASSES):
            if curved and number not in ARC_PASSES:
                continue
            for index, band in enumerate(margin_bands):
                if canceled and canceled():
                    return None
                parts = characters(band, settings)
                for chain, boxes, quarters in chains(parts, band.shape, curved):
                    for value, note, start in read_line(chain, known):
                        five = boxes[start:start + 5]
                        box = (min(p[0] for p in five), min(p[1] for p in five),
                               max(p[2] for p in five), max(p[3] for p in five))
                        entry = (note, value, index, box, quarters)
                        if accepted(value, expected):
                            found.append(entry)
                        elif note >= SURE and accepted(value, None):
                            others.append(entry)
            if found and max(found)[0] >= SURE:
                break
        if found:
            break
    if not (found or others):
        return None
    _note, value, index, box, quarters = max(found or others)
    return Reading(value, bool(found), index, box, quarters)
