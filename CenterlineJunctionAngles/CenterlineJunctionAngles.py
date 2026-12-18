import logging
import math
import time

import vtk
import qt
import slicer
from slicer.i18n import tr as _
from slicer.i18n import translate
from slicer.ScriptedLoadableModule import (
    ScriptedLoadableModule, ScriptedLoadableModuleWidget,
    ScriptedLoadableModuleLogic, ScriptedLoadableModuleTest,
)
from slicer.util import VTKObservationMixin


class CenterlineJunctionAngles(ScriptedLoadableModule):
    def __init__(self, parent):
        super().__init__(parent)
        self.parent.title = _("Centerline junction angles")
        self.parent.categories = [translate("qSlicerAbstractCoreModule", "Vascular Modeling Toolkit")]
        self.parent.dependencies = []
        self.parent.contributors = ["Aaron Brown"]
        self.parent.helpText = _("Measure angles between branches of a centerline model. "
            "Select a model from Extract Centerline and click Compute, "
            "or click Add manual angle to measure the angle between two vectors drawn on the centerline. "
            'See the <a href="https://github.com/vmtk/SlicerExtension-VMTK/blob/master/Docs/CenterlineJunctionAngles.md">documentation</a>.')
        self.parent.acknowledgementText = _("Uses VMTK bifurcation reference systems and bifurcation vectors.")
        # The right-click menus of an angle offer to add it to the angle list or take it out,
        # to hide it or show it again, and to delete a manual angle.
        slicer.app.connect("startupCompleted()", registerSubjectHierarchyPlugin)


