# SPDX-License-Identifier: MPL-2.0
#
# Revolution EDA
# Copyright (c) 2024-2026 Revolution Semiconductor

import math
from collections import OrderedDict
from typing import Any, Dict, List, NamedTuple, Optional, Tuple, Union

from PySide6.QtCore import (
    QLine,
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
    QPainterPath,
    QPen,
    QPolygon,
    QPolygonF,
    QTextOption,
    QTransform,
)
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsPolygonItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsSceneHoverEvent,
    QGraphicsSceneMouseEvent,
    QGraphicsSimpleTextItem,
    QStyle,
)

import revedaEditor.common.net as net
from revedaEditor.backend.pdkLoader import lazyPDKModule
from revedaEditor.common.labels import symbolLabel


def _undoStack():
    """Lazy import to avoid circular dependency (undoStack references shapes)."""
    import revedaEditor.backend.undoStack as _us
    return _us


schlyr = lazyPDKModule("schLayers")
symlyr = lazyPDKModule("symLayers")


class symbolShape(QGraphicsItem):
    def __init__(self) -> None:
        super().__init__()
        self.setFlag(QGraphicsItem.ItemIsMovable, False)
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)
        self.setFlag(QGraphicsItem.ItemIsFocusable, True)
        self.setAcceptHoverEvents(True)
        self._angle: float = 0.0  # rotation angle
        self._stretch: bool = False
        self._pen = symlyr.defaultPen
        self._draft: bool = False
        self._brush: QBrush = schlyr.draftBrush
        self._flipTuple = (1, 1)


    def __repr__(self) -> str:
        return "symbolShape()"

    @property
    def pen(self) -> QPen:
        return self._pen

    @property
    def brush(self) -> QBrush:
        return self._brush

    @brush.setter
    def brush(self, value: QBrush):
        if isinstance(value, QBrush):
            self._brush = value

    @property
    def angle(self) -> float:
        return self._angle

    @angle.setter
    def angle(self, value: float) -> None:
        self._angle = value
        self.prepareGeometryChange()
        self.setRotation(value)

    @property
    def stretch(self) -> bool:
        return self._stretch

    @stretch.setter
    def stretch(self, value: bool):
        if self._stretch != value:
            self._stretch = value
            self.update()

    def captureGeometry(self):
        """Capture current geometry for undo. Override in subclasses."""
        raise NotImplementedError

    def restoreGeometry(self, state):
        """Restore geometry from captured state. Override in subclasses."""
        raise NotImplementedError

    @property
    def draft(self) -> bool:
        return self._draft

    @draft.setter
    def draft(self, value: bool):
        assert isinstance(value, bool)
        self._draft = value
        # all the child items and their children should be also draft.
        for item in self.childItems():
            item.draft = True

    def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        self.setSelected(True)
        if self.scene().editModes.moveItem:
            self.setFlag(QGraphicsItem.ItemIsMovable, True)

        super().mousePressEvent(event)

    def sceneEvent(self, event) -> bool:
        """
        Do not propagate event if shape needs to keep still or is filtered out.
        """
        if self.scene() and hasattr(self.scene(), 'selectModes'):
            if hasattr(self.scene().selectModes, 'selectShape'):
                if not (self.scene().selectModes.selectShape or self.scene().selectModes.selectAll):
                    return False
        if self.scene() and (
                self.scene().editModes.changeOrigin or self.scene().drawMode):
            return False
        return super().sceneEvent(event)

    def itemChange(self, change, value) -> Any:
        if change == QGraphicsItem.ItemSelectedHasChanged and self.scene():
            # Direct z-value calculation without conditional
            self.setZValue(self.zValue() + (20 * value - 10))
        return super().itemChange(change, value)

    def mouseMoveEvent(self, event: QGraphicsSceneMouseEvent) -> None:

        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        self.setFlag(QGraphicsItem.ItemIsMovable, False)
        super().mouseReleaseEvent(event)

    def hoverEnterEvent(self, event: QGraphicsSceneHoverEvent) -> None:
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setOpacity(0.75)
        self.setFocus()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event: QGraphicsSceneHoverEvent) -> None:
        super().hoverLeaveEvent(event)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setOpacity(1)
        self.clearFocus()

    def contextMenuEvent(self, event):
        self.setSelected(True)
        self.scene().itemContextMenu.exec_(event.screenPos())

    @property
    def flipTuple(self) -> Tuple[int, int]:
        return self._flipTuple

    @flipTuple.setter
    def flipTuple(self, flipState: Tuple[int, int]):
        self.prepareGeometryChange()
        # Get the current transformation
        transform = self.transform()

        # Apply the scaling
        transform.scale(*flipState)

        # Set the new transformation
        self.setTransform(transform)
        self._flipTuple = (transform.m11(), transform.m22())


class symbolRectangle(symbolShape):
    """
        rect: QRect defined by top left corner and bottom right corner. QRect(Point1,Point2)
    f"""

    sides = ["Left", "Right", "Top", "Bottom"]

    def __init__(self, start: QPoint, end: QPoint) -> None:
        super().__init__()
        self._rect = QRectF(start, end).normalized()
        self._start = self._rect.topLeft()
        self._end = self._rect.bottomRight()
        self._stretchSide = None
        self._pen = symlyr.symbolPen

    def boundingRect(self) -> QRectF:
        return self._rect.normalized().adjusted(-2, -2, 2, 2)

    def paint(self, painter, option, widget=None) -> None:
        if self.draft:
            painter.setPen(symlyr.draftPen)
            self.setZValue(symlyr.draftLayer.z)
        elif option.state & QStyle.State_Selected:
            painter.setPen(symlyr.selectedSymbolPen)
            self.setZValue(symlyr.symbolLayer.z)
            if self.stretch:
                painter.setPen(symlyr.stretchSymbolPen)
                self.setZValue(symlyr.stretchSymbolLayer.z)
                if self._stretchSide == symbolRectangle.sides[0]:
                    painter.drawLine(self.rect.topLeft(), self.rect.bottomLeft())
                elif self._stretchSide == symbolRectangle.sides[1]:
                    painter.drawLine(self.rect.topRight(),
                                     self.rect.bottomRight())
                elif self._stretchSide == symbolRectangle.sides[2]:
                    painter.drawLine(self.rect.topLeft(), self.rect.topRight())
                elif self._stretchSide == symbolRectangle.sides[3]:
                    painter.drawLine(self.rect.bottomLeft(),
                                     self.rect.bottomRight())
        else:
            painter.setPen(symlyr.symbolPen)
            self.setZValue(symlyr.symbolLayer.z)
        painter.drawRect(self._rect)

    def __repr__(self) -> str:
        return f"symbolRectangle({self._start},{self._end})"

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
        return QPoint(int(self._rect.x() + self._rect.width() / 2),
                      int(self._rect.y() + self._rect.height() / 2), )

    @property
    def height(self):
        return self._rect.height()

    @height.setter
    def height(self, height: int):
        self.prepareGeometryChange()
        self._rect.setHeight(height)

    @property
    def width(self):
        return self._rect.width()

    @width.setter
    def width(self, width):
        self.prepareGeometryChange()
        self._rect.setWidth(width)

    @property
    def left(self):
        return self._rect.left()

    @left.setter
    def left(self, left: int):
        self.prepareGeometryChange()
        self._rect.setLeft(left)

    @property
    def right(self):
        return self._rect.right()

    @right.setter
    def right(self, right: int):
        self.prepareGeometryChange()
        self._rect.setRight(right)

    @property
    def top(self):
        return self._rect.top()

    @top.setter
    def top(self, top: int):
        self.prepareGeometryChange()
        self._rect.setTop(top)

    @property
    def bottom(self):
        return self._rect.bottom()

    @bottom.setter
    def bottom(self, bottom: int):
        self.prepareGeometryChange()
        self._rect.setBottom(bottom)

    @property
    def origin(self):
        return self._rect.bottomLeft()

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
        eventPos = event.pos().toPoint()
        if self._stretch:
            self.setFlag(QGraphicsItem.ItemIsMovable, False)
            self._stretchOldGeometry = self.captureGeometry()
            if (
                    eventPos.x() == self._rect.left() and self._rect.top() <= eventPos.y() <= self._rect.bottom()):
                self.setCursor(Qt.SizeHorCursor)
                self._stretchSide = symbolRectangle.sides[0]
            elif (
                    eventPos.x() == self._rect.right() and self._rect.top() <= eventPos.y() <= self._rect.bottom()):
                self.setCursor(Qt.SizeHorCursor)
                self._stretchSide = symbolRectangle.sides[1]
            elif (
                    eventPos.y() == self._rect.top() and self._rect.left() <= eventPos.x() <= self._rect.right()):
                self.setCursor(Qt.SizeVerCursor)
                self._stretchSide = symbolRectangle.sides[2]
            elif (
                    eventPos.y() == self._rect.bottom() and self._rect.left() <= eventPos.x() <= self._rect.right()):
                self.setCursor(Qt.SizeVerCursor)
                self._stretchSide = symbolRectangle.sides[3]

    def mouseMoveEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        if self.stretch:
            self.prepareGeometryChange()
            eventPos = event.scenePos().toPoint()
            if self.scene():
                eventPos = self.scene().snapToGrid(eventPos)
            eventPos = self.mapFromScene(eventPos).toPoint()
            if self.stretchSide == symbolRectangle.sides[0]:
                self.setCursor(Qt.SizeHorCursor)
                self.rect.setLeft(eventPos.x())
            elif self.stretchSide == symbolRectangle.sides[1]:
                self.setCursor(Qt.SizeHorCursor)
                self.rect.setRight(eventPos.x())
            elif self.stretchSide == symbolRectangle.sides[2]:
                self.setCursor(Qt.SizeVerCursor)
                self.rect.setTop(eventPos.y())
            elif self.stretchSide == symbolRectangle.sides[3]:
                self.setCursor(Qt.SizeVerCursor)
                self.rect.setBottom(eventPos.y())
            self.update()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mouseReleaseEvent(event)
        if self.stretch:
            newGeometry = self.captureGeometry()
            if (hasattr(self, '_stretchOldGeometry') and
                    newGeometry != self._stretchOldGeometry and
                    self.scene()):
                self.scene().undoStack.push(
                    _undoStack().undoStretchShape(self.scene(), self,
                                        self._stretchOldGeometry, newGeometry))
                del self._stretchOldGeometry
            self._stretch = False
            self._stretchSide = None
            self.setCursor(Qt.ArrowCursor)


