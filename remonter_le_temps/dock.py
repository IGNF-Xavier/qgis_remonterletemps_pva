# -*- coding: utf-8 -*-
"""
Panneau du plugin : les onglets, les taches de fond, l'avancement et ce
qui est dessine sur la carte.
"""

import os

from qgis.core import (Qgis, QgsApplication, QgsContrastEnhancement,
                       QgsCoordinateReferenceSystem, QgsCoordinateTransform,
                       QgsFillSymbol, QgsGeometry, QgsPointXY, QgsProject,
                       QgsRasterLayer, QgsRectangle, QgsVectorLayer)
from qgis.gui import QgsRubberBand
from qgis.PyQt import sip
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (QDockWidget, QHBoxLayout, QLabel,
                                 QPlainTextEdit, QProgressBar, QTabWidget,
                                 QToolButton, QVBoxLayout, QWidget)

from . import bridge, processing, toolbox
from .compare_panel import ComparePanel
from .compat import (CRITICAL, ICON_CIRCLE, LINE_GEOMETRY, POINT_GEOMETRY,
                     POLYGON_GEOMETRY, SUCCESS, WARNING)
from .search_panel import SearchPanel
from .selection_panel import SelectionPanel
from .store import Store, french_number
from .tasks import ThumbTask, WorkTask

GROUP = u"Remonter le Temps"
BASEMAP = ("crs=EPSG:3857&format=image/jpeg&layers=ORTHOIMAGERY.ORTHOPHOTOS"
           "&styles=normal&tileMatrixSet=PM&url=https://data.geopf.fr/wmts?"
           "SERVICE%3DWMTS%26REQUEST%3DGetCapabilities")
MERCATOR = "EPSG:3857"
TITLE = u"Remonter le Temps"


