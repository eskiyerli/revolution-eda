# SPDX-License-Identifier: MPL-2.0
#
# Revolution EDA
# Copyright (c) 2024-2026 Revolution Semiconductor

import itertools
import json
import math
from pathlib import Path
from typing import ClassVar, List, NamedTuple, Optional, Tuple

import numpy as np
import shiboken6
from PySide6.QtCore import (
    QLineF,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    Qt,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QFontMetricsF,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QTransform,
)
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsLineItem,
    QGraphicsSceneHoverEvent,
    QGraphicsSceneMouseEvent,
    QStyle,
    QStyleOptionGraphicsItem,
)

import revedaEditor.backend.dataDefinitions as ddef
from revedaEditor.backend.pdkLoader import importPDKModule

# Resolve the PDK ``process.dbu`` lazily rather than at import time.
#
# Resolving it here at module top-level created a circular import: importing a
# PDK package (e.g. ihp_pdk) triggers revedaEditor initialisation, which reaches
# this module and calls importPDKModule('process') while the PDK is still
# partially initialised, so it returns None and ``.dbu`` raises. Deferring the
# lookup to first use (by which point both revedaEditor and the PDK are fully
# loaded) breaks that cycle.
_processDBUCache = None


def getProcessDBU():
    """Return the active PDK's database units, caching after first resolution."""
    global _processDBUCache
    if _processDBUCache is None:
        processModule = importPDKModule('process')
        if processModule is not None:
            _processDBUCache = processModule.dbu
    return _processDBUCache


def _undoStack():
    """Lazy import to avoid circular dependency (undoStack imports this module)."""
    import revedaEditor.backend.undoStack as _us
    return _us

class textureCache:
    _file_content_cache: ClassVar[dict] = {}
    _pixmap_cache: ClassVar[dict] = {}

    @classmethod
    def readFileContent(cls, filePath):
        if filePath not in cls._file_content_cache:
            with open(filePath, "r") as file:
                cls._file_content_cache[filePath] = file.read()
        return cls._file_content_cache[filePath]

    @classmethod
    def createImage(cls, filePath: Path, color: QColor, scale: int = 1) -> QImage:
        content = cls.readFileContent(str(filePath))

        # Use numpy's loadtxt for faster parsing of text data
        data = np.loadtxt(content.splitlines(), dtype=np.uint8)

        # Scale up the pattern by repeating each pixel
        data_scaled = np.repeat(np.repeat(data, scale, axis=0), scale, axis=1)

        height, width = data_scaled.shape

        # Create QImage with Format_ARGB32
        image = QImage(width, height, QImage.Format.Format_ARGB32)
        image.fill(Qt.transparent)

        # Build ARGB pixel data directly using numpy (much faster than per-pixel QPainter)
        # Create semi-transparent color (90% opacity)
        transparent_color = QColor(color)
        transparent_color.setAlpha(230)
        r, g, b, a = transparent_color.red(), transparent_color.green(), transparent_color.blue(), transparent_color.alpha()

        # ARGB32 layout: each pixel is 4 bytes [B, G, R, A] on little-endian
        pixels = np.zeros((height, width, 4), dtype=np.uint8)
        mask = data_scaled == 1
        pixels[mask, 0] = b
        pixels[mask, 1] = g
        pixels[mask, 2] = r
        pixels[mask, 3] = a

        # Copy numpy buffer into QImage scanlines
        for row in range(height):
            ptr = image.scanLine(row)
            row_bytes = pixels[row].tobytes()
            ptr[0:len(row_bytes)] = row_bytes

        return image

    @classmethod
    def getCachedPixmap(cls, texturePath, color):
        cache_key = (str(texturePath), color.name())
        if cache_key not in cls._pixmap_cache:
            image = cls.createImage(texturePath, color, 1)
            pixmap = QPixmap.fromImage(image)
            cls._pixmap_cache[cache_key] = pixmap
        return cls._pixmap_cache[cache_key]

    @classmethod
    def clearCaches(cls):
        cls._file_content_cache.clear()
        cls._pixmap_cache.clear()


class layoutShape(QGraphicsItem):
    # Class-level color cache
    _color_cache: ClassVar[dict] = {}
    # Class-level pen/brush lookup table
    _pen_brush_cache: ClassVar[dict] = {}

    def __init__(self) -> None:
        super().__init__()

        # Batch flag operations for better performance
        flags = (
                QGraphicsItem.ItemIsSelectable
                | QGraphicsItem.ItemSendsGeometryChanges
                | QGraphicsItem.ItemIsFocusable
                | QGraphicsItem.ItemUsesExtendedStyleOption
        )
        self.setFlags(flags)

        # Single method calls
        self.setAcceptHoverEvents(True)
        self.setCacheMode(QGraphicsItem.DeviceCoordinateCache)

        # Direct attribute initialization (faster than individual assignments)
        self._pen = self._brush = None
        self._angle = 0
        self._stretch = False
        self._offset = QPoint(0, 0)
        self._flipTuple = (1, 1)
        self._transformedBrush = self._lastScale = None

    @classmethod
    def _get_cached_color(cls, color_name):
        if color_name not in cls._color_cache:
            cls._color_cache[color_name] = QColor(color_name)
        return cls._color_cache[color_name]

    def __repr__(self) -> str:
        return "layoutShape()"

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemSelectedHasChanged and self.scene():
            if value:
                self._originalZValue = self.zValue()
                self.setZValue(self._originalZValue + 10)
            else:
                if hasattr(self, "_originalZValue"):
                    self.setZValue(self._originalZValue)
        return super().itemChange(change, value)

    def _moveArmed(self) -> bool:
        """Whether the editor is in a move mode.

        Moves are committed through the scene's move-mode group machinery,
        which snaps to the grid and records undo state. An item that is
        movable outside a move mode can be dragged while the user is only
        trying to select, zoom or pan — a shift that follows the raw mouse
        rather than the snap grid and leaves no undo record."""
        scene = self.scene()
        modes = getattr(scene, "editModes", None)
        return bool(
            modes is not None
            and (getattr(modes, "moveItem", False)
                 or getattr(modes, "constrainedMoveItem", False))
        )

    def _definePensBrushes(self, layer):
        # Create cache key from layer properties
        cache_key = (
            layer.name,
            layer.purpose,
            layer.pcolor.name(),
            layer.pwidth,
            layer.pstyle,
            layer.bcolor.name(),
            layer.btexture,
        )

        if cache_key not in self._pen_brush_cache:
            # Import PDK module when needed to avoid circular imports
            laylyr = importPDKModule("layoutLayers")
            # Create objects only once per unique layer configuration
            texturePath = Path(laylyr.__file__).parent.joinpath(layer.btexture)
            _pixmap = textureCache.getCachedPixmap(texturePath, layer.bcolor)

            yellow = self._get_cached_color("yellow")
            red = self._get_cached_color("red")

            selectedPen = QPen(yellow, layer.pwidth, Qt.DashLine)
            selectedPen.setCosmetic(True)
            stretchPen = QPen(red, layer.pwidth, Qt.SolidLine)
            stretchPen.setCosmetic(True)

            self._pen_brush_cache[cache_key] = {
                "pen": QPen(layer.pcolor, layer.pwidth, layer.pstyle),
                "brush": QBrush(layer.bcolor, _pixmap),
                "selectedPen": selectedPen,
                "selectedBrush": QBrush(yellow, _pixmap),
                "stretchPen": stretchPen,
                "stretchBrush": QBrush(red, _pixmap),
            }

        # Assign from cache
        cached = self._pen_brush_cache[cache_key]
        self._pen = cached["pen"]
        self._brush = cached["brush"]
        self._selectedPen = cached["selectedPen"]
        self._selectedBrush = cached["selectedBrush"]
        self._stretchPen = cached["stretchPen"]
        self._stretchBrush = cached["stretchBrush"]

    def _updateTransformedBrush(self, brush: QBrush, scale: float):
        """Update transformed brush only when needed"""
        scale = max(scale, 1e-9)  # Prevent division by zero

        if self._transformedBrush is None or self._lastScale != scale:
            self._transformedBrush = QBrush(brush)
            transform = QTransform().scale(1 / scale, 1 / scale)
            self._transformedBrush.setTransform(transform)
            self._lastScale = scale

    def _snappedEventPos(self, event: QGraphicsSceneMouseEvent) -> QPoint:
        """Mouse position snapped to the scene snap grid, in item coordinates."""
        scene = self.scene()
        if scene is not None and hasattr(scene, "snapToGrid"):
            return self.mapFromScene(
                scene.snapToGrid(event.scenePos().toPoint())).toPoint()
        return event.pos().toPoint()

    def _stretchActive(self) -> bool:
        """True when armed and the scene is in stretch mode.

        Items keep the armed flag until Esc so several stretches can be made
        per S press; gating on the edit mode keeps the flag (and its visual
        cues) inert in every other mode.
        """
        scene = self.scene()
        return (
                self._stretch
                and scene is not None
                and getattr(getattr(scene, "editModes", None), "stretchItem", False)
        )

    def _pushStretchUndo(self) -> None:
        """Push an undo command if stretch changed the item's geometry."""
        oldGeometry = getattr(self, "_stretchOldGeometry", None)
        newGeometry = self.captureGeometry()
        if (
                oldGeometry is not None
                and newGeometry != oldGeometry
                and self.scene() is not None
        ):
            self.scene().undoStack.push(
                _undoStack().undoStretchShape(
                    self.scene(), self, oldGeometry, newGeometry
                )
            )
        if hasattr(self, "_stretchOldGeometry"):
            del self._stretchOldGeometry

    def cancelStretch(self) -> None:
        """Abort an in-progress stretch, restoring pre-drag geometry."""
        oldGeometry = getattr(self, "_stretchOldGeometry", None)
        if oldGeometry is not None and hasattr(self, "restoreGeometry"):
            self.restoreGeometry(oldGeometry)
            del self._stretchOldGeometry
        self._stretch = False
        self._stretchSide = None
        self.setCursor(Qt.ArrowCursor)

    @property
    def pen(self):
        return self._pen

    @pen.setter
    def pen(self, value: QPen):
        if isinstance(value, QPen):
            self._pen = value

    @property
    def brush(self):
        return self._brush

    @brush.setter
    def brush(self, value: QBrush):
        if isinstance(value, QBrush):
            self._brush = value

    @property
    def angle(self):
        return self._angle

    @angle.setter
    def angle(self, value):
        self._angle = value
        self.prepareGeometryChange()
        self.setRotation(value)

    @property
    def stretch(self):
        return self._stretch

    @stretch.setter
    def stretch(self, value: bool):
        self._stretch = value

    @property
    def view(self):
        if self.scene():
            return self.scene().views()[0]
        else:
            return None

    @property
    def offset(self):
        return self._offset

    @offset.setter
    def offset(self, value: QPoint | QPointF):
        self._offset = value

    # def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:
    #     super().mousePressEvent(event)
    #     if self.scene() and self.scene().editModes.moveItem:
    #         self.setFlag(QGraphicsItem.ItemIsMovable, True)

    def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        if self.scene() and self._moveArmed():
            self.setFlag(QGraphicsItem.ItemIsMovable, True)

        super().mousePressEvent(event)

    def sceneEvent(self, event):
        """
        Do not propagate event if shape needs to keep still.
        """
        if self.scene() and (
                self.scene().editModes.changeOrigin or self.scene().drawMode
        ):
            return False
        else:
            super().sceneEvent(event)
            return True

    def mouseMoveEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mouseReleaseEvent(event)

    def hoverEnterEvent(self, event: QGraphicsSceneHoverEvent) -> None:
        self.setCursor(Qt.ArrowCursor)
        self.setOpacity(0.75)
        self.setFocus()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event: QGraphicsSceneHoverEvent) -> None:
        super().hoverLeaveEvent(event)
        self.setCursor(Qt.CrossCursor)
        self.setOpacity(1)
        self.clearFocus()

    def contextMenuEvent(self, event):
        scene = self.scene()
        if scene is not None:
            scene.setSelectedItems(set(scene.selectedItems()) | {self})
            scene.itemContextMenu.exec_(event.screenPos())

    @property
    def flipTuple(self):
        return self._flipTuple

    @flipTuple.setter
    def flipTuple(self, flipState: Tuple[int, int]):
        # Early exit if no change
        if self._flipTuple == flipState:
            return

        center = self.boundingRect().center()

        # Direct transform creation is faster than modifying existing
        cx, cy = center.x(), center.y()
        sx, sy = flipState

        transform = QTransform(sx, 0, 0, sy, cx - sx * cx, cy - sy * cy)
        self.setTransform(transform)
        self._flipTuple = flipState

    @property
    def layer(self):
        return self._layer

    @layer.setter
    def layer(self, value: ddef.layLayer):
        self.prepareGeometryChange()
        self._layer = value
        self._definePensBrushes(self._layer)


