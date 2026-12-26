# -*- coding: utf-8 -*-
"""Onglet « Rechercher » : lieu, rayon, periode, resultats et apercu."""

import datetime

from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsPointXY, QgsProject
from qgis.gui import QgsMapToolEmitPoint
from qgis.PyQt.QtCore import QSize, QStringListModel, Qt, QTimer, QUrl
from qgis.PyQt.QtGui import QBrush, QColor, QDesktopServices, QIcon, QImage, QPixmap, QTransform
from qgis.PyQt.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox,
                                 QCompleter, QDoubleSpinBox, QHBoxLayout,
                                 QLabel, QLineEdit, QMenu, QPushButton,
                                 QSizePolicy, QSpinBox, QSplitter,
                                 QTreeWidget, QTreeWidgetItem, QVBoxLayout,
                                 QWidget)

from . import bridge, catalog, ign_api, toolbox
from .catalog import CARD, PHOTO
from .tasks import WorkTask

FIRST_YEAR = 1900
ROLE = Qt.ItemDataRole.UserRole
WGS84 = "EPSG:4326"


def french_date(text):
    if len(text) >= 10 and text[4] == "-":
        return u"%s/%s/%s" % (text[8:10], text[5:7], text[:4])
    return text


def north_up(image, item):
    north = item.north_angle() if item.is_photo else None
    if not north:
        return image
    return image.transformed(QTransform().rotate(-north),
                             Qt.TransformationMode.SmoothTransformation)


class PreviewLabel(QLabel):
    """Image qui s'ajuste a la place disponible."""

    def __init__(self, text=u""):
        super().__init__(text)
        self._image = None
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(True)
        self.setMinimumHeight(120)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)

    def set_image(self, image):
        self._image = image
        self._fit()

    def set_message(self, text):
        self._image = None
        self.setText(text)

    def _fit(self):
        if self._image is None:
            return
        ratio = self.devicePixelRatioF()        # net sur les ecrans a forte densite
        pixmap = QPixmap.fromImage(self._image).scaled(
            self.size() * ratio, Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation)
        pixmap.setDevicePixelRatio(ratio)
        self.setPixmap(pixmap)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()


