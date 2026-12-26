# -*- coding: utf-8 -*-
"""Onglet « Sélection » : dossiers de documents et fabrication des fichiers."""

import os

from qgis.core import QgsSettings
from qgis.PyQt.QtCore import QSize, Qt, QUrl
from qgis.PyQt.QtGui import QDesktopServices, QIcon, QPixmap
from qgis.PyQt.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QMenu,
                                 QFileDialog, QFormLayout, QGroupBox,
                                 QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                                 QListWidget, QListWidgetItem, QMessageBox,
                                 QPushButton, QToolButton, QVBoxLayout,
                                 QWidget)

from . import processing, store, toolbox
from .focal_dialog import FocalDialog
from .search_panel import french_date, north_up

ROLE = Qt.ItemDataRole.UserRole

PRODUCTS = (
    (u"Image calée sur l'ortho actuelle (GeoTIFF)", processing.MATCHED),
    (u"Image calée et corrigée du relief (GeoTIFF)", processing.RELIEF),
    (u"Image positionnée par l'IGN, sans recalage (GeoTIFF)", processing.PLACED),
    (u"Image JPEG, sans géoréférencement", processing.JPEG),
    (u"Image PNG, sans géoréférencement", processing.PNG),
    (u"Scan d'origine (TIFF)", processing.SCAN),
)
SIZES = ((u"2 000 px", 2000), (u"4 000 px", 4000), (u"8 000 px", 8000),
         (u"Taille d'origine", 0))
RESOLUTIONS = ((u"Résolution d'origine", None), (u"0,25 m", 0.25), (u"0,5 m", 0.5),
               (u"1 m", 1.0), (u"2 m", 2.0))
OUTDIR_KEY = store.PREFIX + "outdir"