class layoutRect(layoutShape):
    sides: ClassVar[list] = ["Left", "Right", "Top", "Bottom"]
    # Stretch-side endpoint getters are stateless; share one map per class
    # instead of rebuilding it for every rect.
    _stretchSidesMap: ClassVar[dict] = {
        sides[0]: (lambda r: r.topLeft(), lambda r: r.bottomLeft()),
        sides[1]: (lambda r: r.topRight(), lambda r: r.bottomRight()),
        sides[2]: (lambda r: r.topLeft(), lambda r: r.topRight()),
        sides[3]: (lambda r: r.bottomLeft(), lambda r: r.bottomRight()),
    }

    def __init__(
            self,
            start: QPoint,
            end: QPoint,
            layer: ddef.layLayer,
    ):
        super().__init__()
        self._rect = QRectF(start, end).normalized()
        self._start = self._rect.topLeft()
        self._end = self._rect.bottomRight()
        self._layer = layer
        self.setFlag(
            QGraphicsItem.ItemIsSelectable | QGraphicsItem.ItemIsFocusable,
            self._layer.selectable,
        )
        self._stretch = False
        self._stretchSide = None
        self._definePensBrushes(self._layer)
        self.setZValue(self._layer.z)

    def __repr__(self) -> str:
        return f"layoutRect({self._start}, {self._end}, {self._layer})"

    def paint(self, painter, option, widget) -> None:
        rect = self._rect

        # Get scale once and cache it
        scale = self.scene().views()[0].transform().m11()

        if self.isSelected():
            painter.setPen(self._selectedPen)
            self._updateTransformedBrush(self._selectedBrush, scale)

            if self._stretchActive():
                painter.setPen(self._stretchPen)
                # Get the line endpoints from the mapping
                if self._stretchSide in self._stretchSidesMap:
                    start_func, end_func = self._stretchSidesMap[self._stretchSide]
                    painter.drawLine(start_func(rect), end_func(rect))
        else:
            painter.setPen(self._pen)
            self._updateTransformedBrush(self._brush, scale)
        painter.setBrush(self._transformedBrush)
        painter.drawRect(rect)

    def boundingRect(self) -> QRectF:
        return self._rect.adjusted(-2, -2, 2, 2)

    @property
    def rect(self):
        return self._rect

    @rect.setter
    def rect(self, rect: QRect):
        self.prepareGeometryChange()
        self._rect = rect

    @property
    def start(self):
        return self._start

    @start.setter
    def start(self, start: QPoint):
        self.prepareGeometryChange()
        self._rect = QRectF(start, self.end).normalized()
        self._start = start

    @property
    def end(self):
        return self._end

    @end.setter
    def end(self, end: QPoint):
        self.prepareGeometryChange()
        self._rect = QRectF(self.start, end).normalized()
        self._end = end

    @property
    def centre(self):
        return QPoint(
            int(self._rect.x() + self._rect.width() / 2),
            int(self._rect.y() + self._rect.height() / 2),
        )

    @property
    def height(self):
        return self.rect.height()

    @height.setter
    def height(self, height: int):
        self.prepareGeometryChange()
        self._rect.setHeight(height)

    @property
    def width(self):
        return self.rect.width()

    @width.setter
    def width(self, width):
        self.prepareGeometryChange()
        self.rect.setWidth(width)

    @property
    def left(self):
        return self.rect.left()

    @left.setter
    def left(self, left: int):
        self.prepareGeometryChange()
        self.rect.setLeft(left)

    @property
    def right(self):
        return self.rect.right()

    @right.setter
    def right(self, right: int):
        self.prepareGeometryChange()
        self.rect.setRight(right)

    @property
    def top(self):
        return self.rect.top()

    @top.setter
    def top(self, top: int):
        self.prepareGeometryChange()
        self.rect.setTop(top)

    @property
    def bottom(self):
        return self.rect.bottom()

    @bottom.setter
    def bottom(self, bottom: int):
        self.prepareGeometryChange()
        self.rect.setBottom(bottom)

    @property
    def origin(self):
        return self.rect.bottomLeft()

    @property
    def stretchSide(self):
        return self._stretchSide

    @stretchSide.setter
    def stretchSide(self, value: str):
        self.prepareGeometryChange()
        self._stretchSide = value

    @property
    def layer(self):
        return self._layer

    @layer.setter
    def layer(self, layer: ddef.layLayer):
        self.prepareGeometryChange()
        self._layer = layer

    def captureGeometry(self):
        return QRectF(self._rect)

    def restoreGeometry(self, state):
        self.prepareGeometryChange()
        self._rect = QRectF(state)
        self._start = self._rect.topLeft()
        self._end = self._rect.bottomRight()
        self.update()

    def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mousePressEvent(event)

        if self._layer.selectable:
            scene = self.scene()
            movable = scene is not None and (
                scene.editModes.moveItem or scene.editModes.constrainedMoveItem
            )
            self.setFlag(QGraphicsItem.ItemIsMovable, movable)
            self.setFlag(QGraphicsItem.ItemIsSelectable, True)
            if self._stretchActive():
                self.setFlag(QGraphicsItem.ItemIsMovable, False)
                self._stretchOldGeometry = self.captureGeometry()
                eventPos = event.pos()
                distances = {
                    layoutRect.sides[0]: abs(eventPos.x() - self._rect.left()),
                    layoutRect.sides[1]: abs(eventPos.x() - self._rect.right()),
                    layoutRect.sides[2]: abs(eventPos.y() - self._rect.top()),
                    layoutRect.sides[3]: abs(eventPos.y() - self._rect.bottom()),
                }
                self._stretchSide = min(distances, key=distances.get)
                if self._stretchSide in (layoutRect.sides[0], layoutRect.sides[1]):
                    self.setCursor(Qt.SizeHorCursor)
                else:
                    self.setCursor(Qt.SizeVerCursor)
        else:
            self.setFlag(QGraphicsItem.ItemIsMovable, False)
            self.setFlag(QGraphicsItem.ItemIsSelectable, False)

    def mouseMoveEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        eventPos = self._snappedEventPos(event)
        if self.stretch and self._stretchSide:
            self.prepareGeometryChange()
            if self.stretchSide == layoutRect.sides[0]:
                self.setCursor(Qt.SizeHorCursor)
                self.rect.setLeft(eventPos.x())
            elif self.stretchSide == layoutRect.sides[1]:
                self.setCursor(Qt.SizeHorCursor)
                self.rect.setRight(eventPos.x() - int(self._pen.width() / 2))
            elif self.stretchSide == layoutRect.sides[2]:
                self.setCursor(Qt.SizeVerCursor)
                self.rect.setTop(eventPos.y())
            elif self.stretchSide == layoutRect.sides[3]:
                self.setCursor(Qt.SizeVerCursor)
                self.rect.setBottom(eventPos.y() - int(self._pen.width() / 2))
            self.update()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        self.setFlag(QGraphicsItem.ItemIsMovable, False)
        super().mouseReleaseEvent(event)
        if self.stretch and self._stretchSide is not None:
            self._pushStretchUndo()
            self._stretchSide = None
            self.setCursor(Qt.ArrowCursor)


class _DeferredLoader(NamedTuple):
    """Pending child realisation for a lazily loaded layoutInstance.

    kind:    "json" for a referenced layout cell, "pcell" for a pcell.
    payload: child record dicts for "json", the params dict for "pcell".
    pathKey: the referenced cell's file path, kept for the recursion guard.
    """

    kind: str
    payload: object
    pathKey: str | None


# Scenes without a displayLevel attribute behave as "show all levels".
_DEFAULT_DISPLAY_LEVEL = 20


class layoutInstance(layoutShape):
    _lodThreshold = 0.002
    # Font/metrics for the collapsed-instance bbox label are created lazily:
    # QFont needs a running QApplication.
    _labelFont = None
    _labelFontMetrics = None

    def __init__(self, shapes: list[layoutShape]):
        super().__init__()

        # Direct attribute initialization
        self._shapes = shapes
        self._draft = False
        self._libraryName = self._cellName = self._viewName = self._instanceName = ""
        self._counter = 0

        # Cache pen creation
        self._selectedPen = self._get_cached_color("yellow")
        pen = QPen(self._selectedPen, 4, Qt.DashLine)
        pen.setCosmetic(True)
        self._selectedPen = pen

        # Batch flag operations
        self.setFiltersChildEvents(True)
        self.setHandlesChildEvents(True)
        self.setFlag(QGraphicsItem.ItemContainsChildrenInShape, True)

        # Defer expensive operations
        self._start = None
        self._shapes_set = False
        self._childBoundsCache = None
        self._deferredLoader: _DeferredLoader | None = None
        self._childrenHidden = False
        # Session-only per-instance collapse override (context menu).
        self._userCollapsed = False

        # Instance-array (mosaic) state: rows/cols copies of the same cell,
        # spaced by rowPitch/colPitch in scene units (dbu) along the
        # instance-local axes. _arrayShapes holds the clones for elements
        # other than (0, 0); _shapes always holds the base element only, so
        # GDS export keeps one sub-cell and emits an array reference.
        self._rows = 1
        self._cols = 1
        self._rowPitch = 0.0
        self._colPitch = 0.0
        self._arrayShapes: list[layoutShape] = []
        self._arrayRealized = False

        # Set shapes only if not empty
        if shapes:
            self.setShapes()

    def deferShapes(
            self, childDicts: list[dict], bounds: QRectF, pathKey: str | None = None
    ) -> None:
        """Postpone child-item construction until shapes are needed.

        ``bounds`` is the saved childrenBoundingRect so boundingRect/start can
        answer without realising children."""
        self._deferredLoader = _DeferredLoader("json", childDicts, pathKey)
        self._childBoundsCache = bounds

    def deferParams(self, params: dict, bounds: QRectF) -> None:
        """Postpone pcell evaluation (instance(**params)) until needed."""
        self._deferredLoader = _DeferredLoader("pcell", params, None)
        self._childBoundsCache = bounds

    @property
    def deferredParams(self) -> dict | None:
        """Pending params of a deferred pcell, or None."""
        loader = self._deferredLoader
        return loader.payload if loader is not None and loader.kind == "pcell" else None

    def _ensureShapes(self) -> None:
        """Realise deferred child items. No-op for fully built instances."""
        loader = self._deferredLoader
        if loader is None:
            self._ensureArray()
            return
        scene = self.scene()
        if scene is None:
            return
        if loader.kind == "json":
            # Deferred import: loadJSON already imports this module.
            from revedaEditor.fileio.loadJSON import layoutItems

            try:
                factory = layoutItems(scene)
            except AttributeError:
                # Scene cannot host layout items (e.g. a bare QGraphicsScene
                # in tests); keep the loader so a later attempt can retry.
                return
            self._deferredLoader = None
            if loader.pathKey is not None:
                factory._active_layout_paths.add(loader.pathKey)
            try:
                # The shapes setter reparents the children via setShapes.
                self.shapes = [
                    shape
                    for data in loader.payload
                    if isinstance(data, dict)
                    and (shape := factory.create(data)) is not None
                ]
            finally:
                if loader.pathKey is not None:
                    factory._active_layout_paths.discard(loader.pathKey)
        else:
            self._deferredLoader = None
            # __call__ assigns self.shapes which parents the children.
            self(**loader.payload)
        self._childBoundsCache = None
        self._start = None
        refSet = getattr(scene, "itemsRefSet", None)
        if refSet is not None:
            stack = self.childItems()
            while stack:
                child = stack.pop()
                refSet.add(child)
                stack.extend(child.childItems())
        self._ensureArray()
        self.update()

    def _ensureArray(self) -> None:
        """Materialise clones for array elements other than (0, 0).

        Clones are produced by an encoder round-trip of the base children --
        the same record dicts the JSON contract uses -- so the expansion is
        identical whether the instance came from a cell file, a pcell, or an
        interactively placed instance. Requires a scene for the item factory;
        retried on the next call when the instance is not yet in one."""
        if self._arrayRealized:
            return
        if self._rows * self._cols <= 1:
            self._arrayRealized = True
            return
        scene = self.scene()
        if scene is None:
            return
        # Lazy imports: loadJSON and layoutEncoder both import this module.
        import revedaEditor.fileio.layoutEncoder as layenc
        from revedaEditor.fileio.loadJSON import layoutItems

        try:
            factory = layoutItems(scene)
        except AttributeError:
            # Scene cannot host layout items (e.g. a bare QGraphicsScene in
            # tests); keep the flag unset so a later attempt can retry.
            return
        baseDicts = json.loads(
            json.dumps(self._shapes, cls=layenc.layoutEncoder)
        )
        self._arrayRealized = True
        clones = []
        for row in range(self._rows):
            for col in range(self._cols):
                if row == 0 and col == 0:
                    continue
                dx = col * self._colPitch
                dy = row * self._rowPitch
                for data in baseDicts:
                    shape = factory.create(data)
                    if shape is None:
                        continue
                    shape.moveBy(dx, dy)
                    shape.setFlags(QGraphicsItem.ItemStacksBehindParent)
                    layer = getattr(shape, "layer", None)
                    if layer is not None and getattr(layer, "visible", True) is False:
                        shape.setVisible(False)
                    clones.append(shape)
        if not clones:
            return
        self.prepareGeometryChange()
        for shape in clones:
            shape.setParentItem(self)
        self._arrayShapes = clones
        self._childBoundsCache = None
        self._start = None
        refSet = getattr(scene, "itemsRefSet", None)
        if refSet is not None:
            stack = list(clones)
            while stack:
                child = stack.pop()
                refSet.add(child)
                stack.extend(child.childItems())
        self.update()

    def _clearArrayShapes(self) -> None:
        scene = self.scene()
        for item in self._arrayShapes:
            item.setParentItem(None)
            if scene is not None:
                scene.removeItem(item)
        self._arrayShapes = []
        self._arrayRealized = False

    def setArray(self, rows: int = 1, cols: int = 1,
                 rowPitch: float = 0.0, colPitch: float = 0.0) -> None:
        """Configure the instance as a rows x cols mosaic.

        ``rowPitch``/``colPitch`` are in scene units (dbu); elements tile
        along the instance-local x/y axes so rotation and flip apply to the
        whole array. Defaults (1 x 1) mean a single placement."""
        rows = max(1, int(rows))
        cols = max(1, int(cols))
        rowPitch = float(rowPitch)
        colPitch = float(colPitch)
        if (rows, cols, rowPitch, colPitch) == (
                self._rows, self._cols, self._rowPitch, self._colPitch):
            return
        self._clearArrayShapes()
        self._rows, self._cols = rows, cols
        self._rowPitch, self._colPitch = rowPitch, colPitch
        if self._deferredLoader is not None:
            # Keep the saved bbox: it already spans the persisted array. It
            # is replaced by realised bounds on first full-detail paint.
            self.update()
            return
        self.prepareGeometryChange()
        self._childBoundsCache = None
        self._start = None
        self._ensureArray()
        self.update()

    def setShapes(self):
        if self._shapes_set or not self._shapes:
            return

        self._childBoundsCache = None
        # Batch process all shapes
        for item in self._shapes:
            # setFlags replaces all flags, so ItemIsSelectable is already
            # cleared by this single call.
            item.setFlags(QGraphicsItem.ItemStacksBehindParent)
            layer = getattr(item, "layer", None)
            if layer is not None and getattr(layer, "visible", True) is False:
                item.setVisible(False)
            item.setParentItem(self)

        self._shapes_set = True

    def removeShapes(self):
        self._deferredLoader = None
        self.prepareGeometryChange()
        self._childBoundsCache = None
        scene = self.scene()
        for item in itertools.chain(self._shapes, self._arrayShapes):
            item.setParentItem(None)
            if scene is not None:
                scene.removeItem(item)
        self._shapes = []
        self._arrayShapes = []
        self._shapes_set = False
        self._arrayRealized = False

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._libraryName}, {self._cellName}, {self._viewName}, {self._instanceName})"


    def _childrenBounds(self) -> QRectF:
        # Children are static after construction, so the union of their bounds
        # can be computed once and reused by boundingRect/paint/start.
        if self._childBoundsCache is None:
            bounds = self.childrenBoundingRect()
            if not self._arrayRealized and self._rows * self._cols > 1:
                # Array clones are not yet materialised (or cannot be without
                # a scene): extend the base-element bounds over the mosaic
                # extent so hit tests and the encoder's saved bbox stay right.
                bounds = bounds.united(bounds.translated(
                    (self._cols - 1) * self._colPitch,
                    (self._rows - 1) * self._rowPitch))
            self._childBoundsCache = bounds
        return self._childBoundsCache

    def boundingRect(self) -> QRectF:
        return self._childrenBounds().adjusted(-2, -2, 2, 2)

    def hierDepth(self) -> int:
        """Hierarchy depth: a top-level instance is 1; each layoutInstance
        ancestor (layoutPcell included) adds one. Other parent kinds such as
        layoutGroup do not count."""
        depth = 1
        parent = self.parentItem()
        while parent is not None:
            if isinstance(parent, layoutInstance):
                depth += 1
            parent = parent.parentItem()
        return depth

    @classmethod
    def _collapsedLabelFont(cls):
        if cls._labelFont is None:
            cls._labelFont = QFont()
            cls._labelFontMetrics = QFontMetricsF(cls._labelFont)
        return cls._labelFont, cls._labelFontMetrics

    def _paintCollapsedLabel(self, painter, rect: QRectF) -> None:
        """Draw 'instName cellName' centred inside the collapsed bbox, scaled
        to fit and skipped when the on-screen glyphs would be unreadable."""
        text = f"{self._instanceName} {self._cellName}"
        font, metrics = self._collapsedLabelFont()
        textWidth = metrics.horizontalAdvance(text)
        textHeight = metrics.height()
        if textWidth <= 0 or textHeight <= 0 or rect.isEmpty():
            return
        scale = min(rect.width() / (textWidth + 8.0),
                    rect.height() * 0.6 / textHeight)
        viewScale = painter.worldTransform().m11()
        if scale <= 0 or scale * textHeight * viewScale < 6:
            return
        painter.save()
        painter.setFont(font)
        painter.setPen(QColor(200, 200, 200))
        painter.translate(rect.center())
        # Cancel the instance flip so the label stays readable: a mirror
        # about the same centre composed with itself is the identity.
        flipX, flipY = self._flipTuple
        if flipX != 1 or flipY != 1:
            painter.scale(flipX, flipY)
        painter.scale(scale, scale)
        painter.drawText(
            QRectF(-textWidth / 2, -textHeight / 2, textWidth, textHeight),
            Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()

    def paint(self, painter, option, widget) -> None:
        lod = QStyleOptionGraphicsItem.levelOfDetailFromTransform(
            painter.worldTransform()
        )
        scene = self.scene()
        displayLevel = (
            getattr(scene, "displayLevel", _DEFAULT_DISPLAY_LEVEL)
            if scene is not None
            else _DEFAULT_DISPLAY_LEVEL
        )
        collapsed = (
            lod < layoutInstance._lodThreshold
            or self._userCollapsed
            or self.hierDepth() > displayLevel
        )

        if collapsed:
            # --- Collapsed: hide children, draw a labelled bounding rect ---
            # _ensureShapes() is deliberately not called, so deferred
            # (bbox-only) instances are never realised.
            if not self._childrenHidden:
                for child in self.childItems():
                    child.setVisible(False)
                self._childrenHidden = True

            rect = self._childrenBounds()
            painter.setPen(QPen(QColor(150, 150, 150), 0))
            painter.setBrush(QColor(100, 100, 100, 60))
            painter.drawRect(rect)
            self._paintCollapsedLabel(painter, rect)

            if option.state & QStyle.State_Selected:
                painter.setPen(self._selectedPen)
                painter.setBrush(Qt.NoBrush)
                painter.drawRect(rect)
        else:
            # --- Full-detail mode: realise deferred children, ensure visible ---
            self._ensureShapes()
            if self._childrenHidden:
                for child in self.childItems():
                    if hasattr(child, "layer") and hasattr(child.layer, "visible"):
                        child.setVisible(child.layer.visible)
                    else:
                        child.setVisible(True)
                self._childrenHidden = False

            painter.setRenderHint(QPainter.NonCosmeticBrushPatterns)
            if option.state & QStyle.State_Selected:
                painter.setPen(self._selectedPen)
                rect = self._childrenBounds()
                painter.drawRect(rect)

    def sceneEvent(self, event):
        """
        Do not propagate event if shape needs to keep still.
        """
        scene = self.scene()
        if scene is None:
            return False
        if not (
                scene.selectModes.selectInstance
                or scene.selectModes.selectAll
        ):
            return False
        else:
            super().sceneEvent(event)
            return True

    @property
    def libraryName(self):
        return self._libraryName

    @libraryName.setter
    def libraryName(self, value):
        self._libraryName = value

    @property
    def cellName(self):
        return self._cellName

    @cellName.setter
    def cellName(self, value: str):
        self._cellName = value

    @property
    def viewName(self):
        return self._viewName

    @viewName.setter
    def viewName(self, value: str):
        self._viewName = value

    @property
    def instanceName(self):
        return self._instanceName

    @instanceName.setter
    def instanceName(self, value: str):
        assert isinstance(value, str)
        self._instanceName = value

    @property
    def shapes(self):
        self._ensureShapes()
        return self._shapes

    @shapes.setter
    def shapes(self, value: list[layoutShape]):
        self.removeShapes()
        self._shapes = value
        self.setShapes()

    @property
    def start(self):
        if self._start is None:
            self._start = self._childrenBounds().bottomLeft()
        return self._start.toPoint()

    @property
    def counter(self):
        return self._counter

    @counter.setter
    def counter(self, value: int):
        if isinstance(value, int):
            self._counter = value

    @property
    def userCollapsed(self) -> bool:
        """Session-only override: draw this instance as a labelled bbox."""
        return self._userCollapsed

    @userCollapsed.setter
    def userCollapsed(self, value: bool):
        self._userCollapsed = bool(value)
        self.update()

    @property
    def rows(self) -> int:
        return self._rows

    @property
    def cols(self) -> int:
        return self._cols

    @property
    def rowPitch(self) -> float:
        return self._rowPitch

    @property
    def colPitch(self) -> float:
        return self._colPitch

    @property
    def arrayShapes(self) -> list:
        """Realized array-element clones (elements other than (0,0)).

        Display/export materialization only -- the base ``shapes`` hold the
        (0,0) element's geometry and these clones carry pitch offsets, so
        flattening emits both sets while a hierarchical AREF export uses
        only ``shapes`` plus the repetition parameters."""
        self._ensureArray()
        return self._arrayShapes

    def addShape(self, shape: layoutShape):
        self._ensureShapes()
        self._childBoundsCache = None
        self._shapes.append(shape)
        shape.setParentItem(self)


class layoutPcell(layoutInstance):
    def __init__(self, shapes: list):
        super().__init__(shapes)

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._libraryName}, {self._cellName}, {self._viewName}, {self._instanceName})"