class symbolCircle(symbolShape):

    def __init__(self, centre: QPoint, end: QPoint):
        super().__init__()
        xlen = abs(end.x() - centre.x())
        ylen = abs(end.y() - centre.y())
        distance = math.sqrt(xlen ** 2 + ylen ** 2)
        
        self.calculateRadius(distance)

        self._centre = centre
        self._topLeft = self._centre - QPoint(self._radius, self._radius)
        self._rightBottom = self._centre + QPoint(self._radius, self._radius)
        self._end = self._centre + QPoint(self._radius, 0)  # along x-axis
        self._stretch = False
        self._startStretch = False

    def paint(self, painter, option, widget) -> None:
        if self.isSelected():
            painter.setPen(symlyr.selectedSymbolPen)
            self.setZValue(symlyr.selectedSymbolLayer.z)
            painter.drawEllipse(self._centre, 1, 1)
            if self._stretch:
                painter.setPen(symlyr.stretchSymbolPen)
                self.setZValue(symlyr.stretchSymbolLayer.z)
        else:
            painter.setPen(symlyr.symbolPen)
            self.setZValue(symlyr.symbolLayer.z)
        painter.drawEllipse(self._centre, self._radius, self._radius)

    def __repr__(self) -> str:
        return f"symbolCircle({self._centre},{self._end})"

    @property
    def radius(self):
        return self._radius

    @radius.setter
    def radius(self, radius: int):
        self.prepareGeometryChange()
        distance = float(radius)
        
        self.calculateRadius(distance)
        self._end = self._centre + QPoint(self._radius, 0)
        self._topLeft = self._centre - QPoint(self._radius, self._radius)
        self._rightBottom = self._centre + QPoint(self._radius, self._radius)

    @property
    def centre(self):
        return self._centre

    @centre.setter
    def centre(self, value: QPoint):
        self.prepareGeometryChange()
        if isinstance(value, QPoint):
            self._centre = value

    @property
    def end(self):
        return self._end

    @end.setter
    def end(self, value: QPoint):
        if isinstance(value, QPoint):
            self.prepareGeometryChange()
            self._end = value

    @property
    def rightBottom(self):
        return self._rightBottom

    @rightBottom.setter
    def rightBottom(self, value: QPoint):
        if isinstance(value, QPoint):
            self._rightBottom = value

    @property
    def topLeft(self):
        return self._topLeft

    @topLeft.setter
    def topLeft(self, value: QPoint):
        if isinstance(value, QPoint):
            self._topLeft = value

    def boundingRect(self) -> QRectF:
        return (
            QRectF(self._topLeft, self._rightBottom).normalized().adjusted(-2, -2,
                                                                           2, 2))

    def captureGeometry(self):
        return (QPoint(self._centre), self._radius)

    def restoreGeometry(self, state):
        centre, radius = state
        self.prepareGeometryChange()
        self._centre = QPoint(centre)
        self._radius = radius
        self._topLeft = self._centre - QPoint(self._radius, self._radius)
        self._rightBottom = self._centre + QPoint(self._radius, self._radius)
        self._end = self._centre + QPoint(self._radius, 0)
        self.update()

    def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mousePressEvent(event)
        if self.isSelected() and self._stretch:
            self.setFlag(QGraphicsItem.ItemIsMovable, False)
            self._stretchOldGeometry = self.captureGeometry()
            eventPos = event.pos().toPoint()
            distance = math.sqrt((eventPos.x() - self._centre.x()) ** 2 + (
                    eventPos.y() - self._centre.y()) ** 2)
            if distance == self._radius:
                self._startStretch = True
                self.setCursor(Qt.DragMoveCursor)

    def mouseMoveEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mouseMoveEvent(event)
        if self._startStretch:
            eventPos = event.pos().toPoint()
            distance = math.sqrt((eventPos.x() - self._centre.x()) ** 2 + (
                    eventPos.y() - self._centre.y()) ** 2)
            self.prepareGeometryChange()
            
            # Snap to grid
            if self.scene() and hasattr(self.scene(), 'snapTuple'):
                grid = self.scene().snapTuple[0]
                distance = round(distance / grid) * grid
            
            self._radius = int(distance)
            self._topLeft = self._centre - QPoint(self._radius, self._radius)
            self._rightBottom = self._centre + QPoint(self._radius, self._radius)
            self._end = self._centre + QPoint(self._radius, 0)

    def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mouseReleaseEvent(event)
        if self._startStretch:
            self._startStretch = False
            self._stretch = False
            newGeometry = self.captureGeometry()
            if (hasattr(self, '_stretchOldGeometry') and
                    newGeometry != self._stretchOldGeometry and
                    self.scene()):
                self.scene().undoStack.push(
                    _undoStack().undoStretchShape(self.scene(), self,
                                        self._stretchOldGeometry, newGeometry))
                del self._stretchOldGeometry
            self.setCursor(Qt.ArrowCursor)

    def calculateRadius(self, distance):
        self._radius = int(distance)


class symbolArc(symbolShape):
    """
    Class to draw arc shapes. Can have four directions.
    """

    arcTypes = ["Up", "Right", "Down", "Left"]
    sides = ["Left", "Right", "Top", "Bottom"]

    # Class-level flip lookup dicts for stretch operations (avoids per-event allocation)
    _H_ARC_FLIP = {"Right": "Left", "Left": "Right"}
    _V_ARC_FLIP = {"Up": "Down", "Down": "Up"}
    _H_SIDE_FLIP = {"Left": "Right", "Right": "Left"}
    _V_SIDE_FLIP = {"Top": "Bottom", "Bottom": "Top"}

    def __init__(self, start: QPoint, end: QPoint):
        super().__init__()
        self._start = start
        self._end = end
        self._rect = QRectF(self._start, self._end).normalized()
        self._arcLine = QLineF(self._start, self._end)
        self._arcAngle = 0
        self._width = self._rect.width()
        self._height = self._rect.height()
        self._pen = symlyr.symbolPen
        self._adjustment = int(self._pen.width() / 2)
        self._stretchSide = None
        self._findAngle()
        self._brect = QRectF(0, 0, 0, 0)

    def _findAngle(self):
        self._arcAngle = self._arcLine.angle()
        if 90 >= self._arcAngle >= 0:
            self._arcType = symbolArc.arcTypes[0]
        elif 180 >= self._arcAngle > 90:
            self._arcType = symbolArc.arcTypes[1]
        elif 270 >= self._arcAngle > 180:
            self._arcType = symbolArc.arcTypes[2]
        elif 360 > self._arcAngle > 270:
            self._arcType = symbolArc.arcTypes[3]

    @property
    def arcType(self):
        return self._arcType

    @arcType.setter
    def arcType(self, type: str):
        self.prepareGeometryChange()
        self._arcType = type

    def paint(self, painter, option, widget=None) -> None:
        if self.isSelected():
            painter.setPen(symlyr.selectedSymbolPen)
            painter.drawRect(self.bRect)
            self.setZValue(symlyr.selectedSymbolLayer.z)
            if self._stretch:
                painter.setPen(symlyr.stretchSymbolPen)
                self.setZValue(symlyr.stretchSymbolLayer.z)
                if self._stretchSide == symbolArc.sides[0]:
                    painter.drawLine(self._rect.topLeft(),
                                     self._rect.bottomLeft())
                elif self._stretchSide == symbolArc.sides[1]:
                    painter.drawLine(self._rect.topRight(),
                                     self._rect.bottomRight())
                elif self._stretchSide == symbolArc.sides[2]:
                    painter.drawLine(self._rect.topLeft(), self._rect.topRight())
                elif self._stretchSide == symbolArc.sides[3]:
                    painter.drawLine(self._rect.bottomLeft(),
                                     self._rect.bottomRight())
        else:
            painter.setPen(symlyr.symbolPen)
            self.setZValue(symlyr.symbolLayer.z)

        self.arcDraw(painter)

    def arcDraw(self, painter):
        # Define the mapping of arc types to starting angles
        ARC_ANGLES = {symbolArc.arcTypes[0]: 0, symbolArc.arcTypes[1]: 90,
                      symbolArc.arcTypes[2]: 180, symbolArc.arcTypes[3]: 270, }

        # Get the starting angle and draw the arc
        startAngle = ARC_ANGLES.get(self._arcType, 0) * 16
        painter.drawArc(self._rect, startAngle, 180 * 16)

    def boundingRect(self) -> QRectF:
        return self.bRect

    @property
    def bRect(self):
        brect = QRectF(0, 0, 0, 0)
        if self._arcType == symbolArc.arcTypes[0]:
            brect = QRectF(self._rect.left(), self._rect.top(),
                           self._rect.width(),
                           0.5 * self._rect.height()).adjusted(-2, -2, 2, 2)
        elif self._arcType == symbolArc.arcTypes[1]:
            brect = QRectF(self._rect.left(), self._rect.top(),
                           0.5 * self._rect.width(),
                           self._rect.height()).adjusted(-2, -2, 2, 2)
        elif self._arcType == symbolArc.arcTypes[2]:
            brect = QRectF(self._rect.left(),
                           self._rect.top() + self._rect.height() * 0.5,
                           self._rect.width(),
                           0.5 * self._rect.height()).adjusted(-2, -2, 2, 2)
        elif self._arcType == symbolArc.arcTypes[3]:
            brect = QRectF(self._rect.left() + 0.5 * self._rect.width(),
                           self._rect.top(), 0.5 * self._rect.width(),
                           self._rect.height()).adjusted(-2, -2, 2, 2)
        return brect

    @property
    def adjustment(self):
        return self._adjustment

    @property
    def rect(self):
        return self._rect

    @rect.setter
    def rect(self, arcRect: QRectF):
        self._rect = arcRect.normalized()

    def __repr__(self) -> str:
        return f"symbolArc({self._start},{self._end})"

    @property
    def start(self) -> QPoint:
        return self._start

    @start.setter
    def start(self, point: QPoint):
        assert isinstance(point, QPoint)
        self.prepareGeometryChange()
        self._start = point

    @property
    def end(self):
        return self._end

    @end.setter
    def end(self, point: QPoint):
        self.prepareGeometryChange()
        self._end = point
        self._arcLine = QLineF(self._start, self._end)
        self._arcAngle = self._arcLine.angle()
        self._findAngle()
        self._rect = QRectF(self._start, self._end).normalized()

    @property
    def width(self) -> int:
        return int(self.rect.width())

    @width.setter
    def width(self, width):
        self._width = width
        self.prepareGeometryChange()
        self.rect.setWidth(self._width)

    @property
    def height(self) -> int:
        return int(self.rect.height())

    @height.setter
    def height(self, height: int):
        self._height = height
        self.prepareGeometryChange()
        self.rect.setHeight(self._height)

    def captureGeometry(self):
        return (QRectF(self._rect), self._arcType, QPoint(self._start), QPoint(self._end))

    def restoreGeometry(self, state):
        rect, arcType, start, end = state
        self.prepareGeometryChange()
        self._rect = QRectF(rect)
        self._arcType = arcType
        self._start = QPoint(start)
        self._end = QPoint(end)
        self._arcLine = QLineF(self._start, self._end)
        self._arcAngle = self._arcLine.angle()
        self._findAngle()
        self.update()

    def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mousePressEvent(event)
        eventPos = event.pos().toPoint()
        if self._stretch:
            self.setFlag(QGraphicsItem.ItemIsMovable, False)
            self._stretchOldGeometry = self.captureGeometry()
            _T = 5  # hit tolerance in pixels
            if (abs(eventPos.x() - self._rect.left()) <= _T and
                    self._rect.top() - _T <= eventPos.y() <= self._rect.bottom() + _T):
                self.setCursor(Qt.CursorShape.SizeHorCursor)
                self._stretchSide = symbolArc.sides[0]
            elif (abs(eventPos.x() - self._rect.right()) <= _T and
                    self._rect.top() - _T <= eventPos.y() <= self._rect.bottom() + _T):
                self.setCursor(Qt.CursorShape.SizeHorCursor)
                self._stretchSide = symbolArc.sides[1]
            elif (abs(eventPos.y() - self._rect.top()) <= _T and
                    self._rect.left() - _T <= eventPos.x() <= self._rect.right() + _T):
                self.setCursor(Qt.CursorShape.SizeVerCursor)
                self._stretchSide = symbolArc.sides[2]
            elif (abs(eventPos.y() - self._rect.bottom()) <= _T and
                    self._rect.left() - _T <= eventPos.x() <= self._rect.right() + _T):
                self.setCursor(Qt.CursorShape.SizeVerCursor)
                self._stretchSide = symbolArc.sides[3]

    def mouseMoveEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mouseMoveEvent(event)
        if self._stretch and self._stretchSide is not None:
            self.prepareGeometryChange()
            eventPos = event.scenePos().toPoint()
            if self.scene():
                eventPos = self.scene().snapToGrid(eventPos)
            eventPos = self.mapFromScene(eventPos).toPoint()
            rect = QRectF(self._rect)
            if self._stretchSide == symbolArc.sides[0]:
                self.setCursor(Qt.CursorShape.SizeHorCursor)
                rect.setLeft(eventPos.x())
            elif self._stretchSide == symbolArc.sides[1]:
                self.setCursor(Qt.CursorShape.SizeHorCursor)
                rect.setRight(eventPos.x())
            elif self._stretchSide == symbolArc.sides[2]:
                self.setCursor(Qt.CursorShape.SizeVerCursor)
                rect.setTop(eventPos.y())
            elif self._stretchSide == symbolArc.sides[3]:
                self.setCursor(Qt.CursorShape.SizeVerCursor)
                rect.setBottom(eventPos.y())

            # Detect whether normalization will flip the rect (dragged edge crossed
            # the opposite edge). Both the arc type and the active stretch side must
            # be updated to reflect the new orientation so that dragging continues
            # smoothly and the arc renders correctly after the flip.
            if rect.width() < 0:
                # Horizontal flip: swap "Right" ↔ "Left" arc type and "Left" ↔ "Right" side
                self._arcType = symbolArc._H_ARC_FLIP.get(self._arcType, self._arcType)
                self._stretchSide = symbolArc._H_SIDE_FLIP.get(self._stretchSide, self._stretchSide)

            if rect.height() < 0:
                # Vertical flip: swap "Up" ↔ "Down" arc type and "Top" ↔ "Bottom" side
                self._arcType = symbolArc._V_ARC_FLIP.get(self._arcType, self._arcType)
                self._stretchSide = symbolArc._V_SIDE_FLIP.get(self._stretchSide, self._stretchSide)

            self._rect = rect.normalized()

            # Rebuild _start/_end from the normalized rect corners that correspond
            # to the (possibly flipped) arc type.
            if self._arcType == symbolArc.arcTypes[0]:      # "Up"
                self._start = self._rect.bottomLeft().toPoint()
                self._end = self._rect.topRight().toPoint()
            elif self._arcType == symbolArc.arcTypes[1]:    # "Right"
                self._start = self._rect.bottomRight().toPoint()
                self._end = self._rect.topLeft().toPoint()
            elif self._arcType == symbolArc.arcTypes[2]:    # "Down"
                self._start = self._rect.topRight().toPoint()
                self._end = self._rect.bottomLeft().toPoint()
            else:                                            # "Left"
                self._start = self._rect.topLeft().toPoint()
                self._end = self._rect.bottomRight().toPoint()
            self._arcLine = QLineF(self._start, self._end)

    def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mouseReleaseEvent(event)
        if self.stretch:
            newGeometry = self.captureGeometry()
            if (hasattr(self, '_stretchOldGeometry') and
                    newGeometry != self._stretchOldGeometry and
                    self.scene()):
                self.scene().undoStack.push(
                    _undoStack().undoStretchShape(self.scene(), self,
                                        self._stretchOldGeometry, newGeometry))
                del self._stretchOldGeometry
            self._stretch = False
            self._stretchSide = None
            self.setCursor(Qt.CursorShape.ArrowCursor)


