# Remonter le Temps – PVA IGN

Extension QGIS pour les **photographies aériennes anciennes** et les **cartes
anciennes** de l'IGN, telles que les diffuse
[Remonter le temps](https://remonterletemps.ign.fr) : chercher un lieu, voir les
clichés, les caler sur la carte et les télécharger, sans quitter QGIS.

![licence](https://img.shields.io/badge/licence-GPL--3.0-blue)
![QGIS](https://img.shields.io/badge/QGIS-3.28%20%C3%A0%204.x-green)
![statut](https://img.shields.io/badge/statut-exp%C3%A9rimental-orange)

> ## ⚠️ Statut : expérimental

**[Documentation](https://ignf-xavier.github.io/qgis_remonterletemps_pva/)** ·
**[Tutoriel pas à pas](https://ignf-xavier.github.io/qgis_remonterletemps_pva/tutoriel.html)** ·
**[Vidéo sous-titrée](https://ignf-xavier.github.io/qgis_remonterletemps_pva/#video)**

![Une photo de 1952 calée sur l'ortho actuelle à Versailles](docs/images/carte-recalee.jpg)

## Ce que fait l'extension

- **Chercher** autour d'un lieu : adresse, clic sur la carte ou centre de la vue,
  rayon de 50 m à 10 km, période au choix, filtres couleur, support et obliques.
- **Parcourir** les résultats groupés par mission, avec vignettes remises au
  nord, emprise sur la carte et photos voisines (couples stéréoscopiques).
- **Voir sur la carte** une photo calée sur l'ortho actuelle, sans télécharger
  le scan complet.
- **Comparer** sur la carte : rideau gauche/droite ou haut/bas, loupe, côte à
  côte, avec n'importe quelle couche du projet, les mosaïques IGN depuis 1950
  et les cartes anciennes.
- **Garder** des sélections rangées en dossiers, conservées d'une session à
  l'autre.
- **Fabriquer** des fichiers : GeoTIFF calé, GeoTIFF corrigé du relief, GeoTIFF
  positionné par l'IGN, JPEG, PNG ou scan d'origine.
- **Exporter** les emprises en GeoPackage, ou les fichiers d'entrée de
  [Pompéi](https://github.com/IGNF/Pompei), la chaîne photogrammétrique de l'IGN.
- **Lire la focale** inscrite dans la marge du film, la comparer à la table de
  Pompéi, sans ou avec le traitement ; imposer une autre valeur après contrôle
  du bord du cliché, recalculer, et préparer le signalement des écarts, captures
  à l'appui.
- **Cartes anciennes** : Cassini, état-major et séries suivantes, avec aperçu et
  téléchargement du fichier d'origine.

Aucune clé d'accès et aucune dépendance à installer : l'extension n'utilise que
ce que QGIS embarque (PyQGIS, GDAL, numpy).

## Installation

1. Télécharger `remonter_le_temps-<version>.zip` depuis les
   [releases](https://github.com/IGNF-Xavier/qgis_remonterletemps_pva/releases).
2. Dans QGIS : *Extensions* → *Installer/Gérer les extensions* → *Installer
   depuis un ZIP*.
3. Ouvrir le panneau avec le bouton de la barre d'outils ou le menu *Raster*.

Depuis les sources :

```bash
git clone https://github.com/IGNF-Xavier/qgis_remonterletemps_pva.git
cd qgis_remonterletemps_pva
python scripts/build_zip.py    # -> dist/remonter_le_temps-<version>.zip
```

## Utilisation en bref

1. **Rechercher** : saisir un lieu (ou « Pointer sur la carte »), régler le rayon
   et les années, puis *Rechercher*.
2. Déplier une mission, cliquer sur un cliché : aperçu et emprise.
3. **Voir sur la carte** (case *recaler* cochée) pour le superposer à l'ortho.
4. **Ajouter à la sélection**, puis ouvrir l'onglet *Sélection*.
5. Choisir le produit, la taille du pixel et le dossier, puis **Fabriquer**.

## Automatiser

Toutes les opérations sont des algorithmes de la boîte à outils Processing
(*Remonter le Temps (PVA IGN)*), et le panneau les appelle. Le modèle
**Un lieu à travers le temps** enchaîne la recherche autour d'un point, le choix
d'un cliché par période, la lecture de la focale sur les bords des films, le
téléchargement et le calage, puis le signalement des écarts. Il se lance depuis
la boîte à outils, en traitement par lot ou avec `qgis_process`.

[Page Automatiser](https://ignf-xavier.github.io/qgis_remonterletemps_pva/automatisation.html) ·
[fichier .model3](remonter_le_temps/models/un_lieu_a_travers_le_temps.model3)

## Comparer

Onglet *Comparer* : choisir un affichage (rideau gauche/droite, rideau haut/bas,
loupe, côte à côte) et les deux côtés, puis *Comparer sur la carte*. Chaque
côté peut recevoir une couche du projet (raster ou vecteur), les mosaïques de
l'IGN (aujourd'hui jusqu'à 1950-1965), les cartes (Plan IGN, 1950, état-major,
Cassini) ou la *Sélection du panneau Couches*, qui suit les couches et les
groupes sélectionnés. Les couches du projet ne sont pas modifiées.

![Rideau entre les photos de 1950-1965 et d'aujourd'hui](docs/images/comparer-rideau-v.jpg)

## Produits et fichiers

| Produit | Fichier | Sous-dossier |
|---|---|---|
| Image calée sur l'ortho actuelle | GeoTIFF | `calages/` |
| Image calée et corrigée du relief | GeoTIFF | `calages/` |
| Image positionnée par l'IGN, sans recalage | GeoTIFF | `calages/` |
| Image non géoréférencée | JPEG ou PNG, 2000, 4000, 8000 px ou taille d'origine | `images/` |
| Scan d'origine | TIFF | `scans/` |
| Export Pompéi | GeoJSON par mission et commandes | `pompei/` |
| Focales des clichés traités | `focales.csv` et captures du film | `.` et `captures/` |
| Signalement des focales à vérifier | Tableau, captures et texte de ticket | `signalement/` |

## Le calage, et ses limites

Les traitements appliqués et les écarts mesurés, dont un exemple en relief sur
la colline de Fourvière, sont détaillés dans
[Traitements et résultats](https://ignf-xavier.github.io/qgis_remonterletemps_pva/traitements.html).

La photo est d'abord placée d'après les métadonnées de l'IGN (centre, échelle,
orientation), puis ajustée par comparaison avec l'ortho actuelle. Quand la
comparaison n'est pas fiable (campagne sans repères durables, paysage
entièrement transformé), l'extension **le dit et conserve la position de
l'IGN**, qui peut être décalée de plusieurs dizaines de mètres.

La correction du relief s'appuie sur le RGE ALTI et, en métropole, sur le [LiDAR
HD](https://www.ign.fr/institut/programme-lidar-hd-vers-une-nouvelle-cartographie-3d-du-territoire), qui permet de reconstituer la position et l'orientation de l'appareil. La
focale est lue dans la marge du film quand elle y figure ; sinon elle vient de la
table par mission publiée par l'IGN avec
[Pompéi](https://github.com/IGNF/Pompei) (GPL-3.0), embarquée dans l'extension. Une
valeur du film qui contredit la table est signalée, jamais utilisée. La
correction réduit les déformations en terrain accidenté, sans égaler une orthorectification
photogrammétrique. Pour celle-ci (aérotriangulation, modèle numérique de surface,
mosaïque), utiliser Pompéi. Les modèles, calculs et écarts mesurés sont décrits
dans [Méthode et calculs](https://ignf-xavier.github.io/qgis_remonterletemps_pva/methode.html).

Les prises de vue obliques ne se calent pas. Les cartes anciennes sont
téléchargées telles quelles, sans géoréférencement.

## Services utilisés

| Usage | Service de la Géoplateforme |
|---|---|
| Missions, clichés, cartes | WFS `pva:*` et `cartes_anciennes:*` sur `data.geopf.fr/wfs` |
| Fichiers | `data.geopf.fr/telechargement` |
| Recherche de lieu | service de géocodage, autocomplétion |
| Ortho actuelle et relief | WMS `ORTHOIMAGERY.ORTHOPHOTOS`, RGE ALTI et LiDAR HD, WMTS pour le fond de carte |
| Comparaison | WMTS des mosaïques de photos et des cartes historiques |

## Développement

```
remonter_le_temps/
├── plugin.py            bouton, menu, cycle de vie
├── dock.py              panneau, tâches, couches
├── search_panel.py      onglet Rechercher
├── selection_panel.py   onglet Sélection
├── compare_panel.py     onglet Comparer
├── compare.py           rideau, loupe, côte à côte
├── toolbox.py           algorithmes Processing
├── bridge.py            appel des algorithmes par le panneau
├── models/              modèle .model3 (scripts/build_model.py)
├── catalog.py           missions et documents
├── ign_api.py           services de la Géoplateforme
├── processing.py        produits
├── matching.py          comparaison avec l'ortho (numpy)
├── georef.py            géométrie, GCP, orthorectification
├── crop.py              cadre du scan
├── store.py             sélections et exports
└── tasks.py             tâches de fond, vignettes
```

Le code fonctionne avec Qt 5 (QGIS 3.x) et Qt 6 (QGIS 4.x). Pour publier une
version : mettre à jour `version=` dans `metadata.txt` et `CHANGELOG.md`, puis
pousser un tag `vX.Y.Z` ; la CI construit le ZIP et crée la release.

## Licences et crédits

Code : GPL-3.0, comme QGIS (voir `LICENSE`). Données : © IGN, Géoplateforme.
Les accès aux services PVA s'appuient sur ceux de
[IGNF/Pompei](https://github.com/IGNF/Pompei) (GPL-3.0).

Données et outils utilisés :

- [Remonter le temps](https://remonterletemps.ign.fr) : le site de l'IGN dont l'extension reprend les photos aériennes et les cartes anciennes.
- [Géoplateforme](https://www.ign.fr/geoplateforme) : les services qui diffusent les missions, les clichés, les scans, les fonds de carte et la recherche de lieu.
- [BD ORTHO](https://geoservices.ign.fr/bdortho) : l'ortho actuelle, référence du calage.
- [LiDAR HD](https://www.ign.fr/institut/programme-lidar-hd-vers-une-nouvelle-cartographie-3d-du-territoire) : le sol et la hauteur de ce qui le dépasse, pour reconstituer la prise de vue et corriger le relief.
- [RGE ALTI](https://geoservices.ign.fr/rgealti) : le modèle de terrain de la correction du relief par la hauteur de vol.
- [Pompéi](https://github.com/IGNF/Pompei) : la table des focales par mission ; l'outil à utiliser pour calculer une orthophoto.
- [QGIS](https://qgis.org) : le logiciel hôte et sa boîte à outils Processing.
- [GDAL](https://gdal.org) : la lecture, l'écriture et la géométrie des images, avec QGIS.
- [NumPy](https://numpy.org) : les calculs, avec QGIS.