class layoutLine(layoutShape):
    def __init__(
            self,
            draftLine: QLineF,
            width: float = 1,
            mode: int = 0,
    ):
        """
        Initialize the TickLine object.

        Args:
            draftLine (QLineF): The draft line.
            width (float): The width of the line.
            mode (int, optional): The mode. Defaults to 0.
        """
        super().__init__()

        self._draftLine = draftLine
        self._width: int = width
        self._mode = mode
        self._angle = 0
        self._rect = QRect(0, 0, 0, 0)
        penColour = QColor(255, 40, 40)
        self._pen = QPen(penColour, self._width, Qt.SolidLine)
        self._pen.setCosmetic(True)
        self._selectedPen = QPen(Qt.red, self._width + 1, Qt.SolidLine)
        self._selectedPen.setCosmetic(False)
        self._determineAngle(self._draftLine.angle())
        self.setZValue(999)

    def __repr__(self) -> str:
        return f"layoutLine({self._draftLine}, {self._width}, {self._mode})"

    def _determineAngle(self, angle: float):
        match self._mode:
            case 0:  # manhattan
                self._createManhattanLine(angle)
            case 1:  # diagonal
                self._createDiagonalLine(angle)
            case 2:
                self._createAnyAngleLine(angle)
        self._draftLine.setAngle(0)
        self.setTransformOriginPoint(self.draftLine.p1())
        self.setRotation(-self._angle)

    def _createManhattanLine(self, angle):
        if 0 <= angle <= 45 or 360 > angle > 315:
            self._angle = 0
        elif 45 < angle <= 135:
            self._angle = 90
        elif 135 < angle <= 225:
            self._angle = 180
        elif 225 < angle <= 315:
            self._angle = 270

    def _createDiagonalLine(self, angle):
        if 0 <= angle <= 22.5 or 360 > angle > 337.5:
            self._angle = 0
        elif 22.5 < angle <= 67.5:
            self._angle = 45
        elif 67.5 < angle <= 112.5:
            self._angle = 90
        elif 112.5 < angle <= 157.5:
            self._angle = 135
        elif 157.5 < angle <= 202.5:
            self._angle = 180
        elif 202.5 < angle <= 247.5:
            self._angle = 225
        elif 247.5 < angle <= 292.5:
            self._angle = 270
        elif 292.5 < angle <= 337.5:
            self._angle = 315

    def _createAnyAngleLine(self, angle):
        self._angle = angle

    def boundingRect(self) -> QRectF:
        half_w = self._width // 2 + 2
        return (
            QRectF(self._draftLine.p1(), self._draftLine.p2())
            .normalized()
            .adjusted(-half_w, -half_w, half_w, half_w)
        )

    def paint(self, painter, option, widget=None) -> None:
        if self.isSelected():
            painter.setPen(self._selectedPen)
            painter.drawRect(self.boundingRect())
        else:
            painter.setPen(self._pen)
        painter.drawLine(self._draftLine)

    @property
    def draftLine(self):
        return self._draftLine

    @draftLine.setter
    def draftLine(self, line: QLineF):
        self.prepareGeometryChange()
        self._draftLine = line
        angle = self._draftLine.angle()
        self._determineAngle(angle)

    @property
    def angle(self) -> float:
        return self._angle

    @property
    def width(self):
        return self._width

    @width.setter
    def width(self, width: float):
        self._width = width

    @property
    def mode(self):
        return self._mode

    @mode.setter
    def mode(self, value: int):
        self._mode = value

    @property
    def sceneEndPoints(self):
        return [
            self.mapToScene(self._draftLine.p1()).toPoint(),
            self.mapToScene(self._draftLine.p2()).toPoint(),
        ]


# "layer", "name", "mode", "width", "startExtend", "endExtend"


class layoutPath(layoutShape):
    def __init__(
            self,
            draftLine: QLineF,
            layer: ddef.layLayer,
            width: float = 1.0,
            startExtend: int = 0,
            endExtend: int = 0,
            mode: int = 0,
    ):
        """
        Initialize the class instance.

        Args:
            draftLine (QLineF): The draft line.
            layer (ddef.layLayer): The layer.
            width (float, optional): The width. Defaults to 1.0.
            startExtend (int, optional): The start extend. Defaults to 0.
            endExtend (int, optional): The end extend. Defaults to 0.
            mode (int, optional): The mode. Defaults to 0.
        """
        super().__init__()
        self._draftLine = draftLine
        self._startExtend = startExtend
        self._endExtend = endExtend
        self._width = width
        self._layer = layer
        self._mode = mode
        self._name = ""
        self._stretch = False
        self._stretchSide = None
        self._anchorScene = None
        self._stretchDragged = False
        self._definePensBrushes(self._layer)
        self._rect = QRectF(0, 0, 0, 0)
        self._angle = 0
        self._rectCorners(self._draftLine.angle())
        self.setZValue(self._layer.z)

    def __repr__(self) -> str:
        return (
            f"layoutPath({self._draftLine}, {self._layer}, "
            f"{self._width}, {self._startExtend}, {self._endExtend}, {self._mode})"
        )

    def _rectCorners(self, angle: float, snapEndPoint: bool = False, snapGrid: bool = True):
        match self._mode:
            case 0:  # manhattan
                self._createManhattanPath(angle)
            case 1:  # diagonal
                self._createDiagonalPath(angle)
            case 2:
                self._createAnyAnglePath(angle)
            case 3:
                self._createHorizontalPath(angle)
            case 4:
                self._createVerticalPath(angle)
        if snapEndPoint:
            self._snapEndPoint(snapGrid)
        self._draftLine.setAngle(0)
        self._rect = self._extractRect()
        self.setTransformOriginPoint(self.draftLine.p1())
        self.setRotation(-self._angle)

    def _snapEndPoint(self, snapGrid: bool = True) -> None:
        """
        Project the draft line end point onto the constrained direction and
        snap its length so that the effective path end point lies on the
        snap grid.
        """
        if self._mode == 2:  # any angle: end point is already snapped
            return
        p1 = self._draftLine.p1()
        direction = QLineF(p1, p1 + QPointF(1.0, 0.0))
        direction.setAngle(self._angle)
        unit = direction.p2() - direction.p1()
        length = max(0.0, QPointF.dotProduct(self._draftLine.p2() - p1, unit))
        scene = self.scene()
        grid = getattr(scene, "snapGrid", 0)
        if snapGrid and grid:
            step = grid / max(abs(unit.x()), abs(unit.y()))
            length = round(length / step) * step
        self._draftLine.setP2(p1 + unit * length)

    def _createManhattanPath(self, angle: float) -> None:
        """
        Creates a Manhattan path based on the given angle.

        :param angle: The angle in degrees.
        :type angle: float

        :return: None
        """
        self._angle = 90 * math.floor(((angle + 45) % 360) / 90)

    def _createDiagonalPath(self, angle: float) -> None:
        """
        Creates a manhattan or diagonal path based on the given angle.
        Parameters:
            angle (float): The angle in degrees.
        Returns:
            None
        """
        self._angle = 45 * math.floor(((angle + 22.5) % 360) / 45)

    def _createAnyAnglePath(self, angle: float) -> None:
        self._angle = angle

    def _createHorizontalPath(self, angle: float) -> None:
        self._angle = 180 * math.floor(((angle + 90) % 360) / 180)

    def _createVerticalPath(self, angle: float) -> None:
        angle = angle % 360
        if 0 <= angle < 180:
            self._angle = 90
        else:
            self._angle = 270

    def _extractRect(self):
        direction = self._draftLine.p2() - self._draftLine.p1()
        if direction == QPoint(0, 0):  # when the mouse pressed first time
            rect = (
                QRectF(self._draftLine.p1(), self._draftLine.p2())
                .adjusted(-2, -2, 2, 2)
                .normalized()
            )
        else:
            direction /= direction.manhattanLength()
            perpendicular = QPointF(-direction.y(), direction.x())
            point1 = (
                    self._draftLine.p1()
                    + perpendicular * self._width * 0.5
                    - direction * self._startExtend
            ).toPoint()
            point2 = (
                    self._draftLine.p2()
                    - perpendicular * self._width * 0.5
                    + direction * self._endExtend
            ).toPoint()
            rect = QRectF(point1, point2).normalized()
        return rect

    def paint(self, painter, option, widget) -> None:
        # Get scale once and cache it
        scale = self.scene().views()[0].transform().m11()
        if self.isSelected():
            if self._stretchActive():
                painter.setPen(self._stretchPen)
                self._updateTransformedBrush(self._stretchBrush, scale)
            else:
                painter.setPen(self._selectedPen)
                self._updateTransformedBrush(self._selectedBrush, scale)
        else:
            painter.setPen(self._pen)
            self._updateTransformedBrush(self._brush, scale)
        painter.setBrush(self._transformedBrush)
        painter.drawLine(self._draftLine)
        painter.drawRect(self._rect)
        if self._stretchActive():
            # Endpoint grips show where a press will grab the path.
            gripRadius = 4.0 / scale
            painter.drawEllipse(self._draftLine.p1(), gripRadius, gripRadius)
            painter.drawEllipse(self._draftLine.p2(), gripRadius, gripRadius)

    def boundingRect(self) -> QRectF:
        return self._rect.adjusted(-2, -2, 2, 2)

    @property
    def draftLine(self):
        return self._draftLine

    @draftLine.setter
    def draftLine(self, line: QLineF):
        self.prepareGeometryChange()
        self._draftLine = line
        angle = self._draftLine.angle()
        self._rectCorners(angle, snapEndPoint=True)

    @property
    def width(self):
        return self._width

    @width.setter
    def width(self, width: float):
        self._width = width
        self.prepareGeometryChange()
        self._rectCorners(self._angle)

    @property
    def mode(self):
        return self._mode

    @mode.setter
    def mode(self, value: int):
        self.prepareGeometryChange()
        self._mode = value
        self._rectCorners(self._angle)

    @property
    def stretchSide(self):
        return self._stretchSide

    @stretchSide.setter
    def stretchSide(self, value: str):
        self.prepareGeometryChange()
        self._stretchSide = value

    @property
    def name(self) -> str:
        return self._name

    @name.setter
    def name(self, value: str):
        self._name = value

    @property
    def startExtend(self) -> int:
        return self._startExtend

    @startExtend.setter
    def startExtend(self, value):
        self.prepareGeometryChange()
        self._startExtend = int(value)
        self._rect = self._extractRect()

    @property
    def endExtend(self) -> int:
        return self._endExtend

    @endExtend.setter
    def endExtend(self, value):
        self.prepareGeometryChange()
        self._endExtend = int(value)
        self._rect = self._extractRect()

    @property
    def angle(self) -> float:
        return self._angle

    @angle.setter
    def angle(self, value: float):
        self._angle = value
        self.prepareGeometryChange()
        self._rect = self._extractRect()
        self.setTransformOriginPoint(self.draftLine.p1())
        self.setRotation(-self._angle)

    @property
    def layer(self):
        return self._layer

    @layer.setter
    def layer(self, layer: ddef.layLayer):
        self.prepareGeometryChange()
        self._layer = layer

    @property
    def sceneEndPoints(self):
        return [
            self.mapToScene(self._draftLine.p1()).toPoint(),
            self.mapToScene(self._draftLine.p2()).toPoint(),
        ]

    def captureGeometry(self):
        return (
            QLineF(self._draftLine),
            self._angle,
            self._startExtend,
            self._endExtend,
        )

    def restoreGeometry(self, state):
        line, angle, startExtend, endExtend = state
        self.prepareGeometryChange()
        self._draftLine = QLineF(line)
        self._angle = angle
        self._startExtend = startExtend
        self._endExtend = endExtend
        self._rect = self._extractRect()
        self.setTransformOriginPoint(self._draftLine.p1())
        self.setRotation(-self._angle)
        self.update()

    def _nearestStretchEnd(self, scenePos: QPointF):
        """Return the grabbed side and the opposite (anchor) end, scene coords."""
        p1Scene, p2Scene = self.sceneEndPoints
        if (
                QLineF(scenePos, p1Scene).length()
                <= QLineF(scenePos, p2Scene).length()
        ):
            return "p1", QPointF(p2Scene)
        return "p2", QPointF(p1Scene)

    def _stretchToScenePoint(self, targetScene: QPointF, snapGrid: bool = True) -> None:
        """Rebuild the path so the moving end tracks targetScene.

        The stored draft line is expressed in the scene frame translated by
        pos() (anchor at p1) so the mode angle quantization and the encoder's
        pos + draftLine convention stay correct even for moved items.
        """
        self.prepareGeometryChange()
        self._draftLine = QLineF(
            self._anchorScene - self.pos(), QPointF(targetScene) - self.pos()
        )
        self._rectCorners(
            self._draftLine.angle(), snapEndPoint=True, snapGrid=snapGrid
        )

    def _restoreStretchOrientation(self) -> None:
        """Re-anchor after a p1-side drag so the grabbed end is dfl1 again.

        During a p1 stretch the line is anchored at the fixed end so it stays
        put; on release the line is rebuilt grabbed-end-first, keeping
        startExtend/endExtend attached to their original physical ends.
        """
        grabbedScene = self.sceneEndPoints[1]
        self.prepareGeometryChange()
        self._draftLine = QLineF(
            QPointF(grabbedScene) - self.pos(), self._anchorScene - self.pos()
        )
        self._rectCorners(
            self._draftLine.angle(), snapEndPoint=True, snapGrid=False
        )

    def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mousePressEvent(event)
        if self._layer.selectable and self._stretchActive():
            self.setFlag(QGraphicsItem.ItemIsMovable, False)
            self._stretchOldGeometry = self.captureGeometry()
            self._stretchDragged = False
            # Any press on an armed path grabs the nearer endpoint.
            self._stretchSide, self._anchorScene = self._nearestStretchEnd(
                event.scenePos()
            )
            self.setCursor(Qt.SizeAllCursor)

    def mouseMoveEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        if self._stretch and self._stretchSide:
            scene = self.scene()
            scenePos = event.scenePos()
            if scene is not None and hasattr(scene, "snapToGrid"):
                targetScene = QPointF(scene.snapToGrid(scenePos.toPoint()))
            else:
                targetScene = QPointF(scenePos)
            snapGrid = True
            if scene is not None and hasattr(scene, "snapToClosestEdge"):
                snapped = scene.snapToClosestEdge(scenePos, exclude=self)
                if snapped != scenePos:
                    targetScene = QPointF(snapped)
                    snapGrid = False  # keep the exact edge position
            self._stretchToScenePoint(targetScene, snapGrid)
            self._stretchDragged = True
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mouseReleaseEvent(event)
        if self._stretch and self._stretchSide is not None:
            if self._stretchSide == "p1" and self._stretchDragged:
                self._restoreStretchOrientation()
            self._pushStretchUndo()
            self._stretchSide = None
            self._anchorScene = None
            self._stretchDragged = False
            self.setCursor(Qt.ArrowCursor)


