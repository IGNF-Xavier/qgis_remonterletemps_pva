# -*- coding: utf-8 -*-
"""
Les traitements du plugin, dans la boite a outils Processing. Le panneau les
appelle, et ils s'enchainent aussi dans un modele ou en ligne de commande
(qgis_process) : c'est le seul chemin vers le code de calcul.
"""

import json
import math
import os

from qgis.core import (
    Qgis, QgsApplication, QgsCoordinateReferenceSystem,
    QgsFeature, QgsFeatureRequest, QgsFeatureSink, QgsField, QgsFields,
    QgsGeometry, QgsPointXY, QgsProcessing, QgsProcessingAlgorithm,
    QgsProcessingContext, QgsProcessingException, QgsProcessingModelAlgorithm,
    QgsProcessingOutputMultipleLayers, QgsProcessingOutputNumber,
    QgsProcessingParameterBoolean, QgsProcessingParameterEnum,
    QgsProcessingParameterDefinition, QgsProcessingParameterFeatureSink,
    QgsProcessingParameterFeatureSource, QgsProcessingParameterFile,
    QgsProcessingParameterFileDestination,
    QgsProcessingParameterFolderDestination, QgsProcessingParameterNumber,
    QgsProcessingParameterPoint, QgsProcessingParameterString,
    QgsProcessingProvider, QgsVectorLayer,
    QgsWkbTypes, QgsProcessingOutputRasterLayer, QgsProcessingOutputString,
    QgsFillSymbol, QgsProcessingOutputLayerDefinition, QgsProcessingUtils,
    QgsSingleSymbolRenderer,
)
from qgis.PyQt.QtGui import QIcon

from . import catalog, ign_api, processing, signalement, store

PLUGIN_DIR = os.path.dirname(__file__)
MODEL_DIR = os.path.join(PLUGIN_DIR, "models")
HELP_URL = "https://ignf-xavier.github.io/qgis_remonterletemps_pva/automatisation.html"

WEB = "EPSG:3857"
WGS = "EPSG:4326"

# les emprises se superposent aux images : un contour, sans remplissage
FOOTPRINT_STYLE = {"style": "no", "outline_color": "230,60,60",
                   "outline_width": "0.5"}

KINDS = [(u"Photos aériennes", "photos"), (u"Cartes anciennes", "cards")]

GROUPS = [
    (u"Un cliché par décennie", "decade"),
    (u"Un cliché par année", "year"),
    (u"Un cliché par mission", "mission"),
    (u"Tous les clichés", "all"),
]

PRODUCTS = [
    (u"Image calée sur l'ortho actuelle (GeoTIFF)", processing.MATCHED),
    (u"Image calée et corrigée du relief (GeoTIFF)", processing.RELIEF),
    (u"Image positionnée par l'IGN, sans recalage (GeoTIFF)", processing.PLACED),
    (u"Image JPEG", processing.JPEG),
    (u"Image PNG", processing.PNG),
    (u"Scan d'origine", processing.SCAN),
]


def _field_type(kind):
    """QgsField prend un QMetaType depuis QGIS 3.38, un QVariant avant."""
    if Qgis.QGIS_VERSION_INT >= 33800:
        from qgis.PyQt.QtCore import QMetaType
        return {"text": QMetaType.Type.QString, "int": QMetaType.Type.Int,
                "real": QMetaType.Type.Double}[kind]
    from qgis.PyQt.QtCore import QVariant
    return {"text": QVariant.String, "int": QVariant.Int,
            "real": QVariant.Double}[kind]


def _fields():
    fields = QgsFields()
    for name, kind in (("ident", "text"), ("mission", "text"), ("date", "text"),
                       ("annee", "int"), ("numero", "text"), ("echelle", "int"),
                       ("couleur", "text"), ("support", "text"),
                       ("oblique", "int"), ("distance", "real"),
                       ("fiche", "text")):
        fields.append(QgsField(name, _field_type(kind)))
    return fields


def _feature(item, distance):
    data = item.to_dict()
    data.pop("ring")            # porte par la geometrie
    feature = QgsFeature(_fields())
    ring = [QgsPointXY(x, y) for x, y in item.ring]
    if ring:
        feature.setGeometry(QgsGeometry.fromPolygonXY([ring]))
    feature.setAttributes([
        item.ident, item.dataset, item.date, item.year,
        None if item.number is None else str(item.number),
        int(item.scale) if item.scale else None,
        catalog.colour_label(item.colour), catalog.support_label(item.support),
        int(item.oblique), distance,
        json.dumps(data, ensure_ascii=False),
    ])
    return feature


