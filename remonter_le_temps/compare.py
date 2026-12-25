# -*- coding: utf-8 -*-
"""
Comparaison de deux epoques sur la carte, comme sur Remonter le temps :
rideau gauche/droite, rideau haut/bas, loupe et cote a cote.

Les deux images sont dessinees en tache de fond avec l'emprise et la
projection de la carte, puis posees par-dessus celle-ci. La visibilite et
l'ordre des couches du projet ne sont jamais modifies.
"""

from functools import partial
from urllib.parse import quote

from qgis.core import (QgsMapRendererParallelJob, QgsMapSettings, QgsProject,
                       QgsRasterLayer, QgsVectorLayer)
from qgis.gui import QgsMapCanvasItem, QgsMapTool
from qgis.PyQt import sip
from qgis.PyQt.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen

SWIPE_V = "gauche_droite"
SWIPE_H = "haut_bas"
LENS = "loupe"
SIDE = "cote_a_cote"

GRAB = 16                      # distance (px) a laquelle on attrape la ligne
ACCENT = QColor(0, 122, 94)

# (cle, libelle, couche WMTS, style, format, zoom maximal)
PHOTOS = (
    ("photo_now", u"Photos aujourd'hui", "ORTHOIMAGERY.ORTHOPHOTOS", "normal", "image/jpeg", 19),
    ("photo_2021", u"Photos 2021-2023", "ORTHOIMAGERY.ORTHOPHOTOS2021-2023", "normal", "image/jpeg", 19),
    ("photo_2016", u"Photos 2016-2020", "ORTHOIMAGERY.ORTHOPHOTOS2016-2020", "normal", "image/jpeg", 19),
    ("photo_2011", u"Photos 2011-2015", "ORTHOIMAGERY.ORTHOPHOTOS2011-2015", "normal", "image/jpeg", 18),
    ("photo_2006", u"Photos 2006-2010", "ORTHOIMAGERY.ORTHOPHOTOS2006-2010", "normal", "image/jpeg", 18),
    ("photo_2000", u"Photos 2000-2005", "ORTHOIMAGERY.ORTHOPHOTOS2000-2005", "normal", "image/jpeg", 18),
    ("photo_1965", u"Photos 1965-1980", "ORTHOIMAGERY.ORTHOPHOTOS.1965-1980", "BDORTHOHISTORIQUE", "image/png", 18),
    ("photo_1950", u"Photos 1950-1965", "ORTHOIMAGERY.ORTHOPHOTOS.1950-1965", "BDORTHOHISTORIQUE", "image/png", 18),
)
MAPS = (
    ("map_now", u"Plan IGN aujourd'hui", "GEOGRAPHICALGRIDSYSTEMS.PLANIGNV2", "normal", "image/png", 19),
    ("map_1950", u"Carte 1950 (SCAN 50)", "GEOGRAPHICALGRIDSYSTEMS.MAPS.SCAN50.1950", "SCAN50_1950", "image/jpeg", 15),
    ("map_1866", u"Carte de l'état-major (1820-1866)", "GEOGRAPHICALGRIDSYSTEMS.ETATMAJOR40", "normal", "image/jpeg", 15),
    ("map_cassini", u"Carte de Cassini (XVIIIe siècle)", "BNF-IGNF_GEOGRAPHICALGRIDSYSTEMS.CASSINI", "normal", "image/png", 14),
)
PRESETS = {entry[0]: entry for entry in PHOTOS + MAPS}
TODAY = "photo_now"


def xyz_uri(layer, style, fmt, zmax):
    url = ("https://data.geopf.fr/wmts?SERVICE=WMTS&REQUEST=GetTile&VERSION=1.0.0"
           "&LAYER=%s&STYLE=%s&FORMAT=%s&TILEMATRIXSET=PM"
           "&TILEMATRIX={z}&TILEROW={y}&TILECOL={x}" % (layer, style, fmt))
    return "type=xyz&url=%s&zmin=0&zmax=%d" % (quote(url, safe=":/?{}"), zmax)