class layoutRuler(layoutShape):
    """Two-point measurement annotation with zoom-adaptive ticks.

    The item stores its true endpoints and carries no item rotation of its
    own: the angle constraint is folded into the endpoints directly. Tick
    spacing, lengths and labels are computed inside ``paint()`` from the
    current view scale, so tick density adapts to the zoom level instead of
    cluttering the display. Distances are reported in layout units (µm) and
    are always non-negative regardless of draw direction.
    """

    # Screen-pixel targets for the adaptive tick layout.
    _MAJOR_TICK_PX = 70.0   # target on-screen spacing of major ticks
    _MINOR_TICK_PX = 10.0   # minor ticks hidden below this on-screen spacing
    _LABEL_GAP_PX = 12.0    # min on-screen gap between consecutive labels
    _MIN_RULER_LABEL_PX = 24.0  # no labels when the ruler is shorter on screen
    _MINOR_LEN_PX = 6.0
    _MAJOR_LEN_PX = 10.0
    _END_LEN_PX = 14.0
    _HIT_PX = 6.0           # half-width of the click hit margin

    def __init__(
            self,
            draftLine: QLineF,
            width: float,
            tickFont: QFont,
            mode: int = 0,
    ):
        super().__init__()
        self._width = width
        self._mode = int(mode)
        self._tickFont = tickFont if isinstance(tickFont, QFont) else QFont()
        penColour = QColor(255, 255, 40)
        self._pen = QPen(penColour, self._width, Qt.SolidLine)
        self._pen.setCosmetic(True)
        self._selectedPen = QPen(Qt.red, self._width + 1, Qt.SolidLine)
        self._selectedPen.setCosmetic(True)
        self._fm = QFontMetrics(self._tickFont)
        self._fontHeight = self._fm.boundingRect("0").height()
        self._fontWidth = self._fm.boundingRect("0.000").width()
        self._draftLine = QLineF(draftLine)
        self._applyConstraint()
        # Ticks and labels render at fixed screen sizes, so their scene-space
        # footprint grows as the view zooms out. The bounding margin and hit
        # path track the last painted scale; paint() recomputes both when the
        # zoom drifts >10%. The footprint stays bounded because labels are
        # suppressed entirely once the ruler shrinks below
        # _MIN_RULER_LABEL_PX on screen.
        self._lastBoundingScale = 1.0
        self._boundingRect = QRectF()
        self._shapePath = QPainterPath()
        self._updateBoundingRect()
        # Endpoint stretch state (stretch mode S).
        self._stretchSide = None
        self._anchorScene = None
        self._stretchDragged = False
        # Paint output is zoom-dependent; device-coordinate caching would
        # serve stale tick geometry after zoom changes.
        self.setCacheMode(QGraphicsItem.NoCache)
        self.setZValue(999)

    def __repr__(self) -> str:
        return (
            f"layoutRuler({self._draftLine}, {self._width}, "
            f"{self._tickFont}, {self._mode})"
        )

    def _constrainedEnd(self, anchor: QPointF, target: QPointF) -> QPointF:
        """Return ``target`` snapped to the mode's angle constraint, measured
        relative to ``anchor``. Symmetric: works for either endpoint."""
        dx = target.x() - anchor.x()
        dy = target.y() - anchor.y()
        if self._mode == 0:  # orthogonal: keep the dominant axis
            if abs(dx) >= abs(dy):
                return QPointF(target.x(), anchor.y())
            return QPointF(anchor.x(), target.y())
        if self._mode == 1:  # diagonal: snap to the nearest 45-degree step
            length = math.hypot(dx, dy)
            if length <= 0:
                return QPointF(target)
            # QLineF.angle() is counterclockwise from +x with +y measured up,
            # i.e. atan2(-dy, dx); reconstruct with the same convention.
            angle = math.atan2(-dy, dx)
            snapped = round(angle / (math.pi / 4)) * (math.pi / 4)
            return anchor + QPointF(
                length * math.cos(snapped), -length * math.sin(snapped))
        return QPointF(target)

    def _applyConstraint(self) -> None:
        self._draftLine.setP2(
            self._constrainedEnd(self._draftLine.p1(), self._draftLine.p2()))

    @staticmethod
    def _closestPointOnSegment(p, a, b) -> QPointF:
        pF = QPointF(p)
        aF = QPointF(a)
        bF = QPointF(b)
        ab = bF - aF
        abLenSq = ab.x() * ab.x() + ab.y() * ab.y()
        if abLenSq == 0:
            return QPointF(aF)
        ap = pF - aF
        t = (ap.x() * ab.x() + ap.y() * ab.y()) / abLenSq
        t = max(0.0, min(1.0, t))
        return aF + ab * t

    @staticmethod
    def _extractItemEdges(item) -> List[Tuple[QPointF, QPointF]]:
        edges = []
        transform = item.sceneTransform()
        if hasattr(item, "rect") and isinstance(item.rect, (QRectF, QRect)):
            r = QRectF(item.rect)
            poly = transform.map(r)
            n = poly.count()
            # Closed polygons have last point == first; skip duplicate
            if n > 1 and poly.at(0) == poly.at(n - 1):
                n -= 1
            pts = [QPointF(poly.at(i)) for i in range(n)]
            for i in range(n):
                edges.append((pts[i], pts[(i + 1) % n]))
        elif hasattr(item, "points") and isinstance(item.points, list) and item.points:
            pts = [transform.map(QPointF(p)) for p in item.points]
            n = len(pts)
            if n >= 2:
                for i in range(n):
                    edges.append((pts[i], pts[(i + 1) % n]))
        elif hasattr(item, "sceneEndPoints") and len(item.sceneEndPoints) == 2:
            p1, p2 = QPointF(item.sceneEndPoints[0]), QPointF(item.sceneEndPoints[1])
            edges.append((p1, p2))
        else:
            br = item.boundingRect()
            if not br.isEmpty():
                poly = transform.map(br)
                n = poly.count()
                if n > 1 and poly.at(0) == poly.at(n - 1):
                    n -= 1
                pts = [QPointF(poly.at(i)) for i in range(n)]
                for i in range(n):
                    edges.append((pts[i], pts[(i + 1) % n]))
        return edges

    def snapPointToClosestEdge(self, point, maxDistance: float = 50.0) -> QPointF:
        pointF = QPointF(point)
        scene = self.scene()
        if scene is None:
            return pointF
        searchRect = QRectF(
            pointF.x() - maxDistance,
            pointF.y() - maxDistance,
            2 * maxDistance,
            2 * maxDistance,
        )
        items = scene.items(searchRect)
        bestDist = maxDistance
        closestPoint = pointF
        for item in items:
            if item is self or isinstance(item, layoutRuler) or getattr(item, "drcError", False):
                continue
            edges = self._extractItemEdges(item)
            for p1, p2 in edges:
                ptOnEdge = self._closestPointOnSegment(pointF, p1, p2)
                dist = QLineF(pointF, ptOnEdge).length()
                if dist < bestDist:
                    bestDist = dist
                    closestPoint = ptOnEdge
        return closestPoint

    @staticmethod
    def _getNiceStep(rawStep: float) -> float:
        if rawStep <= 0:
            return 1.0
        exponent = math.floor(math.log10(rawStep))
        fraction = rawStep / (10 ** exponent)
        if fraction < 1.5:
            niceFraction = 1.0
        elif fraction < 3.5:
            niceFraction = 2.0
        elif fraction < 7.5:
            niceFraction = 5.0
        else:
            niceFraction = 10.0
        return niceFraction * (10 ** exponent)

    def _lengthToLayoutUnits(self, length: float) -> float:
        """Convert a scalar length in scene units to layout units.

        Uses the scene's ``toLayoutDistance`` when the ruler is already part of a
        scene, otherwise falls back to the process dbu (e.g. before the item
        joins a scene).
        """
        scene = self.scene()
        if scene is not None and hasattr(scene, "toLayoutDistance"):
            return scene.toLayoutDistance(length)
        return length / getProcessDBU()

    def _tickSpacing(self, scale: float) -> Tuple[float, float]:
        """(major_step, minor_step) in scene units for the given view scale.

        Steps are picked from a 1-2-5 ladder in layout units so labels land
        on round values; minor ticks (major/5) are dropped entirely once they
        would render closer than ``_MINOR_TICK_PX`` on screen.
        """
        dbu = getProcessDBU()
        pxPerUm = max(scale, 1e-9) * dbu
        majorUm = self._getNiceStep(self._MAJOR_TICK_PX / pxPerUm)
        majorScene = majorUm * dbu
        minorScene = majorScene / 5.0
        if minorScene * scale < self._MINOR_TICK_PX:
            minorScene = 0.0
        return majorScene, minorScene

    def _tickMarks(
            self, scale: float, distMin: float = 0.0,
            distMax: Optional[float] = None,
    ) -> List[Tuple[float, bool, str]]:
        """[(distance_along, is_major, label)] for the given view scale.

        Labels carry the cumulative distance from p1 in layout units; the
        last mark is always the total length at p2. Intermediate major labels
        are blanked when they would crowd the end label. ``distMin``/
        ``distMax`` limit generation to a sub-range of the segment (paint
        uses it to clip work to the exposed region).
        """
        length = self._draftLine.length()
        if length <= 0:
            return []
        if distMax is None:
            distMax = length
        majorStep, minorStep = self._tickSpacing(scale)
        step = minorStep if minorStep > 0 else majorStep

        # Pass 1: tick distances (major/minor) inside the clipped range.
        marks = [(0.0, True)] if distMin <= 0 else []
        n = max(1, math.ceil(distMin / step - 1e-6))
        while n * step < min(length, distMax) - step * 1e-3:
            dist = n * step
            marks.append((dist, step == majorStep or n % 5 == 0))
            n += 1
        if distMax >= length:
            marks.append((length, True))

        # Pass 2: label stride. Labels render at a fixed screen size, so
        # only every Nth major tick carries text — N keeps consecutive
        # labels a label-extent plus a gap apart at the current zoom. The
        # widest label is estimated from a sample of majors (intermediate
        # labels like "4.995" are often wider than the end label "5"), and
        # the extent is measured along the ruler direction so steep rulers
        # account for label height rather than width.
        fmt = lambda d: f"{self._lengthToLayoutUnits(d):.4g}"
        majorDists = [d for d, isMajor in marks if isMajor]
        sample = majorDists[::max(1, len(majorDists) // 32)]
        widestPx = max(self._fm.horizontalAdvance(fmt(d)) for d in sample)
        unitDx = abs(self._draftLine.dx() / length)
        unitDy = abs(self._draftLine.dy() / length)
        labelPx = (unitDx * (widestPx + 4.0) + unitDy * self._fontHeight
                   + self._LABEL_GAP_PX)
        labelStep = majorStep * max(
            1, math.ceil(labelPx / (majorStep * scale)))
        labelsOn = length * scale >= self._MIN_RULER_LABEL_PX
        # The "0" and end labels are always at fixed positions, so suppress
        # the start label when it is within a label-extent of the end label.
        startLabelOn = length * scale >= labelPx

        return [
            (dist, isMajor,
             fmt(dist) if isMajor and labelsOn and (
                 (dist <= 0 and startLabelOn)
                 or dist >= length
                 or ((length - dist) >= 0.75 * labelStep
                     and abs(dist - round(dist / labelStep) * labelStep)
                     < 1e-6 * labelStep)) else "")
            for dist, isMajor in marks
        ]

    def _updateBoundingRect(self) -> None:
        """Refresh the cached bounding rect and hit path for the last painted
        view scale.

        Ticks and labels render at fixed screen sizes (inverse-scaled), so
        their scene-space footprint grows as the view zooms out. Recomputing
        the margin on every boundingRect() call made itemsBoundingRect()
        zoom-dependent; instead it is cached and refreshed from paint()
        whenever the scale drifts >10%.
        """
        scale = self._lastBoundingScale if self._lastBoundingScale > 0 else 1.0
        invScale = 1.0 / scale
        lineRect = QRectF(
            self._draftLine.p1(), self._draftLine.p2()).normalized()
        # Cover end caps, tick lengths, and the longest plausible label —
        # but only when labels are drawn at this scale. This keeps the
        # footprint bounded: labels render only when the ruler is at least
        # _MIN_RULER_LABEL_PX long on screen, so their scene-space extent
        # never exceeds ~O(ruler length).
        margin = self._END_LEN_PX * invScale + self._width
        if lineRect.width() + lineRect.height() > 0 and (
                self._draftLine.length() * scale
                >= self._MIN_RULER_LABEL_PX):
            margin += (self._fontWidth * 3 + self._fontHeight) * invScale
        self._boundingRect = lineRect.adjusted(-margin, -margin, margin, margin)
        hitMargin = self._HIT_PX * invScale + self._width
        self._shapePath = QPainterPath()
        self._shapePath.addRect(
            lineRect.adjusted(-hitMargin, -hitMargin, hitMargin, hitMargin))

    def boundingRect(self) -> QRectF:
        return self._boundingRect

    def shape(self) -> QPainterPath:
        # The default QGraphicsItem shape is the full boundingRect, which grows
        # unbounded at low zoom because the labels are inverse-scaled. Keep the
        # hit region tight (the segment plus a small margin) so the ruler does
        # not steal clicks from other items.
        return self._shapePath

    def paint(self, painter, option, widget=None) -> None:
        pen = self._selectedPen if self.isSelected() else self._pen
        painter.setPen(pen)
        painter.drawLine(self._draftLine)

        worldTransform = painter.worldTransform()
        scale = math.hypot(worldTransform.m11(), worldTransform.m12())
        if scale <= 0:
            scale = 1.0

        # Invalidate bounding rect when zoom changes significantly so Qt
        # repaints the full area (prevents label clipping at large zoom-outs).
        if abs(scale - self._lastBoundingScale) / max(scale, self._lastBoundingScale) > 0.1:
            self.prepareGeometryChange()
            self._lastBoundingScale = scale
            self._updateBoundingRect()

        p1 = self._draftLine.p1()
        p2 = self._draftLine.p2()
        length = self._draftLine.length()
        if length <= 0:
            return
        direction = QPointF(
            self._draftLine.dx() / length, self._draftLine.dy() / length)
        perpendicular = QPointF(-direction.y(), direction.x())
        # Ticks always extend to the visually "up/right" side of the line so
        # the display is identical for either draw direction.
        if perpendicular.y() > 0 or (
                perpendicular.y() == 0 and perpendicular.x() < 0):
            perpendicular = -perpendicular

        invScale = 1.0 / scale
        # Tick marks and labels keep a constant on-screen size at every zoom
        # level.
        tickLen = {False: self._MINOR_LEN_PX / scale,
                   True: self._MAJOR_LEN_PX / scale}
        endLen = self._END_LEN_PX / scale

        # Endpoint caps straddle the line.
        for endPt in (p1, p2):
            capHalf = perpendicular * (endLen * 0.5)
            painter.drawLine(QLineF(endPt - capHalf, endPt + capHalf))

        painter.setFont(self._tickFont)
        # Clip tick work to the exposed region: project its corners onto the
        # ruler direction and only emit marks inside that range (plus a label
        # margin, since text extends past its anchor tick).
        exposed = getattr(option, "exposedRect", None)
        if exposed is None or exposed.isNull():
            exposed = self._boundingRect
        projs = [QPointF.dotProduct(QPointF(corner) - p1, direction)
                 for corner in (exposed.topLeft(), exposed.topRight(),
                                exposed.bottomLeft(), exposed.bottomRight())]
        labelPad = (self._fontWidth * 3 + self._fontHeight) * invScale
        marks = self._tickMarks(
            scale, min(projs) - labelPad, max(projs) + labelPad)
        # Labels are drawn horizontally (screen-aligned) at the tick tip;
        # when the ruler points left the last label is right-aligned so it
        # clears the line instead of overlapping it.
        pointsLeft = direction.x() < -1e-9
        for dist, isMajor, label in marks:
            tickPos = p1 + direction * dist
            isEnd = dist <= 0 or dist >= length
            if not isEnd:
                painter.drawLine(QLineF(
                    tickPos, tickPos + perpendicular * tickLen[isMajor]))
            if label:
                tickHalf = endLen * 0.5 if isEnd else tickLen[isMajor]
                tip = tickPos + perpendicular * tickHalf
                painter.save()
                painter.translate(tip)
                painter.scale(invScale, invScale)
                offsetX = 4.0
                if pointsLeft and dist >= length:
                    offsetX = -4.0 - self._fm.horizontalAdvance(label)
                painter.drawText(QPointF(offsetX, -self._fontHeight * 0.2),
                                 label)
                painter.restore()

        if self.isSelected():
            # Endpoint handles cue the stretch affordance.
            handleHalf = 2.5 / scale
            for endPt in (p1, p2):
                painter.drawRect(QRectF(
                    endPt.x() - handleHalf, endPt.y() - handleHalf,
                    2 * handleHalf, 2 * handleHalf))

    @property
    def draftLine(self):
        return self._draftLine

    @draftLine.setter
    def draftLine(self, line: QLineF):
        self.prepareGeometryChange()
        self._draftLine = QLineF(line)
        self._applyConstraint()
        self._updateBoundingRect()

    @property
    def width(self):
        return self._width

    @width.setter
    def width(self, width: float):
        self._width = width
        self._pen.setWidthF(width)
        self._selectedPen.setWidthF(width + 1)

    @property
    def mode(self):
        return self._mode

    @mode.setter
    def mode(self, value: int):
        self.prepareGeometryChange()
        self._mode = int(value)
        # Re-apply the angle constraint to the current draft end-point —
        # it already tracks the last mouse position during a draw.
        if getattr(self, "_draftLine", None) is not None:
            self._applyConstraint()
            self._updateBoundingRect()

    @property
    def tickFont(self):
        return self._tickFont

    @property
    def sceneEndPoints(self):
        return [self.mapToScene(self._draftLine.p1()),
                self.mapToScene(self._draftLine.p2())]

    def captureGeometry(self):
        return (QLineF(self._draftLine), self._mode)

    def restoreGeometry(self, state):
        line, mode = state
        self.prepareGeometryChange()
        self._draftLine = QLineF(line)
        self._mode = mode
        self._updateBoundingRect()
        self.update()

    def _nearestStretchEnd(self, scenePos: QPointF):
        """Return the grabbed side and the opposite (anchor) end, scene coords."""
        p1Scene, p2Scene = self.sceneEndPoints
        if (QLineF(scenePos, p1Scene).length()
                <= QLineF(scenePos, p2Scene).length()):
            return "p1", QPointF(p2Scene)
        return "p2", QPointF(p1Scene)

    def _stretchToScenePoint(self, targetScene: QPointF) -> None:
        """Re-anchor the grabbed end, keeping the stored endpoints in the
        scene frame translated by pos() (same convention as layoutPath)."""
        anchorLocal = self._anchorScene - self.pos()
        targetLocal = QPointF(targetScene) - self.pos()
        constrained = self._constrainedEnd(anchorLocal, targetLocal)
        self.prepareGeometryChange()
        if self._stretchSide == "p1":
            self._draftLine = QLineF(constrained, anchorLocal)
        else:
            self._draftLine = QLineF(anchorLocal, constrained)
        self._updateBoundingRect()

    def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mousePressEvent(event)
        if self._stretchActive():
            self.setFlag(QGraphicsItem.ItemIsMovable, False)
            self._stretchOldGeometry = self.captureGeometry()
            self._stretchDragged = False
            # Any press on an armed ruler grabs the nearer endpoint.
            self._stretchSide, self._anchorScene = self._nearestStretchEnd(
                event.scenePos())
            self.setCursor(Qt.SizeAllCursor)

    def mouseMoveEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        if self._stretch and self._stretchSide:
            scene = self.scene()
            scenePos = event.scenePos()
            targetScene = QPointF(scenePos)
            if scene is not None and hasattr(scene, "snapToGrid"):
                targetScene = QPointF(scene.snapToGrid(scenePos.toPoint()))
            if (scene is not None
                    and getattr(scene, "rulerSnapToEdge", True)
                    and hasattr(scene, "snapToClosestEdge")):
                snapped = scene.snapToClosestEdge(scenePos, exclude=self)
                if snapped != scenePos:
                    targetScene = QPointF(snapped)
            self._stretchToScenePoint(targetScene)
            self._stretchDragged = True
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mouseReleaseEvent(event)
        if self._stretch and self._stretchSide is not None:
            self._pushStretchUndo()
            self._stretchSide = None
            self._anchorScene = None
            self._stretchDragged = False
            self.setCursor(Qt.ArrowCursor)


class layoutLabel(layoutShape):
    LABEL_ALIGNMENTS: ClassVar[list] = ["Left", "Center", "Right"]
    LABEL_ORIENTS: ClassVar[list] = ["R0", "R90", "R180", "R270", "MX", "MX90", "MY", "MY90"]
    LABEL_SCALE = 10
    # (family, style, pointSize) -> (template QFont, QFontMetrics). Labels copy
    # the template font (QFont is implicitly shared) so per-label setters can
    # still mutate without affecting the cache; metrics are read-only and
    # shared directly.
    _fontCache: ClassVar[dict] = {}

    def __init__(
            self,
            start: QPoint,
            labelText: str,
            fontFamily: str,
            fontStyle: str,
            fontHeight: str,
            labelAlign: str,
            labelOrient: str,
            layer: ddef.layLayer,
    ):
        super().__init__()
        self._start = start
        self._labelText = labelText
        self._fontFamily = fontFamily
        self._fontStyle = fontStyle
        self._fontHeight = fontHeight
        self._labelAlign = labelAlign
        self._labelOrient = labelOrient
        self._layer = layer
        self._placementMarkerVisible = False
        self._definePensBrushes(self._layer)
        templateFont, self._fm = layoutLabel._fontEntry(
            fontFamily, fontStyle, fontHeight
        )
        self._labelFont = QFont(templateFont)
        self._rect = self._fm.boundingRect(self._labelText)
        self.setOrient()
        self.setZValue(self._layer.z)

    @classmethod
    def _fontEntry(cls, fontFamily: str, fontStyle: str, fontHeight: str):
        """Shared (template QFont, QFontMetrics) for a label font spec."""
        fontKey = (fontFamily, fontStyle, int(float(fontHeight) * cls.LABEL_SCALE))
        fontEntry = cls._fontCache.get(fontKey)
        if fontEntry is None:
            templateFont = QFont(fontFamily)
            templateFont.setStyleName(fontStyle)
            templateFont.setKerning(False)
            templateFont.setPointSize(fontKey[2])
            fontEntry = (templateFont, QFontMetrics(templateFont))
            cls._fontCache[fontKey] = fontEntry
        return fontEntry

    def __repr__(self) -> str:
        return (
            f"layoutLabel({self._start}, {self._labelText}, {self._fontFamily}, "
            f"{self._fontStyle}, {self._fontHeight}, {self._labelAlign}, "
            f"{self._labelOrient}, {self._layer})"
        )

    def setOrient(self):
        self.setTransformOriginPoint(self.mapFromScene(self._start))
        if self._labelOrient == layoutLabel.LABEL_ORIENTS[0]:
            self.setRotation(0)
        elif self._labelOrient == layoutLabel.LABEL_ORIENTS[1]:
            self.setRotation(90)
        elif self._labelOrient == layoutLabel.LABEL_ORIENTS[2]:
            self.setRotation(180)
        elif self._labelOrient == layoutLabel.LABEL_ORIENTS[3]:
            self.setRotation(270)
        elif self._labelOrient == layoutLabel.LABEL_ORIENTS[4]:
            self.flipTuple = (-1, 1)
        elif self._labelOrient == layoutLabel.LABEL_ORIENTS[5]:
            self.flipTuple = (-1, 1)
            self.setRotation(90)
        elif self._labelOrient == layoutLabel.LABEL_ORIENTS[6]:
            self.flipTuple = (1, -1)
            self.setRotation(90)

    def boundingRect(self) -> QRectF:
        return (
            QRect(
                self._start.x(),
                self._start.y(),
                self._rect.width(),
                self._rect.height(),
            )
            .normalized()
            .adjusted(-8, -8, 8, 8)
        )

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        path.addRect(self.boundingRect())
        return path

    def paint(self, painter, option, widget) -> None:
        painter.setFont(self._labelFont)
        if self.isSelected():
            painter.setPen(self._selectedPen)
            painter.drawRect(self.boundingRect())
        else:
            painter.setPen(self._pen)
        if self._placementMarkerVisible:
            halfSize = 6.0 / (abs(painter.worldTransform().m11()) or 1.0)
            markerPen = QPen(QColor(255, 255, 0), 0)
            markerPen.setCosmetic(True)
            painter.save()
            painter.setPen(markerPen)
            painter.drawLine(
                QPointF(self._start.x() - halfSize, self._start.y()),
                QPointF(self._start.x() + halfSize, self._start.y()),
            )
            painter.drawLine(
                QPointF(self._start.x(), self._start.y() - halfSize),
                QPointF(self._start.x(), self._start.y() + halfSize),
            )
            painter.restore()
        painter.drawText(
            QPoint(self._start.x(), self._start.y() + self._rect.height()),
            self._labelText,
        )
        painter.drawPoint(self._start)

    def setPlacementMarkerVisible(self, visible: bool) -> None:
        self._placementMarkerVisible = visible
        self.update()

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        if self._layer.selectable:
            self.setFlag(QGraphicsItem.ItemIsMovable, self._moveArmed())
            self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        else:
            self.setFlag(QGraphicsItem.ItemIsMovable, False)
            self.setFlag(QGraphicsItem.ItemIsSelectable, False)

    @property
    def start(self):
        return self._start

    @start.setter
    def start(self, value: QPoint):
        self.prepareGeometryChange()
        self._start = value

    @property
    def labelText(self):
        return self._labelText

    @labelText.setter
    def labelText(self, value):
        self.prepareGeometryChange()
        self._labelText = value
        self._rect = self._fm.boundingRect(self._labelText)

    @property
    def labelFont(self):
        return self._labelFont

    @property
    def fontFamily(self) -> str:
        return self._labelFont.family()

    @fontFamily.setter
    def fontFamily(self, familyName):
        fontFamilies = QFontDatabase.families(QFontDatabase.Latin)
        fixedFamilies = [
            family for family in fontFamilies if QFontDatabase.isFixedPitch(family)
        ]
        if familyName in fixedFamilies:
            self._labelFont.setFamily(familyName)
        else:
            self.scene().logger.error(f"Not a valid font name: {familyName}")

    @property
    def fontStyle(self):
        return self._labelFont.styleName()

    @fontStyle.setter
    def fontStyle(self, value):
        if value in QFontDatabase.styles(self._labelFont.family()):
            self._labelFont.setStyleName(value)
        else:
            self.scene().logger.error(f"Not a valid font style: {value}")

    @property
    def fontHeight(self):
        return self._fontHeight

    @fontHeight.setter
    def fontHeight(self, value: str):
        self.prepareGeometryChange()
        self._fontHeight = value
        self._labelFont.setPointSize(int(float(self._fontHeight) * self.LABEL_SCALE))
        self._fm = QFontMetrics(self._labelFont)
        self._rect = self._fm.boundingRect(self._labelText)

    @property
    def labelAlign(self):
        return self._labelAlign

    @labelAlign.setter
    def labelAlign(self, value):
        self.prepareGeometryChange()
        self._labelAlign = value

    @property
    def labelOrient(self):
        return self._labelOrient

    @labelOrient.setter
    def labelOrient(self, value):
        self.prepareGeometryChange()
        self._labelOrient = value

    def addExtraRotation(self, extraAngle: float) -> None:
        """Rotate ``extraAngle`` degrees on top of the labelOrient rotation.

        The amount is stored in ``_angle`` so the encoder persists it as the
        label's ``ang`` field; the loader re-applies it additively after
        ``setOrient`` (see ``loadJSON.createLabelShape``)."""
        self.prepareGeometryChange()
        self._angle = float(extraAngle)
        self.setRotation(self.rotation() + float(extraAngle))


class layoutPin(layoutShape):
    pinDirs: ClassVar[list] = ["Input", "Output", "Inout"]
    pinTypes: ClassVar[list] = ["Signal", "Ground", "Power", "Clock", "Digital", "Analog"]

    def __init__(
            self,
            start,
            end,
            pinName: str,
            pinDir: str,
            pinType: str,
            layer: ddef.layLayer,
    ):
        super().__init__()
        self._pinName = pinName
        self._pinDir = pinDir
        self._pinType = pinType
        self._connected = False  # True if the pin is connected to a net.
        self._rect = QRectF(start, end).normalized()
        self._start = self._rect.topLeft()
        self._end = self._rect.bottomRight()
        self._layer = layer
        self._definePensBrushes(self._layer)
        self._label = None
        self._stretchSide = None
        self.setZValue(self._layer.z)

    def __repr__(self) -> str:
        return (
            f"layoutPin({self._start}, {self._end}, {self._pinName}, {self._pinDir}, "
            f"{self._pinType}, {self._layer})"
        )

    def paint(self, painter, option, widget) -> None:
        # Get scale once and cache it
        scale = self.scene().views()[0].transform().m11()
        if self.isSelected():
            painter.setPen(self._selectedPen)
            self._updateTransformedBrush(self._selectedBrush, scale)
        else:
            painter.setPen(self._pen)
            self._updateTransformedBrush(self._brush, scale)
        painter.setBrush(self._transformedBrush)
        painter.drawRect(self._rect)

    def boundingRect(self) -> QRectF:
        return self._rect.adjusted(-2, -2, 2, 2)

    @property
    def pinName(self):
        return self._pinName

    @pinName.setter
    def pinName(self, value):
        self._pinName = value

    @property
    def pinDir(self):
        return self._pinDir

    @pinDir.setter
    def pinDir(self, value):
        self._pinDir = value

    @property
    def pinType(self):
        return self._pinType

    @pinType.setter
    def pinType(self, value):
        self._pinType = value

    @property
    def start(self):
        return self._start

    @start.setter
    def start(self, start: QPoint):
        self.prepareGeometryChange()
        self._rect = QRectF(start, self._end).normalized()
        self._start = self._rect.topLeft()

    @property
    def end(self):
        return self._end

    @end.setter
    def end(self, end: QPoint):
        self.prepareGeometryChange()
        self._rect = QRectF(self._start, end).normalized()
        self._end = self._rect.bottomRight()

    @property
    def label(self):
        return self._label

    @label.setter
    def label(self, value: layoutLabel):
        if isinstance(value, layoutLabel):
            self._label = value
        else:
            self.scene().logger.error("Not a Label")

    @property
    def rect(self):
        return self._rect

    @rect.setter
    def rect(self, rect: QRect):
        self.prepareGeometryChange()
        self._rect = rect

    @property
    def stretchSide(self):
        return self._stretchSide

    @stretchSide.setter
    def stretchSide(self, value: str):
        self.prepareGeometryChange()
        self._stretchSide = value

    def captureGeometry(self):
        return QRectF(self._rect)

    def restoreGeometry(self, state):
        self.prepareGeometryChange()
        self._rect = QRectF(state)
        self._start = self._rect.topLeft()
        self._end = self._rect.bottomRight()
        self.update()

    def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mousePressEvent(event)
        if self._layer.selectable:
            self.setFlag(QGraphicsItem.ItemIsMovable, self._moveArmed())
            self.setFlag(QGraphicsItem.ItemIsSelectable, True)
            if self._stretchActive():
                self.setFlag(QGraphicsItem.ItemIsMovable, False)
                self._stretchOldGeometry = self.captureGeometry()
                eventPos = event.pos()
                distances = {
                    layoutRect.sides[0]: abs(eventPos.x() - self._rect.left()),
                    layoutRect.sides[1]: abs(eventPos.x() - self._rect.right()),
                    layoutRect.sides[2]: abs(eventPos.y() - self._rect.top()),
                    layoutRect.sides[3]: abs(eventPos.y() - self._rect.bottom()),
                }
                self._stretchSide = min(distances, key=distances.get)
                if self._stretchSide in (layoutRect.sides[0], layoutRect.sides[1]):
                    self.setCursor(Qt.SizeHorCursor)
                else:
                    self.setCursor(Qt.SizeVerCursor)
        else:
            self.setFlag(QGraphicsItem.ItemIsMovable, False)
            self.setFlag(QGraphicsItem.ItemIsSelectable, False)

    def mouseMoveEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        eventPos = self._snappedEventPos(event)
        if self._stretch and self._stretchSide:
            self.prepareGeometryChange()
            if self.stretchSide == layoutRect.sides[0]:
                self.setCursor(Qt.SizeHorCursor)
                self.rect.setLeft(eventPos.x())
            elif self.stretchSide == layoutRect.sides[1]:
                self.setCursor(Qt.SizeHorCursor)
                self.rect.setRight(eventPos.x() - int(self._pen.width() / 2))
            elif self.stretchSide == layoutRect.sides[2]:
                self.setCursor(Qt.SizeVerCursor)
                self.rect.setTop(eventPos.y())
            elif self.stretchSide == layoutRect.sides[3]:
                self.setCursor(Qt.SizeVerCursor)
                self.rect.setBottom(eventPos.y() - int(self._pen.width() / 2))
            self.update()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        self.setFlag(QGraphicsItem.ItemIsMovable, False)
        super().mouseReleaseEvent(event)
        if self.stretch and self._stretchSide is not None:
            self._pushStretchUndo()
            self._stretchSide = None
            self.setCursor(Qt.ArrowCursor)


class layoutVia(layoutShape):
    def __init__(
            self,
            start: QPoint,
            viaDefTuple: ddef.viaDefTuple,
            width: float,
            height: float,
            bottomEnclosure: Optional[float] = None,
            topEnclosure: Optional[float] = None,
    ):
        super().__init__()
        end = start + QPoint(width, height)
        self._rect = QRectF(start, end).normalized().toRect()
        self._start = self._rect.topLeft()
        self._end = self._rect.bottomRight()
        self._viaDefTuple = viaDefTuple
        self._layer = viaDefTuple.layer
        self._type = viaDefTuple.type
        self._width = width
        self._height = height
        # Per-instance metal enclosure overrides (in um). None means "fall back
        # to the enclosure declared on the via definition".
        self._bottomEnclosure = bottomEnclosure
        self._topEnclosure = topEnclosure
        self._definePensBrushes(self._layer)
        self.setZValue(self._layer.z)
        # Enclosure metal is normally drawn by an individual via. When a via is
        # a member of a layoutViaArray, the array draws a single enclosure that
        # spans every cut, so per-cut enclosure is suppressed to avoid overdraw.
        self._drawEnclosure = True
        self._buildEnclosureLayers()

    def __repr__(self) -> str:
        return f"layoutVia({self._start}, {self._end}, {self._layer})"

    def _buildEnclosureLayers(self) -> None:
        """Precompute pen/brush and enclosure margins (in scene units) for the
        connecting metal layers declared on the via definition. A per-instance
        override (self._bottomEnclosure / self._topEnclosure) takes precedence
        over the via definition's value when set."""
        self._enclosureLayers = []
        defBottom = getattr(self._viaDefTuple, "bottomEnclosure", 0.0)
        defTop = getattr(self._viaDefTuple, "topEnclosure", 0.0)
        bottomEnc = self._bottomEnclosure if self._bottomEnclosure is not None else defBottom
        topEnc = self._topEnclosure if self._topEnclosure is not None else defTop
        for layer, enclosure in (
            (getattr(self._viaDefTuple, "bottomLayer", None), bottomEnc),
            (getattr(self._viaDefTuple, "topLayer", None), topEnc),
        ):
            if layer is None or enclosure <= 0:
                continue
            margin = int(round(enclosure * getProcessDBU()))
            pen = QPen(layer.pcolor, layer.pwidth, layer.pstyle)
            pen.setCosmetic(True)
            texturePath = self._enclosureTexturePath(layer)
            pixmap = textureCache.getCachedPixmap(texturePath, layer.bcolor)
            brush = QBrush(layer.bcolor, pixmap)
            # Keep a reference to the layer so visibility is honoured live at
            # paint time (the layer object is mutated in place when the user
            # toggles a layer in the LSW).
            self._enclosureLayers.append((margin, pen, brush, layer))

    @staticmethod
    def _enclosureTexturePath(layer) -> Path:
        laylyr = importPDKModule("layoutLayers")
        return Path(laylyr.__file__).parent.joinpath(layer.btexture)

    def usesLayer(self, layer) -> bool:
        """True if this via draws on the given layer, either as the cut layer or
        as one of its connecting-metal enclosure layers. Used to decide whether
        a layer-visibility toggle must repaint this item."""
        if layer is self._layer:
            return True
        return any(
            encLayer is layer
            for _margin, _pen, _brush, encLayer in getattr(self, "_enclosureLayers", [])
        )

    @property
    def enclosureRect(self) -> QRect:
        """The via cut rect grown by the largest metal enclosure margin."""
        maxMargin = 0
        for margin, _pen, _brush, _layer in getattr(self, "_enclosureLayers", []):
            maxMargin = max(maxMargin, margin)
        if maxMargin == 0:
            return QRect(self._rect)
        return self._rect.adjusted(-maxMargin, -maxMargin, maxMargin, maxMargin)

    @staticmethod
    def _scaledBrush(brush: QBrush, scale: float) -> QBrush:
        """Return a copy of brush whose texture is inverse-scaled so the stipple
        keeps a constant on-screen density. Built locally (not via the shared
        single-slot cache) because several metal brushes are drawn per paint at
        the same scale."""
        scale = max(scale, 1e-9)  # Prevent division by zero
        scaledBrush = QBrush(brush)
        scaledBrush.setTransform(
            QTransform().scale(1 / scale, 1 / scale)
        )
        return scaledBrush

    def paintEnclosure(self, painter, scale: float) -> None:
        """Draw the connecting metal rectangles that enclose the via cut,
        skipping any metal layer that is currently hidden."""
        for margin, pen, brush, layer in getattr(self, "_enclosureLayers", []):
            if not layer.visible:
                continue
            metalRect = self._rect.adjusted(-margin, -margin, margin, margin)
            painter.setPen(pen)
            painter.setBrush(self._scaledBrush(brush, scale))
            painter.drawRect(metalRect)

    def paint(self, painter, option, widget) -> None:
        scale = self.scene().views()[0].transform().m11()
        if self._drawEnclosure:
            self.paintEnclosure(painter, scale)
        # The via cut itself is only drawn when its own layer is visible.
        if not self._layer.visible:
            return
        if self.isSelected():
            painter.setPen(self._selectedPen)
        else:
            painter.setPen(self._pen)
        self._updateTransformedBrush(self._brush, scale)
        painter.setBrush(self._transformedBrush)
        painter.drawRect(self._rect)
        painter.drawLine(self._rect.bottomLeft(), self._rect.topRight())
        painter.drawLine(self._rect.topLeft(), self._rect.bottomRight())

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        if self._layer.selectable:
            self.setFlag(QGraphicsItem.ItemIsMovable, self._moveArmed())
            self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        else:
            self.setFlag(QGraphicsItem.ItemIsMovable, False)
            self.setFlag(QGraphicsItem.ItemIsSelectable, False)

    def boundingRect(self) -> QRectF:
        # Include the enclosure metal (when drawn) so the item repaints and
        # hit-tests over the whole metal extent, not just the cut.
        base = self.enclosureRect if self._drawEnclosure else self._rect
        return QRectF(base).adjusted(-2, -2, 2, 2)

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        path.addRect(self.boundingRect())
        return path

    @property
    def rect(self):
        return self._rect

    @rect.setter
    def rect(self, rect: QRect):
        self.prepareGeometryChange()
        self._rect = rect

    @property
    def start(self):
        return self._start

    @start.setter
    def start(self, start: QPoint):
        self.prepareGeometryChange()
        self._rect.moveTo(self.mapFromScene(start))

    @property
    def width(self):
        return self._rect.width()

    @width.setter
    def width(self, value: int):
        self.prepareGeometryChange()
        self._rect.setWidth(value)

    @property
    def height(self):
        return self._rect.height()

    @height.setter
    def height(self, value: int):
        self.prepareGeometryChange()
        self._rect.setHeight(value)

    @property
    def viaDefTuple(self):
        return self._viaDefTuple

    @property
    def type(self):
        return self._type

    @property
    def bottomEnclosure(self) -> float:
        """Effective bottom-metal enclosure (um): the per-instance override when
        set, otherwise the via definition's value."""
        if self._bottomEnclosure is not None:
            return self._bottomEnclosure
        return getattr(self._viaDefTuple, "bottomEnclosure", 0.0)

    @bottomEnclosure.setter
    def bottomEnclosure(self, value):
        self.prepareGeometryChange()
        self._bottomEnclosure = value
        self._buildEnclosureLayers()

    @property
    def topEnclosure(self) -> float:
        """Effective top-metal enclosure (um)."""
        if self._topEnclosure is not None:
            return self._topEnclosure
        return getattr(self._viaDefTuple, "topEnclosure", 0.0)

    @topEnclosure.setter
    def topEnclosure(self, value):
        self.prepareGeometryChange()
        self._topEnclosure = value
        self._buildEnclosureLayers()


class layoutViaArray(layoutShape):
    def __init__(
            self,
            start: QPoint,
            prototype_via,
            xs: float,
            ys: float,
            xnum: int,
            ynum: int,
            legacyStart: bool = False,
    ):
        super().__init__()
        self._prototype_via = prototype_via
        self._ynum = ynum  # number of rows
        self._xnum = xnum  # number of columns
        self._xs = xs  # column spacing
        self._ys = ys  # row spacing
        self._legacyStart = legacyStart
        self._start = start if legacyStart else QPoint(0, 0)
        # The prototype is only used as a parameter/reference holder (its
        # position is never read), so adopt it instead of building a copy.
        self._via = self._prototype_via
        self._via_array = []
        self._create_array()
        self.setFiltersChildEvents(True)
        self.setHandlesChildEvents(True)
        self.setFlag(QGraphicsItem.ItemContainsChildrenInShape, True)
        self._selectedPen = QPen(QColor("yellow"), 4, Qt.DashLine)
        self._selectedPen.setCosmetic(True)

    def __repr__(self) -> str:
        return (f"layoutViaArray({self._xnum}, "
                f"{self._ynum}, {self._xs}, "
                f"{self._ys}, {self._start}, {self._via})")

    def _create_array(self):
        x_step = self._xs + self._prototype_via.width
        y_step = self._ys + self._prototype_via.height
        via_def = self._prototype_via.viaDefTuple
        via_width = self._prototype_via.width
        via_height = self._prototype_via.height

        self._via_array = [
            [
                self._create_via(
                    col * x_step,
                    row * y_step,
                    via_def,
                    via_width,
                    via_height,
                )
                for col in range(self._xnum)
            ]
            for row in range(self._ynum)
        ]

    def _create_via(self, x, y, via_def, width, height):
        via = layoutVia(QPoint(x, y), via_def, width, height)
        via.setFlag(QGraphicsItem.ItemIsSelectable, False)
        # The enclosure metal for the whole array is drawn once by the parent
        # (see paintEnclosure below) so each cut suppresses its own enclosure to
        # avoid overlapping semi-transparent metal. The cuts must paint on top
        # of that metal, so they are NOT stacked behind the parent.
        via._drawEnclosure = False
        via.setParentItem(self)
        return via

    def _cutsSceneRect(self) -> QRect:
        """Bounding rect (in this item's coordinates) that covers every via cut
        in the array, from the first cut's top-left to the last cut's
        bottom-right."""
        x_step = self._xs + self._prototype_via.width
        y_step = self._ys + self._prototype_via.height
        left = self._start.x()
        top = self._start.y()
        right = left + (self._xnum - 1) * x_step + self._prototype_via.width
        bottom = top + (self._ynum - 1) * y_step + self._prototype_via.height
        return QRect(
            int(round(left)),
            int(round(top)),
            int(round(right - left)),
            int(round(bottom - top)),
        )

    def paintEnclosure(self, painter, scale: float) -> None:
        """Draw one connecting-metal rectangle per metal layer spanning the
        entire array of cuts, grown by that layer's enclosure margin."""
        cutsRect = self._cutsSceneRect()
        for margin, pen, brush, layer in getattr(self._via, "_enclosureLayers", []):
            if not layer.visible:
                continue
            metalRect = cutsRect.adjusted(-margin, -margin, margin, margin)
            painter.setPen(pen)
            painter.setBrush(layoutVia._scaledBrush(brush, scale))
            painter.drawRect(metalRect)

    def usesLayer(self, layer) -> bool:
        """True if any cut or enclosure metal in the array draws on the given
        layer, so a visibility toggle can repaint the whole array."""
        return self._via.usesLayer(layer)

    def _enclosureBoundingRect(self) -> QRectF:
        """Union of the children bounds and the spanning enclosure metal, so the
        item repaints and hit-tests over the full metal extent."""
        rect = QRectF(self.childrenBoundingRect())
        maxMargin = 0
        for margin, _pen, _brush, _layer in getattr(self._via, "_enclosureLayers", []):
            maxMargin = max(maxMargin, margin)
        if maxMargin:
            cutsRect = QRectF(self._cutsSceneRect()).adjusted(
                -maxMargin, -maxMargin, maxMargin, maxMargin
            )
            rect = rect.united(cutsRect)
        return rect

    def boundingRect(self) -> QRectF:
        return self._enclosureBoundingRect()

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        path.addRect(self._enclosureBoundingRect())
        return path

    def paint(self, painter, option, widget) -> None:
        painter.setRenderHint(QPainter.NonCosmeticBrushPatterns)
        view = self.scene().views()[0] if self.scene() and self.scene().views() else None
        scale = view.transform().m11() if view else 1.0
        # Parent paints first, so the enclosure metal sits behind the cuts,
        # which are child items painted afterwards.
        self.paintEnclosure(painter, scale)
        if option.state & QStyle.State_Selected:
            painter.setPen(self._selectedPen)
            painter.drawRect(self.childrenBoundingRect())

    @property
    def via_array(self):
        return self._via_array

    @property
    def ynum(self):
        return self._ynum

    @property
    def xnum(self):
        return self._xnum

    @property
    def start(self) -> QPoint:
        return self._start

    @property
    def xs(self) -> float:
        return self._xs

    @property
    def ys(self):
        return self._ys

    @property
    def via(self):
        return self._via

    @property
    def height(self):
        return self._via.height

    @property
    def width(self):
        return self._via.width


class layoutPolygon(layoutShape):

    def __init__(self, points: list, layer: ddef.layLayer):
        super().__init__()
        self._points = points
        self._layer = layer
        self._selectedCorner = QPoint(99999, 99999)
        self._selectedCornerIndex = 999

        # Defer expensive operations
        self._polygon = None
        self._definePensBrushes(self._layer)
        self.setZValue(self._layer.z)
        self._flipTuple = (1, 1)  # Direct assignment instead of property

    def __repr__(self) -> str:
        return f"layoutPolygon({self._points}, {self._layer})"

    def paint(self, painter, option, widget) -> None:
        # Cache frequently accessed values
        selected = self.isSelected()
        scale = self.scene().views()[0].transform().m11()

        # Set pen and brush based on selection state
        if selected:
            painter.setPen(self._selectedPen)
            self._updateTransformedBrush(self._selectedBrush, scale)
            # Use cached corner coordinates (avoid QPoint creation)
            if self._stretch and self._selectedCorner.x() != 99999:
                painter.drawEllipse(self._selectedCorner, 5, 5)
        else:
            painter.setPen(self._pen)
            self._updateTransformedBrush(self._brush, scale)

        painter.setBrush(self._transformedBrush)
        painter.drawPolygon(self.polygon)

    def boundingRect(self) -> QRectF:
        return self.polygon.boundingRect()

    @property
    def polygon(self):
        if self._polygon is None:
            self._polygon = QPolygonF(self._points)
        return self._polygon

    @property
    def layer(self):
        return self._layer

    @layer.setter
    def layer(self, layer: ddef.layLayer):
        self.prepareGeometryChange()
        self._layer = layer

    @property
    def points(self) -> list:
        return self._points

    @points.setter
    def points(self, value: list):
        self.prepareGeometryChange()
        self._points = value
        self._polygon = None  # Invalidate cache

    def addPoint(self, point: QPoint):
        self.prepareGeometryChange()
        self._points.append(point)
        self._polygon = None  # Invalidate cache

    @property
    def tempLastPoint(self):
        return self._points[-1]

    @tempLastPoint.setter
    def tempLastPoint(self, value: QPoint):
        self.prepareGeometryChange()
        self._polygon = QPolygonF([*self._points, value])

    def captureGeometry(self):
        return list(self._points)

    def restoreGeometry(self, state):
        self.points = list(state)
        self.update()

    def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mousePressEvent(event)
        if self._layer.selectable:
            self.setFlag(QGraphicsItem.ItemIsMovable, self._moveArmed())
            self.setFlag(QGraphicsItem.ItemIsSelectable, True)
            if self._stretchActive() and self._points:
                self.setFlag(QGraphicsItem.ItemIsMovable, False)
                self._stretchOldGeometry = self.captureGeometry()
                eventPos = event.pos().toPoint()
                # Any press on an armed polygon grabs the nearest vertex.
                self._selectedCornerIndex = min(
                    range(len(self._points)),
                    key=lambda i: (eventPos - self._points[i]).manhattanLength(),
                )
                self._selectedCorner = self._points[self._selectedCornerIndex]
        else:
            self.setFlag(QGraphicsItem.ItemIsMovable, False)
            self.setFlag(QGraphicsItem.ItemIsSelectable, False)

    def mouseMoveEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        eventPos = self._snappedEventPos(event)
        if self._stretch and self._selectedCornerIndex != 999:
            self._points[self._selectedCornerIndex] = eventPos
            self.points = self._points
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mouseReleaseEvent(event)
        self.setFlag(QGraphicsItem.ItemIsMovable, False)
        if self.stretch and self._selectedCornerIndex != 999:
            self._pushStretchUndo()
            self._stretchSide = None
            self.setCursor(Qt.ArrowCursor)
            self._selectedCornerIndex = 999


class layoutMultipart(layoutShape):
    """Editable composite shape: one selectable item backed by several
    ``layoutShape`` children regenerated from a plain-JSON ``params`` dict.

    Unlike a pcell the parameter set is fixed and stored verbatim in the
    ``Multipart`` record, so the item stays editable through the properties
    dialogue after load instead of hiding behind generated code.

    Subclasses set ``KIND`` and implement ``_build()`` to (re)create
    ``self._shapes`` in item-local coordinates. Geometry anchors live in
    ``params`` as ``(x, y)`` lists and layers are stored by name -- the
    record stays valid across PDK reloads, and the loader resolves names
    through ``layoutLayers.pdkAllLayers`` / ``process.processVias``.
    """

    KIND = "multipart"

    def __init__(self, params: dict):
        super().__init__()
        self._params = dict(params)
        self._shapes: list[layoutShape] = []
        self._selectedPen = QPen(self._get_cached_color("yellow"), 4, Qt.DashLine)
        self._selectedPen.setCosmetic(True)
        self.setFiltersChildEvents(True)
        self.setHandlesChildEvents(True)
        self.setFlag(QGraphicsItem.ItemContainsChildrenInShape, True)
        self._build()

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._params})"

    @staticmethod
    def _layerByName(name: str):
        """Resolve a persisted layer name through the active PDK."""
        layerModule = importPDKModule("layoutLayers")
        if layerModule is None:
            return None
        for layer in layerModule.pdkAllLayers:
            if layer.name == name:
                return layer
        return None

    def _build(self) -> None:
        raise NotImplementedError

    def _adoptShapes(self, shapes: list) -> None:
        for item in shapes:
            item.setFlags(QGraphicsItem.ItemStacksBehindParent)
            layer = getattr(item, "layer", None)
            if layer is not None and getattr(layer, "visible", True) is False:
                item.setVisible(False)
            item.setParentItem(self)
        self._shapes = list(shapes)

    def _clearShapes(self) -> None:
        scene = self.scene()
        for item in self._shapes:
            item.setParentItem(None)
            if scene is not None:
                scene.removeItem(item)
        self._shapes = []

    def setParams(self, params: dict) -> None:
        """Merge ``params`` and rebuild the child geometry."""
        self.prepareGeometryChange()
        self._params.update(params)
        self._clearShapes()
        self._build()
        self.update()

    @property
    def params(self) -> dict:
        return dict(self._params)

    @property
    def kind(self) -> str:
        return self.KIND

    @property
    def shapes(self):
        return self._shapes

    def updateDraftGeometry(self, scenePoint: QPointF) -> None:
        """Grow the in-progress item toward ``scenePoint`` (two-click draw).

        Subclasses that support interactive drawing override this to update
        the geometry anchor in ``params`` and rebuild."""
        raise NotImplementedError

    def boundingRect(self) -> QRectF:
        return self.childrenBoundingRect().adjusted(-2, -2, 2, 2)

    def paint(self, painter, option, widget) -> None:
        # Children render themselves; the item only shows a selection frame.
        if option.state & QStyle.State_Selected:
            painter.setPen(self._selectedPen)
            painter.drawRect(self.childrenBoundingRect())

    def sceneEvent(self, event):
        scene = self.scene()
        if scene is None:
            return False
        if not (scene.selectModes.selectAll):
            return False
        return super().sceneEvent(event)