def _item(feature):
    """Le document porte par une entite de la couche de recherche."""
    try:
        data = json.loads(feature["fiche"])
    except (KeyError, TypeError, ValueError):
        raise QgsProcessingException(
            u"La couche doit venir de « Rechercher des documents » "
            u"(champ « fiche » absent ou illisible).")
    geometry = feature.geometry()
    ring = []
    if geometry and not geometry.isEmpty():
        parts = (geometry.asMultiPolygon() if geometry.isMultipart()
                 else [geometry.asPolygon()])
        if parts and parts[0]:
            ring = [(p.x(), p.y()) for p in parts[0][0]]
    data["ring"] = ring
    return catalog.Item.from_dict(data)


def product_index(code):
    """Rang d'un produit du panneau dans la liste du traitement."""
    return [p[1] for p in PRODUCTS].index(code)


def documents_layer(items):
    """Couche en memoire equivalente a la sortie d'une recherche."""
    layer = QgsVectorLayer("Polygon?crs=%s" % WEB, u"documents", "memory")
    layer.dataProvider().addAttributes(_fields().toList())
    layer.updateFields()
    layer.dataProvider().addFeatures([_feature(item, None) for item in items])
    return layer


def read_items(source, context):
    """Les documents d'une couche, emprises en Web Mercator."""
    request = QgsFeatureRequest()
    request.setDestinationCrs(QgsCoordinateReferenceSystem(WEB),
                              context.transformContext())
    return [_item(f) for f in source.getFeatures(request)]


def _advanced(definition):
    definition.setFlags(definition.flags()
                        | QgsProcessingParameterDefinition.Flag.FlagAdvanced)
    return definition


def _report_fields():
    fields = QgsFields()
    for name, kind in (("ident", "text"), ("mission", "text"), ("fichier", "text"),
                       ("niveau", "text"), ("erreur", "text"),
                       ("focale_mm", "real"), ("focale_source", "text"),
                       ("focale_film_mm", "real"), ("focale_pompei_mm", "real"),
                       ("focale_capture", "text")):
        fields.append(QgsField(name, _field_type(kind)))
    return fields


class _Base(QgsProcessingAlgorithm):

    def createInstance(self):
        return type(self)()

    def helpUrl(self):
        return HELP_URL

    def icon(self):
        return QIcon(os.path.join(PLUGIN_DIR, "icons", "rlt.svg"))

    INPUT = None            # nom de la couche d'entree, s'il y en a une
    footprints = None       # couche d'emprises ecrite par ce traitement

    def postProcessAlgorithm(self, context, feedback):
        """Sans cela, QGIS remplit les emprises et elles cachent les images."""
        if self.footprints and context.willLoadLayerOnCompletion(self.footprints):
            # charge au besoin le fichier : c'est cette couche, avec son style,
            # que le projet recevra
            layer = QgsProcessingUtils.mapLayerFromString(self.footprints,
                                                          context, True)
            if layer is not None and layer.isValid():
                layer.setRenderer(QgsSingleSymbolRenderer(
                    QgsFillSymbol.createSimple(FOOTPRINT_STYLE)))
        return {}

    def prepareAlgorithm(self, parameters, context, feedback):
        """
        La couche d'entree appartient au fil principal : elle se lit ici, avant
        que le calcul ne parte en arriere-plan.
        """
        if self.INPUT is None:
            return True
        source = self.parameterAsSource(parameters, self.INPUT, context)
        if source is None:
            raise QgsProcessingException(
                self.invalidSourceError(parameters, self.INPUT))
        self.read(source, context)
        return True

    def read(self, source, context):
        self.items = read_items(source, context)

    def write_documents(self, parameters, name, context, items, distances=None):
        sink, sink_id = self.parameterAsSink(
            parameters, name, context, _fields(), QgsWkbTypes.Type.Polygon,
            QgsCoordinateReferenceSystem(WEB))
        if sink is None:
            raise QgsProcessingException(self.invalidSinkError(parameters, name))
        for index, item in enumerate(items):
            sink.addFeature(_feature(item, distances[index] if distances else None),
                            QgsFeatureSink.Flag.FastInsert)
        self.footprints = sink_id
        return sink_id