def empty_share(image, background):
    """Part de l'image restee au fond de carte : la mosaique n'y a rien."""
    step_x, step_y = max(1, image.width() // 50), max(1, image.height() // 50)
    pixels = [image.pixel(x, y) & 0xffffff
              for x in range(0, image.width(), step_x)
              for y in range(0, image.height(), step_y)]
    wanted = background.rgb() & 0xffffff
    return sum(1 for p in pixels if p == wanted) / float(max(len(pixels), 1))


class CompareItem(QgsMapCanvasItem):
    """Le dessin pose sur la carte : les deux images, la ligne, les libelles."""

    def __init__(self, canvas):
        super().__init__(canvas)
        self.canvas = canvas
        self.mode = SWIPE_V
        self.split = 0.5               # position de la separation (0 a 1)
        self.radius = 130              # rayon de la loupe (px)
        self.pointer = None            # derniere position de la souris
        self.offset = QPointF(0, 0)    # deplacement de la carte en cours
        self.images = [None, None]
        self.extents = [None, None]
        self.labels = [u"", u""]
        self.loading = False
        self.setZValue(-9)             # sur la carte, sous les tracés

    def updatePosition(self):
        self.setPos(0, 0)

    def size(self):
        size = self.canvas.mapSettings().outputSize()
        return float(size.width()), float(size.height())

    def boundingRect(self):
        width, height = self.size()
        return QRectF(0, 0, width, height)

    def _target(self, side):
        """Ou dessiner l'image : elle suit la carte en attendant la suivante."""
        width, height = self.size()
        extent = self.extents[side]
        if self.canvas.rotation() or extent is None:
            return QRectF(self.offset.x(), self.offset.y(), width, height)
        to_pixel = self.canvas.getCoordinateTransform()
        top = to_pixel.transform(extent.xMinimum(), extent.yMaximum())
        bottom = to_pixel.transform(extent.xMaximum(), extent.yMinimum())
        return QRectF(QPointF(top.x(), top.y()),
                      QPointF(bottom.x(), bottom.y())).translated(self.offset)

    def _draw(self, painter, side, clip, shift=0.0):
        painter.save()
        if isinstance(clip, QPainterPath):
            painter.setClipPath(clip)
        else:
            painter.setClipRect(clip)
        painter.fillRect(self.boundingRect(), self.canvas.canvasColor())
        if self.images[side] is not None:
            painter.drawImage(self._target(side).translated(shift, 0),
                              self.images[side])
        painter.restore()

    def paint(self, painter, *_args):
        if self.images[0] is None and self.images[1] is None:
            self._badge(painter, u"Chargement de la comparaison…", 8, 8)
            return
        width, height = self.size()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        line = QPen(QColor(255, 255, 255), 3)

        if self.mode == SWIPE_V:
            x = self.split * width
            self._draw(painter, 0, QRectF(0, 0, x, height))
            self._draw(painter, 1, QRectF(x, 0, width - x, height))
            painter.setPen(line)
            painter.drawLine(QPointF(x, 0), QPointF(x, height))
            self._handle(painter, QPointF(x, height / 2.0), u"‹ ›")
            self._badge(painter, self.labels[0], 8, 8)
            self._badge(painter, self.labels[1], width - 8, 8, right=True)
        elif self.mode == SWIPE_H:
            y = self.split * height
            self._draw(painter, 0, QRectF(0, 0, width, y))
            self._draw(painter, 1, QRectF(0, y, width, height - y))
            painter.setPen(line)
            painter.drawLine(QPointF(0, y), QPointF(width, y))
            self._handle(painter, QPointF(width / 2.0, y), u"▴▾")
            self._badge(painter, self.labels[0], 8, 8)
            self._badge(painter, self.labels[1], 8, height - 8, bottom=True)
        elif self.mode == LENS:
            centre = self.pointer or QPointF(width / 2.0, height / 2.0)
            circle = QPainterPath()
            circle.addEllipse(centre, self.radius, self.radius)
            self._draw(painter, 1, self.boundingRect())
            self._draw(painter, 0, circle)
            painter.setPen(line)
            painter.drawEllipse(centre, self.radius, self.radius)
            self._badge(painter, u"Loupe : %s" % self.labels[0], 8, 8)
            self._badge(painter, u"Autour : %s" % self.labels[1], 8, height - 8,
                        bottom=True)
        else:
            # la meme zone, centree, dans chacune des deux moities
            half = width / 2.0
            self._draw(painter, 0, QRectF(0, 0, half, height), -width / 4.0)
            self._draw(painter, 1, QRectF(half, 0, half, height), width / 4.0)
            painter.setPen(line)
            painter.drawLine(QPointF(half, 0), QPointF(half, height))
            if self.pointer is not None:
                x = self.pointer.x() + (half if self.pointer.x() < half else -half)
                y = self.pointer.y()
                painter.setPen(QPen(QColor(230, 40, 40), 2))
                painter.drawLine(QPointF(x - 9, y), QPointF(x + 9, y))
                painter.drawLine(QPointF(x, y - 9), QPointF(x, y + 9))
            self._badge(painter, self.labels[0], 8, 8)
            self._badge(painter, self.labels[1], half + 8, 8)

        if self.loading:
            self._badge(painter, u"Chargement…", width - 8, height - 8,
                        right=True, bottom=True)

    def _handle(self, painter, centre, text):
        painter.setBrush(QColor(255, 255, 255))
        painter.setPen(QPen(ACCENT, 2))
        painter.drawEllipse(centre, 17, 17)
        font = QFont(painter.font())
        font.setPixelSize(17)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(QRectF(centre.x() - 17, centre.y() - 18, 34, 34),
                         int(Qt.AlignmentFlag.AlignCenter), text)

    def _badge(self, painter, text, x, y, right=False, bottom=False):
        if not text:
            return
        font = QFont(painter.font())
        font.setPixelSize(13)
        font.setBold(True)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        width = metrics.horizontalAdvance(text) + 16
        height = metrics.height() + 8
        box = QRectF(x - width if right else x, y - height if bottom else y,
                     width, height)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(15, 35, 40, 200))
        painter.drawRoundedRect(box, 4, 4)
        painter.setPen(QColor(255, 255, 255))
        painter.drawText(box, int(Qt.AlignmentFlag.AlignCenter), text)


