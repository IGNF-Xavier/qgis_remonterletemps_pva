# -*- coding: utf-8 -*-
"""
Extension de repli, chargee quand l'import du plugin echoue.

Elle n'importe ni numpy ni GDAL : son seul role est d'afficher un diagnostic
lisible plutot que de laisser QGIS montrer une trace tronquee. Cela evite le
cas classique ou la vraie cause (conflit de versions de numpy) est masquee par
l'erreur secondaire survenue en tentant de l'ecrire sur un flux absent.
"""

import os

from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction, QMessageBox

from qgis.core import Qgis

PLUGIN_DIR = os.path.dirname(__file__)
MENU = u"&Remonter le Temps (PVA IGN)"


class BrokenPlugin(object):
    """Plugin degrade : n'expose qu'un rapport d'erreur."""

    def __init__(self, iface, trace):
        self.iface = iface
        self.trace = trace
        self.action = None

    def initProcessing(self):
        pass

    def initGui(self):
        icon = QIcon(os.path.join(PLUGIN_DIR, "icons", "rlt.svg"))
        self.action = QAction(icon, u"Remonter le Temps - diagnostic",
                              self.iface.mainWindow())
        self.action.triggered.connect(self.show_report)
        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToRasterMenu(MENU, self.action)
        self.iface.messageBar().pushMessage(
            u"Remonter le temps",
            u"L'extension n'a pas pu se charger : cliquez sur son icone pour "
            u"le diagnostic.",
            level=getattr(Qgis, "MessageLevel", Qgis).Critical, duration=12)

    def unload(self):
        if self.action is not None:
            self.iface.removeToolBarIcon(self.action)
            self.iface.removePluginRasterMenu(MENU, self.action)
            self.action = None

    def report(self):
        return (
            u"L'extension n'a pas pu démarrer.\n\n"
            u"La cause la plus fréquente est un conflit entre deux "
            u"installations de numpy : QGIS embarque la sienne, et une autre, "
            u"présente dans le site utilisateur, passe avant sur sys.path. Les "
            u"modules compilés contre l'une (GDAL, scipy) refusent alors de "
            u"s'exécuter avec l'autre.\n\n"
            u"Correction, depuis l'OSGeo4W Shell :\n"
            u"    python -m pip uninstall numpy\n"
            u"    python -c \"import numpy; print(numpy.__file__)\"\n"
            u"Le chemin affiché doit se trouver dans l'installation de QGIS.\n\n"
            u"--- Trace d'origine ---\n%s" % self.trace)

    def show_report(self):
        box = QMessageBox(self.iface.mainWindow())
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(u"Remonter le Temps - diagnostic")
        box.setText(u"L'extension n'a pas pu se charger.")
        box.setDetailedText(self.report())
        box.exec()