class SearchAlgorithm(_Base):

    def name(self):
        return "rechercher"

    def displayName(self):
        return u"Rechercher des documents"

    def shortHelpString(self):
        return (u"Cherche les photos aériennes (ou les cartes anciennes) de la "
                u"Géoplateforme IGN qui touchent un cercle autour d'un lieu, "
                u"sur une période.\n\nSortie : leurs emprises, avec mission, "
                u"date, échelle et distance entre le lieu et le centre du "
                u"document. Une année à 0 ne limite pas la période.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterPoint("LIEU", u"Lieu"))
        self.addParameter(QgsProcessingParameterNumber(
            "RAYON", u"Rayon (m)", QgsProcessingParameterNumber.Type.Integer,
            300, minValue=10, maxValue=20000))
        self.addParameter(QgsProcessingParameterNumber(
            "ANNEE_DEBUT", u"Année de début",
            QgsProcessingParameterNumber.Type.Integer, 0, optional=True,
            minValue=0, maxValue=2100))
        self.addParameter(QgsProcessingParameterNumber(
            "ANNEE_FIN", u"Année de fin",
            QgsProcessingParameterNumber.Type.Integer, 0, optional=True,
            minValue=0, maxValue=2100))
        self.addParameter(QgsProcessingParameterEnum(
            "TYPE", u"Type de document", [k[0] for k in KINDS], defaultValue=0))
        self.addParameter(QgsProcessingParameterFeatureSink(
            "DOCUMENTS", u"Documents trouvés",
            QgsProcessing.SourceType.TypeVectorPolygon))
        self.addOutput(QgsProcessingOutputNumber("NOMBRE", u"Nombre de documents"))

    def processAlgorithm(self, parameters, context, feedback):
        point = self.parameterAsPoint(parameters, "LIEU", context,
                                      QgsCoordinateReferenceSystem(WGS))
        radius = self.parameterAsInt(parameters, "RAYON", context)
        year_min = self.parameterAsInt(parameters, "ANNEE_DEBUT", context) or None
        year_max = self.parameterAsInt(parameters, "ANNEE_FIN", context) or None
        kind = KINDS[self.parameterAsEnum(parameters, "TYPE", context)][1]
        search = ign_api.search_photos if kind == "photos" else ign_api.search_cards

        ring = ign_api.circle_ring(point.x(), point.y(), radius)
        try:
            collections = search(ring, year_min, year_max,
                                 is_canceled=feedback.isCanceled)
        except ign_api.Canceled:
            return {}
        except ign_api.IgnError as exc:
            raise QgsProcessingException(str(exc))

        cx, cy = ign_api.to_mercator(point.x(), point.y())
        cosine = max(0.1, math.cos(math.radians(point.y())))
        items = [item for collection in collections for item in collection.items]
        distances = [None if item.x is None or item.y is None else
                     round(math.hypot(item.x - cx, item.y - cy) * cosine, 1)
                     for item in items]
        sink_id = self.write_documents(parameters, "DOCUMENTS", context, items,
                                       distances)
        feedback.pushInfo(u"%d document(s) dans %d mission(s) ou série(s)."
                          % (len(items), len(collections)))
        return {"DOCUMENTS": sink_id, "NOMBRE": len(items)}


class NeighboursAlgorithm(_Base):

    INPUT = "DOCUMENT"

    def name(self):
        return "voisins"

    def displayName(self):
        return u"Rechercher les clichés voisins"

    def shortHelpString(self):
        return (u"Les autres clichés de la même mission qui recouvrent un cliché "
                u"(couples stéréoscopiques).\n\nSeule la première entité de "
                u"l'entrée est utilisée.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFeatureSource(
            "DOCUMENT", u"Cliché de départ",
            [QgsProcessing.SourceType.TypeVectorPolygon]))
        self.addParameter(QgsProcessingParameterFeatureSink(
            "DOCUMENTS", u"Clichés voisins",
            QgsProcessing.SourceType.TypeVectorPolygon))
        self.addOutput(QgsProcessingOutputNumber("NOMBRE", u"Nombre de clichés"))

    def processAlgorithm(self, parameters, context, feedback):
        items = self.items
        if not items or not items[0].is_photo:
            raise QgsProcessingException(u"Il faut une photo aérienne en entrée.")
        try:
            collections = ign_api.neighbours(items[0], feedback.isCanceled)
        except ign_api.Canceled:
            return {}
        except ign_api.IgnError as exc:
            raise QgsProcessingException(str(exc))
        found = [item for collection in collections for item in collection.items]
        sink_id = self.write_documents(parameters, "DOCUMENTS", context, found)
        feedback.pushInfo(u"%d cliché(s) voisin(s)." % len(found))
        return {"DOCUMENTS": sink_id, "NOMBRE": len(found)}


