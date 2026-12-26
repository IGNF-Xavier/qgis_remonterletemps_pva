# -*- coding: utf-8 -*-
"""
Construit remonter_le_temps/data/chiffres.npz : les modeles de chiffres qui
servent a lire la focale dans les marges des cliches (margins.py).

Les modeles sont des caracteres decoupes dans les marges de scans IGN dont le
texte a ete releve a l'oeil, completes par des variantes a trait epaissi et
aminci.

    python-qgis scripts/build_chiffres.py <dossier contenant les scans IGN>

Les scans sont cherches par leur identifiant, dans le dossier et ses
sous-dossiers.
"""

import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from osgeo import gdal                                      # noqa: E402

from remonter_le_temps import georef, margins               # noqa: E402

# identifiant -> {(passe, bande, quarts de tour, x du premier caractere) :
# textes des lignes relevees la ; un point pour un caractere qui n'est pas un
# chiffre}
LINES = {
    "IGNF_PVA_1-0__1965__C92PHQ0281_1965_CDP8944_3542": {
        (2, 0, 3, 264): ["15187"]},
    "IGNF_PVA_1-0__1965__C2031-0201_1965_CDP5278_1007": {
        (0, 0, 3, 236): ["21..42"], (0, 0, 3, 237): ["20994"],
        (1, 0, 3, 237): ["20994"], (1, 0, 3, 269): ["1..42"],
        (2, 0, 3, 236): ["20994", "21..42"], (3, 0, 3, 235): ["21..42"],
        (3, 0, 3, 236): ["20994"], (4, 0, 3, 236): ["21..42"],
        (4, 0, 3, 237): ["20994"]},
    "IGNF_PVA_1-0__1971__C3031-0591_1971_CDP7437_4152": {
        (0, 2, 2, 187): ["21019"], (1, 2, 2, 187): ["21019"],
        (3, 2, 2, 204): ["71066"]},
    "IGNF_PVA_1-0__1960-12-23__C3245-0371_CDP1700_3307": {
        (4, 0, 3, 285): ["21..42"], (4, 0, 3, 286): ["20977"]},
    "IGNF_PVA_1-0__1977-06-02__C3415-0041_1977_FR2884_0551": {
        (0, 1, 2, 3115): ["..602215"], (2, 1, 2, 3188): ["6022.15"],
        (3, 1, 2, 3115): ["..6022153"]},
    "IGNF_PVA_1-0__1980__CN80000022_1980_FR6019_0021": {
        (0, 0, 0, 2959): ["....6022"], (3, 0, 0, 2959): ["....6022"]},
    "IGNF_PVA_1-0__1966-05__C3346-0351_1966_CDP6293_0377": {
        (0, 0, 3, 142): ["21..42", "20994"], (2, 0, 3, 142): ["20994", "21..42"],
        (3, 0, 3, 141): ["21..42", "20994"], (4, 0, 3, 142): ["21..42", "20994"]},
}


def thicker(image):
    out = image.copy()
    out[1:] = np.maximum(out[1:], image[:-1])
    out[:, 1:] = np.maximum(out[:, 1:], out[:, :-1].copy())
    return out


def thinner(image):
    return 1.0 - thicker(1.0 - image)


def find(folder, ident):
    for path, _dirs, names in os.walk(folder):
        if ident + ".tif" in names and os.path.basename(path) == "scans":
            return os.path.join(path, ident + ".tif")
    return None


def main(folder):
    images, digits = [], []
    for ident, labels in LINES.items():
        scan = find(folder, ident)
        if not scan:
            print("absent :", ident)
            continue
        source = gdal.Open(scan)
        pitch = georef.scan_pitch(source) or 2.1e-5
        source = None
        bands = list(margins.bands(scan, pitch * 1000))
        left = {key: list(texts) for key, texts in labels.items()}
        for number, settings in enumerate(margins.PASSES):
            for index, band in enumerate(bands):
                parts = margins.characters(band, settings)
                for quarters in range(4):
                    for chain in margins.lines(margins.turned(parts, band.shape,
                                                              quarters)):
                        key = (number, index, quarters, chain[0][0])
                        text = next((t for t in left.get(key, ())
                                     if len(t) == len(chain)), None)
                        if not text:
                            continue
                        left[key].remove(text)
                        for part, char in zip(chain, text):
                            if char.isdigit():
                                glyph = margins.normalise(part[4])
                                for variant in (glyph, thicker(glyph),
                                                thinner(glyph)):
                                    images.append(np.round(variant * 255))
                                    digits.append(int(char))
        missing = [(k, t) for k, t in left.items() if t]
        if missing:
            print("lignes non retrouvees", ident[-12:], missing)
    stack = np.array(images, dtype=np.uint8)
    values = np.array(digits, dtype=np.uint8)
    _u, keep = np.unique(np.column_stack([values, stack.reshape(len(stack), -1) > 127]),
                         axis=0, return_index=True)
    keep.sort()
    target = os.path.join(ROOT, "remonter_le_temps", "data", "chiffres.npz")
    np.savez_compressed(target, images=stack[keep], digits=values[keep])
    print("%d modeles, par chiffre : %s" % (len(keep), np.bincount(values[keep],
                                                                   minlength=10)))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
