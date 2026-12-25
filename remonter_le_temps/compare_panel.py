# -*- coding: utf-8 -*-
"""Onglet Comparer : choix des deux epoques et du mode d'affichage."""

from qgis.core import QgsLayerTree, QgsProject, QgsRasterLayer
from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtWidgets import (QButtonGroup, QComboBox, QGridLayout,
                                 QHBoxLayout, QLabel, QPushButton, QSlider,
                                 QVBoxLayout, QWidget)

from .compare import (LENS, MAPS, PHOTOS, SIDE, SWIPE_H, SWIPE_V, TODAY,
                      Comparison)

GROUP = u"Remonter le Temps"        # le groupe de couches cree par le panneau
SELECTION_LABEL = u"Sélection du panneau Couches"
# metropole, en Web Mercator
FRANCE = [(-570000, 5060000), (1060000, 5060000), (1060000, 6640000),
          (-570000, 6640000)]

MODES = ((SWIPE_V, u"Rideau gauche / droite", u"À gauche", u"À droite",
          u"Faites glisser la ligne pour passer d'une époque à l'autre."),
         (SWIPE_H, u"Rideau haut / bas", u"En haut", u"En bas",
          u"Faites glisser la ligne pour passer d'une époque à l'autre."),
         (LENS, u"Loupe", u"Dans la loupe", u"Autour",
          u"La loupe suit la souris."),
         (SIDE, u"Côte à côte", u"À gauche", u"À droite",
          u"Les deux moitiés montrent le même endroit ; le repère rouge suit "
          u"la souris."))