class ChooseAlgorithm(_Base):

    INPUT = "DOCUMENTS"

    def name(self):
        return "choisir"

    def displayName(self):
        return u"Choisir les clichés"

    def shortHelpString(self):
        return (u"Réduit le résultat d'une recherche à quelques clichés : un par "
                u"décennie, par année ou par mission.\n\nDans chaque groupe, le "
                u"cliché retenu est le mieux centré sur le lieu recherché, puis "
                u"le plus détaillé. Les vues obliques sont écartées. Si le "
                u"nombre maximal est dépassé, les groupes retenus sont répartis "
                u"sur toute la période.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFeatureSource(
            "DOCUMENTS", u"Documents trouvés",
            [QgsProcessing.SourceType.TypeVectorPolygon]))
        self.addParameter(QgsProcessingParameterEnum(
            "GROUPE", u"Clichés à garder", [g[0] for g in GROUPS], defaultValue=0))
        self.addParameter(QgsProcessingParameterNumber(
            "MAXIMUM", u"Nombre maximal (0 = sans limite)",
            QgsProcessingParameterNumber.Type.Integer, 8, minValue=0))
        self.addParameter(QgsProcessingParameterFeatureSink(
            "CHOIX", u"Clichés choisis",
            QgsProcessing.SourceType.TypeVectorPolygon, optional=True))
        self.addOutput(QgsProcessingOutputNumber("NOMBRE", u"Nombre de clichés"))

    def read(self, source, context):
        self.features = [QgsFeature(f) for f in source.getFeatures()]
        self.fields_in = source.fields()
        self.wkb = source.wkbType()
        self.crs = source.sourceCrs()

    def processAlgorithm(self, parameters, context, feedback):
        group = GROUPS[self.parameterAsEnum(parameters, "GROUPE", context)][1]
        maximum = self.parameterAsInt(parameters, "MAXIMUM", context)

        best = {}
        rows = []
        for feature in self.features:
            item = _item(feature)
            if item.oblique:
                continue
            distance = feature["distance"]
            try:
                distance = float(distance)
            except (TypeError, ValueError):
                distance = float("inf")
            year = item.year or 0
            key = {"decade": year // 10, "year": year,
                   "mission": (year, item.dataset),
                   "all": (year, item.dataset, item.ident)}[group]
            # mieux centre (par pas de 100 m), puis echelle la plus detaillee
            rank = (int(min(distance, 1e9) // 100), item.scale or 10 ** 9,
                    distance, item.ident)
            if key not in best or rank < best[key][0]:
                best[key] = (rank, feature)
        rows = [best[key][1] for key in sorted(best)]
        if maximum and len(rows) > maximum:
            step = (len(rows) - 1) / float(max(1, maximum - 1))
            rows = [rows[int(round(i * step))] for i in range(maximum)]

        wanted = parameters.get("CHOIX")
        if isinstance(wanted, QgsProcessingOutputLayerDefinition):
            wanted = wanted.sink.staticValue()
        if not wanted:
            # sortie laissee vide dans un modele (traitement par lot) : l'etape
            # suivante en a quand meme besoin
            parameters = dict(parameters, CHOIX=QgsProcessing.TEMPORARY_OUTPUT)
        sink, sink_id = self.parameterAsSink(
            parameters, "CHOIX", context, self.fields_in, self.wkb, self.crs)
        if sink is None:
            raise QgsProcessingException(self.invalidSinkError(parameters, "CHOIX"))
        for feature in rows:
            sink.addFeature(feature, QgsFeatureSink.Flag.FastInsert)
            item = _item(feature)
            feedback.pushInfo(u"%s — %s — %s" % (item.date, item.label(),
                                                 item.dataset))
        self.footprints = sink_id
        return {"CHOIX": sink_id, "NOMBRE": len(rows)}


def _focals(text):
    """« identifiant=152,53;autre=210 » en dictionnaire."""
    out = {}
    for part in (text or u"").split(";"):
        if not part.strip():
            continue
        name, _equal, value = part.rpartition("=")
        try:
            out[name.strip()] = float(value.strip().replace(",", "."))
        except ValueError:
            raise QgsProcessingException(u"Focale illisible : %s" % part)
    return out


class EdgesAlgorithm(_Base):

    INPUT = "DOCUMENTS"

    def name(self):
        return "marges"

    def displayName(self):
        return u"Lire les bords d'un cliché"

    def shortHelpString(self):
        return (u"Écrit, pour chaque cliché, une image des quatre marges du "
                u"film et y lit la focale, sans fabriquer d'autre produit ni "
                u"télécharger le scan complet. La valeur lue est comparée à la "
                u"table de Pompéi et notée dans focales.csv. L'image permet "
                u"aussi de relever à l'œil la focale, l'altitude ou l'heure. "
                u"Les valeurs renvoyées sont celles du premier cliché.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFeatureSource(
            "DOCUMENTS", u"Clichés",
            [QgsProcessing.SourceType.TypeVectorPolygon]))
        self.addParameter(QgsProcessingParameterFolderDestination(
            "DOSSIER", u"Dossier de sortie"))
        self.addOutput(QgsProcessingOutputString("IMAGE", u"Image écrite"))
        self.addOutput(QgsProcessingOutputNumber(
            "FOCALE_FILM", u"Focale lue sur le film (mm, 0 si rien)"))
        self.addOutput(QgsProcessingOutputNumber(
            "FOCALE_POMPEI", u"Focale de la table (mm, 0 si absente)"))
        self.addOutput(QgsProcessingOutputString("SOURCE", u"Valeur à retenir"))
        self.addOutput(QgsProcessingOutputString("CAPTURE", u"Capture de la focale"))

    def processAlgorithm(self, parameters, context, feedback):
        folder = self.parameterAsString(parameters, "DOSSIER", context)
        written, first, errors = [], None, []
        rep = processing.Reporter(say=feedback.pushInfo,
                                  canceled=feedback.isCanceled)
        for item in self.items:
            if feedback.isCanceled():
                break
            if item.is_photo and not item.digital:
                try:
                    path, record = processing.edges(item, folder, rep)
                except processing.Canceled:
                    break
                except Exception as exc:  # noqa: BLE001 - le suivant continue
                    errors.append(u"%s : %s" % (item.label(), exc))
                    feedback.reportError(errors[-1])
                    continue
                written.append(path)
                first = first or record
                feedback.pushInfo(path)
        if not written and errors:
            raise QgsProcessingException(errors[0])
        if not written:
            feedback.pushInfo(u"Aucun cliché argentique : rien à lire.")
        first = first or {"focale_film": 0, "focale_pompei": 0, "source": u"",
                          "capture": u""}
        capture = first["capture"]
        return {"DOSSIER": folder, "IMAGE": written[0] if written else u"",
                "FOCALE_FILM": first["focale_film"] or 0,
                "FOCALE_POMPEI": first["focale_pompei"] or 0,
                "SOURCE": first["source"],
                "CAPTURE": os.path.join(folder, capture) if capture else u""}