class CenterlineJunctionAnglesWidget(ScriptedLoadableModuleWidget, VTKObservationMixin):
    # Slicer 5.13 (Slicer/Slicer#9410) can leave the node name out of a markup label.
    labelFormatAvailable = hasattr(slicer.vtkMRMLMarkupsDisplayNode, "SetPropertiesLabelFormat")
    # Slicer 5.13 can pick the label of a markup, so hovering it highlights the markup.
    labelInteractionAvailable = hasattr(slicer.vtkMRMLMarkupsDisplayNode, "ComponentPropertiesLabel")

    def __init__(self, parent=None):
        VTKObservationMixin.__init__(self)
        self._parameterNode = None
        self._branchOrderCheckboxes = {}
        self._updatingAnnotation = False
        self._vectorMarkupModifiedCallback = self.onVectorMarkupModified
        self._vectorInteractionStartedCallback = self.onVectorInteractionStarted
        self._vectorInteractionEndedCallback = self.onVectorInteractionEnded
        self._anglePointPositionUndefinedCallback = self.onAnglePointPositionUndefined
        self._angleDisplayModifiedCallback = self.onAngleDisplayModified
        self._manualAngleModifiedCallback = self.onManualAngleModified
        self._centerlineDisplayModifiedCallback = self.refreshCenterlineControls
        self._interactionModeChangedCallback = self.onManualPlacementInteractionModeChanged
        # The manual angle being placed: its number, its two vectors and the place mode
        # persistence to give back, or None.
        self._manualPlacement = None
        self._manualAngleNames = {}
        self._centerlineSegments = None
        self._centerlineSegmentsKey = None
        self._observedCenterlineNode = None
        self._observedVectorMarkupIds = set()
        self._observedAngleMarkupIds = set()
        self._interactingVectorMarkupIds = set()
        self._lastTouchedVectorMarkupId = None
        self._annotationIndex = None
        self._annotationIndexKey = None
        self._angleLookupTable = None
        self._branchPolyline = None
        self._branchPolylineKey = None
        ScriptedLoadableModuleWidget.__init__(self, parent)

    def setup(self):
        super().setup()
        self.logic = CenterlineJunctionAnglesLogic()
        uiWidget = slicer.util.loadUI(self.resourcePath("UI/CenterlineJunctionAngles.ui"))
        self.layout.addWidget(uiWidget)
        self.ui = slicer.util.childWidgetVariables(uiWidget)
        uiWidget.setMRMLScene(slicer.mrmlScene)
        self.ui.inputSelector.connect("currentNodeChanged(vtkMRMLNode*)", self.updateParameterNodeFromGUI)
        self.ui.inputSelector.connect("currentNodeChanged(vtkMRMLNode*)", self.observeCenterline)
        # The eye icons of the Data module.
        visibilityIcon = qt.QIcon()
        visibilityIcon.addFile(":/Icons/VisibleOff.png", qt.QSize(), qt.QIcon.Normal, qt.QIcon.Off)
        visibilityIcon.addFile(":/Icons/VisibleOn.png", qt.QSize(), qt.QIcon.Normal, qt.QIcon.On)
        self.ui.centerlineVisibilityButton.setIcon(visibilityIcon)
        self.ui.centerlineVisibilityButton.connect("toggled(bool)", self.onCenterlineVisibilityToggled)
        self.ui.centerlineThicknessSlider.connect("valueChanged(double)", self.onCenterlineThicknessChanged)
        self.ui.minimumAngleSpinBox.connect("valueChanged(double)", self.updateParameterNodeFromGUI)
        self.ui.applyButton.connect("clicked(bool)", self.onApplyButton)
        self.ui.addManualAngleButton.connect("toggled(bool)", self.onAddManualAngleToggled)
        self.ui.filterButton.connect("clicked(bool)", self.onFilterButton)
        self.ui.showAllButton.connect("clicked(bool)", self.onShowAllButton)
        self.ui.resetSelectedVectorButton.connect("clicked(bool)", self.onResetSelectedVector)
        self.ui.showOnlyAngleListButton.connect("clicked(bool)", self.onShowOnlyAngleList)
        self.ui.showAllAnglesButton.connect("clicked(bool)", self.onShowAllAngles)
        self.ui.clearAngleListButton.connect("clicked(bool)", self.onClearAngleList)
        self.ui.unhideAllAnglesButton.connect("clicked(bool)", self.onUnhideAllAngles)
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.StartCloseEvent, self.onSceneStartClose)
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.EndCloseEvent, self.onSceneEndClose)
        for name in savedCheckBoxNames:
            getattr(self.ui, name).connect("toggled(bool)", self.onDisplayControlsChanged)
        self.ui.vectorColorButton.connect("colorChanged(QColor)", self.onDisplayControlsChanged)
        self.ui.manualVectorColorButton.connect("colorChanged(QColor)", self.onDisplayControlsChanged)
        for sliderName, parameterName, defaultValue, sliderFactor in sizeSliders:
            getattr(self.ui, sliderName).connect("valueChanged(double)", self.onDisplayControlsChanged)
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.EndBatchProcessEvent, self.onSceneBatchProcessEnded)
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.NodeRemovedEvent, self.onNodeRemoved)
        self.initializeParameterNode()
        self.refreshBranchOrderControls()

    def cleanup(self):
        self.endManualPlacement(removeVectors=True)
        self.removeObservers()

    def enter(self):
        self.initializeParameterNode()
        self.refreshBranchOrderControls()
        self.applyAngleLocks()
        self.refreshAngleListControls()

    def onSceneBatchProcessEnded(self, caller=None, event=None):
        """A scene that has been loaded or imported may hold angles locked for the other state
        of the Vectors check box, or locked as a whole by an earlier version."""
        self.refreshBranchOrderControls()
        self.applyAngleLocks()
        self.refreshAngleListControls()

    def onSceneStartClose(self, caller, event):
        # The scene takes the vectors of a manual angle being placed with it.
        self.endManualPlacement(removeVectors=False)
        self.setParameterNode(None)
        self.releaseVectorObservations()
        self.logic.clearCache()

    def onSceneEndClose(self, caller, event):
        if getattr(self.parent, "isEntered", False):
            self.initializeParameterNode()

    def initializeParameterNode(self):
        self.setParameterNode(self.logic.getParameterNode())

    def setParameterNode(self, node):
        if self._parameterNode:
            self.removeObserver(self._parameterNode, vtk.vtkCommand.ModifiedEvent, self.updateGUIFromParameterNode)
        self._parameterNode = node
        if node:
            self.addObserver(node, vtk.vtkCommand.ModifiedEvent, self.updateGUIFromParameterNode)
        self.updateGUIFromParameterNode()

    def updateGUIFromParameterNode(self, caller=None, event=None):
        blocked = self.ui.inputSelector.blockSignals(True)
        self.ui.inputSelector.setCurrentNode(self._parameterNode.GetNodeReference("InputCenterline") if self._parameterNode else None)
        self.ui.inputSelector.blockSignals(blocked)
        self.observeCenterline(self.ui.inputSelector.currentNode())
        blocked = self.ui.minimumAngleSpinBox.blockSignals(True)
        if self._parameterNode and self._parameterNode.GetParameter("MinimumAngleDegrees"):
            self.ui.minimumAngleSpinBox.value = float(self._parameterNode.GetParameter("MinimumAngleDegrees"))
        self.ui.minimumAngleSpinBox.blockSignals(blocked)
        for name in savedCheckBoxNames:
            control = getattr(self.ui, name)
            blocked = control.blockSignals(True)
            control.checked = not self._parameterNode or self._parameterNode.GetParameter(name) != "0"
            control.blockSignals(blocked)
        for buttonName, defaultColor in (("vectorColorButton", bifurcationVectorColor),
                                         ("manualVectorColorButton", manualVectorColor)):
            value = self._parameterNode.GetParameter(buttonName) if self._parameterNode else ""
            color = [float(component) for component in value.split()] if value else defaultColor
            button = getattr(self.ui, buttonName)
            blocked = button.blockSignals(True)
            button.color = qt.QColor.fromRgbF(*color)
            button.blockSignals(blocked)
        for sliderName, parameterName, defaultValue, sliderFactor in sizeSliders:
            value = self._parameterNode.GetParameter(parameterName) if self._parameterNode else ""
            slider = getattr(self.ui, sliderName)
            blocked = slider.blockSignals(True)
            slider.value = (float(value) if value else defaultValue) * sliderFactor
            slider.blockSignals(blocked)
        self.ui.applyButton.enabled = self.ui.inputSelector.currentNode() is not None
        # A manual angle being placed can always be cancelled.
        self.ui.addManualAngleButton.enabled = (self.ui.inputSelector.currentNode() is not None
                                                or self._manualPlacement is not None)
        self.refreshAngleListControls()

    def updateParameterNodeFromGUI(self, *args):
        if not self._parameterNode:
            return
        with slicer.util.NodeModify(self._parameterNode):
            node = self.ui.inputSelector.currentNode()
            self._parameterNode.SetNodeReferenceID("InputCenterline", node.GetID() if node else None)
            self._parameterNode.SetParameter("MinimumAngleDegrees", str(self.ui.minimumAngleSpinBox.value))

    def observeCenterline(self, centerlineNode):
        """Follow the display of the selected centerline, so that its eye button and the
        Centerline thickness slider show it as the Data and Models modules leave it."""
        if centerlineNode is not self._observedCenterlineNode:
            if self._observedCenterlineNode is not None:
                self.removeObserver(self._observedCenterlineNode, slicer.vtkMRMLDisplayableNode.DisplayModifiedEvent,
                                    self._centerlineDisplayModifiedCallback)
            self._observedCenterlineNode = centerlineNode
            if centerlineNode is not None:
                self.addObserver(centerlineNode, slicer.vtkMRMLDisplayableNode.DisplayModifiedEvent,
                                 self._centerlineDisplayModifiedCallback)
        self.refreshCenterlineControls()

    def refreshCenterlineControls(self, caller=None, event=None):
        """Show whether the selected centerline is drawn, and its line width. The centerline is
        the user's own model, so nothing of it is changed here, only shown."""
        centerlineNode = self._observedCenterlineNode
        display = centerlineNode.GetDisplayNode() if centerlineNode is not None else None
        button = self.ui.centerlineVisibilityButton
        blocked = button.blockSignals(True)
        button.enabled = centerlineNode is not None
        button.checked = display is not None and bool(display.GetVisibility())
        button.blockSignals(blocked)
        slider = self.ui.centerlineThicknessSlider
        blocked = slider.blockSignals(True)
        slider.enabled = display is not None
        if display is not None:
            slider.value = display.GetLineWidth()
        slider.blockSignals(blocked)

    def onCenterlineVisibilityToggled(self, visible):
        """Show or hide the selected centerline, as its eye icon in the Data module does."""
        centerlineNode = self._observedCenterlineNode
        if centerlineNode is None:
            return
        if centerlineNode.GetDisplayNode() is None:
            centerlineNode.CreateDefaultDisplayNodes()
        centerlineNode.SetDisplayVisibility(visible)

    def onCenterlineThicknessChanged(self, lineWidth):
        """Set the line width of the selected centerline, as the Models module does."""
        display = self._observedCenterlineNode.GetDisplayNode() if self._observedCenterlineNode is not None else None
        if display is not None:
            display.SetLineWidth(lineWidth)

    def annotationDisplayNodes(self):
        elements = {"CenterlineJunctionAngleMarkup": None,
                    "CenterlineJunctionAngleVectors": "showVectors"}
        activeOutputSetId = self._parameterNode.GetParameter("ActiveOutputSetId") if self._parameterNode else ""
        for node in slicer.util.getNodesByClass("vtkMRMLDisplayableNode"):
            if activeOutputSetId and node.GetAttribute("OutputSetId") != activeOutputSetId:
                continue
            for attribute, control in elements.items():
                if node.GetAttribute(attribute) == "1":
                    if attribute == "CenterlineJunctionAngleVectors":
                        self.observeVectorMarkup(node)
                    else:
                        self.observeAngleMarkup(node)
                    yield node, control
                    break

    @staticmethod
    def restoreVectorControlPoints(vectorNode):
        """Put a vector back on its generated ends, adding any that are missing.

        A vector whose control points were deleted has nothing left to grab, so it cannot
        be repaired by hand; its generated ends are recorded and are put back here.
        """
        values = [float(value) for value in (vectorNode.GetAttribute("GeneratedControlPointPositions") or "").split()]
        if len(values) != 6:
            raise ValueError(_("The selected vector does not contain its generated control-point positions."))
        wasFixed = vectorNode.GetFixedNumberOfControlPoints()
        vectorNode.SetFixedNumberOfControlPoints(False)
        try:
            while vectorNode.GetNumberOfControlPoints() < 2:
                pointIndex = vectorNode.AddControlPoint(vtk.vtkVector3d(values[0:3]))
                vectorNode.SetNthControlPointSelected(pointIndex, False)
                vectorNode.SetNthControlPointLabel(pointIndex, "")
            for pointIndex in range(2):
                vectorNode.SetNthControlPointPositionWorld(pointIndex, values[3 * pointIndex:3 * pointIndex + 3])
        finally:
            vectorNode.SetFixedNumberOfControlPoints(wasFixed)

    def observeVectorMarkup(self, vectorNode):
        """A branch vector is the editable end of the measurement, so its moves are followed."""
        if vectorNode.GetID() in self._observedVectorMarkupIds or not vectorNode.IsA("vtkMRMLMarkupsNode"):
            return
        if vectorNode.GetNumberOfControlPoints() < 2 and vectorNode.GetAttribute("GeneratedControlPointPositions"):
            logging.warning(_("Restoring the generated ends of bifurcation vector '{name}'.").format(
                name=vectorNode.GetName()))
            self.restoreVectorControlPoints(vectorNode)
        self.addObserver(vectorNode, slicer.vtkMRMLMarkupsNode.PointModifiedEvent, self._vectorMarkupModifiedCallback)
        self.addObserver(vectorNode, slicer.vtkMRMLMarkupsNode.PointStartInteractionEvent,
                         self._vectorInteractionStartedCallback)
        self.addObserver(vectorNode, slicer.vtkMRMLMarkupsNode.PointEndInteractionEvent,
                         self._vectorInteractionEndedCallback)
        self._observedVectorMarkupIds.add(vectorNode.GetID())

    def observeAngleMarkup(self, angleNode):
        """An angle is a result, so a point of it that has been cleared is put back, and its eye
        icon in the Data module hides it as its right-click menu does."""
        if angleNode.GetID() in self._observedAngleMarkupIds or not angleNode.IsA("vtkMRMLMarkupsNode"):
            return
        self.addObserver(angleNode, slicer.vtkMRMLMarkupsNode.PointPositionUndefinedEvent,
                         self._anglePointPositionUndefinedCallback)
        self.addObserver(angleNode, slicer.vtkMRMLDisplayableNode.DisplayModifiedEvent,
                         self._angleDisplayModifiedCallback)
        if angleNode.GetAttribute(manualAngleAttributeName) == "1":
            # A manual angle renamed in the Data module renames its vectors and its table row.
            self.addObserver(angleNode, vtk.vtkCommand.ModifiedEvent, self._manualAngleModifiedCallback)
            self._observedAngleMarkupIds.add(angleNode.GetID())
            self.onManualAngleModified(angleNode)
            return
        self._observedAngleMarkupIds.add(angleNode.GetID())

    def onAngleDisplayModified(self, angleNode, event=None):
        """Follow the eye icon of an angle in the Data module, which sets the visibility of its
        display node: closing it hides the angle as Hide angle does, and opening it shows the
        angle again, so that the next change of the display options does not undo either.

        Every other change of the display of an angle comes here too, such as its color
        following a dragged vector, so only a visibility at odds with the angle is taken for
        the eye: an angle that is hidden but drawn, or one that nothing hides but is not drawn.
        """
        display = angleNode.GetDisplayNode()
        if display is None:
            return
        hidden = angleNode.GetAttribute(hiddenAngleAttributeName) == "1"
        if display.GetVisibility():
            if hidden:
                self.setAngleHidden(angleNode, False, visibilitySet=True)
        elif not hidden and self.shownByDisplayOptions(angleNode, None, self.showOnlyAngleList()):
            self.setAngleHidden(angleNode, True, visibilitySet=True)

    def onAnglePointPositionUndefined(self, angleNode, event=None):
        """Put back an angle point whose position has been cleared.

        With the vectors hidden, each point of an angle is locked rather than the angle as a
        whole, so that its label can be hovered. The points can then be right-clicked, and
        the menu that opens offers to clear the position of a point even where it is locked.
        A cleared point keeps its coordinates, so it is defined again where it was.
        """
        with slicer.util.NodeModify(angleNode):
            for pointIndex in range(angleNode.GetNumberOfControlPoints()):
                if angleNode.GetNthControlPointPositionStatus(pointIndex) != slicer.vtkMRMLMarkupsNode.PositionDefined:
                    angleNode.SetNthControlPointPositionWorld(pointIndex,
                                                              angleNode.GetNthControlPointPositionWorld(pointIndex))

    @staticmethod
    def lockAngleMarkup(angleNode, nodeLocked):
        """Lock every point of an angle, and the angle as a whole node where asked to.

        Nothing is changed where the locks are already so, which keeps a scene from being
        marked as modified each time the module is entered.
        """
        pointCount = angleNode.GetNumberOfControlPoints()
        if (bool(angleNode.GetLocked()) == nodeLocked and angleNode.GetFixedNumberOfControlPoints()
                and all(angleNode.GetNthControlPointLocked(pointIndex) for pointIndex in range(pointCount))):
            return
        with slicer.util.NodeModify(angleNode):
            angleNode.SetFixedNumberOfControlPoints(True)
            for pointIndex in range(pointCount):
                angleNode.SetNthControlPointLocked(pointIndex, True)
            angleNode.SetLocked(nodeLocked)

    def applyAngleLocks(self):
        """Lock the angles so that whichever can be used is reachable: the vectors, or the angle labels.

        An angle is a read-only result. With the vectors shown, each angle is locked as a
        whole node, which keeps it out of picking: its points, rays and label would otherwise
        be picked too, cover the vector handles that lie along the rays and at the junction,
        and a drag that starts on them neither moves anything nor turns the view. With the
        vectors hidden there are no handles to cover, so where Slicer can pick the label of a
        markup, each point of an angle is locked instead: hovering its label then highlights
        the angle, while nothing can move it. Slicer 5.12 cannot pick a label, so there the
        angles stay locked as a whole. Every point is locked and their number is fixed in
        both states, so a switch only unlocks or locks the node, and angles that an earlier
        version locked as a whole are brought into line here.
        """
        angleNodes = [node for node, control in self.annotationDisplayNodes()
                      if node.GetAttribute("CenterlineJunctionAngleMarkup") == "1"]
        if not angleNodes:
            return
        # The parameter node is read rather than the check box, which may not yet show a scene
        # that has just been loaded while the module was not entered.
        parameterNode = self._parameterNode or self.logic.getParameterNode()
        vectorsShown = parameterNode.GetParameter("showVectors") != "0"
        nodeLocked = vectorsShown or not self.labelInteractionAvailable
        for angleNode in angleNodes:
            self.lockAngleMarkup(angleNode, nodeLocked)

    @vtk.calldata_type(vtk.VTK_OBJECT)
    def onNodeRemoved(self, caller, event, removedNode):
        """Release the observation of an annotation that has left the scene.

        The observation holds a reference to the node, so a removed annotation would
        otherwise stay alive for as long as this widget does.
        """
        self._annotationIndex = None
        if removedNode is not None and "1" in (removedNode.GetAttribute(angleListAttributeName),
                                               removedNode.GetAttribute(hiddenAngleAttributeName)):
            self.refreshAngleListControls()
        if (removedNode is not None and removedNode.GetAttribute(manualAngleAttributeName) == "1"
                and not slicer.mrmlScene.IsClosing()):
            self.removeManualAngleRemains(removedNode)
        if (removedNode is not None and removedNode.GetAttribute(manualVectorAttributeName) == "1"
                and not slicer.mrmlScene.IsClosing()):
            self.removeManualAngleOfVector(removedNode)
        if removedNode is not None and removedNode.GetID() in self._observedAngleMarkupIds:
            self.removeObserver(removedNode, slicer.vtkMRMLMarkupsNode.PointPositionUndefinedEvent,
                                self._anglePointPositionUndefinedCallback)
            self.removeObserver(removedNode, slicer.vtkMRMLDisplayableNode.DisplayModifiedEvent,
                                self._angleDisplayModifiedCallback)
            self.removeObserver(removedNode, vtk.vtkCommand.ModifiedEvent, self._manualAngleModifiedCallback)
            self._observedAngleMarkupIds.discard(removedNode.GetID())
            self._manualAngleNames.pop(removedNode.GetID(), None)
            return
        if removedNode is None or removedNode.GetID() not in self._observedVectorMarkupIds:
            return
        self.removeObserver(removedNode, slicer.vtkMRMLMarkupsNode.PointModifiedEvent,
                            self._vectorMarkupModifiedCallback)
        self.removeObserver(removedNode, slicer.vtkMRMLMarkupsNode.PointStartInteractionEvent,
                            self._vectorInteractionStartedCallback)
        self.removeObserver(removedNode, slicer.vtkMRMLMarkupsNode.PointEndInteractionEvent,
                            self._vectorInteractionEndedCallback)
        self._observedVectorMarkupIds.discard(removedNode.GetID())
        self._interactingVectorMarkupIds.discard(removedNode.GetID())
        if self._lastTouchedVectorMarkupId == removedNode.GetID():
            self._lastTouchedVectorMarkupId = None

    def releaseVectorObservations(self):
        """Stop following annotations that are no longer the ones the panel drives."""
        for callback in (self._vectorMarkupModifiedCallback, self._vectorInteractionStartedCallback,
                         self._vectorInteractionEndedCallback, self._anglePointPositionUndefinedCallback,
                         self._angleDisplayModifiedCallback, self._manualAngleModifiedCallback):
            self.removeObservers(callback)
        self._observedVectorMarkupIds.clear()
        self._observedAngleMarkupIds.clear()
        self._manualAngleNames.clear()
        self._interactingVectorMarkupIds.clear()
        self._lastTouchedVectorMarkupId = None
        self._annotationIndex = None
        self._branchPolyline = None
        self._branchPolylineKey = None

    def annotationIndex(self):
        """Annotations of the active output, keyed by the branch of a bifurcation they measure.

        A vector drag has to reach the angles of its branch on every move of a handle, so
        the lookup is built once and kept until the output or the scene changes.
        """
        activeOutputSetId = self._parameterNode.GetParameter("ActiveOutputSetId") if self._parameterNode else ""
        if self._annotationIndex is not None and self._annotationIndexKey == activeOutputSetId:
            return self._annotationIndex
        angleNodesByBranch = {}
        vectorNodeByBranch = {}
        for node, control in self.annotationDisplayNodes():
            bifurcationGroupId = node.GetAttribute("BifurcationGroupId")
            if bifurcationGroupId is None:
                continue
            if node.GetAttribute("CenterlineJunctionAngleVectors") == "1":
                vectorNodeByBranch[(bifurcationGroupId, node.GetAttribute("BranchGroupId"))] = node
            elif node.GetAttribute("CenterlineJunctionAngleMarkup") == "1":
                for branchAttribute in ("Branch1GroupId", "Branch2GroupId"):
                    angleNodesByBranch.setdefault(
                        (bifurcationGroupId, node.GetAttribute(branchAttribute)), []).append(node)
        self._annotationIndex = (angleNodesByBranch, vectorNodeByBranch)
        self._annotationIndexKey = activeOutputSetId
        return self._annotationIndex

    def angleLookupTable(self, scalarMinimum, scalarMaximum):
        """Plasma color table of an angle range, copied from the scene once and then reused."""
        if self._angleLookupTable is None:
            colorNode = slicer.mrmlScene.GetNodeByID("vtkMRMLColorTableNodeFilePlasma.txt")
            if colorNode is None:
                raise ValueError(_("The Plasma color table is not available."))
            self._angleLookupTable = vtk.vtkLookupTable()
            self._angleLookupTable.DeepCopy(colorNode.GetLookupTable())
        self._angleLookupTable.SetRange(scalarMinimum, scalarMaximum)
        return self._angleLookupTable

    def branchCenterlinePositions(self, vectorNode):
        """Centerline of the branch a vector measures, parsed once per vector."""
        serializedPositions = vectorNode.GetAttribute("BranchCenterlinePositions") or ""
        if not serializedPositions:
            return None
        polylineKey = (vectorNode.GetID(), len(serializedPositions))
        if self._branchPolylineKey != polylineKey:
            values = [float(value) for value in serializedPositions.split()]
            self._branchPolyline = [values[index:index + 3] for index in range(0, len(values) - 2, 3)]
            self._branchPolylineKey = polylineKey
        return self._branchPolyline if len(self._branchPolyline) >= 2 else None

    @staticmethod
    def interactingSightDirection(position):
        """Direction the user is looking along at a position, in the view being used."""
        layoutManager = slicer.app.layoutManager()
        if layoutManager is None:
            return None
        views = [layoutManager.threeDWidget(index).threeDView()
                 for index in range(layoutManager.threeDViewCount)]
        views = [view for view in views if view is not None]
        view = next((candidate for candidate in views if candidate.underMouse()),
                    views[0] if len(views) == 1 else None)
        if view is None:
            return None
        renderer = view.renderWindow().GetRenderers().GetFirstRenderer()
        camera = renderer.GetActiveCamera() if renderer else None
        if camera is None:
            return None
        if camera.GetParallelProjection():
            direction = list(camera.GetDirectionOfProjection())
        else:
            direction = [position[index] - camera.GetPosition()[index] for index in range(3)]
        length = vtk.vtkMath.Norm(direction)
        if length <= minimumVectorLength:
            return None
        return [component / length for component in direction]

    @staticmethod
    def closestPositionOnPolyline(polyline, position):
        """Position on a polyline nearest a point in space, and how far away it is."""
        closest = (None, None)
        for start, end in zip(polyline, polyline[1:]):
            segment = [end[index] - start[index] for index in range(3)]
            segmentLength2 = vtk.vtkMath.Dot(segment, segment)
            if segmentLength2 <= minimumVectorLength:
                continue
            ratio = sum((position[index] - start[index]) * segment[index] for index in range(3)) / segmentLength2
            ratio = min(1.0, max(0.0, ratio))
            candidate = [start[index] + segment[index] * ratio for index in range(3)]
            distance = math.dist(candidate, position)
            if closest[1] is None or distance < closest[1]:
                closest = (candidate, distance)
        return closest

    @staticmethod
    def closestPositionAlongSight(polyline, position, sightDirection):
        """Position on a polyline nearest the line of sight through a handle.

        Dragging in a 3D view slides a handle across a plane facing the camera, so the
        handle sits under the cursor and the line of sight through it is the line the user
        is pointing along. Measuring across that line instead of through space picks the
        part of the branch that is under the cursor rather than the part that happens to be
        nearest in depth, which is what makes the snap follow the cursor.
        """
        candidates = []
        for start, end in zip(polyline, polyline[1:]):
            segment = [end[index] - start[index] for index in range(3)]
            segmentLength2 = vtk.vtkMath.Dot(segment, segment)
            if segmentLength2 <= minimumVectorLength:
                continue
            toStart = [start[index] - position[index] for index in range(3)]
            alongSight = vtk.vtkMath.Dot(segment, sightDirection)
            denominator = segmentLength2 - alongSight * alongSight
            if denominator <= minimumVectorLength:
                # The segment runs along the line of sight, so every point of it is aimed
                # at equally well and its near end is the one to take.
                ratio = 0.0
            else:
                ratio = (alongSight * vtk.vtkMath.Dot(sightDirection, toStart)
                         - vtk.vtkMath.Dot(segment, toStart)) / denominator
            ratio = min(1.0, max(0.0, ratio))
            candidate = [start[index] + segment[index] * ratio for index in range(3)]
            toCandidate = [candidate[index] - position[index] for index in range(3)]
            depth = vtk.vtkMath.Dot(toCandidate, sightDirection)
            across = [toCandidate[index] - depth * sightDirection[index] for index in range(3)]
            candidates.append((vtk.vtkMath.Norm(across), vtk.vtkMath.Norm(toCandidate), candidate))
        if not candidates:
            return None, None
        # Where a branch doubles back, two places are under the cursor; take the nearer of
        # them so that the handle does not travel along the branch in depth.
        smallestOffset = min(candidate[0] for candidate in candidates)
        aimedAt = [candidate for candidate in candidates if candidate[0] <= smallestOffset + sightTieTolerance]
        offset, distance, closestPosition = min(aimedAt, key=lambda candidate: candidate[1])
        return closestPosition, offset

    def snapDraggedHandleToCenterline(self, vectorNode):
        """Hold the handle that is being dragged on the centerline of its own branch.

        Only the dragged handle is moved: snapping the other end as well would change a
        direction that the user did not touch. A handle carried farther than the reach of
        the snap is left where it was put, so the branch does not drag it back.
        """
        displayNode = vectorNode.GetDisplayNode()
        if displayNode.GetActiveComponentType() != slicer.vtkMRMLMarkupsDisplayNode.ComponentControlPoint:
            return
        pointIndex = displayNode.GetActiveComponentIndex()
        if not 0 <= pointIndex < vectorNode.GetNumberOfControlPoints():
            return
        polyline = self.branchCenterlinePositions(vectorNode)
        if polyline is None:
            return
        position = list(vectorNode.GetNthControlPointPositionWorld(pointIndex))
        sightDirection = self.interactingSightDirection(position)
        if sightDirection is None:
            closestPosition, offset = self.closestPositionOnPolyline(polyline, position)
        else:
            closestPosition, offset = self.closestPositionAlongSight(polyline, position, sightDirection)
        if closestPosition is None:
            return
        # How far the aim misses the branch. Depth does not count against it, so pulling a
        # handle towards or away from the camera does not switch the snap off. A vector is
        # of the order of the local vessel radius, so its length gives a reach that is
        # generous in a large vessel and tight in a small one.
        generatedLength = float(vectorNode.GetAttribute("GeneratedVectorLength") or 0.0)
        if generatedLength > minimumVectorLength and offset > maximumSnapDistanceInVectorLengths * generatedLength:
            return
        # Moving a control point costs a full markup update, so a handle that is already on
        # the branch is left alone instead of being written back onto itself.
        if math.dist(closestPosition, position) > snapTolerance:
            vectorNode.SetNthControlPointPositionWorld(pointIndex, closestPosition)

    @staticmethod
    def branchDirectionOfVector(vectorNode):
        """Outward direction and length of a branch, from the two ends of its vector markup.

        'OutwardPointIndex' is the end away from the bifurcation, which is the base of the
        vector for a parent branch and its tip for a child branch.
        """
        outwardPointIndex = int(vectorNode.GetAttribute("OutwardPointIndex") or 0)
        outwardPosition = vectorNode.GetNthControlPointPositionWorld(outwardPointIndex)
        junctionPosition = vectorNode.GetNthControlPointPositionWorld(1 - outwardPointIndex)
        direction = [outwardPosition[i] - junctionPosition[i] for i in range(3)]
        length = vtk.vtkMath.Norm(direction)
        if not math.isfinite(length) or length <= minimumVectorLength:
            return None, 0.0
        return [component / length for component in direction], length

    def updateAngleFromVectors(self, angleNode, vectorNodeByBranch):
        """Lay the rays of an angle along the current directions of its two branch vectors.

        The vertex stays at the bifurcation reference system origin: an angle is a pair of
        directions, and only those directions are edited.
        """
        bifurcationGroupId = angleNode.GetAttribute("BifurcationGroupId")
        rayScale = float(angleNode.GetAttribute("RayScale") or junctionAngleRayScale)
        junctionPosition = angleNode.GetNthControlPointPositionWorld(1)
        # Both rays move together, so the annotation is redrawn once instead of twice.
        with slicer.util.NodeModify(angleNode):
            for pointIndex, branchAttribute in ((0, "Branch1GroupId"), (2, "Branch2GroupId")):
                vectorNode = vectorNodeByBranch.get((bifurcationGroupId, angleNode.GetAttribute(branchAttribute)))
                if vectorNode is None:
                    continue
                direction, length = self.branchDirectionOfVector(vectorNode)
                if direction is None:
                    continue
                angleNode.SetNthControlPointPositionWorld(
                    pointIndex, [junctionPosition[i] + direction[i] * length * rayScale for i in range(3)])
        self.refreshAngleValue(angleNode)

    def refreshAngleValue(self, angleNode):
        """Store and recolor the measurement an angle annotation now shows."""
        angleDegrees = angleNode.GetAngleDegrees()
        if not math.isfinite(angleDegrees):
            return
        angleNode.SetAttribute("AngleDegrees", str(angleDegrees))
        lookupTable = self.angleLookupTable(float(angleNode.GetAttribute("ColorRangeMinimum") or 0.0),
                                            float(angleNode.GetAttribute("ColorRangeMaximum") or 180.0))
        color = [0.0, 0.0, 0.0]
        lookupTable.GetColor(angleDegrees, color)
        angleNode.GetDisplayNode().SetColor(color)
        angleNode.GetDisplayNode().SetSelectedColor(color)

    @vtk.calldata_type(vtk.VTK_INT)
    def onVectorMarkupModified(self, vectorNode, event=None, pointIndex=None):
        """Follow a dragged branch vector into every angle measured from that branch.

        This runs for every move of a handle. The threshold is not reapplied here, so an
        annotation does not disappear from under the cursor while it is being edited. The
        table is rewritten once the handle is let go rather than on every move, which keeps
        a drag responsive while a large table is shown. A manual vector has its own way,
        since it belongs to no branch (see onManualVectorModified).
        """
        if vectorNode.GetAttribute(manualVectorAttributeName) == "1":
            self.onManualVectorModified(vectorNode, pointIndex)
            return
        if self._updatingAnnotation or vectorNode.GetNumberOfDefinedControlPoints(True) != 2:
            return
        # Reset acts on the vector moved or selected last, so it needs no selecting after a drag.
        self._lastTouchedVectorMarkupId = vectorNode.GetID()
        self._updatingAnnotation = True
        try:
            if hasattr(self, "ui") and self.ui.snapToCenterline.checked:
                self.snapDraggedHandleToCenterline(vectorNode)
            angleNodesByBranch, vectorNodeByBranch = self.annotationIndex()
            branchKey = (vectorNode.GetAttribute("BifurcationGroupId"), vectorNode.GetAttribute("BranchGroupId"))
            angleNodes = angleNodesByBranch.get(branchKey, [])
            for angleNode in angleNodes:
                self.updateAngleFromVectors(angleNode, vectorNodeByBranch)
            if vectorNode.GetID() not in self._interactingVectorMarkupIds:
                self.updateJunctionAnglesTableRows(angleNodes, vectorNodeByBranch)
        finally:
            self._updatingAnnotation = False

    def onVectorInteractionStarted(self, vectorNode, event=None):
        """A handle is held: its angles follow every move, and the table waits for it to be let go."""
        self._interactingVectorMarkupIds.add(vectorNode.GetID())

    def onVectorInteractionEnded(self, vectorNode, event=None):
        """A handle has been let go, so the measurement it now gives is written into the table."""
        self._interactingVectorMarkupIds.discard(vectorNode.GetID())
        if vectorNode.GetAttribute(manualVectorAttributeName) == "1":
            angleNode = vectorNode.GetNodeReference(manualAngleReferenceRole)
            if angleNode is not None:
                self.writeManualAngleRow(angleNode)
            return
        angleNodesByBranch, vectorNodeByBranch = self.annotationIndex()
        branchKey = (vectorNode.GetAttribute("BifurcationGroupId"), vectorNode.GetAttribute("BranchGroupId"))
        self.updateJunctionAnglesTableRows(angleNodesByBranch.get(branchKey, []), vectorNodeByBranch)

    @staticmethod
    def vectorMoved(vectorNode):
        """Whether either end of a bifurcation vector is away from where the centerline put it."""
        values = [float(value) for value in (vectorNode.GetAttribute("GeneratedControlPointPositions") or "").split()]
        if len(values) != 6 or vectorNode.GetNumberOfControlPoints() < 2:
            return False
        return any(math.dist(vectorNode.GetNthControlPointPositionWorld(pointIndex),
                             values[3 * pointIndex:3 * pointIndex + 3]) > movedVectorTolerance
                   for pointIndex in range(2))

    @staticmethod
    def junctionAnglesTableNode(outputSetId):
        """The results table of a computation, which carries its output set ID as an attribute."""
        if not outputSetId:
            return None
        for tableNode in slicer.util.getNodesByClass("vtkMRMLTableNode"):
            if (tableNode.GetAttribute("CenterlineJunctionAngles") == "1"
                    and tableNode.GetAttribute("OutputSetId") == outputSetId):
                return tableNode
        return None

    def junctionAngleRowValues(self, angleNode, vectorNodeByBranch):
        """The values of the table row of an angle, from its two branch vectors as they are now.

        Every column that depends on the direction of a branch is measured again, as VMTK
        measured it, from the two vectors; the junction position and the reference system
        of the bifurcation stay as they were computed. A pair whose two vectors are both
        where the centerline put them gets back the values computed first, exactly, and is
        not 'Edited'. A table computed before the reference system was stored on the angles
        has no plane to measure against, so the plane angles of an edited row are left empty
        (NaN) there. Returns None when a vector of the pair is missing or has no direction.
        """
        bifurcationGroupId = angleNode.GetAttribute("BifurcationGroupId")
        vectorNodes = [vectorNodeByBranch.get((bifurcationGroupId, angleNode.GetAttribute(branchAttribute)))
                       for branchAttribute in ("Branch1GroupId", "Branch2GroupId")]
        if None in vectorNodes:
            return None
        if not any(self.vectorMoved(vectorNode) for vectorNode in vectorNodes):
            values = {columnName: float(angleNode.GetAttribute("Generated" + columnName))
                      for columnName in directionDependentColumnNames}
            values[editedColumnName] = 0
            return values
        directions = [self.branchDirectionOfVector(vectorNode)[0] for vectorNode in vectorNodes]
        if None in directions:
            return None
        values = {"AngleDegrees": math.degrees(vtk.vtkMath.AngleBetweenVectors(*directions)),
                  editedColumnName: 1}
        normal = [float(value) for value in (angleNode.GetAttribute("BifurcationNormal") or "").split()]
        upNormal = [float(value) for value in (angleNode.GetAttribute("BifurcationUpNormal") or "").split()]
        if len(normal) == 3 and len(upNormal) == 3:
            (inPlane1, outOfPlane1), (inPlane2, outOfPlane2) = [
                self.logic.branchPlaneAngles(direction, normal, upNormal) for direction in directions]
            values["InPlaneAngleDegrees"] = abs(self.logic.wrapAngleDegrees(inPlane1 - inPlane2))
            values["Branch1OutOfPlaneAngleDegrees"] = outOfPlane1
            values["Branch2OutOfPlaneAngleDegrees"] = outOfPlane2
        else:
            for columnName in directionDependentColumnNames[1:]:
                values[columnName] = float("nan")
        return values

    def updateJunctionAnglesTableRows(self, angleNodes, vectorNodeByBranch):
        """Rewrite the table rows of these angles from their branch vectors as they are now.

        The table is the record of the measurement that is saved with the scene and
        exported, so it follows a corrected vector, and its 'Edited' column tells a
        corrected row from one VMTK computed. The values computed first are kept on each
        angle, which is what lets a reset vector give them back exactly; a table from an
        older version has them taken from its row before the row is first rewritten.
        """
        if not angleNodes:
            return
        tableNode = self.junctionAnglesTableNode(angleNodes[0].GetAttribute("OutputSetId"))
        if tableNode is None:
            return
        table = tableNode.GetTable()
        keyColumns = [table.GetColumnByName(columnName)
                      for columnName in ("BifurcationGroupId", "Branch1GroupId", "Branch2GroupId")]
        valueColumns = {columnName: table.GetColumnByName(columnName) for columnName in directionDependentColumnNames}
        if None in keyColumns or None in valueColumns.values():
            return
        rowsByPair = {tuple(str(column.GetValue(rowIndex)) for column in keyColumns): rowIndex
                      for rowIndex in range(table.GetNumberOfRows())}
        wasModifying = tableNode.StartModify()
        try:
            editedColumn = self.logic.editedColumn(tableNode)
            for angleNode in angleNodes:
                rowIndex = rowsByPair.get(tuple(angleNode.GetAttribute(attribute) for attribute
                                                in ("BifurcationGroupId", "Branch1GroupId", "Branch2GroupId")))
                if rowIndex is None:
                    continue
                for columnName, column in valueColumns.items():
                    if angleNode.GetAttribute("Generated" + columnName) is None:
                        angleNode.SetAttribute("Generated" + columnName, str(column.GetValue(rowIndex)))
                values = self.junctionAngleRowValues(angleNode, vectorNodeByBranch)
                if values is None:
                    continue
                for columnName, column in valueColumns.items():
                    column.SetValue(rowIndex, values[columnName])
                editedColumn.SetValue(rowIndex, values[editedColumnName])
            table.Modified()
        finally:
            tableNode.EndModify(wasModifying)

    def vectorToReset(self):
        """The bifurcation vector that Reset selected vector acts on.

        That is the vector moved or selected last, so that a vector can be put back right
        after it has been dragged: a click on a handle does not select it, and selecting it
        takes its context menu. Where no vector has been touched since the angles were
        computed or the scene was opened, it is a vector one of whose handles is selected
        or under the pointer. A manual vector was put where it is by hand, so it has
        nowhere to be reset to and is never chosen.
        """
        lastTouchedNode = (slicer.mrmlScene.GetNodeByID(self._lastTouchedVectorMarkupId)
                           if self._lastTouchedVectorMarkupId else None)
        if lastTouchedNode is not None and lastTouchedNode.GetID() in self._observedVectorMarkupIds:
            return lastTouchedNode
        for node, control in self.annotationDisplayNodes():
            if (node.GetAttribute("CenterlineJunctionAngleVectors") != "1"
                    or node.GetAttribute(manualVectorAttributeName) == "1"):
                continue
            displayNode = node.GetDisplayNode()
            if (displayNode.GetActiveComponentType() != slicer.vtkMRMLMarkupsDisplayNode.ComponentNone
                    or any(node.GetNthControlPointSelected(index) for index in range(node.GetNumberOfControlPoints()))):
                return node
        return None

    def onResetSelectedVector(self):
        """Put an edited branch vector back where the centerline put it, angles included."""
        selectedNode = self.vectorToReset()
        if selectedNode is None:
            slicer.util.infoDisplay(_("Drag a bifurcation vector or select one of its handles, then click Reset selected vector."))
            return
        self._updatingAnnotation = True
        try:
            self.restoreVectorControlPoints(selectedNode)
        finally:
            self._updatingAnnotation = False
        # The vector is put back by the button, not held, so its table rows are rewritten now.
        self._interactingVectorMarkupIds.discard(selectedNode.GetID())
        self.onVectorMarkupModified(selectedNode)
        # A vector that has been put back is not the one to reset next.
        self._lastTouchedVectorMarkupId = None
        minimumAngle = self.ui.minimumAngleSpinBox.value
        angleNodesByBranch, vectorNodeByBranch = self.annotationIndex()
        branchKey = (selectedNode.GetAttribute("BifurcationGroupId"), selectedNode.GetAttribute("BranchGroupId"))
        for angleNode in angleNodesByBranch.get(branchKey, ()):
            angleNode.SetAttribute("ThresholdVisible", "1" if angleNode.GetAngleDegrees() >= minimumAngle else "0")
        self.applyDisplayControls()

    def refreshBranchOrderControls(self, caller=None, event=None):
        orders = sorted({int(node.GetAttribute("BranchOrder")) for node, _ in self.annotationDisplayNodes()
                         if node.GetAttribute("BranchOrder") is not None})
        for order in list(self._branchOrderCheckboxes):
            if order not in orders:
                checkbox = self._branchOrderCheckboxes.pop(order)
                self.ui.branchOrdersWidget.layout().removeWidget(checkbox)
                checkbox.deleteLater()
        hiddenOrders = self._parameterNode.GetParameter("HiddenBranchOrders").split() if self._parameterNode else []
        for order in orders:
            if order not in self._branchOrderCheckboxes:
                checkbox = qt.QCheckBox(_("Unassigned branch order") if order < 0
                                        else _("Branch order {order}").format(order=order))
                self.ui.branchOrdersWidget.layout().insertWidget(orders.index(order), checkbox)
                self._branchOrderCheckboxes[order] = checkbox
                checkbox.connect("toggled(bool)", self.onDisplayControlsChanged)
            checkbox = self._branchOrderCheckboxes[order]
            blocked = checkbox.blockSignals(True)
            checkbox.checked = str(order) not in hiddenOrders
            checkbox.blockSignals(blocked)

    def onDisplayControlsChanged(self, *args):
        if self._parameterNode:
            with slicer.util.NodeModify(self._parameterNode):
                for name in savedCheckBoxNames:
                    self._parameterNode.SetParameter(name, "1" if getattr(self.ui, name).checked else "0")
                for buttonName in ("vectorColorButton", "manualVectorColorButton"):
                    color = getattr(self.ui, buttonName).color
                    self._parameterNode.SetParameter(buttonName, " ".join(str(value) for value in
                                                     (color.redF(), color.greenF(), color.blueF())))
                for sliderName, parameterName, defaultValue, sliderFactor in sizeSliders:
                    self._parameterNode.SetParameter(parameterName, str(self.displaySize(parameterName)))
                self._parameterNode.SetParameter("HiddenBranchOrders", " ".join(
                    str(order) for order, checkbox in self._branchOrderCheckboxes.items() if not checkbox.checked))
        self.applyDisplayControls()

    def displaySize(self, parameterName):
        """A size from the display options, as the value of the display node property it sets."""
        for sliderName, name, defaultValue, sliderFactor in sizeSliders:
            if name == parameterName:
                return getattr(self.ui, sliderName).value / sliderFactor
        raise KeyError(parameterName)

    def shownByDisplayOptions(self, node, control, showOnlyAngleList):
        """Whether the display options show an annotation of the active output: its element,
        pair type and branch order check boxes, and for an angle the minimum angle and the
        angle list. An angle hidden from its right-click menu is hidden whatever these say."""
        order = node.GetAttribute("BranchOrder")
        checkbox = self._branchOrderCheckboxes.get(int(order)) if order is not None else None
        pairControl = {"parent-child": "showParentChild", "child-child": "showChildChild"}.get(node.GetAttribute("PairType"))
        shown = (checkbox is None or checkbox.checked) and (pairControl is None or getattr(self.ui, pairControl).checked)
        if node.GetAttribute("CenterlineJunctionAngleMarkup") == "1":
            return (shown and self.ui.showAnnotations.checked and node.GetAttribute("ThresholdVisible") != "0"
                    and (not showOnlyAngleList or node.GetAttribute(angleListAttributeName) == "1"))
        return shown and getattr(self.ui, control).checked

    def applyDisplayControls(self):
        showOnlyAngleList = self.showOnlyAngleList()
        angleTextScale = self.displaySize("AngleTextScale")
        angleLineThickness = self.displaySize("AngleLineThickness")
        vectorLineThickness = self.displaySize("VectorLineThickness")
        vectorColors = {}
        for manual, buttonName in ((False, "vectorColorButton"), (True, "manualVectorColorButton")):
            qcolor = getattr(self.ui, buttonName).color
            vectorColors[manual] = (qcolor.redF(), qcolor.greenF(), qcolor.blueF())
        # The views are drawn once, after every annotation has been changed: a view asked to draw
        # again and again from one long call draws at its frame rate regardless, and drawing a
        # large tree takes far longer than changing it.
        with slicer.util.RenderBlocker():
            for node, control in self.annotationDisplayNodes():
                shown = self.shownByDisplayOptions(node, control, showOnlyAngleList)
                display = node.GetDisplayNode()
                if node.GetAttribute("CenterlineJunctionAngleMarkup") == "1":
                    display.SetVisibility(shown and node.GetAttribute(hiddenAngleAttributeName) != "1")
                    display.SetTextScale(angleTextScale)
                    display.SetLineThickness(angleLineThickness)
                    continue
                display.SetVisibility(shown)
                if control != "showVectors":
                    continue
                color = vectorColors[node.GetAttribute(manualVectorAttributeName) == "1"]
                display.SetColor(color)
                if node.IsA("vtkMRMLMarkupsNode"):
                    display.SetSelectedColor(color)
                display.SetLineThickness(vectorLineThickness)
            self.applyAngleLocks()
        self.refreshAngleListControls()

    def onApplyButton(self):
        with slicer.util.tryWithErrorDisplay(_("Failed to compute junction angles."), waitCursor=True):
            inputCenterline = self.ui.inputSelector.currentNode()
            if inputCenterline is None:
                raise ValueError(_("Please select a centerline model."))
            progressDialog = self.createProgressDialog()
            try:
                self.updateProgress(progressDialog, self.branchExtractionProgressMessage(inputCenterline.GetPolyData()), None)
                self.logic.splitCenterlines(inputCenterline.GetPolyData())
                self.updateProgress(progressDialog, _("Computing junction angles..."), 25)
                junctionAngles = self.logic.processJunctionAngles()
                if not junctionAngles:
                    slicer.util.infoDisplay(_("No junction angles were computed: the centerline has no measurable bifurcation."))
                    return
                self.updateProgress(progressDialog, _("Creating junction angle table..."), 50)
                slicer.mrmlScene.StartState(slicer.mrmlScene.BatchProcessState)
                try:
                    label = _("Centerline junction angles") + " - " + inputCenterline.GetName()
                    tableNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLTableNode", label)
                    outputSetId = tableNode.GetID()
                    tableNode.SetAttribute("CenterlineJunctionAngles", "1")
                    tableNode.SetAttribute("OutputSetId", outputSetId)
                    # The panel follows one output at a time, so the vectors of the previous
                    # one stop being observed as soon as this one takes over.
                    self.releaseVectorObservations()
                    previousOutputSetId = self._parameterNode.GetParameter("ActiveOutputSetId")
                    self._parameterNode.SetParameter("ActiveOutputSetId", outputSetId)
                    self.logic.populateJunctionAnglesTable(tableNode, junctionAngles)
                    self.updateProgress(progressDialog, _("Creating junction angle annotations..."), 80)
                    angleFolder = self._createSubjectHierarchyFolderNode(label + _(" annotations"))
                    self._createJunctionAngleGroupComponents(
                        junctionAngles, self.logic.computeBifurcationVectors(), angleFolder, outputSetId)
                    self.adoptManualAngles(previousOutputSetId, outputSetId)
                finally:
                    slicer.mrmlScene.EndState(slicer.mrmlScene.BatchProcessState)
                self.refreshBranchOrderControls()
                self.applyDisplayControls()
                self.updateProgress(progressDialog, _("Finished computing junction angles."), 100)
            finally:
                progressDialog.close()

    def createProgressDialog(self):
        progressDialog = qt.QProgressDialog(slicer.util.mainWindow())
        progressDialog.setWindowTitle(_("Centerline junction angles"))
        progressDialog.setLabelText(_("Starting computation..."))
        progressDialog.setCancelButton(None)
        progressDialog.setRange(0, 0)
        progressDialog.minimumDuration = 0
        progressDialog.windowModality = qt.Qt.WindowModal
        progressDialog.show()
        slicer.app.processEvents()
        return progressDialog

    def updateProgress(self, progressDialog, message, value) -> None:
        logging.info(message)
        progressDialog.setLabelText(message)
        if value is None:
            progressDialog.setRange(0, 0)
        else:
            progressDialog.setRange(0, 100)
            progressDialog.value = value
        slicer.util.showStatusMessage(message, 3000)
        slicer.app.processEvents()

    def branchExtractionProgressMessage(self, inputCenterline):
        if inputCenterline:
            return _("Analyzing centerline topology with VMTK ({points} points, {cells} cells). "
                     "Slicer may not respond during this step.").format(
                         points=inputCenterline.GetNumberOfPoints(),
                         cells=inputCenterline.GetNumberOfCells())
        return _("Analyzing centerline topology with VMTK. Slicer may not respond during this step.")

    def onFilterButton(self):
        count = self.filterJunctionAngleAnnotations(self.ui.minimumAngleSpinBox.value)
        slicer.util.showStatusMessage(
            _("{count} junction angle annotations meet the threshold.").format(count=count), 3000)

    def onShowAllButton(self):
        count = self.filterJunctionAngleAnnotations(0.0)
        slicer.util.showStatusMessage(
            _("{count} junction angle annotations restored.").format(count=count), 3000)

    def listedAngleNodes(self):
        """The angles of the active output that are in the angle list."""
        return [node for node, _ in self.annotationDisplayNodes()
                if node.GetAttribute("CenterlineJunctionAngleMarkup") == "1"
                and node.GetAttribute(angleListAttributeName) == "1"]

    def showOnlyAngleList(self):
        return bool(self._parameterNode) and self._parameterNode.GetParameter("ShowOnlyAngleList") == "1"

    def setShowOnlyAngleList(self, showOnly):
        if self._parameterNode:
            self._parameterNode.SetParameter("ShowOnlyAngleList", "1" if showOnly else "0")
        self.applyDisplayControls()

    @staticmethod
    def angleCountText(count):
        if count == 0:
            return _("No angles")
        if count == 1:
            return _("1 angle")
        return _("{count} angles").format(count=count)

    def refreshAngleListControls(self):
        """Show how many angles the angle list holds and how many are hidden, and enable the
        buttons that have something to act on."""
        count = len(self.listedAngleNodes())
        text = self.angleCountText(count)
        showOnly = self.showOnlyAngleList()
        if count and showOnly:
            text += _(", only these shown")
        self.ui.angleListCountLabel.text = text
        self.ui.showOnlyAngleListButton.enabled = count > 0 and not showOnly
        self.ui.showAllAnglesButton.enabled = showOnly
        self.ui.clearAngleListButton.enabled = count > 0
        hiddenCount = len(self.hiddenAngleNodes())
        self.ui.hiddenAngleCountLabel.text = self.angleCountText(hiddenCount)
        self.ui.unhideAllAnglesButton.enabled = hiddenCount > 0

    def setAngleListed(self, angleNode, listed):
        """Add an angle to the angle list or take it out, and say so in the status bar.

        The list is an attribute of each angle, so it is saved with the scene.
        """
        if listed:
            angleNode.SetAttribute(angleListAttributeName, "1")
        else:
            angleNode.RemoveAttribute(angleListAttributeName)
        count = len(self.listedAngleNodes())
        if count == 0 and self.showOnlyAngleList():
            # Showing only an empty list would hide every angle.
            self._parameterNode.SetParameter("ShowOnlyAngleList", "0")
        self.applyDisplayControls()
        message = (_("{name} added to the angle list ({count} in list).") if listed
                   else _("{name} removed from the angle list ({count} in list)."))
        slicer.util.showStatusMessage(message.format(name=angleNode.GetName(), count=count), 3000)
        return count

    def onShowOnlyAngleList(self):
        count = len(self.listedAngleNodes())
        if not count:
            slicer.util.showStatusMessage(_("The angle list is empty: add angles from their right-click menu."), 3000)
            return
        self.setShowOnlyAngleList(True)
        message = (_("Showing only the angle in the list.") if count == 1
                   else _("Showing only the {count} angles in the list.").format(count=count))
        slicer.util.showStatusMessage(message, 3000)

    def onShowAllAngles(self):
        self.setShowOnlyAngleList(False)
        slicer.util.showStatusMessage(_("Showing the angles outside the list again."), 3000)

    def onClearAngleList(self):
        listedNodes = self.listedAngleNodes()
        for angleNode in listedNodes:
            angleNode.RemoveAttribute(angleListAttributeName)
        self.setShowOnlyAngleList(False)
        message = (_("1 angle taken out of the angle list.") if len(listedNodes) == 1
                   else _("{count} angles taken out of the angle list.").format(count=len(listedNodes)))
        slicer.util.showStatusMessage(message, 3000)

    def hiddenAngleNodes(self):
        """The angles of the active output that have been hidden from their right-click menu or eye icon."""
        return [node for node, control in self.annotationDisplayNodes()
                if node.GetAttribute("CenterlineJunctionAngleMarkup") == "1"
                and node.GetAttribute(hiddenAngleAttributeName) == "1"]

    def inActiveOutput(self, node):
        activeOutputSetId = self._parameterNode.GetParameter("ActiveOutputSetId") if self._parameterNode else ""
        return not activeOutputSetId or node.GetAttribute("OutputSetId") == activeOutputSetId

    def setAngleHidden(self, angleNode, hidden, visibilitySet=False):
        """Hide an angle or show it again, and say so in the status bar.

        Hiding is an attribute of the angle, so it is saved with the scene, and the display
        options leave it alone: a hidden angle stays hidden until it is shown again from its
        right-click menu, its eye icon in the Data module, or Unhide all. An angle shown again
        is drawn where the display options show it. Where the eye icon has set the visibility
        already, only the attribute is set here.
        """
        if hidden:
            angleNode.SetAttribute(hiddenAngleAttributeName, "1")
        else:
            angleNode.RemoveAttribute(hiddenAngleAttributeName)
        display = angleNode.GetDisplayNode()
        if display is not None and not visibilitySet:
            # The display options drive the active output; an angle of an older one is shown as asked.
            shown = (not self.inActiveOutput(angleNode)
                     or self.shownByDisplayOptions(angleNode, None, self.showOnlyAngleList()))
            display.SetVisibility(shown and not hidden)
        self.refreshAngleListControls()
        count = len(self.hiddenAngleNodes())
        if hidden:
            message = _("{name} hidden ({count} hidden).")
        elif display is not None and not display.GetVisibility():
            message = _("{name} shown again, but the other display options still hide it ({count} hidden).")
        else:
            message = _("{name} shown again ({count} hidden).")
        slicer.util.showStatusMessage(message.format(name=angleNode.GetName(), count=count), 3000)
        return count

    def onUnhideAllAngles(self):
        hiddenNodes = self.hiddenAngleNodes()
        for angleNode in hiddenNodes:
            angleNode.RemoveAttribute(hiddenAngleAttributeName)
        self.applyDisplayControls()
        message = (_("1 angle unhidden.") if len(hiddenNodes) == 1
                   else _("{count} angles unhidden.").format(count=len(hiddenNodes)))
        slicer.util.showStatusMessage(message, 3000)

    def filterJunctionAngleAnnotations(self, minimumAngleDegrees):
        """Hide angle annotations below the threshold without changing colors or data."""
        count = 0
        for angleNode, control in self.annotationDisplayNodes():
            if angleNode.GetAttribute("CenterlineJunctionAngleMarkup") != "1":
                continue
            angleValue = angleNode.GetAttribute("AngleDegrees")
            if not angleValue:
                continue
            visible = float(angleValue) >= minimumAngleDegrees
            angleNode.SetAttribute("ThresholdVisible", "1" if visible else "0")
            count += int(visible)
        self.applyDisplayControls()
        return count

    # Manual angles. A manual angle is measured between two vectors the user draws, each by a
    # click on its start and one on its end, rather than between two branches of a bifurcation.
    # Its vectors are line markups like the bifurcation vectors, and the angle a locked angle
    # markup like the computed ones, so the display options, the angle list, hiding and the
    # table treat it as they treat those. What differs is said where it differs.

    @staticmethod
    def manualVectorNodes(angleNode):
        """The two vectors of a manual angle; either is None where it has been deleted."""
        return [angleNode.GetNodeReference(role) for role in manualVectorReferenceRoles]

    @staticmethod
    def manualVectorName(angleName, vectorIndex):
        return _("{name}: vector {index}").format(name=angleName, index=vectorIndex)

    @staticmethod
    def manualAngleNodes(outputSetId):
        """The manual angles of an output."""
        return [node for node in slicer.util.getNodesByClass("vtkMRMLMarkupsAngleNode")
                if node.GetAttribute(manualAngleAttributeName) == "1" and node.GetAttribute("OutputSetId") == outputSetId]

    @staticmethod
    def nextManualAngleNumber():
        """The number of the next manual angle: one more than the highest in the scene, so that no
        two manual angles share one."""
        numbers = [int(node.GetAttribute("ManualAngleNumber") or 0)
                   for node in slicer.util.getNodesByClass("vtkMRMLMarkupsNode")
                   if "1" in (node.GetAttribute(manualAngleAttributeName), node.GetAttribute(manualVectorAttributeName))]
        return max(numbers, default=0) + 1

    def setAddManualAngleButtonChecked(self, checked):
        """Show on the button whether a manual angle is being placed, without starting or cancelling one."""
        button = self.ui.addManualAngleButton
        blocked = button.blockSignals(True)
        button.checked = checked
        button.text = _("Cancel manual angle") if checked else _("Add manual angle")
        button.blockSignals(blocked)
        button.enabled = checked or self.ui.inputSelector.currentNode() is not None

    def onAddManualAngleToggled(self, checked):
        if checked:
            self.startManualAngle()
        else:
            self.cancelManualAngle()

    def startManualAngle(self):
        """Start placing a manual angle: four clicks, the start and the end of its first vector,
        then those of its second.

        Each vector is placed in Slicer's own place mode, one at a time. Place mode leaves by
        itself once a vector has both its ends, which is when the next vector is placed or the
        angle made (see continueManualPlacement); place mode left in any other way, with Escape,
        a right-click or the toolbar, cancels the manual angle. Place mode is set not to be
        persistent while the angle is placed, since a persistent one would go on to a new line
        markup of its own after the first vector, and is given back as it was afterwards.
        """
        if self._manualPlacement is not None:
            return
        centerlineNode = self.ui.inputSelector.currentNode()
        if centerlineNode is None:
            self.setAddManualAngleButtonChecked(False)
            slicer.util.infoDisplay(_("Select the input centerline first: the vectors of a manual angle snap to it."))
            return
        if not self.ui.showVectors.checked:
            # A manual angle is placed, and edited afterwards, by its vectors.
            self.ui.showVectors.checked = True
        number = self.nextManualAngleNumber()
        name = _("Manual angle {number}").format(number=number)
        outputSetId = self._parameterNode.GetParameter("ActiveOutputSetId") if self._parameterNode else ""
        vectorNodes = [self._createManualVectorMarkup(name, number, vectorIndex, outputSetId) for vectorIndex in (1, 2)]
        interactionNode = slicer.app.applicationLogic().GetInteractionNode()
        self._manualPlacement = {"number": number, "name": name,
                                 "vectorIds": [vectorNode.GetID() for vectorNode in vectorNodes],
                                 "persistence": interactionNode.GetPlaceModePersistence(), "placing": 0}
        for vectorNode in vectorNodes:
            self.observeVectorMarkup(vectorNode)
        self.addObserver(interactionNode, interactionNode.InteractionModeChangedEvent,
                         self._interactionModeChangedCallback)
        self.setAddManualAngleButtonChecked(True)
        self.placeManualVector(0)

    def placeManualVector(self, vectorIndex):
        """Put Slicer in place mode for one vector of the manual angle being placed."""
        placement = self._manualPlacement
        vectorNode = slicer.mrmlScene.GetNodeByID(placement["vectorIds"][vectorIndex])
        placement["placing"] = vectorIndex
        selectionNode = slicer.app.applicationLogic().GetSelectionNode()
        selectionNode.SetReferenceActivePlaceNodeClassName("vtkMRMLMarkupsLineNode")
        selectionNode.SetActivePlaceNodeID(vectorNode.GetID())
        interactionNode = slicer.app.applicationLogic().GetInteractionNode()
        interactionNode.SetPlaceModePersistence(0)
        interactionNode.SetCurrentInteractionMode(interactionNode.Place)
        slicer.util.showStatusMessage(_("{name}: click the start of vector {index}, then its end.").format(
            name=placement["name"], index=vectorIndex + 1))

    def onManualPlacementInteractionModeChanged(self, interactionNode, event=None):
        """Place mode has been left or entered while a manual angle is placed.

        What follows is decided once the event is over, since place mode is left from inside
        Slicer's placing of the last point of a vector.
        """
        if self._manualPlacement is None or interactionNode.GetCurrentInteractionMode() == interactionNode.Place:
            return
        qt.QTimer.singleShot(0, self.continueManualPlacement)

    def continueManualPlacement(self):
        """Go on from a vector whose placing has ended: to the second vector, to the angle, or,
        where the vector was left unfinished, to cancelling the manual angle."""
        placement = self._manualPlacement
        interactionNode = slicer.app.applicationLogic().GetInteractionNode()
        if placement is None or interactionNode.GetCurrentInteractionMode() == interactionNode.Place:
            return
        vectorNodes = [slicer.mrmlScene.GetNodeByID(vectorId) for vectorId in placement["vectorIds"]]
        if None in vectorNodes or vectorNodes[placement["placing"]].GetNumberOfDefinedControlPoints() < 2:
            self.cancelManualAngle()
        elif placement["placing"] == 0:
            self.placeManualVector(1)
        else:
            self.finishManualAngle()

    def endManualPlacement(self, removeVectors):
        """Stop placing a manual angle, give back the place mode persistence, and remove the
        vectors placed so far where asked to."""
        placement = self._manualPlacement
        if placement is None:
            return
        self._manualPlacement = None
        interactionNode = slicer.app.applicationLogic().GetInteractionNode()
        self.removeObserver(interactionNode, interactionNode.InteractionModeChangedEvent,
                            self._interactionModeChangedCallback)
        if interactionNode.GetCurrentInteractionMode() == interactionNode.Place:
            interactionNode.SwitchToViewTransformMode()
        interactionNode.SetPlaceModePersistence(placement["persistence"])
        selectionNode = slicer.app.applicationLogic().GetSelectionNode()
        if selectionNode.GetActivePlaceNodeID() in placement["vectorIds"]:
            selectionNode.SetActivePlaceNodeID(None)
        if removeVectors:
            for vectorId in placement["vectorIds"]:
                vectorNode = slicer.mrmlScene.GetNodeByID(vectorId)
                if vectorNode is not None:
                    slicer.mrmlScene.RemoveNode(vectorNode)
        if hasattr(self, "ui"):
            self.setAddManualAngleButtonChecked(False)

    def cancelManualAngle(self):
        placement = self._manualPlacement
        if placement is None:
            self.setAddManualAngleButtonChecked(False)
            return
        self.endManualPlacement(removeVectors=True)
        slicer.util.showStatusMessage(_("{name} cancelled.").format(name=placement["name"]), 3000)

    def finishManualAngle(self):
        """Make the angle of the manual angle whose two vectors have been placed, and its table row."""
        placement = self._manualPlacement
        vectorNodes = [slicer.mrmlScene.GetNodeByID(vectorId) for vectorId in placement["vectorIds"]]
        self.endManualPlacement(removeVectors=False)
        tableNode = self.manualAngleTableNode()
        outputSetId = tableNode.GetAttribute("OutputSetId")
        for vectorNode in vectorNodes:
            # The two ends are the measurement, so they can be dragged but not deleted.
            vectorNode.SetFixedNumberOfControlPoints(True)
            vectorNode.SetAttribute("OutputSetId", outputSetId)
        angleNode = self._createManualAngleMarkup(placement["name"], placement["number"], vectorNodes, outputSetId)
        self.updateManualAngle(angleNode)
        self.writeManualAngleRow(angleNode)
        self.applyDisplayControls()
        slicer.util.showStatusMessage(_("{name}: {angle:.1f}°").format(
            name=angleNode.GetName(), angle=angleNode.GetAngleDegrees()), 5000)
        return angleNode

    def manualAngleTableNode(self):
        """The table the rows of manual angles go in: that of the active output, made where there
        is none, so that a manual angle can be measured before anything is computed."""
        outputSetId = self._parameterNode.GetParameter("ActiveOutputSetId") if self._parameterNode else ""
        tableNode = self.junctionAnglesTableNode(outputSetId)
        if tableNode is not None:
            return tableNode
        centerlineNode = self.ui.inputSelector.currentNode()
        label = _("Centerline junction angles")
        if centerlineNode is not None:
            label += " - " + centerlineNode.GetName()
        tableNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLTableNode", label)
        tableNode.SetAttribute("CenterlineJunctionAngles", "1")
        # An output whose table has been deleted keeps its annotations and gets a new table.
        outputSetId = outputSetId or tableNode.GetID()
        tableNode.SetAttribute("OutputSetId", outputSetId)
        self.logic.populateJunctionAnglesTable(tableNode, [])
        if self._parameterNode:
            self._parameterNode.SetParameter("ActiveOutputSetId", outputSetId)
        return tableNode

    def manualAngleFolder(self):
        """The subject hierarchy folder of the manual angles, made the first time it is needed.
        It is apart from the folders of a computation, so computing again leaves it alone."""
        shNode = slicer.vtkMRMLSubjectHierarchyNode.GetSubjectHierarchyNode(slicer.mrmlScene)
        sceneItemId = shNode.GetSceneItemID()
        children = vtk.vtkIdList()
        shNode.GetItemChildren(sceneItemId, children, False)
        for childIndex in range(children.GetNumberOfIds()):
            if shNode.GetItemAttribute(children.GetId(childIndex), manualAngleFolderAttributeName) == "1":
                return children.GetId(childIndex)
        folderId = shNode.CreateFolderItem(sceneItemId, _("Manual angles"))
        shNode.SetItemAttribute(folderId, manualAngleFolderAttributeName, "1")
        return folderId

    def _createManualVectorMarkup(self, angleName, number, vectorIndex, outputSetId):
        """One vector of a manual angle, empty, to be placed with two clicks. It is styled as a
        bifurcation vector, in the manual vector color."""
        vectorNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsLineNode", " ")
        vectorNode.SetName(self.manualVectorName(angleName, vectorIndex))
        vectorNode.CreateDefaultDisplayNodes()
        vectorNode.SetAttribute("CenterlineJunctionAngles", "1")
        vectorNode.SetAttribute("CenterlineJunctionAngleVectors", "1")
        vectorNode.SetAttribute(manualVectorAttributeName, "1")
        vectorNode.SetAttribute("ManualAngleNumber", str(number))
        vectorNode.SetAttribute("ManualVectorIndex", str(vectorIndex))
        vectorNode.SetAttribute("OutputSetId", outputSetId)
        qcolor = self.ui.manualVectorColorButton.color
        color = (qcolor.redF(), qcolor.greenF(), qcolor.blueF())
        displayNode = vectorNode.GetDisplayNode()
        displayNode.SetColor(color)
        displayNode.SetSelectedColor(color)
        displayNode.SetOpacity(bifurcationVectorOpacity)
        displayNode.SetGlyphScale(bifurcationVectorGlyphScale)
        displayNode.SetLineThickness(self.displaySize("VectorLineThickness"))
        displayNode.SetPointLabelsVisibility(False)
        displayNode.SetPropertiesLabelVisibility(False)
        displayNode.SetOccludedVisibility(True)
        displayNode.SetOccludedOpacity(occludedOpacity)
        self._reparentNodeToSubjectHierarchyFolderNode(self.manualAngleFolder(), vectorNode)
        return vectorNode

    def manualColorRange(self, outputSetId):
        """The angle range the colors of an output's manual angles are mapped over: that of its
        computed angles, so that the colors of both compare, or 0-180 degrees where none were computed."""
        for node in slicer.util.getNodesByClass("vtkMRMLMarkupsAngleNode"):
            if (node.GetAttribute("CenterlineJunctionAngleMarkup") == "1" and node.GetAttribute("OutputSetId") == outputSetId
                    and node.GetAttribute(manualAngleAttributeName) != "1" and node.GetAttribute("ColorRangeMinimum")):
                return float(node.GetAttribute("ColorRangeMinimum")), float(node.GetAttribute("ColorRangeMaximum"))
        return 0.0, 180.0

    def _createManualAngleMarkup(self, name, number, vectorNodes, outputSetId):
        """The angle of a manual angle, styled and locked as a computed angle and tied to its two
        vectors by node references, which keep the tie when the scene is saved or imported."""
        angleNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsAngleNode", " ")
        angleNode.SetName(name)
        angleNode.CreateDefaultDisplayNodes()
        for pointIndex in range(3):
            angleNode.AddControlPoint(vtk.vtkVector3d(0.0, 0.0, 0.0))
            angleNode.SetNthControlPointSelected(pointIndex, False)
            angleNode.SetNthControlPointLabel(pointIndex, "")
        self.lockAngleMarkup(angleNode, True)
        angleNode.SetAttribute("CenterlineJunctionAngles", "1")
        angleNode.SetAttribute("CenterlineJunctionAngleMarkup", "1")
        angleNode.SetAttribute(manualAngleAttributeName, "1")
        angleNode.SetAttribute("ManualAngleNumber", str(number))
        angleNode.SetAttribute("OutputSetId", outputSetId)
        angleNode.SetAttribute("ThresholdVisible", "1")
        colorRange = self.manualColorRange(outputSetId)
        angleNode.SetAttribute("ColorRangeMinimum", str(colorRange[0]))
        angleNode.SetAttribute("ColorRangeMaximum", str(colorRange[1]))
        for role, vectorNode in zip(manualVectorReferenceRoles, vectorNodes):
            angleNode.SetNodeReferenceID(role, vectorNode.GetID())
            vectorNode.SetNodeReferenceID(manualAngleReferenceRole, angleNode.GetID())
        measurement = angleNode.GetMeasurement("angle")
        if measurement:
            measurement.SetPrintFormat("%3.1f°")
        displayNode = angleNode.GetDisplayNode()
        displayNode.SetGlyphScale(0.7)
        displayNode.SetLineThickness(self.displaySize("AngleLineThickness"))
        displayNode.SetPointLabelsVisibility(False)
        displayNode.SetPropertiesLabelVisibility(True)
        # The label keeps Slicer's own format, the name and the measurement, so that a manual angle
        # can be told from a computed one in the views and renaming it names it there too.
        displayNode.SetTextScale(self.displaySize("AngleTextScale"))
        displayNode.GetTextProperty().ShadowOn()
        displayNode.SetOccludedVisibility(True)
        displayNode.SetOccludedOpacity(occludedOpacity)
        self._reparentNodeToSubjectHierarchyFolderNode(self.manualAngleFolder(), angleNode)
        return angleNode

    def manualVectorPositions(self, angleNode):
        """Start and end of each vector of a manual angle, or None while either is incomplete."""
        positions = []
        for vectorNode in self.manualVectorNodes(angleNode):
            if vectorNode is None or vectorNode.GetNumberOfDefinedControlPoints() < 2:
                return None
            positions += [list(vectorNode.GetNthControlPointPositionWorld(pointIndex)) for pointIndex in range(2)]
        return positions

    def updateManualAngle(self, angleNode):
        """Lay a manual angle on its two vectors as they are now.

        The angle is read as drawn, from the direction of each vector from its start to its end,
        so it is in the 0-180 degrees range and 180 degrees means the vectors point opposite ways.
        Its vertex is midway between the two starts and each ray runs parallel to its vector, as
        long as it, which puts the arc and the label between the two vectors.
        """
        positions = self.manualVectorPositions(angleNode)
        if positions is None:
            return
        start1, end1, start2, end2 = positions
        vertex = self.logic.manualAngleGeometry(positions)[0]
        with slicer.util.NodeModify(angleNode):
            angleNode.SetNthControlPointPositionWorld(0, [vertex[i] + end1[i] - start1[i] for i in range(3)])
            angleNode.SetNthControlPointPositionWorld(1, vertex)
            angleNode.SetNthControlPointPositionWorld(2, [vertex[i] + end2[i] - start2[i] for i in range(3)])
        self.refreshAngleValue(angleNode)

    def writeManualAngleRow(self, angleNode):
        """Write the table row of a manual angle from its vectors as they are now, adding the row
        the first time."""
        tableNode = self.junctionAnglesTableNode(angleNode.GetAttribute("OutputSetId"))
        positions = self.manualVectorPositions(angleNode)
        if tableNode is None or positions is None:
            return
        wasModifying = tableNode.StartModify()
        try:
            self.logic.writeManualAngleRow(tableNode, int(angleNode.GetAttribute("ManualAngleNumber")),
                                           angleNode.GetName(), positions)
        finally:
            tableNode.EndModify(wasModifying)

    def onManualVectorModified(self, vectorNode, pointIndex):
        """Follow a manual vector as it is placed or dragged.

        The point that moved is snapped to the input centerline where snapping is on, the angle
        follows the vector, and the table follows once the handle is let go. The threshold is not
        reapplied, as for a bifurcation vector.
        """
        if self._updatingAnnotation:
            return
        self._updatingAnnotation = True
        try:
            if pointIndex is not None and hasattr(self, "ui") and self.ui.snapToCenterline.checked:
                self.snapManualVectorPoint(vectorNode, pointIndex)
            angleNode = vectorNode.GetNodeReference(manualAngleReferenceRole)
            if angleNode is not None:
                self.updateManualAngle(angleNode)
                if vectorNode.GetID() not in self._interactingVectorMarkupIds:
                    self.writeManualAngleRow(angleNode)
        finally:
            self._updatingAnnotation = False

    @staticmethod
    def pointerInSliceView():
        """Whether the pointer is over a slice view, where a point is placed on the slice."""
        layoutManager = slicer.app.layoutManager()
        if layoutManager is None:
            return False
        for viewName in layoutManager.sliceViewNames():
            sliceWidget = layoutManager.sliceWidget(viewName)
            if sliceWidget is not None and sliceWidget.sliceView().underMouse():
                return True
        return False

    def snapManualVectorPoint(self, vectorNode, pointIndex):
        """Put a point of a manual vector, while it is placed or dragged, on the input centerline.

        A manual vector belongs to no branch, so the whole centerline is offered, with no limit
        on how far the point is carried. In a 3D view the part of the centerline nearest the line
        of sight through the point is taken, as for a bifurcation vector, which takes the vessel
        under the cursor rather than whichever lies nearest in depth; in a slice view, and where
        there is no view to look along, the nearest part in space. A point being previewed in
        place mode stays a preview.
        """
        if not 0 <= pointIndex < vectorNode.GetNumberOfControlPoints():
            return
        positionStatus = vectorNode.GetNthControlPointPositionStatus(pointIndex)
        if positionStatus not in (slicer.vtkMRMLMarkupsNode.PositionPreview, slicer.vtkMRMLMarkupsNode.PositionDefined):
            return
        segments = self.centerlineSegments(self.ui.inputSelector.currentNode())
        if segments is None:
            return
        position = list(vectorNode.GetNthControlPointPositionWorld(pointIndex))
        sightDirection = None if self.pointerInSliceView() else self.interactingSightDirection(position)
        closestPosition = self.closestCenterlinePosition(segments, position, sightDirection)
        if math.dist(closestPosition, position) > snapTolerance:
            vectorNode.SetNthControlPointPositionWorld(pointIndex, closestPosition, positionStatus)

    def centerlineSegments(self, centerlineNode):
        """The segments of a centerline model in world coordinates, each once, as two arrays of ends.

        The lines of a centerline from Extract Centerline run from its root and overlap where they
        share a trunk, so a segment drawn by several of them is kept once. The segments are read
        once for each revision of the model and of its transform.
        """
        polyData = centerlineNode.GetPolyData() if centerlineNode is not None else None
        if polyData is None or polyData.GetNumberOfPoints() < 2 or polyData.GetNumberOfLines() == 0:
            return None
        transformNode = centerlineNode.GetParentTransformNode()
        key = (centerlineNode.GetID(), self.logic._modificationTimes(polyData),
               transformNode.GetID() if transformNode else None, transformNode.GetMTime() if transformNode else None)
        if key == self._centerlineSegmentsKey:
            return self._centerlineSegments
        import numpy as np
        from vtk.util.numpy_support import vtk_to_numpy
        points = polyData.GetPoints()
        if transformNode is not None:
            transformToWorld = vtk.vtkGeneralTransform()
            transformNode.GetTransformToWorld(transformToWorld)
            worldPoints = vtk.vtkPoints()
            transformToWorld.TransformPoints(points, worldPoints)
            points = worldPoints
        coordinates = vtk_to_numpy(points.GetData()).astype(float)
        lines = polyData.GetLines()
        connectivity = vtk_to_numpy(lines.GetConnectivityArray()).astype(np.int64)
        offsets = vtk_to_numpy(lines.GetOffsetsArray()).astype(np.int64)
        segments = None
        if len(connectivity) >= 2:
            # A pair of points that runs from the end of one line to the start of the next is no segment.
            joined = np.ones(len(connectivity) - 1, dtype=bool)
            lineEnds = offsets[1:-1] - 1
            joined[lineEnds[(lineEnds >= 0) & (lineEnds < len(joined))]] = False
            starts = coordinates[connectivity[:-1][joined]]
            ends = coordinates[connectivity[1:][joined]]
            spans = ends - starts
            kept = np.einsum("ij,ij->i", spans, spans) > minimumVectorLength
            starts, ends = starts[kept], ends[kept]
            if len(starts):
                unused, firstIndices = np.unique(np.round(np.hstack([starts, ends]), 6), axis=0, return_index=True)
                firstIndices.sort()
                segments = (starts[firstIndices], ends[firstIndices])
        self._centerlineSegments = segments
        self._centerlineSegmentsKey = key
        return segments

    @staticmethod
    def closestCenterlinePosition(segments, position, sightDirection=None):
        """Position on a set of segments nearest a point, or nearest the line of sight through it.

        This is closestPositionOnPolyline and closestPositionAlongSight over every segment of a
        centerline at once: measured across the line of sight where one is given, with the
        nearer of two places aimed at equally well, and through space otherwise.
        """
        import numpy as np
        starts, ends = segments
        position = np.asarray(position, dtype=float)
        spans = ends - starts
        lengths2 = np.einsum("ij,ij->i", spans, spans)
        toStarts = starts - position
        if sightDirection is None:
            ratios = np.clip(-np.einsum("ij,ij->i", toStarts, spans) / lengths2, 0.0, 1.0)
            candidates = starts + spans * ratios[:, None]
            return candidates[np.argmin(np.linalg.norm(candidates - position, axis=1))].tolist()
        sight = np.asarray(sightDirection, dtype=float)
        alongSight = spans @ sight
        denominators = lengths2 - alongSight * alongSight
        with np.errstate(divide="ignore", invalid="ignore"):
            # A segment that runs along the line of sight is aimed at equally well all along, and
            # its near end is taken.
            ratios = np.where(denominators > minimumVectorLength,
                              (alongSight * (toStarts @ sight) - np.einsum("ij,ij->i", spans, toStarts)) / denominators,
                              0.0)
        ratios = np.clip(ratios, 0.0, 1.0)
        candidates = starts + spans * ratios[:, None]
        toCandidates = candidates - position
        depths = toCandidates @ sight
        offsets = np.linalg.norm(toCandidates - depths[:, None] * sight, axis=1)
        distances = np.linalg.norm(toCandidates, axis=1)
        aimedAt = np.flatnonzero(offsets <= offsets.min() + sightTieTolerance)
        return candidates[aimedAt[np.argmin(distances[aimedAt])]].tolist()

    def onManualAngleModified(self, angleNode, event=None):
        """Follow the name of a manual angle into the names of its vectors and its table row.

        Every change of the angle comes here, its points following a vector included, so only
        a name that differs from the one last seen is acted on, and only the names are written:
        a row is not rewritten while a vector is held. This also runs when an angle is first
        followed, for a rename made while it was not.
        """
        name = angleNode.GetName()
        if self._manualAngleNames.get(angleNode.GetID()) == name:
            return
        self._manualAngleNames[angleNode.GetID()] = name
        for vectorIndex, vectorNode in enumerate(self.manualVectorNodes(angleNode), start=1):
            if vectorNode is not None and vectorNode.GetName() != self.manualVectorName(name, vectorIndex):
                vectorNode.SetName(self.manualVectorName(name, vectorIndex))
        tableNode = self.junctionAnglesTableNode(angleNode.GetAttribute("OutputSetId"))
        if tableNode is None:
            return
        rowIndex = self.logic.manualAngleRowIndex(tableNode, int(angleNode.GetAttribute("ManualAngleNumber")))
        nameColumn = tableNode.GetTable().GetColumnByName("Name")
        if rowIndex is not None and nameColumn is not None and nameColumn.GetValue(rowIndex) != name:
            nameColumn.SetValue(rowIndex, name)
            tableNode.GetTable().Modified()

    def deleteManualAngle(self, angleNode):
        """Delete a manual angle, with its two vectors and its table row, once the event that
        asked for it is over.

        A right-click menu in a view is shown from inside the menu event of the markup that was
        clicked, and waits there for a choice: a node removed then is freed while that event is
        still running, which crashes Slicer. Slicer's own Delete posts the removal, which waits
        for the menu to return; a zero-interval timer started from Python does not, and fires in
        the menu's own event loop. So the angle is removed a moment later, by when that loop,
        told to stop as the menu closed, has returned. Its vectors and row go with it
        (removeManualAngleRemains).
        """
        angleNodeId = angleNode.GetID()
        name = angleNode.GetName()

        def removeAngle():
            removedNode = slicer.mrmlScene.GetNodeByID(angleNodeId)
            if removedNode is None or slicer.mrmlScene.IsClosing():
                return
            slicer.mrmlScene.RemoveNode(removedNode)
            self.refreshAngleListControls()
            slicer.util.showStatusMessage(_("{name} deleted.").format(name=name), 3000)

        qt.QTimer.singleShot(manualAngleDeleteDelayMs, removeAngle)

    def removeManualAngleOfVector(self, vectorNode):
        """Delete the manual angle of a vector deleted on its own, such as by Slicer's own Delete
        in the vector's menu or in the Data module: an angle is drawn from its two vectors, so it
        goes, and its other vector and row with it. A vector of an angle still being placed has
        no angle yet, and one removed with its angle finds the angle already gone."""
        number = vectorNode.GetAttribute("ManualAngleNumber")
        angleNodeIds = [node.GetID() for node in self.manualAngleNodes(vectorNode.GetAttribute("OutputSetId"))
                        if number and node.GetAttribute("ManualAngleNumber") == number]

        def removeAngles():
            for angleNodeId in angleNodeIds:
                angleNode = slicer.mrmlScene.GetNodeByID(angleNodeId)
                if angleNode is not None and not slicer.mrmlScene.IsClosing():
                    slicer.mrmlScene.RemoveNode(angleNode)

        if angleNodeIds:
            qt.QTimer.singleShot(0, removeAngles)

    def removeManualAngleRemains(self, angleNode):
        """Remove the table row and the vectors of a manual angle that has been deleted, by
        Delete angle or by Slicer's own Delete, in a view's menu or the Data module. The vectors
        are removed once the removal of the angle is over."""
        number = angleNode.GetAttribute("ManualAngleNumber")
        outputSetId = angleNode.GetAttribute("OutputSetId")
        tableNode = self.junctionAnglesTableNode(outputSetId)
        if tableNode is not None and number:
            self.logic.removeManualAngleRow(tableNode, int(number))
        vectorIds = [node.GetID() for node in slicer.util.getNodesByClass("vtkMRMLMarkupsLineNode")
                     if node.GetAttribute(manualVectorAttributeName) == "1"
                     and node.GetAttribute("ManualAngleNumber") == number and node.GetAttribute("OutputSetId") == outputSetId]

        def removeVectors():
            for vectorId in vectorIds:
                vectorNode = slicer.mrmlScene.GetNodeByID(vectorId)
                if vectorNode is not None:
                    slicer.mrmlScene.RemoveNode(vectorNode)

        if vectorIds:
            qt.QTimer.singleShot(0, removeVectors)

    def adoptManualAngles(self, previousOutputSetId, outputSetId):
        """Carry the manual angles of the previous output into a new computation.

        A manual angle is not computed, so computing again keeps it: its rows move to the new
        table, its colors to the new angle range, and the display options of the new output
        drive it. A table left with no rows, one made for manual angles before anything was
        computed, is removed.
        """
        angleNodes = self.manualAngleNodes(previousOutputSetId) if previousOutputSetId else []
        previousTableNode = self.junctionAnglesTableNode(previousOutputSetId)
        colorRange = self.manualColorRange(outputSetId)
        vectorIds = list(self._manualPlacement["vectorIds"]) if self._manualPlacement else []
        for angleNode in angleNodes:
            if previousTableNode is not None:
                self.logic.removeManualAngleRow(previousTableNode, int(angleNode.GetAttribute("ManualAngleNumber")))
            vectorIds += [vectorNode.GetID() for vectorNode in self.manualVectorNodes(angleNode) if vectorNode is not None]
            angleNode.SetAttribute("OutputSetId", outputSetId)
            angleNode.SetAttribute("ColorRangeMinimum", str(colorRange[0]))
            angleNode.SetAttribute("ColorRangeMaximum", str(colorRange[1]))
            self.refreshAngleValue(angleNode)
        for vectorId in vectorIds:
            vectorNode = slicer.mrmlScene.GetNodeByID(vectorId)
            if vectorNode is not None:
                vectorNode.SetAttribute("OutputSetId", outputSetId)
        for angleNode in angleNodes:
            self.writeManualAngleRow(angleNode)
        if angleNodes and previousTableNode is not None and previousTableNode.GetTable().GetNumberOfRows() == 0:
            slicer.mrmlScene.RemoveNode(previousTableNode)

    def _createSubjectHierarchyFolderNode(self, label, parentFolderId=None):
        shNode = slicer.vtkMRMLSubjectHierarchyNode.GetSubjectHierarchyNode(slicer.mrmlScene)
        folderId = shNode.CreateFolderItem(shNode.GetSceneItemID() if parentFolderId is None else parentFolderId, label)
        shNode.SetItemExpanded(folderId, False)
        return folderId

    def _reparentNodeToSubjectHierarchyFolderNode(self, shFolderId, anyObject) -> None:
        if shFolderId < 0:
            return
        shNode = slicer.vtkMRMLSubjectHierarchyNode.GetSubjectHierarchyNode(slicer.mrmlScene)
        shObjectId = shNode.GetItemByDataNode(anyObject)
        shNode.SetItemParent(shObjectId, shFolderId)

    def _createBifurcationVectorMarkup(self, bifurcation, branch, parentFolderId, branchOrder,
                                       outputSetId, branchPolyline=None):
        """One editable line markup for the bifurcation vector of a branch.

        Both ends come from the centerline, so this is the handle to drag when a measured
        direction has to be corrected; the angles of the branch follow it.
        """
        if branch["vectorLength"] <= minimumVectorLength:
            return None
        basePosition = branch["basePosition"]
        endPosition = [basePosition[i] + branch["vector"][i] for i in range(3)]
        vectorNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsLineNode", _("Vector {bifurcation}: branch {branch}").format(
            bifurcation=bifurcation["bifurcationGroupId"], branch=branch["groupId"]))
        vectorNode.CreateDefaultDisplayNodes()
        for position in (basePosition, endPosition):
            pointIndex = vectorNode.AddControlPoint(vtk.vtkVector3d(position))
            vectorNode.SetNthControlPointSelected(pointIndex, False)
            vectorNode.SetNthControlPointLabel(pointIndex, "")
        vectorNode.SetLocked(False)
        # The two ends are the measurement, so they can be dragged but not deleted.
        vectorNode.SetFixedNumberOfControlPoints(True)
        vectorNode.SetAttribute("CenterlineJunctionAngles", "1")
        vectorNode.SetAttribute("CenterlineJunctionAngleVectors", "1")
        vectorNode.SetAttribute("BranchOrder", str(branchOrder))
        vectorNode.SetAttribute("OutputSetId", outputSetId)
        vectorNode.SetAttribute("BifurcationGroupId", str(bifurcation["bifurcationGroupId"]))
        vectorNode.SetAttribute("BranchGroupId", str(branch["groupId"]))
        vectorNode.SetAttribute("BranchRole", branch["role"])
        # VMTK stores a parent vector along the flow, so its base is the end away from the
        # bifurcation; a child vector starts at the bifurcation and its tip is that end.
        vectorNode.SetAttribute("OutwardPointIndex", "0" if branch["role"] == "Parent" else "1")
        vectorNode.SetAttribute("GeneratedControlPointPositions", " ".join(
            str(coordinate) for position in (basePosition, endPosition) for coordinate in position))
        vectorNode.SetAttribute("GeneratedVectorLength", str(branch["vectorLength"]))
        # The curve of the branch travels with the annotation, so a handle can be held on
        # its own branch after the scene has been saved and reopened.
        if branchPolyline:
            stride = max(1, (len(branchPolyline) + maximumStoredBranchPoints - 1) // maximumStoredBranchPoints)
            storedPolyline = branchPolyline[::stride]
            if storedPolyline[-1] != branchPolyline[-1]:
                storedPolyline.append(branchPolyline[-1])
            vectorNode.SetAttribute("BranchCenterlinePositions", " ".join(
                str(coordinate) for position in storedPolyline for coordinate in position))
        displayNode = vectorNode.GetDisplayNode()
        displayNode.SetColor(bifurcationVectorColor)
        displayNode.SetSelectedColor(bifurcationVectorColor)
        displayNode.SetOpacity(bifurcationVectorOpacity)
        displayNode.SetGlyphScale(bifurcationVectorGlyphScale)
        displayNode.SetLineThickness(bifurcationVectorLineThickness)
        displayNode.SetPointLabelsVisibility(False)
        displayNode.SetPropertiesLabelVisibility(False)
        displayNode.SetOccludedVisibility(True)
        displayNode.SetOccludedOpacity(occludedOpacity)
        self._reparentNodeToSubjectHierarchyFolderNode(parentFolderId, vectorNode)
        return vectorNode

    @staticmethod
    def _rayEndPosition(junctionAngle, positionKey, rayScale=None):
        """End of an annotation ray: the measured direction, drawn 'rayScale' times longer."""
        junctionPosition = junctionAngle["junctionPosition"]
        position = junctionAngle[positionKey]
        scale = junctionAngleRayScale if rayScale is None else rayScale
        return [junctionPosition[i] + (position[i] - junctionPosition[i]) * scale for i in range(3)]

    @staticmethod
    def _junctionMarkupRayScales(junctionAngles):
        """Stagger native angle arcs by increasing both ray lengths for successive pairs."""
        anglesByJunction = {}
        for angle in junctionAngles:
            anglesByJunction.setdefault(angle["bifurcationGroupId"], []).append(angle)
        scales = {}
        for junctionId, angles in anglesByJunction.items():
            angles.sort(key=lambda angle: (angle["branch1GroupId"], angle["branch2GroupId"]))
            for index, angle in enumerate(angles):
                scales[(junctionId, angle["branch1GroupId"], angle["branch2GroupId"])] = (
                    junctionAngleRayScale + junctionAngleRayScaleStep * index)
        return scales

    def junctionAngleNodeName(self, junctionAngle):
        """Name of the angle markup of a pair of branches.

        Where Slicer can leave the name out of the label, the label shows the measurement
        alone and the name says which pair of branches it measures, as a vector's name
        says which branch. Older Slicer draws the label as the name, a colon and the
        measurement, so there every angle is named 'Angle', which keeps the label short:
        'Angle: 47.7°'.
        """
        if not self.labelFormatAvailable:
            return _("Angle")
        return _("Angle {bifurcation}: branches {branch1} and {branch2}").format(
            bifurcation=junctionAngle["bifurcationGroupId"],
            branch1=junctionAngle["branch1GroupId"], branch2=junctionAngle["branch2GroupId"])

    @staticmethod
    def _bifurcationBranchesByGroupId(bifurcations):
        branchesByGroupId = {}
        for bifurcation in bifurcations:
            for branch in bifurcation["branches"].values():
                branchesByGroupId[(bifurcation["bifurcationGroupId"], branch["groupId"])] = branch
        return branchesByGroupId

    def _createJunctionAngleGroupComponents(self, junctionAngles, bifurcations, parentFolderId, outputSetId=""):
        labels = {"child-child": _("Child-child angles"), "parent-child": _("Parent-child angles"), "parent-parent": _("Parent-parent angles")}
        folders = {}
        angleValues = [angle["angleDegrees"] for angle in junctionAngles]
        if not angleValues:
            return
        if not all(math.isfinite(value) for value in angleValues):
            raise ValueError(_("Cannot display a non-finite junction angle."))
        scalarRange = (min(angleValues), max(angleValues))
        if scalarRange[0] == scalarRange[1]:
            # Keep the lookup table well-defined when every measurement is equal.
            scalarRange = (max(0.0, scalarRange[0] - 0.5), min(180.0, scalarRange[1] + 0.5))
        branchesByGroupId = self._bifurcationBranchesByGroupId(bifurcations)
        bifurcationsByGroupId = {bifurcation["bifurcationGroupId"]: bifurcation for bifurcation in bifurcations}
        branchPolylines = self.logic.branchPolylines()
        lookupTable = self.angleLookupTable(*scalarRange)
        rayScales = self._junctionMarkupRayScales(junctionAngles)
        vectorBranchOrders = {}
        for junctionAngle in junctionAngles:
            pairType = self.logic.junctionAnglePairType(junctionAngle["branch1Role"], junctionAngle["branch2Role"])
            if pairType not in folders:
                folders[pairType] = self._createSubjectHierarchyFolderNode(labels[pairType], parentFolderId)
            branchOrder = junctionAngle["branchOrder"]
            groupKey = (pairType, branchOrder)
            if groupKey not in folders:
                folders[groupKey] = self._createSubjectHierarchyFolderNode(
                    _("Unassigned branch order") if branchOrder < 0
                    else _("Branch order {order}").format(order=branchOrder), folders[pairType])
            angleKey = (junctionAngle["bifurcationGroupId"], junctionAngle["branch1GroupId"],
                        junctionAngle["branch2GroupId"])
            rayScale = rayScales[angleKey]
            ray1EndPosition = self._rayEndPosition(junctionAngle, "branch1Position", rayScale=rayScale)
            ray2EndPosition = self._rayEndPosition(junctionAngle, "branch2Position", rayScale=rayScale)
            # The node is created unnamed and named once it is in the scene, which keeps
            # Slicer from numbering the name when a tree is computed again. The node
            # description is not used for the branch identity of a pair: Slicer rewrites
            # it from the measurements. The identity is in the attributes below.
            angleNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsAngleNode", " ")
            angleNode.SetName(self.junctionAngleNodeName(junctionAngle))
            angleNode.CreateDefaultDisplayNodes()
            pointPositions = (ray1EndPosition, junctionAngle["junctionPosition"], ray2EndPosition)
            for position in pointPositions:
                pointIndex = angleNode.AddControlPoint(vtk.vtkVector3d(position))
                angleNode.SetNthControlPointSelected(pointIndex, False)
            for pointIndex in range(3):
                angleNode.SetNthControlPointLabel(pointIndex, "")
            # The vectors carry the editing, so an angle is a read-only result: every point is
            # locked, and the angle is locked as a whole while the vectors are shown, which
            # keeps it from covering their handles (see applyAngleLocks, which also applies
            # the state of the Vectors check box once the annotations are made).
            self.lockAngleMarkup(angleNode, True)
            angleNode.SetAttribute("CenterlineJunctionAngles", "1")
            angleNode.SetAttribute("CenterlineJunctionAngleMarkup", "1")
            angleNode.SetAttribute("PairType", pairType)
            angleNode.SetAttribute("BranchOrder", str(branchOrder))
            angleNode.SetAttribute("OutputSetId", outputSetId)
            angleNode.SetAttribute("ThresholdVisible", "1")
            angleNode.SetAttribute("AngleDegrees", str(junctionAngle["angleDegrees"]))
            angleNode.SetAttribute("ColorRangeMinimum", str(scalarRange[0]))
            angleNode.SetAttribute("ColorRangeMaximum", str(scalarRange[1]))
            angleNode.SetAttribute("BifurcationGroupId", str(junctionAngle["bifurcationGroupId"]))
            angleNode.SetAttribute("Branch1GroupId", str(junctionAngle["branch1GroupId"]))
            angleNode.SetAttribute("Branch2GroupId", str(junctionAngle["branch2GroupId"]))
            angleNode.SetAttribute("GeneratedControlPointPositions", " ".join(
                str(coordinate) for position in pointPositions for coordinate in position))
            angleNode.SetAttribute("GeneratedAngleDegrees", str(junctionAngle["angleDegrees"]))
            angleNode.SetAttribute("GeneratedInPlaneAngleDegrees", str(junctionAngle["inPlaneAngleDegrees"]))
            angleNode.SetAttribute("GeneratedBranch1OutOfPlaneAngleDegrees",
                                   str(junctionAngle["branch1OutOfPlaneAngleDegrees"]))
            angleNode.SetAttribute("GeneratedBranch2OutOfPlaneAngleDegrees",
                                   str(junctionAngle["branch2OutOfPlaneAngleDegrees"]))
            # The reference system of the bifurcation travels with the angle, so that the plane
            # angles of a corrected pair can be measured again after the scene is reopened.
            bifurcation = bifurcationsByGroupId.get(junctionAngle["bifurcationGroupId"])
            if bifurcation is not None:
                angleNode.SetAttribute("BifurcationNormal", " ".join(str(value) for value in bifurcation["normal"]))
                angleNode.SetAttribute("BifurcationUpNormal", " ".join(str(value) for value in bifurcation["upNormal"]))
            angleNode.SetAttribute("RayScale", str(rayScale))
            measurement = angleNode.GetMeasurement("angle")
            if measurement:
                measurement.SetPrintFormat("%3.1f°")
            displayNode = angleNode.GetDisplayNode()
            color = [0.0, 0.0, 0.0]
            lookupTable.GetColor(junctionAngle["angleDegrees"], color)
            displayNode.SetColor(color)
            displayNode.SetSelectedColor(color)
            displayNode.SetGlyphScale(0.7)
            displayNode.SetLineThickness(junctionAngleLineThickness)
            displayNode.SetPointLabelsVisibility(False)
            displayNode.SetPropertiesLabelVisibility(True)
            if self.labelFormatAvailable:
                # The label is the measurement alone; the name is for the Data module.
                displayNode.SetPropertiesLabelFormat("%M")
            displayNode.SetTextScale(junctionAngleTextScale)
            displayNode.GetTextProperty().ShadowOn()
            displayNode.SetOccludedVisibility(True)
            displayNode.SetOccludedOpacity(occludedOpacity)
            self._reparentNodeToSubjectHierarchyFolderNode(folders[groupKey], angleNode)
            bifurcationGroupId = junctionAngle["bifurcationGroupId"]
            # A branch is shared by the pairs of its bifurcation, so its vector is created
            # once, in a folder of its own, instead of once per pair type.
            vectorBranchOrders[(bifurcationGroupId, junctionAngle["branch1GroupId"])] = branchOrder
            vectorBranchOrders[(bifurcationGroupId, junctionAngle["branch2GroupId"])] = branchOrder

        for branchKey in sorted(vectorBranchOrders):
            branch = branchesByGroupId.get(branchKey)
            bifurcation = bifurcationsByGroupId.get(branchKey[0])
            if branch is None or bifurcation is None:
                continue
            branchOrder = vectorBranchOrders[branchKey]
            if "vectors" not in folders:
                folders["vectors"] = self._createSubjectHierarchyFolderNode(
                    _("Bifurcation vectors"), parentFolderId)
            orderKey = ("vectors", branchOrder)
            if orderKey not in folders:
                folders[orderKey] = self._createSubjectHierarchyFolderNode(
                    _("Unassigned branch order") if branchOrder < 0
                    else _("Branch order {order}").format(order=branchOrder), folders["vectors"])
            self._createBifurcationVectorMarkup(bifurcation, branch, folders[orderKey], branchOrder,
                                                outputSetId, branchPolylines.get(branch["groupId"]))


def registerSubjectHierarchyPlugin():
    """Offer to add an angle to the angle list or take it out, to hide it or show it again, and
    to delete a manual angle, from their right-click menus."""
    pluginHandler = slicer.qSlicerSubjectHierarchyPluginHandler.instance()
    if any(plugin.name == subjectHierarchyPluginName for plugin in pluginHandler.allPlugins()):
        return
    scriptedPlugin = slicer.qSlicerSubjectHierarchyScriptedPlugin(None)
    scriptedPlugin.setPythonSource(CenterlineJunctionAnglesSubjectHierarchyPlugin.filePath)
    # A plugin with view context menu actions is registered here, once Slicer has started,
    # rather than from its own constructor (see the subject hierarchy script repository).
    pluginHandler.registerPlugin(scriptedPlugin)


class CenterlineJunctionAnglesSubjectHierarchyPlugin:
    """Add a junction angle to the angle list or take it out, and hide it or show it again,
    from its right-click menus: on the angle in a 3D view (its label, in Slicer 5.13, while
    the vectors are hidden) and on its item in the Data module. A hidden angle is not drawn,
    so it is shown again from the Data module. A manual angle can also be deleted from the
    menus of its two vectors, which are what can be clicked of it while the vectors are shown;
    its own menus have Slicer's Delete for that."""

    # Lets qSlicerSubjectHierarchyScriptedPlugin find this class in the module file.
    filePath = __file__

    def __init__(self, scriptedPlugin):
        self.scriptedPlugin = scriptedPlugin
        scriptedPlugin.name = subjectHierarchyPluginName
        # The panel that keeps the list; the module's own unless a test sets another.
        self.widget = None
        self._angleNodeIds = {}
        self._actions = {}
        # Each action, by object name: its text and what it does to an angle in the panel.
        self._actionDefinitions = (
            ("AddToAngleListAction", _("Add to angle list"), lambda widget, node: widget.setAngleListed(node, True)),
            ("RemoveFromAngleListAction", _("Remove from angle list"),
             lambda widget, node: widget.setAngleListed(node, False)),
            ("HideAngleAction", _("Hide angle"), lambda widget, node: widget.setAngleHidden(node, True)),
            ("ShowAngleAction", _("Show angle"), lambda widget, node: widget.setAngleHidden(node, False)),
            ("DeleteManualAngleAction", _("Delete angle"), lambda widget, node: widget.deleteManualAngle(node)),
        )
        for menu in ("item", "view"):
            for name, text, apply in self._actionDefinitions:
                action = qt.QAction(text, scriptedPlugin)
                action.objectName = name
                slicer.qSlicerSubjectHierarchyAbstractPlugin.setActionPosition(
                    action, slicer.qSlicerSubjectHierarchyAbstractPlugin.SectionNode + 5)
                action.connect("triggered()", lambda menu=menu, apply=apply: self.applyToAngle(menu, apply))
                self._actions[(menu, name)] = action

    def menuActions(self, menu):
        return [self._actions[(menu, name)] for name, text, apply in self._actionDefinitions]

    def itemContextMenuActions(self):
        return self.menuActions("item")

    def viewContextMenuActions(self):
        return self.menuActions("view")

    def showContextMenuActionsForItem(self, itemID):
        self.showActions("item", itemID)

    def showViewContextMenuActionsForItem(self, itemID, eventData=None):
        self.showActions("view", itemID)

    def showActions(self, menu, itemID):
        shNode = slicer.vtkMRMLSubjectHierarchyNode.GetSubjectHierarchyNode(slicer.mrmlScene)
        node = shNode.GetItemDataNode(itemID) if shNode and itemID else None
        isAngle = node is not None and node.GetAttribute("CenterlineJunctionAngleMarkup") == "1"
        listed = isAngle and node.GetAttribute(angleListAttributeName) == "1"
        # An angle of an older output is not followed when its eye icon opens it, so an angle
        # that is drawn is offered Hide angle whatever its attribute says.
        display = node.GetDisplayNode() if isAngle else None
        hidden = (isAngle and node.GetAttribute(hiddenAngleAttributeName) == "1"
                  and not (display and display.GetVisibility()))
        # A computed angle is a result of the centerline, which computing again gives back, so it
        # is hidden rather than deleted. A manual angle is deleted from its own menus by Slicer's
        # Delete, which takes its vectors and row with it; Delete angle is offered on its vectors,
        # whose menu is the one there is while the vectors are shown and the angle is locked.
        manualAngle = None
        if node is not None and node.GetAttribute(manualVectorAttributeName) == "1":
            manualAngle = node.GetNodeReference(manualAngleReferenceRole)
        self._angleNodeIds[menu] = node.GetID() if isAngle else (manualAngle.GetID() if manualAngle else None)
        for name, visible in (("AddToAngleListAction", isAngle and not listed), ("RemoveFromAngleListAction", listed),
                              ("HideAngleAction", isAngle and not hidden), ("ShowAngleAction", hidden),
                              ("DeleteManualAngleAction", manualAngle is not None)):
            self._actions[(menu, name)].visible = visible

    def applyToAngle(self, menu, apply):
        angleNodeId = self._angleNodeIds.get(menu)
        angleNode = slicer.mrmlScene.GetNodeByID(angleNodeId) if angleNodeId else None
        if angleNode is None:
            return
        widget = self.widget or slicer.modules.centerlinejunctionangles.widgetRepresentation().self()
        apply(widget, angleNode)


class CenterlineJunctionAnglesLogic(ScriptedLoadableModuleLogic):
    def __init__(self) -> None:
        """
        Called when the logic class is instantiated. Can be used for initializing member variables.
        """
        ScriptedLoadableModuleLogic.__init__(self)
        self.clearCache()

    def clearCache(self):
        """Release cached input and measurements, including when the scene closes."""
        self._inputCenterline = None
        self._inputModificationTimes = None
        self._splitCenterlines = None
        self._bifurcationVectors = None
        self._branchOrders = None
        self._branchPolylines = None

    @staticmethod
    def _modificationTimes(polyData):
        # Explicitly include connectivity: modifying a vtkCellArray does not necessarily
        # advance the polydata's own MTime. Point/cell data include their arrays' MTimes.
        objects = [polyData, polyData.GetPoints(), polyData.GetVerts(), polyData.GetLines(),
                   polyData.GetPolys(), polyData.GetStrips(), polyData.GetPointData(),
                   polyData.GetCellData(), polyData.GetFieldData()]
        return tuple(obj.GetMTime() if obj is not None else None for obj in objects)

    def splitCenterlines(self, inputCenterline: vtk.vtkPolyData):

        """Extract branches once per input revision, preserving VMTK's full-resolution result.

        Callers editing VTK arrays in place must mark those arrays Modified(), as required
        by the VTK pipeline. A different input or modified geometry/data invalidates both
        branch extraction and bifurcation-vector caches.
        """
        if not inputCenterline:
            self.clearCache()
            raise ValueError(_("Input centerline is invalid"))
        if inputCenterline.GetNumberOfPoints() == 0 or inputCenterline.GetNumberOfCells() == 0:
            self.clearCache()
            raise ValueError(_("Input centerline is empty."))
        radiusArray = inputCenterline.GetPointData().GetArray(radiusArrayName)
        if radiusArray is None or radiusArray.GetNumberOfTuples() != inputCenterline.GetNumberOfPoints():
            self.clearCache()
            raise ValueError(_("Input centerline is missing the required '{name}' point data array.").format(name=radiusArrayName))
        for pointIndex in range(inputCenterline.GetNumberOfPoints()):
            position = inputCenterline.GetPoint(pointIndex)
            radius = radiusArray.GetTuple1(pointIndex)
            if (not all(math.isfinite(value) for value in position)
                    or not math.isfinite(radius) or radius <= 0.0):
                self.clearCache()
                raise ValueError(_("Input centerline contains invalid geometry or radius values."))

        modificationTimes = self._modificationTimes(inputCenterline)
        if (self._inputCenterline is inputCenterline
                and self._inputModificationTimes == modificationTimes
                and self._splitCenterlines is not None):
            logging.info("Reusing cached centerline branch extraction")
            return self._splitCenterlines

        self.clearCache()
        startTime = time.perf_counter()
        logging.info("Centerline branch extraction started: %d points, %d cells",
                     inputCenterline.GetNumberOfPoints(), inputCenterline.GetNumberOfCells())
        import vtkvmtkComputationalGeometryPython as vtkvmtkComputationalGeometry

        branchExtractor = vtkvmtkComputationalGeometry.vtkvmtkCenterlineBranchExtractor()
        branchExtractor.SetInputData(inputCenterline)
        branchExtractor.SetBlankingArrayName(blankingArrayName)
        branchExtractor.SetRadiusArrayName(radiusArrayName)
        branchExtractor.SetGroupIdsArrayName(groupIdsArrayName)
        branchExtractor.SetCenterlineIdsArrayName(centerlineIdsArrayName)
        branchExtractor.SetTractIdsArrayName(tractIdsArrayName)
        branchExtractor.Update()
        self._splitCenterlines = branchExtractor.GetOutput()
        self._inputCenterline = inputCenterline
        self._inputModificationTimes = self._modificationTimes(inputCenterline)
        logging.info("Centerline branch extraction completed in %.3f seconds", time.perf_counter() - startTime)
        return self._splitCenterlines

    def computeBifurcationVectors(self):
        """Compute the bifurcation reference systems and the bifurcation vectors of the centerline.
        This is the computation of the 'vmtkbifurcationreferencesystems' and 'vmtkbifurcationvectors'
        scripts of VMTK. For every branch that is adjacent to a bifurcation, the end of the branch group
        that is next to the bifurcation region is taken, and the branch is walked away from the
        bifurcation up to the center of the first maximum inscribed sphere that touches that end point.
        The bifurcation vector connects those two points, following the flow direction, therefore its
        length is of the order of the local vessel radius. Both ends are averages over the centerline
        tracts of the group, weighted by the square of the local radius.
        The result is cached until 'splitCenterlines()' is called again.
        :return: list of dicts, one for each bifurcation:
          {
            'bifurcationGroupId': the blanked group that represents the bifurcation,
            'position': origin of the bifurcation reference system, a radius weighted barycenter,
            'normal': normal of the bifurcation plane,
            'upNormal': direction from the parent branch towards the daughter branches,
            'branches': {groupId: {'groupId', 'role' ('Parent' or 'Child'), 'basePosition', 'vector',
                                   'outwardDirection', 'vectorLength', 'inPlaneAngleDegrees',
                                   'outOfPlaneAngleDegrees'}}
          }
          'outwardDirection' and the angles are given away from the bifurcation, which is the opposite of
          the stored vector for the parent branch. Angles are in degrees.
        """

        if self._bifurcationVectors is not None:
            return self._bifurcationVectors
        if not self._splitCenterlines:
            raise ValueError(_("Call 'splitCenterlines()' with an input centerline polydata first."))

        import time
        startTime = time.time()
        logging.info(_("Processing bifurcation vectors started: {points} points, {cells} cells").format(
                     points=self._splitCenterlines.GetNumberOfPoints(), cells=self._splitCenterlines.GetNumberOfCells()))

        import vtkvmtkComputationalGeometryPython as vtkvmtkComputationalGeometry

        referenceSystemsFilter = vtkvmtkComputationalGeometry.vtkvmtkCenterlineBifurcationReferenceSystems()
        referenceSystemsFilter.SetInputData(self._splitCenterlines)
        referenceSystemsFilter.SetRadiusArrayName(radiusArrayName)
        referenceSystemsFilter.SetGroupIdsArrayName(groupIdsArrayName)
        referenceSystemsFilter.SetBlankingArrayName(blankingArrayName)
        referenceSystemsFilter.SetNormalArrayName(normalArrayName)
        referenceSystemsFilter.SetUpNormalArrayName(upNormalArrayName)
        referenceSystemsFilter.Update()
        referenceSystems = referenceSystemsFilter.GetOutput()

        if referenceSystems is None:
            raise ValueError(_("VMTK did not produce bifurcation reference systems."))
        if referenceSystems.GetNumberOfPoints() == 0:
            # A valid centerline may have no bifurcations.
            self._bifurcationVectors = []
            return self._bifurcationVectors

        bifurcationVectorsFilter = vtkvmtkComputationalGeometry.vtkvmtkCenterlineBifurcationVectors()
        bifurcationVectorsFilter.SetInputData(self._splitCenterlines)
        bifurcationVectorsFilter.SetReferenceSystems(referenceSystems)
        bifurcationVectorsFilter.SetRadiusArrayName(radiusArrayName)
        bifurcationVectorsFilter.SetGroupIdsArrayName(groupIdsArrayName)
        bifurcationVectorsFilter.SetCenterlineIdsArrayName(centerlineIdsArrayName)
        bifurcationVectorsFilter.SetTractIdsArrayName(tractIdsArrayName)
        bifurcationVectorsFilter.SetBlankingArrayName(blankingArrayName)
        bifurcationVectorsFilter.SetReferenceSystemGroupIdsArrayName(groupIdsArrayName)
        bifurcationVectorsFilter.SetReferenceSystemNormalArrayName(normalArrayName)
        bifurcationVectorsFilter.SetReferenceSystemUpNormalArrayName(upNormalArrayName)
        bifurcationVectorsFilter.SetBifurcationVectorsArrayName(bifurcationVectorsArrayName)
        bifurcationVectorsFilter.SetInPlaneBifurcationVectorsArrayName(inPlaneBifurcationVectorsArrayName)
        bifurcationVectorsFilter.SetOutOfPlaneBifurcationVectorsArrayName(outOfPlaneBifurcationVectorsArrayName)
        bifurcationVectorsFilter.SetInPlaneBifurcationVectorAnglesArrayName(inPlaneBifurcationVectorAnglesArrayName)
        bifurcationVectorsFilter.SetOutOfPlaneBifurcationVectorAnglesArrayName(outOfPlaneBifurcationVectorAnglesArrayName)
        bifurcationVectorsFilter.SetBifurcationVectorsOrientationArrayName(bifurcationVectorsOrientationArrayName)
        bifurcationVectorsFilter.SetBifurcationGroupIdsArrayName(bifurcationGroupIdsArrayName)
        # The length of a vector tells over what distance the direction of a branch was determined.
        bifurcationVectorsFilter.SetNormalizeBifurcationVectors(0)
        bifurcationVectorsFilter.Update()
        bifurcationVectors = bifurcationVectorsFilter.GetOutput()
        if bifurcationVectors is None or bifurcationVectors.GetNumberOfPoints() == 0:
            raise ValueError(_("VMTK found bifurcations but did not produce their branch vectors."))

        bifurcations = self._readBifurcationVectors(referenceSystems, bifurcationVectors)
        self._branchOrders = self.computeBranchOrders(self._splitCenterlines)
        self._branchPolylines = self.computeBranchPolylines(self._splitCenterlines)
        self.assignBranchOrders(bifurcations, self._branchOrders)
        self._bifurcationVectors = bifurcations
        logging.info("Processing bifurcation vectors completed in %.2f seconds", time.time() - startTime)
        return self._bifurcationVectors

    def _readBifurcationVectors(self, referenceSystems, bifurcationVectors):
        """Validate VMTK outputs before publishing or caching measurement results."""
        def requiredArray(polyData, name, components):
            array = polyData.GetPointData().GetArray(name)
            if (array is None or array.GetNumberOfComponents() != components
                    or array.GetNumberOfTuples() != polyData.GetNumberOfPoints()):
                raise ValueError(_("Missing or invalid VMTK array '{name}'.").format(name=name))
            return array

        # One point of the reference systems for every bifurcation.
        bifurcationsByGroupId = {}
        referenceSystemGroupIdsArray = requiredArray(referenceSystems, groupIdsArrayName, 1)
        normalsArray = requiredArray(referenceSystems, normalArrayName, 3)
        upNormalsArray = requiredArray(referenceSystems, upNormalArrayName, 3)
        for pointId in range(referenceSystems.GetNumberOfPoints()):
            bifurcationGroupId = int(referenceSystemGroupIdsArray.GetTuple1(pointId))
            position = list(referenceSystems.GetPoint(pointId))
            normal = list(normalsArray.GetTuple3(pointId))
            upNormal = list(upNormalsArray.GetTuple3(pointId))
            if (not all(math.isfinite(value) for value in position + normal + upNormal)
                    or vtk.vtkMath.Norm(normal) <= minimumVectorLength
                    or vtk.vtkMath.Norm(upNormal) <= minimumVectorLength):
                raise ValueError(_("Invalid reference system at bifurcation {groupId}.").format(groupId=bifurcationGroupId))
            bifurcationsByGroupId[bifurcationGroupId] = {
                "bifurcationGroupId": bifurcationGroupId,
                "position": position,
                "normal": normal,
                "upNormal": upNormal,
                "branches": {},
                }

        # One point of the bifurcation vectors for every branch of every bifurcation.
        groupIdsArray = requiredArray(bifurcationVectors, groupIdsArrayName, 1)
        bifurcationGroupIdsArray = requiredArray(bifurcationVectors, bifurcationGroupIdsArrayName, 1)
        orientationsArray = requiredArray(bifurcationVectors, bifurcationVectorsOrientationArrayName, 1)
        vectorsArray = requiredArray(bifurcationVectors, bifurcationVectorsArrayName, 3)
        inPlaneAnglesArray = requiredArray(bifurcationVectors, inPlaneBifurcationVectorAnglesArrayName, 1)
        outOfPlaneAnglesArray = requiredArray(bifurcationVectors, outOfPlaneBifurcationVectorAnglesArrayName, 1)

        for pointId in range(bifurcationVectors.GetNumberOfPoints()):
            bifurcation = bifurcationsByGroupId.get(int(bifurcationGroupIdsArray.GetTuple1(pointId)))
            if bifurcation is None:
                raise ValueError(_("A bifurcation vector has no matching reference system."))
            # An upstream branch is the parent branch of the bifurcation.
            isUpstream = int(orientationsArray.GetTuple1(pointId)) == upstreamOrientation
            vector = list(vectorsArray.GetTuple3(pointId))
            vectorLength = vtk.vtkMath.Norm(vector)
            groupId = int(groupIdsArray.GetTuple1(pointId))
            if not all(math.isfinite(value) for value in vector) or not math.isfinite(vectorLength) or vectorLength <= minimumVectorLength:
                logging.warning(_("Skipping branch {branchId} at bifurcation {bifurcationId}: VMTK did not produce a valid direction.").format(
                    branchId=groupId, bifurcationId=bifurcation["bifurcationGroupId"]))
                continue
            outwardDirection = [(-component if isUpstream else component) / vectorLength for component in vector]
            inPlaneAngleDegrees = math.degrees(inPlaneAnglesArray.GetTuple1(pointId))
            outOfPlaneAngleDegrees = math.degrees(outOfPlaneAnglesArray.GetTuple1(pointId))
            basePosition = list(bifurcationVectors.GetPoint(pointId))
            if not all(math.isfinite(value) for value in basePosition + [inPlaneAngleDegrees, outOfPlaneAngleDegrees]):
                logging.warning(_("Skipping branch {branchId} at bifurcation {bifurcationId}: VMTK did not produce a valid position or projected angle.").format(
                    branchId=groupId, bifurcationId=bifurcation["bifurcationGroupId"]))
                continue
            if isUpstream:
                inPlaneAngleDegrees = self.wrapAngleDegrees(inPlaneAngleDegrees + 180.0)
                outOfPlaneAngleDegrees = -outOfPlaneAngleDegrees
            bifurcation["branches"][groupId] = {
                "groupId": groupId,
                "role": "Parent" if isUpstream else "Child",
                "basePosition": basePosition,
                "vector": vector,
                "outwardDirection": outwardDirection,
                "vectorLength": vectorLength,
                "inPlaneAngleDegrees": inPlaneAngleDegrees,
                "outOfPlaneAngleDegrees": outOfPlaneAngleDegrees,
                "branchOrder": None,
                }

        for bifurcation in bifurcationsByGroupId.values():
            if len(bifurcation["branches"]) < 3:
                logging.warning(_("Skipping bifurcation {groupId}: it has fewer than three valid branch vectors.").format(
                    groupId=bifurcation["bifurcationGroupId"]))
        return [bifurcationsByGroupId[groupId] for groupId in sorted(bifurcationsByGroupId)
                if len(bifurcationsByGroupId[groupId]["branches"]) >= 3]

    def branchPolylines(self):
        """Centerline of every branch group of the last computation, by GroupId."""
        return self._branchPolylines or {}

    @staticmethod
    def computeBranchPolylines(splitCenterlines):
        """The centerline of every branch group, as the curve that its vector runs along.

        Each centerline that passes through a group traces the same branch there, so one
        tract describes it; the longest one covers the whole branch.
        """
        if splitCenterlines is None:
            return {}
        groupIds = splitCenterlines.GetCellData().GetArray(groupIdsArrayName)
        blanking = splitCenterlines.GetCellData().GetArray(blankingArrayName)
        if groupIds is None or blanking is None:
            return {}
        polylines = {}
        for cellId in range(splitCenterlines.GetNumberOfCells()):
            if int(blanking.GetTuple1(cellId)):
                continue
            cell = splitCenterlines.GetCell(cellId)
            numberOfPoints = cell.GetNumberOfPoints()
            groupId = int(groupIds.GetTuple1(cellId))
            if numberOfPoints < 2 or len(polylines.get(groupId, ())) >= numberOfPoints:
                continue
            polylines[groupId] = [list(cell.GetPoints().GetPoint(index)) for index in range(numberOfPoints)]
        return polylines

    @staticmethod
    def computeBranchOrders(splitCenterlines):
        """Compute branch depth from complete ordered centerline tracts.

        Branch extraction stores each input centerline as an ordered sequence of
        tracts. Non-blanked groups are vessel branches and blanked groups are
        bifurcation regions. Consecutive vessel groups along each centerline
        therefore define the parent-child graph even when a bifurcation vector
        is invalid and cannot be used for an angle measurement.
        """
        if splitCenterlines is None:
            return {}
        cellData = splitCenterlines.GetCellData()
        groupIds = cellData.GetArray(groupIdsArrayName)
        centerlineIds = cellData.GetArray(centerlineIdsArrayName)
        tractIds = cellData.GetArray(tractIdsArrayName)
        blanking = cellData.GetArray(blankingArrayName)
        numberOfCells = splitCenterlines.GetNumberOfCells()
        for array, name in ((groupIds, groupIdsArrayName), (centerlineIds, centerlineIdsArrayName),
                            (tractIds, tractIdsArrayName), (blanking, blankingArrayName)):
            if array is None or array.GetNumberOfTuples() != numberOfCells:
                raise ValueError(_("Missing or invalid extracted centerline array '{name}'.").format(name=name))

        tractsByCenterline = {}
        for cellId in range(numberOfCells):
            centerlineId = int(centerlineIds.GetTuple1(cellId))
            tractsByCenterline.setdefault(centerlineId, []).append((
                int(tractIds.GetTuple1(cellId)), cellId,
                int(groupIds.GetTuple1(cellId)), int(blanking.GetTuple1(cellId))))

        adjacency = {}
        indegree = {}
        allBranches = set()
        for tracts in tractsByCenterline.values():
            # Cell ID makes ordering deterministic if malformed input contains
            # duplicate tract IDs.
            tracts.sort(key=lambda tract: (tract[0], tract[1]))
            branchSequence = []
            for tractId, cellId, groupId, isBlanked in tracts:
                if isBlanked:
                    continue
                if not branchSequence or branchSequence[-1] != groupId:
                    branchSequence.append(groupId)
                    allBranches.add(groupId)
            for parentGroupId, childGroupId in zip(branchSequence, branchSequence[1:]):
                if parentGroupId == childGroupId:
                    continue
                children = adjacency.setdefault(parentGroupId, set())
                if childGroupId not in children:
                    children.add(childGroupId)
                    indegree[childGroupId] = indegree.get(childGroupId, 0) + 1
                indegree.setdefault(parentGroupId, indegree.get(parentGroupId, 0))

        # Each real connected component has one root. Multiple roots here mean
        # that the input actually contains multiple centerline trees, not that
        # an angle-producing junction was skipped.
        branchOrders = {groupId: 0 for groupId in allBranches if indegree.get(groupId, 0) == 0}
        pending = list(branchOrders)
        while pending:
            parentGroupId = pending.pop(0)
            childOrder = branchOrders[parentGroupId] + 1
            for childGroupId in adjacency.get(parentGroupId, ()):
                if childGroupId not in branchOrders or childOrder < branchOrders[childGroupId]:
                    branchOrders[childGroupId] = childOrder
                    pending.append(childGroupId)
        return branchOrders

    @staticmethod
    def assignBranchOrders(bifurcations, completeBranchOrders=None):
        """Assign branch orders from VMTK parent/child relationships.

        In each bifurcation, the children are one order distal to the parent.
        If a branch appears in several bifurcations, the lowest order found from
        the inlet side is used.
        """
        if completeBranchOrders is not None:
            for bifurcation in bifurcations:
                for branch in bifurcation["branches"].values():
                    branch["branchOrder"] = completeBranchOrders.get(branch["groupId"], -1)
            return

        branchOrders = {}
        pendingEdges = []
        parentGroupIdsSet = set()
        childGroupIdsSet = set()
        for bifurcation in bifurcations:
            parentGroupIds = [branch["groupId"] for branch in bifurcation["branches"].values()
                              if branch["role"] == "Parent"]
            childGroupIds = [branch["groupId"] for branch in bifurcation["branches"].values()
                             if branch["role"] == "Child"]
            parentGroupIdsSet.update(parentGroupIds)
            childGroupIdsSet.update(childGroupIds)
            for parentGroupId in parentGroupIds:
                for childGroupId in childGroupIds:
                    pendingEdges.append((parentGroupId, childGroupId))

        rootGroupIds = parentGroupIdsSet - childGroupIdsSet
        for rootGroupId in rootGroupIds:
            branchOrders[rootGroupId] = 0

        changed = True
        while changed:
            changed = False
            for parentGroupId, childGroupId in pendingEdges:
                if parentGroupId not in branchOrders:
                    continue
                childOrder = branchOrders[parentGroupId] + 1
                if childGroupId not in branchOrders or childOrder < branchOrders[childGroupId]:
                    branchOrders[childGroupId] = childOrder
                    changed = True

        for bifurcation in bifurcations:
            for branch in bifurcation["branches"].values():
                # If VMTK reports a component without any parent branch then its
                # depth cannot be inferred. Do not mislabel those distal branches
                # as order zero.
                branch["branchOrder"] = branchOrders.get(branch["groupId"], -1)

    def processJunctionAngles(self):
        """Compute the angles between the branches that meet at each bifurcation.
        The direction of a branch is its bifurcation vector, oriented away from the bifurcation, so that
        the angle of a pair of branches is the angle between those two directions, in the [0, 180] range:
        180 degrees means that the two branches continue each other in a straight line. The angle
        projected onto the bifurcation plane and the angle of each branch with that plane are reported as
        well, as computed by VMTK. A bifurcation of degree n gives n*(n-1)/2 results, parent-child pairs
        first. A branch is identified by its GroupId, in the internally extracted branch groups.
        :return: list of dicts, one for each pair of branches of each bifurcation
        """

        junctionAngles = []
        bifurcations = self.computeBifurcationVectors()
        self.assignBranchOrders(bifurcations, self._branchOrders)
        for bifurcation in bifurcations:
            branches = [bifurcation["branches"][groupId] for groupId in sorted(bifurcation["branches"].keys())]
            # Parent branch first, so that a bifurcation gives parent-child, parent-child, child-child.
            branches.sort(key=lambda branch: (0 if branch["role"] == "Parent" else 1, branch["groupId"]))
            if len(branches) < 3:
                logging.warning(_("Skipping bifurcation {groupId}: it has fewer than three valid branches.").format(
                    groupId=bifurcation["bifurcationGroupId"]))
                continue
            if not all(math.isfinite(value) for value in bifurcation["position"]):
                raise ValueError(_("Invalid position at bifurcation {groupId}.").format(groupId=bifurcation["bifurcationGroupId"]))
            for branch in branches:
                direction = branch["outwardDirection"]
                values = list(direction) + [branch["vectorLength"], branch["inPlaneAngleDegrees"], branch["outOfPlaneAngleDegrees"]]
                if (not all(math.isfinite(value) for value in values)
                        or vtk.vtkMath.Norm(direction) <= minimumVectorLength
                        or branch["vectorLength"] <= minimumVectorLength):
                    raise ValueError(_("Invalid cached direction or projected angle for branch {branchId} at bifurcation {bifurcationId}.").format(
                        branchId=branch["groupId"], bifurcationId=bifurcation["bifurcationGroupId"]))
            # The generation of a bifurcation is the order of the branch that reaches it from
            # the inlet, its parent. Every angle of the bifurcation is reported in that
            # generation, so that hiding a branch order hides a whole junction at a time.
            parentOrders = [branch["branchOrder"] for branch in branches if branch["role"] == "Parent"]
            if parentOrders:
                junctionOrder = min(parentOrders)
            else:
                # VMTK reported no upstream branch here, so the branch closest to the inlet is
                # the shallowest one. An unassigned order cannot stand in for a generation.
                assignedOrders = [branch["branchOrder"] for branch in branches if branch["branchOrder"] >= 0]
                junctionOrder = min(assignedOrders) if assignedOrders else -1
            for firstIndex in range(len(branches)):
                for secondIndex in range(firstIndex + 1, len(branches)):
                    branch1 = branches[firstIndex]
                    branch2 = branches[secondIndex]
                    junctionAngles.append({
                        "bifurcationGroupId": bifurcation["bifurcationGroupId"],
                        "junctionDegree": len(branches),
                        "junctionPosition": list(bifurcation["position"]),
                        "branch1GroupId": branch1["groupId"],
                        "branch2GroupId": branch2["groupId"],
                        "branch1Role": branch1["role"],
                        "branch2Role": branch2["role"],
                        "branch1Order": branch1["branchOrder"],
                        "branch2Order": branch2["branchOrder"],
                        "branchOrder": junctionOrder,
                        "angleDegrees": math.degrees(vtk.vtkMath.AngleBetweenVectors(branch1["outwardDirection"], branch2["outwardDirection"])),
                        "inPlaneAngleDegrees": abs(self.wrapAngleDegrees(
                            branch1["inPlaneAngleDegrees"] - branch2["inPlaneAngleDegrees"])),
                        "branch1OutOfPlaneAngleDegrees": branch1["outOfPlaneAngleDegrees"],
                        "branch2OutOfPlaneAngleDegrees": branch2["outOfPlaneAngleDegrees"],
                        # End points of the measured directions, for showing the angle in 3D views.
                        "branch1Position": [bifurcation["position"][i] + branch1["outwardDirection"][i] * branch1["vectorLength"]
                                            for i in range(3)],
                        "branch2Position": [bifurcation["position"][i] + branch2["outwardDirection"][i] * branch2["vectorLength"]
                                            for i in range(3)],
                        })
        return junctionAngles

    def populateJunctionAnglesTable(self, tableNode, junctionAngles):
        """Write junction angle results in a table node, one row for each pair of branches."""

        if not tableNode:
            raise ValueError(_("Output table node is invalid"))

        tableNode.RemoveAllColumns()
        results = junctionAngles if junctionAngles else []
        numberOfRows = len(results)

        def integerColumn(columnName):
            column = vtk.vtkIntArray()
            column.SetName(columnName)
            column.SetNumberOfValues(numberOfRows)
            return column

        def doubleColumn(columnName):
            column = vtk.vtkDoubleArray()
            column.SetName(columnName)
            column.SetNumberOfValues(numberOfRows)
            return column

        def stringColumn(columnName):
            column = vtk.vtkStringArray()
            column.SetName(columnName)
            column.SetNumberOfValues(numberOfRows)
            return column

        bifurcationGroupIds = integerColumn("BifurcationGroupId")
        junctionDegrees = integerColumn("JunctionDegree")
        branch1GroupIds = integerColumn("Branch1GroupId")
        branch2GroupIds = integerColumn("Branch2GroupId")
        branchOrders = integerColumn("BranchOrder")
        branch1Orders = integerColumn("Branch1Order")
        branch2Orders = integerColumn("Branch2Order")
        branch1Roles = stringColumn("Branch1Role")
        branch2Roles = stringColumn("Branch2Role")
        angles = doubleColumn("AngleDegrees")
        inPlaneAngles = doubleColumn("InPlaneAngleDegrees")
        branch1OutOfPlaneAngles = doubleColumn("Branch1OutOfPlaneAngleDegrees")
        branch2OutOfPlaneAngles = doubleColumn("Branch2OutOfPlaneAngleDegrees")

        junctionPositions = vtk.vtkDoubleArray()
        junctionPositions.SetName("JunctionPosition")
        junctionPositions.SetNumberOfComponents(3)
        junctionPositions.SetComponentName(0, "R")
        junctionPositions.SetComponentName(1, "A")
        junctionPositions.SetComponentName(2, "S")
        junctionPositions.SetNumberOfTuples(numberOfRows)

        for rowIndex in range(numberOfRows):
            junctionAngle = results[rowIndex]
            bifurcationGroupIds.SetValue(rowIndex, int(junctionAngle["bifurcationGroupId"]))
            junctionDegrees.SetValue(rowIndex, int(junctionAngle["junctionDegree"]))
            junctionPositions.SetTuple3(rowIndex, *junctionAngle["junctionPosition"])
            branch1GroupIds.SetValue(rowIndex, int(junctionAngle["branch1GroupId"]))
            branch2GroupIds.SetValue(rowIndex, int(junctionAngle["branch2GroupId"]))
            branchOrders.SetValue(rowIndex, int(junctionAngle["branchOrder"]))
            branch1Orders.SetValue(rowIndex, int(junctionAngle["branch1Order"]))
            branch2Orders.SetValue(rowIndex, int(junctionAngle["branch2Order"]))
            branch1Roles.SetValue(rowIndex, junctionAngle["branch1Role"])
            branch2Roles.SetValue(rowIndex, junctionAngle["branch2Role"])
            angles.SetValue(rowIndex, float(junctionAngle["angleDegrees"]))
            inPlaneAngles.SetValue(rowIndex, float(junctionAngle["inPlaneAngleDegrees"]))
            branch1OutOfPlaneAngles.SetValue(rowIndex, float(junctionAngle["branch1OutOfPlaneAngleDegrees"]))
            branch2OutOfPlaneAngles.SetValue(rowIndex, float(junctionAngle["branch2OutOfPlaneAngleDegrees"]))

        for column in [bifurcationGroupIds, junctionDegrees, junctionPositions,
                       branch1GroupIds, branch2GroupIds, branchOrders, branch1Orders, branch2Orders,
                       branch1Roles, branch2Roles,
                       angles, inPlaneAngles, branch1OutOfPlaneAngles, branch2OutOfPlaneAngles]:
            tableNode.GetTable().AddColumn(column)

        tableNode.SetColumnUnitLabel("JunctionPosition", "mm")
        for column in [angles, inPlaneAngles, branch1OutOfPlaneAngles, branch2OutOfPlaneAngles]:
            tableNode.SetColumnUnitLabel(column.GetName(), "deg")
        tableNode.SetColumnDescription("BifurcationGroupId", _("GroupId of the internally extracted bifurcation"))
        tableNode.SetColumnDescription("Branch1GroupId", _("GroupId of the first branch of the pair"))
        tableNode.SetColumnDescription("Branch2GroupId", _("GroupId of the second branch of the pair"))
        tableNode.SetColumnDescription("BranchOrder", _("Generation of the bifurcation, the branch order of its parent branch, shared by every angle of that bifurcation"))
        tableNode.SetColumnDescription("Branch1Order", _("Branch order of the first branch of the pair"))
        tableNode.SetColumnDescription("Branch2Order", _("Branch order of the second branch of the pair"))
        tableNode.SetColumnDescription("AngleDegrees", _("Angle between the outward directions of the two"
                                                         " branches (180 degrees means that they continue"
                                                         " each other)"))
        tableNode.SetColumnDescription("InPlaneAngleDegrees", _("Angle of the pair projected onto the"
                                                                " bifurcation plane"))
        for columnName in ["Branch1OutOfPlaneAngleDegrees", "Branch2OutOfPlaneAngleDegrees"]:
            tableNode.SetColumnDescription(columnName, _("Angle between the branch and the bifurcation plane"))
        self.editedColumn(tableNode)
        self.manualColumns(tableNode)
        tableNode.GetTable().Modified()

    @staticmethod
    def manualColumns(tableNode):
        """The columns of a junction angles table that a manual angle fills, added where missing,
        empty on every row the module computed: 0 for the number of a manual angle, no name, and
        no vector positions (NaN). A table from an older version has none until a manual angle
        is added to it."""
        table = tableNode.GetTable()
        numberOfRows = table.GetNumberOfRows()
        columns = {}
        for columnName, kind, description in manualColumnDefinitions:
            column = table.GetColumnByName(columnName)
            if column is None:
                if kind == "number":
                    column = vtk.vtkIntArray()
                    column.SetNumberOfValues(numberOfRows)
                    column.Fill(0)
                elif kind == "name":
                    column = vtk.vtkStringArray()
                    column.SetNumberOfValues(numberOfRows)
                else:
                    column = vtk.vtkDoubleArray()
                    column.SetNumberOfComponents(3)
                    for componentIndex, componentName in enumerate("RAS"):
                        column.SetComponentName(componentIndex, componentName)
                    column.SetNumberOfTuples(numberOfRows)
                    column.Fill(float("nan"))
                column.SetName(columnName)
                table.AddColumn(column)
                tableNode.SetColumnDescription(columnName, _(description))
                if kind == "position":
                    tableNode.SetColumnUnitLabel(columnName, "mm")
            columns[columnName] = column
        return columns

    @staticmethod
    def manualAngleGeometry(positions):
        """Vertex and angle of a manual angle from the start and end of its two vectors.

        The angle is between the two vectors as drawn, each from its start to its end, in
        degrees, and NaN where a vector has no length. The vertex is midway between the starts.
        """
        start1, end1, start2, end2 = positions
        vertex = [(start1[i] + start2[i]) / 2.0 for i in range(3)]
        directions = [[end[i] - start[i] for i in range(3)] for start, end in ((start1, end1), (start2, end2))]
        if min(vtk.vtkMath.Norm(direction) for direction in directions) <= minimumVectorLength:
            return vertex, float("nan")
        return vertex, math.degrees(vtk.vtkMath.AngleBetweenVectors(*directions))

    @staticmethod
    def manualAngleRowIndex(tableNode, number):
        """The row of a table that holds manual angle 'number', or None."""
        column = tableNode.GetTable().GetColumnByName("ManualAngle")
        if column is None:
            return None
        for rowIndex in range(column.GetNumberOfTuples()):
            if column.GetValue(rowIndex) == number:
                return rowIndex
        return None

    def writeManualAngleRow(self, tableNode, number, name, positions):
        """Write the row of a manual angle in a junction angles table, added the first time.

        A manual angle measures no bifurcation, so every column of a bifurcation is -1 or empty
        on its row, and its plane angles are NaN, as it has no bifurcation plane. Its
        JunctionPosition is the vertex its arc is drawn at, midway between the two starts.
        Returns the row index.
        """
        table = tableNode.GetTable()
        self.manualColumns(tableNode)
        self.editedColumn(tableNode)
        vertex, angleDegrees = self.manualAngleGeometry(positions)
        rowIndex = self.manualAngleRowIndex(tableNode, number)
        if rowIndex is None:
            rowIndex = table.GetNumberOfRows()
            table.InsertNextBlankRow()
        values = {"BifurcationGroupId": -1, "JunctionDegree": -1, "Branch1GroupId": -1, "Branch2GroupId": -1,
                  "BranchOrder": -1, "Branch1Order": -1, "Branch2Order": -1, "Branch1Role": "", "Branch2Role": "",
                  "JunctionPosition": vertex, "AngleDegrees": angleDegrees,
                  "InPlaneAngleDegrees": float("nan"), "Branch1OutOfPlaneAngleDegrees": float("nan"),
                  "Branch2OutOfPlaneAngleDegrees": float("nan"), editedColumnName: 0,
                  "ManualAngle": number, "Name": name,
                  "Vector1Start": positions[0], "Vector1End": positions[1],
                  "Vector2Start": positions[2], "Vector2End": positions[3]}
        for columnName, value in values.items():
            column = table.GetColumnByName(columnName)
            if column is None:
                continue
            if isinstance(value, list):
                column.SetTuple3(rowIndex, *value)
            else:
                column.SetValue(rowIndex, value)
        table.Modified()
        return rowIndex

    def removeManualAngleRow(self, tableNode, number):
        """Remove the row of manual angle 'number' from a table, where it has one."""
        rowIndex = self.manualAngleRowIndex(tableNode, number)
        if rowIndex is not None:
            tableNode.GetTable().RemoveRow(rowIndex)
            tableNode.GetTable().Modified()

    @staticmethod
    def editedColumn(tableNode):
        """The 'Edited' column of a junction angles table, added with every row unedited where it is missing.

        A table from an older version has no such column until one of its vectors is moved.
        """
        table = tableNode.GetTable()
        column = table.GetColumnByName(editedColumnName)
        if column is None:
            column = vtk.vtkIntArray()
            column.SetName(editedColumnName)
            column.SetNumberOfValues(table.GetNumberOfRows())
            column.Fill(0)
            table.AddColumn(column)
            tableNode.SetColumnDescription(editedColumnName, _(
                "1 where a bifurcation vector of the pair has been moved from where the centerline put it:"
                " the angles of the row are then measured from the moved vectors"))
        return column

    @staticmethod
    def branchPlaneAngles(direction, normal, upNormal):
        """In-plane and out-of-plane angles of an outward branch direction, in degrees.

        These are the 'InPlaneBifurcationVectorAngles' and 'OutOfPlaneBifurcationVectorAngles'
        of vtkvmtkCenterlineBifurcationVectors, computed the same way: the in-plane angle is
        the angle from 'UpNormal' of the direction projected onto the bifurcation plane, signed
        about the plane 'Normal', and the out-of-plane angle is the angle between the direction
        and the plane. Measured on a direction that points away from the bifurcation, they come
        out as this module stores them, with the in-plane angle of a parent branch turned by
        180 degrees and the sign of its out-of-plane angle reversed.
        """
        def angleBetweenNormals(first, second):
            # As vtkvmtkMath::AngleBetweenNormals, which stays accurate near 0 and 180 degrees.
            return 2.0 * math.atan2(vtk.vtkMath.Norm([first[i] - second[i] for i in range(3)]),
                                    vtk.vtkMath.Norm([first[i] + second[i] for i in range(3)]))

        dot = vtk.vtkMath.Dot(direction, normal)
        inPlaneDirection = [direction[i] - dot * normal[i] for i in range(3)]
        vtk.vtkMath.Normalize(inPlaneDirection)
        unitDirection = list(direction)
        vtk.vtkMath.Normalize(unitDirection)
        inPlaneAngle = angleBetweenNormals(inPlaneDirection, upNormal)
        cross = [0.0, 0.0, 0.0]
        vtk.vtkMath.Cross(inPlaneDirection, upNormal, cross)
        if vtk.vtkMath.Dot(cross, normal) < 0.0:
            inPlaneAngle = -inPlaneAngle
        outOfPlaneAngle = math.pi / 2.0 - angleBetweenNormals(unitDirection, normal)
        return math.degrees(inPlaneAngle), math.degrees(outOfPlaneAngle)

    @staticmethod
    def junctionAnglePairType(branch1Role, branch2Role):
        """Type of a pair of branches: 'child-child', 'parent-child', or 'parent-parent'."""
        roles = [branch1Role, branch2Role]
        if roles == ["Child", "Child"]:
            return "child-child"
        if "Child" in roles:
            return "parent-child"
        return "parent-parent"

    @staticmethod
    def wrapAngleDegrees(angleDegrees):
        """Wrap an angle to the (-180, 180] range."""
        if not math.isfinite(angleDegrees):
            raise ValueError(_("Cannot wrap a non-finite angle."))
        angleDegrees = math.fmod(angleDegrees, 360.0)
        if angleDegrees > 180.0:
            angleDegrees -= 360.0
        elif angleDegrees <= -180.0:
            angleDegrees += 360.0
        return angleDegrees


class CenterlineJunctionAnglesTest(ScriptedLoadableModuleTest):
    def setUp(self):
        slicer.mrmlScene.Clear()

    def runTest(self):
        for test in [self.test_JunctionAngles, self.test_JunctionAnglesMultifurcation,
                     self.test_JunctionAnglesTable, self.test_JunctionAnglesOfAYShapedTube,
                     self.test_BifurcationVectorValidation,
                     self.test_BranchExtractionCache, self.test_BranchOrderHierarchy,
                     self.test_BranchOrderUsesCompleteTopology,
                     self.test_MarkupAngleAnnotations, self.test_AngleMarkupLabel,
                     self.test_VectorDrivesAngle, self.test_VectorEditUpdatesTable,
                     self.test_VectorEditUpdatesOlderTable, self.test_PlaneAnglesOfATiltedJunction,
                     self.test_ResetSelectedVector, self.test_ResetLastMovedVector,
                     self.test_AngleLocksFollowVectors, self.test_AngleList, self.test_HiddenAngles,
                     self.test_SnapToCenterline,
                     self.test_SnapAlongSight, self.test_ManualAngle, self.test_ManualAngleCancel,
                     self.test_ManualAngleKeptOnCompute, self.test_ManualSnapAlongSight,
                     self.test_BranchPolylines,
                     self.test_VectorControlPointsSurviveDeletion,
                     self.test_VectorMarkupObservationLifetime,
                     self.test_DisplayControls, self.test_DisplayControlsDrawOnce, self.test_DisplaySizes,
                     self.test_CenterlineDisplay, self.test_AngleColorRange]:
            self.setUp()
            test()

    def test_DisplayControls(self):
        """Element/order visibility composes with thresholding, and colors update in place."""
        # A widget without a parent sets itself up, so setup() must not be called again:
        # a second one would load the panel twice and connect every control twice.
        widget = CenterlineJunctionAnglesWidget()
        try:
            self.assertTrue(widget.ui.displayOptionsCollapsibleButton.collapsed)
            bifurcations = self.createBifurcationVectors()
            widget.logic._bifurcationVectors = bifurcations
            angles = widget.logic.processJunctionAngles()
            for angle in angles:
                angle["branchOrder"] = 1
            angles[0]["branchOrder"] = 2
            folder = widget._createSubjectHierarchyFolderNode("Display controls test")
            widget._createJunctionAngleGroupComponents(angles, bifurcations, folder)
            widget.refreshBranchOrderControls()
            widget.applyDisplayControls()
            self.assertEqual(set(widget._branchOrderCheckboxes), {1, 2})
            nodes = list(widget.annotationDisplayNodes())
            self.assertTrue(nodes)
            for control in ("showAnnotations", "showVectors"):
                getattr(widget.ui, control).checked = False
                for node, element in nodes:
                    if node.GetAttribute("CenterlineJunctionAngleMarkup") == "1":
                        self.assertEqual(bool(node.GetDisplayNode().GetVisibility()), control != "showAnnotations")
                        self.assertTrue(node.GetDisplayNode().GetPropertiesLabelVisibility())
                        self.assertFalse(node.GetDisplayNode().GetPointLabelsVisibility())
                    else:
                        self.assertEqual(bool(node.GetDisplayNode().GetVisibility()), element != control)
                getattr(widget.ui, control).checked = True
            self.assertEqual({node.GetAttribute("PairType") for node, _ in nodes
                              if node.GetAttribute("CenterlineJunctionAngleMarkup") == "1"},
                             {"parent-child", "child-child"})
            self.assertTrue(all(node.GetAttribute("PairType") is None for node, _ in nodes
                                if node.GetAttribute("CenterlineJunctionAngleVectors") == "1"))
            for pairType, pairControl in (("parent-child", "showParentChild"), ("child-child", "showChildChild")):
                getattr(widget.ui, pairControl).checked = False
                for node, _ in nodes:
                    self.assertEqual(bool(node.GetDisplayNode().GetVisibility()), node.GetAttribute("PairType") != pairType)
                self.assertEqual(widget._parameterNode.GetParameter(pairControl), "0")
                widget.updateGUIFromParameterNode()
                self.assertFalse(getattr(widget.ui, pairControl).checked)
                getattr(widget.ui, pairControl).checked = True
            widget._branchOrderCheckboxes[1].checked = False
            for node, _ in nodes:
                self.assertEqual(bool(node.GetDisplayNode().GetVisibility()), node.GetAttribute("BranchOrder") == "2")
            widget.filterJunctionAngleAnnotations(100.0)
            widget._branchOrderCheckboxes[1].checked = True
            for node, control in nodes:
                expectedVisible = (node.GetAttribute("CenterlineJunctionAngleMarkup") != "1"
                                   or float(node.GetAttribute("AngleDegrees")) >= 100.0)
                self.assertEqual(bool(node.GetDisplayNode().GetVisibility()), expectedVisible)
            widget.ui.showChildChild.checked = False
            for node, control in nodes:
                self.assertEqual(bool(node.GetDisplayNode().GetVisibility()),
                                 node.GetAttribute("PairType") != "child-child"
                                 and (node.GetAttribute("CenterlineJunctionAngleMarkup") != "1"
                                      or float(node.GetAttribute("AngleDegrees")) >= 100.0))
            widget.ui.showChildChild.checked = True
            widget.ui.vectorColorButton.color = qt.QColor.fromRgbF(0.6, 0.4, 0.2)
            for node, control in nodes:
                if control != "showVectors":
                    continue
                expected = (0.6, 0.4, 0.2)
                for actual, value in zip(node.GetDisplayNode().GetColor(), expected):
                    self.assertAlmostEqual(actual, value, places=4)
            widget.onShowAllButton()
            for node, _ in nodes:
                self.assertTrue(node.GetDisplayNode().GetVisibility())
            widget._branchOrderCheckboxes[2].checked = False
            widget.refreshBranchOrderControls()
            self.assertFalse(widget._branchOrderCheckboxes[2].checked)
            self.assertEqual(widget._parameterNode.GetParameter("HiddenBranchOrders"), "2")
        finally:
            widget.cleanup()

    def test_DisplayControlsDrawOnce(self):
        """The display controls change every annotation with the views paused, so a large tree is drawn once."""
        widget = self.bifurcationAnnotationWidget()
        try:
            widget.refreshBranchOrderControls()
            widget.applyDisplayControls()
            nodes = [node for node, control in widget.annotationDisplayNodes()]
            self.assertTrue(nodes)
            paused, pauses, changedWhilePaused, applied = [], [], [], []

            class RecordingRenderBlocker:
                def __enter__(blocker):
                    paused.append(True)
                    pauses.append(True)

                def __exit__(blocker, *args):
                    paused.pop()

            # The annotations and their display nodes, as the locks change the one and the
            # visibility and color the other.
            observations = [(observed, observed.AddObserver(
                vtk.vtkCommand.ModifiedEvent, lambda caller, event: changedWhilePaused.append(bool(paused))))
                for node in nodes for observed in (node, node.GetDisplayNode())]
            applyDisplayControls = widget.applyDisplayControls

            def countedApplyDisplayControls():
                applied.append(True)
                applyDisplayControls()

            widget.applyDisplayControls = countedApplyDisplayControls
            renderBlocker = slicer.util.RenderBlocker
            slicer.util.RenderBlocker = RecordingRenderBlocker
            try:
                for control in ("showVectors", "showAnnotations", "showParentChild"):
                    getattr(widget.ui, control).checked = False
                    getattr(widget.ui, control).checked = True
                widget.ui.vectorColorButton.color = qt.QColor.fromRgbF(0.6, 0.4, 0.2)
            finally:
                slicer.util.RenderBlocker = renderBlocker
                del widget.applyDisplayControls
                for observed, tag in observations:
                    observed.RemoveObserver(tag)
            self.assertTrue(changedWhilePaused)
            self.assertTrue(all(changedWhilePaused))
            self.assertFalse(paused)
            # Paused once for each change of the controls, not once for each annotation.
            self.assertTrue(applied)
            self.assertEqual(len(pauses), len(applied))
        finally:
            widget.cleanup()

    def test_DisplaySizes(self):
        """The size sliders set the angle text, the angle lines and the vectors as they move, and are saved."""
        widget = CenterlineJunctionAnglesWidget()
        try:
            bifurcations = self.createBifurcationVectors()
            widget.logic._bifurcationVectors = bifurcations
            folder = widget._createSubjectHierarchyFolderNode("Display sizes test")
            widget._createJunctionAngleGroupComponents(widget.logic.processJunctionAngles(), bifurcations, folder)
            widget.refreshBranchOrderControls()
            widget.applyDisplayControls()

            def displayNodes(attribute):
                return [node.GetDisplayNode() for node, control in widget.annotationDisplayNodes()
                        if node.GetAttribute(attribute) == "1"]

            def assertSizes(angleDisplays, vectorDisplays, textScale, angleLineThickness, vectorLineThickness):
                self.assertTrue(angleDisplays)
                self.assertTrue(vectorDisplays)
                for display in angleDisplays:
                    self.assertAlmostEqual(display.GetTextScale(), textScale)
                    self.assertAlmostEqual(display.GetLineThickness(), angleLineThickness)
                for display in vectorDisplays:
                    self.assertAlmostEqual(display.GetLineThickness(), vectorLineThickness)

            angleDisplays = displayNodes("CenterlineJunctionAngleMarkup")
            vectorDisplays = displayNodes("CenterlineJunctionAngleVectors")
            # The defaults are the sizes the annotations have always had.
            self.assertEqual((widget.ui.angleTextScaleSlider.value, widget.ui.angleLineThicknessSlider.value,
                              widget.ui.vectorLineThicknessSlider.value), (2.0, 80.0, 50.0))
            assertSizes(angleDisplays, vectorDisplays, 2.0, 0.8, 0.5)
            vectorGlyphScales = [display.GetGlyphScale() for display in vectorDisplays]

            # Each slider sets its own property as it moves, and is kept in the parameter node.
            widget.ui.angleTextScaleSlider.value = 3.5
            assertSizes(angleDisplays, vectorDisplays, 3.5, 0.8, 0.5)
            widget.ui.angleLineThicknessSlider.value = 150.0
            assertSizes(angleDisplays, vectorDisplays, 3.5, 1.5, 0.5)
            widget.ui.vectorLineThicknessSlider.value = 20.0
            assertSizes(angleDisplays, vectorDisplays, 3.5, 1.5, 0.2)
            self.assertEqual([float(widget._parameterNode.GetParameter(name)) for name in
                              ("AngleTextScale", "AngleLineThickness", "VectorLineThickness")], [3.5, 1.5, 0.2])
            # The handles keep their size, so a thin vector can still be grabbed.
            self.assertEqual([display.GetGlyphScale() for display in vectorDisplays], vectorGlyphScales)

            # The panel shows the sizes of a scene as it was saved.
            widget._parameterNode.SetParameter("AngleTextScale", "4.5")
            widget._parameterNode.SetParameter("VectorLineThickness", "0.3")
            self.assertAlmostEqual(widget.ui.angleTextScaleSlider.value, 4.5)
            self.assertAlmostEqual(widget.ui.vectorLineThicknessSlider.value, 30.0)

            # Angles computed next are drawn at the sizes set, as Compute makes them.
            outputSetId = "Display sizes test output"
            widget.releaseVectorObservations()
            widget._parameterNode.SetParameter("ActiveOutputSetId", outputSetId)
            widget._createJunctionAngleGroupComponents(widget.logic.processJunctionAngles(), bifurcations,
                                                       widget._createSubjectHierarchyFolderNode("Next output"), outputSetId)
            widget.refreshBranchOrderControls()
            widget.applyDisplayControls()
            newAngleDisplays = displayNodes("CenterlineJunctionAngleMarkup")
            self.assertFalse(set(newAngleDisplays) & set(angleDisplays))
            assertSizes(newAngleDisplays, displayNodes("CenterlineJunctionAngleVectors"), 4.5, 1.5, 0.3)
        finally:
            widget.cleanup()

    def test_CenterlineDisplay(self):
        """The eye button and the thickness slider show and set the selected centerline's own
        display, follow the Data and Models modules, and change nothing until they are used."""
        widget = CenterlineJunctionAnglesWidget()
        try:
            def centerlineModel(name, lineWidth, visible):
                points = vtk.vtkPoints()
                lines = vtk.vtkCellArray()
                lines.InsertNextCell(3)
                for position in ((0.0, 0.0, 0.0), (0.0, 10.0, 0.0), (5.0, 20.0, 0.0)):
                    lines.InsertCellPoint(points.InsertNextPoint(position))
                polyData = vtk.vtkPolyData()
                polyData.SetPoints(points)
                polyData.SetLines(lines)
                node = slicer.modules.models.logic().AddModel(polyData)
                node.SetName(name)
                node.GetDisplayNode().SetLineWidth(lineWidth)
                node.GetDisplayNode().SetVisibility(visible)
                return node

            # Drawn at 3 as Extract Centerline draws it, and another hidden at 6.
            first = centerlineModel("First centerline", 3.0, True)
            second = centerlineModel("Second centerline", 6.0, False)
            button = widget.ui.centerlineVisibilityButton
            slider = widget.ui.centerlineThicknessSlider
            shNode = slicer.vtkMRMLSubjectHierarchyNode.GetSubjectHierarchyNode(slicer.mrmlScene)
            pluginHandler = slicer.qSlicerSubjectHierarchyPluginHandler.instance()

            def setEye(node, visible):
                """Click the eye icon of a node in the Data module."""
                itemId = shNode.GetItemByDataNode(node)
                pluginHandler.getOwnerPluginForSubjectHierarchyItem(itemId).setDisplayVisibility(itemId, visible)

            # With no centerline selected, there is nothing to show or size.
            widget.ui.inputSelector.setCurrentNode(None)
            self.assertFalse(button.enabled)
            self.assertFalse(slider.enabled)

            # Selecting a centerline shows its own state and changes nothing of it.
            displayModified = first.GetDisplayNode().GetMTime()
            widget.ui.inputSelector.setCurrentNode(first)
            self.assertTrue(button.enabled)
            self.assertTrue(button.checked)
            self.assertTrue(slider.enabled)
            self.assertEqual(slider.value, 3.0)
            self.assertEqual(first.GetDisplayNode().GetMTime(), displayModified)

            # The button shows and hides it as the Data module's eye icon does, and follows that icon.
            button.click()
            self.assertFalse(first.GetDisplayNode().GetVisibility())
            self.assertFalse(button.checked)
            button.click()
            self.assertTrue(first.GetDisplayNode().GetVisibility())
            setEye(first, 0)
            self.assertFalse(button.checked)
            setEye(first, 1)
            self.assertTrue(button.checked)

            # The slider sets its line width, and follows a width set elsewhere, as in the Models module.
            slider.value = 8.0
            self.assertEqual(first.GetDisplayNode().GetLineWidth(), 8.0)
            first.GetDisplayNode().SetLineWidth(5.0)
            self.assertEqual(slider.value, 5.0)
            # The display options of the angles leave the centerline alone.
            widget.applyDisplayControls()
            self.assertEqual(first.GetDisplayNode().GetLineWidth(), 5.0)
            self.assertTrue(first.GetDisplayNode().GetVisibility())

            # Another centerline is shown as it is, and the first one is no longer followed.
            widget.ui.inputSelector.setCurrentNode(second)
            self.assertFalse(button.checked)
            self.assertEqual(slider.value, 6.0)
            self.assertEqual(second.GetDisplayNode().GetLineWidth(), 6.0)
            self.assertFalse(second.GetDisplayNode().GetVisibility())
            first.GetDisplayNode().SetLineWidth(2.0)
            setEye(first, 0)
            self.assertEqual(slider.value, 6.0)
            self.assertFalse(button.checked)
            button.click()
            self.assertTrue(second.GetDisplayNode().GetVisibility())
            self.assertFalse(first.GetDisplayNode().GetVisibility())

            # The panel follows the centerline of the parameter node, as when a scene is loaded.
            widget._parameterNode.SetNodeReferenceID("InputCenterline", first.GetID())
            self.assertIs(widget.ui.inputSelector.currentNode(), first)
            self.assertFalse(button.checked)
            self.assertEqual(slider.value, 2.0)

            # A model without a display node can be shown, which gives it one.
            bare = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", "Bare centerline")
            widget.ui.inputSelector.setCurrentNode(bare)
            self.assertTrue(button.enabled)
            self.assertFalse(button.checked)
            self.assertFalse(slider.enabled)
            button.click()
            self.assertIsNotNone(bare.GetDisplayNode())
            self.assertTrue(bare.GetDisplayNode().GetVisibility())
            self.assertTrue(button.checked)
            self.assertTrue(slider.enabled)

            # A selected centerline that is deleted is no longer observed, and the panel follows
            # the model the selector moves to.
            widget.ui.inputSelector.setCurrentNode(second)
            slicer.mrmlScene.RemoveNode(second)
            self.assertIsNot(widget._observedCenterlineNode, second)
            self.assertIs(widget._observedCenterlineNode, widget.ui.inputSelector.currentNode())
            self.assertFalse([observation for observation in widget.Observations
                              if observation[2] == widget._centerlineDisplayModifiedCallback and observation[0] is second])
            # Clearing the selection leaves nothing to show or size, and nothing observed.
            widget.ui.inputSelector.setCurrentNode(None)
            self.assertFalse(button.enabled)
            self.assertFalse(slider.enabled)
            self.assertFalse([observation for observation in widget.Observations
                              if observation[2] == widget._centerlineDisplayModifiedCallback])
        finally:
            widget.cleanup()

    def test_AngleColorRange(self):
        """Close measurements use the full scale; equal measurements remain well-defined."""
        widget = CenterlineJunctionAnglesWidget()
        widget.logic = CenterlineJunctionAnglesLogic()
        bifurcations = self.createBifurcationVectors()
        widget.logic._bifurcationVectors = bifurcations
        angles = widget.logic.processJunctionAngles()
        for values in ((60.0, 60.5, 61.0), (60.0, 60.0, 60.0), (0.0, 0.0, 0.0), (180.0, 180.0, 180.0)):
            slicer.mrmlScene.Clear()
            for angle, value in zip(angles, values):
                angle["angleDegrees"] = value
            folder = widget._createSubjectHierarchyFolderNode("Color range test")
            widget._createJunctionAngleGroupComponents(angles, bifurcations, folder)
            lower, upper = (min(values), max(values))
            if lower == upper:
                lower, upper = (max(0.0, lower - 0.5), min(180.0, upper + 0.5))
            self.assertLess(lower, upper)
            if min(values) != max(values):
                self.assertEqual((lower, upper), (min(values), max(values)))
            lookupTable = vtk.vtkLookupTable()
            lookupTable.DeepCopy(slicer.mrmlScene.GetNodeByID("vtkMRMLColorTableNodeFilePlasma.txt").GetLookupTable())
            lookupTable.SetRange(lower, upper)
            colors = set()
            for node in slicer.util.getNodesByClass("vtkMRMLMarkupsAngleNode"):
                if node.GetAttribute("CenterlineJunctionAngleMarkup") != "1":
                    continue
                colors.add(node.GetDisplayNode().GetColor())
                expected = [0.0, 0.0, 0.0]
                lookupTable.GetColor(float(node.GetAttribute("AngleDegrees")), expected)
                self.assertEqual(node.GetDisplayNode().GetColor(), tuple(expected))
            self.assertEqual(len(colors), len(set(values)))
            widget.filterJunctionAngleAnnotations(60.5)
            for node in slicer.util.getNodesByClass("vtkMRMLMarkupsAngleNode"):
                if node.GetAttribute("CenterlineJunctionAngleMarkup") == "1":
                    self.assertEqual(bool(node.GetDisplayNode().GetVisibility()),
                                     float(node.GetAttribute("AngleDegrees")) >= 60.5)

    def test_MarkupAngleAnnotations(self):
        """Native markup angle nodes store each measurement and remain interactable."""
        widget = CenterlineJunctionAnglesWidget()
        widget.logic = CenterlineJunctionAnglesLogic()
        bifurcations = self.createBifurcationVectors(childAngles=(20.0, -40.0, 80.0))
        widget.logic._bifurcationVectors = bifurcations
        angles = widget.logic.processJunctionAngles()
        folder = widget._createSubjectHierarchyFolderNode("Test angles")
        widget._createJunctionAngleGroupComponents(angles, bifurcations, folder)
        lookupTable = vtk.vtkLookupTable()
        lookupTable.DeepCopy(slicer.mrmlScene.GetNodeByID("vtkMRMLColorTableNodeFilePlasma.txt").GetLookupTable())
        lookupTable.SetRange(min(angle["angleDegrees"] for angle in angles), max(angle["angleDegrees"] for angle in angles))
        angleNodes = [node for node in slicer.util.getNodesByClass("vtkMRMLMarkupsAngleNode")
                      if node.GetAttribute("CenterlineJunctionAngleMarkup") == "1"]
        self.assertEqual(len(angleNodes), len(angles))
        for node in angleNodes:
            self.assertEqual(node.GetNumberOfControlPoints(), 3)
            # An angle is a result of the vectors, so it is not edited directly.
            self.assertTrue(node.GetLocked())
            self.assertAngleMarkupLabel(widget, node)
            self.assertTrue(node.GetDisplayNode().GetPropertiesLabelVisibility())
            self.assertFalse(node.GetDisplayNode().GetPointLabelsVisibility())
            self.assertEqual(node.GetMeasurement("angle").GetPrintFormat(), "%3.1f°")
            expectedColor = [0.0, 0.0, 0.0]
            lookupTable.GetColor(float(node.GetAttribute("AngleDegrees")), expectedColor)
            for actual, expected in zip(node.GetDisplayNode().GetColor(), expectedColor):
                self.assertAlmostEqual(actual, expected)
        # Include an exact measurement to check that the threshold is inclusive,
        # then raise and lower it before restoring every annotation.
        for threshold in (angles[0]["angleDegrees"], 180.0, 100.0, 0.0):
            self.assertEqual(widget.filterJunctionAngleAnnotations(threshold),
                             sum(angle["angleDegrees"] >= threshold for angle in angles))
            for node in angleNodes:
                self.assertEqual(bool(node.GetDisplayNode().GetVisibility()),
                                 float(node.GetAttribute("AngleDegrees")) >= threshold)

    def assertAngleMarkupLabel(self, widget, node):
        """The name and the label of an angle, in either Slicer."""
        displayNode = node.GetDisplayNode()
        if widget.labelFormatAvailable:
            # The label is the measurement alone, and the name says which pair it measures.
            self.assertEqual(displayNode.GetPropertiesLabelFormat(), "%M")
            self.assertEqual(node.GetName(), _("Angle {bifurcation}: branches {branch1} and {branch2}").format(
                bifurcation=node.GetAttribute("BifurcationGroupId"),
                branch1=node.GetAttribute("Branch1GroupId"), branch2=node.GetAttribute("Branch2GroupId")))
            self.assertEqual(node.GetPropertiesLabelText(), "{:.1f}°".format(node.GetAngleDegrees()))
        else:
            # Slicer puts the name in the label, so the name is kept short.
            self.assertEqual(node.GetName(), _("Angle"))
            if hasattr(displayNode, "GetPropertiesLabelFormat"):
                self.assertEqual(displayNode.GetPropertiesLabelFormat(), displayNode.GetDefaultPropertiesLabelFormat())
                self.assertEqual(node.GetPropertiesLabelText(), "{}: {:.1f}°".format(_("Angle"), node.GetAngleDegrees()))

    def test_AngleMarkupLabel(self):
        """An angle label is its measurement where Slicer allows it, and it follows a moved vector.

        Where Slicer offers the label format, the older label is checked as well, since it
        is what Slicer 5.12 shows.
        """
        modes = [False]
        if hasattr(slicer.vtkMRMLMarkupsDisplayNode, "SetPropertiesLabelFormat"):
            modes.append(True)
        for labelFormatAvailable in modes:
            slicer.mrmlScene.Clear()
            widget = CenterlineJunctionAnglesWidget()
            try:
                widget.labelFormatAvailable = labelFormatAvailable
                widget.logic._bifurcationVectors = self.createBifurcationVectors()
                junctionAngles = widget.logic.processJunctionAngles()
                folder = widget._createSubjectHierarchyFolderNode("Annotations")
                widget._createJunctionAngleGroupComponents(junctionAngles, widget.logic._bifurcationVectors, folder)
                angleNodes = self.angleNodesByBranchGroupIdPair(widget)
                self.assertEqual(len(angleNodes), 3)
                for node in angleNodes.values():
                    self.assertTrue(node.GetLocked())
                    self.assertAngleMarkupLabel(widget, node)
                # The label is the measurement Slicer recomputes, so it follows a moved vector.
                self.vectorNodesByBranchGroupId(widget)["2"].SetNthControlPointPosition(1, 4.0, 0.0, 0.0)
                self.assertAlmostEqual(angleNodes[("0", "2")].GetAngleDegrees(), 90.0, delta=0.01)
                self.assertAngleMarkupLabel(widget, angleNodes[("0", "2")])
            finally:
                widget.cleanup()

    @staticmethod
    def vectorNodesByBranchGroupId(widget):
        return {node.GetAttribute("BranchGroupId"): node for node, control in widget.annotationDisplayNodes()
                if node.GetAttribute("CenterlineJunctionAngleVectors") == "1"}

    @staticmethod
    def angleNodesByBranchGroupIdPair(widget):
        return {(node.GetAttribute("Branch1GroupId"), node.GetAttribute("Branch2GroupId")): node
                for node, control in widget.annotationDisplayNodes()
                if node.GetAttribute("CenterlineJunctionAngleMarkup") == "1"}

    def bifurcationAnnotationWidget(self, childAngles=(30.0, -40.0), branchPolylines=None, withTable=False):
        """Annotations of one bifurcation, and its results table as Compute makes it if asked for."""
        widget = CenterlineJunctionAnglesWidget()
        widget.logic = CenterlineJunctionAnglesLogic()
        widget.logic._bifurcationVectors = self.createBifurcationVectors(childAngles=childAngles)
        widget.logic._branchPolylines = branchPolylines
        junctionAngles = widget.logic.processJunctionAngles()
        outputSetId = ""
        if withTable:
            tableNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLTableNode", "Junction angles")
            outputSetId = tableNode.GetID()
            tableNode.SetAttribute("CenterlineJunctionAngles", "1")
            tableNode.SetAttribute("OutputSetId", outputSetId)
            widget.logic.populateJunctionAnglesTable(tableNode, junctionAngles)
        folder = widget._createSubjectHierarchyFolderNode("Annotations")
        widget._createJunctionAngleGroupComponents(junctionAngles, widget.logic._bifurcationVectors, folder,
                                                   outputSetId)
        return widget

    @staticmethod
    def junctionAngleTableRows(tableNode):
        """The direction-dependent values and the edited mark of every row of a table, by pair of branches."""
        table = tableNode.GetTable()
        rows = {}
        for rowIndex in range(table.GetNumberOfRows()):
            pair = (str(table.GetValueByName(rowIndex, "Branch1GroupId").ToInt()),
                    str(table.GetValueByName(rowIndex, "Branch2GroupId").ToInt()))
            rows[pair] = {columnName: table.GetValueByName(rowIndex, columnName).ToDouble()
                          for columnName in directionDependentColumnNames}
            editedColumn = table.GetColumnByName("Edited")
            rows[pair]["Edited"] = editedColumn.GetValue(rowIndex) if editedColumn is not None else None
        return rows

    def assertTableRow(self, row, expected, edited):
        for columnName, value in zip(directionDependentColumnNames, expected):
            if value is None:
                self.assertTrue(math.isnan(row[columnName]), columnName)
            else:
                self.assertAlmostEqual(row[columnName], value, places=6, msg=columnName)
        self.assertEqual(row["Edited"], edited)

    def test_VectorEditUpdatesTable(self):
        """A moved vector rewrites the table rows of its pairs, marks them, and a reset puts them back."""
        widget = self.bifurcationAnnotationWidget(withTable=True)
        try:
            vectorNodes = self.vectorNodesByBranchGroupId(widget)
            angleNodes = self.angleNodesByBranchGroupIdPair(widget)
            tableNode = widget.junctionAnglesTableNode(angleNodes[("0", "2")].GetAttribute("OutputSetId"))
            self.assertIsNotNone(tableNode)
            computedRows = self.junctionAngleTableRows(tableNode)
            self.assertTableRow(computedRows[("0", "2")], (150.0, 150.0, 0.0, 0.0), 0)

            # Branch 2 turned to +R in the bifurcation plane: 90 degrees from the parent, 130 from branch 3.
            vectorNodes["2"].SetNthControlPointPosition(1, 4.0, 0.0, 0.0)
            rows = self.junctionAngleTableRows(tableNode)
            self.assertTableRow(rows[("0", "2")], (90.0, 90.0, 0.0, 0.0), 1)
            self.assertTableRow(rows[("2", "3")], (130.0, 130.0, 0.0, 0.0), 1)
            # The pair without branch 2 keeps its values, unmarked.
            self.assertEqual(rows[("0", "3")], computedRows[("0", "3")])
            # The table holds what the label shows.
            for pair in (("0", "2"), ("2", "3")):
                self.assertAlmostEqual(rows[pair]["AngleDegrees"], angleNodes[pair].GetAngleDegrees(), places=6)

            # Branch 3 lifted out of the bifurcation plane by 45 degrees, at its in-plane angle of -40.
            direction3 = self.branchDirection(-40.0)
            vectorNodes["3"].SetNthControlPointPosition(1, 4.0 * direction3[0], 4.0 * direction3[1], 4.0)
            lifted = [direction3[0], direction3[1], 1.0]
            parentAngle = math.degrees(vtk.vtkMath.AngleBetweenVectors([0.0, -1.0, 0.0], lifted))
            branch2Angle = math.degrees(vtk.vtkMath.AngleBetweenVectors([1.0, 0.0, 0.0], lifted))
            rows = self.junctionAngleTableRows(tableNode)
            self.assertTableRow(rows[("0", "3")], (parentAngle, 140.0, 0.0, 45.0), 1)
            self.assertTableRow(rows[("2", "3")], (branch2Angle, 130.0, 0.0, 45.0), 1)

            # While a handle is held, its angles follow and the table waits for it to be let go.
            heldRow = rows[("0", "2")]
            vectorNodes["2"].InvokeEvent(slicer.vtkMRMLMarkupsNode.PointStartInteractionEvent)
            vectorNodes["2"].SetNthControlPointPosition(1, 0.0, 4.0, 0.0)
            self.assertAlmostEqual(angleNodes[("0", "2")].GetAngleDegrees(), 180.0, delta=0.01)
            self.assertEqual(self.junctionAngleTableRows(tableNode)[("0", "2")], heldRow)
            vectorNodes["2"].InvokeEvent(slicer.vtkMRMLMarkupsNode.PointEndInteractionEvent)
            self.assertTableRow(self.junctionAngleTableRows(tableNode)[("0", "2")], (180.0, 180.0, 0.0, 0.0), 1)

            # A reset vector gives its pairs back exactly as computed; a pair stays marked while
            # its other vector is still moved.
            infoDisplay = slicer.util.infoDisplay
            slicer.util.infoDisplay = lambda *args, **keywordArguments: self.fail("No vector was selected")
            try:
                vectorNodes["2"].SetNthControlPointSelected(1, True)
                widget.onResetSelectedVector()
                rows = self.junctionAngleTableRows(tableNode)
                self.assertEqual(rows[("0", "2")], computedRows[("0", "2")])
                self.assertEqual(rows[("2", "3")]["Edited"], 1)
                vectorNodes["2"].SetNthControlPointSelected(1, False)
                vectorNodes["3"].SetNthControlPointSelected(1, True)
                widget.onResetSelectedVector()
            finally:
                slicer.util.infoDisplay = infoDisplay
            self.assertEqual(self.junctionAngleTableRows(tableNode), computedRows)
        finally:
            widget.cleanup()

    def test_VectorEditUpdatesOlderTable(self):
        """A table and angles from before the 'Edited' column follow a moved vector as far as they can."""
        widget = self.bifurcationAnnotationWidget(withTable=True)
        try:
            vectorNodes = self.vectorNodesByBranchGroupId(widget)
            angleNodes = self.angleNodesByBranchGroupIdPair(widget)
            tableNode = widget.junctionAnglesTableNode(angleNodes[("0", "2")].GetAttribute("OutputSetId"))
            # What an older version left: no edited mark, no reference system and no first
            # plane angles on the angles.
            tableNode.GetTable().RemoveColumnByName("Edited")
            for angleNode in angleNodes.values():
                for attribute in ("BifurcationNormal", "BifurcationUpNormal", "GeneratedInPlaneAngleDegrees",
                                  "GeneratedBranch1OutOfPlaneAngleDegrees", "GeneratedBranch2OutOfPlaneAngleDegrees"):
                    angleNode.RemoveAttribute(attribute)
            computedRows = self.junctionAngleTableRows(tableNode)

            vectorNodes["2"].SetNthControlPointPosition(1, 4.0, 0.0, 0.0)
            rows = self.junctionAngleTableRows(tableNode)
            # The angle is measured again; with no plane to measure against, the plane angles are left empty.
            self.assertTableRow(rows[("0", "2")], (90.0, None, None, None), 1)
            self.assertTableRow(rows[("0", "3")], (140.0, 140.0, 0.0, 0.0), 0)

            vectorNodes["2"].SetNthControlPointSelected(1, True)
            widget.onResetSelectedVector()
            rows = self.junctionAngleTableRows(tableNode)
            for pair, row in computedRows.items():
                row["Edited"] = 0
                self.assertEqual(rows[pair], row)
        finally:
            widget.cleanup()

    def test_PlaneAnglesOfATiltedJunction(self):
        """The plane angles measured again from a vector are the ones VMTK measures."""
        vesselRadius = 3.0
        junctionPosition = [0.0, 0.0, 0.0]
        inletPosition = [0.0, -40.0, 0.0]
        tilted = self.branchDirection(-40.0)
        tilted = [component * math.cos(math.radians(35.0)) for component in tilted[:2]] + [math.sin(math.radians(35.0))]
        childEndPositions = [[component * 40.0 for component in direction]
                             for direction in (self.branchDirection(30.0), tilted)]
        surfacePolyData = self.createTubeSurface(
            [(inletPosition, junctionPosition, vesselRadius)]
            + [(junctionPosition, childEndPosition, vesselRadius) for childEndPosition in childEndPositions])
        import ExtractCenterline
        extractCenterlineLogic = ExtractCenterline.ExtractCenterlineLogic()
        endPointsMarkupsNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsFiducialNode", "Endpoints")
        for position in [inletPosition] + childEndPositions:
            endPointsMarkupsNode.AddControlPoint(vtk.vtkVector3d(position))
        endPointsMarkupsNode.SetNthControlPointSelected(0, False)
        preprocessedPolyData = extractCenterlineLogic.preprocess(surfacePolyData, 8000, 4.0, False)
        centerlinePolyData = extractCenterlineLogic.extractCenterline(preprocessedPolyData,
                                                                      endPointsMarkupsNode, 1.0)[0]
        logic = CenterlineJunctionAnglesLogic()
        logic.splitCenterlines(centerlinePolyData)
        bifurcations = logic.computeBifurcationVectors()
        self.assertEqual(len(bifurcations), 1)
        outOfPlaneAngles = []
        for branch in bifurcations[0]["branches"].values():
            inPlaneAngle, outOfPlaneAngle = logic.branchPlaneAngles(
                branch["outwardDirection"], bifurcations[0]["normal"], bifurcations[0]["upNormal"])
            self.assertAlmostEqual(inPlaneAngle, branch["inPlaneAngleDegrees"], places=6)
            self.assertAlmostEqual(outOfPlaneAngle, branch["outOfPlaneAngleDegrees"], places=6)
            outOfPlaneAngles.append(abs(outOfPlaneAngle))
        # The junction is not flat, so the out-of-plane angles are compared on more than zeros.
        self.assertGreater(max(outOfPlaneAngles), 5.0)

    def test_VectorDrivesAngle(self):
        """Dragging a branch vector must move every angle measured from that branch."""
        widget = self.bifurcationAnnotationWidget()
        try:
            vectorNodes = self.vectorNodesByBranchGroupId(widget)
            angleNodes = self.angleNodesByBranchGroupIdPair(widget)
            self.assertEqual(set(vectorNodes), {"0", "2", "3"})
            self.assertEqual(set(angleNodes), {("0", "2"), ("0", "3"), ("2", "3")})
            self.assertAlmostEqual(angleNodes[("0", "2")].GetAngleDegrees(), 150.0, delta=0.01)

            # Branch 2 leaves the junction at its tip, so point 1 is its outward end.
            self.assertEqual(vectorNodes["2"].GetAttribute("OutwardPointIndex"), "1")
            self.assertEqual(vectorNodes["0"].GetAttribute("OutwardPointIndex"), "0")
            vectorNodes["2"].SetNthControlPointPosition(1, 4.0, 0.0, 0.0)

            # Branch 2 now runs along +R: 90 degrees from the parent, 130 from branch 3.
            self.assertAlmostEqual(angleNodes[("0", "2")].GetAngleDegrees(), 90.0, delta=0.01)
            self.assertAlmostEqual(angleNodes[("2", "3")].GetAngleDegrees(), 130.0, delta=0.01)
            # The pair that does not contain branch 2 must not have moved.
            self.assertAlmostEqual(angleNodes[("0", "3")].GetAngleDegrees(), 140.0, delta=0.01)
            for pair in (("0", "2"), ("2", "3")):
                self.assertAlmostEqual(float(angleNodes[pair].GetAttribute("AngleDegrees")),
                                       angleNodes[pair].GetAngleDegrees())
            # The vertex of an angle stays at the bifurcation reference system origin.
            for angleNode in angleNodes.values():
                for coordinate in angleNode.GetNthControlPointPositionWorld(1):
                    self.assertAlmostEqual(coordinate, 0.0)
        finally:
            widget.cleanup()

    def test_ResetSelectedVector(self):
        """Reset restores a vector and its angles, and asks for a selection when there is none."""
        widget = self.bifurcationAnnotationWidget()
        try:
            requests = []
            infoDisplay = slicer.util.infoDisplay
            slicer.util.infoDisplay = lambda text, *args, **keywordArguments: requests.append(text)
            try:
                widget.onResetSelectedVector()
                self.assertEqual(len(requests), 1)

                vectorNode = self.vectorNodesByBranchGroupId(widget)["2"]
                angleNode = self.angleNodesByBranchGroupIdPair(widget)[("0", "2")]
                generatedPositions = [float(value) for value
                                      in vectorNode.GetAttribute("GeneratedControlPointPositions").split()]
                self.assertEqual(len(generatedPositions), 6)
                vectorNode.SetNthControlPointSelected(1, True)
                vectorNode.SetNthControlPointPosition(1, 4.0, 0.0, 0.0)
                self.assertAlmostEqual(angleNode.GetAngleDegrees(), 90.0, delta=0.01)

                widget.onResetSelectedVector()
                self.assertEqual(len(requests), 1)
                for pointIndex in range(2):
                    position = vectorNode.GetNthControlPointPositionWorld(pointIndex)
                    for actual, expected in zip(position, generatedPositions[3 * pointIndex:3 * pointIndex + 3]):
                        self.assertAlmostEqual(actual, expected)
                self.assertAlmostEqual(angleNode.GetAngleDegrees(),
                                       float(angleNode.GetAttribute("GeneratedAngleDegrees")), delta=0.01)
            finally:
                slicer.util.infoDisplay = infoDisplay
        finally:
            widget.cleanup()

    def test_ResetLastMovedVector(self):
        """Reset puts back the vector moved or selected last, so a dragged vector needs no selecting."""
        widget = self.bifurcationAnnotationWidget()
        try:
            requests = []
            infoDisplay = slicer.util.infoDisplay
            slicer.util.infoDisplay = lambda text, *args, **keywordArguments: requests.append(text)
            try:
                vectorNodes = self.vectorNodesByBranchGroupId(widget)

                def moved(branch):
                    return widget.vectorMoved(vectorNodes[branch])

                # A drag as a person makes one, held, moved and let go, then another vector moved.
                vectorNodes["2"].InvokeEvent(slicer.vtkMRMLMarkupsNode.PointStartInteractionEvent)
                vectorNodes["2"].SetNthControlPointPosition(1, 4.0, 0.0, 0.0)
                vectorNodes["2"].InvokeEvent(slicer.vtkMRMLMarkupsNode.PointEndInteractionEvent)
                vectorNodes["3"].SetNthControlPointPosition(1, 0.0, 4.0, 0.0)
                self.assertFalse([node for node in vectorNodes.values()
                                  if any(node.GetNthControlPointSelected(index) for index in range(2))])
                widget.onResetSelectedVector()
                self.assertEqual(requests, [])
                self.assertFalse(moved("3"))
                self.assertTrue(moved("2"))

                # A vector that has been put back is not chosen again, and no other is chosen instead.
                widget.onResetSelectedVector()
                self.assertEqual(len(requests), 1)
                self.assertTrue(moved("2"))

                # Selecting a handle makes its vector the one to reset, even after another was moved.
                vectorNodes["3"].SetNthControlPointPosition(1, 0.0, 4.0, 0.0)
                vectorNodes["2"].SetNthControlPointSelected(1, True)
                widget.onResetSelectedVector()
                self.assertFalse(moved("2"))
                self.assertTrue(moved("3"))
            finally:
                slicer.util.infoDisplay = infoDisplay
        finally:
            widget.cleanup()

    def test_AngleLocksFollowVectors(self):
        """Angles are locked as a whole while the vectors are shown, and point by point while they are hidden.

        Point by point, the label of an angle can be hovered where Slicer can pick labels;
        Slicer 5.12 cannot, so there the angles stay locked as a whole.
        """
        widget = self.bifurcationAnnotationWidget()
        try:
            angleNodes = list(self.angleNodesByBranchGroupIdPair(widget).values())

            def positions():
                return {node.GetID(): [tuple(node.GetNthControlPointPositionWorld(index)) for index in range(3)]
                        for node in angleNodes}

            def assertLocks(nodeLocked):
                for node in angleNodes:
                    self.assertEqual(bool(node.GetLocked()), nodeLocked, node.GetName())
                    self.assertTrue(node.GetFixedNumberOfControlPoints(), node.GetName())
                    self.assertTrue(all(node.GetNthControlPointLocked(index) for index in range(3)), node.GetName())

            def lockAsAnEarlierVersionDid():
                for node in angleNodes:
                    node.SetFixedNumberOfControlPoints(False)
                    for index in range(3):
                        node.SetNthControlPointLocked(index, False)
                    node.SetLocked(True)

            computedPositions = positions()
            hiddenVectorsNodeLocked = not widget.labelInteractionAvailable
            assertLocks(True)
            widget.ui.showVectors.checked = False
            assertLocks(hiddenVectorsNodeLocked)
            widget.ui.showVectors.checked = True
            assertLocks(True)

            # Angles locked as a whole by an earlier version are brought into line when the
            # module is entered, and when a scene has been loaded.
            widget.ui.showVectors.checked = False
            lockAsAnEarlierVersionDid()
            widget.enter()
            assertLocks(hiddenVectorsNodeLocked)
            lockAsAnEarlierVersionDid()
            slicer.mrmlScene.StartState(slicer.mrmlScene.BatchProcessState)
            slicer.mrmlScene.EndState(slicer.mrmlScene.BatchProcessState)
            assertLocks(hiddenVectorsNodeLocked)
            # Locking moves nothing.
            self.assertEqual(positions(), computedPositions)

            # A point whose position is cleared, as the context menu of a point can do although
            # it is locked, is put back where it was.
            angleNodes[0].UnsetNthControlPointPosition(0)
            self.assertEqual(angleNodes[0].GetNthControlPointPositionStatus(0), slicer.vtkMRMLMarkupsNode.PositionDefined)
            self.assertEqual(positions(), computedPositions)
        finally:
            widget.ui.showVectors.checked = True
            widget.cleanup()

    def test_AngleList(self):
        """Angles added to the angle list from their right-click menus can be shown on their own.

        The list composes with the other display options, so a listed angle below the minimum
        angle stays hidden, and it leaves the vectors alone.
        """
        widget = self.bifurcationAnnotationWidget()
        messages = []
        showStatusMessage = slicer.util.showStatusMessage
        slicer.util.showStatusMessage = lambda message, duration=0: messages.append(message)
        scriptedPlugin = slicer.qSlicerSubjectHierarchyScriptedPlugin(None)
        try:
            self.assertTrue(scriptedPlugin.setPythonSource(CenterlineJunctionAnglesSubjectHierarchyPlugin.filePath))
            plugin = scriptedPlugin.self()
            plugin.widget = widget
            shNode = slicer.vtkMRMLSubjectHierarchyNode.GetSubjectHierarchyNode(slicer.mrmlScene)
            angleNodes = sorted(self.angleNodesByBranchGroupIdPair(widget).values(), key=lambda node: node.GetAngleDegrees())
            self.assertEqual(len(angleNodes), 3)
            smallest, middle, largest = angleNodes
            vectorNodes = list(self.vectorNodesByBranchGroupId(widget).values())

            def visibleAngles():
                return {node.GetName() for node in angleNodes if node.GetDisplayNode().GetVisibility()}

            def names(*nodes):
                return {node.GetName() for node in nodes}

            def menu(menuName, node):
                """The actions the plugin shows in a menu of the node, by name."""
                itemId = shNode.GetItemByDataNode(node)
                if menuName == "view":
                    plugin.showViewContextMenuActionsForItem(itemId, {})
                    actions = plugin.viewContextMenuActions()
                else:
                    plugin.showContextMenuActionsForItem(itemId)
                    actions = plugin.itemContextMenuActions()
                return {action.objectName: action for action in actions if action.visible}

            allAngles = names(*angleNodes)
            self.assertEqual(visibleAngles(), allAngles)
            self.assertEqual(widget.ui.angleListCountLabel.text, "No angles")
            self.assertFalse(widget.ui.showOnlyAngleListButton.enabled)
            self.assertFalse(widget.ui.showAllAnglesButton.enabled)
            self.assertFalse(widget.ui.clearAngleListButton.enabled)
            # A vector is not an angle, so its menus offer nothing.
            self.assertEqual(menu("view", vectorNodes[0]), {})
            self.assertEqual(menu("item", vectorNodes[0]), {})

            # An angle is added from its menu in a view or from its item in the Data module.
            self.assertEqual(set(menu("view", largest)), {"AddToAngleListAction", "HideAngleAction"})
            menu("view", largest)["AddToAngleListAction"].trigger()
            self.assertEqual(largest.GetAttribute(angleListAttributeName), "1")
            self.assertIn(largest.GetName(), messages[-1])
            self.assertIn("(1 in list)", messages[-1])
            self.assertEqual(widget.ui.angleListCountLabel.text, "1 angle")
            self.assertEqual(set(menu("item", largest)), {"RemoveFromAngleListAction", "HideAngleAction"})
            menu("item", smallest)["AddToAngleListAction"].trigger()
            self.assertEqual(widget.ui.angleListCountLabel.text, "2 angles")
            # Listing an angle hides nothing by itself.
            self.assertEqual(visibleAngles(), allAngles)

            widget.ui.showOnlyAngleListButton.click()
            self.assertEqual(widget._parameterNode.GetParameter("ShowOnlyAngleList"), "1")
            self.assertEqual(visibleAngles(), names(smallest, largest))
            self.assertTrue(all(node.GetDisplayNode().GetVisibility() for node in vectorNodes))
            self.assertEqual(widget.ui.angleListCountLabel.text, "2 angles, only these shown")
            self.assertFalse(widget.ui.showOnlyAngleListButton.enabled)
            self.assertTrue(widget.ui.showAllAnglesButton.enabled)
            # The minimum angle still applies to a listed angle.
            widget.filterJunctionAngleAnnotations((smallest.GetAngleDegrees() + middle.GetAngleDegrees()) / 2.0)
            self.assertEqual(visibleAngles(), names(largest))
            widget.filterJunctionAngleAnnotations(0.0)
            self.assertEqual(visibleAngles(), names(smallest, largest))
            # An angle taken out of the list while only the list is shown is hidden at once.
            menu("view", smallest)["RemoveFromAngleListAction"].trigger()
            self.assertIsNone(smallest.GetAttribute(angleListAttributeName))
            self.assertIn(smallest.GetName(), messages[-1])
            self.assertIn("(1 in list)", messages[-1])
            self.assertEqual(visibleAngles(), names(largest))
            widget.ui.showAllAnglesButton.click()
            self.assertEqual(widget._parameterNode.GetParameter("ShowOnlyAngleList"), "0")
            self.assertEqual(visibleAngles(), allAngles)
            # Taking the last angle out while only the list is shown shows every angle, not none.
            widget.ui.showOnlyAngleListButton.click()
            menu("item", largest)["RemoveFromAngleListAction"].trigger()
            self.assertEqual(widget._parameterNode.GetParameter("ShowOnlyAngleList"), "0")
            self.assertEqual(visibleAngles(), allAngles)

            for node in (smallest, middle):
                menu("view", node)["AddToAngleListAction"].trigger()
            widget.ui.showOnlyAngleListButton.click()
            self.assertEqual(visibleAngles(), names(smallest, middle))
            # The panel follows the parameter node, which is saved with the scene.
            widget._parameterNode.SetParameter("ShowOnlyAngleList", "0")
            self.assertTrue(widget.ui.showOnlyAngleListButton.enabled)
            widget._parameterNode.SetParameter("ShowOnlyAngleList", "1")
            self.assertFalse(widget.ui.showOnlyAngleListButton.enabled)
            widget.ui.clearAngleListButton.click()
            self.assertEqual(widget.ui.angleListCountLabel.text, "No angles")
            self.assertEqual(widget._parameterNode.GetParameter("ShowOnlyAngleList"), "0")
            self.assertEqual(visibleAngles(), allAngles)
            self.assertTrue(all(node.GetAttribute(angleListAttributeName) is None for node in angleNodes))

            # A listed angle that is deleted leaves the count.
            menu("view", largest)["AddToAngleListAction"].trigger()
            self.assertEqual(widget.ui.angleListCountLabel.text, "1 angle")
            slicer.mrmlScene.RemoveNode(largest)
            self.assertEqual(widget.ui.angleListCountLabel.text, "No angles")

            # Registering the plugin again leaves one plugin of its name.
            registerSubjectHierarchyPlugin()
            registerSubjectHierarchyPlugin()
            pluginHandler = slicer.qSlicerSubjectHierarchyPluginHandler.instance()
            self.assertEqual(sum(1 for registered in pluginHandler.allPlugins()
                                 if registered.name == subjectHierarchyPluginName), 1)
        finally:
            slicer.util.showStatusMessage = showStatusMessage
            if widget._parameterNode:
                widget._parameterNode.SetParameter("ShowOnlyAngleList", "0")
            widget.cleanup()

    def test_HiddenAngles(self):
        """An angle hidden from its right-click menus or its eye icon stays hidden whatever the
        display options say, until it is shown again, and the table and the vectors are unaffected."""
        widget = self.bifurcationAnnotationWidget(withTable=True)
        messages = []
        showStatusMessage = slicer.util.showStatusMessage
        slicer.util.showStatusMessage = lambda message, duration=0: messages.append(message)
        scriptedPlugin = slicer.qSlicerSubjectHierarchyScriptedPlugin(None)
        try:
            self.assertTrue(scriptedPlugin.setPythonSource(CenterlineJunctionAnglesSubjectHierarchyPlugin.filePath))
            plugin = scriptedPlugin.self()
            plugin.widget = widget
            shNode = slicer.vtkMRMLSubjectHierarchyNode.GetSubjectHierarchyNode(slicer.mrmlScene)
            pluginHandler = slicer.qSlicerSubjectHierarchyPluginHandler.instance()
            # Compute draws the annotations as the display options say, which starts following them.
            widget.applyDisplayControls()
            angleNodes = sorted(self.angleNodesByBranchGroupIdPair(widget).values(), key=lambda node: node.GetAngleDegrees())
            self.assertEqual(len(angleNodes), 3)
            smallest, middle, largest = angleNodes
            vectorNodeByBranch = self.vectorNodesByBranchGroupId(widget)
            vectorNodes = list(vectorNodeByBranch.values())
            tableNode = slicer.util.getNodesByClass("vtkMRMLTableNode")[0]
            tableRows = self.junctionAngleTableRows(tableNode)

            def visibleAngles():
                return {node.GetName() for node in angleNodes if node.GetDisplayNode().GetVisibility()}

            def names(*nodes):
                return {node.GetName() for node in nodes}

            def menu(menuName, node):
                """The actions the plugin shows in a menu of the node, by name."""
                itemId = shNode.GetItemByDataNode(node)
                if menuName == "view":
                    plugin.showViewContextMenuActionsForItem(itemId, {})
                    actions = plugin.viewContextMenuActions()
                else:
                    plugin.showContextMenuActionsForItem(itemId)
                    actions = plugin.itemContextMenuActions()
                return {action.objectName: action for action in actions if action.visible}

            def setEye(node, visible):
                """Click the eye icon of a node in the Data module."""
                itemId = shNode.GetItemByDataNode(node)
                pluginHandler.getOwnerPluginForSubjectHierarchyItem(itemId).setDisplayVisibility(itemId, visible)

            allAngles = names(*angleNodes)
            self.assertEqual(visibleAngles(), allAngles)
            self.assertEqual(widget.ui.hiddenAngleCountLabel.text, "No angles")
            self.assertFalse(widget.ui.unhideAllAnglesButton.enabled)
            # A vector is not an angle, so its menus offer nothing.
            self.assertEqual(menu("view", vectorNodes[0]), {})
            self.assertEqual(menu("item", vectorNodes[0]), {})

            # An angle hidden from its menu in a view is no longer drawn, and the panel counts it.
            self.assertEqual(set(menu("view", largest)), {"AddToAngleListAction", "HideAngleAction"})
            menu("view", largest)["HideAngleAction"].trigger()
            self.assertEqual(largest.GetAttribute(hiddenAngleAttributeName), "1")
            self.assertEqual(visibleAngles(), names(smallest, middle))
            self.assertIn(largest.GetName(), messages[-1])
            self.assertIn("(1 hidden)", messages[-1])
            self.assertEqual(widget.ui.hiddenAngleCountLabel.text, "1 angle")
            self.assertTrue(widget.ui.unhideAllAnglesButton.enabled)
            # It is shown again from its item in the Data module, which offers Show angle instead.
            self.assertEqual(set(menu("item", largest)), {"AddToAngleListAction", "ShowAngleAction"})

            # The other display options do not bring it back.
            for control in ("showParentChild", "showAnnotations", "showVectors"):
                getattr(widget.ui, control).checked = False
                getattr(widget.ui, control).checked = True
            widget.filterJunctionAngleAnnotations(0.0)
            widget.onShowAllAngles()
            self.assertEqual(visibleAngles(), names(smallest, middle))
            # A listed angle stays hidden, even while only the list is shown.
            menu("item", largest)["AddToAngleListAction"].trigger()
            menu("item", middle)["AddToAngleListAction"].trigger()
            widget.ui.showOnlyAngleListButton.click()
            self.assertEqual(visibleAngles(), names(middle))
            widget.ui.clearAngleListButton.click()
            self.assertEqual(visibleAngles(), names(smallest, middle))
            # Hiding changes only the display.
            self.assertTrue(all(node.GetDisplayNode().GetVisibility() for node in vectorNodes))
            self.assertEqual(self.junctionAngleTableRows(tableNode), tableRows)

            # Show angle draws it again, and the panel no longer counts it.
            menu("item", largest)["ShowAngleAction"].trigger()
            self.assertIsNone(largest.GetAttribute(hiddenAngleAttributeName))
            self.assertEqual(visibleAngles(), allAngles)
            self.assertIn(largest.GetName(), messages[-1])
            self.assertIn("shown again (0 hidden)", messages[-1])
            self.assertEqual(widget.ui.hiddenAngleCountLabel.text, "No angles")
            self.assertFalse(widget.ui.unhideAllAnglesButton.enabled)
            # An angle shown again is drawn only where the other options show it, and the status bar says so.
            menu("view", smallest)["HideAngleAction"].trigger()
            widget.filterJunctionAngleAnnotations((smallest.GetAngleDegrees() + middle.GetAngleDegrees()) / 2.0)
            menu("item", smallest)["ShowAngleAction"].trigger()
            self.assertIsNone(smallest.GetAttribute(hiddenAngleAttributeName))
            self.assertEqual(visibleAngles(), names(middle, largest))
            self.assertIn("other display options still hide it", messages[-1])

            # Closing the eye icon of an angle hides it as Hide angle does, so the display options
            # do not draw it again, and opening the eye shows it again.
            setEye(middle, 0)
            self.assertEqual(middle.GetAttribute(hiddenAngleAttributeName), "1")
            self.assertIn(middle.GetName(), messages[-1])
            self.assertIn("(1 hidden)", messages[-1])
            self.assertEqual(widget.ui.hiddenAngleCountLabel.text, "1 angle")
            widget.ui.showVectors.checked = False
            widget.ui.showVectors.checked = True
            self.assertEqual(visibleAngles(), names(largest))
            setEye(middle, 1)
            self.assertIsNone(middle.GetAttribute(hiddenAngleAttributeName))
            self.assertEqual(widget.ui.hiddenAngleCountLabel.text, "No angles")
            self.assertEqual(visibleAngles(), names(middle, largest))
            # Other changes of the display of an angle are not taken for the eye: the smallest angle,
            # hidden by the minimum angle, is recolored by a dragged vector and is not marked hidden.
            colorBeforeDrag = smallest.GetDisplayNode().GetColor()
            vectorNodeByBranch["2"].SetNthControlPointPosition(1, 4.0, 0.0, 0.0)
            self.assertNotEqual(smallest.GetDisplayNode().GetColor(), colorBeforeDrag)
            self.assertFalse(smallest.GetDisplayNode().GetVisibility())
            self.assertIsNone(smallest.GetAttribute(hiddenAngleAttributeName))
            self.assertEqual(widget.ui.hiddenAngleCountLabel.text, "No angles")

            # Unhide all shows every hidden angle again.
            widget.filterJunctionAngleAnnotations(0.0)
            menu("view", smallest)["HideAngleAction"].trigger()
            setEye(largest, 0)
            self.assertEqual(widget.ui.hiddenAngleCountLabel.text, "2 angles")
            widget.ui.unhideAllAnglesButton.click()
            self.assertEqual(visibleAngles(), allAngles)
            self.assertEqual(messages[-1], "2 angles unhidden.")
            self.assertTrue(all(node.GetAttribute(hiddenAngleAttributeName) is None for node in angleNodes))
            self.assertEqual(widget.ui.hiddenAngleCountLabel.text, "No angles")
            self.assertFalse(widget.ui.unhideAllAnglesButton.enabled)

            # A hidden angle that is deleted leaves the count.
            menu("view", middle)["HideAngleAction"].trigger()
            self.assertEqual(widget.ui.hiddenAngleCountLabel.text, "1 angle")
            slicer.mrmlScene.RemoveNode(middle)
            self.assertEqual(widget.ui.hiddenAngleCountLabel.text, "No angles")
            angleNodes.remove(middle)

            # An angle of an older output is hidden and shown as asked, outside the count.
            widget.releaseVectorObservations()
            widget._parameterNode.SetParameter("ActiveOutputSetId", "Hidden angles test output")
            widget._createJunctionAngleGroupComponents(widget.logic.processJunctionAngles(),
                                                       widget.logic._bifurcationVectors,
                                                       widget._createSubjectHierarchyFolderNode("Next output"),
                                                       "Hidden angles test output")
            widget.applyDisplayControls()
            menu("item", largest)["HideAngleAction"].trigger()
            self.assertFalse(largest.GetDisplayNode().GetVisibility())
            self.assertEqual(widget.ui.hiddenAngleCountLabel.text, "No angles")
            menu("item", largest)["ShowAngleAction"].trigger()
            self.assertTrue(largest.GetDisplayNode().GetVisibility())
            # Its eye icon is not followed, so an older angle drawn again is offered Hide angle.
            menu("item", largest)["HideAngleAction"].trigger()
            setEye(largest, 1)
            self.assertEqual(set(menu("item", largest)), {"AddToAngleListAction", "HideAngleAction"})
        finally:
            slicer.util.showStatusMessage = showStatusMessage
            if widget._parameterNode:
                widget._parameterNode.SetParameter("ShowOnlyAngleList", "0")
                widget._parameterNode.SetParameter("ActiveOutputSetId", "")
            widget.cleanup()

    def test_SnapToCenterline(self):
        """A dragged vector endpoint is held on its own branch, within the reach of the snap."""
        # Branch 2 runs along +A through the junction. Branch 3 is laid right next to the
        # position dragged to below, so a snap that searched the whole tree would take it.
        branch2Polyline = [[0.0, float(index) - 5.0, 0.0] for index in range(11)]
        branch3Polyline = [[5.9, 2.0, 3.0 + 0.5 * index] for index in range(-4, 5)]
        widget = self.bifurcationAnnotationWidget(
            branchPolylines={0: [[0.0, -9.0, 0.0], [0.0, 0.0, 0.0]], 2: branch2Polyline, 3: branch3Polyline})
        try:
            vectorNode = self.vectorNodesByBranchGroupId(widget)["2"]
            self.assertEqual(float(vectorNode.GetAttribute("GeneratedVectorLength")), 4.0)
            untouched = list(vectorNode.GetNthControlPointPositionWorld(0))
            vectorNode.GetDisplayNode().SetActiveComponent(
                slicer.vtkMRMLMarkupsDisplayNode.ComponentControlPoint, 1)
            widget.ui.snapToCenterline.checked = True

            # 6.7 mm from branch 2 and 0.1 mm from branch 3: it must land on branch 2.
            vectorNode.SetNthControlPointPosition(1, 6.0, 2.0, 3.0)
            snapped = list(vectorNode.GetNthControlPointPositionWorld(1))
            self.assertAlmostEqual(snapped[0], 0.0)
            self.assertAlmostEqual(snapped[1], 2.0)
            self.assertAlmostEqual(snapped[2], 0.0)
            # The end that was not dragged must not have moved.
            for actual, expected in zip(vectorNode.GetNthControlPointPositionWorld(0), untouched):
                self.assertAlmostEqual(actual, expected)
            # The angles of the branch follow the snapped direction: +A from the junction
            # is straight on from the parent branch.
            angleNode = self.angleNodesByBranchGroupIdPair(widget)[("0", "2")]
            self.assertAlmostEqual(angleNode.GetAngleDegrees(), 180.0, delta=0.01)

            # A miss larger than the reach of the snap is deliberate and is left alone.
            outOfReach = maximumSnapDistanceInVectorLengths * 4.0 + 10.0
            vectorNode.SetNthControlPointPosition(1, outOfReach, 2.0, 0.0)
            for actual, expected in zip(vectorNode.GetNthControlPointPositionWorld(1), (outOfReach, 2.0, 0.0)):
                self.assertAlmostEqual(actual, expected)

            # With snapping off the endpoint stays where it was put, in reach or not.
            widget.ui.snapToCenterline.checked = False
            vectorNode.SetNthControlPointPosition(1, 6.0, 2.0, 3.0)
            for actual, expected in zip(vectorNode.GetNthControlPointPositionWorld(1), (6.0, 2.0, 3.0)):
                self.assertAlmostEqual(actual, expected)

            # A vector that carries no branch centerline is left alone.
            widget.ui.snapToCenterline.checked = True
            vectorNode.SetAttribute("BranchCenterlinePositions", "")
            vectorNode.SetNthControlPointPosition(1, 1.0, 1.0, 4.0)
            for actual, expected in zip(vectorNode.GetNthControlPointPositionWorld(1), (1.0, 1.0, 4.0)):
                self.assertAlmostEqual(actual, expected)
        finally:
            widget.cleanup()

    def test_SnapAlongSight(self):
        """Aiming picks the part of a branch under the cursor, not the part nearest in space."""
        # A branch that runs away from the camera at x = 2 and then crosses to the line of
        # sight far away, with the viewer looking along +S from the handle at the origin.
        polyline = [[2.0, 0.0, 0.0], [2.0, 0.0, 30.0], [0.0, 0.0, 30.0]]
        handle = [0.0, 0.0, 0.0]
        sightDirection = [0.0, 0.0, 1.0]

        # Nearest in space is the near limb, 2 mm to the side of where the user is pointing.
        inSpace, distance = CenterlineJunctionAnglesWidget.closestPositionOnPolyline(polyline, handle)
        self.assertAlmostEqual(distance, 2.0)
        self.assertAlmostEqual(inSpace[0], 2.0)

        # Along the line of sight it is the far limb, which is the one under the cursor.
        alongSight, offset = CenterlineJunctionAnglesWidget.closestPositionAlongSight(
            polyline, handle, sightDirection)
        self.assertAlmostEqual(offset, 0.0)
        self.assertAlmostEqual(alongSight[0], 0.0)
        self.assertAlmostEqual(alongSight[2], 30.0)

        # A branch lying along the line of sight is aimed at everywhere, so the near end wins.
        alongSight, offset = CenterlineJunctionAnglesWidget.closestPositionAlongSight(
            [[0.0, 0.0, 5.0], [0.0, 0.0, 50.0]], handle, sightDirection)
        self.assertAlmostEqual(offset, 0.0)
        self.assertAlmostEqual(alongSight[2], 5.0)

        self.assertEqual(CenterlineJunctionAnglesWidget.closestPositionAlongSight(
            [[0.0, 0.0, 0.0]], handle, sightDirection), (None, None))
        self.assertEqual(CenterlineJunctionAnglesWidget.closestPositionOnPolyline([[0.0, 0.0, 0.0]], handle),
                         (None, None))

    @staticmethod
    def centerlineModel(lines, name="Centerline"):
        """A centerline model of polylines, one cell each, as Extract Centerline makes them."""
        points = vtk.vtkPoints()
        cells = vtk.vtkCellArray()
        for line in lines:
            cells.InsertNextCell(len(line))
            for position in line:
                cells.InsertCellPoint(points.InsertNextPoint(position))
        polyData = vtk.vtkPolyData()
        polyData.SetPoints(points)
        polyData.SetLines(cells)
        modelNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", name)
        modelNode.SetAndObservePolyData(polyData)
        modelNode.CreateDefaultDisplayNodes()
        return modelNode

    @staticmethod
    def forkedCenterline():
        """A trunk along +A to the origin, forking into a left branch along (-1, 1, 0) and a right
        one along (1, 1, 0), 20 mm long, as two lines from the root that share the trunk."""
        trunk = [[0.0, float(y), 0.0] for y in range(-20, 0)]
        left = [[-float(t), float(t), 0.0] for t in range(0, 21)]
        right = [[float(t), float(t), 0.0] for t in range(0, 21)]
        return CenterlineJunctionAnglesTest.centerlineModel([trunk + left, trunk + right])

    def placeManualAngle(self, widget, clicks):
        """Place a manual angle with four clicks as Slicer's place mode does: each click defines a
        point of the vector being placed, and place mode is left once that vector has both."""
        interactionNode = slicer.app.applicationLogic().GetInteractionNode()
        selectionNode = slicer.app.applicationLogic().GetSelectionNode()
        widget.ui.addManualAngleButton.click()
        self.assertTrue(widget.ui.addManualAngleButton.checked)
        for vectorIndex in range(2):
            self.assertEqual(interactionNode.GetCurrentInteractionMode(), interactionNode.Place)
            self.assertFalse(interactionNode.GetPlaceModePersistence())
            vectorNode = slicer.mrmlScene.GetNodeByID(selectionNode.GetActivePlaceNodeID())
            self.assertEqual(vectorNode.GetAttribute("ManualVectorIndex"), str(vectorIndex + 1))
            for click in clicks[2 * vectorIndex:2 * vectorIndex + 2]:
                vectorNode.AddControlPoint(vtk.vtkVector3d(click))
            interactionNode.SwitchToViewTransformMode()
            slicer.app.processEvents()
        self.assertFalse(widget.ui.addManualAngleButton.checked)
        angleNodes = [node for node in slicer.util.getNodesByClass("vtkMRMLMarkupsAngleNode")
                      if node.GetAttribute(manualAngleAttributeName) == "1"]
        return max(angleNodes, key=lambda node: int(node.GetAttribute("ManualAngleNumber")))

    def assertPosition(self, actual, expected, places=6):
        for actualCoordinate, expectedCoordinate in zip(actual, expected):
            self.assertAlmostEqual(actualCoordinate, expectedCoordinate, places=places)

    def test_ManualAngle(self):
        """A manual angle is placed with four clicks that snap anywhere on the centerline, measured
        as drawn, written in the table, followed when its vectors are dragged, renamed with its
        vectors and its row, and deleted with them."""
        interactionNode = slicer.app.applicationLogic().GetInteractionNode()
        interactionNode.SetPlaceModePersistence(1)
        widget = CenterlineJunctionAnglesWidget()
        # Snapping is through space here; along the line of sight is test_ManualSnapAlongSight.
        widget.interactingSightDirection = lambda position: None
        plugin = slicer.qSlicerSubjectHierarchyScriptedPlugin(None)
        try:
            self.assertFalse(widget.ui.addManualAngleButton.enabled)
            centerlineNode = self.forkedCenterline()
            widget.ui.inputSelector.setCurrentNode(centerlineNode)
            self.assertTrue(widget.ui.addManualAngleButton.enabled)
            # The trunk and the step into the fork are in both lines, and are kept once.
            self.assertEqual(len(widget.centerlineSegments(centerlineNode)[0]), 20 + 20 + 20)
            widget.ui.snapToCenterline.checked = True
            # Every click is off the centerline. The first vector runs up the trunk, the second
            # out along the right branch, so the angle is 45 degrees.
            angleNode = self.placeManualAngle(widget, [[0.3, -10.0, 0.4], [0.2, -2.0, -0.3],
                                                       [5.0, 5.4, 0.0], [12.0, 12.6, 0.5]])
            self.assertEqual(angleNode.GetName(), "Manual angle 1")
            self.assertEqual(interactionNode.GetCurrentInteractionMode(), interactionNode.ViewTransform)
            self.assertTrue(interactionNode.GetPlaceModePersistence())
            vector1, vector2 = widget.manualVectorNodes(angleNode)
            self.assertEqual((vector1.GetName(), vector2.GetName()), ("Manual angle 1: vector 1", "Manual angle 1: vector 2"))
            snapped = [[0.0, -10.0, 0.0], [0.0, -2.0, 0.0], [5.2, 5.2, 0.0], [12.3, 12.3, 0.0]]
            for vectorNode, (start, end) in ((vector1, snapped[0:2]), (vector2, snapped[2:4])):
                self.assertPosition(vectorNode.GetNthControlPointPositionWorld(0), start)
                self.assertPosition(vectorNode.GetNthControlPointPositionWorld(1), end)
                self.assertTrue(vectorNode.GetFixedNumberOfControlPoints())
                self.assertFalse(vectorNode.GetLocked())
                self.assertPosition(vectorNode.GetDisplayNode().GetColor(), manualVectorColor, places=3)
            self.assertAlmostEqual(angleNode.GetAngleDegrees(), 45.0, places=6)
            self.assertAlmostEqual(float(angleNode.GetAttribute("AngleDegrees")), 45.0, places=6)
            # The arc is midway between the starts, its rays parallel to the vectors.
            self.assertPosition(angleNode.GetNthControlPointPositionWorld(1), [2.6, -2.4, 0.0])
            self.assertPosition(angleNode.GetNthControlPointPositionWorld(0), [2.6, 5.6, 0.0])
            self.assertPosition(angleNode.GetNthControlPointPositionWorld(2), [9.7, 4.7, 0.0])
            self.assertTrue(angleNode.GetLocked())

            # The table is made with the angle, since nothing has been computed, and is the active output.
            tableNodes = slicer.util.getNodesByClass("vtkMRMLTableNode")
            self.assertEqual(len(tableNodes), 1)
            tableNode = tableNodes[0]
            self.assertEqual(widget._parameterNode.GetParameter("ActiveOutputSetId"), tableNode.GetAttribute("OutputSetId"))
            for node in (angleNode, vector1, vector2):
                self.assertEqual(node.GetAttribute("OutputSetId"), tableNode.GetAttribute("OutputSetId"))
            table = tableNode.GetTable()
            self.assertEqual(table.GetNumberOfRows(), 1)
            self.assertEqual(table.GetColumnByName("ManualAngle").GetValue(0), 1)
            self.assertEqual(table.GetColumnByName("Name").GetValue(0), "Manual angle 1")
            self.assertAlmostEqual(table.GetValueByName(0, "AngleDegrees").ToDouble(), 45.0, places=6)
            self.assertEqual(table.GetValueByName(0, "BifurcationGroupId").ToInt(), -1)
            self.assertTrue(math.isnan(table.GetValueByName(0, "InPlaneAngleDegrees").ToDouble()))
            self.assertPosition(table.GetColumnByName("JunctionPosition").GetTuple3(0), [2.6, -2.4, 0.0])
            for columnName, position in zip(("Vector1Start", "Vector1End", "Vector2Start", "Vector2End"), snapped):
                self.assertPosition(table.GetColumnByName(columnName).GetTuple3(0), position)

            # A dragged end snaps to any branch, here the left one although the vector started on
            # the right, and the table follows once the handle is let go.
            vector2.GetDisplayNode().SetActiveComponent(slicer.vtkMRMLMarkupsDisplayNode.ComponentControlPoint, 1)
            vector2.InvokeEvent(slicer.vtkMRMLMarkupsNode.PointStartInteractionEvent)
            vector2.SetNthControlPointPosition(1, -15.0, 14.0, 0.3)
            self.assertPosition(vector2.GetNthControlPointPositionWorld(1), [-14.5, 14.5, 0.0])
            dragged = math.degrees(math.atan2(19.7, 9.3))
            self.assertAlmostEqual(angleNode.GetAngleDegrees(), dragged, places=6)
            self.assertAlmostEqual(table.GetValueByName(0, "AngleDegrees").ToDouble(), 45.0, places=6)
            vector2.InvokeEvent(slicer.vtkMRMLMarkupsNode.PointEndInteractionEvent)
            self.assertAlmostEqual(table.GetValueByName(0, "AngleDegrees").ToDouble(), dragged, places=6)
            self.assertPosition(table.GetColumnByName("Vector2End").GetTuple3(0), [-14.5, 14.5, 0.0])
            # However far from the centerline it is carried, a point snaps back to it.
            vector1.SetNthControlPointPosition(0, 0.0, -60.0, 30.0)
            self.assertPosition(vector1.GetNthControlPointPositionWorld(0), [0.0, -20.0, 0.0])
            # With snapping off a point stays where it is put.
            widget.ui.snapToCenterline.checked = False
            vector1.SetNthControlPointPosition(0, 1.0, -10.0, 0.0)
            self.assertPosition(vector1.GetNthControlPointPositionWorld(0), [1.0, -10.0, 0.0])
            self.assertPosition(table.GetColumnByName("Vector1Start").GetTuple3(0), [1.0, -10.0, 0.0])
            widget.ui.snapToCenterline.checked = True

            # Renaming the angle in the Data module renames its vectors and its row.
            angleNode.SetName("Right branch")
            self.assertEqual(vector2.GetName(), "Right branch: vector 2")
            self.assertEqual(table.GetColumnByName("Name").GetValue(0), "Right branch")

            # A second manual angle is numbered on, into the same table.
            secondNode = self.placeManualAngle(widget, [[0.0, -10.0, 0.0], [0.0, -2.0, 0.0],
                                                        [-5.0, 5.0, 0.0], [-12.0, 12.0, 0.0]])
            self.assertEqual(secondNode.GetName(), "Manual angle 2")
            self.assertAlmostEqual(secondNode.GetAngleDegrees(), 45.0, places=6)
            self.assertEqual(table.GetNumberOfRows(), 2)

            # Delete angle is in the menus of a manual angle's vectors; the angle's own menus have
            # Slicer's Delete. It deletes the angle, both vectors and the row, once the event that
            # asked for it is over: a view's menu is shown from inside the clicked markup's menu
            # event, and a node removed while that runs is freed under it.
            self.assertTrue(plugin.setPythonSource(CenterlineJunctionAnglesSubjectHierarchyPlugin.filePath))
            menuPlugin = plugin.self()
            menuPlugin.widget = widget
            shNode = slicer.vtkMRMLSubjectHierarchyNode.GetSubjectHierarchyNode(slicer.mrmlScene)
            menuPlugin.showContextMenuActionsForItem(shNode.GetItemByDataNode(secondNode))
            self.assertEqual({action.objectName for action in menuPlugin.itemContextMenuActions() if action.visible},
                             {"AddToAngleListAction", "HideAngleAction"})
            secondVectors = widget.manualVectorNodes(secondNode)
            menuPlugin.showViewContextMenuActionsForItem(shNode.GetItemByDataNode(secondVectors[1]), {})
            actions = {action.objectName: action for action in menuPlugin.viewContextMenuActions() if action.visible}
            self.assertEqual(set(actions), {"DeleteManualAngleAction"})
            actions["DeleteManualAngleAction"].trigger()
            for node in [secondNode] + secondVectors:
                self.assertIsNotNone(node.GetScene())
            deadline = time.time() + 2.0
            while secondNode.GetScene() is not None and time.time() < deadline:
                slicer.app.processEvents()
                time.sleep(0.01)
            slicer.app.processEvents()
            for node in [secondNode] + secondVectors:
                self.assertIsNone(node.GetScene())
            self.assertEqual(table.GetNumberOfRows(), 1)
            self.assertEqual(table.GetColumnByName("Name").GetValue(0), "Right branch")
            # The manual angles sit in a folder of their own.
            self.assertEqual(shNode.GetItemName(shNode.GetItemParent(shNode.GetItemByDataNode(angleNode))), "Manual angles")

            # A vector deleted on its own, as by Slicer's Delete in its menu, takes its angle, the
            # other vector and the row with it.
            thirdNode = self.placeManualAngle(widget, [[0.0, -10.0, 0.0], [0.0, -2.0, 0.0],
                                                       [-5.0, 5.0, 0.0], [-12.0, 12.0, 0.0]])
            thirdVectors = widget.manualVectorNodes(thirdNode)
            self.assertEqual(table.GetNumberOfRows(), 2)
            slicer.mrmlScene.RemoveNode(thirdVectors[0])
            slicer.app.processEvents()
            slicer.app.processEvents()
            for node in [thirdNode] + thirdVectors:
                self.assertIsNone(node.GetScene())
            self.assertEqual(table.GetNumberOfRows(), 1)

            # Deleting the angle some other way takes its vectors and its row with it.
            slicer.mrmlScene.RemoveNode(angleNode)
            slicer.app.processEvents()
            self.assertIsNone(vector1.GetScene())
            self.assertIsNone(vector2.GetScene())
            self.assertEqual(table.GetNumberOfRows(), 0)
            # With every manual angle gone, numbering starts again.
            self.assertEqual(widget.nextManualAngleNumber(), 1)
        finally:
            interactionNode.SetPlaceModePersistence(0)
            widget.cleanup()

    def test_ManualAngleCancel(self):
        """Leaving place mode before both vectors are placed, or clicking the button again, cancels
        the manual angle and leaves nothing behind."""
        interactionNode = slicer.app.applicationLogic().GetInteractionNode()
        selectionNode = slicer.app.applicationLogic().GetSelectionNode()
        widget = CenterlineJunctionAnglesWidget()
        messages = []
        infoDisplay = slicer.util.infoDisplay
        slicer.util.infoDisplay = lambda message, *args, **kwargs: messages.append(message)
        try:
            # Without a centerline there is nothing to snap to, so the button says so.
            widget.startManualAngle()
            self.assertEqual(len(messages), 1)
            self.assertIsNone(widget._manualPlacement)
            self.assertFalse(widget.ui.addManualAngleButton.checked)

            widget.ui.inputSelector.setCurrentNode(self.forkedCenterline())
            widget.ui.showVectors.checked = False
            widget.ui.addManualAngleButton.click()
            # The vectors are shown, since a manual angle is placed and edited by them.
            self.assertTrue(widget.ui.showVectors.checked)
            self.assertEqual(widget.ui.addManualAngleButton.text, "Cancel manual angle")
            vectorNode = slicer.mrmlScene.GetNodeByID(selectionNode.GetActivePlaceNodeID())
            vectorNode.AddControlPoint(vtk.vtkVector3d(0.0, -5.0, 0.0))
            # Escape leaves place mode with the vector unfinished.
            interactionNode.SwitchToViewTransformMode()
            slicer.app.processEvents()
            self.assertIsNone(widget._manualPlacement)
            self.assertFalse(widget.ui.addManualAngleButton.checked)
            self.assertEqual(widget.ui.addManualAngleButton.text, "Add manual angle")
            self.assertFalse([node for node in slicer.util.getNodesByClass("vtkMRMLMarkupsNode")
                              if node.GetAttribute("CenterlineJunctionAngles") == "1"])
            self.assertFalse(slicer.util.getNodesByClass("vtkMRMLTableNode"))

            # Clicking the button again cancels too, after the first vector.
            widget.ui.addManualAngleButton.click()
            vectorNode = slicer.mrmlScene.GetNodeByID(selectionNode.GetActivePlaceNodeID())
            vectorNode.AddControlPoint(vtk.vtkVector3d(0.0, -5.0, 0.0))
            vectorNode.AddControlPoint(vtk.vtkVector3d(0.0, -1.0, 0.0))
            interactionNode.SwitchToViewTransformMode()
            slicer.app.processEvents()
            self.assertEqual(interactionNode.GetCurrentInteractionMode(), interactionNode.Place)
            widget.ui.addManualAngleButton.click()
            self.assertEqual(interactionNode.GetCurrentInteractionMode(), interactionNode.ViewTransform)
            self.assertIsNone(widget._manualPlacement)
            self.assertFalse([node for node in slicer.util.getNodesByClass("vtkMRMLMarkupsNode")
                              if node.GetAttribute("CenterlineJunctionAngles") == "1"])
        finally:
            slicer.util.infoDisplay = infoDisplay
            widget.cleanup()

    def test_ManualAngleKeptOnCompute(self):
        """Computing the angles keeps the manual angles, in the new table and colors; the display
        options treat a manual angle as an angle of no branch order or pair type, and its vectors
        as vectors."""
        widget = CenterlineJunctionAnglesWidget()
        widget.interactingSightDirection = lambda position: None
        try:
            widget.ui.inputSelector.setCurrentNode(self.forkedCenterline())
            angleNode = self.placeManualAngle(widget, [[0.0, -10.0, 0.0], [0.0, -2.0, 0.0],
                                                       [5.0, 5.0, 0.0], [12.0, 12.0, 0.0]])
            firstTableNode = slicer.util.getNodesByClass("vtkMRMLTableNode")[0]
            firstOutputSetId = firstTableNode.GetAttribute("OutputSetId")
            self.assertEqual(angleNode.GetAttribute("ColorRangeMinimum"), "0.0")

            # Compute, as onApplyButton does it, from bifurcation vectors rather than a centerline.
            widget.logic._bifurcationVectors = self.createBifurcationVectors()
            junctionAngles = widget.logic.processJunctionAngles()
            for junctionAngle in junctionAngles:
                junctionAngle["branchOrder"] = 1
            tableNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLTableNode", "Junction angles")
            outputSetId = tableNode.GetID()
            tableNode.SetAttribute("CenterlineJunctionAngles", "1")
            tableNode.SetAttribute("OutputSetId", outputSetId)
            widget.releaseVectorObservations()
            widget._parameterNode.SetParameter("ActiveOutputSetId", outputSetId)
            widget.logic.populateJunctionAnglesTable(tableNode, junctionAngles)
            widget._createJunctionAngleGroupComponents(junctionAngles, widget.logic._bifurcationVectors,
                                                       widget._createSubjectHierarchyFolderNode("Annotations"), outputSetId)
            widget.adoptManualAngles(firstOutputSetId, outputSetId)
            widget.refreshBranchOrderControls()
            widget.applyDisplayControls()

            # The table made for the manual angle alone is gone, and the row is in the new one.
            self.assertIsNone(firstTableNode.GetScene())
            table = tableNode.GetTable()
            self.assertEqual(table.GetNumberOfRows(), 4)
            self.assertEqual([table.GetColumnByName("ManualAngle").GetValue(rowIndex) for rowIndex in range(4)], [0, 0, 0, 1])
            self.assertAlmostEqual(table.GetValueByName(3, "AngleDegrees").ToDouble(), 45.0, places=6)
            vectorNodes = widget.manualVectorNodes(angleNode)
            for node in [angleNode] + vectorNodes:
                self.assertEqual(node.GetAttribute("OutputSetId"), outputSetId)
            # Its colors are mapped over the computed range, 70 to 150 degrees.
            self.assertAlmostEqual(float(angleNode.GetAttribute("ColorRangeMinimum")), 70.0, places=6)
            self.assertAlmostEqual(float(angleNode.GetAttribute("ColorRangeMaximum")), 150.0, places=6)
            # A vector edit after the computation still reaches the row in its new table.
            vectorNodes[1].SetNthControlPointPosition(1, 2.0, 20.0, 0.0)
            self.assertAlmostEqual(table.GetValueByName(3, "AngleDegrees").ToDouble(), 45.0, places=6)
            self.assertPosition(table.GetColumnByName("Vector2End").GetTuple3(3), [11.0, 11.0, 0.0])

            computedNodes = [node for node in self.angleNodesByBranchGroupIdPair(widget).values()
                             if node.GetAttribute(manualAngleAttributeName) != "1"]
            self.assertEqual(len(computedNodes), 3)

            def visible(node):
                return bool(node.GetDisplayNode().GetVisibility())

            # Branch order and pair type are of a bifurcation, which a manual angle has not.
            for checkbox in widget._branchOrderCheckboxes.values():
                checkbox.checked = False
            widget.ui.showParentChild.checked = False
            widget.ui.showChildChild.checked = False
            self.assertTrue(visible(angleNode))
            self.assertFalse(any(visible(node) for node in computedNodes))
            for checkbox in widget._branchOrderCheckboxes.values():
                checkbox.checked = True
            widget.ui.showParentChild.checked = True
            widget.ui.showChildChild.checked = True
            # The minimum angle applies.
            self.assertEqual(widget.filterJunctionAngleAnnotations(50.0), 3)
            self.assertFalse(visible(angleNode))
            widget.filterJunctionAngleAnnotations(0.0)
            self.assertTrue(visible(angleNode))
            # Its vectors are vectors, in their own color, and follow Vectors.
            widget.ui.showVectors.checked = False
            self.assertFalse(any(visible(node) for node in vectorNodes))
            widget.ui.showVectors.checked = True
            self.assertTrue(all(visible(node) for node in vectorNodes))
            widget.ui.manualVectorColorButton.color = qt.QColor.fromRgbF(0.0, 1.0, 0.0)
            # Qt keeps colors to 16 bits a channel.
            self.assertPosition(vectorNodes[0].GetDisplayNode().GetColor(), [0.0, 1.0, 0.0], places=3)
            computedVector = next(node for node in self.vectorNodesByBranchGroupId(widget).values()
                                  if node.GetAttribute(manualVectorAttributeName) != "1")
            self.assertPosition(computedVector.GetDisplayNode().GetColor(), bifurcationVectorColor, places=3)
            self.assertEqual(widget._parameterNode.GetParameter("manualVectorColorButton"), "0.0 1.0 0.0")
            # It is hidden, listed and locked as a computed angle is.
            widget.setAngleListed(angleNode, True)
            widget.onShowOnlyAngleList()
            self.assertTrue(visible(angleNode))
            self.assertFalse(any(visible(node) for node in computedNodes))
            widget.onShowAllAngles()
            widget.setAngleHidden(angleNode, True)
            self.assertFalse(visible(angleNode))
            widget.onUnhideAllAngles()
            self.assertTrue(visible(angleNode))
            widget.ui.showVectors.checked = False
            self.assertEqual(bool(angleNode.GetLocked()), not widget.labelInteractionAvailable)
            # Reset selected vector never takes a manual vector, which has nowhere to go back to.
            vectorNodes[0].GetDisplayNode().SetActiveComponent(slicer.vtkMRMLMarkupsDisplayNode.ComponentControlPoint, 0)
            self.assertNotIn(widget.vectorToReset(), vectorNodes)
        finally:
            widget.cleanup()

    def test_ManualSnapAlongSight(self):
        """Over the whole centerline, aiming picks the vessel under the cursor, and of two under
        it the nearer, rather than the part nearest in space."""
        # Looking along +S from the handle at the origin: a line 1 mm to the side at the depth
        # of the handle, and two lines across the line of sight, 30 and 50 mm away.
        near = [[1.0, -5.0 + index, 0.2] for index in range(11)]
        behind = [[-5.0 + index, 0.0, 30.0] for index in range(11)]
        farther = [[-5.0 + index, 0.0, 50.0] for index in range(11)]
        widget = CenterlineJunctionAnglesWidget()
        try:
            centerlineNode = self.centerlineModel([near, behind, farther])
            widget.ui.inputSelector.setCurrentNode(centerlineNode)
            segments = widget.centerlineSegments(centerlineNode)
            self.assertPosition(widget.closestCenterlinePosition(segments, [0.0, 0.0, 0.0]), [1.0, 0.0, 0.2])
            self.assertPosition(widget.closestCenterlinePosition(segments, [0.0, 0.0, 0.0], [0.0, 0.0, 1.0]),
                                [0.0, 0.0, 30.0])
            # As a manual vector is placed, its point is snapped so, and stays a preview.
            widget.interactingSightDirection = lambda position: [0.0, 0.0, 1.0]
            widget.pointerInSliceView = lambda: False
            vectorNode = widget._createManualVectorMarkup("Manual angle 1", 1, 1, "")
            widget.observeVectorMarkup(vectorNode)
            vectorNode.AddControlPoint(vtk.vtkVector3d(0.0, 0.0, 0.0))
            vectorNode.SetNthControlPointPositionWorld(0, [0.0, 0.1, 0.0], slicer.vtkMRMLMarkupsNode.PositionPreview)
            self.assertPosition(vectorNode.GetNthControlPointPositionWorld(0), [0.0, 0.0, 30.0])
            self.assertEqual(vectorNode.GetNthControlPointPositionStatus(0), slicer.vtkMRMLMarkupsNode.PositionPreview)
            # Over a slice view the point is on the slice, so the part nearest in space is taken.
            widget.pointerInSliceView = lambda: True
            vectorNode.SetNthControlPointPositionWorld(0, [0.0, 0.0, 0.0])
            self.assertPosition(vectorNode.GetNthControlPointPositionWorld(0), [1.0, 0.0, 0.2])
            # A centerline under a transform is snapped to where it is drawn.
            transformNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLLinearTransformNode")
            matrix = vtk.vtkMatrix4x4()
            matrix.SetElement(0, 3, 100.0)
            transformNode.SetMatrixTransformToParent(matrix)
            centerlineNode.SetAndObserveTransformNodeID(transformNode.GetID())
            vectorNode.SetNthControlPointPositionWorld(0, [100.0, 0.0, 0.0])
            self.assertPosition(vectorNode.GetNthControlPointPositionWorld(0), [101.0, 0.0, 0.2])
        finally:
            widget.cleanup()

    def test_BranchPolylines(self):
        """Each branch group gives one curve, its longest tract; bifurcation regions give none."""
        splitCenterlines = vtk.vtkPolyData()
        points = vtk.vtkPoints()
        lines = vtk.vtkCellArray()
        # Group 0 twice, the second tract longer; group 1 blanked; group 2 once.
        for tract in ([(0.0, 0.0, 0.0), (1.0, 0.0, 0.0)],
                      [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (2.0, 0.0, 0.0)],
                      [(2.0, 0.0, 0.0), (3.0, 0.0, 0.0)],
                      [(3.0, 0.0, 0.0), (4.0, 0.0, 0.0)]):
            lines.InsertNextCell(len(tract))
            for position in tract:
                lines.InsertCellPoint(points.InsertNextPoint(position))
        splitCenterlines.SetPoints(points)
        splitCenterlines.SetLines(lines)
        for name, values in ((groupIdsArrayName, [0, 0, 1, 2]), (blankingArrayName, [0, 0, 1, 0])):
            array = vtk.vtkIntArray()
            array.SetName(name)
            for value in values:
                array.InsertNextValue(value)
            splitCenterlines.GetCellData().AddArray(array)

        polylines = CenterlineJunctionAnglesLogic.computeBranchPolylines(splitCenterlines)
        self.assertEqual(sorted(polylines), [0, 2])
        self.assertEqual(len(polylines[0]), 3)
        self.assertEqual(len(polylines[2]), 2)
        self.assertEqual(CenterlineJunctionAnglesLogic.computeBranchPolylines(None), {})

    def test_VectorControlPointsSurviveDeletion(self):
        """A vector keeps its two ends, and a stripped one is put back together."""
        widget = self.bifurcationAnnotationWidget()
        try:
            vectorNode = self.vectorNodesByBranchGroupId(widget)["2"]
            self.assertTrue(vectorNode.GetFixedNumberOfControlPoints())
            generated = [float(value) for value
                         in vectorNode.GetAttribute("GeneratedControlPointPositions").split()]
            # Deleting an end of the measurement must not be possible.
            vectorNode.RemoveNthControlPoint(0)
            self.assertEqual(vectorNode.GetNumberOfControlPoints(), 2)

            # A vector stripped by an older version is repaired when it is seen again.
            vectorNode.SetFixedNumberOfControlPoints(False)
            vectorNode.RemoveAllControlPoints()
            self.assertEqual(vectorNode.GetNumberOfControlPoints(), 0)
            widget.releaseVectorObservations()
            list(widget.annotationDisplayNodes())
            self.assertEqual(vectorNode.GetNumberOfControlPoints(), 2)
            for pointIndex in range(2):
                for actual, expected in zip(vectorNode.GetNthControlPointPositionWorld(pointIndex),
                                            generated[3 * pointIndex:3 * pointIndex + 3]):
                    self.assertAlmostEqual(actual, expected)
        finally:
            widget.cleanup()

    def test_VectorMarkupObservationLifetime(self):
        """A vector that leaves the scene must not stay observed, and alive, in the widget."""
        widget = self.bifurcationAnnotationWidget()
        try:
            vectorNodes = list(self.vectorNodesByBranchGroupId(widget).values())
            self.assertEqual(len(widget._observedVectorMarkupIds), len(vectorNodes))
            slicer.mrmlScene.RemoveNode(vectorNodes[0])
            self.assertEqual(len(widget._observedVectorMarkupIds), len(vectorNodes) - 1)
            slicer.mrmlScene.Clear()
            self.assertFalse(widget._observedVectorMarkupIds)
            callbacks = (widget._vectorMarkupModifiedCallback, widget._vectorInteractionStartedCallback,
                         widget._vectorInteractionEndedCallback, widget._anglePointPositionUndefinedCallback,
                         widget._angleDisplayModifiedCallback, widget._manualAngleModifiedCallback)
            self.assertFalse(widget._observedAngleMarkupIds)
            self.assertFalse([observation for observation in widget.Observations if observation[2] in callbacks])
        finally:
            widget.cleanup()

    def test_BranchExtractionCache(self):
        """Reuse unchanged input; invalidate on geometry, radius, connectivity, or input changes."""
        points = vtk.vtkPoints()
        lines = vtk.vtkCellArray()
        radius = vtk.vtkDoubleArray()
        radius.SetName(radiusArrayName)
        lines.InsertNextCell(5)
        for i in range(5):
            points.InsertNextPoint(0.0, float(i), 0.0)
            lines.InsertCellPoint(i)
            radius.InsertNextValue(0.5)
        polyData = vtk.vtkPolyData()
        polyData.SetPoints(points)
        polyData.SetLines(lines)
        polyData.GetPointData().AddArray(radius)
        logic = CenterlineJunctionAnglesLogic()
        split = logic.splitCenterlines(polyData)
        vectors = logic.computeBifurcationVectors()
        self.assertIs(logic.splitCenterlines(polyData), split)
        self.assertIs(logic.computeBifurcationVectors(), vectors)

        points.SetPoint(4, 0.0, 5.0, 0.0)
        points.Modified()
        changed = logic.splitCenterlines(polyData)
        self.assertIsNot(changed, split)
        self.assertIsNone(logic._bifurcationVectors)
        self.assertEqual(changed.GetPoint(changed.GetNumberOfPoints() - 1), (0.0, 5.0, 0.0))

        radius.SetValue(0, 0.75)
        radius.Modified()
        split = logic.splitCenterlines(polyData)
        self.assertIsNot(split, changed)
        self.assertEqual(split.GetPointData().GetArray(radiusArrayName).GetValue(0), 0.75)

        lines.Modified()
        changed = logic.splitCenterlines(polyData)
        self.assertIsNot(changed, split)
        otherInput = vtk.vtkPolyData()
        otherInput.DeepCopy(polyData)
        self.assertIsNot(logic.splitCenterlines(otherInput), changed)
        logic.clearCache()
        self.assertIsNone(logic._inputCenterline)
        self.assertIsNone(logic._splitCenterlines)
        self.assertIsNone(logic._bifurcationVectors)

    def test_BranchOrderHierarchy(self):
        """Branch orders follow parent-child relationships across bifurcations."""
        self.delayDisplay(_("Branch order hierarchy"))

        bifurcations = self.createBifurcationVectors()
        downstream = self.createBifurcationVectors(childAngles=(20.0, -20.0))
        downstream[0]["bifurcationGroupId"] = 5
        downstream[0]["branches"][2]["role"] = "Parent"
        downstream[0]["branches"][2]["inPlaneAngleDegrees"] = 180.0
        downstream[0]["branches"][4] = downstream[0]["branches"].pop(3)
        downstream[0]["branches"][4]["groupId"] = 4
        downstream[0]["branches"][5] = downstream[0]["branches"].pop(0)
        downstream[0]["branches"][5]["groupId"] = 5
        downstream[0]["branches"][5]["role"] = "Child"

        logic = CenterlineJunctionAnglesLogic()
        logic._bifurcationVectors = bifurcations + downstream
        junctionAngles = logic.processJunctionAngles()
        orderByPair = {(angle["bifurcationGroupId"], angle["branch1GroupId"], angle["branch2GroupId"]): angle["branchOrder"]
                       for angle in junctionAngles}
        # Both bifurcations report all of their angles in their own generation.
        self.assertEqual(orderByPair[(1, 0, 2)], 0)
        self.assertEqual(orderByPair[(1, 0, 3)], 0)
        self.assertEqual(orderByPair[(1, 2, 3)], 0)
        self.assertEqual(orderByPair[(5, 2, 4)], 1)
        self.assertEqual(orderByPair[(5, 2, 5)], 1)
        self.assertEqual(orderByPair[(5, 4, 5)], 1)

        self.delayDisplay(_("Test passed"))

    def test_BranchOrderUsesCompleteTopology(self):
        """A missing angle junction must not create a false downstream root."""
        splitCenterlines = vtk.vtkPolyData()
        lines = vtk.vtkCellArray()
        points = vtk.vtkPoints()
        for cellId in range(9):
            pointId = points.InsertNextPoint(float(cellId), 0.0, 0.0)
            lines.InsertNextCell(1)
            lines.InsertCellPoint(pointId)
        splitCenterlines.SetPoints(points)
        splitCenterlines.SetVerts(lines)

        def addCellArray(name, values):
            array = vtk.vtkIntArray()
            array.SetName(name)
            for value in values:
                array.InsertNextValue(value)
            splitCenterlines.GetCellData().AddArray(array)

        # Two source-to-target paths share branch 0. The first passes through
        # branches 2 and 4; the second passes through branches 3 and 5. Blanked
        # groups represent their intervening bifurcation regions.
        addCellArray(centerlineIdsArrayName, [0, 0, 0, 0, 0, 1, 1, 1, 1])
        addCellArray(tractIdsArrayName, [0, 1, 2, 3, 4, 0, 1, 2, 3])
        addCellArray(groupIdsArrayName, [0, 1, 2, 6, 4, 0, 1, 3, 5])
        addCellArray(blankingArrayName, [0, 1, 0, 1, 0, 0, 1, 0, 0])

        orders = CenterlineJunctionAnglesLogic.computeBranchOrders(splitCenterlines)
        self.assertEqual(orders, {0: 0, 2: 1, 3: 1, 4: 2, 5: 2})

        # Simulate angle-vector output that omitted the junction between groups
        # 2 and 4. Group 4 still retains order 2 from the complete topology.
        bifurcations = self.createBifurcationVectors()
        downstream = self.createBifurcationVectors()
        downstream[0]["bifurcationGroupId"] = 6
        downstream[0]["branches"][4] = downstream[0]["branches"].pop(0)
        downstream[0]["branches"][4]["groupId"] = 4
        downstream[0]["branches"][4]["role"] = "Parent"
        downstream[0]["branches"][5] = downstream[0]["branches"].pop(2)
        downstream[0]["branches"][5]["groupId"] = 5
        downstream[0]["branches"][6] = downstream[0]["branches"].pop(3)
        downstream[0]["branches"][6]["groupId"] = 6
        CenterlineJunctionAnglesLogic.assignBranchOrders(bifurcations + downstream, orders)
        self.assertEqual(downstream[0]["branches"][4]["branchOrder"], 2)
        self.assertEqual(downstream[0]["branches"][5]["branchOrder"], 2)

        # Branch extraction output that is missing an array must be reported as such.
        splitCenterlines.GetCellData().RemoveArray(tractIdsArrayName)
        with self.assertRaisesRegex(ValueError, tractIdsArrayName):
            CenterlineJunctionAnglesLogic.computeBranchOrders(splitCenterlines)

    @staticmethod
    def branchDirection(angleDegrees):
        """Unit direction in the RA plane, measured from the +A axis."""
        return [math.sin(math.radians(angleDegrees)), math.cos(math.radians(angleDegrees)), 0.0]

    @staticmethod
    def createBifurcationVectors(childAngles = (30.0, -40.0), vectorLength = 4.0):
        """Bifurcation vectors of a bifurcation whose branches have known directions.
        The parent branch points in the +A direction, the children leave at the given angles from it.
        The format is the one of CenterlineJunctionAnglesLogic.computeBifurcationVectors().
        """
        branches = {
            0: {
                "groupId": 0,
                "role": "Parent",
                "basePosition": [0.0, -vectorLength, 0.0],
                # VMTK stores the vector of the parent branch along the flow, towards the bifurcation
                "vector": [0.0, vectorLength, 0.0],
                "outwardDirection": [0.0, -1.0, 0.0],
                "vectorLength": vectorLength,
                "inPlaneAngleDegrees": 180.0,
                "outOfPlaneAngleDegrees": 0.0,
                },
            }
        for childIndex in range(len(childAngles)):
            groupId = childIndex + 2
            outwardDirection = CenterlineJunctionAnglesTest.branchDirection(childAngles[childIndex])
            branches[groupId] = {
                "groupId": groupId,
                "role": "Child",
                "basePosition": [0.0, 0.0, 0.0],
                "vector": [component * vectorLength for component in outwardDirection],
                "outwardDirection": outwardDirection,
                "vectorLength": vectorLength,
                "inPlaneAngleDegrees": childAngles[childIndex],
                "outOfPlaneAngleDegrees": 0.0,
                }
        return [{
            "bifurcationGroupId": 1,
            "position": [0.0, 0.0, 0.0],
            "normal": [0.0, 0.0, 1.0],
            "upNormal": [0.0, 1.0, 0.0],
            "branches": branches,
            }]

    @staticmethod
    def addArray(polyData, name, components, tuples):
        array = vtk.vtkDoubleArray()
        array.SetName(name)
        array.SetNumberOfComponents(components)
        for values in tuples:
            if components == 1:
                array.InsertNextValue(values)
            else:
                array.InsertNextTuple(values)
        polyData.GetPointData().AddArray(array)
        return array

    def createBifurcationVectorFilterOutputs(self, childAngles = (30.0, -40.0), vectorLength = 4.0):
        bifurcation = self.createBifurcationVectors(childAngles, vectorLength)[0]

        referencePoints = vtk.vtkPoints()
        referencePoints.InsertNextPoint(bifurcation["position"])
        referenceSystems = vtk.vtkPolyData()
        referenceSystems.SetPoints(referencePoints)
        self.addArray(referenceSystems, groupIdsArrayName, 1, [bifurcation["bifurcationGroupId"]])
        self.addArray(referenceSystems, normalArrayName, 3, [bifurcation["normal"]])
        self.addArray(referenceSystems, upNormalArrayName, 3, [bifurcation["upNormal"]])

        vectorPoints = vtk.vtkPoints()
        groupIds = []
        bifurcationGroupIds = []
        orientations = []
        vectors = []
        inPlaneAngles = []
        outOfPlaneAngles = []
        for branch in bifurcation["branches"].values():
            vectorPoints.InsertNextPoint(branch["basePosition"])
            groupIds.append(branch["groupId"])
            bifurcationGroupIds.append(bifurcation["bifurcationGroupId"])
            isUpstream = branch["role"] == "Parent"
            orientations.append(upstreamOrientation if isUpstream else 1)
            vectors.append(branch["vector"])
            inPlaneAngles.append(math.radians(0.0 if isUpstream else branch["inPlaneAngleDegrees"]))
            outOfPlaneAngles.append(math.radians(-branch["outOfPlaneAngleDegrees"] if isUpstream else branch["outOfPlaneAngleDegrees"]))
        bifurcationVectors = vtk.vtkPolyData()
        bifurcationVectors.SetPoints(vectorPoints)
        self.addArray(bifurcationVectors, groupIdsArrayName, 1, groupIds)
        self.addArray(bifurcationVectors, bifurcationGroupIdsArrayName, 1, bifurcationGroupIds)
        self.addArray(bifurcationVectors, bifurcationVectorsOrientationArrayName, 1, orientations)
        self.addArray(bifurcationVectors, bifurcationVectorsArrayName, 3, vectors)
        self.addArray(bifurcationVectors, inPlaneBifurcationVectorAnglesArrayName, 1, inPlaneAngles)
        self.addArray(bifurcationVectors, outOfPlaneBifurcationVectorAnglesArrayName, 1, outOfPlaneAngles)
        return referenceSystems, bifurcationVectors

    @staticmethod
    def anglesByGroupIdPair(junctionAngles):
        return {(junctionAngle["branch1GroupId"], junctionAngle["branch2GroupId"]): junctionAngle["angleDegrees"]
                for junctionAngle in junctionAngles}

    def test_BifurcationVectorValidation(self):
        """Malformed VMTK outputs raise exceptions instead of becoming NaN measurements."""
        self.delayDisplay(_("Bifurcation vector validation"))

        logic = CenterlineJunctionAnglesLogic()
        referenceSystems, bifurcationVectors = self.createBifurcationVectorFilterOutputs()
        bifurcations = logic._readBifurcationVectors(referenceSystems, bifurcationVectors)
        logic.assignBranchOrders(bifurcations)
        logic._bifurcationVectors = bifurcations
        angles = self.anglesByGroupIdPair(logic.processJunctionAngles())
        self.assertAlmostEqual(angles[(0, 2)], 150.0, delta=0.01)
        self.assertAlmostEqual(angles[(0, 3)], 140.0, delta=0.01)
        self.assertAlmostEqual(angles[(2, 3)], 70.0, delta=0.01)

        referenceSystems, bifurcationVectors = self.createBifurcationVectorFilterOutputs()
        referenceSystems.GetPointData().RemoveArray(upNormalArrayName)
        with self.assertRaisesRegex(ValueError, upNormalArrayName):
            logic._readBifurcationVectors(referenceSystems, bifurcationVectors)

        referenceSystems, bifurcationVectors = self.createBifurcationVectorFilterOutputs()
        bifurcationVectors.GetPointData().GetArray(bifurcationVectorsArrayName).SetTuple3(0, 0.0, 0.0, 0.0)
        self.assertEqual(logic._readBifurcationVectors(referenceSystems, bifurcationVectors), [])

        referenceSystems, bifurcationVectors = self.createBifurcationVectorFilterOutputs()
        bifurcationVectors.GetPointData().GetArray(inPlaneBifurcationVectorAnglesArrayName).SetTuple1(1, float("nan"))
        self.assertEqual(logic._readBifurcationVectors(referenceSystems, bifurcationVectors), [])

        referenceSystems, bifurcationVectors = self.createBifurcationVectorFilterOutputs(childAngles=(30.0, -40.0, 80.0))
        bifurcationVectors.GetPointData().GetArray(bifurcationVectorsArrayName).SetTuple3(1, 0.0, 0.0, 0.0)
        bifurcations = logic._readBifurcationVectors(referenceSystems, bifurcationVectors)
        self.assertEqual(len(bifurcations), 1)
        self.assertNotIn(2, bifurcations[0]["branches"])

        emptyCenterline = vtk.vtkPolyData()
        with self.assertRaisesRegex(ValueError, "empty"):
            logic.splitCenterlines(emptyCenterline)

        self.delayDisplay(_("Test passed"))

    def test_JunctionAngles(self):
        """Angles of a bifurcation whose branches have known directions."""
        self.delayDisplay(_("Junction angles of a bifurcation"))

        logic = CenterlineJunctionAnglesLogic()
        logic._bifurcationVectors = self.createBifurcationVectors()
        junctionAngles = logic.processJunctionAngles()

        # A bifurcation gives three pairs of branches, the parent-child pairs first
        self.assertEqual(len(junctionAngles), 3)
        self.assertEqual([(junctionAngle["branch1GroupId"], junctionAngle["branch2GroupId"])
                          for junctionAngle in junctionAngles], [(0, 2), (0, 3), (2, 3)])
        self.assertEqual([(junctionAngle["branch1Role"], junctionAngle["branch2Role"])
                          for junctionAngle in junctionAngles],
                         [("Parent", "Child"), ("Parent", "Child"), ("Child", "Child")])
        self.assertEqual([(junctionAngle["branch1Order"], junctionAngle["branch2Order"], junctionAngle["branchOrder"])
                          for junctionAngle in junctionAngles], [(0, 1, 0), (0, 1, 0), (1, 1, 0)])
        for junctionAngle in junctionAngles:
            self.assertEqual(junctionAngle["bifurcationGroupId"], 1)
            self.assertEqual(junctionAngle["junctionDegree"], 3)

        angles = self.anglesByGroupIdPair(junctionAngles)
        self.assertAlmostEqual(angles[(0, 2)], 150.0, delta=0.01)
        self.assertAlmostEqual(angles[(0, 3)], 140.0, delta=0.01)
        self.assertAlmostEqual(angles[(2, 3)], 70.0, delta=0.01)

        # The branches of this bifurcation are in one plane, so the in-plane angle is the same
        for junctionAngle in junctionAngles:
            self.assertAlmostEqual(junctionAngle["inPlaneAngleDegrees"], junctionAngle["angleDegrees"], delta=0.01)

        # The pair types drive the color and the name of the annotations
        self.assertEqual(logic.junctionAnglePairType("Parent", "Child"), "parent-child")
        self.assertEqual(logic.junctionAnglePairType("Child", "Child"), "child-child")
        # A direction cannot be determined from a vector of zero length
        logic._bifurcationVectors[0]["branches"][0]["outwardDirection"] = [0.0, 0.0, 0.0]
        with self.assertRaisesRegex(ValueError, "cached direction"):
            logic.processJunctionAngles()

        self.delayDisplay(_("Test passed"))

    def test_JunctionAnglesMultifurcation(self):
        """A junction of degree n must give n*(n-1)/2 pairs of branches."""
        self.delayDisplay(_("Junction angles of a multifurcation"))

        logic = CenterlineJunctionAnglesLogic()
        logic._bifurcationVectors = self.createBifurcationVectors(childAngles = (45.0, 0.0, -45.0))
        junctionAngles = logic.processJunctionAngles()

        self.assertEqual(len(junctionAngles), 6)
        for junctionAngle in junctionAngles:
            self.assertEqual(junctionAngle["junctionDegree"], 4)
        pairTypes = [logic.junctionAnglePairType(junctionAngle["branch1Role"], junctionAngle["branch2Role"])
                     for junctionAngle in junctionAngles]
        self.assertEqual(pairTypes.count("parent-child"), 3)
        self.assertEqual(pairTypes.count("child-child"), 3)

        angles = self.anglesByGroupIdPair(junctionAngles)
        self.assertAlmostEqual(angles[(0, 2)], 135.0, delta=0.01)
        self.assertAlmostEqual(angles[(0, 3)], 180.0, delta=0.01)
        self.assertAlmostEqual(angles[(0, 4)], 135.0, delta=0.01)
        self.assertAlmostEqual(angles[(2, 3)], 45.0, delta=0.01)
        self.assertAlmostEqual(angles[(2, 4)], 90.0, delta=0.01)
        self.assertAlmostEqual(angles[(3, 4)], 45.0, delta=0.01)

        self.delayDisplay(_("Test passed"))

    def test_JunctionAnglesTable(self):
        """The results table must contain the results."""
        self.delayDisplay(_("Junction angles table"))

        logic = CenterlineJunctionAnglesLogic()
        logic._bifurcationVectors = self.createBifurcationVectors()
        junctionAngles = logic.processJunctionAngles()
        tableNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLTableNode", "Junction angles")
        logic.populateJunctionAnglesTable(tableNode, junctionAngles)

        table = tableNode.GetTable()
        self.assertEqual(table.GetNumberOfRows(), 3)
        self.assertEqual([table.GetColumnName(columnIndex) for columnIndex in range(table.GetNumberOfColumns())],
                         ["BifurcationGroupId", "JunctionDegree", "JunctionPosition",
                          "Branch1GroupId", "Branch2GroupId", "BranchOrder", "Branch1Order", "Branch2Order",
                          "Branch1Role", "Branch2Role",
                          "AngleDegrees", "InPlaneAngleDegrees",
                          "Branch1OutOfPlaneAngleDegrees", "Branch2OutOfPlaneAngleDegrees", "Edited",
                          "ManualAngle", "Name", "Vector1Start", "Vector1End", "Vector2Start", "Vector2End"])
        for columnName in ("JunctionPosition", "Vector1Start", "Vector1End", "Vector2Start", "Vector2End"):
            self.assertEqual(table.GetColumnByName(columnName).GetNumberOfComponents(), 3)
        # Nothing has been corrected yet, and the module computed every row.
        self.assertEqual([table.GetValueByName(rowIndex, "Edited").ToInt()
                          for rowIndex in range(table.GetNumberOfRows())], [0, 0, 0])
        for rowIndex in range(table.GetNumberOfRows()):
            self.assertEqual(table.GetColumnByName("ManualAngle").GetValue(rowIndex), 0)
            self.assertEqual(table.GetColumnByName("Name").GetValue(rowIndex), "")
            self.assertTrue(all(math.isnan(value) for value in table.GetColumnByName("Vector2End").GetTuple3(rowIndex)))
        for rowIndex in range(table.GetNumberOfRows()):
            junctionAngle = junctionAngles[rowIndex]
            self.assertEqual(table.GetValueByName(rowIndex, "BifurcationGroupId").ToInt(),
                             junctionAngle["bifurcationGroupId"])
            self.assertEqual(table.GetValueByName(rowIndex, "Branch1GroupId").ToInt(), junctionAngle["branch1GroupId"])
            self.assertEqual(table.GetValueByName(rowIndex, "Branch2GroupId").ToInt(), junctionAngle["branch2GroupId"])
            self.assertEqual(table.GetValueByName(rowIndex, "BranchOrder").ToInt(), junctionAngle["branchOrder"])
            self.assertEqual(table.GetValueByName(rowIndex, "Branch1Order").ToInt(), junctionAngle["branch1Order"])
            self.assertEqual(table.GetValueByName(rowIndex, "Branch2Order").ToInt(), junctionAngle["branch2Order"])
            self.assertEqual(table.GetValueByName(rowIndex, "Branch1Role").ToString(), junctionAngle["branch1Role"])
            self.assertAlmostEqual(table.GetValueByName(rowIndex, "AngleDegrees").ToDouble(),
                                   junctionAngle["angleDegrees"], places=9)

        # An empty result must clear the table
        logic.populateJunctionAnglesTable(tableNode, [])
        self.assertEqual(tableNode.GetTable().GetNumberOfRows(), 0)

        self.delayDisplay(_("Test passed"))

    @staticmethod
    def createTubeSurface(segments, spacing = 0.8, margin = 12.0):
        """Closed surface of a set of tubes, each segment given as (startPosition, endPosition, radius)."""
        import numpy as np
        from vtk.util import numpy_support

        def distanceToSegment(points, startPosition, endPosition):
            segmentVector = endPosition - startPosition
            ratios = np.clip(((points - startPosition) @ segmentVector) / (segmentVector @ segmentVector), 0.0, 1.0)
            return np.linalg.norm(points - (startPosition + ratios[:, None] * segmentVector), axis=1)

        segments = [(np.array(startPosition, dtype=float), np.array(endPosition, dtype=float), radius)
                    for startPosition, endPosition, radius in segments]
        endPositions = np.array([position for segment in segments for position in segment[:2]])
        maximumRadius = max(segment[2] for segment in segments)
        lowerBound = endPositions.min(axis=0) - maximumRadius - margin
        upperBound = endPositions.max(axis=0) + maximumRadius + margin
        dimensions = [int((upperBound[i] - lowerBound[i]) / spacing) for i in range(3)]
        grid = np.stack(np.meshgrid(*[lowerBound[i] + spacing * np.arange(dimensions[i]) for i in range(3)],
                                    indexing="ij"), axis=-1).reshape(-1, 3)
        values = np.full(grid.shape[0], 1e9)
        for startPosition, endPosition, radius in segments:
            values = np.minimum(values, distanceToSegment(grid, startPosition, endPosition) - radius)
        values = values.astype(np.float32).reshape(dimensions).transpose(2, 1, 0).ravel()

        imageData = vtk.vtkImageData()
        imageData.SetDimensions(*dimensions)
        imageData.SetOrigin(*lowerBound)
        imageData.SetSpacing(spacing, spacing, spacing)
        scalars = numpy_support.numpy_to_vtk(values, deep=True)
        scalars.SetName("Distance")
        imageData.GetPointData().SetScalars(scalars)
        marchingCubes = vtk.vtkMarchingCubes()
        marchingCubes.SetInputData(imageData)
        marchingCubes.SetValue(0, 0.0)
        smoother = vtk.vtkWindowedSincPolyDataFilter()
        smoother.SetInputConnection(marchingCubes.GetOutputPort())
        smoother.SetNumberOfIterations(20)
        smoother.NormalizeCoordinatesOn()
        smoother.Update()
        return smoother.GetOutput()

    def test_JunctionAnglesOfAYShapedTube(self):
        """The angles of a Y shaped tube must match the angles of the axes of the tubes."""
        self.delayDisplay(_("Junction angles of a Y shaped tube"))

        vesselRadius = 4.0
        junctionPosition = [0.0, 0.0, 0.0]
        inletPosition = [0.0, -40.0, 0.0]
        childEndPositions = [[component * 40.0 for component in self.branchDirection(angleDegrees)]
                             for angleDegrees in (30.0, -40.0)]
        surfacePolyData = self.createTubeSurface(
            [(inletPosition, junctionPosition, vesselRadius)]
            + [(junctionPosition, childEndPosition, vesselRadius) for childEndPosition in childEndPositions])

        # The input of this module is a centerline model of the 'Extract centerline' module
        import ExtractCenterline
        extractCenterlineLogic = ExtractCenterline.ExtractCenterlineLogic()
        endPointsMarkupsNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsFiducialNode", "Endpoints")
        endPointsMarkupsNode.AddControlPoint(vtk.vtkVector3d(inletPosition))
        for childEndPosition in childEndPositions:
            endPointsMarkupsNode.AddControlPoint(vtk.vtkVector3d(childEndPosition))
        # The inlet is the unselected control point, it gives the flow direction
        endPointsMarkupsNode.SetNthControlPointSelected(0, False)
        preprocessedPolyData = extractCenterlineLogic.preprocess(surfacePolyData, 8000, 4.0, False)
        centerlinePolyData = extractCenterlineLogic.extractCenterline(preprocessedPolyData,
                                                                      endPointsMarkupsNode, 1.0)[0]

        logic = CenterlineJunctionAnglesLogic()
        logic.splitCenterlines(centerlinePolyData)
        junctionAngles = logic.processJunctionAngles()

        self.assertEqual(len(junctionAngles), 3)
        self.assertEqual([(junctionAngle["branch1Role"], junctionAngle["branch2Role"])
                          for junctionAngle in junctionAngles],
                         [("Parent", "Child"), ("Parent", "Child"), ("Child", "Child")])

        # The bifurcation vectors follow each branch through the bifurcation, so the measured angles are
        # close to the angles of the axes of the tubes
        angles = self.anglesByGroupIdPair(junctionAngles)
        self.assertAlmostEqual(angles[(0, 2)], 150.0, delta=5.0)
        self.assertAlmostEqual(angles[(0, 3)], 140.0, delta=5.0)
        self.assertAlmostEqual(angles[(2, 3)], 70.0, delta=5.0)

        # The direction of a branch is determined over a distance of the order of the local vessel radius
        for bifurcation in logic.computeBifurcationVectors():
            for branch in bifurcation["branches"].values():
                self.assertAlmostEqual(branch["vectorLength"], vesselRadius, delta=0.5 * vesselRadius)

        # Reported IDs refer to the groups produced by internal branch extraction.
        groups = logic._splitCenterlines.GetCellData().GetArray(groupIdsArrayName)
        blanking = logic._splitCenterlines.GetCellData().GetArray(blankingArrayName)
        branchGroupIds = {int(groups.GetValue(i)) for i in range(groups.GetNumberOfTuples())
                          if not blanking.GetValue(i)}
        bifurcationGroupIds = {int(groups.GetValue(i)) for i in range(groups.GetNumberOfTuples())
                               if blanking.GetValue(i)}
        for angle in junctionAngles:
            self.assertIn(angle["branch1GroupId"], branchGroupIds)
            self.assertIn(angle["branch2GroupId"], branchGroupIds)
            self.assertIn(angle["bifurcationGroupId"], bifurcationGroupIds)

        self.delayDisplay(_("Test passed"))


# Check boxes whose state is saved in the parameter node, and so with the scene
# Set to "1" on an angle in the angle list; an angle without it is not in the list.
angleListAttributeName = "InAngleList"
# An angle hidden from its right-click menu or its eye icon in the Data module
hiddenAngleAttributeName = "HiddenByUser"
subjectHierarchyPluginName = "CenterlineJunctionAngles"
savedCheckBoxNames = ("showAnnotations", "showVectors", "showParentChild", "showChildChild", "snapToCenterline")
blankingArrayName = 'Blanking'
radiusArrayName = 'Radius'  # maximum inscribed sphere radius
groupIdsArrayName = 'GroupIds'
centerlineIdsArrayName = 'CenterlineIds'
tractIdsArrayName = 'TractIds'
# Bifurcation reference systems and bifurcation vectors
normalArrayName = 'Normal'
upNormalArrayName = 'UpNormal'
bifurcationVectorsArrayName = 'BifurcationVectors'
inPlaneBifurcationVectorsArrayName = 'InPlaneBifurcationVectors'
outOfPlaneBifurcationVectorsArrayName = 'OutOfPlaneBifurcationVectors'
inPlaneBifurcationVectorAnglesArrayName = 'InPlaneBifurcationVectorAngles'
outOfPlaneBifurcationVectorAnglesArrayName = 'OutOfPlaneBifurcationVectorAngles'
bifurcationVectorsOrientationArrayName = 'BifurcationVectorsOrientation'
bifurcationGroupIdsArrayName = 'BifurcationGroupIds'
# A branch that is upstream of a bifurcation is its parent branch
upstreamOrientation = 0
# Vectors shorter than this, in mm, do not give a direction
minimumVectorLength = 1e-6
# How far the aim may miss the branch of a dragged handle and still snap to it, in vector
# lengths. A vector is of the order of the local vessel radius, which is well under a
# millimetre in a distal vessel, so the reach has to be a generous multiple of it to be
# usable. A miss larger than this is taken to be a deliberate move off the centerline.
# Nothing worse than sliding along its own branch can happen to a handle, so this is a
# comfort setting rather than a guard.
maximumSnapDistanceInVectorLengths = 6.0
# Two places of a branch aimed at within this distance of each other, in mm, are taken
# to be aimed at equally well, and the nearer of them is the one snapped to
sightTieTolerance = 0.5
# A handle already this close to its branch, in mm, is not written back onto itself
snapTolerance = 1e-4
# A vector end this close to where the centerline put it, in mm, has not been moved
movedVectorTolerance = 1e-4
# Columns of the results table that are measured from the branch directions, and so are
# rewritten when a bifurcation vector is moved, and the column that marks such a row
directionDependentColumnNames = ("AngleDegrees", "InPlaneAngleDegrees",
                                 "Branch1OutOfPlaneAngleDegrees", "Branch2OutOfPlaneAngleDegrees")
editedColumnName = "Edited"
# A manual angle, and each of its two vectors, carry the first or the second attribute set to "1"
manualAngleAttributeName = "CenterlineJunctionManualAngle"
manualVectorAttributeName = "CenterlineJunctionManualVector"
# Node reference roles that tie a manual angle to its two vectors, and each vector to its angle
manualVectorReferenceRoles = ("manualVector1", "manualVector2")
manualAngleReferenceRole = "manualAngle"
# Subject hierarchy attribute of the folder that holds the manual angles
manualAngleFolderAttributeName = "CenterlineJunctionManualAngles"
# How long Delete angle waits before removing the angle, for the right-click menu it was
# chosen from to have returned (deleteManualAngle)
manualAngleDeleteDelayMs = 100
# Columns of the results table that a manual angle fills: name, kind, and description
manualColumnDefinitions = (
    ("ManualAngle", "number", "0 on a row the module computed; on the row of a manual angle, its number"),
    ("Name", "name", "Name of the manual angle, as in the Data module; empty on a row the module computed"),
    ("Vector1Start", "position", "Start of the first vector of a manual angle (RAS)"),
    ("Vector1End", "position", "End of the first vector of a manual angle (RAS)"),
    ("Vector2Start", "position", "Start of the second vector of a manual angle (RAS)"),
    ("Vector2End", "position", "End of the second vector of a manual angle (RAS)"),
)
# Points of a branch centerline stored on a vector, enough to snap to a long branch
maximumStoredBranchPoints = 400
# Style of the junction angle annotations. The markup control points are drawn this many times longer
# than the measured segments. The text is smaller than the default scale of 3.0, which still piles
# the labels of a whole pulmonary artery tree on top of each other; a label keeps its size on the
# screen, so zooming in separates the labels of a crowded junction.
bifurcationVectorColor = [1.0, 0.5, 0.0]
# Cyan, which is not in the Plasma colors of the angles and stands apart from the orange vectors
manualVectorColor = [0.0, 0.8, 1.0]
bifurcationVectorLineThickness = 0.5
bifurcationVectorGlyphScale = 1.2
bifurcationVectorOpacity = 0.8
junctionAngleRayScale = 2.0
junctionAngleRayScaleStep = 0.4
junctionAngleTextScale = 2.0
junctionAngleLineThickness = 0.8
# The size sliders of the display options: the parameter each is saved as, its default, which is
# the value of the display node property it sets, and the factor from that value to what the slider
# shows. Line thickness is shown in percent of the point size, as the Markups module shows it.
sizeSliders = (
    ("angleTextScaleSlider", "AngleTextScale", junctionAngleTextScale, 1.0),
    ("angleLineThicknessSlider", "AngleLineThickness", junctionAngleLineThickness, 100.0),
    ("vectorLineThicknessSlider", "VectorLineThickness", bifurcationVectorLineThickness, 100.0),
)
# How much of an annotation is seen where the vessel surface hides it
occludedOpacity = 0.6
