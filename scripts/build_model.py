#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Ecrit le modele Processing livre avec l'extension. A lancer avec le Python de
QGIS, depuis la racine du depot :

    python-qgis.bat scripts/build_model.py
"""

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from qgis.core import (  # noqa: E402
    QgsApplication, QgsProcessingModelAlgorithm, QgsProcessingModelChildAlgorithm,
    QgsProcessingModelChildDependency,
    QgsProcessingModelChildParameterSource, QgsProcessingModelOutput,
    QgsProcessingModelParameter, QgsProcessingParameterEnum,
    QgsProcessingParameterFile, QgsProcessingParameterNumber,
    QgsProcessingParameterPoint,
)
from qgis.PyQt.QtCore import QPointF  # noqa: E402

app = QgsApplication.instance() or QgsApplication([], True)
app.initQgis()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from remonter_le_temps import toolbox  # noqa: E402

provider = toolbox.register()
DEST = os.path.join(toolbox.MODEL_DIR, "un_lieu_a_travers_le_temps.model3")

model = QgsProcessingModelAlgorithm(u"Un lieu à travers le temps", u"Automatisation")


def parameter(definition, x, y, help_text):
    definition.setHelp(help_text)
    component = QgsProcessingModelParameter(definition.name())
    component.setPosition(QPointF(x, y))
    component.setDescription(definition.name())
    model.addModelParameter(definition, component)


INTEGER = QgsProcessingParameterNumber.Type.Integer
inputs = [
    (QgsProcessingParameterPoint("LIEU", u"Lieu"),
     u"Le point autour duquel chercher : cliquez sur la carte."),
    (QgsProcessingParameterNumber("RAYON", u"Rayon (m)", INTEGER, 300,
                                  minValue=10, maxValue=20000),
     u"Rayon de recherche autour du lieu."),
    (QgsProcessingParameterNumber("ANNEE_DEBUT", u"Année de début", INTEGER,
                                  1945, minValue=0, maxValue=2100),
     u"Première année cherchée (0 = sans limite)."),
    (QgsProcessingParameterNumber("ANNEE_FIN", u"Année de fin", INTEGER, 2000,
                                  minValue=0, maxValue=2100),
     u"Dernière année cherchée (0 = sans limite)."),
    (QgsProcessingParameterEnum("GROUPE", u"Clichés à garder",
                                [g[0] for g in toolbox.GROUPS], defaultValue=0),
     u"Un cliché par décennie, par année, par mission, ou tous."),
    (QgsProcessingParameterNumber("MAXIMUM", u"Nombre maximal de clichés",
                                  INTEGER, 6, minValue=0),
     u"Limite le temps de traitement et la place disque (0 = sans limite)."),
    (QgsProcessingParameterEnum("PRODUIT", u"Fichier à fabriquer",
                                [p[0] for p in toolbox.PRODUCTS], defaultValue=0),
     u"Image calée sur l'ortho, corrigée du relief, JPEG, PNG ou scan."),
    (QgsProcessingParameterFile("DOSSIER", u"Dossier de sortie",
                                QgsProcessingParameterFile.Behavior.Folder),
     u"Les images calées sont écrites dans son sous-dossier « calages »."),
]
for index, (definition, help_text) in enumerate(inputs):
    parameter(definition, 130, 60 + 75 * index, help_text)


def from_input(name):
    return [QgsProcessingModelChildParameterSource.fromModelParameter(name)]


def static(value):
    return [QgsProcessingModelChildParameterSource.fromStaticValue(value)]


def from_child(child, output):
    return [QgsProcessingModelChildParameterSource.fromChildOutput(child, output)]


def expression(text):
    return [QgsProcessingModelChildParameterSource.fromExpression(text)]


def step(algorithm, ident, title, y, sources, note, after=()):
    child = QgsProcessingModelChildAlgorithm(algorithm)
    child.setChildId(ident)
    child.setDescription(title)
    child.setPosition(QPointF(520, y))
    for name, source in sources.items():
        child.addParameterSources(name, source)
    comment = child.comment()
    comment.setDescription(note)
    comment.setPosition(QPointF(800, y))
    child.setComment(comment)
    if after:
        child.setDependencies([QgsProcessingModelChildDependency(c) for c in after])
    model.addChildAlgorithm(child)


step("rlt:rechercher", "recherche", u"1. Rechercher les photos", 130, {
    "LIEU": from_input("LIEU"), "RAYON": from_input("RAYON"),
    "ANNEE_DEBUT": from_input("ANNEE_DEBUT"),
    "ANNEE_FIN": from_input("ANNEE_FIN"), "TYPE": static(0),
}, u"Toutes les photos aériennes qui touchent le cercle.")
step("rlt:choisir", "choix", u"2. Choisir les clichés", 290, {
    "DOCUMENTS": from_child("recherche", "DOCUMENTS"),
    "GROUPE": from_input("GROUPE"), "MAXIMUM": from_input("MAXIMUM"),
}, u"Le cliché le mieux centré de chaque période.")
step("rlt:marges", "lecture", u"3. Lire les bords du film", 450, {
    "DOCUMENTS": from_child("choix", "CHOIX"), "DOSSIER": from_input("DOSSIER"),
}, u"La focale inscrite sur le film et une image des marges, avant de caler.")
step("rlt:produire", "production", u"4. Télécharger et caler", 610, {
    "DOCUMENTS": from_child("choix", "CHOIX"),
    "PRODUIT": from_input("PRODUIT"), "DOSSIER": from_input("DOSSIER"),
    "GRAND_COTE": static(4000), "PIXEL": static(0.0),
    "GARDER_SCAN": static(False), "CHARGER": static(True),
}, u"Calage sur l'ortho et ajout au projet.", after=("lecture",))
step("rlt:signaler", "signalement", u"5. Signaler les écarts", 770, {
    "RESULTATS": from_input("DOSSIER"), "SEUIL": static(1.0),
    "DOSSIER": expression("@DOSSIER || '/signalement'"),
}, u"Les focales du film qui contredisent la table de Pompéi.",
     after=("production",))

output = QgsProcessingModelOutput("EMPRISES")
output.setChildId("choix")
output.setChildOutputName("CHOIX")
output.setPosition(QPointF(800, 360))
output.setDescription(u"Emprises")
output.setMandatory(False)      # en lot, la colonne peut rester vide
model.childAlgorithm("choix").setModelOutputs({output.name(): output})
model.updateDestinationParameters()
# sans cela QGIS range les parametres par ordre alphabetique
model.setParameterOrder([definition.name() for definition, _ in inputs])

model.setHelpContent({
    "ALG_DESC": u"Cherche les photos aériennes de l'IGN autour d'un lieu, garde "
                u"un cliché par période, lit la focale sur les bords des films, "
                u"les télécharge et les cale sur l'ortho actuelle, puis signale "
                u"les focales qui contredisent la table de Pompéi. Le projet "
                u"reçoit les emprises et les images, de quoi comparer les "
                u"époques.",
    "SHORT_DESC": u"Une série de photos anciennes calées pour un lieu.",
    "HELP_URL": toolbox.HELP_URL,
    "ALG_CREATOR": u"Xavier Thauvin",
    "ALG_VERSION": "1.1",
})

if not model.toFile(DEST):
    sys.exit("ecriture impossible : " + DEST)
print("modele ecrit :", DEST)
print("parametres :", [d.name() for d in model.parameterDefinitions()])
toolbox.unregister(provider)