def _multipartOffset(p1, p2, distance: float) -> QPointF:
    """Unit perpendicular to p1->p2 scaled by ``distance``."""
    direction = QPointF(p2) - QPointF(p1)
    length = math.hypot(direction.x(), direction.y())
    if length < 1e-9:
        return QPointF(0, 0)
    return QPointF(-direction.y() / length, direction.x() / length) * distance


class layoutGuardRing(layoutMultipart):
    """Rectangular ring on a metal layer with an optional process-via
    stitch ring (e.g. a ``con`` ring tying active to m1)."""

    KIND = "guardRing"

    def _build(self) -> None:
        p = self._params
        x0, y0 = p["tl"]
        x1, y1 = p["br"]
        x0, x1 = min(x0, x1), max(x0, x1)
        y0, y1 = min(y0, y1), max(y0, y1)
        width = float(p.get("width", 0))
        layerName = p.get("layer", "")
        viaName = p.get("via", "")
        shapes = []
        layer = self._layerByName(layerName)
        viaDef = None
        if viaName:
            processModule = importPDKModule("process")
            if processModule is not None:
                viaDef = next(
                    (v for v in processModule.processVias
                     if v.name == viaName), None)
                # The via's top metal forms the ring when no explicit
                # layer was picked.
                if viaDef is not None and layer is None:
                    layer = getattr(viaDef, "topLayer", None)
        if layer is not None and width > 0 and x1 - x0 > 0 and y1 - y0 > 0:
            shapes.extend([
                layoutRect(QPoint(int(x0), int(y0)),
                           QPoint(int(x1), int(y0 + width)), layer),
                layoutRect(QPoint(int(x0), int(y1 - width)),
                           QPoint(int(x1), int(y1)), layer),
                layoutRect(QPoint(int(x0), int(y0 + width)),
                           QPoint(int(x0 + width), int(y1 - width)), layer),
                layoutRect(QPoint(int(x1 - width), int(y0 + width)),
                           QPoint(int(x1), int(y1 - width)), layer),
            ])
        if viaDef is not None:
            dbu = getProcessDBU() or 1000
            cut = float(viaDef.minWidth) * dbu
            pitch = (float(viaDef.minWidth) + float(viaDef.minSpacing)) * dbu
            if cut > 0 and pitch > 0 and x1 - x0 > 2 * cut and y1 - y0 > 2 * cut:
                centreY0 = y0 + width / 2
                centreY1 = y1 - width / 2
                centreX0 = x0 + width / 2
                centreX1 = x1 - width / 2
                hLen = x1 - x0 - width
                vLen = y1 - y0 - width
                hNum = max(1, int(hLen / pitch))
                vNum = max(1, int(vLen / pitch))
                hPitch = hLen / hNum if hNum else pitch
                vPitch = vLen / vNum if vNum else pitch
                # layoutViaArray steps by gap + cut, so the desired
                # centre-to-centre pitch must be passed as pitch - cut.
                hGap = max(0.0, hPitch - cut)
                vGap = max(0.0, vPitch - cut)
                for edge in ("top", "bottom", "left", "right"):
                    viaProto = layoutVia(
                        QPoint(0, 0), viaDef, cut, cut,
                        getattr(viaDef, "bottomEnclosure", None),
                        getattr(viaDef, "topEnclosure", None),
                    )
                    if edge in ("top", "bottom"):
                        start = QPoint(
                            int(centreX0 - cut / 2),
                            int((centreY0 if edge == "top" else centreY1) - cut / 2),
                        )
                        arr = layoutViaArray(
                            start, viaProto, hGap, 0, hNum, 1,
                            legacyStart=True,
                        )
                    else:
                        start = QPoint(
                            int((centreX0 if edge == "left" else centreX1) - cut / 2),
                            int(centreY0 - cut / 2),
                        )
                        arr = layoutViaArray(
                            start, viaProto, 0, vGap, 1, vNum,
                            legacyStart=True,
                        )
                    shapes.append(arr)
        self._adoptShapes(shapes)

    def updateDraftGeometry(self, scenePoint: QPointF) -> None:
        local = self.mapFromScene(scenePoint)
        self.setParams({"br": [local.x(), local.y()]})