class NoteAlgorithm(_Base):

    INPUT = "DOCUMENTS"

    def name(self):
        return "noter"

    def displayName(self):
        return u"Noter la focale relevée sur un cliché"

    def shortHelpString(self):
        return (u"Inscrit dans focales.csv la focale relevée à l'œil sur les "
                u"bords d'un cliché, sans refabriquer l'image, pour qu'elle "
                u"puisse être signalée. 0 revient à la valeur lue "
                u"automatiquement.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFeatureSource(
            "DOCUMENTS", u"Clichés",
            [QgsProcessing.SourceType.TypeVectorPolygon]))
        self.addParameter(QgsProcessingParameterNumber(
            "FOCALE", u"Focale relevée (mm, 0 = lecture automatique)",
            type=QgsProcessingParameterNumber.Type.Double,
            defaultValue=0.0, minValue=0.0, maxValue=1000.0))
        self.addParameter(QgsProcessingParameterFolderDestination(
            "DOSSIER", u"Dossier de sortie"))
        self.addOutput(QgsProcessingOutputNumber("NOMBRE", u"Clichés notés"))

    def processAlgorithm(self, parameters, context, feedback):
        folder = self.parameterAsString(parameters, "DOSSIER", context)
        focal = self.parameterAsDouble(parameters, "FOCALE", context)
        count = 0
        for item in self.items:
            if item.is_photo and not item.digital:
                processing.note_choice(item, round(focal, 2) or None, folder)
                count += 1
        return {"DOSSIER": folder, "NOMBRE": count}


