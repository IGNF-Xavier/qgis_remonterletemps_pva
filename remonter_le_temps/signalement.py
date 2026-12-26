# -*- coding: utf-8 -*-
"""
Signalement des focales a verifier dans la table de Pompei.

A partir des releves des traitements (focales.csv) : un tableau, les captures du
film et un texte pret a coller dans un ticket. Rien n'est envoye : le ticket est
depose par la personne qui l'a relu.
"""

import csv
import io
import os
import shutil

from . import focales, margins

COLUMNS = [u"mission", u"cliche", u"date", u"focale_pompei_mm",
           u"focale_film_mm", u"ecart_mm", u"nature", u"releve", u"capture",
           u"adresse"]


def _number(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def differences(folder, threshold=1.0):
    """
    Les cliches dont la focale lue sur le film n'est pas celle de la table, a
    plus de `threshold` mm pres, ou dont la mission n'y figure pas. Les
    desaccords viennent en tete, du plus grand au plus petit.
    """
    with open(os.path.join(folder, "focales.csv"), encoding="utf-8-sig",
              newline="") as fh:
        rows = list(csv.DictReader(fh, delimiter=";"))
    found = []
    for row in rows:
        film = _number(row.get("focale_film_mm"))
        how = u"automatique"
        if row.get("source") == u"imposée":     # controlee par la personne
            film, how = _number(row.get("focale_mm")), u"à l'œil"
        table = _number(row.get("focale_pompei_mm"))
        if film is None:
            continue
        if table is None:
            delta, nature, rank = None, u"mission sans focale dans la table", 2
        else:
            delta = film - table
            if abs(delta) <= max(threshold, 0.005):
                continue
            if abs(delta) > margins.TOLERANCE * table:
                nature, rank = u"désaccord", 0
            else:
                nature, rank = u"écart", 1
        row = dict(row, nature=nature, releve=how,
                   focale_film_mm=u"%g" % film,
                   focale_pompei_mm=u"" if table is None else u"%g" % table,
                   ecart_mm=u"" if delta is None else u"%+.2f" % delta)
        found.append(((rank, -abs(delta or 0), row.get("mission")), row))
    return [row for _key, row in sorted(found, key=lambda f: f[0])]


def _ticket(rows):
    """Le texte du ticket (Markdown), une ligne par mission et valeur lue."""
    missions = {}
    for row in rows:
        key = (row.get("mission"), row.get("focale_pompei_mm"),
               row.get("focale_film_mm"))
        missions.setdefault(key, []).append(row)
    out = [
        u"# Focales à vérifier dans la table des missions",
        u"",
        u"Bonjour,",
        u"",
        u"Pour les missions ci-dessous, la focale photographiée dans la marge "
        u"du film ne correspond pas à celle de "
        u"`pompei/scripts/export_focales.json` (version %s). Les valeurs ont "
        u"été relevées sur les scans diffusés par la Géoplateforme, "
        u"automatiquement ou à l'œil ; les captures jointes montrent "
        u"l'inscription." % focales.VERSION,
        u"",
        u"| Mission | Table (mm) | Film (mm) | Écart (mm) | Relevé | Cliché "
        u"| Capture |",
        u"|---|---|---|---|---|---|---|",
    ]
    for (name, table, film), group in missions.items():
        first = group[0]
        others = u" (+ %d)" % (len(group) - 1) if len(group) > 1 else u""
        shot = first.get("cliche")
        if first.get("adresse"):
            shot = u"[%s](%s)" % (shot, first["adresse"])
        out.append(u"| %s | %s | %s | %s | %s | %s%s | %s |" % (
            name, table or u"–", film, first.get("ecart_mm") or u"–",
            first.get("releve"), shot, others,
            os.path.basename(first.get("capture") or u"") or u"–"))
    out.append(u"")
    return u"\n".join(out)


def write(folder, target, threshold=1.0):
    """
    Ecrit le signalement de `folder` (dossier des images traitees) dans
    `target`. Retourne le nombre de cliches signales ; a zero, rien n'est ecrit.
    """
    rows = differences(folder, threshold)
    if not rows:
        return 0
    os.makedirs(target, exist_ok=True)
    for row in rows:
        source = os.path.join(folder, row.get("capture") or u"")
        if row.get("capture") and os.path.isfile(source):
            os.makedirs(os.path.join(target, "captures"), exist_ok=True)
            shutil.copyfile(source, os.path.join(target, row["capture"]))
        else:
            row["capture"] = u""
    with open(os.path.join(target, "ecarts_focales.csv"), "w",
              encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, COLUMNS, delimiter=";",
                                extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    with io.open(os.path.join(target, "signalement.md"), "w",
                 encoding="utf-8") as fh:
        fh.write(_ticket(rows))
    return len(rows)