class layoutShieldedPath(layoutMultipart):
    """Signal path flanked by two shield paths on another layer."""

    KIND = "shieldedPath"

    def _build(self) -> None:
        p = self._params
        p1 = QPointF(*p["p1"])
        p2 = QPointF(*p["p2"])
        signalLayer = self._layerByName(p.get("signalLayer", ""))
        shieldLayer = self._layerByName(p.get("shieldLayer", ""))
        signalW = float(p.get("signalWidth", 0))
        shieldW = float(p.get("shieldWidth", 0))
        gap = float(p.get("gap", 0))
        shapes = []
        if signalLayer is not None and signalW > 0:
            shapes.append(
                layoutPath(QLineF(p1, p2), signalLayer, signalW, 0, 0, 2))
        if shieldLayer is not None and shieldW > 0:
            offset = _multipartOffset(p1, p2, signalW / 2 + gap + shieldW / 2)
            shapes.append(layoutPath(
                QLineF(p1 + offset, p2 + offset), shieldLayer, shieldW, 0, 0, 2))
            shapes.append(layoutPath(
                QLineF(p1 - offset, p2 - offset), shieldLayer, shieldW, 0, 0, 2))
        self._adoptShapes(shapes)

    def updateDraftGeometry(self, scenePoint: QPointF) -> None:
        local = self.mapFromScene(scenePoint)
        self.setParams({"p2": [local.x(), local.y()]})