class ProduceAlgorithm(_Base):

    INPUT = "DOCUMENTS"

    def name(self):
        return "produire"

    def displayName(self):
        return u"Télécharger et caler les clichés"

    def shortHelpString(self):
        return (u"Fabrique pour chaque document le fichier demandé, comme "
                u"l'onglet Sélection du panneau.\n\nL'entrée est une couche "
                u"produite par « Rechercher des documents » ou « Choisir les "
                u"clichés » ; l'option « entités sélectionnées seulement » "
                u"limite le travail à quelques emprises.\n\nUn cliché dont le "
                u"recalage n'est pas fiable reste à la position de l'IGN, et le "
                u"journal le dit. Un échec sur un cliché n'arrête pas les autres.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFeatureSource(
            "DOCUMENTS", u"Clichés à traiter",
            [QgsProcessing.SourceType.TypeVectorPolygon]))
        self.addParameter(QgsProcessingParameterEnum(
            "PRODUIT", u"Fichier à fabriquer", [p[0] for p in PRODUCTS],
            defaultValue=0))
        self.addParameter(QgsProcessingParameterNumber(
            "GRAND_COTE", u"Grand côté des JPEG et PNG (pixels, 0 = origine)",
            QgsProcessingParameterNumber.Type.Integer, 4000, minValue=0))
        self.addParameter(QgsProcessingParameterNumber(
            "PIXEL", u"Pixel au sol des images calées (m, 0 = natif)",
            QgsProcessingParameterNumber.Type.Double, 0.0, minValue=0.0))
        self.addParameter(QgsProcessingParameterBoolean(
            "GARDER_SCAN", u"Conserver aussi le scan d'origine", False))
        self.addParameter(_advanced(QgsProcessingParameterBoolean(
            "NORD_EN_HAUT", u"JPEG et PNG : tourner pour mettre le nord en haut",
            True)))
        self.addParameter(_advanced(QgsProcessingParameterNumber(
            "FOCALE", u"Focale imposée à tous les clichés (mm, 0 = automatique)",
            QgsProcessingParameterNumber.Type.Double, 0.0, minValue=0.0)))
        self.addParameter(_advanced(QgsProcessingParameterString(
            "FOCALES", u"Focales imposées cliché par cliché "
            u"(identifiant=mm;…)", u"", optional=True)))
        self.addParameter(QgsProcessingParameterBoolean(
            "CHARGER", u"Ajouter les images calées au projet", True))
        self.addParameter(QgsProcessingParameterFolderDestination(
            "DOSSIER", u"Dossier de sortie"))
        self.addParameter(QgsProcessingParameterFeatureSink(
            "BILAN", u"Bilan, cliché par cliché",
            QgsProcessing.SourceType.TypeVector, optional=True,
            createByDefault=False))
        self.addOutput(QgsProcessingOutputMultipleLayers("IMAGES", u"Images produites"))
        self.addOutput(QgsProcessingOutputNumber("REUSSIS", u"Fichiers produits"))
        self.addOutput(QgsProcessingOutputNumber("RECALES", u"Clichés recalés sur l'ortho"))
        self.addOutput(QgsProcessingOutputNumber("ECHECS", u"Échecs"))

    def processAlgorithm(self, parameters, context, feedback):
        product = PRODUCTS[self.parameterAsEnum(parameters, "PRODUIT", context)][1]
        folder = self.parameterAsString(parameters, "DOSSIER", context)
        if not folder:
            raise QgsProcessingException(u"Indiquez un dossier de sortie.")
        os.makedirs(folder, exist_ok=True)
        load = self.parameterAsBool(parameters, "CHARGER", context)
        options = processing.Options(
            folder, product,
            max_size=self.parameterAsInt(parameters, "GRAND_COTE", context),
            res=self.parameterAsDouble(parameters, "PIXEL", context) or None,
            keep_scan=self.parameterAsBool(parameters, "GARDER_SCAN", context),
            north_up=self.parameterAsBool(parameters, "NORD_EN_HAUT", context),
            focal=self.parameterAsDouble(parameters, "FOCALE", context) or None,
            focals=_focals(self.parameterAsString(parameters, "FOCALES",
                                                  context)))

        items = self.items
        report, report_id = self.parameterAsSink(
            parameters, "BILAN", context, _report_fields(),
            QgsWkbTypes.Type.NoGeometry, QgsCoordinateReferenceSystem())

        def note(item, path, level, error, record=None):
            if report is None:
                return
            record = record or {}
            row = QgsFeature(_report_fields())
            row.setAttributes([item.ident, item.dataset, path, level, error,
                               record.get("focale"), record.get("source"),
                               record.get("focale_film"),
                               record.get("focale_pompei"),
                               os.path.join(folder, record["capture"])
                               if record.get("capture") else u""])
            report.addFeature(row, QgsFeatureSink.Flag.FastInsert)

        if not items:
            feedback.pushWarning(u"Aucun document à traiter.")

        images, produced, matched, failed = [], 0, 0, 0
        geo = (processing.MATCHED, processing.RELIEF, processing.PLACED)
        for index, item in enumerate(items):
            if feedback.isCanceled():
                break
            title = u"%s — %s — %s" % (item.year or u"?", item.label(), item.dataset)
            feedback.pushInfo(u"[%d/%d] %s" % (index + 1, len(items), title))
            reporter = processing.Reporter(
                say=feedback.pushInfo, canceled=feedback.isCanceled,
                progress=lambda p, i=index: feedback.setProgress(
                    (i * 100.0 + p) / len(items)))
            try:
                path, level = processing.produce(item, options, reporter)
            except (processing.Canceled, ign_api.Canceled):
                break
            except Exception as exc:  # noqa: BLE001
                failed += 1
                feedback.reportError(u"  échec : %s" % exc)
                note(item, u"", u"", str(exc))
                continue
            produced += 1
            note(item, path, level or u"", u"", reporter.record)
            if level in (processing.MATCHED, processing.RELIEF):
                matched += 1
            if level in geo:
                images.append(path)
                if load:
                    name = u"%s (%s)" % (title, processing.LEVEL_LABELS[level])
                    context.addLayerToLoadOnCompletion(
                        path, QgsProcessingContext.LayerDetails(
                            name, context.project(), "IMAGES"))

        if items and not produced and failed:
            raise QgsProcessingException(u"Aucun fichier produit.")
        feedback.pushInfo(u"%d fichier(s) produit(s), dont %d cliché(s) recalé(s) ; "
                          u"%d échec(s)." % (produced, matched, failed))
        results = {"DOSSIER": folder, "IMAGES": images, "REUSSIS": produced,
                   "RECALES": matched, "ECHECS": failed}
        if report is not None:
            results["BILAN"] = report_id
        return results