class symbolLine(symbolShape):
    stretchSides = ("start", "end")
    _BOUNDING_OFFSET = 10
    _SHAPE_OFFSET = 2
    _ELLIPSE_SIZE = 2

    def __init__(self, start: QPoint, end: QPoint):
        super().__init__()
        self._end = end
        self._start = start
        self._stretch = False
        self._stretchSide = None
        self._pen = symlyr.symbolPen
        self._updateGeometry()
        self._horizontal = True

    def __repr__(self) -> str:
        return f"symbolLine({self._start}, {self._end})"

    def _updateGeometry(self):
        self._line = QLine(self._start, self._end)
        self._rect = QRect(self._start, self._end).normalized()

    def boundingRect(self) -> QRectF:
        return self._rect.adjusted(-self._BOUNDING_OFFSET, -self._BOUNDING_OFFSET,
                                   self._BOUNDING_OFFSET, self._BOUNDING_OFFSET, )

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        path.addRect(self._rect.adjusted(-self._SHAPE_OFFSET, -self._SHAPE_OFFSET,
                                         self._SHAPE_OFFSET,
                                         self._SHAPE_OFFSET, ))
        return path

    def paint(self, painter, option, widget) -> None:
        is_selected = self.isSelected()
        if is_selected:
            painter.setPen(symlyr.selectedSymbolPen)
            self.setZValue(symlyr.symbolLayer.z)

            if self._stretch:
                painter.setPen(symlyr.stretchSymbolPen)
                self.setZValue(symlyr.stretchSymbolLayer.z)
                # Draw stretch handles
                painter.drawEllipse(self._start, self._ELLIPSE_SIZE,
                                    self._ELLIPSE_SIZE)
                painter.drawEllipse(self._end, self._ELLIPSE_SIZE,
                                    self._ELLIPSE_SIZE)
        else:
            painter.setPen(symlyr.symbolPen)
            self.setZValue(symlyr.symbolLayer.z)

        painter.drawLine(self._line)

    @property
    def start(self):
        return self._start

    @start.setter
    def start(self, start: QPoint):
        if start != self._start:  # Only update if changed
            self.prepareGeometryChange()
            self._start = start
            self._updateGeometry()

    @property
    def end(self):
        return self._end

    @end.setter
    def end(self, end: QPoint):
        if end != self._end:  # Only update if changed
            self.prepareGeometryChange()
            self._end = end
            self._updateGeometry()

    @property
    def length(self):
        dx = self.start.x() - self._end.x()
        dy = self.start.y() - self._end.y()
        return math.hypot(dx, dy)

    def captureGeometry(self):
        return (QPoint(self._start), QPoint(self._end))

    def restoreGeometry(self, state):
        start, end = state
        self.prepareGeometryChange()
        self._start = QPoint(start)
        self._end = QPoint(end)
        self._updateGeometry()
        self.update()

    def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mousePressEvent(event)
        if self.isSelected() and self._stretch:
            self.setFlag(QGraphicsItem.ItemIsMovable, False)
            self._stretchOldGeometry = self.captureGeometry()
            eventPos = event.pos().toPoint()
            # Check if click is near start or end point
            if (eventPos - self._start).manhattanLength() <= self._ELLIPSE_SIZE:
                self._stretchSide = "start"
            elif (eventPos - self._end).manhattanLength() <= self._ELLIPSE_SIZE:
                self._stretchSide = "end"
            else:
                self._stretchSide = None

    def mouseMoveEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        if self._stretchSide:
            self.prepareGeometryChange()
            eventPos = event.scenePos().toPoint()
            if self.scene():
                eventPos = self.scene().snapToGrid(eventPos)
            eventPos = self.mapFromScene(eventPos).toPoint()

            if self._stretchSide == "start":
                self._start = eventPos
            else:
                self._end = eventPos

            self._updateGeometry()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        if self._stretchSide:
            newGeometry = self.captureGeometry()
            if (hasattr(self, '_stretchOldGeometry') and
                    newGeometry != self._stretchOldGeometry and
                    self.scene()):
                self.scene().undoStack.push(
                    _undoStack().undoStretchShape(self.scene(), self,
                                        self._stretchOldGeometry, newGeometry))
                del self._stretchOldGeometry
            self._stretch = False
        self._stretchSide = None
        super().mouseReleaseEvent(event)


class symbolPolygon(symbolShape):
    _NO_SELECTION = 999  # Constant for no selection
    _DEFAULT_CORNER = QPoint(99999, 99999)  # Constant for default corner
    _CORNER_SIZE = 5  # Size of corner markers

    def __init__(self, points: list):
        super().__init__()
        self._points = points
        self._polygon = QPolygonF(self._points)
        self._selectedCorner = QPoint(0, 0)
        self._selectedCornerIndex = self._NO_SELECTION
        self.setZValue(symlyr.symbolLayer.z)

    def __repr__(self) -> str:
        return f"symbolPolygon({self._points})"

    def paint(self, painter, option, widget) -> None:
        is_selected = self.isSelected()
        if is_selected:
            painter.setPen(symlyr.selectedSymbolPen)
            self.setZValue(symlyr.selectedSymbolLayer.z)
            if self._stretch:
                painter.setPen(symlyr.stretchSymbolPen)
                self.setZValue(symlyr.stretchSymbolLayer.z)
        else:
            painter.setPen(symlyr.symbolPen)
            self.setZValue(symlyr.symbolLayer.z)
        # Draw the main polygon first
        painter.drawPolygon(self._polygon)

        # Draw corner marker only if necessary
        if all((is_selected, self._stretch,
                self._selectedCorner != self._DEFAULT_CORNER)):
            painter.drawEllipse(self._selectedCorner, self._CORNER_SIZE,
                                self._CORNER_SIZE)

    def boundingRect(self) -> QRectF:
        # Small margin like the other shapes: clicks exactly on a vertex or
        # edge must still be delivered to the item for corner stretching.
        return self._polygon.boundingRect().adjusted(-2, -2, 2, 2)

    @property
    def polygon(self):
        return self._polygon

    @property
    def points(self) -> list:
        return self._points

    @points.setter
    def points(self, value: list):
        if value != self._points:  # Only update if points actually changed
            self.prepareGeometryChange()
            self._points = value
            self._updatePolygon()

    def _updatePolygon(self):
        self._polygon = QPolygonF(self._points)

    def addPoint(self, point: QPoint):
        self.prepareGeometryChange()
        self._points.append(point)
        self._updatePolygon()

    @property
    def tempLastPoint(self):
        return self._points[-1]

    @tempLastPoint.setter
    def tempLastPoint(self, value: QPoint):
        self.prepareGeometryChange()
        self._polygon = QPolygonF([*self._points, value])

    def _findNearestPoint(self, eventPos: QPoint) -> tuple[int, QPoint | None]:
        """Find the nearest point to the event position"""
        snapDistance = 10  # default
        if self.scene() and hasattr(self.scene(), 'snapTuple'):
            snapDistance = self.scene().snapTuple[0]
        for i, point in enumerate(self._points):
            if (eventPos - point).manhattanLength() <= snapDistance:
                return i, point
        return self._NO_SELECTION, None

    def captureGeometry(self):
        return [QPoint(point) for point in self._points]

    def restoreGeometry(self, state):
        self.prepareGeometryChange()
        self._points = [QPoint(point) for point in state]
        self._updatePolygon()
        self.update()

    def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mousePressEvent(event)
        if self._stretch:
            self.setFlag(QGraphicsItem.ItemIsMovable, False)
            eventPos = event.pos().toPoint()
            index, point = self._findNearestPoint(eventPos)
            if point is not None:
                self._stretchOldGeometry = self.captureGeometry()
                self._selectedCorner = point
                self._selectedCornerIndex = index

    def mouseMoveEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        if self._stretch and self._selectedCornerIndex != self._NO_SELECTION:
            eventPos = event.scenePos().toPoint()
            if self.scene():
                eventPos = self.scene().snapToGrid(eventPos)
            eventPos = self.mapFromScene(eventPos).toPoint()
            self._points[self._selectedCornerIndex] = eventPos
            self.prepareGeometryChange()
            self._updatePolygon()
            self._selectedCorner = eventPos
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mouseReleaseEvent(event)

        if self.stretch:
            newGeometry = self.captureGeometry()
            if (self._selectedCornerIndex != self._NO_SELECTION
                    and hasattr(self, '_stretchOldGeometry')
                    and newGeometry != self._stretchOldGeometry
                    and self.scene()):
                self.scene().undoStack.push(
                    _undoStack().undoStretchShape(self.scene(), self,
                                        self._stretchOldGeometry, newGeometry))
                del self._stretchOldGeometry
            self._resetStretchState()
            self._stretch = False

    def _resetStretchState(self):
        """Reset the stretch state of the polygon"""
        self._stretch = False
        self._stretchSide = None
        self.setCursor(Qt.ArrowCursor)
        self._selectedCorner = self._DEFAULT_CORNER
        self._selectedCornerIndex = self._NO_SELECTION