class layoutBusRoute(layoutMultipart):
    """``count`` parallel paths fanned out symmetrically about the centreline."""

    KIND = "busRoute"

    def _build(self) -> None:
        p = self._params
        p1 = QPointF(*p["p1"])
        p2 = QPointF(*p["p2"])
        layer = self._layerByName(p.get("layer", ""))
        width = float(p.get("width", 0))
        spacing = float(p.get("spacing", 0))
        count = max(1, int(p.get("count", 1)))
        shapes = []
        if layer is not None and width > 0:
            pitch = width + spacing
            for i in range(count):
                offset = _multipartOffset(p1, p2, (i - (count - 1) / 2) * pitch)
                shapes.append(layoutPath(
                    QLineF(p1 + offset, p2 + offset), layer, width, 0, 0, 2))
        self._adoptShapes(shapes)

    def updateDraftGeometry(self, scenePoint: QPointF) -> None:
        local = self.mapFromScene(scenePoint)
        self.setParams({"p2": [local.x(), local.y()]})


MULTIPART_KINDS = {
    cls.KIND: cls
    for cls in (layoutGuardRing, layoutShieldedPath, layoutBusRoute)
}


def _applySceneTransform(item: "layoutShape", target: QTransform) -> None:
    """Re-express ``target`` (a captured item->scene matrix) as the item's
    own pos/angle/flip while the item is top-level.

    Keeps the item encoder-representable: every persisted transform is a
    translation, an axis flip about the bounding-box centre and a rotation
    about the transform origin point.  The composition is exact for the
    90-degree rotations and axis flips the editor produces; once the linear
    part matches, ``pos`` absorbs the residual translation so the mapped
    origins coincide.
    """
    t = target.map(QPointF(0, 0))
    det = target.m11() * target.m22() - target.m12() * target.m21()
    if det < 0:
        # Reflection: factor it out as an x-flip; R(180) folds into angle.
        item.flipTuple = (-1, 1)
        linear = target * QTransform(-1, 0, 0, 1, 0, 0)
    else:
        item.flipTuple = (1, 1)
        linear = target
    angle = math.degrees(math.atan2(linear.m12(), linear.m11()))
    if type(item) in (layoutPath, layoutRuler):
        # Their persisted ``ang`` is a direction angle the setter applies as
        # setRotation(-_angle) about draftLine.p1().
        item.angle = -angle
    elif isinstance(item, layoutLabel):
        # ``ang`` persists an *extra* rotation layered on top of the
        # labelOrient rotation (see loadJSON.createLabelShape).
        orientRotation = item.rotation() - getattr(item, "_angle", 0.0)
        item._angle = angle - orientRotation
        item.setRotation(angle)
    else:
        item.angle = angle
    origin = item.sceneTransform().map(QPointF(0, 0))
    item.setPos(item.pos() + t - origin)


