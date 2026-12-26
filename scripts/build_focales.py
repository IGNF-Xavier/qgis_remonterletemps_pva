#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Construit remonter_le_temps/data/focales.csv.gz a partir de la table des
focales par mission publiee par l'IGN avec Pompei (GPL-3.0) :
https://github.com/IGNF/Pompei/blob/main/pompei/scripts/export_focales.json

    python scripts/build_focales.py chemin/vers/export_focales.json

Les missions sans focale sont omises.
"""

import csv
import gzip
import io
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEST = os.path.join(ROOT, "remonter_le_temps", "data", "focales.csv.gz")


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    with open(sys.argv[1], encoding="utf-8") as fh:
        source = json.load(fh)
    rows = {}
    for entry in source:
        focal = float(str(entry["focale"]).strip() or 0)
        if not 40.0 <= focal <= 1000.0:
            continue
        rows[entry["chantier"].strip()] = (
            focal, float(entry["resolution"] or 0),
            float(entry["resolution_scannage"] or 0))

    text = io.StringIO()
    out = csv.writer(text, delimiter=";", lineterminator="\n")
    out.writerow(("chantier", "focale_mm", "pixel_sol_m", "pas_scan_mm"))
    for name in sorted(rows):
        focal, ground, pitch = rows[name]
        out.writerow((name, "%g" % focal, "%.6g" % ground, "%.6g" % pitch))

    os.makedirs(os.path.dirname(DEST), exist_ok=True)
    with open(DEST, "wb") as raw:
        # mtime fixe : meme table, memes octets
        with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as fh:
            fh.write(text.getvalue().encode("utf-8"))
    print("%d missions -> %s (%.0f Ko)" % (len(rows), DEST,
                                           os.path.getsize(DEST) / 1024.0))


if __name__ == "__main__":
    main()
