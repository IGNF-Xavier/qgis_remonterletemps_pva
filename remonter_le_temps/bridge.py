# -*- coding: utf-8 -*-
"""
Le panneau appelle les traitements par ici, de la meme facon que la boite a
outils de QGIS : couches et contexte sont crees dans le fil principal, et la
tache Processing de QGIS fait le calcul en arriere-plan.
"""

from qgis.core import (QgsApplication, QgsProcessingAlgRunnerTask,
                       QgsProcessingContext, QgsProcessingFeedback,
                       QgsProcessingUtils)
from qgis.PyQt.QtCore import pyqtSignal

from . import ign_api, toolbox

TEMPORARY = "TEMPORARY_OUTPUT"


class Feedback(QgsProcessingFeedback):
    """Retransmet les messages du traitement et retient les erreurs."""

    message = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.errors = []

    def pushInfo(self, message):
        self.message.emit(message)

    def pushWarning(self, message):
        self.message.emit(message)

    def reportError(self, message, fatalError=False):
        self.errors.append(message)
        self.message.emit(message)


class Result(object):
    """Sorties d'un traitement, lisibles tant que cet objet existe."""

    def __init__(self, values, context):
        self.values = values
        self.context = context

    def __getitem__(self, name):
        return self.values[name]

    def _layer(self, name):
        return QgsProcessingUtils.mapLayerFromString(self.values[name], self.context)

    def items(self, name):
        return toolbox.read_items(self._layer(name), self.context)

    def rows(self, name):
        layer = self._layer(name)
        names = [f.name() for f in layer.fields()]
        return [dict(zip(names, feature.attributes()))
                for feature in layer.getFeatures()]


def task(algorithm, parameters, done):
    """
    Tache executant rlt:<algorithm>, a confier au gestionnaire de taches.
    done(resultat, erreur, annule) est appele dans le fil principal.
    Retourne (tache, retour) ; le retour porte les messages.
    """
    alg = QgsApplication.processingRegistry().createAlgorithmById("rlt:" + algorithm)
    if alg is None:
        raise ign_api.IgnError(u"Traitement « %s » indisponible : rechargez "
                               u"l'extension." % algorithm)
    context = QgsProcessingContext()
    feedback = Feedback()
    valid, reason = alg.checkParameterValues(parameters, context)
    if not valid:
        raise ign_api.IgnError(reason)
    runner = QgsProcessingAlgRunnerTask(alg, parameters, context, feedback)

    def finished(ok, values):
        if feedback.isCanceled():
            done(None, None, True)
        elif not ok:
            done(None, feedback.errors[-1] if feedback.errors else
                 u"Le traitement « %s » a échoué." % algorithm, False)
        else:
            done(Result(values, context), None, False)

    runner.executed.connect(finished)
    # le contexte et le retour doivent vivre aussi longtemps que la tache
    runner.keep = (alg, context, feedback, parameters)
    return runner, feedback
