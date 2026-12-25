# -*- coding: utf-8 -*-
"""
Retrait des bords d'un scan argentique IGN.

Autour de la photographie, le scan montre le bord noir du film, des perforations
(pastilles blanches cerclees de noir) et des cartouches. Ces elements ont un
point commun : des pixels presque noirs ou presque blancs, en quantite. On
rogne donc chaque cote tant que la rangee du bord en contient trop.
"""

import numpy as np

DARK = 28
BRIGHT = 247
MAX_SIDE = 0.14        # on ne retire jamais plus de 14 % d'un cote


def content_box(gray, margin_pct=1.0, share=0.06):
    """
    gray : tableau 2D (0-255), vue reduite du scan.
    Retourne (x0, y0, x1, y1) en fractions de la largeur et de la hauteur.
    """
    h, w = gray.shape
    extreme = (gray < DARK) | (gray > BRIGHT)

    def trim(profile):
        limit = int(len(profile) * MAX_SIDE)
        last = -1
        for i in range(limit):
            if profile[i] > share:
                last = i
        return (last + 1) / float(len(profile))

    # les colonnes sont jugees sur la partie centrale des lignes, et
    # inversement : un bord noir horizontal ne doit pas condamner les colonnes
    mid_rows = extreme[int(h * MAX_SIDE):int(h * (1 - MAX_SIDE)), :]
    mid_cols = extreme[:, int(w * MAX_SIDE):int(w * (1 - MAX_SIDE))]
    cols = mid_rows.mean(axis=0)
    rows = mid_cols.mean(axis=1)

    left, right = trim(cols), trim(cols[::-1])
    top, bottom = trim(rows), trim(rows[::-1])
    m = margin_pct / 100.0
    return (min(left + m, 0.3), min(top + m, 0.3),
            max(1.0 - right - m, 0.7), max(1.0 - bottom - m, 0.7))


def to_pixels(box, width, height):
    """Fractions -> fenetre source GDAL (xoff, yoff, xsize, ysize)."""
    x0 = int(round(box[0] * width))
    y0 = int(round(box[1] * height))
    x1 = int(round(box[2] * width))
    y1 = int(round(box[3] * height))
    return x0, y0, max(1, x1 - x0), max(1, y1 - y0)