class PlaceAlgorithm(_Base):

    INPUT = "DOCUMENT"

    def name(self):
        return "poser"

    def displayName(self):
        return u"Poser un cliché sur la carte"

    def shortHelpString(self):
        return (u"Fabrique une image légère (2 000 pixels) géoréférencée d'un "
                u"cliché, sans télécharger le scan complet : position publiée "
                u"par l'IGN, ou recalée sur l'ortho actuelle.\n\nSeule la "
                u"première entité de l'entrée est utilisée.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFeatureSource(
            "DOCUMENT", u"Cliché",
            [QgsProcessing.SourceType.TypeVectorPolygon]))
        self.addParameter(QgsProcessingParameterBoolean(
            "RECALER", u"Recaler sur l'ortho actuelle", True))
        self.addParameter(QgsProcessingParameterBoolean(
            "CHARGER", u"Ajouter l'image au projet", True))
        self.addParameter(QgsProcessingParameterFolderDestination(
            "DOSSIER", u"Dossier de l'image"))
        self.addOutput(QgsProcessingOutputRasterLayer("IMAGE", u"Image posée"))
        self.addOutput(QgsProcessingOutputString("NIVEAU", u"Qualité du placement"))

    def processAlgorithm(self, parameters, context, feedback):
        items = self.items
        if not items:
            raise QgsProcessingException(u"Aucun cliché en entrée.")
        item = items[0]
        folder = self.parameterAsString(parameters, "DOSSIER", context)
        reporter = processing.Reporter(say=feedback.pushInfo,
                                       canceled=feedback.isCanceled,
                                       progress=feedback.setProgress)
        try:
            path, level = processing.map_preview(
                item, folder, self.parameterAsBool(parameters, "RECALER", context),
                reporter)
        except (processing.Canceled, ign_api.Canceled):
            return {}
        except (ValueError, RuntimeError, ign_api.IgnError) as exc:
            raise QgsProcessingException(str(exc))
        if self.parameterAsBool(parameters, "CHARGER", context):
            name = u"%s — %s (%s)" % (item.year or u"?", item.label(),
                                      processing.LEVEL_LABELS[level])
            context.addLayerToLoadOnCompletion(
                path, QgsProcessingContext.LayerDetails(
                    name, context.project(), "IMAGE"))
        return {"IMAGE": path, "NIVEAU": level}


class FootprintsAlgorithm(_Base):

    INPUT = "DOCUMENTS"

    def name(self):
        return "emprises"

    def displayName(self):
        return u"Exporter les emprises (GeoPackage)"

    def shortHelpString(self):
        return (u"Emprises et attributs des documents (famille, série, "
                u"identifiant, date, échelle, orientation) dans un GeoPackage.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFeatureSource(
            "DOCUMENTS", u"Documents",
            [QgsProcessing.SourceType.TypeVectorPolygon]))
        self.addParameter(QgsProcessingParameterFileDestination(
            "FICHIER", u"GeoPackage", u"GeoPackage (*.gpkg)"))

    def processAlgorithm(self, parameters, context, feedback):
        items = self.items
        path = self.parameterAsFileOutput(parameters, "FICHIER", context)
        try:
            store.export_geopackage(items, path)
        except (RuntimeError, AttributeError) as exc:
            raise QgsProcessingException(u"Export impossible : %s" % exc)
        return {"FICHIER": path}


class PompeiAlgorithm(_Base):

    INPUT = "DOCUMENTS"

    def name(self):
        return "pompei"

    def displayName(self):
        return u"Préparer un chantier Pompéi"

    def shortHelpString(self):
        return (u"Écrit, par mission, le fichier de sélection attendu par "
                u"Pompéi (la chaîne photogrammétrique de l'IGN) et les "
                u"commandes à lancer. Le calcul se fait ensuite avec Pompéi.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFeatureSource(
            "DOCUMENTS", u"Clichés",
            [QgsProcessing.SourceType.TypeVectorPolygon]))
        self.addParameter(QgsProcessingParameterFolderDestination(
            "DOSSIER", u"Dossier du chantier"))
        self.addOutput(QgsProcessingOutputNumber("MISSIONS", u"Missions exportées"))

    def processAlgorithm(self, parameters, context, feedback):
        items = self.items
        folder = self.parameterAsString(parameters, "DOSSIER", context)
        missions = store.export_pompei(items, folder)
        return {"DOSSIER": folder, "MISSIONS": len(missions)}