class SelectionPanel(QWidget):

    def __init__(self, dock):
        super().__init__(dock)
        self.dock = dock
        self.store = dock.store
        self._build()
        self.reload_folders()

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)

        row = QHBoxLayout()
        row.addWidget(QLabel(u"Dossier"))
        self.folder = QComboBox()
        self.folder.currentIndexChanged.connect(lambda _i: self.reload_items())
        row.addWidget(self.folder, 1)
        for text, tip, slot in ((u"Nouveau", u"Créer un dossier", self.new_folder),
                                (u"Renommer", u"Renommer le dossier", self.rename_folder),
                                (u"Supprimer", u"Supprimer le dossier", self.delete_folder)):
            button = QToolButton()
            button.setText(text)
            button.setToolTip(tip)
            button.clicked.connect(slot)
            row.addWidget(button)
        layout.addLayout(row)

        self.list = QListWidget()
        self.list.setIconSize(QSize(64, 64))
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.itemSelectionChanged.connect(self._selection_changed)
        self.list.itemDoubleClicked.connect(lambda _i: self.zoom())
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._context_menu)
        layout.addWidget(self.list, 1)

        self.hint = QLabel(u"Ce dossier est vide. Dans « Rechercher », choisissez des "
                           u"documents puis « Ajouter à la sélection ».")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)

        row = QHBoxLayout()
        self.remove_btn = QPushButton(u"Retirer")
        self.remove_btn.clicked.connect(self.remove)
        self.zoom_btn = QPushButton(u"Zoomer")
        self.zoom_btn.clicked.connect(self.zoom)
        self.focal_btn = QPushButton(u"Focale…")
        self.focal_btn.setToolTip(u"La focale du cliché choisi : ce que porte "
                                  u"le film, ce que dit Pompéi, et la valeur "
                                  u"à utiliser")
        self.focal_btn.clicked.connect(lambda _checked=False: self.edit_focal())
        self.export_btn = QPushButton(u"Exporter")
        self.export_menu = QMenu(self)
        self.export_menu.setToolTipsVisible(True)
        self.gpkg_action = self.export_menu.addAction(
            u"Emprises en GeoPackage…")
        self.gpkg_action.triggered.connect(
            lambda _checked=False: self.export_geopackage())
        self.pompei_action = self.export_menu.addAction(u"Chantier Pompéi…")
        self.pompei_action.setToolTip(
            u"Fichiers d'entrée pour la chaîne photogrammétrique de l'IGN "
            u"(github.com/IGNF/Pompei)")
        self.pompei_action.triggered.connect(
            lambda _checked=False: self.export_pompei())
        self.report_action = self.export_menu.addAction(
            u"Focales à vérifier, pour Pompéi…")
        self.report_action.setToolTip(
            u"Les focales du film qui diffèrent de la table, avec les "
            u"captures, pour un ticket à déposer")
        self.report_action.triggered.connect(
            lambda _checked=False: self.report_focals())
        self.export_btn.setMenu(self.export_menu)
        for button in (self.remove_btn, self.zoom_btn, self.focal_btn,
                       self.export_btn):
            row.addWidget(button)
        layout.addLayout(row)

        group = QGroupBox(u"Fabriquer les fichiers")
        form = QFormLayout(group)
        self.product = QComboBox()
        for label, code in PRODUCTS:
            self.product.addItem(label, code)
        self.product.currentIndexChanged.connect(lambda _i: self._product_changed())
        form.addRow(u"Produit", self.product)
        self.size = QComboBox()
        for label, value in SIZES:
            self.size.addItem(label, value)
        self.size.setCurrentIndex(1)
        self.size_label = QLabel(u"Grand côté")
        form.addRow(self.size_label, self.size)
        self.resolution = QComboBox()
        for label, value in RESOLUTIONS:
            self.resolution.addItem(label, value)
        self.resolution.setCurrentIndex(2)
        self.resolution_label = QLabel(u"Pixel au sol")
        form.addRow(self.resolution_label, self.resolution)
        self.keep_scan = QCheckBox(u"Conserver aussi le scan d'origine")
        form.addRow(u"", self.keep_scan)
        self.add_layers = QCheckBox(u"Ajouter les résultats au projet")
        self.add_layers.setChecked(True)
        form.addRow(u"", self.add_layers)

        row = QHBoxLayout()
        self.outdir = QLineEdit(self._default_outdir())
        self.outdir.editingFinished.connect(self._save_outdir)
        browse = QToolButton()
        browse.setText(u"…")
        browse.clicked.connect(self.browse)
        opener = QToolButton()
        opener.setText(u"Ouvrir")
        opener.clicked.connect(self.open_outdir)
        row.addWidget(self.outdir, 1)
        row.addWidget(browse)
        row.addWidget(opener)
        form.addRow(u"Dossier de sortie", row)

        self.run_btn = QPushButton()
        self.run_btn.clicked.connect(self.produce)
        form.addRow(self.run_btn)
        layout.addWidget(group)
        self._product_changed()

    # -------------------------------------------------------------- dossiers
    def current_folder(self):
        return self.folder.currentText() or store.DEFAULT_FOLDER

    def reload_folders(self, select=None):
        current = select or self.folder.currentText()
        self.folder.blockSignals(True)
        self.folder.clear()
        self.folder.addItems(self.store.names())
        index = self.folder.findText(current)
        self.folder.setCurrentIndex(max(0, index))
        self.folder.blockSignals(False)
        self.reload_items()

    def reload_items(self):
        self.list.clear()
        items = self.store.items(self.current_folder())
        missing = []
        for item in items:
            title = item.label() if not item.is_photo else u"%s — %s" % (item.label(), item.dataset)
            focal = self.store.focal_text(item.ident)
            text = u"%s\n%s" % (title, french_date(item.date))
            if focal:
                text += u"\n" + focal
            row = QListWidgetItem(text)
            row.setData(ROLE, item)
            row.setToolTip(item.ident + (u"\n" + focal if focal else u""))
            image = self.dock.thumbnail(item.key)
            if image is not None:
                row.setIcon(QIcon(QPixmap.fromImage(north_up(image, item))))
            else:
                missing.append(item)
            self.list.addItem(row)
        self.hint.setVisible(not items)
        if missing and self.isVisible():
            self.dock.request_thumbnails(missing[:200])
        self._selection_changed()
        self.dock.selection_counted()

    def showEvent(self, event):
        super().showEvent(event)
        self.dock.request_thumbnails(
            [i for i in self.store.items(self.current_folder())
             if self.dock.thumbnail(i.key) is None][:200])

    def thumbnail_ready(self, key, image):
        for index in range(self.list.count()):
            row = self.list.item(index)
            item = row.data(ROLE)
            if item.key == key:
                row.setIcon(QIcon(QPixmap.fromImage(north_up(image, item))))

    def new_folder(self):
        name, ok = QInputDialog.getText(self, u"Nouveau dossier", u"Nom du dossier :")
        if ok and name.strip():
            self.reload_folders(self.store.create(name))

    def rename_folder(self):
        old = self.current_folder()
        name, ok = QInputDialog.getText(self, u"Renommer", u"Nouveau nom :",
                                        QLineEdit.EchoMode.Normal, old)
        if ok:
            self.reload_folders(self.store.rename(old, name))

    def delete_folder(self):
        name = self.current_folder()
        count = len(self.store.items(name))
        if count:
            buttons = QMessageBox.StandardButton
            answer = QMessageBox.question(
                self, u"Supprimer le dossier",
                u"Supprimer « %s » et ses %d documents ? Les fichiers déjà "
                u"fabriqués ne sont pas touchés." % (name, count),
                buttons.Yes | buttons.No, buttons.No)
            if answer != buttons.Yes:
                return
        self.store.delete(name)
        self.reload_folders()
        self.dock.marks_changed()

    # -------------------------------------------------------------- documents
    def chosen_items(self):
        """Les documents selectionnes, sinon tout le dossier."""
        rows = self.list.selectedItems()
        if not rows:
            rows = [self.list.item(i) for i in range(self.list.count())]
        return [row.data(ROLE) for row in rows]

    def _selection_changed(self):
        selected = len(self.list.selectedItems())
        count = len(self.chosen_items())
        self.remove_btn.setEnabled(selected > 0)
        self.zoom_btn.setEnabled(count > 0)
        self.export_btn.setEnabled(True)
        self.gpkg_action.setEnabled(count > 0)
        self.pompei_action.setEnabled(any(i.is_photo
                                          for i in self.chosen_items()))
        self.focal_btn.setEnabled(self._focal_item() is not None)
        self.run_btn.setEnabled(count > 0 and not self.dock.busy)
        noun = u"documents" if count > 1 else u"document"
        scope = u"sélectionnés" if selected > 1 else (u"sélectionné" if selected else u"du dossier")
        self.run_btn.setText(u"Fabriquer pour %d %s %s" % (count, noun, scope) if count
                             else u"Fabriquer les fichiers")
        self.dock.highlight([row.data(ROLE) for row in self.list.selectedItems()][:60])

    # ----------------------------------------------------------------- focale
    def _focal_item(self):
        """Le cliche argentique selectionne seul, sinon None."""
        rows = self.list.selectedItems()
        if len(rows) != 1:
            return None
        item = rows[0].data(ROLE)
        return item if item.is_photo and not item.digital else None

    def _context_menu(self, position):
        row = self.list.itemAt(position)
        if row is None:
            return
        if not row.isSelected():
            self.list.clearSelection()
            row.setSelected(True)
        menu = QMenu(self)
        zoom = menu.addAction(u"Zoomer")
        focal = menu.addAction(u"Focale…")
        focal.setEnabled(self._focal_item() is not None)
        remove = menu.addAction(u"Retirer du dossier")
        chosen = menu.exec(self.list.viewport().mapToGlobal(position))
        if chosen == zoom:
            self.zoom()
        elif chosen == focal:
            self.edit_focal()
        elif chosen == remove:
            self.remove()

    def edit_focal(self):
        item = self._focal_item()
        store_ = self.dock.store
        if item is None:
            return
        dialog = FocalDialog(item, store_.readings.get(item.ident),
                             store_.forced.get(item.ident), self.show_edges, self)
        if not dialog.exec():
            return
        previous = store_.forced.get(item.ident)
        store_.set_forced(item.ident, dialog.value())
        self.reload_items()
        self._select(item.ident)
        if dialog.recompute:      # la fabrication note elle-meme la focale
            self.recompute(item)
        elif dialog.value() or previous:
            self._note(item, dialog.value())

    def _note(self, item, value):
        """Inscrit le choix dans focales.csv, sans refaire l'image."""
        folder = self.outdir.text().strip()
        if not folder:
            return

        def done(result, error, canceled):
            if error:
                self.dock.warn(error)

        self.dock.run_algorithm(
            u"Note de la focale", "noter",
            {"DOCUMENTS": toolbox.documents_layer([item]),
             "FOCALE": value or 0.0, "DOSSIER": folder}, done)

    def _select(self, ident):
        for index in range(self.list.count()):
            row = self.list.item(index)
            if row.data(ROLE).ident == ident:
                row.setSelected(True)
                self.list.scrollToItem(row)

    def recompute(self, item):
        """Refait l'image corrigee du relief de ce seul cliche."""
        folder = self._ready_outdir()
        if folder is not None:
            self.dock.produce([item], self._options(folder, processing.RELIEF),
                              self.add_layers.isChecked())

    def show_edges(self, item, finished):
        """
        Lit la focale sur les bords et ouvre leur image. finished(releve ou
        None) est appele a la fin ; retourne False si rien n'a demarre.
        """
        folder = self._ready_outdir()
        if folder is None:
            return False

        def done(result, error, canceled):
            record = None
            if error:
                self.dock.warn(error)
            if result is not None:
                record = {"focale": result["FOCALE_FILM"]
                          if result["SOURCE"] == u"film"
                          else result["FOCALE_POMPEI"] or None,
                          "source": result["SOURCE"],
                          "focale_film": result["FOCALE_FILM"] or None,
                          "focale_pompei": result["FOCALE_POMPEI"] or None,
                          "capture": result["CAPTURE"]}
                self.dock.store.set_readings({item.ident: record})
                self.reload_items()
                self._select(item.ident)
            finished(record)
            if result is not None:
                QDesktopServices.openUrl(QUrl.fromLocalFile(result["IMAGE"]))

        return self.dock.run_algorithm(u"Lecture des bords du cliché", "marges",
                                       {"DOCUMENTS": toolbox.documents_layer([item]),
                                        "DOSSIER": folder}, done)

    def set_busy(self, busy):
        self.run_btn.setEnabled(not busy and self.list.count() > 0)

    def remove(self):
        keys = {row.data(ROLE).key for row in self.list.selectedItems()}
        if keys:
            self.store.remove(self.current_folder(), keys)
            self.reload_items()
            self.dock.marks_changed()

    def zoom(self):
        self.dock.zoom_to(self.chosen_items())

    # --------------------------------------------------------------- produits
    def _product_changed(self):
        code = self.product.currentData()
        image = code in (processing.JPEG, processing.PNG)
        geo = code in (processing.MATCHED, processing.RELIEF, processing.PLACED)
        for widget in (self.size, self.size_label):
            widget.setVisible(image)
        for widget in (self.resolution, self.resolution_label, self.keep_scan, self.add_layers):
            widget.setVisible(geo)

    def _default_outdir(self):
        saved = QgsSettings().value(OUTDIR_KEY, "")
        return os.path.normpath(
            saved or os.path.join(os.path.expanduser("~"), "Documents", "RemonterLeTemps"))

    def _save_outdir(self):
        QgsSettings().setValue(OUTDIR_KEY, self.outdir.text().strip())

    def browse(self):
        folder = QFileDialog.getExistingDirectory(self, u"Dossier de sortie", self.outdir.text())
        if folder:
            self.outdir.setText(os.path.normpath(folder))
            self._save_outdir()

    def open_outdir(self):
        folder = self.outdir.text().strip()
        if os.path.isdir(folder):
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))
        else:
            self.dock.status(u"Ce dossier n'existe pas encore : il sera créé au "
                             u"premier fichier.")

    def _ready_outdir(self):
        folder = self.outdir.text().strip() or self._default_outdir()
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as exc:
            self.dock.warn(u"Dossier de sortie inutilisable : %s" % exc)
            return None
        return folder

    def produce(self):
        items = self.chosen_items()
        folder = self._ready_outdir()
        if not items or folder is None:
            return
        self.dock.produce(items,
                          self._options(folder, self.product.currentData()),
                          self.add_layers.isChecked())

    def _options(self, folder, product):
        return processing.Options(
            folder, product=product, max_size=self.size.currentData(),
            res=self.resolution.currentData(),
            keep_scan=self.keep_scan.isChecked())

    def export_geopackage(self):
        folder = self._ready_outdir()
        if folder is None:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, u"Exporter les emprises", os.path.join(folder, "selection.gpkg"),
            u"GeoPackage (*.gpkg)")
        if not path:
            return
        def done(result, error, canceled):
            if error:
                self.dock.warn(error)
            if result is None:
                return
            written = os.path.normpath(result["FICHIER"])
            self.dock.add_vector(written, u"Sélection IGN")
            self.dock.status(u"Emprises exportées : %s" % written)

        self.dock.run_algorithm(
            u"Export des emprises", "emprises",
            {"DOCUMENTS": toolbox.documents_layer(self.chosen_items()),
             "FICHIER": path}, done)

    def report_focals(self):
        folder = self._ready_outdir()
        if folder is None:
            return
        if not os.path.isfile(os.path.join(folder, "focales.csv")):
            self.dock.warn(u"Aucun relevé dans ce dossier : traitez d'abord "
                           u"des clichés avec calage.")
            return
        target = os.path.join(folder, "signalement")

        def done(result, error, canceled):
            if error:
                self.dock.warn(error)
            if result is None:
                return
            if not result["NOMBRE"]:
                self.dock.status(u"Aucune focale à signaler dans ce dossier.")
                return
            self.dock.status(u"%d cliché(s) à signaler : %s"
                             % (result["NOMBRE"], target))
            QDesktopServices.openUrl(QUrl.fromLocalFile(target))

        self.dock.run_algorithm(u"Signalement des focales", "signaler",
                                {"RESULTATS": folder, "SEUIL": 1.0,
                                 "DOSSIER": target}, done)

    def export_pompei(self):
        folder = self._ready_outdir()
        if folder is None:
            return
        target = os.path.join(folder, "pompei")
        def done(result, error, canceled):
            if error:
                self.dock.warn(error)
            if result is None:
                return
            self.dock.status(u"Pompéi : %d mission(s) exportée(s) dans %s"
                             % (result["MISSIONS"], target))
            QDesktopServices.openUrl(QUrl.fromLocalFile(target))

        self.dock.run_algorithm(
            u"Préparation du chantier Pompéi", "pompei",
            {"DOCUMENTS": toolbox.documents_layer(self.chosen_items()),
             "DOSSIER": target}, done)
