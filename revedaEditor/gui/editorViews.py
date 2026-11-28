# SPDX-License-Identifier: MPL-2.0
#
# Revolution EDA
# Copyright (c) 2024-2026 Revolution Semiconductor

from collections import Counter

from PySide6.QtCore import (
    QLine,
    QPoint,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QKeyEvent,
    QPainter,
    QPen,
    QPolygon,
    QTransform,
    QWheelEvent,
)
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import (
    QGraphicsView,
)

import revedaEditor.common.net as net
import revedaEditor.backend.undoStack as us
from revedaEditor.backend.pdkLoader import lazyPDKModule
from revedaEditor.scenes.editorScene import editorScene
from revedaEditor.scenes.layoutScene import layoutScene
from revedaEditor.scenes.schematicScene import schematicScene
from revedaEditor.scenes.symbolScene import symbolScene

schlyr = lazyPDKModule("schLayers")
symlyr = lazyPDKModule("symLayers")
fabproc = lazyPDKModule("process")


class editorView(QGraphicsView):
    """
    The qgraphicsview for qgraphicsscene. It is used for both schematic and layout editors.
    """

    keyPressedSignal = Signal(int)

    # zoomFactorChanged = Signal(float)
    def __init__(self, scene: editorScene, parent):
        super().__init__(scene, parent)

        # Cache parentW references
        self.centralW = parent
        self.editorWindow = self.centralW.editorWindow
        self.viewScene = scene
        self.logger = scene.logger

        # Cache editor properties
        editor = self.editorWindow
        self.majorGrid = editor.majorGrid
        self.snapGrid = editor.snapGrid
        self.snapTuple = editor.snapTuple

        # Direct attribute initialization
        self.gridbackg = True
        self.linebackg = self._transparent = False
        self.zoomFactor = 1.0

        # Initialize coordinate cache as integers (faster than QPoint)
        self._left = self._right = self._top = self._bottom = 0

        # Defer expensive operations
        self.viewRect = None
        self.init_UI()
        glWidget = QOpenGLWidget()
        glWidget.setUpdateBehavior(QOpenGLWidget.UpdateBehavior.NoPartialUpdate)
        self.setViewport(glWidget)


    def init_UI(self):
        """
        Initializes the user interface.
        """
        # Batch all settings to minimize Qt overhead
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self.setCacheMode(QGraphicsView.CacheModeFlag.CacheBackground)
        self.setMouseTracking(True)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setInteractive(True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)


    def wheelEvent(self, event: QWheelEvent) -> None:
        """
        Handle the wheel event for zooming in and out of the view.

        Args:
            event (QWheelEvent): The wheel event to handle.
        """
        # Get the current center point of the view
        oldPos = self.mapToScene(self.viewport().rect().center())

        # Perform the zoom
        self.zoomFactor = 1.2 if event.angleDelta().y() > 0 else 1 / 1.2
        self.scale(self.zoomFactor, self.zoomFactor)

        # Get the new center point of the view
        newPos = self.mapToScene(self.viewport().rect().center())

        # Calculate the delta and adjust the scene position
        delta = newPos - oldPos
        self.translate(delta.x(), delta.y())
        self.determineViewRect()
        # Force full scene update after zoom to prevent items (nets) from
        # disappearing due to SmartViewportUpdate's dirty-region tracking
        # not covering all items after a transform change.
        self.scene().update()
    
    def determineViewRect(self):
        self.viewRect = self.mapToScene(self.rect()).boundingRect().toRect()

    def drawBackground(self, painter, rect):
        """
        Draws the background of the painter within the given rectangle.

        Args:
            painter (QPainter): The painter object to draw on.
            rect (QRect): The rectangle to draw the background within.
        """
        # Cache rect values to avoid multiple calls
        left = int(rect.left())
        top = int(rect.top())

        # Calculate coordinates once
        self._left = left - (left % self.majorGrid)
        self._top = top - (top % self.majorGrid)
        self._bottom = int(rect.bottom())
        self._right = int(rect.right())

        if self.gridbackg or self.linebackg:
            # Fill rectangle with black color
            painter.fillRect(rect, QColor("black"))
            x_coords, y_coords = self.findCoords()

            if self.gridbackg:
                painter.setPen(QColor("gray"))

                # Pre-allocate the polygon for better performance
                points = QPolygon()
                num_points = len(x_coords) * len(y_coords)
                points.reserve(num_points)

                # Fill the polygon with points
                for x in x_coords:
                    for y in y_coords:
                        points.append(QPoint(int(x), int(y)))

                # Draw all points in a single call
                painter.drawPoints(points)

            else:  # self.linebackg
                painter.setPen(QColor("gray"))

                # Create vertical and horizontal lines
                vertical_lines = [
                    QLine(int(x), self._top, int(x), self._bottom) for x in
                    x_coords
                ]

                horizontal_lines = [
                    QLine(self._left, int(y), self._right, int(y)) for y in
                    y_coords
                ]

                # Draw all lines with minimal calls
                painter.drawLines(vertical_lines)
                painter.drawLines(horizontal_lines)
        elif self._transparent:
            self.viewport().setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        else:
            painter.fillRect(rect, QColor("black"))
            super().drawBackground(painter, rect)

    def findCoords(self):
        """
        Calculate the coordinates for drawing lines or points on a grid.

        Spacing and phase are derived from the whole viewport rather than
        the exposed rect, so partial background repaints (e.g. the region
        invalidated under a net's bounding box while it is drawn) render
        exactly the same grid a full-viewport repaint would.

        Returns:
            tuple: A tuple containing the x and y coordinates for drawing the lines or points.
        """
        spacing = self._gridSpacing()
        if spacing is None:
            return range(0, 0), range(0, 0)  # No grid when too dense

        # Anchor to scene-coordinate multiples of the effective spacing so
        # the phase cannot drift between repaint regions.
        x_coords = range(self._left - (self._left % spacing),
                         self._right, spacing)
        y_coords = range(self._top - (self._top % spacing),
                         self._bottom, spacing)
        return x_coords, y_coords

    def _gridSpacing(self):
        """Effective grid step for the current zoom level, or None when the
        grid would be too dense to draw.

        Based on how many major-grid cells span the whole viewport, so the
        result does not depend on which sub-rect is being repainted.
        """
        if self.majorGrid <= 0:
            return None
        visibleRect = self.mapToScene(
            self.viewport().rect()).boundingRect()
        num_lines = int(max(visibleRect.width(), visibleRect.height())
                        // self.majorGrid)
        if num_lines >= 1920:
            return None
        spacing = self.majorGrid
        while num_lines >= 120:
            spacing *= 2
            num_lines //= 2
        return spacing

    def keyPressEvent(self, event: QKeyEvent):
        self.keyPressedSignal.emit(event.key())

        match event.key():
            case Qt.Key.Key_M:
                self.viewScene.editModes.setMode("moveItem")
                self.editorWindow.messageLine.setText("Move Item")
            case Qt.Key.Key_F:
                self.viewScene.fitItemsInView()
                self.editorWindow.messageLine.setText("Fit Items In View")
            case Qt.Key.Key_Left:
                self.viewScene.moveSceneLeft()
                self.editorWindow.messageLine.setText("Move View Left")
            case Qt.Key.Key_Right:
                self.viewScene.moveSceneRight()
                self.editorWindow.messageLine.setText("Move View Right")
            case Qt.Key.Key_Up:
                self.viewScene.moveSceneUp()
                self.editorWindow.messageLine.setText("Move View Up")
            case Qt.Key.Key_Down:
                self.viewScene.moveSceneDown()
                self.editorWindow.messageLine.setText("Move View Down")
            case Qt.Key.Key_PageUp:
                self.cycleSelection(event)
            case Qt.Key.Key_Z:
                if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                    self.viewScene.zoomInBy2()
                if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    self.viewScene.zoomOutBy2()
                else:
                    self.viewScene.editModes.setMode("zoomView")

            case Qt.Key.Key_Escape:
                self.clearStretchItems()
                # Cancel an armed clipboard copy first — deselectAll() would
                # otherwise orphan the floating group in the scene.
                armedScene = editorScene.armedCopyScene()
                if armedScene is not None:
                    armedScene.cancelArmedCopy()
                elif self.viewScene.selectedItemGroup:
                    self.viewScene.destroyItemGroup(
                        self.viewScene.selectedItemGroup)
                    self.viewScene.selectedItemGroup = None
                self.viewScene.deselectAll()
                self.viewScene.selectedItemsSet = set()
                if self.viewScene.selectionRectItem:
                    self.viewScene.removeItem(self.viewScene.selectionRectItem)
                    self.viewScene.selectionRectItem = None
                self.viewScene.editModes.setMode('selectItem')
                self.viewScene.messageLine.setText("Select Item")
            case Qt.Key.Key_F3:
                # Virtuoso convention: F3 opens the active command's options
                # form. Draw modes that use F3 for angle cycling consume it in
                # their subclass keyPressEvent before reaching this branch.
                if self.viewScene.editModes.copyItem:
                    self.editorWindow.toggleCopyOptionsDialogue()
                    return
                placementOptions = getattr(
                    self.editorWindow, "editActivePlacementOptions", None)
                if placementOptions is not None and placementOptions():
                    return
                super().keyPressEvent(event)
            case _:
                super().keyPressEvent(event)

    def printView(self, printer, sourceRect=None, includeGrid=False, antialiasing="high"):
        """
        Print view using selected Printer.

        Args:
            printer: The paint device (QPrinter, QSvgGenerator, QImage, etc.).
            sourceRect (QRectF, optional): The scene rectangle to render. If None,
                the items bounding rect with margin is used automatically.
            includeGrid: Whether to include grid in export.
            antialiasing: "fast" or "high" quality antialiasing.

        This method prints the current view using the provided paint device. It first creates
        a QPainter object using the device. Then, it stores the original states of gridbackg
        and linebackg attributes. After that, it renders the scene onto the painter. Finally,
        it restores the gridbackg and linebackg attributes to their original state.
        """
        # Store original states
        originalGridbackg = self.gridbackg
        originalLinebackg = self.linebackg

        # Set grid based on includeGrid setting
        self.gridbackg = includeGrid
        self.linebackg = False
        self._transparent = True
        painter = QPainter(printer)

        # Set antialiasing based on setting
        if antialiasing == "high":
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        else:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, False)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)

        # Replace light-colored pens with black for B&W print visibility.
        # Scale cosmetic pen widths by printer-to-screen DPI ratio so lines
        # maintain the same physical width on paper as on screen.
        dpiScale = 1.0
        device = painter.device()
        if device and device.logicalDpiX() > 0:
            dpiScale = device.logicalDpiX() / 96.0

        _printPenNames = ('wirePen', 'textPen', 'schematicPinPen',
                          'selectedSchematicPinPen', 'errorWirePen')
        _printBrushNames = ('wireBrush', 'schematicPinBrush')
        _savedPens = {}
        _savedBrushes = {}

        for name in _printPenNames:
            orig = getattr(schlyr, name, None)
            if orig is not None:
                _savedPens[name] = orig
                p = QPen(QColor("black"),
                         max(1, round(orig.width() * dpiScale)),
                         orig.style())
                p.setCosmetic(True)
                setattr(schlyr, name, p)

        for name in _printBrushNames:
            orig = getattr(schlyr, name, None)
            if orig is not None:
                _savedBrushes[name] = orig
                setattr(schlyr, name, QBrush(QColor("black")))

        # Symbol layer pens/brushes (green, red, yellow, light yellow, gray)
        _printSymPenNames = ('symbolPen', 'selectedSymbolPen',
                             'stretchSymbolPen', 'draftPen', 'defaultPen',
                             'symbolPinPen', 'selectedSymbolPinPen',
                             'labelPen', 'selectedLabelPen')
        _printSymBrushNames = ('symbolPinBrush', 'selectedSymbolPinBrush',
                               'labelBrush', 'selectedLabelBrush')

        for name in _printSymPenNames:
            orig = getattr(symlyr, name, None)
            if orig is not None:
                _savedPens[f"symlyr.{name}"] = orig
                p = QPen(QColor("black"),
                         max(1, round(orig.width() * dpiScale)),
                         orig.style())
                p.setCosmetic(True)
                setattr(symlyr, name, p)

        for name in _printSymBrushNames:
            orig = getattr(symlyr, name, None)
            if orig is not None:
                _savedBrushes[f"symlyr.{name}"] = orig
                setattr(symlyr, name, QBrush(QColor("black")))

        try:
            targetRect = painter.viewport()
            if sourceRect is None:
                items_rect = self.scene()._fitBoundsRect()
                if not items_rect.isEmpty():
                    margin = max(20.0,
                                 min(items_rect.width(),
                                     items_rect.height()) * 0.05)
                    sourceRect = items_rect.adjusted(-margin, -margin,
                                                     margin, margin)
                else:
                    sourceRect = self.sceneRect()
            self.scene().render(painter, targetRect, sourceRect)
            # Draw any view-level overlays (e.g. junction dots) that
            # scene.render() does not include.
            self._drawPrintOverlays(painter, sourceRect, targetRect)
        finally:
            # Restore original pens and brushes
            for key, orig in _savedPens.items():
                if key.startswith("symlyr."):
                    setattr(symlyr, key[len("symlyr."):], orig)
                else:
                    setattr(schlyr, key, orig)
            for key, orig in _savedBrushes.items():
                if key.startswith("symlyr."):
                    setattr(symlyr, key[len("symlyr."):], orig)
                else:
                    setattr(schlyr, key, orig)

        # Restore original states
        self.gridbackg = originalGridbackg
        self.linebackg = originalLinebackg
        self._transparent = False
        painter.end()

    def _drawPrintOverlays(self, painter, sourceRect, targetRect):
        """Hook for subclasses to draw view-level overlays during print/export.

        Called after scene.render() while the painter is still active.
        The painter is in device coordinates; subclasses must set up their own
        transform from scene to target coordinates.
        """
        pass

    def cycleSelection(self, event):
        if self.viewScene.itemCycler:
            item = next(self.viewScene.itemCycler)
            # Deselect without calling deselectAll(), which would reset itemCycler.
            # clearSelection() already deselects every selected item, so there is
            # no need to iterate over selectedItems() beforehand.
            self.viewScene.clearSelection()
            self.viewScene.selectedItemsSet = {item}
            item.setSelected(True)

    def clearStretchItems(self):
        self.determineViewRect()
        for item in self.viewScene.items(self.viewRect):
            cancelStretch = getattr(item, "cancelStretch", None)
            if callable(cancelStretch):
                cancelStretch()
            elif hasattr(item, "stretch"):
                setattr(item, "stretch", False)