class CompareTool(QgsMapTool):
    """
    Souris pendant la comparaison : la ligne se deplace en la faisant glisser,
    la loupe suit le pointeur, glisser ailleurs deplace la carte.
    """

    stopped = pyqtSignal()

    def __init__(self, canvas):
        super().__init__(canvas)
        self.item = None
        self._drag = None              # "line" ou point de depart d'un deplacement

    def _near_line(self, pos):
        width, height = self.item.size()
        if self.item.mode == SWIPE_V:
            return abs(pos.x() - self.item.split * width) <= GRAB
        if self.item.mode == SWIPE_H:
            return abs(pos.y() - self.item.split * height) <= GRAB
        return False

    def _move_line(self, pos):
        width, height = self.item.size()
        value = pos.x() / width if self.item.mode == SWIPE_V else pos.y() / height
        self.item.split = min(1.0, max(0.0, value))

    def _cursor(self, pos):
        if self._drag == "line" or (self._drag is None and self._near_line(pos)):
            shape = (Qt.CursorShape.SplitHCursor if self.item.mode == SWIPE_V
                     else Qt.CursorShape.SplitVCursor)
        elif self.item.mode == LENS and self._drag is None:
            shape = Qt.CursorShape.CrossCursor
        elif self._drag is None:
            shape = Qt.CursorShape.OpenHandCursor
        else:
            shape = Qt.CursorShape.ClosedHandCursor
        self.canvas().setCursor(shape)

    def canvasPressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.pos()
        if self._near_line(pos):
            self._drag = "line"
            self._move_line(pos)
        else:
            self._drag = pos
        self._cursor(pos)
        self.item.update()

    def canvasMoveEvent(self, event):
        pos = event.pos()
        self.item.pointer = QPointF(pos)
        if self._drag == "line":
            self._move_line(pos)
        elif self._drag is not None:
            self.item.offset = QPointF(pos - self._drag)
        self._cursor(pos)
        self.item.update()

    def canvasReleaseEvent(self, event):
        drag, self._drag = self._drag, None
        if drag is not None and drag != "line":
            self.item.offset = QPointF(0, 0)
            delta = event.pos() - drag
            if delta.manhattanLength() > 2:
                canvas = self.canvas()
                width, height = self.item.size()
                centre = canvas.getCoordinateTransform().toMapCoordinates(
                    int(width / 2 - delta.x()), int(height / 2 - delta.y()))
                canvas.setCenter(centre)
                canvas.refresh()
        self._cursor(event.pos())
        self.item.update()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.stopped.emit()

    def deactivate(self):
        self._drag = None
        super().deactivate()