class SearchPanel(QWidget):

    def __init__(self, dock):
        super().__init__(dock)
        self.dock = dock
        self.iface = dock.iface
        self.centre = None                 # (lon, lat)
        self.collections = []
        self.current = None                # document affiche dans l'apercu
        self._nodes = {}                   # cle -> [noeuds de l'arbre]
        self._places = {}
        self._geocode_task = None
        self._map_tool = None
        self._previous_tool = None
        self._build()

    # ------------------------------------------------------------------ UI
    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)

        self.place = QLineEdit()
        self.place.setPlaceholderText(u"Lieu ou adresse (ex. château de Versailles)")
        self.place.setClearButtonEnabled(True)
        self._model = QStringListModel(self)
        completer = QCompleter(self._model, self)
        completer.setCompletionMode(QCompleter.CompletionMode.UnfilteredPopupCompletion)
        completer.activated[str].connect(self._place_chosen)
        self.place.setCompleter(completer)
        self.completer = completer
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(350)
        self._timer.timeout.connect(self._geocode)
        self.place.textEdited.connect(lambda _t: self._timer.start())
        self.place.returnPressed.connect(self._place_entered)
        layout.addWidget(self.place)

        row = QHBoxLayout()
        self.pick_btn = QPushButton(u"Pointer sur la carte")
        self.pick_btn.setCheckable(True)
        self.pick_btn.toggled.connect(self._toggle_pick)
        self.view_btn = QPushButton(u"Centre de la vue")
        self.view_btn.clicked.connect(self.use_view_centre)
        self.radius = QDoubleSpinBox()
        self.radius.setRange(0.05, 10.0)
        self.radius.setDecimals(2)
        self.radius.setSingleStep(0.25)
        self.radius.setValue(0.5)
        self.radius.setSuffix(u" km")
        self.radius.setToolTip(u"Rayon de recherche autour du centre")
        self.radius.valueChanged.connect(lambda _v: self._draw_circle())
        row.addWidget(self.pick_btn)
        row.addWidget(self.view_btn)
        row.addWidget(QLabel(u"Rayon"))
        row.addWidget(self.radius)
        layout.addLayout(row)

        row = QHBoxLayout()
        self.kind = QComboBox()
        self.kind.addItem(u"Photos aériennes", PHOTO)
        self.kind.addItem(u"Cartes anciennes", CARD)
        row.addWidget(self.kind, 1)
        this_year = datetime.date.today().year
        self.year_from, self.year_to = QSpinBox(), QSpinBox()
        for spin, value in ((self.year_from, FIRST_YEAR), (self.year_to, this_year)):
            spin.setRange(FIRST_YEAR, this_year)
            spin.setValue(value)
        self.year_from.setSpecialValueText(u"début")
        row.addWidget(QLabel(u"de"))
        row.addWidget(self.year_from)
        row.addWidget(QLabel(u"à"))
        row.addWidget(self.year_to)
        layout.addLayout(row)

        self.search_btn = QPushButton(u"Rechercher")
        self.search_btn.setDefault(True)
        self.search_btn.clicked.connect(self.search)
        layout.addWidget(self.search_btn)

        row = QHBoxLayout()
        self.centre_label = QLabel(u"Choisissez un lieu : adresse, clic sur la carte "
                                   u"ou centre de la vue.")
        self.centre_label.setWordWrap(True)
        row.addWidget(self.centre_label, 1)
        self.basemap_btn = QPushButton(u"Fond de carte")
        self.basemap_btn.setToolTip(u"Ajouter l'ortho actuelle de l'IGN au projet, "
                                    u"pour se repérer et comparer")
        self.basemap_btn.clicked.connect(self.dock.add_basemap)
        row.addWidget(self.basemap_btn)
        layout.addLayout(row)

        row = QHBoxLayout()
        self.colour_filter = QComboBox()
        for label, codes in ((u"Toutes les couleurs", None), (u"Noir et blanc", ("P",)),
                             (u"Couleur", ("C",)), (u"Infrarouge", ("IRC", "IR"))):
            self.colour_filter.addItem(label, codes)
        self.support_filter = QComboBox()
        for label, code in ((u"Tous les supports", None), (u"Argentique", "Ag"),
                            (u"Numérique", "Nu")):
            self.support_filter.addItem(label, code)
        self.no_oblique = QCheckBox(u"Sans obliques")
        self.no_oblique.setToolTip(u"Masquer les prises de vue obliques : elles ne "
                                   u"peuvent pas être calées sur la carte")
        self.colour_filter.currentIndexChanged.connect(lambda _i: self._fill_tree())
        self.support_filter.currentIndexChanged.connect(lambda _i: self._fill_tree())
        self.no_oblique.toggled.connect(lambda _c: self._fill_tree())
        row.addWidget(self.colour_filter, 1)
        row.addWidget(self.support_filter, 1)
        row.addWidget(self.no_oblique)
        self.filters = QWidget()
        self.filters.setLayout(row)
        row.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.filters)

        splitter = QSplitter(Qt.Orientation.Vertical)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels([u"Document", u"Détails"])
        self.tree.setColumnWidth(0, 210)
        self.tree.setIconSize(QSize(56, 56))
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        self.tree.itemSelectionChanged.connect(self._selection_changed)
        self.tree.itemExpanded.connect(self._expanded)
        self.tree.itemDoubleClicked.connect(self._double_click)
        splitter.addWidget(self.tree)

        bottom = QWidget()
        box = QVBoxLayout(bottom)
        box.setContentsMargins(0, 0, 0, 0)
        self.preview = PreviewLabel(u"Sélectionnez un document pour le voir ici.")
        box.addWidget(self.preview, 1)
        self.meta = QLabel()
        self.meta.setWordWrap(True)
        self.meta.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.addWidget(self.meta)
        row = QHBoxLayout()
        self.add_btn = QPushButton(u"Ajouter à la sélection")
        self.add_btn.clicked.connect(self.add_to_selection)
        self.map_btn = QPushButton(u"Voir sur la carte")
        self.map_btn.clicked.connect(self.show_on_map)
        self.adjust = QCheckBox(u"recaler")
        self.adjust.setChecked(True)
        self.adjust.setToolTip(u"Ajuster la photo sur l'ortho actuelle avant de "
                               u"l'afficher (quelques secondes de plus)")
        row.addWidget(self.add_btn)
        row.addWidget(self.map_btn)
        row.addWidget(self.adjust)
        box.addLayout(row)
        row = QHBoxLayout()
        self.near_btn = QPushButton(u"Photos voisines")
        self.near_btn.setToolTip(u"Clichés de la même mission qui recouvrent "
                                 u"celui-ci (couples stéréoscopiques)")
        self.near_btn.clicked.connect(self.show_neighbours)
        self.zoom_btn = QPushButton(u"Zoomer")
        self.zoom_btn.clicked.connect(lambda: self.dock.zoom_to(self.selected_items()))
        self.web_btn = QPushButton(u"Voir sur le site IGN")
        self.web_btn.clicked.connect(self.open_site)
        row.addWidget(self.near_btn)
        row.addWidget(self.zoom_btn)
        row.addWidget(self.web_btn)
        box.addLayout(row)
        splitter.addWidget(bottom)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([300, 320])
        splitter.setChildrenCollapsible(False)
        layout.addWidget(splitter, 1)
        self._update_buttons()

    # ------------------------------------------------------------ le centre
    def set_centre(self, lon, lat, label=None, zoom=False):
        self.centre = (lon, lat)
        if label is None:       # le lieu saisi n'est plus le centre de la recherche
            self.place.clear()
        where = u"%.5f° %s, %.5f° %s" % (abs(lat), u"N" if lat >= 0 else u"S",
                                         abs(lon), u"E" if lon >= 0 else u"O")
        self.centre_label.setText(u"Centre : %s" % (label or where))
        self._draw_circle()
        if zoom:
            self.dock.zoom_ring(self._ring())

    def _ring(self):
        lon, lat = self.centre
        return ign_api.circle_ring(lon, lat, self.radius.value() * 1000.0)

    def _draw_circle(self):
        if self.centre is not None:
            self.dock.draw_search_area(self._ring())

    def _to_wgs84(self, point):
        canvas = self.iface.mapCanvas()
        transform = QgsCoordinateTransform(canvas.mapSettings().destinationCrs(),
                                           QgsCoordinateReferenceSystem(WGS84),
                                           QgsProject.instance())
        out = transform.transform(QgsPointXY(point))
        return out.x(), out.y()

    def use_view_centre(self):
        lon, lat = self._to_wgs84(self.iface.mapCanvas().center())
        self.set_centre(lon, lat)

    def _toggle_pick(self, on):
        canvas = self.iface.mapCanvas()
        if on:
            if self._map_tool is None:
                self._map_tool = QgsMapToolEmitPoint(canvas)
                self._map_tool.canvasClicked.connect(self._picked)
                self._map_tool.deactivated.connect(self._pick_off)
            self._previous_tool = canvas.mapTool()
            canvas.setMapTool(self._map_tool)
        elif self._map_tool is not None and canvas.mapTool() == self._map_tool:
            if self._previous_tool is not None:
                canvas.setMapTool(self._previous_tool)
            else:
                canvas.unsetMapTool(self._map_tool)

    def _pick_off(self):
        self.pick_btn.setChecked(False)

    def _picked(self, point, _button):
        lon, lat = self._to_wgs84(point)
        self.set_centre(lon, lat)
        self.pick_btn.setChecked(False)
        self.search()

    # -------------------------------------------------------------- geocodage
    def _geocode(self):
        text = self.place.text().strip()
        if len(text) < 3 or text in self._places:
            return
        self._geocode_task = WorkTask(u"Recherche de lieu",
                                      lambda _rep: ign_api.geocode(text),
                                      self.dock.guard(self._geocoded))
        self.dock.start_quiet(self._geocode_task)

    def _geocoded(self, results, error, canceled):
        if canceled or error or results is None:
            if error:
                self.dock.log(u"Géocodage : %s" % error)
            return
        self._places.update({label: (lon, lat) for label, lon, lat in results})
        self._model.setStringList([r[0] for r in results])
        if self.place.hasFocus() and results:
            self.completer.complete()

    def _place_chosen(self, label):
        if label in self._places:
            lon, lat = self._places[label]
            self.set_centre(lon, lat, label, zoom=True)

    def _place_entered(self):
        text = self.place.text().strip()
        if text in self._places:
            self._place_chosen(text)
            self.search()
            return

        def done(result, error, canceled):
            if error:
                self.dock.warn(u"Géocodage : %s" % error)
            elif not canceled and result is not None:
                label = result["NOM"]
                lon, lat = (float(v) for v in result["LIEU"].split()[0].split(","))
                self._places[label] = (lon, lat)
                self.place.setText(label)
                self.set_centre(lon, lat, label, zoom=True)
                self.search()

        self.dock.run_algorithm(u"Recherche du lieu", "localiser",
                                {"TEXTE": text}, done)

    # -------------------------------------------------------------- recherche
    def search(self):
        if self.centre is None:
            self.use_view_centre()
        ring = self._ring()
        kind = self.kind.currentData()
        year_min = self.year_from.value() if self.year_from.value() > FIRST_YEAR else None
        year_max = self.year_to.value()
        if year_max >= datetime.date.today().year:
            year_max = None
        if year_min and year_max and year_min > year_max:
            self.dock.warn(u"La période est vide : la première année dépasse la dernière.")
            return
        lon, lat = self.centre
        radius = int(round(self.radius.value() * 1000.0))

        def done(result, error, canceled):
            if error:
                self.dock.warn(error)
            if result is None:
                return
            result = catalog.collections_from(result.items("DOCUMENTS"))
            self.collections = result
            self.filters.setVisible(kind == PHOTO)
            self._fill_tree()
            count = sum(len(c.items) for c in result)
            if not count:
                self.dock.warn(u"Aucun document ici pour cette période. Élargissez "
                               u"le rayon ou les années.")
            else:
                noun = u"feuilles" if kind == CARD else u"clichés"
                groups = u"séries" if kind == CARD else u"missions"
                self.dock.status(u"%d %s dans %d %s." % (count, noun, len(result), groups))

        self.dock.zoom_ring_if_far(ring)
        self.dock.run_algorithm(
            u"Recherche dans le catalogue IGN", "rechercher",
            {"LIEU": "%.8f,%.8f [EPSG:4326]" % (lon, lat), "RAYON": radius,
             "ANNEE_DEBUT": year_min or 0, "ANNEE_FIN": year_max or 0,
             "TYPE": 1 if kind == CARD else 0, "DOCUMENTS": bridge.TEMPORARY}, done)

    def _visible_collections(self):
        if self.kind.currentData() == CARD:
            return self.collections
        codes = self.colour_filter.currentData()
        support = self.support_filter.currentData()
        out = []
        for col in self.collections:
            if col.kind == PHOTO:
                if codes and col.colour not in codes:
                    continue
                if support and col.support != support:
                    continue
                if self.no_oblique.isChecked() and col.oblique:
                    continue
            out.append(col)
        return out

    def _fill_tree(self):
        self.tree.clear()
        self._nodes = {}
        self.dock.show_centres([])
        self.dock.highlight([])
        self._show(None)
        for col in self._visible_collections():
            self._collection_node(col)

    def _collection_node(self, col, title=None):
        unit = u"cliché" if col.kind == PHOTO else u"feuille"
        count = u"%d %s%s" % (len(col.items), unit, u"s" if len(col.items) > 1 else u"")
        name = title or u"%s — %s" % (col.years(), col.name)
        details = u" · ".join(p for p in (col.details(), count) if p)
        node = QTreeWidgetItem([name, details])
        node.setToolTip(0, name)
        node.setToolTip(1, details)
        node.setData(0, ROLE, col)
        for item in col.items:
            text = french_date(item.date)
            child = QTreeWidgetItem([item.label(), text])
            child.setData(0, ROLE, item)
            child.setToolTip(0, item.ident)
            self._decorate(child, item)
            node.addChild(child)
            self._nodes.setdefault(item.key, []).append(child)
        self.tree.addTopLevelItem(node)
        return node

    def _decorate(self, node, item):
        selected = item.key in self.dock.store.selected_keys()
        label = item.label()
        if selected:
            label = u"★ " + label
        node.setText(0, label)
        viewed = self.dock.store.is_viewed(item)
        brush = QBrush(QColor(128, 128, 128)) if viewed else QBrush()
        node.setForeground(0, brush)
        node.setForeground(1, brush)
        image = self.dock.thumbnail(item.key)
        if image is not None:
            node.setIcon(0, QIcon(QPixmap.fromImage(north_up(image, item))))

    def refresh_marks(self):
        for nodes in self._nodes.values():
            for node in nodes:
                self._decorate(node, node.data(0, ROLE))

    def _expanded(self, node):
        col = node.data(0, ROLE)
        self.dock.show_centres(col.items)
        self.dock.request_thumbnails(col.items[:200])

    def thumbnail_ready(self, key, image):
        for node in self._nodes.get(key, []):
            item = node.data(0, ROLE)
            node.setIcon(0, QIcon(QPixmap.fromImage(north_up(image, item))))
        if self.current is not None and self.current.key == key:
            self.preview.set_image(north_up(image, self.current))

    def thumbnail_failed(self, key):
        if self.current is not None and self.current.key == key:
            self.preview.set_message(u"Vignette indisponible pour le moment.")

    # ------------------------------------------------------------- selection
    def selected_items(self):
        """Documents designes : un noeud de mission vaut tous ses cliches."""
        out, seen = [], set()
        for node in self.tree.selectedItems():
            data = node.data(0, ROLE)
            for item in (data.items if hasattr(data, "items") else [data]):
                if item.key not in seen:
                    seen.add(item.key)
                    out.append(item)
        return out

    def _selection_changed(self):
        items = self.selected_items()
        node = self.tree.currentItem()
        data = node.data(0, ROLE) if node is not None and node.isSelected() else None
        item = None
        if data is not None and not hasattr(data, "items"):
            item = data
        self.dock.highlight(items if len(items) <= 60 else items[:60])
        self._show(item)
        self._update_buttons()

    def _show(self, item):
        self.current = item
        if item is None:
            self.preview.set_message(u"Sélectionnez un document pour le voir ici.")
            self.meta.clear()
            self._update_buttons()
            return
        parts = [u"<b>%s</b> · %s" % (item.label(), french_date(item.date)),
                 u"Mission %s" % (item.series or item.dataset) if item.is_photo
                 else item.series or item.dataset]
        col = self._collection_of(item)
        if col is not None and col.details():
            parts.append(col.details())
        if item.oblique:
            parts.append(u"<i>Prise de vue oblique : le calage n'est pas possible.</i>")
        self.meta.setText(u"<br>".join(parts))
        image = self.dock.thumbnail(item.key)
        if image is None:
            self.preview.set_message(u"Chargement de la vignette…")
            self.dock.request_thumbnails([item], first=True)
        else:
            self.preview.set_image(north_up(image, item))
        self.dock.store.mark_viewed(item)
        for node in self._nodes.get(item.key, []):
            self._decorate(node, item)

    def _collection_of(self, item):
        for nodes in (self._nodes.get(item.key) or [],):
            for node in nodes:
                parent = node.parent()
                if parent is not None:
                    return parent.data(0, ROLE)
        return None

    def _update_buttons(self):
        items = self.selected_items()
        busy = self.dock.busy
        one = self.current is not None
        photo = one and self.current.is_photo
        self.search_btn.setEnabled(not busy)
        self.add_btn.setEnabled(bool(items))
        self.add_btn.setText(u"Ajouter à la sélection (%d)" % len(items)
                             if len(items) > 1 else u"Ajouter à la sélection")
        self.map_btn.setEnabled(photo and not busy and not self.current.oblique)
        self.adjust.setEnabled(photo and not self.current.oblique)
        self.near_btn.setEnabled(photo and not busy)
        self.zoom_btn.setEnabled(bool(items))
        self.web_btn.setEnabled(one)

    def set_busy(self, _busy):
        self._update_buttons()

    # --------------------------------------------------------------- actions
    def add_to_selection(self):
        self.dock.add_to_selection(self.selected_items())

    def show_on_map(self):
        if self.current is not None and self.current.is_photo:
            self.dock.show_on_map(self.current, self.adjust.isChecked())

    def show_neighbours(self):
        item = self.current
        if item is None or not item.is_photo:
            return

        def done(result, error, canceled):
            if error:
                self.dock.warn(error)
            if result is None:
                return
            result = catalog.collections_from(result.items("DOCUMENTS"))
            if not result:
                self.dock.status(u"Aucun cliché voisin dans cette mission.")
                return
            col = result[0]
            node = self._collection_node(col, u"Voisins du %s" % item.label().lower())
            index = self.tree.indexOfTopLevelItem(node)
            self.tree.takeTopLevelItem(index)
            self.tree.insertTopLevelItem(0, node)
            node.setExpanded(True)
            self.tree.scrollToItem(node)
            self.dock.status(u"%d clichés recouvrent le %s." % (len(col.items), item.label().lower()))

        self.dock.run_algorithm(
            u"Recherche des photos voisines", "voisins",
            {"DOCUMENT": toolbox.documents_layer([item]),
             "DOCUMENTS": bridge.TEMPORARY}, done)

    def open_site(self):
        item = self.current
        if item is None or item.lonlat() is None:
            return
        lon, lat = item.lonlat()
        url = ign_api.rlt_permalink(lon, lat, item.year, item.dataset if item.is_photo else None)
        QDesktopServices.openUrl(QUrl(url))

    def _double_click(self, node, _column):
        data = node.data(0, ROLE)
        if not hasattr(data, "items") and data.is_photo and not data.oblique and not self.dock.busy:
            self.dock.show_on_map(data, self.adjust.isChecked())

    def _menu(self, position):
        if not self.selected_items():
            return
        menu = QMenu(self)
        menu.addAction(u"Ajouter à la sélection", self.add_to_selection)
        menu.addAction(u"Zoomer sur l'emprise",
                       lambda: self.dock.zoom_to(self.selected_items()))
        if self.current is not None:
            if self.current.is_photo and not self.current.oblique and not self.dock.busy:
                menu.addAction(u"Voir sur la carte", self.show_on_map)
                menu.addAction(u"Photos voisines", self.show_neighbours)
            menu.addAction(u"Voir sur le site IGN", self.open_site)
        menu.exec(self.tree.viewport().mapToGlobal(position))

    def cleanup(self):
        if self._map_tool is not None:
            canvas = self.iface.mapCanvas()
            try:
                self._map_tool.deactivated.disconnect(self._pick_off)
            except (TypeError, RuntimeError):
                pass
            canvas.unsetMapTool(self._map_tool)
            self._map_tool = None