class symbolView(editorView):
    def __init__(self, scene: symbolScene, parent):
        super().__init__(scene, parent)
        self.viewScene: symbolScene = scene
        self.parent = parent

    def keyPressEvent(self, event: QKeyEvent):
        super().keyPressEvent(event)
        match event.key():
            case Qt.Key.Key_Escape:
                if self.viewScene.polygonGuideLine:
                    self.viewScene.finishPolygon(event)
                self.viewScene.newLine = None
                self.viewScene.newCircle = None
                self.viewScene.newPin = None
                self.viewScene.newRect = None
                self.viewScene.newArc = None
                self.viewScene.newLabel = None
                if self.viewScene.polygonGuideLine:
                    self.viewScene.removeItem(self.viewScene.polygonGuideLine)
                self.viewScene.editModes.setMode("selectItem")


class schematicView(editorView):
    _dotRadius = 4

    def __init__(self, scene: schematicScene, parent):
        super().__init__(scene, parent)
        self.viewScene: schematicScene = scene
        self.parent = parent

    def mousePressEvent(self, event):
        self.viewRect = self.mapToScene(self.rect()).boundingRect().toRect()

        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        self.viewRect = self.mapToScene(self.rect()).boundingRect().toRect()
        super().mouseReleaseEvent(event)
        if not (self.viewScene.editModes.drawWire or self.viewScene.editModes.drawBus):
            self.reconcileViewNets()

    def reconcileViewNets(self):
        """Prune sub-grid stubs and re-merge/split nets in the view.

        Captured as a single undoable command: previously the scene was
        mutated silently here, so undoing a past command could resurrect
        nets the cleanup had already replaced. Edit-in-place ghost nets
        are never touched."""
        scene = self.viewScene
        netsBefore = scene.findSceneNetsSet()
        self.pruneShortNets()
        self.mergeSplitViewNets()
        netsAfter = scene.findSceneNetsSet()
        newNets = list(netsAfter - netsBefore)
        oldNets = list(netsBefore - netsAfter)
        if newNets or oldNets:
            scene.undoStack.push(
                us.addDeleteShapesUndo(scene, newNets, oldNets))

    def pruneShortNets(self):
        """Remove nets shorter than snap spacing."""
        snapSpacing = self.viewScene.snapTuple[0]
        netsInView = [
            netItem
            for netItem in self.viewScene.items(self.viewRect)
            if isinstance(netItem, net.schematicNet)
            and not self.viewScene._isEipGhost(netItem)
        ]
        for netItem in netsInView:
            if netItem.scene() and netItem.draftLine.length() < snapSpacing:
                self.viewScene.removeItem(netItem)

    def mergeSplitViewNets(self):
        netsInView = (
            netItem
            for netItem in self.viewScene.items(self.viewRect)
            if isinstance(netItem, net.schematicNet)
            and not self.viewScene._isEipGhost(netItem)
        )
        for netItem in netsInView:
            if netItem.scene():
                self.viewScene.mergeSplitNets(netItem)

    def drawBackground(self, painter, rect):
        super().drawBackground(painter, rect)

        # Early exit for large views to avoid performance issues
        if (self._right - self._left) > 2000 and (
                self._bottom - self._top) > 2000:
            return

        # Get nets in view with type filtering
        netsInView = [
            item
            for item in self.viewScene.items(rect)
            if isinstance(item, net.schematicNet)
            and not self.viewScene._isEipGhost(item)
        ]

        if not netsInView:
            return

        # Collect and count endpoints in one pass
        pointCounts = Counter()
        for netItem in netsInView:
            pointCounts.update(netItem.sceneEndPoints)

        # Filter junction points (count >= 3) and draw
        junctionPoints = [point for point, count in pointCounts.items() if
                          count >= 3]

        if junctionPoints:
            painter.setPen(schlyr.wirePen)
            painter.setBrush(schlyr.wireBrush)
            for point in junctionPoints:
                painter.drawEllipse(point, self._dotRadius, self._dotRadius)

    def _drawPrintOverlays(self, painter, sourceRect, targetRect):
        """Draw junction dots on printed/exported output.

        Replicates the drawBackground logic but maps scene coordinates to
        the target (device) coordinate space used by the painter.
        """
        netsInScene = [
            item for item in self.viewScene.items()
            if isinstance(item, net.schematicNet)
            and not self.viewScene._isEipGhost(item)
        ]
        if not netsInScene:
            return

        pointCounts = Counter()
        for netItem in netsInScene:
            pointCounts.update(netItem.sceneEndPoints)

        junctionPoints = [point for point, count in pointCounts.items()
                          if count >= 3]
        if not junctionPoints:
            return

        # Build the scene-to-device transform (same mapping scene.render uses)
        sx = targetRect.width() / sourceRect.width()
        sy = targetRect.height() / sourceRect.height()
        tx = targetRect.x() - sourceRect.x() * sx
        ty = targetRect.y() - sourceRect.y() * sy
        transform = QTransform(sx, 0.0, 0.0, sy, tx, ty)

        painter.save()
        painter.setTransform(transform)
        painter.setPen(QPen(QColor("black")))
        painter.setBrush(QBrush(QColor("black")))
        # Use a fixed dot radius in scene coordinates
        for point in junctionPoints:
            painter.drawEllipse(point, self._dotRadius, self._dotRadius)
        painter.restore()

    def keyPressEvent(self, event: QKeyEvent):
        """
        Handles the key press event for the editor view.

        Args:
            event (QKeyEvent): The key press event to handle.

        """
        if event.key() == Qt.Key.Key_Escape:
            # Esc key pressed, remove snap rect and reset states
            self.viewScene._ensureSnapPointRect().setVisible(False)
            self.viewScene._cancelStretch()
            self.viewScene._cancelWire()
            self.viewScene._newInstance = None
            self.viewScene._newPin = None
            self.viewScene._newText = None
            self.viewScene.netNameString = None
            self.viewScene._netNameAuto = None
            # Set the edit mode to select item
            self.viewScene.editModes.setMode("selectItem")
        elif self.viewScene.editModes.drawPolygon:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                # Finish the annotation polygon but stay in draw mode.
                self.viewScene.finishAnnotationPolygon()
                return
        elif (self.viewScene.editModes.drawWire or
              self.viewScene.editModes.drawBus):
            match event.key():
                # End the wire but stay in draw mode.
                case Qt.Key.Key_Return | Qt.Key.Key_Enter:
                    self.viewScene._finishWire()
                    return
                # Pop the last committed vertex and continue drawing.
                case Qt.Key.Key_Backspace:
                    self.viewScene.popWireVertex()
                    return
                # Cycle wire angle mode: orthogonal -> diagonal -> any angle.
                case Qt.Key.Key_F3:
                    self.viewScene.cycleWireDrawMode()
                    return
                # Toggle point-to-point Manhattan auto-routing.
                case Qt.Key.Key_Tab:
                    self.viewScene.toggleWireAutoRoute()
                    return
                # Flip the auto-route bend orientation.
                case Qt.Key.Key_Space:
                    self.viewScene.flipRouteOrientation()
                    return

        super().keyPressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if (self.viewScene.editModes.drawWire or
                self.viewScene.editModes.drawBus):
            # End the wire but stay in draw mode; the release that follows
            # this double-click must not start a new wire at the same point.
            self.viewScene._suppressWireRestart = True
            self.viewScene._finishWire()
        elif self.viewScene.editModes.drawPolygon:
            # Close the annotation polygon; the release that follows must
            # not start a new polygon at the same point.
            self.viewScene.finishAnnotationPolygon(event)
        super().mouseDoubleClickEvent(event)