class ComparePanel(QWidget):

    def __init__(self, dock):
        super().__init__(dock)
        self.dock = dock
        self.comparison = Comparison(dock.iface.mapCanvas(), self._stopped,
                                     self._selected_layers)
        self._chosen = False           # l'utilisateur a choisi lui-meme le 1er cote
        self._build()
        # la legende est mise a jour apres le signal du projet : on attend
        self._reload_timer = QTimer(self)
        self._reload_timer.setSingleShot(True)
        self._reload_timer.timeout.connect(self.reload_layers)
        project = QgsProject.instance()
        project.layersAdded.connect(self._layers_changed)
        project.layersRemoved.connect(self._layers_changed)
        self._tree = dock.iface.layerTreeView()
        if self._tree is not None:
            self._tree.selectionModel().selectionChanged.connect(self._selection_changed)
        self.reload_layers()
        self._mode_changed(SWIPE_V)

    def _build(self):
        layout = QVBoxLayout(self)
        intro = QLabel(u"Comparez deux époques directement sur la carte.")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        grid = QGridLayout()
        self.modes = QButtonGroup(self)
        self.mode_buttons = {}
        for index, (mode, label, _a, _b, _hint) in enumerate(MODES):
            button = QPushButton(label)
            button.setCheckable(True)
            button.setChecked(mode == SWIPE_V)
            button.clicked.connect(lambda _c=False, m=mode: self._mode_changed(m))
            self.modes.addButton(button)
            self.mode_buttons[mode] = button
            grid.addWidget(button, index // 2, index % 2)
        layout.addLayout(grid)

        self.first_label = QLabel()
        self.first = QComboBox()
        self.second_label = QLabel()
        self.second = QComboBox()
        for label, combo in ((self.first_label, self.first),
                             (self.second_label, self.second)):
            combo.setMaxVisibleItems(20)
            combo.setMinimumContentsLength(20)
            combo.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            layout.addWidget(label)
            layout.addWidget(combo)
        self.first.activated.connect(self._first_chosen)
        self.second.activated.connect(lambda _i: self._apply())

        self.swap_btn = QPushButton(u"Inverser les deux côtés")
        self.swap_btn.clicked.connect(self.swap)
        layout.addWidget(self.swap_btn)

        row = QHBoxLayout()
        self.radius_label = QLabel(u"Taille de la loupe")
        self.radius = QSlider(Qt.Orientation.Horizontal)
        self.radius.setRange(50, 350)
        self.radius.setValue(self.comparison.radius)
        self.radius.valueChanged.connect(self.comparison.set_radius)
        row.addWidget(self.radius_label)
        row.addWidget(self.radius, 1)
        layout.addLayout(row)

        self.start_btn = QPushButton()
        self.start_btn.setCheckable(True)
        self.start_btn.toggled.connect(self._toggle)
        layout.addWidget(self.start_btn)

        self.hint = QLabel()
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        layout.addStretch(1)
        self._caption()

    # -- listes -----------------------------------------------------------
    def _selected_layers(self):
        """Couches (ou contenu des groupes) selectionnees dans le panneau Couches."""
        if self._tree is None:
            return []
        ids = []
        for node in self._tree.selectedNodes():
            members = node.findLayers() if QgsLayerTree.isGroup(node) else [node]
            ids.extend(n.layerId() for n in members)
        # dans l'ordre de la legende, pour garder les memes superpositions
        root = QgsProject.instance().layerTreeRoot()
        return [n.layer() for n in root.findLayers()
                if n.layerId() in ids and n.layer() is not None
                and n.layer().isValid() and n.layer().isSpatial()]

    def _selection_changed(self, *_args):
        self.comparison.selection_changed()

    def _project_layers(self):
        """
        Toutes les couches du projet, celles posees par l'extension d'abord.
        Retourne (couches, nombre posees par l'extension).
        """
        root = QgsProject.instance().layerTreeRoot()
        group = root.findGroup(GROUP)
        ours = {node.layerId() for node in group.findLayers()
                if isinstance(node.layer(), QgsRasterLayer)} if group else set()
        placed, others = [], []
        for node in root.findLayers():
            layer = node.layer()
            if layer is not None and layer.isValid() and layer.isSpatial():
                (placed if layer.id() in ours else others).append(layer)
        return placed + others, len(placed)

    def _layers_changed(self, *_args):
        self._reload_timer.start(0)

    def _fill(self, combo, layers):
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(SELECTION_LABEL, ("selection", ""))
        combo.insertSeparator(combo.count())
        if layers:
            for layer in layers:
                combo.addItem(layer.name(), ("layer", layer.id()))
            combo.insertSeparator(combo.count())
        for entry in PHOTOS:
            combo.addItem(entry[1], ("preset", entry[0]))
        combo.insertSeparator(combo.count())
        for entry in MAPS:
            combo.addItem(entry[1], ("preset", entry[0]))
        combo.blockSignals(False)

    @staticmethod
    def _select(combo, data):
        for index in range(combo.count()):
            value = combo.itemData(index)
            if value is not None and tuple(value) == tuple(data):
                combo.setCurrentIndex(index)
                return True
        return False

    def reload_layers(self):
        layers, placed = self._project_layers()
        for side, combo in enumerate((self.first, self.second)):
            wanted = self.comparison.sides[side]
            self._fill(combo, layers)
            if side == 0 and not self._chosen:
                # par defaut : la derniere photo posee, sinon la mosaique ancienne
                # (les vecteurs exportes par l'extension ne comptent pas)
                wanted = ("layer", layers[0].id()) if placed else ("preset", "photo_1950")
            if not self._select(combo, wanted):
                self._select(combo, ("preset", "photo_1950" if side == 0 else TODAY))
        self._apply()

    def _first_chosen(self, _index):
        self._chosen = True
        self._apply()

    def _apply(self):
        first, second = self.first.currentData(), self.second.currentData()
        if first and second:
            self.comparison.set_sides(tuple(first), tuple(second))

    def swap(self):
        first, second = self.first.currentData(), self.second.currentData()
        self._chosen = True
        self._select(self.first, second)
        self._select(self.second, first)
        self._apply()

    # -- mode et marche/arret ---------------------------------------------
    def _mode_changed(self, mode):
        entry = next(m for m in MODES if m[0] == mode)
        self.mode_buttons[mode].setChecked(True)
        self.first_label.setText(entry[2])
        self.second_label.setText(entry[3])
        self.radius.setVisible(mode == LENS)
        self.radius_label.setVisible(mode == LENS)
        self.comparison.set_mode(mode)
        self._caption()

    def _caption(self):
        active = self.comparison.active
        self.start_btn.setText(u"Arrêter la comparaison" if active
                               else u"Comparer sur la carte")
        entry = next(m for m in MODES if m[0] == self.comparison.mode)
        if active:
            self.hint.setText(entry[4] + u" Glissez la carte pour vous déplacer, "
                              u"molette pour zoomer, Échap pour arrêter.")
        else:
            self.hint.setText(u"Au choix : une couche du projet, la sélection du "
                              u"panneau Couches (couches ou groupes), ou les "
                              u"mosaïques et cartes anciennes de l'IGN.")

    def _toggle(self, on):
        if not on:
            self.comparison.stop()
            return
        if not QgsProject.instance().mapLayers():
            self.dock.add_basemap()
            # la carte change de projection juste apres : centrer ensuite
            QTimer.singleShot(100, self.dock.guard(self._show_france))
        self.reload_layers()
        self.dock.set_drawings_visible(False)
        self.comparison.start()
        self._caption()

    def _show_france(self):
        self.dock.zoom_ring(FRANCE)

    def _stopped(self):
        self.start_btn.blockSignals(True)
        self.start_btn.setChecked(False)
        self.start_btn.blockSignals(False)
        self.dock.set_drawings_visible(True)
        self._caption()

    def stop(self):
        self.comparison.stop()

    def cleanup(self):
        self.stop()
        self._reload_timer.stop()
        if self._tree is not None:
            try:
                self._tree.selectionModel().selectionChanged.disconnect(self._selection_changed)
            except (TypeError, RuntimeError):
                pass
        project = QgsProject.instance()
        for signal in (project.layersAdded, project.layersRemoved):
            try:
                signal.disconnect(self._layers_changed)
            except (TypeError, RuntimeError):
                pass