class LocateAlgorithm(_Base):

    def name(self):
        return "localiser"

    def displayName(self):
        return u"Localiser un lieu par son nom"

    def shortHelpString(self):
        return (u"Cherche une adresse ou un nom de lieu avec le géocodage de "
                u"la Géoplateforme et rend le premier résultat, sous la forme "
                u"d'un point utilisable par « Rechercher des photos ».")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterString(
            "TEXTE", u"Adresse ou lieu"))
        self.addOutput(QgsProcessingOutputString("LIEU", u"Point trouvé"))
        self.addOutput(QgsProcessingOutputString("NOM", u"Libellé trouvé"))

    def processAlgorithm(self, parameters, context, feedback):
        text = self.parameterAsString(parameters, "TEXTE", context).strip()
        results = ign_api.geocode(text, 1)
        if not results:
            raise QgsProcessingException(u"Aucun lieu trouvé pour « %s »." % text)
        label, lon, lat = results[0]
        feedback.pushInfo(label)
        return {"LIEU": u"%.7f,%.7f [EPSG:4326]" % (lon, lat), "NOM": label}


class ReportAlgorithm(_Base):

    def name(self):
        return "signaler"

    def displayName(self):
        return u"Signaler des focales à vérifier (Pompéi)"

    def shortHelpString(self):
        return (u"À partir d'un dossier d'images traitées, rassemble les "
                u"clichés dont la focale lue sur le film diffère de celle de "
                u"la table Pompéi : un tableau, les captures du film et un "
                u"texte à coller dans un ticket. Rien n'est envoyé.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFile(
            "RESULTATS", u"Dossier des images traitées",
            behavior=QgsProcessingParameterFile.Behavior.Folder))
        self.addParameter(QgsProcessingParameterNumber(
            "SEUIL", u"Écart minimal avec la table (mm)",
            type=QgsProcessingParameterNumber.Type.Double,
            defaultValue=1.0, minValue=0.0))
        self.addParameter(QgsProcessingParameterFolderDestination(
            "DOSSIER", u"Dossier du signalement"))
        self.addOutput(QgsProcessingOutputNumber("NOMBRE", u"Clichés signalés"))

    def processAlgorithm(self, parameters, context, feedback):
        source = self.parameterAsString(parameters, "RESULTATS", context)
        target = self.parameterAsString(parameters, "DOSSIER", context)
        threshold = self.parameterAsDouble(parameters, "SEUIL", context)
        if not os.path.isfile(os.path.join(source, "focales.csv")):
            feedback.pushInfo(u"Aucune focale relevée dans ce dossier : rien "
                              u"à signaler.")
            return {"DOSSIER": target, "NOMBRE": 0}
        count = signalement.write(source, target, threshold)
        if count:
            feedback.pushInfo(u"%d cliché(s) à signaler. Relisez "
                              u"signalement.md, collez-le dans un ticket et "
                              u"glissez-y les captures." % count)
        else:
            feedback.pushInfo(u"Aucune focale à signaler.")
        return {"DOSSIER": target, "NOMBRE": count}


class RltProvider(QgsProcessingProvider):

    def id(self):
        return "rlt"

    def name(self):
        return u"Remonter le Temps (PVA IGN)"

    def icon(self):
        return QIcon(os.path.join(PLUGIN_DIR, "icons", "rlt.svg"))

    def loadAlgorithms(self):
        for algorithm in (SearchAlgorithm(), NeighboursAlgorithm(),
                          ChooseAlgorithm(), ProduceAlgorithm(), PlaceAlgorithm(),
                          FootprintsAlgorithm(), PompeiAlgorithm(),
                          ReportAlgorithm(), EdgesAlgorithm(), NoteAlgorithm(),
                          LocateAlgorithm()):
            self.addAlgorithm(algorithm)
        # les modeles livres avec l'extension : leurs etapes ne se resolvent
        # que si le fournisseur est deja inscrit, d'ou le second chargement
        if QgsApplication.processingRegistry().providerById(self.id()) is None:
            return
        if os.path.isdir(MODEL_DIR):
            for name in sorted(os.listdir(MODEL_DIR)):
                if not name.endswith(".model3"):
                    continue
                model = QgsProcessingModelAlgorithm()
                if model.fromFile(os.path.join(MODEL_DIR, name)):
                    self.addAlgorithm(model)


def register():
    """Inscrit le fournisseur et le rend ; a retirer avec unregister."""
    provider = RltProvider()
    if not QgsApplication.processingRegistry().addProvider(provider):
        return None
    provider.refreshAlgorithms()
    return provider


def unregister(provider):
    if provider is not None:
        QgsApplication.processingRegistry().removeProvider(provider)