class layoutGroup(layoutShape):
    """Persistent item group: a top-level container whose children are
    ordinary layout shapes parented to it.

    Members keep their scene coordinates as group-local coordinates (the
    group is created at the scene origin with an identity transform), so it
    acts purely as a selection/move/copy unit: hit tests on members reach
    the group, and the group's own pos/rotation/flip transform all members
    without rewriting their geometry.  It persists as a ``Group`` record
    with the same ``loc``/``top``/``ang``/``fl`` fields as instances plus an
    ``items`` list of member records in group-local coordinates.
    """

    # Members carry only ItemStacksBehindParent while grouped: they render
    # themselves but hit tests and input belong to the group item, so the
    # group is selected/moved/copied/deleted as one unit.
    _MEMBER_FLAGS = QGraphicsItem.GraphicsItemFlag.ItemStacksBehindParent
    _DEFAULT_MEMBER_FLAGS = (
            QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges
            | QGraphicsItem.GraphicsItemFlag.ItemIsFocusable
            | QGraphicsItem.GraphicsItemFlag.ItemUsesExtendedStyleOption
    )

    def __init__(self, shapes: Optional[list] = None) -> None:
        super().__init__()
        self._shapes: list[layoutShape] = []
        # member id -> flag set captured on adopt, restored on release
        self._memberFlags: dict = {}
        self._selectedPen = QPen(self._get_cached_color("yellow"), 4, Qt.DashLine)
        self._selectedPen.setCosmetic(True)
        self.setFiltersChildEvents(True)
        self.setHandlesChildEvents(True)
        self.setFlag(QGraphicsItem.ItemContainsChildrenInShape, True)
        if shapes:
            self.adoptShapes(shapes)

    def __repr__(self) -> str:
        return f"layoutGroup({len(self._shapes)} items)"

    @property
    def shapes(self):
        return self._shapes

    def adoptShapes(self, shapes: list) -> None:
        """Reparent ``shapes`` under this group without moving them.

        When the group already carries a transform (e.g. undo of ungroup on
        a moved group), each member's scene transform is first re-expressed
        in the group's local frame so adoption never shifts geometry."""
        inv, invertible = self.sceneTransform().inverted()
        recompose = invertible and not inv.isIdentity()
        self.prepareGeometryChange()
        for item in shapes:
            self._memberFlags[id(item)] = item.flags()
            if recompose:
                _applySceneTransform(item, inv * item.sceneTransform())
            item.setFlags(self._MEMBER_FLAGS)
            item.setParentItem(self)
            item.setSelected(False)
        self._shapes = list(shapes)
        self.update()

    def releaseShapes(self) -> list:
        """Detach members back to top level, preserving scene appearance.

        The group's accumulated transform is folded into each member's own
        pos/angle/flip via :func:`_applySceneTransform`, so released items
        encode exactly like freely drawn ones."""
        members = list(self._shapes)
        self.prepareGeometryChange()
        self._shapes = []
        for item in members:
            self._releaseToTopLevel(item)
        self.update()
        return members

    def _releaseToTopLevel(self, item) -> None:
        target = item.sceneTransform()  # capture before detach
        flags = self._memberFlags.pop(id(item), self._DEFAULT_MEMBER_FLAGS)
        item.setParentItem(None)
        item.setFlags(flags)
        if item.sceneTransform() != target:
            _applySceneTransform(item, target)

    def boundingRect(self) -> QRectF:
        return self.childrenBoundingRect().adjusted(-2, -2, 2, 2)

    def paint(self, painter, option, widget) -> None:
        # Children render themselves; the item only shows a selection frame.
        if option.state & QStyle.State_Selected:
            painter.setPen(self._selectedPen)
            painter.drawRect(self.childrenBoundingRect())

    def sceneEvent(self, event):
        scene = self.scene()
        if scene is None:
            return False
        if not (scene.selectModes.selectAll):
            return False
        return super().sceneEvent(event)


class alignLine(layoutShape):
    def __init__(
            self,
            draftLine: QLineF,
            width: int = 1,
            mode: int = 0,
    ):
        """
        Initialize the TickLine object.

        Args:
            draftLine (QLineF): The draft line.
            width (float): The width of the line.
            mode (int, optional): The mode. Defaults to 0.
        """
        super().__init__()

        self._draftLine = draftLine
        self._width: int = width
        self._mode = mode
        self._angle = 0
        self._rect = QRect(0, 0, 0, 0)
        penColour = QColor(255, 40, 40)
        self._pen = QPen(penColour, self._width, Qt.SolidLine)
        self._pen.setCosmetic(True)
        self._selectedPen = QPen(Qt.red, self._width + 1, Qt.SolidLine)
        self._selectedPen.setCosmetic(True)
        self._determineAngle(self._draftLine.angle())
        self.setZValue(999)

    def __repr__(self) -> str:
        return f"alignLine({self._draftLine}, {self._width}, {self._mode})"

    def _determineAngle(self, angle: float):
        match self._mode:
            case 0:  # horizontal
                self._createHorizontalLine(angle)
            case 1:  # vertical
                self._createVerticalLine(angle)
        self._draftLine.setAngle(0)
        self.setTransformOriginPoint(self.draftLine.p1())
        self.setRotation(-self._angle)

    def _createHorizontalLine(self, angle):
        if 0 <= angle <= 90 or 360 > angle > 270:
            self._angle = 0
        elif 90 < angle <= 270:
            self._angle = 180

    def _createVerticalLine(self, angle):
        if 0 <= angle < 180:
            self._angle = 90
        elif 180 < angle <= 360:
            self._angle = 270

    def boundingRect(self) -> QRectF:
        half_w = self._width // 2 + 2
        return (
            QRectF(self._draftLine.p1(), self._draftLine.p2())
            .normalized()
            .adjusted(-half_w, -half_w, half_w, half_w)
        )

    def paint(self, painter, option, widget=None) -> None:
        if self.isSelected():
            painter.setPen(self._selectedPen)
            painter.drawRect(self.boundingRect())
        else:
            painter.setPen(self._pen)
        painter.drawLine(self._draftLine)

    @property
    def draftLine(self):
        return self._draftLine

    @draftLine.setter
    def draftLine(self, line: QLineF):
        self.prepareGeometryChange()
        self._draftLine = line
        angle = self._draftLine.angle()
        self._determineAngle(angle)

    @property
    def angle(self) -> float:
        return self._angle

    @property
    def width(self):
        return self._width

    @width.setter
    def width(self, width: float):
        self._width = width

    @property
    def mode(self):
        return self._mode

    @mode.setter
    def mode(self, value: int):
        self._mode = value

    @property
    def sceneEndPoints(self):
        return [
            self.mapToScene(self._draftLine.p1()).toPoint(),
            self.mapToScene(self._draftLine.p2()).toPoint(),
        ]


class layoutFlightLine(QGraphicsLineItem):
    """Ephemeral unrouted-connection guide (schematic->layout rat's nest).

    Drawn by ``layoutScene.rebuildFlylines`` between instance-pin endpoints
    the schematic joins on one net but layout connectivity has not merged.
    Not a ``layoutShape``: never persisted, never selected, invisible to
    connectivity — pure overlay like the net-highlight rects.

    ``pinA``/``pinB`` keep the endpoint items so the line re-anchors when
    their owning instances move — :meth:`syncLine` returns False once a pin
    is gone (deleted instance, unrealized child) and the scene drops it.
    """

    def __init__(self, line: QLineF, netName: str = "",
                 pinA=None, pinB=None):
        super().__init__(line)
        self._netName = netName
        self._pinA = pinA
        self._pinB = pinB
        pen = QPen(QColor(255, 255, 40), 0, Qt.DashLine)
        pen.setCosmetic(True)
        self.setPen(pen)
        self.setZValue(998)
        self.setFlag(QGraphicsItem.ItemIsSelectable, False)

    def __repr__(self) -> str:
        return f"layoutFlightLine({self.line()}, {self._netName})"

    @property
    def netName(self) -> str:
        return self._netName

    @property
    def pinA(self):
        return self._pinA

    @property
    def pinB(self):
        return self._pinB

    def syncLine(self) -> bool:
        """Re-anchor to current pin positions. False when a pin is gone."""
        if self._pinA is None or self._pinB is None:
            return True
        if not (shiboken6.isValid(self._pinA)
                and shiboken6.isValid(self._pinB)
                and self._pinA.scene() is not None
                and self._pinB.scene() is not None):
            return False
        self.setLine(QLineF(self._pinA.sceneBoundingRect().center(),
                            self._pinB.sceneBoundingRect().center()))
        return True