class schematicAnnotationMixin:
    lineStyles = ("solid", "dashed")

    def _initAnnotationStyle(self, lineStyle: str = "solid", lineWidth: int = 1,
                             note: str = ""):
        self._lineStyle = lineStyle if lineStyle in self.lineStyles else "solid"
        self._lineWidth = max(1, int(lineWidth))
        self._note = note or ""

    @property
    def note(self) -> str:
        """Free-form annotation text consumed by downstream tools; never
        displayed on the canvas beyond a small presence mark."""
        return self._note

    @note.setter
    def note(self, value: str):
        value = value or ""
        if value != self._note:
            if bool(value) != bool(self._note):
                self.prepareGeometryChange()
            self._note = value
            self.update()

    def _paintAnnotationNoteMark(self, painter) -> None:
        """Small page glyph at the shape's top-left indicating a note."""
        if not self._note:
            return
        topLeft = self.boundingRect().topLeft()
        x = topLeft.x() + 3.0
        y = topLeft.y() + 3.0
        painter.save()
        markPen = QPen(painter.pen())
        markPen.setWidth(1)
        markPen.setStyle(Qt.SolidLine)
        markPen.setCosmetic(True)
        painter.setPen(markPen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        # Page outline: rectangle with the top-right corner folded.
        painter.drawLine(QPointF(x, y), QPointF(x + 5, y))
        painter.drawLine(QPointF(x + 5, y), QPointF(x + 7, y + 2))
        painter.drawLine(QPointF(x + 7, y + 2), QPointF(x + 7, y + 9))
        painter.drawLine(QPointF(x + 7, y + 9), QPointF(x, y + 9))
        painter.drawLine(QPointF(x, y + 9), QPointF(x, y))
        painter.drawLine(QPointF(x + 5, y), QPointF(x + 5, y + 2))
        painter.drawLine(QPointF(x + 5, y + 2), QPointF(x + 7, y + 2))
        painter.restore()

    @property
    def lineStyle(self) -> str:
        return self._lineStyle

    @lineStyle.setter
    def lineStyle(self, value: str):
        if value in self.lineStyles and value != self._lineStyle:
            self._lineStyle = value
            self.update()

    @property
    def lineWidth(self) -> int:
        return self._lineWidth

    @lineWidth.setter
    def lineWidth(self, value: int):
        value = max(1, int(value))
        if value != self._lineWidth:
            self._lineWidth = value
            self.update()

    def _annotationBoundingRect(self, baseRect: QRectF) -> QRectF:
        """Grow the bounding rect so the note mark never paints outside it."""
        if getattr(self, "_note", ""):
            return baseRect.adjusted(0, 0, 10, 12)
        return baseRect

    def _annotationPen(self, selected: bool = False) -> QPen:
        basePen = schlyr.selectedTextPen if selected else schlyr.textPen
        pen = QPen(basePen)
        pen.setWidth(self._lineWidth)
        pen.setStyle(Qt.DashLine if self._lineStyle == "dashed" else Qt.SolidLine)
        pen.setCosmetic(True)
        return pen

    def _setAnnotationZValue(self, selected: bool = False):
        layer = schlyr.selectedTextLayer if selected else schlyr.textLayer
        self.setZValue(layer.z)


class schematicAnnotationLine(schematicAnnotationMixin, symbolLine):
    def __init__(self, start: QPoint, end: QPoint, lineStyle: str = "solid",
                 lineWidth: int = 1, note: str = ""):
        symbolLine.__init__(self, start, end)
        self._initAnnotationStyle(lineStyle, lineWidth, note)

    def __repr__(self) -> str:
        return f"schematicAnnotationLine({self._start}, {self._end})"

    def boundingRect(self) -> QRectF:
        return self._annotationBoundingRect(super().boundingRect())

    def paint(self, painter, option, widget=None) -> None:
        isSelected = self.isSelected()
        painter.setPen(self._annotationPen(isSelected))
        self._setAnnotationZValue(isSelected)
        if isSelected and self._stretch:
            painter.drawEllipse(self._start, self._ELLIPSE_SIZE,
                                self._ELLIPSE_SIZE)
            painter.drawEllipse(self._end, self._ELLIPSE_SIZE,
                                self._ELLIPSE_SIZE)
        painter.drawLine(self._line)
        self._paintAnnotationNoteMark(painter)


class schematicAnnotationRectangle(schematicAnnotationMixin, symbolRectangle):
    def __init__(self, start: QPoint, end: QPoint, lineStyle: str = "solid",
                 lineWidth: int = 1, note: str = ""):
        symbolRectangle.__init__(self, start, end)
        self._initAnnotationStyle(lineStyle, lineWidth, note)

    def __repr__(self) -> str:
        return f"schematicAnnotationRectangle({self._start}, {self._end})"

    def boundingRect(self) -> QRectF:
        return self._annotationBoundingRect(super().boundingRect())

    def paint(self, painter, option, widget=None) -> None:
        isSelected = self.isSelected()
        painter.setPen(self._annotationPen(isSelected))
        self._setAnnotationZValue(isSelected)
        painter.drawRect(self._rect)
        self._paintAnnotationNoteMark(painter)


class schematicAnnotationEllipse(schematicAnnotationMixin, symbolRectangle):
    def __init__(self, start: QPoint, end: QPoint, lineStyle: str = "solid",
                 lineWidth: int = 1, note: str = ""):
        symbolRectangle.__init__(self, start, end)
        self._initAnnotationStyle(lineStyle, lineWidth, note)

    def __repr__(self) -> str:
        return f"schematicAnnotationEllipse({self._start}, {self._end})"

    def boundingRect(self) -> QRectF:
        return self._annotationBoundingRect(super().boundingRect())

    def paint(self, painter, option, widget=None) -> None:
        isSelected = self.isSelected()
        painter.setPen(self._annotationPen(isSelected))
        self._setAnnotationZValue(isSelected)
        painter.drawEllipse(self._rect)
        self._paintAnnotationNoteMark(painter)


class schematicAnnotationCircle(schematicAnnotationMixin, symbolCircle):
    def __init__(self, centre: QPoint, end: QPoint, lineStyle: str = "solid",
                 lineWidth: int = 1, note: str = ""):
        symbolCircle.__init__(self, centre, end)
        self._initAnnotationStyle(lineStyle, lineWidth, note)

    def __repr__(self) -> str:
        return f"schematicAnnotationCircle({self._centre}, {self._end})"

    def boundingRect(self) -> QRectF:
        return self._annotationBoundingRect(super().boundingRect())

    def paint(self, painter, option, widget=None) -> None:
        isSelected = self.isSelected()
        painter.setPen(self._annotationPen(isSelected))
        self._setAnnotationZValue(isSelected)
        if isSelected:
            painter.drawEllipse(self._centre, 1, 1)
        painter.drawEllipse(self._centre, self._radius, self._radius)
        self._paintAnnotationNoteMark(painter)


class schematicAnnotationPolygon(schematicAnnotationMixin, symbolPolygon):
    def __init__(self, points: list, lineStyle: str = "solid",
                 lineWidth: int = 1, note: str = ""):
        symbolPolygon.__init__(self, points)
        self._initAnnotationStyle(lineStyle, lineWidth, note)

    def __repr__(self) -> str:
        return f"schematicAnnotationPolygon({self._points})"

    def boundingRect(self) -> QRectF:
        return self._annotationBoundingRect(super().boundingRect())

    def paint(self, painter, option, widget=None) -> None:
        isSelected = self.isSelected()
        painter.setPen(self._annotationPen(isSelected))
        self._setAnnotationZValue(isSelected)
        painter.drawPolygon(self._polygon)
        if all((isSelected, self._stretch,
                self._selectedCorner != self._DEFAULT_CORNER)):
            painter.drawEllipse(self._selectedCorner, self._CORNER_SIZE,
                                self._CORNER_SIZE)
        self._paintAnnotationNoteMark(painter)


class symbolPin(symbolShape):
    """
    symbol pin class definition for symbol drawing.
    """

    PIN_HEIGHT = 10
    PIN_WIDTH = 10
    TEXT_MARGIN = 10

    pinDirs = ["Input", "Output", "Inout"]
    pinTypes = ["Signal", "Ground", "Power", "Clock", "Digital", "Analog"]

    def __init__(self, start: QPoint, pinName: str, pinDir: str, pinType: str, ):
        super().__init__()

        self._start = start  # centre of pin
        self._pinName = pinName
        self._pinDir = pinDir
        self._pinType = pinType
        self._netExpr = ""  # inherited connection "[@name[:default]]"
        self._connected = False  # True if the pin is connected to a net.
        self._highlighted = False
        self._pinRectItem = QGraphicsRectItem(
            QRect(int(self._start.x() - self.PIN_WIDTH / 2),
                  int(self._start.y() - self.PIN_HEIGHT / 2), self.PIN_WIDTH,
                  self.PIN_HEIGHT, ))
        self._pinRectItem.setPen(symlyr.symbolPinPen)
        self._pinRectItem.setBrush(symlyr.symbolPinBrush)
        self._pinRectItem.setParentItem(self)
        self._pinRect = self._pinRectItem.rect().adjusted(-2, -2, 2, 2)
        self._pinNameItem = QGraphicsSimpleTextItem(self._pinName)
        self._pinNameItem.setZValue(symlyr.symbolPinLayer.z + 10)
        self._font = QFont("Arial", 10)

        self._pinNameItem.setFont(self._font)
        self._pinNameItem.setPos(self._start.x() - self.PIN_WIDTH / 2,
                                 self._start.y() - self.PIN_HEIGHT / 2 + self.TEXT_MARGIN, )
        self._pinNameItem.setBrush(symlyr.symbolPinBrush)
        # self._pinNameItem.setDefaultTextColor(pdk.symLayers.symbolPinLayer.bcolor)
        self._pinNameItem.setParentItem(self)
        self.setFiltersChildEvents(True)
        self.setHandlesChildEvents(True)
        self.setFlag(QGraphicsItem.ItemContainsChildrenInShape, True)

    def __str__(self):
        return f"symbolPin: {self._pinName} {self.mapToScene(self._start)}"

    def boundingRect(self) -> QRectF:
        return self.childrenBoundingRect()

    def paint(self, painter, option, widget=None) -> None:
        pass

    def __repr__(self) -> str:
        return f"pin({self._start},{self._pinName}, {self._pinDir}, {self._pinType})"

    # def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent) -> None:
    #     super().mouseReleaseEvent(event)

    def sceneEvent(self, event) -> bool:
        if self.scene() and hasattr(self.scene(), 'selectModes'):
            if hasattr(self.scene().selectModes, 'selectPin'):
                if not (self.scene().selectModes.selectPin or self.scene().selectModes.selectAll):
                    return False
        return super().sceneEvent(event)

    def itemChange(self, change, value):
        # if change == QGraphicsItem.ItemSceneHasChanged:
        #     # The scene change is complete
        #     if self.scene().__class__.__name__ == 'schematicScene':
        #         self._pinNameItem.setVisible(False)
        if change == QGraphicsItem.ItemSelectedHasChanged:
            if value:
                self.scene().selectedSymbolPin = self
            else:
                self.scene().selectedSymbolPin = None
        return super().itemChange(change, value)

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        path.addRect(self._pinRect)
        return path

    @property
    def start(self):
        return self._start

    @start.setter
    def start(self, start):
        self.prepareGeometryChange()
        self._start = start
        # Remove old rect item to avoid orphaned children
        if self._pinRectItem.scene():
            self._pinRectItem.scene().removeItem(self._pinRectItem)
        self._pinRectItem.setParentItem(None)
        self._pinRectItem = QGraphicsRectItem(
            QRect(int(self._start.x() - self.PIN_WIDTH / 2),
                  int(self._start.y() - self.PIN_HEIGHT / 2), self.PIN_WIDTH,
                  self.PIN_HEIGHT, ), self, )
        self._pinRectItem.setPen(symlyr.symbolPinPen)
        self._pinRectItem.setBrush(symlyr.symbolPinBrush)
        self._pinRect = self._pinRectItem.rect().adjusted(-2, -2, 2, 2)

    @property
    def pinName(self):
        return self._pinName

    @pinName.setter
    def pinName(self, pinName):
        if pinName != "":
            self.prepareGeometryChange()
            self._pinName = pinName

    @property
    def pinNameItem(self):
        return self._pinNameItem

    @property
    def pinDir(self):
        return self._pinDir

    @pinDir.setter
    def pinDir(self, direction: str):
        if direction in symbolPin.pinDirs:
            self._pinDir = direction

    @property
    def pinType(self):
        return self._pinType

    @pinType.setter
    def pinType(self, pintype: str):
        if pintype in self.pinTypes:
            self._pinType = pintype

    @property
    def netExpr(self) -> str:
        """Net expression ('[@name[:default]]') for inherited connections.

        Empty when unset; evaluated by connectivity.resolve."""
        return self._netExpr

    @netExpr.setter
    def netExpr(self, value: str):
        self._netExpr = value or ""
        scene = self.scene()
        if scene and hasattr(scene, "markConnectivityDirty"):
            scene.markConnectivityDirty()

    @property
    def connected(self):
        return self._connected

    @connected.setter
    def connected(self, value: bool):
        if isinstance(value, bool):
            self._connected = value

    @property
    def highlighted(self):
        return self._highlighted

    @highlighted.setter
    def highlighted(self, value: bool):
        if isinstance(value, bool):
            self._highlighted = value

    def toSchematicPin(self, start: QPoint):
        return schematicPin(start, self.pinName, self.pinDir, self.pinType)

    @property
    def flipTuple(self) -> Tuple[int, int]:
        return self._flipTuple

    @flipTuple.setter
    def flipTuple(self, flipState: Tuple[int, int]):
        self.prepareGeometryChange()
        # Get the current transformation
        transform = self.transform()
        # Apply the scaling
        transform.scale(*flipState)
        # Set the new transformation
        self.setTransform(transform)
        self._flipTuple = (transform.m11(), transform.m22())
        pinNameTransform, invertible = transform.inverted()
        if invertible:
            self._pinNameItem.setTransform(pinNameTransform)
        self.update()


class text(symbolShape):
    """
    This class is for text annotations on symbol or schematics.
    """

    textAlignments = ["Left", "Center", "Right"]
    textOrients = ["R0", "R90", "R180", "R270"]

    def __init__(self, start: QPoint, textContent: str, fontFamily: str,
                 fontStyle: str, textHeight: str, textAlign: str,
                 textOrient: str, ):
        super().__init__()
        self._start = start
        self._textContent = textContent
        self._textHeight = textHeight
        self._textAlign = textAlign
        self._textOrient = textOrient
        self._textFont = QFont(fontFamily)
        self._textFont.setStyleName(fontStyle)
        self._textFont.setPointSize(int(float(self._textHeight)))
        self._textFont.setKerning(True)
        self.setOpacity(1)
        self._fm = QFontMetrics(self._textFont)
        self._textOptions = QTextOption()
        self.setOrient()
        if self._textAlign == text.textAlignments[0]:
            self._textOptions.setAlignment(Qt.AlignmentFlag.AlignLeft)
        elif self._textAlign == text.textAlignments[1]:
            self._textOptions.setAlignment(Qt.AlignmentFlag.AlignCenter)
        elif self._textAlign == text.textAlignments[2]:
            self._textOptions.setAlignment(Qt.AlignmentFlag.AlignRight)
        self._rect = self._fm.boundingRect(QRect(0, 0, 400, 400),
                                           Qt.AlignmentFlag.AlignCenter,
                                           self._textContent)
        self._cachedBoundingRect = None

    def __repr__(self) -> str:
        return (
            f"text({self._start},{self._textContent}, {self._textFont.family()},"
            f" {self._textFont.style()}, {self._textHeight}, {self._textAlign},"
            f"{self._textOrient})")

    def sceneEvent(self, event) -> bool:
        if self.scene() and hasattr(self.scene(), 'selectModes'):
            if hasattr(self.scene().selectModes, 'selectText'):
                if not (self.scene().selectModes.selectText or self.scene().selectModes.selectAll):
                    return False
        return super().sceneEvent(event)

    def setOrient(self):
        if self._textOrient == text.textOrients[0]:
            self.setRotation(0)
        elif self._textOrient == text.textOrients[1]:
            self.setRotation(90)
        elif self._textOrient == text.textOrients[2]:
            self.setRotation(180)
        elif self._textOrient == text.textOrients[3]:
            self.setRotation(270)

    def flip(self, direction: str):
        currentTransform = self.transform()
        newTransform = QTransform()
        if direction == "x":
            currentTransform = newTransform.scale(-1, 1) * currentTransform
        elif direction == "y":
            currentTransform = newTransform.scale(1, -1) * currentTransform
        self.setTransform(currentTransform)

    def boundingRect(self) -> QRectF:
        if self._cachedBoundingRect is not None:
            return self._cachedBoundingRect
        alignFlag = Qt.AlignmentFlag.AlignLeft
        if self._textAlign == text.textAlignments[1]:
            alignFlag = Qt.AlignmentFlag.AlignCenter
        elif self._textAlign == text.textAlignments[2]:
            alignFlag = Qt.AlignmentFlag.AlignRight
        self._rect = self._fm.boundingRect(QRect(0, 0, 400, 400),
                                           alignFlag, self._textContent)
        self._cachedBoundingRect = QRectF(
            QRect(self._start.x(), self._start.y() - self._rect.height(),
                  self._rect.width(),
                  self._rect.height()).normalized().adjusted(-2, -2, 2, 2))
        return self._cachedBoundingRect

    def _invalidateBoundingRect(self):
        self._cachedBoundingRect = None

    def paint(self, painter, option, widget) -> None:
        painter.setFont(self._textFont)
        if option.state & QStyle.State_Selected:
            painter.setPen(schlyr.selectedTextPen)
            painter.drawRect(self.boundingRect().adjusted(2, 2, -2, -2))
            self.setZValue(schlyr.selectedTextLayer.z)
        else:
            painter.setPen(schlyr.textPen)
            self.setZValue(schlyr.textLayer.z)
        painter.drawText(self.boundingRect(), self._textContent,
                         o=self._textOptions)

    @property
    def start(self):
        return self._start

    @start.setter
    def start(self, value: QPoint):
        self.prepareGeometryChange()
        self._start = value
        self._invalidateBoundingRect()

    @property
    def textContent(self):
        return self._textContent

    @textContent.setter
    def textContent(self, inputText: str):
        if isinstance(inputText, str):
            self._textContent = inputText
            self._invalidateBoundingRect()
        else:
            self.scene().logger.error(f"Not a string: {inputText}")

    @property
    def fontFamily(self) -> str:
        return self._textFont.family()

    @fontFamily.setter
    def fontFamily(self, familyName):
        fontFamilies = QFontDatabase.families(QFontDatabase.Latin)
        fixedFamilies = [family for family in fontFamilies if
                         QFontDatabase.isFixedPitch(family)]
        if familyName in fixedFamilies:
            self._textFont.setFamily(familyName)
            self._fm = QFontMetrics(self._textFont)
            self._invalidateBoundingRect()
        else:
            self.scene().logger.error(f"Not a valid font name: {familyName}")

    @property
    def fontStyle(self) -> str:
        return self._textFont.styleName()

    @fontStyle.setter
    def fontStyle(self, value: str):
        if value in QFontDatabase.styles(self._textFont.family()):
            self._textFont.setStyleName(value)
            self._fm = QFontMetrics(self._textFont)
            self._invalidateBoundingRect()
        else:
            self.scene().logger.error(f"Not a valid font style: {value}")

    @property
    def textHeight(self) -> str:
        return self._textHeight

    @textHeight.setter
    def textHeight(self, value: int):
        fontSizes = [str(size) for size in
                     QFontDatabase.pointSizes(self._textFont.family(),
                                              self._textFont.styleName())]
        if value in fontSizes:
            self._textHeight = value
            self._textFont.setPointSize(int(float(value)))
            self._fm = QFontMetrics(self._textFont)
            self._invalidateBoundingRect()
        else:
            self.scene().logger.error(f"Not a valid font height: {value}")
            self.scene().logger.warning(f"Valid font heights are: {fontSizes}")

    @property
    def textFont(self) -> QFont:
        return self._textFont

    @textFont.setter
    def textFont(self, value: QFont):
        assert isinstance(value, QFont)
        self._textFont = value

    @property
    def textAlignment(self):
        return self._textAlign

    @textAlignment.setter
    def textAlignment(self, value):
        if value in text.textAlignments:
            self._textAlign = value
            self._invalidateBoundingRect()
        else:
            self.scene().logger.error(
                f"Not a valid text alignment value: {value}")

    @property
    def textOrient(self):
        return self._textOrient

    @textOrient.setter
    def textOrient(self, value):
        if value in text.textOrients:
            self._textOrient = value
        else:
            self.scene().logger.error(f"Not a valid text orientation: {value}")


class schematicSymbol(symbolShape):
    def __init__(self, shapes: list, attr: dict):
        super().__init__()
        self._shapes = shapes  # list of shapes in the symbol
        self._symattrs = attr  # parameters common to all instances of symbol
        self._counter = 0  # item's number on schematic
        self._libraryName = ""
        self._cellName = ""
        self._viewName = ""
        self._instanceName = ""
        self._netlistLine = ""
        self._labels: Dict[str, symbolLabel] = dict()  # dict of labels
        self._pins: Dict[str, symbolPin] = dict()  # dict of pins
        self._pinsCache = None  # cached ordered pins dict, invalidated on addShapes
        self._netlistIgnore: bool = False
        self._draft: bool = False
        self._netSet: dict = {}  # inherited-connection overrides {name: net}
        self._instProps: dict = dict()  # instance-specific properties
        self._pinLocations: dict[
            str, Union[QRect, QRectF]] = dict()  # pinName: pinRect
        self.pinNetMap: dict[str, str] = dict()  # pinName: netName
        self._snapLines: dict[symbolPin, set[net.guideLine]] = dict()

        self._pinNetDict: dict[symbolPin, set[net.schematicNet]] = dict()
        self._removedNets: list = []
        self._cachedShape: Optional[QPainterPath] = None
        self._cachedBoundingRect: Optional[QRectF] = None
        self._setup_graphics()
        self.addShapes()
        self._start = self.childrenBoundingRect().bottomLeft()
        # self.sceneRect = QRectF(0,0,0,0)

    def _setup_graphics(self):
        """Setup graphics item properties"""
        self.setFiltersChildEvents(True)
        self.setHandlesChildEvents(True)
        self.setFlag(QGraphicsItem.ItemContainsChildrenInShape, True)

    def sceneEvent(self, event) -> bool:
        scene = self.scene()
        if scene is None:
            return False
        if not (scene.selectModes.selectDevice or scene.selectModes.selectAll):
            return False
        return super().sceneEvent(event)

    def addShapes(self):
        self._pinsCache = None  # invalidate pins cache
        self._cachedShape = None  # invalidate shape cache
        self._cachedBoundingRect = None  # invalidate bounding rect cache
        for item in self._shapes:
            item.setFlag(QGraphicsItem.ItemIsSelectable, False)
            item.setFlag(QGraphicsItem.ItemStacksBehindParent, True)
            item.setParentItem(self)
            if isinstance(item, symbolPin):
                self._pins[item.pinName] = item
            elif isinstance(item, symbolLabel):
                self._labels[item.labelName] = item

    def __repr__(self) -> str:
        return f"schematicSymbol({self._instanceName})"

    def shape(self) -> QPainterPath:
        if self._cachedShape is not None:
            return self._cachedShape

        path = QPainterPath()
        validTypes = (symbolRectangle, symbolLine, symbolArc, symbolCircle,
                      symbolPolygon)

        bounding_rect = QRectF()
        for item in self.childItems():
            if isinstance(item, validTypes):
                bounding_rect = bounding_rect.united(item.sceneBoundingRect())

        if not bounding_rect.isNull():
            path.addRect(self.mapRectFromScene(bounding_rect))

        self._cachedShape = path
        return path

    def itemChange(self, change: QGraphicsItem.GraphicsItemChange, value):
        if not (scene := self.scene()):
            return super().itemChange(change, value)

        # if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange:
        #     self.sceneRect = self.sceneBoundingRect().adjusted(-5,-5,5,5)
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            self._cachedShape = None  # invalidate on move (uses scene coords)
            self._finishSnapLines()
            self._snapLines = dict()
            # self.scene().invalidate(self.sceneRect, QGraphicsScene.BackgroundLayer)
        elif change == QGraphicsItem.GraphicsItemChange.ItemSelectedHasChanged:
            if scene.editModes.selectItem:
                scene.selectedSymbol = self if value else None

        return super().itemChange(change, value)

    def generatePinNetDict(self):
        self._pinNetDict = dict()
        if not self.scene():
            return
        snapDist = min(self.scene().snapTuple)
        allNets = self.scene().findSceneNetsSet()
        # Exclude nets that are in the same move group (they move with us)
        moveGroup = getattr(self.scene(), 'selectedItemGroup', None)
        if moveGroup:
            coSelectedNets = {item for item in moveGroup.childItems()
                             if isinstance(item, net.schematicNet)}
            allNets -= coSelectedNets
        for pinItem in self._pins.values():
            netSet: set[net.schematicNet] = set()
            pinScenePos = pinItem.mapToScene(pinItem.start).toPoint()
            for netItem in allNets:
                for endPoint in netItem.sceneEndPoints:
                    if (pinScenePos - endPoint).manhattanLength() <= snapDist:
                        netSet.add(netItem)
                        break
            self._pinNetDict[pinItem] = netSet

    def initializeSnapLines(self, scene):
        self._snapLines = dict()
        self._removedNets = []  # Store removed nets for composite undo
        sceneGrid = min(scene.snapTuple)
        alreadyRemovedNets = set()  # Track nets already removed (shared across pins)
        for pinItem, netSet in self._pinNetDict.items():
            if not netSet:
                continue
            snapLinesSet: set[net.guideLine] = set()
            startPoint = pinItem.mapToScene(pinItem.start).toPoint()
            for netItem in netSet:
                if netItem in alreadyRemovedNets:
                    continue  # Already processed by another pin
                endPoint = None
                for point in netItem.sceneEndPoints:
                    if (startPoint - point).manhattanLength() <= sceneGrid:
                        endPoint = netItem.sceneOtherEnd(point)
                        break
                if endPoint:
                    snapLine = net.guideLine(startPoint, endPoint)
                    snapLine.inherit(netItem)
                    snapLinesSet.add(snapLine)
                    # Remove net from scene without pushing to undo stack;
                    # the composite undo in _finishSnapLines will handle it.
                    scene.removeItem(netItem)
                    scene.itemsRefSet.discard(netItem)
                    self._removedNets.append(netItem)
                    alreadyRemovedNets.add(netItem)
                    scene.addItem(snapLine)
            self._snapLines[pinItem] = snapLinesSet

    def updateSnapLines(self):
        """Update guide line start points to track each pin's current scene position.

        Called on every mouse-move event while the symbol is being dragged.
        Each guideLine's p1 (start) tracks the associated pin's scene position
        while p2 (far endpoint) remains fixed at the original net's non-coincident endpoint.
        """
        for pin, snapLinesSet in self._snapLines.items():
            if not snapLinesSet:
                continue
            # Get the pin's current scene position (tracks the moving symbol)
            pinScenePos = pin.mapToScene(pin.start).toPoint()
            for snapLine in list(snapLinesSet):  # Iterate over a copy
                # p2 is the fixed far endpoint (non-coincident end of the original net)
                farEnd = snapLine.line().p2().toPoint()
                newLine = QLineF(pinScenePos, farEnd)

                if newLine.length() >= 1:
                    # Update guideLine start point to track the pin's new position
                    snapLine.draftLine = newLine
                else:
                    # Pin has reached the far endpoint; remove the guide line
                    self.scene().removeItem(snapLine)
                    snapLinesSet.remove(snapLine)

    def _finishSnapLines(self):
        if self._snapLines:
            try:
                scene = self.scene()
                allNewNets = []
                for snapLinesSet in self._snapLines.values():
                    for snapLine in snapLinesSet:
                        if snapLine.scene() is None:
                            continue  # Already removed (e.g. by updateSnapLines)
                        p1 = snapLine.line().p1().toPoint()
                        p2 = snapLine.line().p2().toPoint()
                        if p1 == p2:
                            # Zero-length: pin reached the far endpoint.
                            # Just remove the guideLine without creating segments.
                            scene.removeItem(snapLine)
                            continue
                        newNets = scene.addStretchWires(
                            p1, p2, snapLine.horizontalFirst)
                        if newNets:
                            for netItem in newNets:
                                netItem.inherit(snapLine)
                                netItem.width = snapLine.width
                            allNewNets.extend(newNets)
                        scene.removeItem(snapLine)
                # Push a single addDeleteShapesUndo capturing all net replacements.
                # The removed original nets were stored during initializeSnapLines.
                removedNets = getattr(self, '_removedNets', [])
                if allNewNets or removedNets:
                    undoCommand = _undoStack().addDeleteShapesUndo(
                        scene, allNewNets, removedNets)
                    scene.undoStack.push(undoCommand)
                self._snapLines = dict()
                self._removedNets = []
            except Exception as e:
                # Log error but continue processing other guidelines
                if self.scene():
                    self.scene().logger.error(
                        f"Error processing snap lines: {e}")

    def paint(self, painter, option, widget) -> None:
        # The shape() method is expensive. It's better to use boundingRect()
        # which is cached by Qt's graphics framework.
        shapeBoundingRect = self.boundingRect().adjusted(5, 5, -5, -5)

        is_selected = option.state & QStyle.State_Selected

        if is_selected:
            painter.setPen(symlyr.selectedSymbolPen)
            painter.drawRect(shapeBoundingRect)
        elif self._draft:
            painter.setPen(symlyr.draftPen)
            painter.drawRect(shapeBoundingRect)

        if self.netlistIgnore:
            painter.setPen(schlyr.ignoreSymbolPen)
            painter.drawLine(shapeBoundingRect.topLeft(),
                             shapeBoundingRect.bottomRight())
            painter.drawLine(shapeBoundingRect.bottomLeft(),
                             shapeBoundingRect.topRight())

    def boundingRect(self) -> QRectF:
        if self._cachedBoundingRect is not None:
            return self._cachedBoundingRect
        self._cachedBoundingRect = self.childrenBoundingRect()
        return self._cachedBoundingRect

    def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mousePressEvent(event)

        for pinItem in self._pins.values():
            if pinItem.contains(self.mapToItem(pinItem, event.pos())):
                self.scene().selectedSymbolPin = pinItem
                pinItem.highlighted = True
                pinItem.mousePressEvent(event)
                return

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

    # TODO: figure out what is wrong here
    @instanceName.setter
    def instanceName(self, value: str):
        """
        If instance name is changed and [@instName] label exists, change it too.
        """
        self._instanceName = value
        if self.labels.get("instanceName", None):
            self.labels["instanceName"].labelValue = value
            self.labels["instanceName"].update()

    @property
    def counter(self) -> int:
        return self._counter

    @counter.setter
    def counter(self, value: int):
        assert isinstance(value, int)
        self._counter = value

    @property
    def angle(self):
        return self._angle

    @angle.setter
    def angle(self, value: float):
        self.setRotation(value)
        self._angle = value
        # for label in self.labels.values():
        #     label.angle = -value

    @property
    def labels(self):
        return self._labels  # dictionary

    @property
    def pins(self):
        """
        Returns a dictionary of pins, ordered by the pinOrder attribute if it exists.
        """
        if self._pinsCache is not None:
            return self._pinsCache

        pinOrder = self.symattrs.get("pinOrder")
        if not pinOrder:
            self._pinsCache = self._pins
            return self._pinsCache
        outputDict = OrderedDict()
        for key in pinOrder.split(","):
            key = key.strip()
            if key in self._pins:
                outputDict[key] = self._pins[key]
        self._pinsCache = outputDict
        return self._pinsCache

    @property
    def shapes(self):
        return self._shapes

    @shapes.setter
    def shapes(self, shapeList: list):
        self.prepareGeometryChange()
        self._shapes = shapeList
        self.addShapes()

    @property
    def symattrs(self):
        return self._symattrs

    @symattrs.setter
    def symattrs(self, attrDict: dict):
        self._symattrs = attrDict
        self._paramDefsCache = None

    @property
    def paramDefs(self) -> list:
        """Typed parameter definitions declared on the symbol (CDF-lite).

        Parsed from the reserved ``paramDefs`` symattr; empty when the
        symbol declares none."""
        from revedaEditor.common import params as prm
        cache = getattr(self, "_paramDefsCache", None)
        if cache is None:
            cache = prm.paramDefsFromSymattrs(self._symattrs)
            self._paramDefsCache = cache
        return cache

    @property
    def netSet(self) -> dict:
        """Inherited-connection overrides {exprName: localNetName}.

        Persisted as the ``nst`` field on ``sys`` records; binds net
        expressions inside this instance's subcircuit during hierarchical
        netlisting (see connectivity/netexpr.py)."""
        return self._netSet

    @netSet.setter
    def netSet(self, value):
        from revedaEditor.connectivity.netexpr import parseNetSet
        self._netSet = parseNetSet(value)
        scene = self.scene()
        if scene and hasattr(scene, "markConnectivityDirty"):
            scene.markConnectivityDirty()

    @property
    def instProps(self):
        return self._instProps

    @property
    def netlistIgnore(self) -> bool:
        return self._netlistIgnore

    @netlistIgnore.setter
    def netlistIgnore(self, value: bool):
        assert isinstance(value, bool)
        self._netlistIgnore = value

    @property
    def flipTuple(self) -> Tuple[int, int]:
        return self._flipTuple

    @flipTuple.setter
    def flipTuple(self, flipState: Tuple[int, int]):
        self.prepareGeometryChange()

        transform = self.transform()
        transform.scale(*flipState)
        self.setTransform(transform)
        self._flipTuple = (transform.m11(), transform.m22())
        inverseTransform, invertible = transform.inverted()

        if not invertible:
            return
        if self.flipTuple[0] < 0:  # Only shift if horizontally flipped
            inverseTransform.translate(-10, 0)
        for pin in self._pins.values():
            pin.pinNameItem.setTransform(inverseTransform)
        if self.flipTuple[0] < 0:  # Only shift if horizontally flipped
            inverseTransform.translate(-20, 0)
        for label in self.labels.values():
            label.setTransform(inverseTransform)

    def reload(self):
        """Reload the symbol definition from disk, preserving instance state.

        Called when the underlying symbol view file has changed and this instance
        needs to reflect the updated shapes/pins/labels.
        """
        scene = self.scene()
        if scene is None:
            return

        libraryDict = scene.libraryDict
        libraryPath = libraryDict.get(self._libraryName)
        if libraryPath is None:
            return

        file = libraryPath.joinpath(self._cellName, f'{self._viewName}.json')
        if not file.exists():
            return

        try:
            import orjson
            with open(file, "rb") as f:
                jsonItems = orjson.loads(f.read())
        except (Exception,):
            return

        if not jsonItems or len(jsonItems) < 3:
            return

        # Preserve instance-specific state
        savedPos = self.pos()
        savedAngle = self._angle
        savedFlip = self._flipTuple
        savedCounter = self._counter
        savedInstanceName = self._instanceName
        savedNetlistIgnore = self._netlistIgnore
        savedNetlistLine = self._netlistLine
        # Save current label values and visibility
        savedLabelDict = {}
        for labelName, labelItem in self._labels.items():
            savedLabelDict[labelName] = (
                labelItem.labelValue,
                labelItem.labelVisible,
            )

        # Remove existing child items (shapes, labels, pins)
        self.prepareGeometryChange()
        for child in list(self.childItems()):
            child.setParentItem(None)
            if child.scene():
                child.scene().removeItem(child)

        # Reset internal collections
        self._shapes = []
        self._labels = {}
        self._pins = {}
        # Clear cached pins property so it rebuilds
        self._pinsCache = None

        # Rebuild shapes from JSON
        from revedaEditor.fileio.loadJSON import symbolItems
        symbolAttributes = {}
        itemShapes = []
        symbolItemFactory = symbolItems(scene)
        for jsonItem in jsonItems[2:]:  # skip first two entries
            if jsonItem.get("type") == "attr":
                symbolAttributes[jsonItem["nam"]] = jsonItem["def"]
            else:
                shape = symbolItemFactory.create(jsonItem)
                if shape is not None:
                    itemShapes.append(shape)

        # Apply new shapes (this also sets up pins and labels via addShapes)
        self._symattrs = symbolAttributes
        self.shapes = itemShapes

        # Restore label values from saved state
        for labelName, labelItem in self._labels.items():
            if labelName in savedLabelDict:
                labelItem.labelValue = savedLabelDict[labelName][0]
                labelItem.labelVisible = savedLabelDict[labelName][1]

        # Re-run label definitions
        for labelItem in self._labels.values():
            labelItem.labelDefs()

        # Restore instance state
        self.setPos(savedPos)
        self._angle = 0
        self._flipTuple = (1, 1)
        self.setTransform(QTransform())
        self.angle = savedAngle
        self.flipTuple = savedFlip

        self._start = self.childrenBoundingRect().bottomLeft()
        self.update()

    @property
    def start(self):
        return self._start.toPoint()


class schematicPinPolygon(QGraphicsPolygonItem):
    def __init__(self, polygon: Union[QPolygonF, QPolygon],
                 parent: QGraphicsScene):
        self._polygon = polygon
        self._parent = parent
        super().__init__(self._polygon, self._parent)

    def paint(self, painter, option, widget=...):
        if self.isSelected():
            painter.setPen(schlyr.selectedSchematicPinPen)
            painter.setBrush(schlyr.selectedSchematicPinBrush)
        else:
            painter.setPen(schlyr.schematicPinPen)
            painter.setBrush(schlyr.schematicPinBrush)
        painter.drawPolygon(self._polygon)


class schematicPin(symbolShape):
    """
    schematic pin class.
    """

    pinDirs = ["Input", "Output", "Inout"]
    pinTypes = ["Signal", "Ground", "Power", "Clock", "Digital", "Analog"]
    PIN_WIDTH = 40
    PIN_HEIGHT = 20
    TEXT_MARGIN = 10

    def __init__(self, start: QPoint, pinName: str, pinDir: str, pinType: str, ):
        super().__init__()
        self._start = start
        # self.setPos(start)
        self._pinName = pinName
        self._pinDir = pinDir
        self._pinType = pinType
        self._netExpr = ""  # inherited connection "[@name[:default]]"
        self._pinNetSet: set[net.schematicNet] = set()
        self._snapLines: set[net.guideLine] = set()
        self._removedNets: list = []
        self._font = QFont("Arial", 12)
        self._updateTextMetrics()
        self._pinItem = schematicPinPolygon(self.pinPolygon, self)
        self._centre = self._pinItem.boundingRect().center()
        self._textItem = QGraphicsSimpleTextItem(self._pinName, self)
        self._textItem.setFont(self._font)
        self._textItem.setPos(self._centre.x(), self._centre.y())
        self._textItem.setBrush(QBrush(schlyr.schematicPinNameLayer.bcolor))
        self._textItem.setParentItem(self)
        self.setFiltersChildEvents(True)
        self.setHandlesChildEvents(True)
        self.setFlag(QGraphicsItem.ItemContainsChildrenInShape, True)
        self.flipTuple = (1, 1)

    def _updateTextMetrics(self):
        self.metrics = QFontMetrics(
            self._font)  # self._textHeight = self.metrics.height()

    def setFont(self, font):
        self._font = font
        self._updateTextMetrics()
        self.prepareGeometryChange()

    def __repr__(self) -> str:
        return (f"schematicPin({self._start}, {self._pinName}, {self._pinDir}, "
                f"{self._pinType})")

    def sceneEvent(self, event) -> bool:
        scene = self.scene()
        if scene is None:
            return False
        if not (scene.selectModes.selectPin or scene.selectModes.selectAll):
            return False
        return super().sceneEvent(event)

    def paint(self, painter, option, widget) -> None:
        if self.isSelected():
            painter.setPen(schlyr.selectedSchematicPinPen)
            painter.drawRect(self.childrenBoundingRect())
        self.setZValue(schlyr.schematicPinLayer.z)

    @property
    def pinPolygon(self):
        x, y = self._start.x(), self._start.y()
        hw, hh = self.PIN_WIDTH / 2, self.PIN_HEIGHT / 2

        polygons = {
            "Input": [(-hh, -hh), (hh, -hh), (hw, 0), (hh, hh), (-hh, hh)],
            "Output": [(-hw, 0), (-hh, -hh), (hh, -hh), (hh, hh), (-hh, hh)],
            "Inout": [(-hw, 0), (-hh, -hh), (hh, -hh), (hw, 0), (hh, hh),
                      (-hh, hh)]
        }

        return QPolygonF(
            [QPoint(x + dx, y + dy) for dx, dy in polygons[self.pinDir]])

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemSelectedHasChanged:
            if value:
                self.scene().selectedPin = self
            else:
                self.scene().selectedPin = None
        elif change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            self._finishSnapLines()
            self._snapLines = set()
        return super().itemChange(change, value)

    def boundingRect(self) -> QRectF:
        return self.childrenBoundingRect()

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        # Add a shape for the pin
        pin_rect = (QRect(self._start.x() - self.PIN_WIDTH / 2,
                          self._start.y() - self.PIN_HEIGHT / 2, self.PIN_WIDTH,
                          self.PIN_HEIGHT, ).normalized().adjusted(-5, -5, 5, 5))

        path.addRect(pin_rect)
        return path

    def generatePinNetDict(self):
        # unfortunate choice of method name to be compatible with schematicSymbol
        # implementation
        self._pinNetSet = set()

        scene = self.scene()
        if not scene:
            return

        # Use _start (electrical connection point) not _centre (visual center).
        # findConnectPoints snaps nets to mapToScene(_start), so we must match.
        connectPoint = self.mapToScene(self._start).toPoint()
        snapDist = min(scene.snapTuple)

        allNets = scene.findSceneNetsSet()
        # Exclude nets that are in the same move group (they move with us)
        moveGroup = getattr(scene, 'selectedItemGroup', None)
        if moveGroup:
            coSelectedNets = {item for item in moveGroup.childItems()
                             if isinstance(item, net.schematicNet)}
            allNets -= coSelectedNets

        for netItem in allNets:
            for endPoint in netItem.sceneEndPoints:
                if (connectPoint - endPoint).manhattanLength() <= snapDist:
                    self._pinNetSet.add(netItem)
                    break

    def initializeSnapLines(self, scene):
        self._snapLines = set()
        self._removedNets = []  # Store removed nets for composite undo

        if not self._pinNetSet:
            return None

        # Use _start (electrical connection point), consistent with findConnectPoints
        connectPoint = self.mapToScene(self._start).toPoint()
        snapDist = min(scene.snapTuple)

        for netItem in self._pinNetSet:
            endPoint = None
            for point in netItem.sceneEndPoints:
                if (connectPoint - point).manhattanLength() <= snapDist:
                    endPoint = netItem.sceneOtherEnd(point)
                    break
            if endPoint:
                # Skip guideLine creation if length < 1 scene unit
                lineLength = (connectPoint - endPoint).manhattanLength()
                if lineLength < 1:
                    continue
                snapLine = net.guideLine(connectPoint, endPoint)
                snapLine.inherit(netItem)
                self._snapLines.add(snapLine)
                # Remove net from scene without pushing to undo stack;
                # the composite undo macro in mouseReleaseEvent will handle it.
                scene.removeItem(netItem)
                scene.itemsRefSet.discard(netItem)
                self._removedNets.append(netItem)
                scene.addItem(snapLine)

    def updateSnapLines(self):
        if not self._snapLines:
            return None
        # Use _start (electrical connection point), not _centre
        pinConnectPoint = self.mapToScene(self._start).toPoint()
        for snapLine in list(self._snapLines):  # Iterate over a copy
            current_end = snapLine.draftLine.p2()
            new_line = QLineF(pinConnectPoint, current_end)

            # Only update if there's a significant change
            if (new_line.length() > 1  # Avoid very short lines
                    and (abs(new_line.dx()) > 1 or abs(
                        new_line.dy()) > 1)):  # Avoid unnecessary updates
                snapLine.draftLine = new_line
            else:
                # Remove unnecessary lines
                self.scene().removeItem(snapLine)
                self._snapLines.discard(snapLine)

    def _finishSnapLines(self):
        if self._snapLines:
            try:
                scene = self.scene()
                if not scene:
                    return
                allNewNets = []
                for snapLine in self._snapLines:
                    if snapLine.scene() is None:
                        continue  # Already removed (e.g. by updateSnapLines)
                    p1 = snapLine.line().p1().toPoint()
                    p2 = snapLine.line().p2().toPoint()

                    if p1 == p2:
                        # Pin reached far endpoint: remove without creating segments
                        scene.removeItem(snapLine)
                        continue

                    # Create manhattan-routed replacement segments
                    newNets = scene.addStretchWires(p1, p2)
                    if newNets:
                        for netItem in newNets:
                            netItem.inherit(snapLine)
                        allNewNets.extend(newNets)
                    scene.removeItem(snapLine)
                # Push a single addDeleteShapesUndo capturing all net replacements.
                removedNets = getattr(self, '_removedNets', [])
                if allNewNets or removedNets:
                    undoCommand = _undoStack().addDeleteShapesUndo(
                        scene, allNewNets, removedNets)
                    scene.undoStack.push(undoCommand)
                self._snapLines = set()
                self._removedNets = []
            except Exception as e:
                # Log error but continue processing other guidelines
                if self.scene():
                    self.scene().logger.error(
                        f"Error processing snap lines: {e}")

    # def findPinNetIndexTuples(self, ) -> List[
    #     Tuple["schematicPin", "net.schematicNet", int]]:
    #     # Use a list instead of a set for better performance if order doesn't matter
    #     self._pinNetIndexTupleSet = []
    #
    #     # Create a slightly larger rectangle around the pin for collision detection
    #     pin_rect = QRectF(self._start.x() - 5, self._start.y() - 5, 10, 10)
    #     pin_scene_rect = self.mapRectToScene(pin_rect)
    #
    #     # Use a QPainterPath for more accurate collision detection
    #     pin_path = QPainterPath()
    #     pin_path.addRect(pin_scene_rect)
    #
    #     # Find all items that collide with the pin's path
    #     colliding_items = self.scene().items(pin_path)
    #
    #     # Filter for SchematicNet items and process them
    #     for item in colliding_items:
    #         if isinstance(item, net.schematicNet):
    #             for index, end_point in enumerate(item.sceneEndPoints):
    #                 if pin_scene_rect.contains(end_point):
    #                     self._pinNetIndexTupleSet.append(
    #                         pinNetIndexTuple(self, item, index))
    #                     break  # Assume only one end of a net can connect to a pin
    #
    #     return self._pinNetIndexTupleSet

    def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mousePressEvent(event)
        # self.findPinNetIndexTuples()
        # for tupleItem in self._pinNetIndexTupleSet:
        #     self._snapLines = set()
        #     snapLine = net.guideLine(self.mapToScene(self.start),
        #                              tupleItem.net.sceneEndPoints[
        #                                  tupleItem.netEndIndex - 1], )
        #     snapLine.inherit(tupleItem.net)
        #
        #     self.scene().addItem(snapLine)
        #     self._snapLines.add(snapLine)
        #     self.scene().removeItem(tupleItem.net)

    def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mouseReleaseEvent(event)
        # lines: list[net.schematicNet] = []
        # if hasattr(self, "snapLines"):
        #     for snapLine in self._snapLines:
        #         lines = self.scene().addStretchWires(
        #             self.mapToScene(self.start).toPoint(),
        #             snapLine.mapToScene(snapLine.line().p2()).toPoint(), )
        #         if lines:
        #             for line in lines:
        #                 line.inherit(snapLine)
        #             self.scene().addListUndoStack(lines)
        #         self.scene().removeItem(snapLine)
        # self._snapLines = dict()

    def mouseMoveEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mouseMoveEvent(event)
        if self._snapLines:
            for snapLine in self._snapLines:
                snapLine.setLine(
                    QLineF(snapLine.mapFromScene(self.mapToScene(self.start)),
                           snapLine.line().p2(), ))

    def toSymbolPin(self, start: QPoint):
        return symbolPin(start, self.pinName, self.pinDir, self.pinType)

    @property
    def start(self):
        return self._start

    @start.setter
    def start(self, start):
        self.prepareGeometryChange()
        self._pinItem.setPos(self.mapToScene(start).toPoint())
        self._textItem.setPos(start.x(), start.y())
        self._start = start

    @property
    def pinName(self):
        return self._pinName

    @pinName.setter
    def pinName(self, pinName):
        if pinName != "":
            self._pinName = pinName

    @property
    def pinDir(self):
        return self._pinDir

    @pinDir.setter
    def pinDir(self, direction: str):
        if direction in self.pinDirs:
            self._pinDir = direction

    @property
    def pinType(self):
        return self._pinType

    @pinType.setter
    def pinType(self, pintype: str):
        if pintype in self.pinTypes:
            self._pinType = pintype

    @property
    def netExpr(self) -> str:
        """Net expression ('[@name[:default]]') for inherited connections.

        Empty when unset; evaluated by connectivity.resolve."""
        return self._netExpr

    @netExpr.setter
    def netExpr(self, value: str):
        self._netExpr = value or ""
        scene = self.scene()
        if scene and hasattr(scene, "markConnectivityDirty"):
            scene.markConnectivityDirty()

    @property
    def flipTuple(self) -> Tuple[int, int]:
        return self._flipTuple

    @flipTuple.setter
    def flipTuple(self, flipState: Tuple[int, int]):
        self.prepareGeometryChange()
        # Get the current transformation
        transform = self._pinItem.transform()
        # Apply the scaling
        polygonStart = self._pinItem.boundingRect().center().toPoint()
        transform.translate(polygonStart.x(), polygonStart.y())
        transform.scale(*flipState)
        self._flipTuple = (transform.m11(), transform.m22())
        transform.translate(-polygonStart.x(), -polygonStart.y())
        # textTransform, invertible =transform.inverted()
        # if invertible:
        #     textTransform.translate(self.PIN_WIDTH*0.5*self._flipTuple[0],self.PIN_HEIGHT*0.5*self._flipTuple[1])
        #     self._textItem.setTransform(textTransform)

        # Set the new transformation
        self._pinItem.setTransform(transform, combine=False)


class alignLine(symbolShape):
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
        self._pen.setCosmetic(False)
        self._selectedPen = QPen(Qt.red, self._width + 1, Qt.SolidLine)
        self._selectedPen.setCosmetic(False)
        self._determineAngle(self._draftLine.angle())
        self.setZValue(999)

    def __repr__(self) -> str:
        return (
            f"alignLine({self._draftLine}, {self._width}, {self._mode})"
        )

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
        return QRectF(self._draftLine.p1(),
                      self._draftLine.p2()).normalized().adjusted(
            -half_w, -half_w, half_w, half_w)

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


class pinNetIndexTuple(NamedTuple):
    pin: Union[symbolPin, schematicPin]
    net: net.schematicNet
    netEndIndex: int


class schematicGroup(symbolShape):
    """Persistent selection container for independent schematic symbols.

    Placement mosaics use this container so their members retain individual
    instance identities while selecting, moving, saving, and ungrouping as a
    single object.  It intentionally contains symbols only; nets and sheet
    pins remain top-level connectivity carriers.
    """

    _MEMBER_FLAGS = QGraphicsItem.ItemStacksBehindParent

    def __init__(self, symbols: Optional[list[schematicSymbol]] = None) -> None:
        super().__init__()
        self._symbols: list[schematicSymbol] = []
        self._memberFlags: dict[int, object] = {}
        self._selectedPen = QPen(QColor("yellow"), 2, Qt.DashLine)
        self._selectedPen.setCosmetic(True)
        self.setFiltersChildEvents(True)
        self.setHandlesChildEvents(True)
        self.setFlag(QGraphicsItem.ItemContainsChildrenInShape, True)
        if symbols:
            self.adoptSymbols(symbols)

    def __repr__(self) -> str:
        return f"schematicGroup({len(self._symbols)} symbols)"

    @property
    def symbols(self) -> list[schematicSymbol]:
        return self._symbols

    @property
    def shapes(self) -> list[schematicSymbol]:
        """Container compatibility for generic scene traversals."""
        return self._symbols

    def adoptSymbols(self, symbols: list[schematicSymbol]) -> None:
        """Reparent symbols without changing their scene positions."""
        self.prepareGeometryChange()
        for symbol in symbols:
            scenePos = symbol.scenePos()
            self._memberFlags[id(symbol)] = symbol.flags()
            symbol.setParentItem(self)
            symbol.setPos(self.mapFromScene(scenePos))
            symbol.setFlags(self._MEMBER_FLAGS)
            symbol.setSelected(False)
        self._symbols = list(symbols)
        self.update()

    def releaseSymbols(self) -> list[schematicSymbol]:
        """Detach symbols while preserving their scene positions."""
        symbols = list(self._symbols)
        self.prepareGeometryChange()
        self._symbols = []
        for symbol in symbols:
            scenePos = symbol.scenePos()
            flags = self._memberFlags.pop(id(symbol),
                                          QGraphicsItem.ItemIsSelectable)
            symbol.setParentItem(None)
            symbol.setPos(scenePos)
            symbol.setFlags(flags)
        self.update()
        return symbols

    # The generic layout-compatible undo command calls releaseShapes().
    releaseShapes = releaseSymbols
    adoptShapes = adoptSymbols

    def boundingRect(self) -> QRectF:
        return self.childrenBoundingRect().adjusted(-2, -2, 2, 2)

    def paint(self, painter, option, widget=None) -> None:
        if option.state & QStyle.State_Selected:
            painter.setPen(self._selectedPen)
            painter.drawRect(self.childrenBoundingRect())

    def sceneEvent(self, event) -> bool:
        scene = self.scene()
        if scene is None:
            return False
        if not (scene.selectModes.selectDevice or scene.selectModes.selectAll):
            return False
        return QGraphicsItem.sceneEvent(self, event)