class layoutView(editorView):
    def __init__(self, scene: layoutScene, parent):
        super().__init__(scene, parent)
        self.viewScene: layoutScene = scene
        self.parent = parent
        # OpenGL viewport is already configured by editorView.__init__

    def keyPressEvent(self, event: QKeyEvent):
        modifiers = event.modifiers()
        if event.key() == Qt.Key.Key_Escape:
            if self.viewScene.editModes.drawPath:
                newPath = self.viewScene.newPath
                if (
                        newPath is not None
                        and newPath.scene() is not None
                        and newPath.draftLine.isNull()
                ):
                    self.viewScene.undoStack.removeLastCommand()
                self.viewScene.newPath = None
                self.viewScene.editModes.setMode("selectItem")
            elif self.viewScene.editModes.drawRect and self.viewScene.newRect is not None:
                if self.viewScene.newRect.rect.isNull():
                    self.viewScene.removeItem(self.viewScene.newRect)
                    self.viewScene.undoStack.removeLastCommand()
                self.viewScene.newRect = None
                self.viewScene.editModes.setMode("selectItem")
            elif self.viewScene.editModes.drawPolygon:
                if self.viewScene.polygonGuideLine:
                    self.viewScene.removeItem(self.viewScene.polygonGuideLine)
                if self.viewScene.newPolygon and self.viewScene.newPolygon.points:
                    self.viewScene.newPolygon.points.pop(
                        0)  # remove first duplicate point
                self.viewScene.newPolygon = None
                self.viewScene.editModes.setMode("selectItem")
            elif self.viewScene.editModes.addInstance:
                self.viewScene.newInstance = None
                self.viewScene.layoutInstanceTuple = None
                self.viewScene.pendingInstanceOptions = None
                self.viewScene.editModes.setMode("selectItem")
            elif self.viewScene.editModes.addLabel:
                if self.viewScene.newLabel is not None:
                    self.viewScene.newLabel.setPlacementMarkerVisible(False)
                self.viewScene.newLabel = None
                self.viewScene.newLabelTuple = None
                self.viewScene.editModes.setMode("selectItem")
            elif self.viewScene.editModes.cutShape:
                self.viewScene.finishCutLine()
                self.viewScene.editModes.setMode("selectItem")
            elif self.viewScene.editModes.drawRuler:
                newRuler = self.viewScene._newRuler
                if (newRuler is not None
                        and newRuler.scene() is not None):
                    # The first click already pushed an addShapeUndo;
                    # stepping the index back undoes it and drops the draft.
                    self.viewScene.undoStack.removeLastCommand()
                self.viewScene._newRuler = None
                self.viewScene.editModes.setMode("selectItem")
            elif self.viewScene.editModes.addVia:
                self.viewScene.arrayViaTuple = None
                self.viewScene.arrayVia = None
                self.viewScene.editModes.setMode("selectItem")
        elif self.viewScene.editModes.drawPath:
            # Same snap-mode key as schematic wire drawing (F3 cycles
            # manhattan -> diagonal -> any angle).
            if event.key() == Qt.Key.Key_F3:
                self.viewScene.cyclePathMode()
                return
        super().keyPressEvent(event)