class RltDock(QDockWidget):

    def __init__(self, iface, parent=None, store=None):
        super().__init__(u"Remonter le Temps — IGN", parent)
        self.setObjectName("RemonterLeTempsDock")
        self.iface = iface
        self.store = store or Store()
        self.busy = False
        self._task = None
        self._quiet = set()
        self._thumbs = {}
        self._thumb_queue = []
        self._thumb_task = None
        self._shapes = {"area": None, "centres": [], "footprints": []}
        self.cache_dir = os.path.join(QgsApplication.qgisSettingsDirPath(),
                                      "cache", "remonter_le_temps")
        self._build_bands()
        self._build()
        iface.mapCanvas().destinationCrsChanged.connect(self._redraw)

    # ------------------------------------------------------------------ UI
    def _build(self):
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(2, 2, 2, 2)

        self.tabs = QTabWidget()
        self.search = SearchPanel(self)
        self.selection = SelectionPanel(self)
        self.tabs.addTab(self.search, u"Rechercher")
        self.tabs.addTab(self.selection, u"Sélection")
        self.compare = ComparePanel(self)
        self.tabs.addTab(self.compare, u"Comparer")
        self.tabs.currentChanged.connect(self._tab_changed)
        layout.addWidget(self.tabs, 1)

        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        row = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.cancel_btn = QToolButton()
        self.cancel_btn.setText(u"Annuler")
        self.cancel_btn.clicked.connect(self.cancel)
        self.log_btn = QToolButton()
        self.log_btn.setText(u"Journal")
        self.log_btn.setCheckable(True)
        row.addWidget(self.progress, 1)
        row.addWidget(self.cancel_btn)
        row.addStretch(0)
        row.addWidget(self.log_btn)
        layout.addLayout(row)

        self.journal = QPlainTextEdit()
        self.journal.setReadOnly(True)
        self.journal.setMaximumBlockCount(2000)
        self.journal.setMaximumHeight(160)
        self.journal.hide()
        self.log_btn.toggled.connect(self.journal.setVisible)
        layout.addWidget(self.journal)

        self.setWidget(body)
        self.progress.hide()
        self.cancel_btn.hide()
        self.selection_counted()

    def _tab_changed(self, _index):
        if self.tabs.currentWidget() is self.selection:
            self.selection.reload_folders()
        elif self.tabs.currentWidget() is self.compare:
            self.compare.reload_layers()
        elif self.tabs.currentWidget() is self.search:
            self.highlight(self.search.selected_items()[:60])

    def selection_counted(self):
        if not hasattr(self, "tabs") or not hasattr(self, "selection"):
            return
        count = len(self.store.items(self.selection.current_folder()))
        self.tabs.setTabText(1, u"Sélection (%d)" % count if count else u"Sélection")

    # --------------------------------------------------------------- messages
    def log(self, message):
        self.journal.appendPlainText(message)

    def status(self, message):
        self.status_label.setText(message)
        self.log(message)

    def warn(self, message):
        self.status(message)
        self.iface.messageBar().pushMessage(TITLE, message, level=WARNING, duration=10)

    # ------------------------------------------------------------------ taches
    def guard(self, function):
        """Ignore les retours de taches arrivant apres la fermeture du panneau."""
        def wrapper(*args):
            if not sip.isdeleted(self):
                function(*args)
        return wrapper

    def start_quiet(self, task):
        """Tache courte, sans barre d'avancement."""
        self._quiet.add(task)
        task.taskCompleted.connect(lambda: self._quiet.discard(task))
        task.taskTerminated.connect(lambda: self._quiet.discard(task))
        QgsApplication.taskManager().addTask(task)

    def run(self, title, work, done):
        """Une seule operation visible a la fois."""
        if self.busy:
            self.status(u"Une opération est déjà en cours.")
            return False

        def finished(result, error, canceled):
            self._set_busy(False)
            self._task = None
            self.status_label.setText(u"")
            if canceled:
                self.status(u"Opération annulée.")
            elif error:
                self.log(task.details)
            done(result, error, canceled)

        task = WorkTask(title, work, self.guard(finished))
        task.message.connect(self.guard(self._task_message))
        task.progressChanged.connect(self.guard(self._task_progress))
        self._task = task
        self._set_busy(True)
        self.status(title + u"…")
        QgsApplication.taskManager().addTask(task)
        return True

    def run_algorithm(self, title, algorithm, parameters, done):
        """Meme chose que run, pour un traitement de la boite a outils."""
        if self.busy:
            self.status(u"Une opération est déjà en cours.")
            return False

        def finished(result, error, canceled):
            self._set_busy(False)
            self._task = None
            self.status_label.setText(u"")
            if canceled:
                self.status(u"Opération annulée.")
            done(result, error, canceled)

        try:
            task, feedback = bridge.task(algorithm, parameters, self.guard(finished))
        except Exception as exc:  # noqa: BLE001
            done(None, str(exc), False)
            return False
        task.setDescription(title)
        feedback.message.connect(self.guard(self._task_message))
        task.progressChanged.connect(self.guard(self._task_progress))
        self._task = task
        self._set_busy(True)
        self.status(title + u"…")
        QgsApplication.taskManager().addTask(task)
        return True

    def _task_message(self, message):
        self.log(message)
        self.status_label.setText(message.strip())

    def _task_progress(self, value):
        self.progress.setValue(int(value))

    def _set_busy(self, busy):
        self.busy = busy
        self.progress.setValue(0)
        self.progress.setVisible(busy)
        self.cancel_btn.setVisible(busy)
        self.search.set_busy(busy)
        self.selection.set_busy(busy)

    def cancel(self):
        if self._task is not None:
            self.status(u"Annulation en cours…")
            self._task.cancel()

    # ---------------------------------------------------------------- vignettes
    def thumbnail(self, key):
        return self._thumbs.get(key)

    def request_thumbnails(self, items, first=False):
        wanted = [i for i in items if i.key not in self._thumbs]
        keys = {i.key for i in wanted}
        others = [i for i in self._thumb_queue if i.key not in keys]
        # les dernieres demandes passent devant
        self._thumb_queue = wanted + others
        self._next_thumbnails(1 if first else 8)

    def _next_thumbnails(self, size=8):
        if self._thumb_task is not None or not self._thumb_queue:
            return
        batch, self._thumb_queue = self._thumb_queue[:size], self._thumb_queue[size:]
        task = ThumbTask(batch, os.path.join(self.cache_dir, "thumbs"))
        task.ready.connect(self.guard(self._thumbnail_ready))
        task.failed.connect(self.guard(self.search.thumbnail_failed))
        task.taskCompleted.connect(self.guard(self._thumbnails_done))
        task.taskTerminated.connect(self.guard(self._thumbnails_done))
        self._thumb_task = task
        QgsApplication.taskManager().addTask(task)

    def _thumbnails_done(self):
        self._thumb_task = None
        self._next_thumbnails()

    def _thumbnail_ready(self, key, image):
        self._thumbs[key] = image
        self.search.thumbnail_ready(key, image)
        self.selection.thumbnail_ready(key, image)

    # ----------------------------------------------------------------- selection
    def add_to_selection(self, items):
        if not items:
            return
        folder = self.selection.current_folder()
        added = self.store.add(folder, items)
        self.selection.reload_folders(folder)
        self.marks_changed()
        if added:
            self.status(u"%d document(s) ajouté(s) au dossier « %s »." % (added, folder))
        else:
            self.status(u"Déjà dans le dossier « %s »." % folder)

    def marks_changed(self):
        self.search.refresh_marks()
        self.selection_counted()

    # -------------------------------------------------------------------- couches
    def _group(self):
        root = QgsProject.instance().layerTreeRoot()
        return root.findGroup(GROUP) or root.insertGroup(0, GROUP)

    def add_raster(self, path, name):
        layer = QgsRasterLayer(path, name)
        if not layer.isValid():
            self.warn(u"Image illisible : %s" % path)
            return None
        if layer.bandCount() < 3:
            # un scan noir et blanc s'affiche tel quel, sans etirement du contraste
            layer.setContrastEnhancement(
                QgsContrastEnhancement.ContrastEnhancementAlgorithm.NoEnhancement)
        project = QgsProject.instance()
        group = self._group()
        # une nouvelle version du meme document remplace la precedente
        for node in group.findLayers():
            if node.name() == name:
                project.removeMapLayer(node.layerId())
        project.addMapLayer(layer, False)
        group.insertLayer(0, layer).setExpanded(False)
        return layer

    def has_basemap(self):
        return any("ORTHOIMAGERY.ORTHOPHOTOS" in layer.source()
                   for layer in QgsProject.instance().mapLayers().values())

    def add_basemap(self):
        """Ortho actuelle de l'IGN, sous les autres couches."""
        if self.has_basemap():
            self.status(u"L'ortho actuelle est déjà dans le projet.")
            return
        layer = QgsRasterLayer(BASEMAP, u"Ortho actuelle IGN", "wms")
        if not layer.isValid():
            self.warn(u"Fond de carte IGN injoignable.")
            return
        QgsProject.instance().addMapLayer(layer, False)
        root = QgsProject.instance().layerTreeRoot()
        root.insertLayer(len(root.children()), layer)
        self.status(u"Ortho actuelle ajoutée en fond de carte.")

    def add_vector(self, path, name):
        layer = QgsVectorLayer(path, name, "ogr")
        if not layer.isValid():
            return
        if layer.geometryType() == POLYGON_GEOMETRY:
            # contour seul : les emprises ne doivent pas masquer les photos
            layer.renderer().setSymbol(QgsFillSymbol.createSimple(
                {"style": "no", "outline_color": "230,60,60", "outline_width": "0.5"}))
        QgsProject.instance().addMapLayer(layer, False)
        self._group().addLayer(layer)

    def _layer_name(self, item, level):
        name = u"%s — %s" % (item.year or u"?", item.label())
        if item.is_photo:       # le numero de cliche se repete d'une mission a l'autre
            name += u" — %s" % item.dataset
        if level:
            name += u" (%s)" % processing.LEVEL_LABELS[level]
        return name

    def show_on_map(self, item, adjust):
        cache = os.path.join(self.cache_dir, "map")

        def done(result, error, canceled):
            if error:
                self.warn(u"Affichage impossible : %s" % error)
            if result is None:
                return
            path, level = result["IMAGE"], result["NIVEAU"]
            layer = self.add_raster(path, self._layer_name(item, level))
            if layer is None:
                return
            self.zoom_to([item])
            if adjust and level != processing.MATCHED:
                self.warn(u"%s : recalage non fiable, la photo est posée à la position "
                          u"indiquée par l'IGN (décalage possible)." % item.label())
            else:
                self.status(u"%s ajouté au projet (%s)." % (item.label(), processing.LEVEL_LABELS[level]))

        self.run_algorithm(
            u"Préparation de %s" % item.label().lower(), "poser",
            {"DOCUMENT": toolbox.documents_layer([item]), "RECALER": adjust,
             "CHARGER": False, "DOSSIER": cache}, done)

    def produce(self, items, options, add_layers):
        items = list(items)

        def done(result, error, canceled):
            if error:
                self.warn(error)
            if result is None:
                return
            by_key = {(i.ident, i.dataset): i for i in items}
            results, failures, readings = [], [], {}
            for row in result.rows("BILAN"):
                item = by_key[(row["ident"], row["mission"])]
                if row["erreur"]:
                    failures.append((item, row["erreur"]))
                else:
                    note = u""
                    if (row["focale_source"] == u"imposée"
                            and row["niveau"] == processing.RELIEF):
                        note = u"focale %s" % french_number(row["focale_mm"])
                    results.append((item, row["fichier"],
                                    row["niveau"] or None, note))
                    if row["focale_mm"]:
                        readings[item.ident] = {
                            "focale": row["focale_mm"],
                            "source": row["focale_source"] or u"",
                            "focale_film": row["focale_film_mm"] or None,
                            "focale_pompei": row["focale_pompei_mm"] or None,
                            "capture": row["focale_capture"] or u""}
            if readings:
                self.store.set_readings(readings)
                self.selection.reload_items()
            folder = os.path.normpath(options.outdir)
            unmatched = 0
            for item, path, level, note in results:
                if level and add_layers:
                    # un nom distinct : la version precedente reste, pour comparer
                    name = self._layer_name(item, level)
                    if note:
                        name += u" — " + note
                    self.add_raster(path, name)
                if level == processing.PLACED and options.product in (processing.MATCHED, processing.RELIEF):
                    unmatched += 1
            message = u"%d fichier(s) dans %s." % (len(results), folder)
            if unmatched:
                message += u" %d sans recalage fiable (position IGN)." % unmatched
            if failures:
                message += u" %d échec(s), voir le journal." % len(failures)
            self.status(message)
            self.iface.messageBar().pushMessage(
                TITLE, message, level=WARNING if failures or unmatched else SUCCESS, duration=12)

        self.run_algorithm(
            u"Fabrication des fichiers", "produire",
            {"DOCUMENTS": toolbox.documents_layer(items),
             "PRODUIT": toolbox.product_index(options.product),
             "GRAND_COTE": options.max_size or 0, "PIXEL": options.res or 0.0,
             "GARDER_SCAN": options.keep_scan, "NORD_EN_HAUT": options.north_up,
             "FOCALES": u";".join(
                 u"%s=%s" % (i.ident, self.store.forced[i.ident])
                 for i in items if i.ident in self.store.forced),
             "CHARGER": False, "DOSSIER": options.outdir,
             "BILAN": bridge.TEMPORARY}, done)

    # --------------------------------------------------------------------- carte
    def _build_bands(self):
        canvas = self.iface.mapCanvas()
        self.area_band = QgsRubberBand(canvas, LINE_GEOMETRY)
        self.area_band.setColor(QColor(30, 100, 200, 220))
        self.area_band.setWidth(2)
        self.area_band.setLineStyle(Qt.PenStyle.DashLine)
        self.centre_band = QgsRubberBand(canvas, POINT_GEOMETRY)
        self.centre_band.setIcon(ICON_CIRCLE)
        self.centre_band.setIconSize(8)
        self.centre_band.setColor(QColor(230, 120, 0, 230))
        self.foot_band = QgsRubberBand(canvas, POLYGON_GEOMETRY)
        self.foot_band.setColor(QColor(220, 40, 40, 230))
        # contour seul : une emprise de carte couvre tout l'ecran
        self.foot_band.setFillColor(QColor(220, 40, 40, 0))
        self.foot_band.setWidth(2)

    def _transform(self):
        return QgsCoordinateTransform(
            QgsCoordinateReferenceSystem(MERCATOR),
            self.iface.mapCanvas().mapSettings().destinationCrs(),
            QgsProject.instance())

    def _points(self, ring, transform):
        return [transform.transform(QgsPointXY(x, y)) for x, y in ring]

    def draw_search_area(self, ring):
        self._shapes["area"] = ring
        transform = self._transform()
        self.area_band.setToGeometry(
            QgsGeometry.fromPolylineXY(self._points(ring, transform)), None)

    def show_centres(self, items):
        self._shapes["centres"] = [(i.x, i.y) for i in items if i.x is not None]
        transform = self._transform()
        self.centre_band.reset(POINT_GEOMETRY)
        for point in self._points(self._shapes["centres"], transform):
            self.centre_band.addPoint(point)

    def highlight(self, items):
        self._shapes["footprints"] = [i.ring for i in items if len(i.ring) >= 4]
        transform = self._transform()
        self.foot_band.reset(POLYGON_GEOMETRY)
        for ring in self._shapes["footprints"]:
            self.foot_band.addGeometry(
                QgsGeometry.fromPolygonXY([self._points(ring, transform)]), None)

    def _redraw(self):
        shapes = dict(self._shapes)
        if shapes["area"]:
            self.draw_search_area(shapes["area"])
        transform = self._transform()
        self.centre_band.reset(POINT_GEOMETRY)
        for point in self._points(shapes["centres"], transform):
            self.centre_band.addPoint(point)
        self.foot_band.reset(POLYGON_GEOMETRY)
        for ring in shapes["footprints"]:
            self.foot_band.addGeometry(
                QgsGeometry.fromPolygonXY([self._points(ring, transform)]), None)

    def _extent(self, points):
        transform = self._transform()
        projected = self._points(points, transform)
        rect = QgsRectangle(projected[0], projected[0])
        for point in projected[1:]:
            rect.combineExtentWith(QgsRectangle(point, point))
        rect.scale(1.15)
        return rect

    def zoom_ring(self, ring):
        canvas = self.iface.mapCanvas()
        canvas.setExtent(self._extent(ring))
        canvas.refresh()

    def zoom_ring_if_far(self, ring):
        """Zoome sur la zone cherchee si elle n'est pas deja bien visible."""
        rect = self._extent(ring)
        view = self.iface.mapCanvas().extent()
        if not view.intersects(rect) or view.width() > 12 * rect.width() \
                or view.width() < 0.5 * rect.width():
            self.zoom_ring(ring)

    def zoom_to(self, items):
        points = [p for item in items for p in (item.ring or [])]
        if not points:
            points = [(i.x, i.y) for i in items if i.x is not None]
        if points:
            self.zoom_ring(points)

    # ------------------------------------------------------------------ fin de vie
    def cleanup(self):
        """Appele au dechargement du plugin."""
        if self._task is not None:
            self._task.cancel()
        if self._thumb_task is not None:
            self._thumb_queue = []
            self._thumb_task.cancel()
        self.compare.cleanup()
        self.search.cleanup()
        canvas = self.iface.mapCanvas()
        try:
            canvas.destinationCrsChanged.disconnect(self._redraw)
        except (TypeError, RuntimeError):
            pass
        for band in (self.area_band, self.centre_band, self.foot_band):
            canvas.scene().removeItem(band)

    def set_drawings_visible(self, visible):
        """Zone, centres et emprises : masques pendant une comparaison."""
        for band in (self.area_band, self.centre_band, self.foot_band):
            band.setVisible(visible)

    def hideEvent(self, event):
        # panneau ferme : plus moyen d'arreter la comparaison, on l'arrete
        if self.isHidden() and hasattr(self, "compare"):
            self.compare.stop()
        self.set_drawings_visible(False)
        super().hideEvent(event)

    def showEvent(self, event):
        compare = getattr(self, "compare", None)
        self.set_drawings_visible(compare is None or not compare.comparison.active)
        super().showEvent(event)