class Comparison(object):
    """Demarre et arrete la comparaison, et redessine les images au besoin."""

    def __init__(self, canvas, on_stopped=None, selected=None):
        self.canvas = canvas
        # couches selectionnees dans le panneau Couches, la premiere au-dessus
        self.selected = selected or (lambda: [])
        self._watched = []             # couches du projet dont on suit le style
        self.on_stopped = on_stopped
        self.item = None
        self.tool = None
        self.mode = SWIPE_V
        self.radius = 130
        self.sides = [("preset", "photo_1950"), ("preset", TODAY)]
        self._presets = {}             # couches IGN, hors du projet
        self._jobs = [None, None]
        self._previous_tool = None
        self._timer = QTimer()
        self._timer.setSingleShot(True)
        self._timer.setInterval(120)
        self._timer.timeout.connect(self._render)

    @property
    def active(self):
        return self.item is not None

    @property
    def busy(self):
        return self._timer.isActive() or any(j is not None for j in self._jobs)

    # -- couches ----------------------------------------------------------
    def preset_layer(self, key):
        layer = self._presets.get(key)
        if layer is None or sip.isdeleted(layer):
            _key, label, name, style, fmt, zmax = PRESETS[key]
            layer = QgsRasterLayer(xyz_uri(name, style, fmt, zmax), label, "wms")
            self._presets[key] = layer
        return layer

    def chosen(self, side):
        """Couches du projet demandees pour un cote (aucune pour l'IGN)."""
        kind, value = self.sides[side]
        if kind == "selection":
            return self.selected()
        if kind == "layer":
            layer = QgsProject.instance().mapLayer(value)
            return [layer] if layer else []
        return []

    def label(self, side):
        kind, value = self.sides[side]
        if kind == "preset":
            return PRESETS[value][1]
        names = [layer.name() for layer in self.chosen(side)]
        if not names:
            return u"Aucune couche sélectionnée" if kind == "selection" else u""
        text = names[0] if len(names) == 1 else u"%d couches sélectionnées" % len(names)
        return text if len(text) <= 48 else text[:47] + u"…"

    def layers(self, side):
        """Couches d'un cote, la premiere au-dessus."""
        kind, value = self.sides[side]
        # les vecteurs affiches restent des deux cotes, sauf ceux que l'on compare
        compared = {l.id() for s in (0, 1) for l in self.chosen(s)}
        vectors = [l for l in self.canvas.layers()
                   if isinstance(l, QgsVectorLayer) and l.id() not in compared]
        if kind == "preset":
            return vectors + [self.preset_layer(value)]
        # l'ortho actuelle complete la ou la couche ne couvre pas la vue
        return vectors + self.chosen(side) + [self.preset_layer(TODAY)]

    def _watch(self):
        """Redessiner quand le style d'une couche comparee change."""
        self._unwatch()
        for side in (0, 1):
            for layer in self.chosen(side):
                signals = [layer.styleChanged]
                if isinstance(layer, QgsVectorLayer):
                    signals.append(layer.repaintRequested)
                for signal in signals:
                    signal.connect(self.schedule)
                    self._watched.append((layer, signal))

    def _unwatch(self):
        for layer, signal in self._watched:
            if not sip.isdeleted(layer):
                try:
                    signal.disconnect(self.schedule)
                except (TypeError, RuntimeError):
                    pass
        self._watched = []

    def selection_changed(self):
        if self.active and "selection" in (self.sides[0][0], self.sides[1][0]):
            self.schedule()

    # -- cycle ------------------------------------------------------------
    def start(self):
        if self.active:
            return
        self.item = CompareItem(self.canvas)
        self.item.mode, self.item.radius = self.mode, self.radius
        if self.tool is None or sip.isdeleted(self.tool):
            self.tool = CompareTool(self.canvas)
            self.tool.stopped.connect(self.stop)
            self.tool.deactivated.connect(self._deactivated)
        self.tool.item = self.item
        self._previous_tool = self.canvas.mapTool()
        self.canvas.setMapTool(self.tool)
        for signal in self._signals():
            signal.connect(self.schedule)
        self._render()

    def _deactivated(self):
        # un autre outil prend la place : ne pas lui reprendre la main
        self.stop(restore=False)

    def stop(self, restore=True):
        if not self.active:
            return
        item, self.item = self.item, None
        self._timer.stop()
        for signal in self._signals():
            try:
                signal.disconnect(self.schedule)
            except (TypeError, RuntimeError):
                pass
        self._cancel(wait=True)
        self._unwatch()
        self.canvas.scene().removeItem(item)
        if restore and self.canvas.mapTool() == self.tool:
            previous = self._previous_tool
            if previous is not None and not sip.isdeleted(previous) and previous != self.tool:
                self.canvas.setMapTool(previous)
            else:
                self.canvas.unsetMapTool(self.tool)
        self.canvas.unsetCursor()
        if self.on_stopped:
            self.on_stopped()

    def _signals(self):
        return (self.canvas.extentsChanged, self.canvas.destinationCrsChanged,
                self.canvas.rotationChanged, self.canvas.layersChanged)

    # -- reglages ---------------------------------------------------------
    def set_mode(self, mode):
        self.mode = mode
        if self.active:
            self.item.mode = mode
            self.item.pointer = None
            self.item.update()

    def set_radius(self, radius):
        self.radius = radius
        if self.active:
            self.item.radius = radius
            self.item.update()

    def set_sides(self, first, second):
        if [first, second] == self.sides:
            return
        self.sides = [first, second]
        if self.active:
            self.item.images = [None, None]
            self.item.update()
            self.schedule()

    # -- dessin -----------------------------------------------------------
    def schedule(self, *_args):
        if self.active:
            self._timer.start()

    def _cancel(self, wait=False):
        for side, job in enumerate(self._jobs):
            self._jobs[side] = None
            if job is None:
                continue
            if wait:
                job.cancel()
            else:
                job.cancelWithoutBlocking()
                _DYING.add(job)
                job.finished.connect(partial(_DYING.discard, job))
                if not job.isActive():
                    _DYING.discard(job)

    def _render(self):
        if not self.active:
            return
        self._cancel()
        self.item.prepareGeometryChange()      # la carte a pu changer de taille
        self._watch()
        for side in (0, 1):
            settings = QgsMapSettings(self.canvas.mapSettings())
            settings.setLayers(self.layers(side))
            settings.setBackgroundColor(self.canvas.canvasColor())
            job = QgsMapRendererParallelJob(settings)
            self._jobs[side] = job
            job.finished.connect(partial(self._rendered, side, job,
                                         settings.visibleExtent()))
            job.start()
        self.item.loading = True
        self.item.labels = [self.label(0), self.label(1)]
        self.item.update()

    def _rendered(self, side, job, extent):
        if not self.active or self._jobs[side] is not job:
            return
        image = job.renderedImage()
        self.item.images[side] = image
        if self.sides[side][0] == "preset":
            empty = empty_share(image, self.canvas.canvasColor())
            if empty > 0.6:
                self.item.labels[side] = u"%s : %s ici" % (
                    self.label(side), u"pas de couverture" if empty > 0.999
                    else u"couverture partielle")
        self.item.extents[side] = extent
        self._jobs[side] = None
        self.item.loading = any(j is not None for j in self._jobs)
        self.item.update()


_DYING = set()       # rendus annules, gardes jusqu'a leur arret
