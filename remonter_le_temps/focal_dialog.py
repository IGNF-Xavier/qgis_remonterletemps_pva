# -*- coding: utf-8 -*-
"""
La focale d'un cliche : ce qui a ete lu sur le film, ce que dit la table de
Pompei, la capture qui permet de trancher, et la valeur a utiliser.
"""

import os

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QPixmap
from qgis.PyQt.QtWidgets import (QButtonGroup, QDialog, QDialogButtonBox,
                                 QDoubleSpinBox, QGroupBox, QHBoxLayout,
                                 QLabel, QPushButton, QRadioButton,
                                 QVBoxLayout)

from . import focales
from .store import french_number


class Millimetres(QDoubleSpinBox):
    """Accepte le point comme la virgule : les films portent l'un ou l'autre."""

    def _local(self, text):
        point = self.locale().decimalPoint()
        return text.replace(u".", point).replace(u",", point)

    def validate(self, text, pos):
        return super().validate(self._local(text), pos)

    def valueFromText(self, text):
        return super().valueFromText(self._local(text))


class FocalDialog(QDialog):
    """
    Apres exec(), value() donne la focale imposee (mm) ou None pour le choix
    automatique, et recompute dit si le relief doit etre recalcule.
    """

    def __init__(self, item, record, forced, show_edges, parent=None):
        super().__init__(parent)
        self.recompute = False
        self.setWindowTitle(u"Focale — %s" % item.label())
        self.setMinimumWidth(440)
        record = record or {}
        mission = focales.lookup(item.series)
        self.table = record.get("focale_pompei") or (
            round(mission.focal * 1000, 2) if mission else None)
        self.film = record.get("focale_film")

        layout = QVBoxLayout(self)
        title = QLabel(u"<b>%s</b> — %s" % (item.label(), item.dataset))
        title.setWordWrap(True)
        layout.addWidget(title)

        self.picture = QLabel()
        self.picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.picture.setWordWrap(True)
        if not self._show_capture(record.get("capture")):
            self.picture.setText(u"<i>Pas de capture : rien n'a été lu sur ce "
                                 u"cliché, ou ses bords n'ont pas encore été "
                                 u"lus.</i>")
        layout.addWidget(self.picture)

        row = QHBoxLayout()
        row.addStretch(1)
        self.edges_btn = QPushButton(u"Lire et voir les bords du cliché")
        self.edges_btn.setToolTip(u"Lit la focale dans les quatre marges du "
                                  u"film, sans lancer le traitement, et ouvre "
                                  u"ces marges pour un contrôle à l'œil")
        self.edges_btn.setAutoDefault(False)
        self.edges_btn.clicked.connect(
            lambda _checked=False: self._edges(item, show_edges))
        row.addWidget(self.edges_btn)
        row.addStretch(1)
        layout.addLayout(row)

        group = QGroupBox(u"Focale à utiliser pour le relief")
        choices = QVBoxLayout(group)
        self.group = QButtonGroup(self)
        self.auto = QRadioButton(u"Automatique : le film s'il concorde, "
                                 u"sinon Pompéi")
        self.from_film = QRadioButton(self._film_text())
        self.from_table = QRadioButton(
            u"Table de Pompéi : %s mm" % french_number(self.table) if self.table
            else u"Table de Pompéi : mission absente")
        self.other = QRadioButton(u"Relevée par vous :")
        self.spin = Millimetres()
        self.spin.setRange(40.0, 1000.0)
        self.spin.setDecimals(2)
        self.spin.setSuffix(u" mm")
        self.spin.setValue(forced or self.film or self.table or 152.0)
        self.from_film.setEnabled(bool(self.film))
        self.from_table.setEnabled(bool(self.table))
        for button in (self.auto, self.from_film, self.from_table):
            self.group.addButton(button)
            choices.addWidget(button)
        other = QHBoxLayout()
        other.addWidget(self.other)
        other.addWidget(self.spin)
        other.addStretch(1)
        self.group.addButton(self.other)
        choices.addLayout(other)
        layout.addWidget(group)
        # saisir une valeur, c'est la choisir
        self.spin.valueChanged.connect(lambda _v: self.other.setChecked(True))

        if (record.get("source") or u"").endswith(u"discordant"):
            self.from_film.setText(self._film_text()
                                   + u" — contredit Pompéi, à vérifier")

        if not forced:
            self.auto.setChecked(True)
        elif self.film and abs(forced - self.film) < 0.005:
            self.from_film.setChecked(True)
        elif self.table and abs(forced - self.table) < 0.005:
            self.from_table.setChecked(True)
        else:
            self.other.setChecked(True)

        buttons = QDialogButtonBox()
        self.redo_btn = buttons.addButton(
            u"Recalculer le relief", QDialogButtonBox.ButtonRole.AcceptRole)
        self.redo_btn.setDefault(True)
        self.save_btn = buttons.addButton(
            u"Enregistrer", QDialogButtonBox.ButtonRole.ApplyRole)
        self.save_btn.setToolTip(u"La valeur servira à la prochaine fabrication")
        buttons.addButton(u"Annuler", QDialogButtonBox.ButtonRole.RejectRole)
        self.redo_btn.clicked.connect(self._redo)
        self.save_btn.clicked.connect(lambda _checked=False: self.accept())
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _film_text(self):
        return u"Lue sur le film : %s mm" % french_number(self.film) if self.film \
            else u"Lue sur le film : rien"

    def _show_capture(self, capture):
        image = QPixmap(capture) if capture and os.path.isfile(capture) else None
        if image is None or image.isNull():
            return False
        self.picture.setWordWrap(False)
        self.picture.setPixmap(image.scaled(
            420, 260, Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation))
        self.picture.setToolTip(u"Extrait du film où la valeur a été lue")
        return True

    def _read(self, record):
        """Affiche ce que la lecture des bords vient de donner."""
        self.table = record.get("focale_pompei") or self.table
        self.film = record.get("focale_film")
        self.from_film.setText(self._film_text())
        self.from_film.setEnabled(bool(self.film))
        if not self._show_capture(record.get("capture")):
            self.picture.setText(u"<i>Rien lu automatiquement : relevez la "
                                 u"valeur sur l'image des bords, puis "
                                 u"saisissez-la ci-dessous.</i>")
        if (record.get("source") or u"").endswith(u"discordant"):
            self.from_film.setText(self._film_text()
                                   + u" — contredit Pompéi, à vérifier")
        if self.film and not self.other.isChecked():
            self.spin.blockSignals(True)
            self.spin.setValue(self.film)
            self.spin.blockSignals(False)
        self.adjustSize()

    def _edges(self, item, show_edges):
        label = self.edges_btn.text()

        def finished(record=None):
            try:
                self.edges_btn.setText(label)
                self.edges_btn.setEnabled(True)
                if record:
                    self._read(record)
            except RuntimeError:        # la fenetre a ete fermee entre-temps
                pass

        self.edges_btn.setEnabled(False)
        self.edges_btn.setText(u"Lecture du film…")
        if not show_edges(item, finished):
            finished()

    def _redo(self, _checked=False):
        self.recompute = True
        self.accept()

    def value(self):
        if self.from_film.isChecked():
            return self.film
        if self.from_table.isChecked():
            return self.table
        if self.other.isChecked():
            return round(self.spin.value(), 2)
        return None
