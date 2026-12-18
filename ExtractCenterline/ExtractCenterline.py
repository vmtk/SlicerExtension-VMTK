import os
import unittest
import logging
import vtk, qt, ctk, slicer
from slicer.ScriptedLoadableModule import *
from slicer.util import VTKObservationMixin
from slicer.i18n import tr as _
from slicer.i18n import translate
#
# ExtractCenterline
#

class ExtractCenterline(ScriptedLoadableModule):
    """Uses ScriptedLoadableModule base class, available at:
    https://github.com/Slicer/Slicer/blob/master/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def __init__(self, parent):
        ScriptedLoadableModule.__init__(self, parent)
        self.parent.title = "Extract Centerline"
        self.parent.categories = ["Vascular Modeling Toolkit"]
        self.parent.dependencies = []
        self.parent.contributors = ["Andras Lasso (PerkLab)",
                                    "Daniel Haehn (Boston Children's Hospital)",
                                    "Luca Antiga (Orobix)",
                                    "Steve Pieper (Isomics)"]
        self.parent.helpText = _("""
    Compute and quantify centerline network of vasculature or airways from a surface model.
    Surface model can be created from image volume using Segment Editor module.
    This module replaces the old "Centerline Computation" module. Documentation is available
    <a href="https://github.com/vmtk/SlicerExtension-VMTK">here</a>.
    """)
        self.parent.acknowledgementText = """
    """  # TODO: replace with organization, grant and thanks.

#
# ExtractCenterlineWidget
#

class ExtractCenterlineWidget(ScriptedLoadableModuleWidget, VTKObservationMixin):
    """Uses ScriptedLoadableModuleWidget base class, available at:
    https://github.com/Slicer/Slicer/blob/master/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def __init__(self, parent=None):
        """
        Called when the user opens the module the first time and the widget is initialized.
        """
        ScriptedLoadableModuleWidget.__init__(self, parent)
        VTKObservationMixin.__init__(self)  # needed for parameter node observation
        self.logic = None
        self._parameterNode = None
        self.updatingGUIFromParameterNode = False

    def setup(self):
        """
        Called when the user opens the module the first time and the widget is initialized.
        """
        ScriptedLoadableModuleWidget.setup(self)

        # Load widget from .ui file (created by Qt Designer)
        uiWidget = slicer.util.loadUI(self.resourcePath('UI/ExtractCenterline.ui'))
        self.layout.addWidget(uiWidget)
        self.ui = slicer.util.childWidgetVariables(uiWidget)

        self.nodeSelectors = [
            (self.ui.inputSurfaceSelector, "InputSurface"),
            (self.ui.endPointsMarkupsSelector, "EndPoints"),
            (self.ui.outputNetworkModelSelector, "NetworkModel"),
            (self.ui.outputNetworkCurveSelector, "NetworkCurve"),
            (self.ui.outputNetworkPropertiesTableSelector, "NetworkProperties"),
            (self.ui.outputCenterlineModelSelector, "CenterlineModel"),
            (self.ui.outputCenterlineCurveSelector, "CenterlineCurve"),
            (self.ui.outputCenterlinePropertiesTableSelector, "CenterlineProperties"),
            (self.ui.outputPreprocessedSurfaceModelSelector, "PreprocessedSurface"),
            (self.ui.outputMeshErrorsMarkupsSelector, "MeshErrors"),
            (self.ui.outputVoronoiDiagramModelSelector, "VoronoiDiagram")
            ]

        # Set scene in MRML widgets. Make sure that in Qt designer
        # "mrmlSceneChanged(vtkMRMLScene*)" signal in is connected to each MRML widget's.
        # "setMRMLScene(vtkMRMLScene*)" slot.
        uiWidget.setMRMLScene(slicer.mrmlScene)

        # Create a new parameterNode
        # This parameterNode stores all user choices in parameter values, node selections, etc.
        # so that when the scene is saved and reloaded, these settings are restored.
        self.logic = ExtractCenterlineLogic()
        self.ui.parameterNodeSelector.addAttribute("vtkMRMLScriptedModuleNode", "ModuleName", self.moduleName)
        self.setParameterNode(self.logic.getParameterNode())

        # Connections
        self.ui.parameterNodeSelector.connect('currentNodeChanged(vtkMRMLNode*)', self.setParameterNode)
        self.ui.applyButton.connect('clicked(bool)', self.onApplyButton)
        self.ui.autoDetectEndPointsPushButton.connect('clicked(bool)', self.onAutoDetectEndPoints)
        self.ui.preprocessInputSurfaceModelCheckBox.connect("toggled(bool)", self.updateParameterNodeFromGUI)
        self.ui.subdivideInputSurfaceModelCheckBox.connect("toggled(bool)", self.updateParameterNodeFromGUI)
        self.ui.targetKPointCountWidget.connect('valueChanged(double)', self.updateParameterNodeFromGUI)
        self.ui.decimationAggressivenessWidget.connect('valueChanged(double)', self.updateParameterNodeFromGUI)
        self.ui.curveSamplingDistanceSpinBox.connect('valueChanged(double)', self.updateParameterNodeFromGUI)
        self.ui.inputSegmentSelectorWidget.connect('currentSegmentChanged(QString)', self.updateParameterNodeFromGUI)

        # These connections ensure that whenever user changes some settings on the GUI, that is saved in the MRML scene
        # (in the selected parameter node).
        for nodeSelector, roleName in self.nodeSelectors:
            nodeSelector.connect("currentNodeChanged(vtkMRMLNode*)", self.updateParameterNodeFromGUI)

        # Initial GUI update
        self.updateGUIFromParameterNode()

    def cleanup(self):
        """
        Called when the application closes and the module widget is destroyed.
        """
        self.removeObservers()

    def setParameterNode(self, inputParameterNode):
        """
        Adds observers to the selected parameter node. Observation is needed because when the
        parameter node is changed then the GUI must be updated immediately.
        """

        if inputParameterNode:
            self.logic.setDefaultParameters(inputParameterNode)

        # Set parameter node in the parameter node selector widget
        wasBlocked = self.ui.parameterNodeSelector.blockSignals(True)
        self.ui.parameterNodeSelector.setCurrentNode(inputParameterNode)
        self.ui.parameterNodeSelector.blockSignals(wasBlocked)

        if inputParameterNode == self._parameterNode:
            # No change
            return

        # Unobserve previusly selected parameter node and add an observer to the newly selected.
        # Changes of parameter node are observed so that whenever parameters are changed by a script or any other module
        # those are reflected immediately in the GUI.
        if self._parameterNode is not None:
            self.removeObserver(self._parameterNode, vtk.vtkCommand.ModifiedEvent, self.updateGUIFromParameterNode)
        if inputParameterNode is not None:
            self.addObserver(inputParameterNode, vtk.vtkCommand.ModifiedEvent, self.updateGUIFromParameterNode)
        self._parameterNode = inputParameterNode

        # Initial GUI update
        self.updateGUIFromParameterNode()

    def updateGUIFromParameterNode(self, caller=None, event=None):
        """
        This method is called whenever parameter node is changed.
        The module GUI is updated to show the current state of the parameter node.
        """

        # Disable all sections if no parameter node is selected
        parameterNode = self._parameterNode
        if not slicer.mrmlScene.IsNodePresent(parameterNode):
            parameterNode = None
        self.ui.inputsCollapsibleButton.enabled = parameterNode is not None
        self.ui.outputsCollapsibleButton.enabled = parameterNode is not None
        self.ui.advancedCollapsibleButton.enabled = parameterNode is not None
        if parameterNode is None:
            return

        if self.updatingGUIFromParameterNode:
            return
        self.updatingGUIFromParameterNode = True

        # Update each widget from parameter node
        # Need to temporarily block signals to prevent infinite recursion (MRML node update triggers
        # GUI update, which triggers MRML node update, which triggers GUI update, ...)
        for nodeSelector, roleName in self.nodeSelectors:
            nodeSelector.setCurrentNode(self._parameterNode.GetNodeReference(roleName))

        inputSurfaceNode = self._parameterNode.GetNodeReference("InputSurface")
        if inputSurfaceNode and inputSurfaceNode.IsA("vtkMRMLSegmentationNode"):
            self.ui.inputSegmentSelectorWidget.setCurrentSegmentID(self._parameterNode.GetParameter("InputSegmentID"))
            self.ui.inputSegmentSelectorWidget.setVisible(True)
        else:
            self.ui.inputSegmentSelectorWidget.setVisible(False)

        # A parameter that has not been set reads as an empty string, which is not a number. That
        # happens whenever the GUI is updated from a node the defaults have not reached yet: one
        # just added to the scene, or one being torn down with the scene while this module is not
        # the one on screen. float() then raises inside a Qt slot, where the exception is printed
        # and swallowed and the rest of this method does not run.
        def numericParameter(parameterName):
            value = self._parameterNode.GetParameter(parameterName)
            return float(value if value else ExtractCenterlineLogic.DEFAULT_PARAMETERS[parameterName])

        self.ui.targetKPointCountWidget.value = numericParameter("TargetNumberOfPoints")/1000.0

        self.ui.decimationAggressivenessWidget.value = numericParameter("DecimationAggressiveness")
        self.ui.curveSamplingDistanceSpinBox.value = numericParameter("CurveSamplingDistance")

        # do not block signals so that related widgets are enabled/disabled according to its state
        self.ui.preprocessInputSurfaceModelCheckBox.checked = (self._parameterNode.GetParameter("PreprocessInputSurface") == "true")

        self.ui.subdivideInputSurfaceModelCheckBox.checked = (self._parameterNode.GetParameter("SubdivideInputSurface") == "true")

        self.updatingGUIFromParameterNode = False

    def updateParameterNodeFromGUI(self, caller=None, event=None):
        """
        This method is called when the user makes any change in the GUI.
        The changes are saved into the parameter node (so that they are restored when the scene is saved and loaded).
        """

        # While the GUI is being updated from the parameter node, each widget it sets reports its
        # change here. Writing the GUI back then would copy every widget not yet updated - still
        # showing the previous parameter node - into this one.
        if self._parameterNode is None or self.updatingGUIFromParameterNode:
            return

        for nodeSelector, roleName in self.nodeSelectors:
            self._parameterNode.SetNodeReferenceID(roleName, nodeSelector.currentNodeID)

        inputSurfaceNode = self._parameterNode.GetNodeReference("InputSurface")
        if inputSurfaceNode and inputSurfaceNode.IsA("vtkMRMLSegmentationNode"):
            self._parameterNode.SetParameter("InputSegmentID", self.ui.inputSegmentSelectorWidget.currentSegmentID())

        self.ui.inputSegmentSelectorWidget.setCurrentSegmentID(self._parameterNode.GetParameter("InputSegmentID"))
        self.ui.inputSegmentSelectorWidget.setVisible(inputSurfaceNode and inputSurfaceNode.IsA("vtkMRMLSegmentationNode"))

        wasModify = self._parameterNode.StartModify()
        self._parameterNode.SetParameter("TargetNumberOfPoints", str(self.ui.targetKPointCountWidget.value*1000.0))
        self._parameterNode.SetParameter("DecimationAggressiveness", str(self.ui.decimationAggressivenessWidget.value))
        self._parameterNode.SetParameter("CurveSamplingDistance", str(self.ui.curveSamplingDistanceSpinBox.value))
        self._parameterNode.SetParameter("PreprocessInputSurface", "true" if self.ui.preprocessInputSurfaceModelCheckBox.checked else "false")
        self._parameterNode.SetParameter("SubdivideInputSurface", "true" if self.ui.subdivideInputSurfaceModelCheckBox.checked else "false")
        self._parameterNode.EndModify(wasModify)

    def getPreprocessedPolyData(self):
        inputSurfacePolyData = self.logic.polyDataFromNode(self._parameterNode.GetNodeReference("InputSurface"),
                                                           self._parameterNode.GetParameter("InputSegmentID"))
        if not inputSurfacePolyData or inputSurfacePolyData.GetNumberOfPoints() == 0:
            raise ValueError(_("Valid input surface is required"))

        preprocessEnabled = (self._parameterNode.GetParameter("PreprocessInputSurface") == "true")
        if not preprocessEnabled:
            return inputSurfacePolyData
        targetNumberOfPoints = float(self._parameterNode.GetParameter("TargetNumberOfPoints"))
        decimationAggressiveness = float(self._parameterNode.GetParameter("DecimationAggressiveness"))
        subdivideInputSurface = (self._parameterNode.GetParameter("SubdivideInputSurface") == "true")
        preprocessedPolyData = self.logic.preprocess(inputSurfacePolyData, targetNumberOfPoints, decimationAggressiveness, subdivideInputSurface)
        return preprocessedPolyData

    def onApplyButton(self):
        """
        Run processing when user clicks "Apply" button.
        """
        qt.QApplication.setOverrideCursor(qt.Qt.WaitCursor)
        try:
            # Preprocessing
            slicer.util.showStatusMessage(_("Preprocessing..."))
            slicer.app.processEvents()  # force update
            preprocessedPolyData = self.getPreprocessedPolyData()
            # Save preprocessing result to model node
            preprocessedSurfaceModelNode = self._parameterNode.GetNodeReference("PreprocessedSurface")
            if preprocessedSurfaceModelNode:
                preprocessedSurfaceModelNode.SetAndObserveMesh(preprocessedPolyData)
                if not preprocessedSurfaceModelNode.GetDisplayNode():
                    preprocessedSurfaceModelNode.CreateDefaultDisplayNodes()
                    preprocessedSurfaceModelNode.GetDisplayNode().SetColor(1.0, 1.0, 0.0)
                    preprocessedSurfaceModelNode.GetDisplayNode().SetOpacity(0.4)
                    preprocessedSurfaceModelNode.GetDisplayNode().SetLineWidth(2)

            # Get non-manifold edges
            meshErrorsMarkupsNode = self._parameterNode.GetNodeReference("MeshErrors")
            if meshErrorsMarkupsNode:
                slicer.util.showStatusMessage(_("Get manifold edges..."))
                slicer.app.processEvents()  # force update
                meshErrorsMarkupsNode.RemoveAllControlPoints()
                nonManifoldEdgePositions = self.logic.extractNonManifoldEdges(preprocessedPolyData)
                for pointIndex, position in enumerate(nonManifoldEdgePositions):
                    meshErrorsMarkupsNode.AddControlPoint(vtk.vtkVector3d(position), "NME {0}".format(pointIndex))
                numberOfNonManifoldEdges = len(nonManifoldEdgePositions)
                if numberOfNonManifoldEdges > 0:
                    logging.warning(_("Found {0} non-manifold edges.").format(numberOfNonManifoldEdges)
                                    + _(" Centerline computation may fail. Try to increase target point count or reduce decimation aggressiveness"))
                    # TODO: we could remove non-manifold edges by using vtkFeatureEdges

            endPointsMarkupsNode = self._parameterNode.GetNodeReference("EndPoints")
            inputSurfaceModelNode = self._parameterNode.GetNodeReference("InputSurface")

            # Extract network
            networkModelNode = self._parameterNode.GetNodeReference("NetworkModel")
            networkCurveNode = self._parameterNode.GetNodeReference("NetworkCurve")
            networkPropertiesTableNode = self._parameterNode.GetNodeReference("NetworkProperties")
            if networkModelNode or networkCurveNode or networkPropertiesTableNode:
                slicer.util.showStatusMessage(_("Extract network..."))
                slicer.app.processEvents()  # force update
                networkPolyData = self.logic.extractNetwork(preprocessedPolyData, endPointsMarkupsNode, computeGeometry=True)
            if networkModelNode:
                networkModelNode.SetAndObserveMesh(networkPolyData)
                if not networkModelNode.GetDisplayNode():
                    networkModelNode.CreateDefaultDisplayNodes()
                    networkModelNode.GetDisplayNode().SetColor(0.0, 0.0, 1.0)
                    inputSurfaceModelNode.GetDisplayNode().SetOpacity(0.4)
            if networkCurveNode:
                self.logic.addNetworkCurves(networkPolyData, networkCurveNode)
            if networkPropertiesTableNode:
                self.logic.addNetworkProperties(networkPolyData, networkPropertiesTableNode)

            # Extract centerline
            centerlineModelNode = self._parameterNode.GetNodeReference("CenterlineModel")
            centerlineCurveNode = self._parameterNode.GetNodeReference("CenterlineCurve")
            centerlinePropertiesTableNode = self._parameterNode.GetNodeReference("CenterlineProperties")
            voronoiDiagramModelNode = self._parameterNode.GetNodeReference("VoronoiDiagram")
            curveSamplingDistance = float(self._parameterNode.GetParameter("CurveSamplingDistance"))
            if centerlineModelNode or centerlineCurveNode or centerlinePropertiesTableNode or voronoiDiagramModelNode:
                slicer.util.showStatusMessage(_("Extract centerline..."))
                slicer.app.processEvents()  # force update
                centerlinePolyData, voronoiDiagramPolyData = self.logic.extractCenterline(preprocessedPolyData, endPointsMarkupsNode, curveSamplingDistance)
            if centerlineModelNode:
                centerlineModelNode.SetAndObserveMesh(centerlinePolyData)
                if not centerlineModelNode.GetDisplayNode():
                    centerlineModelNode.CreateDefaultDisplayNodes()
                    centerlineModelNode.GetDisplayNode().SetColor(0.0, 1.0, 0.0)
                    centerlineModelNode.GetDisplayNode().SetLineWidth(3)
                    inputSurfaceModelNode.GetDisplayNode().SetOpacity(0.4)

            if voronoiDiagramModelNode:
                voronoiDiagramModelNode.SetAndObserveMesh(voronoiDiagramPolyData)
                if not voronoiDiagramModelNode.GetDisplayNode():
                    voronoiDiagramModelNode.CreateDefaultDisplayNodes()
                    voronoiDiagramModelNode.GetDisplayNode().SetColor(0.0, 1.0, 0.0)
                    voronoiDiagramModelNode.GetDisplayNode().SetOpacity(0.2)

            if centerlineCurveNode or centerlinePropertiesTableNode:
                slicer.util.showStatusMessage(_("Generate curves and quantification results table..."))
                slicer.app.processEvents()  # force update
                self.logic.createCurveTreeFromCenterline(centerlinePolyData, centerlineCurveNode, centerlinePropertiesTableNode, curveSamplingDistance)

        except Exception as e:
            slicer.util.errorDisplay(_("Failed to compute results: ")+str(e))
            import traceback
            traceback.print_exc()
        qt.QApplication.restoreOverrideCursor()
        slicer.util.showStatusMessage(_("Centerline analysis complete."), 3000)

    def onAutoDetectEndPoints(self):
        """
        Automatically detect mesh endpoints
        """
        qt.QApplication.setOverrideCursor(qt.Qt.WaitCursor)
        try:
            slicer.util.showStatusMessage(_("Preprocessing..."))
            slicer.app.processEvents()  # force update
            preprocessedPolyData = self.getPreprocessedPolyData()
            endPointsMarkupsNode = self._parameterNode.GetNodeReference("EndPoints")
            if not endPointsMarkupsNode:
                endPointsMarkupsNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsFiducialNode",
                    slicer.mrmlScene.GetUniqueNameByString("Centerline endpoints"))
                endPointsMarkupsNode.CreateDefaultDisplayNodes()
                self._parameterNode.SetNodeReferenceID("EndPoints", endPointsMarkupsNode.GetID())
                # Make input surface semi-transparent to make all detected endpoints visible
                inputSurfaceModelNode = self._parameterNode.GetNodeReference("InputSurface")
                inputSurfaceModelNode.GetDisplayNode().SetOpacity(0.4)

            slicer.util.showStatusMessage(_("Extract network..."))
            slicer.app.processEvents()  # force update
            networkPolyData = self.logic.extractNetwork(preprocessedPolyData, endPointsMarkupsNode)

            # Retrieve start point position (if there any endpoints are specified)
            startPointPosition = None
            startPositionIndex = self.logic.startPointIndexFromEndPointsMarkupsNode(endPointsMarkupsNode)
            if startPositionIndex >= 0:
                startPointPosition = [0.0, 0.0, 0.0]
                endPointsMarkupsNode.GetNthControlPointPosition(startPositionIndex, startPointPosition)

            endpointPositions = self.logic.getEndPoints(networkPolyData, startPointPosition=startPointPosition)

            endPointsMarkupsNode.GetDisplayNode().PointLabelsVisibilityOff()
            endPointsMarkupsNode.RemoveAllControlPoints()
            for position in endpointPositions:
                endPointsMarkupsNode.AddControlPoint(vtk.vtkVector3d(position))

            # Mark the first node as unselected, which means that it is the start point
            # (by default points are selected and there are more endpoints and only one start point,
            # therefore indicating start point by non-selected stat requires less clicking)
            if endPointsMarkupsNode.GetNumberOfControlPoints() > 0:
                endPointsMarkupsNode.SetNthControlPointSelected(0, False)

        except Exception as e:
          slicer.util.errorDisplay(_("Failed to detect end points: ")+str(e))
          import traceback
          traceback.print_exc()
        qt.QApplication.restoreOverrideCursor()

        slicer.util.showStatusMessage(_("Automatic endpoint computation complete."), 3000)

#
# ExtractCenterlineLogic
#

class ExtractCenterlineLogic(ScriptedLoadableModuleLogic):
    """This class should implement all the actual
    computation done by your module.  The interface
    should be such that other python code can import
    this class and make use of the functionality without
    requiring an instance of the Widget.
    Uses ScriptedLoadableModuleLogic base class, available at:
    https://github.com/Slicer/Slicer/blob/master/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def __init__(self):
        ScriptedLoadableModuleLogic.__init__(self)
        self.blankingArrayName = 'Blanking'
        self.radiusArrayName = 'Radius'  # maximum inscribed sphere radius
        self.groupIdsArrayName = 'GroupIds'
        self.centerlineIdsArrayName = 'CenterlineIds'
        self.tractIdsArrayName = 'TractIds'
        self.topologyArrayName = 'Topology'
        self.marksArrayName = 'Marks'
        self.lengthArrayName = 'Length'
        self.curvatureArrayName = 'Curvature'
        self.torsionArrayName = 'Torsion'
        self.tortuosityArrayName = 'Tortuosity'
        self.frenetTangentArrayName = 'FrenetTangent'
        self.frenetNormalArrayName = 'FrenetNormal'
        self.frenetBinormalArrayName = 'FrenetBinormal'

    # What a parameter node is given when it has no value of its own, and what the GUI falls back
    # to when it is asked to show a node the defaults have not reached yet.
    # The target point count is small on purpose, so that a smooth mesh is fast; the size of the
    # mesh is mainly decided by DecimationAggressiveness anyway.
    DEFAULT_PARAMETERS = {
        "TargetNumberOfPoints": "5000",
        "DecimationAggressiveness": "4.0",
        "PreprocessInputSurface": "true",
        "SubdivideInputSurface": "false",
        "CurveSamplingDistance": "1.0",
    }

    def setDefaultParameters(self, parameterNode):
        """
        Initialize parameter node with default settings.
        """
        for parameterName, value in self.DEFAULT_PARAMETERS.items():
            if not parameterNode.GetParameter(parameterName):
                parameterNode.SetParameter(parameterName, value)

    def polyDataFromNode(self, surfaceNode, segmentId):
        if not surfaceNode:
            logging.error(_("Invalid input surface node"))
            return None
        if surfaceNode.IsA("vtkMRMLModelNode"):
            return surfaceNode.GetPolyData()
        elif surfaceNode.IsA("vtkMRMLSegmentationNode"):
            # Segmentation node
            polyData = vtk.vtkPolyData()
            surfaceNode.CreateClosedSurfaceRepresentation()
            surfaceNode.GetClosedSurfaceRepresentation(segmentId, polyData)
            return polyData
        else:
            logging.error(_("Surface can only be loaded from model or segmentation node"))
            return None

    def preprocess(self, surfacePolyData, targetNumberOfPoints, decimationAggressiveness, subdivide):
        # import the vmtk libraries
        try:
            import vtkvmtkComputationalGeometryPython as vtkvmtkComputationalGeometry
            import vtkvmtkMiscPython as vtkvmtkMisc
        except ImportError:
            raise ImportError(_("VMTK library is not found"))

        numberOfInputPoints = surfacePolyData.GetNumberOfPoints()
        if numberOfInputPoints == 0:
            raise(_("Input surface model is empty"))
        reductionFactor = (numberOfInputPoints-targetNumberOfPoints) / numberOfInputPoints
        if reductionFactor > 0.0:
            parameters = {}
            inputSurfaceModelNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", "tempInputSurfaceModel")
            inputSurfaceModelNode.SetAndObserveMesh(surfacePolyData)
            parameters["inputModel"] = inputSurfaceModelNode
            outputSurfaceModelNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", "tempDecimatedSurfaceModel")
            parameters["outputModel"] = outputSurfaceModelNode
            parameters["reductionFactor"] = reductionFactor
            parameters["method"] = "FastQuadric"
            parameters["aggressiveness"] = decimationAggressiveness
            decimation = slicer.modules.decimation
            cliNode = slicer.cli.runSync(decimation, None, parameters)
            surfacePolyData = outputSurfaceModelNode.GetPolyData()
            slicer.mrmlScene.RemoveNode(inputSurfaceModelNode)
            slicer.mrmlScene.RemoveNode(outputSurfaceModelNode)
            slicer.mrmlScene.RemoveNode(cliNode)

        surfaceCleaner = vtk.vtkCleanPolyData()
        surfaceCleaner.SetInputData(surfacePolyData)
        surfaceCleaner.Update()

        surfaceTriangulator = vtk.vtkTriangleFilter()
        surfaceTriangulator.SetInputData(surfaceCleaner.GetOutput())
        surfaceTriangulator.PassLinesOff()
        surfaceTriangulator.PassVertsOff()
        surfaceTriangulator.Update()

        # new steps for preparation to avoid problems because of slim models (f.e. at stenosis)
        if subdivide:
            subdiv = vtk.vtkLinearSubdivisionFilter()
            subdiv.SetInputData(surfaceTriangulator.GetOutput())
            subdiv.SetNumberOfSubdivisions(1)
            subdiv.Update()
            if subdiv.GetOutput().GetNumberOfPoints() == 0:
                logging.warning(_("Mesh subdivision failed. Skip subdivision step."))
                subdivide = False

        normals = vtk.vtkPolyDataNormals()
        if subdivide:
            normals.SetInputData(subdiv.GetOutput())
        else:
            normals.SetInputData(surfaceTriangulator.GetOutput())
        normals.SetAutoOrientNormals(1)
        normals.SetFlipNormals(0)
        normals.SetConsistency(1)
        normals.SplittingOff()
        normals.Update()

        return normals.GetOutput()

    def extractNonManifoldEdges(self, polyData, nonManifoldEdgesPolyData=None):
        '''
        Returns non-manifold edge center positions.
        nonManifoldEdgesPolyData: optional vtk.vtkPolyData() input, if specified then a polydata is returned that contains the edges
        '''
        import vtkvmtkDifferentialGeometryPython as vtkvmtkDifferentialGeometry
        neighborhoods = vtkvmtkDifferentialGeometry.vtkvmtkNeighborhoods()
        neighborhoods.SetNeighborhoodTypeToPolyDataManifoldNeighborhood()
        neighborhoods.SetDataSet(polyData)
        neighborhoods.Build()

        polyData.BuildCells()
        polyData.BuildLinks(0)

        edgeCenterPositions = []

        neighborCellIds = vtk.vtkIdList()
        nonManifoldEdgeLines = vtk.vtkCellArray()
        points = polyData.GetPoints()
        for i in range(neighborhoods.GetNumberOfNeighborhoods()):
            neighborhood = neighborhoods.GetNeighborhood(i)
            for j in range(neighborhood.GetNumberOfPoints()):
                neighborId = neighborhood.GetPointId(j)
                if i < neighborId:
                    neighborCellIds.Initialize()
                    polyData.GetCellEdgeNeighbors(-1, i, neighborId, neighborCellIds)
                    if neighborCellIds.GetNumberOfIds() > 2:
                        nonManifoldEdgeLines.InsertNextCell(2)
                        nonManifoldEdgeLines.InsertCellPoint(i)
                        nonManifoldEdgeLines.InsertCellPoint(neighborId)
                        p1 = points.GetPoint(i)
                        p2 = points.GetPoint(neighborId)
                        edgeCenterPositions.append([(p1[0]+p2[0])/2.0, (p1[1]+p2[1])/2.0, (p1[2]+p2[2])/2.0])

        if nonManifoldEdgesPolyData:
            if not polyData.GetPoints():
                raise ValueError(_("Failed to get non-manifold edges (neighborhood filter output was empty)"))
            pointsCopy = vtk.vtkPoints()
            pointsCopy.DeepCopy(polyData.GetPoints())
            nonManifoldEdgesPolyData.SetPoints(pointsCopy)
            nonManifoldEdgesPolyData.SetLines(nonManifoldEdgeLines)

        return edgeCenterPositions

    def startPointIndexFromEndPointsMarkupsNode(self, endPointsMarkupsNode):
        """Return start point index from endpoint markups node.
        Endpoint is the first unselected control point. If none of them is unselected then
        the first control point.
        """
        numberOfControlPoints = endPointsMarkupsNode.GetNumberOfControlPoints()
        if numberOfControlPoints == 0:
            return -1
        for controlPointIndex in range(numberOfControlPoints):
            if not endPointsMarkupsNode.GetNthControlPointSelected(controlPointIndex):
                # Found a non-selected node, this is the starting point
                return controlPointIndex
        # All points are selected, use the first one as start point
        return 0

    def extractNetwork(self, surfacePolyData, endPointsMarkupsNode, computeGeometry=False):
        """
        Extract centerline network from surfacePolyData
        :param surfacePolyData: input surface
        :param endPointsMarkupsNode: markup node containing preferred branch starting point
        :return: polydata containing vessel centerlines
        """
        import vtkvmtkComputationalGeometryPython as vtkvmtkComputationalGeometry
        import vtkvmtkMiscPython as vtkvmtkMisc

        # Decimate
        # It seems that decimation at this stage is not necessary (decimation in preprocessing is enough).
        # By not decimating here, we can keep th network and centerline extraction results more similar.
        # If network extraction is too slow then one can experiment with this flag.
        decimate = False
        if decimate:
            decimationFilter = vtk.vtkDecimatePro()
            decimationFilter.SetInputData(surfacePolyData)
            decimationFilter.SetTargetReduction(0.99)
            decimationFilter.SetBoundaryVertexDeletion(0)
            decimationFilter.PreserveTopologyOn()
            decimationFilter.Update()

        # Clean and triangulate
        cleaner = vtk.vtkCleanPolyData()
        if decimate:
            cleaner.SetInputData(decimationFilter.GetOutput())
        else:
            cleaner.SetInputData(surfacePolyData)
        triangleFilter = vtk.vtkTriangleFilter()
        triangleFilter.SetInputConnection(cleaner.GetOutputPort())
        triangleFilter.Update()
        simplifiedPolyData = triangleFilter.GetOutput()

        # Cut hole at start position
        if endPointsMarkupsNode and endPointsMarkupsNode.GetNumberOfControlPoints() > 0:
            startPosition = [0, 0, 0]
            endPointsMarkupsNode.GetNthControlPointPosition(
                self.startPointIndexFromEndPointsMarkupsNode(endPointsMarkupsNode), startPosition)
        else:
            # If no endpoints are specific then use the closest point to a corner
            bounds = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
            simplifiedPolyData.GetBounds(bounds)
            startPosition = [bounds[0], bounds[2], bounds[4]]
        self.openSurfaceAtPoint(simplifiedPolyData, startPosition)

        # Extract network
        networkExtraction = vtkvmtkMisc.vtkvmtkPolyDataNetworkExtraction()
        networkExtraction.SetInputData(simplifiedPolyData)
        networkExtraction.SetAdvancementRatio(1.05)
        networkExtraction.SetRadiusArrayName(self.radiusArrayName)
        networkExtraction.SetTopologyArrayName(self.topologyArrayName)
        networkExtraction.SetMarksArrayName(self.marksArrayName)
        networkExtraction.Update()

        if computeGeometry:
            centerlineGeometry = vtkvmtkComputationalGeometry.vtkvmtkCenterlineGeometry()
            centerlineGeometry.SetInputData(networkExtraction.GetOutput())
            centerlineGeometry.SetLengthArrayName(self.lengthArrayName)
            centerlineGeometry.SetCurvatureArrayName(self.curvatureArrayName)
            centerlineGeometry.SetTorsionArrayName(self.torsionArrayName)
            centerlineGeometry.SetTortuosityArrayName(self.tortuosityArrayName)
            centerlineGeometry.SetFrenetTangentArrayName(self.frenetTangentArrayName)
            centerlineGeometry.SetFrenetNormalArrayName(self.frenetNormalArrayName)
            centerlineGeometry.SetFrenetBinormalArrayName(self.frenetBinormalArrayName)
            # centerlineGeometry.SetLineSmoothing(0)
            # centerlineGeometry.SetOutputSmoothedLines(0)
            # centerlineGeometry.SetNumberOfSmoothingIterations(100)
            # centerlineGeometry.SetSmoothingFactor(0.1)
            centerlineGeometry.Update()
            return centerlineGeometry.GetOutput()
        else:
            return networkExtraction.GetOutput()

    def extractCenterline(self, surfacePolyData, endPointsMarkupsNode, curveSamplingDistance=1.0):
        """Compute centerline.
        This is more robust and accurate but takes longer than the network extraction.
        :param surfacePolyData:
        :param endPointsMarkupsNode:
        :return:
        """

        import vtkvmtkComputationalGeometryPython as vtkvmtkComputationalGeometry
        import vtkvmtkMiscPython as vtkvmtkMisc

        # Cap all the holes that are in the mesh that are not marked as endpoints
        # Maybe this is not needed.
        capDisplacement = 0.0
        surfaceCapper = vtkvmtkComputationalGeometry.vtkvmtkCapPolyData()
        surfaceCapper.SetInputData(surfacePolyData)
        surfaceCapper.SetDisplacement(capDisplacement)
        surfaceCapper.SetInPlaneDisplacement(capDisplacement)
        surfaceCapper.Update()

        if not endPointsMarkupsNode or endPointsMarkupsNode.GetNumberOfControlPoints() < 2:
            raise ValueError(_("At least two endpoints are needed for centerline extraction"))

        tubePolyData = surfaceCapper.GetOutput()
        pos = [0.0, 0.0, 0.0]
        # It seems that vtkvmtkComputationalGeometry does not need holes (unlike network extraction, which does need one hole)
        # # Punch holes at surface endpoints to have tubular structure
        # tubePolyData = surfaceCapper.GetOutput()
        # numberOfEndpoints = endPointsMarkupsNode.GetNumberOfControlPoints()
        # for pointIndex in range(numberOfEndpoints):
        #     endPointsMarkupsNode.GetNthControlPointPosition(pointIndex, pos)
        #     self.openSurfaceAtPoint(tubePolyData, pos)

        numberOfControlPoints = endPointsMarkupsNode.GetNumberOfControlPoints()
        foundStartPoint = False
        for controlPointIndex in range(numberOfControlPoints):
            if not endPointsMarkupsNode.GetNthControlPointSelected(controlPointIndex):
                foundStartPoint = True
                break

        sourceIdList = vtk.vtkIdList()
        targetIdList = vtk.vtkIdList()

        pointLocator = vtk.vtkPointLocator()
        pointLocator.SetDataSet(tubePolyData)
        pointLocator.BuildLocator()

        for controlPointIndex in range(numberOfControlPoints):
            isTarget = endPointsMarkupsNode.GetNthControlPointSelected(controlPointIndex)
            if not foundStartPoint and controlPointIndex == 0:
                # If no start point found then use the first point as source
                isTarget = False
            endPointsMarkupsNode.GetNthControlPointPosition(controlPointIndex, pos)
            # locate the point on the surface
            pointId = pointLocator.FindClosestPoint(pos)
            if isTarget:
                targetIdList.InsertNextId(pointId)
            else:
                sourceIdList.InsertNextId(pointId)

        slicer.tubePolyData = tubePolyData

        centerlineFilter = vtkvmtkComputationalGeometry.vtkvmtkPolyDataCenterlines()
        centerlineFilter.SetInputData(tubePolyData)
        centerlineFilter.SetSourceSeedIds(sourceIdList)
        centerlineFilter.SetTargetSeedIds(targetIdList)
        centerlineFilter.SetRadiusArrayName(self.radiusArrayName)
        centerlineFilter.SetCostFunction('1/R')  # this makes path search prefer go through points with large radius
        centerlineFilter.SetFlipNormals(False)
        centerlineFilter.SetAppendEndPointsToCenterlines(0)

        # Voronoi smoothing slightly improves connectivity
        # Unfortunately, Voronoi smoothing is broken if VMTK is used with VTK9, therefore
        # disable this feature for now (https://github.com/vmtk/SlicerExtension-VMTK/issues/34)
        enableVoronoiSmoothing = (slicer.app.majorVersion * 100 + slicer.app.minorVersion < 413)
        centerlineFilter.SetSimplifyVoronoi(enableVoronoiSmoothing)

        centerlineFilter.SetCenterlineResampling(0)
        centerlineFilter.SetResamplingStepLength(curveSamplingDistance)
        centerlineFilter.Update()

        if not centerlineFilter.GetOutput():
            raise ValueError(_("Failed to compute centerline (no output was generated)"))
        centerlinePolyData = vtk.vtkPolyData()
        centerlinePolyData.DeepCopy(centerlineFilter.GetOutput())

        if not centerlineFilter.GetVoronoiDiagram():
            raise ValueError(_("Failed to compute centerline (no Voronoi diagram was generated)"))
        voronoiDiagramPolyData = vtk.vtkPolyData()
        voronoiDiagramPolyData.DeepCopy(centerlineFilter.GetVoronoiDiagram())

        logging.debug(_("End of Centerline Computation."))
        return centerlinePolyData, voronoiDiagramPolyData

    def openSurfaceAtPoint(self, polyData, holePosition=None, holePointIndex=None):
        '''
        Modifies the polyData by cutting a hole at the given position.
        '''

        if holePointIndex is None:
            pointLocator = vtk.vtkPointLocator()
            pointLocator.SetDataSet(polyData)
            pointLocator.BuildLocator()
            # find the closest point to the desired hole position
            holePointIndex = pointLocator.FindClosestPoint(holePosition)

        if holePointIndex < 0:
            # Calling GetPoint(-1) would crash the application
            raise ValueError(_("openSurfaceAtPoint failed: empty input polydata"))

        # Tell the polydata to build 'upward' links from points to cells
        polyData.BuildLinks()
        # Mark cells as deleted
        cellIds = vtk.vtkIdList()
        polyData.GetPointCells(holePointIndex, cellIds)
        removeFirstCell = True
        if removeFirstCell:
            # remove first cell only (smaller hole)
            if cellIds.GetNumberOfIds() > 0:
                polyData.DeleteCell(cellIds.GetId(0))
                polyData.RemoveDeletedCells()
        else:
            # remove all cells
            for cellIdIndex in range(cellIds.GetNumberOfIds()):
                polyData.DeleteCell(cellIds.GetId(cellIdIndex))
            polyData.RemoveDeletedCells()

    def getEndPoints(self, inputNetworkPolyData, startPointPosition):
        '''
        Clips the surfacePolyData on the endpoints identified using the networkPolyData.
        If startPointPosition is specified then start point will be the closest point to that position.
        Returns list of endpoint positions. Largest radius point is be the first in the list.
        '''
        try:
            import vtkvmtkComputationalGeometryPython as vtkvmtkComputationalGeometry
            import vtkvmtkMiscPython as vtkvmtkMisc
        except ImportError:
            logging.error(_("Unable to import the SlicerVmtk libraries"))

        cleaner = vtk.vtkCleanPolyData()
        cleaner.SetInputData(inputNetworkPolyData)
        cleaner.Update()
        network = cleaner.GetOutput()
        network.BuildCells()
        network.BuildLinks(0)

        networkPoints = network.GetPoints()
        radiusArray = network.GetPointData().GetArray(self.radiusArrayName)

        startPointId = -1
        maxRadius = 0
        minDistance2 = 0

        endpointIds = vtk.vtkIdList()
        for i in range(network.GetNumberOfCells()):
            numberOfCellPoints = network.GetCell(i).GetNumberOfPoints()
            if numberOfCellPoints < 2:
                continue

            for pointIndex in [0, numberOfCellPoints - 1]:
                pointId = network.GetCell(i).GetPointId(pointIndex)
                pointCells = vtk.vtkIdList()
                network.GetPointCells(pointId, pointCells)
                if pointCells.GetNumberOfIds() == 1:
                    endpointIds.InsertUniqueId(pointId)
                    if startPointPosition is not None:
                        # find start point based on position
                        position = networkPoints.GetPoint(pointId)
                        distance2 = vtk.vtkMath.Distance2BetweenPoints(position, startPointPosition)
                        if startPointId < 0 or distance2 < minDistance2:
                            minDistance2 = distance2
                            startPointId = pointId
                    else:
                        # find start point based on radius
                        radius = radiusArray.GetValue(pointId)
                        if startPointId < 0 or radius > maxRadius:
                            maxRadius = radius
                            startPointId = pointId

        endpointPositions = []
        numberOfEndpointIds = endpointIds.GetNumberOfIds()
        if numberOfEndpointIds == 0:
            return endpointPositions
        # add the largest radius point first
        endpointPositions.append(networkPoints.GetPoint(startPointId))
        # add all the other points
        for pointIdIndex in range(numberOfEndpointIds):
            pointId = endpointIds.GetId(pointIdIndex)
            if pointId == startPointId:
                # already added
                continue
            endpointPositions.append(networkPoints.GetPoint(pointId))

        return endpointPositions

    def createCurveTreeFromCenterline(self, centerlinePolyData, centerlineCurveNode=None, centerlinePropertiesTableNode=None, curveSamplingDistance=1.0):

        import vtkvmtkComputationalGeometryPython as vtkvmtkComputationalGeometry

        branchExtractor = vtkvmtkComputationalGeometry.vtkvmtkCenterlineBranchExtractor()
        branchExtractor.SetInputData(centerlinePolyData)
        branchExtractor.SetBlankingArrayName(self.blankingArrayName)
        branchExtractor.SetRadiusArrayName(self.radiusArrayName)
        branchExtractor.SetGroupIdsArrayName(self.groupIdsArrayName)
        branchExtractor.SetCenterlineIdsArrayName(self.centerlineIdsArrayName)
        branchExtractor.SetTractIdsArrayName(self.tractIdsArrayName)
        branchExtractor.Update()
        centerlines = branchExtractor.GetOutput()

        mergeCenterlines = vtkvmtkComputationalGeometry.vtkvmtkMergeCenterlines()
        mergeCenterlines.SetInputData(centerlines)
        mergeCenterlines.SetRadiusArrayName(self.radiusArrayName)
        mergeCenterlines.SetGroupIdsArrayName(self.groupIdsArrayName)
        mergeCenterlines.SetCenterlineIdsArrayName(self.centerlineIdsArrayName)
        mergeCenterlines.SetTractIdsArrayName(self.tractIdsArrayName)
        mergeCenterlines.SetBlankingArrayName(self.blankingArrayName)
        mergeCenterlines.SetResamplingStepLength(curveSamplingDistance)
        mergeCenterlines.SetMergeBlanked(True)
        mergeCenterlines.Update()
        mergedCenterlines = mergeCenterlines.GetOutput()

        if centerlinePropertiesTableNode:
            centerlinePropertiesTableNode.RemoveAllColumns()

            # Cell index column
            numberOfCells = mergedCenterlines.GetNumberOfCells()
            cellIndexArray = vtk.vtkIntArray()
            cellIndexArray.SetName("CellId")
            cellIndexArray.SetNumberOfValues(numberOfCells)
            for cellIndex in range(numberOfCells):
                cellIndexArray.SetValue(cellIndex, cellIndex)
            centerlinePropertiesTableNode.GetTable().AddColumn(cellIndexArray)

            # Get average radius
            pointDataToCellData = vtk.vtkPointDataToCellData()
            pointDataToCellData.SetInputData(mergedCenterlines)
            pointDataToCellData.ProcessAllArraysOff()
            pointDataToCellData.AddPointDataArray(self.radiusArrayName)
            pointDataToCellData.Update()
            averageRadiusArray = pointDataToCellData.GetOutput().GetCellData().GetArray(self.radiusArrayName)
            centerlinePropertiesTableNode.GetTable().AddColumn(averageRadiusArray)

            # Get length, curvature, torsion, tortuosity
            centerlineBranchGeometry = vtkvmtkComputationalGeometry.vtkvmtkCenterlineBranchGeometry()
            centerlineBranchGeometry.SetInputData(mergedCenterlines)
            centerlineBranchGeometry.SetRadiusArrayName(self.radiusArrayName)
            centerlineBranchGeometry.SetGroupIdsArrayName(self.groupIdsArrayName)
            centerlineBranchGeometry.SetBlankingArrayName(self.blankingArrayName)
            centerlineBranchGeometry.SetLengthArrayName(self.lengthArrayName)
            centerlineBranchGeometry.SetCurvatureArrayName(self.curvatureArrayName)
            centerlineBranchGeometry.SetTorsionArrayName(self.torsionArrayName)
            centerlineBranchGeometry.SetTortuosityArrayName(self.tortuosityArrayName)
            centerlineBranchGeometry.SetLineSmoothing(False)
            #centerlineBranchGeometry.SetNumberOfSmoothingIterations(100)
            #centerlineBranchGeometry.SetSmoothingFactor(0.1)
            centerlineBranchGeometry.Update()
            centerlineProperties = centerlineBranchGeometry.GetOutput()
            for columnName in [self.lengthArrayName, self.curvatureArrayName, self.torsionArrayName, self.tortuosityArrayName]:
                centerlinePropertiesTableNode.GetTable().AddColumn(centerlineProperties.GetPointData().GetArray(columnName))

            # Get branch start and end positions
            startPointPositions = vtk.vtkDoubleArray()
            startPointPositions.SetName("StartPointPosition")
            endPointPositions = vtk.vtkDoubleArray()
            endPointPositions.SetName("EndPointPosition")
            for positions in [startPointPositions, endPointPositions]:
                positions.SetNumberOfComponents(3)
                positions.SetComponentName(0, "R")
                positions.SetComponentName(1, "A")
                positions.SetComponentName(2, "S")
                positions.SetNumberOfTuples(numberOfCells)
            for cellIndex in range(numberOfCells):
                pointIds = mergedCenterlines.GetCell(cellIndex).GetPointIds()
                startPointPosition = [0, 0, 0]
                if pointIds.GetNumberOfIds() > 0:
                    mergedCenterlines.GetPoint(pointIds.GetId(0), startPointPosition)
                if pointIds.GetNumberOfIds() > 1:
                    endPointPosition = [0, 0, 0]
                    mergedCenterlines.GetPoint(pointIds.GetId(pointIds.GetNumberOfIds()-1), endPointPosition)
                else:
                    endPointPosition = startPointPosition
                startPointPositions.SetTuple3(cellIndex, *startPointPosition)
                endPointPositions.SetTuple3(cellIndex, *endPointPosition)
            centerlinePropertiesTableNode.GetTable().AddColumn(startPointPositions)
            centerlinePropertiesTableNode.GetTable().AddColumn(endPointPositions)

            centerlinePropertiesTableNode.GetTable().Modified()

        if centerlineCurveNode:
            self.addCenterlineCurves(mergedCenterlines, centerlineCurveNode)

    def addCenterlineCurves(self, mergedCenterlines, centerlineCurveNode):
        # Delete existing children of the output markups curve
        shNode = slicer.vtkMRMLSubjectHierarchyNode.GetSubjectHierarchyNode(slicer.mrmlScene)
        curveItem = shNode.GetItemByDataNode(centerlineCurveNode)
        shNode.RemoveItemChildren(curveItem)
        # Add centerline widgets
        self.processedCellIds = []
        self._addCenterline(mergedCenterlines, replaceCurve=centerlineCurveNode)

    def _addCurveMeasurementArray(self, curveNode, radiusArray):
        try:
            # Add radius as curve measurement
            radiusMeasurement = curveNode.GetMeasurement(radiusArray.GetName())
            if not radiusMeasurement:
                radiusMeasurement = slicer.vtkMRMLStaticMeasurement()
                radiusMeasurement.SetName(radiusArray.GetName())
                radiusMeasurement.SetUnits('mm')
                radiusMeasurement.SetPrintFormat('') # Prevent from showing up in subject hierarchy Description column
                radiusMeasurement.SetControlPointValues(radiusArray)
                curveNode.AddMeasurement(radiusMeasurement)
            else:
                radiusMeasurement.SetControlPointValues(radiusArray)
        except:
            # This Slicer version does not support curve measurements
            pass

    def _addCenterline(self, mergedCenterlines, baseName=None, cellId=0, parentItem=None, replaceCurve=None):
        # Add current cell as a curve node
        assignAttribute = vtk.vtkAssignAttribute()
        assignAttribute.SetInputData(mergedCenterlines)
        assignAttribute.Assign(self.groupIdsArrayName, vtk.vtkDataSetAttributes.SCALARS, vtk.vtkAssignAttribute.CELL_DATA)

        thresholder = vtk.vtkThreshold()
        thresholder.SetInputConnection(assignAttribute.GetOutputPort())
        groupId = mergedCenterlines.GetCellData().GetArray(self.groupIdsArrayName).GetValue(cellId)
        thresholder.SetLowerThreshold(groupId - 0.5)
        thresholder.SetUpperThreshold(groupId + 0.5)
        thresholder.Update()

        if replaceCurve:
            # update existing curve widget
            curveNode = replaceCurve
            if baseName is None:
                baseName = curveNode.GetName()
                # Parse name, if it ends with a number in a parenthesis ("branch (1)") then assume it contains
                # the cell index and remove it to get the base name
                import re
                matched = re.match(r"(.+) \([0-9]+\)", baseName)
                if matched:
                    baseName = matched[1]
            curveNode.SetName("{0} ({1})".format(baseName, cellId))
        else:
            if baseName is None:
                baseName = "branch"
            curveNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsCurveNode", "{0} ({1})".format(baseName, cellId))
            curveNode.CreateDefaultDisplayNodes()
            colorNode = slicer.mrmlScene.GetNodeByID("vtkMRMLColorTableNodeRandom")
            color = [0.5, 0.5, 0.5, 1.0]
            colorNode.GetColor(cellId, color)
            curveNode.GetDisplayNode().SetSelectedColor(color[0:3])
            curveNode.SetNumberOfPointsPerInterpolatingSegment(1)

        curveNode.SetAttribute("CellId", str(cellId))
        curveNode.SetAttribute("GroupId", str(groupId))

        # Add control points in the order as appears in the cell (line) because the point IDs are not in the
        # correct order (the branching points always have the highest ID).
        curveNode.SetControlPointPositionsWorld(thresholder.GetOutput().GetCell(0).GetPoints())

        self._addCurveMeasurementArray(curveNode, thresholder.GetOutput().GetPointData().GetArray('Radius'))

        slicer.modules.markups.logic().SetAllControlPointsVisibility(curveNode, False)
        slicer.app.processEvents()
        shNode = slicer.vtkMRMLSubjectHierarchyNode.GetSubjectHierarchyNode(slicer.mrmlScene)
        curveItem = shNode.GetItemByDataNode(curveNode)
        if parentItem is not None:
            shNode.SetItemParent(curveItem, parentItem)
        # Add connecting cells
        self.processedCellIds.append(cellId)
        cellPoints = mergedCenterlines.GetCell(cellId).GetPointIds()
        endPointIndex = cellPoints.GetId(cellPoints.GetNumberOfIds() - 1)
        numberOfCells = mergedCenterlines.GetNumberOfCells()
        branchIndex = 0
        for neighborCellIndex in range(numberOfCells):
            if neighborCellIndex in self.processedCellIds:
                continue
            if endPointIndex != mergedCenterlines.GetCell(neighborCellIndex).GetPointIds().GetId(0):
                continue
            branchIndex += 1
            self._addCenterline(mergedCenterlines, baseName, neighborCellIndex, curveItem)

    def addNetworkProperties(self, networkPolyData, networkPropertiesTableNode):
        networkPropertiesTableNode.RemoveAllColumns()

        # Cell index column
        numberOfCells = networkPolyData.GetNumberOfCells()
        cellIndexArray = vtk.vtkIntArray()
        cellIndexArray.SetName("CellId")
        cellIndexArray.SetNumberOfValues(numberOfCells)
        for cellIndex in range(numberOfCells):
            cellIndexArray.SetValue(cellIndex, cellIndex)
        networkPropertiesTableNode.GetTable().AddColumn(cellIndexArray)

        # Add length
        lengthArray = networkPolyData.GetCellData().GetArray(self.lengthArrayName)
        if not lengthArray:
            raise ValueError(_("Network polydata does not contain length cell array"))
        networkPropertiesTableNode.GetTable().AddColumn(lengthArray)

        # Add average radius, curvature, torsion values
        for columnName in [self.radiusArrayName, self.curvatureArrayName, self.torsionArrayName]:
            pointDataToCellData = vtk.vtkPointDataToCellData()
            pointDataToCellData.SetInputData(networkPolyData)
            pointDataToCellData.ProcessAllArraysOff()
            pointDataToCellData.AddPointDataArray(columnName)
            pointDataToCellData.Update()
            averageArray = pointDataToCellData.GetOutput().GetCellData().GetArray(columnName)
            if not averageArray:
                raise ValueError(_("Failed to compute array ") + columnName)
            networkPropertiesTableNode.GetTable().AddColumn(averageArray)

        # Add tortuosity
        tortuosityArray = networkPolyData.GetCellData().GetArray(self.tortuosityArrayName)
        if not tortuosityArray:
            raise ValueError(_("Network polydata does not contain length cell array"))
        networkPropertiesTableNode.GetTable().AddColumn(tortuosityArray)

        # Add branch start and end positions
        startPointPositions = vtk.vtkDoubleArray()
        startPointPositions.SetName("StartPointPosition")
        endPointPositions = vtk.vtkDoubleArray()
        endPointPositions.SetName("EndPointPosition")
        for positions in [startPointPositions, endPointPositions]:
            positions.SetNumberOfComponents(3)
            positions.SetComponentName(0, "R")
            positions.SetComponentName(1, "A")
            positions.SetComponentName(2, "S")
            positions.SetNumberOfTuples(numberOfCells)
        for cellIndex in range(numberOfCells):
            pointIds = networkPolyData.GetCell(cellIndex).GetPointIds()
            startPointPosition = [0, 0, 0]
            if pointIds.GetNumberOfIds() > 0:
                networkPolyData.GetPoint(pointIds.GetId(0), startPointPosition)
            if pointIds.GetNumberOfIds() > 1:
                endPointPosition = [0, 0, 0]
                networkPolyData.GetPoint(pointIds.GetId(pointIds.GetNumberOfIds()-1), endPointPosition)
            else:
                endPointPosition = startPointPosition
            startPointPositions.SetTuple3(cellIndex, *startPointPosition)
            endPointPositions.SetTuple3(cellIndex, *endPointPosition)
        networkPropertiesTableNode.GetTable().AddColumn(startPointPositions)
        networkPropertiesTableNode.GetTable().AddColumn(endPointPositions)

        networkPropertiesTableNode.GetTable().Modified()


    def addNetworkCurves(self, networkPolyData, centerlineCurveNode, baseName=None):
        shNode = slicer.vtkMRMLSubjectHierarchyNode.GetSubjectHierarchyNode(slicer.mrmlScene)
        parentItem = shNode.GetItemByDataNode(centerlineCurveNode)

        # remove old children
        shNode.RemoveItemChildren(parentItem)

        if baseName is None:
            baseName = centerlineCurveNode.GetName()

        colorNode = slicer.mrmlScene.GetNodeByID("vtkMRMLColorTableNodeRandom")
        numberOfCells = networkPolyData.GetNumberOfCells()
        slicer.app.pauseRender()
        try:
            radiusArray = networkPolyData.GetPointData().GetArray('Radius')
            for cellId in range(numberOfCells):
                # Create curve node
                curveNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsCurveNode", "{0} ({1})".format(baseName, cellId))
                curveNode.CreateDefaultDisplayNodes()
                color = [0.5, 0.5, 0.5, 1.0]
                colorNode.GetColor(cellId, color)
                curveNode.GetDisplayNode().SetSelectedColor(color[0:3])
                curveNode.SetNumberOfPointsPerInterpolatingSegment(1)
                # Add to subject hierarchy
                curveItem = shNode.GetItemByDataNode(curveNode)
                shNode.SetItemParent(curveItem, parentItem)

                # Add point positions and radius array
                radiusMeasurementArray = vtk.vtkDoubleArray()
                radiusMeasurementArray.SetName('Radius')
                curveNode.SetAttribute("CellId", str(cellId))
                cellPoints = networkPolyData.GetCell(cellId).GetPointIds()
                numberOfCellCurvePoints = cellPoints.GetNumberOfIds()
                for cellPointIdIndex in range(numberOfCellCurvePoints):
                    pointId = cellPoints.GetId(cellPointIdIndex)
                    curveNode.AddControlPointWorld(vtk.vtkVector3d(networkPolyData.GetPoint(pointId)))
                    radiusMeasurementArray.InsertNextValue(radiusArray.GetValue(pointId))

                self._addCurveMeasurementArray(curveNode, radiusMeasurementArray)

                slicer.modules.markups.logic().SetAllControlPointsVisibility(curveNode, False)
        finally:
            slicer.app.resumeRender()


#
# ExtractCenterlineTest
#

class ExtractCenterlineTest(ScriptedLoadableModuleTest):
    """A smoke test, for Reload and Test and for the ctest that runs this file.

    It drives the module the way a user does: the inputs and outputs are put on a parameter node,
    the parameter node is set in the GUI, and then the buttons are pressed - Auto-detect endpoints
    and Apply - rather than the logic being called behind the widget's back. What the widget does
    between the two is then part of what is tested, which is where a broken reference in a button
    handler shows up.

    It leaves the centerline in the scene, so that Clip Vessel has something to be pointed at
    straight afterwards. The surface it works on is the one ClipVesselTest uses, so the two run
    one after the other.

    Before it, a quick check that switching between parameter sets in the panel leaves each with
    its own nodes and settings.

    The options are covered in Testing/Python, as separate files so that a failure names the
    behaviour that broke rather than the one long run it happened during.

    Uses ScriptedLoadableModuleTest base class, available at:
    https://github.com/Slicer/Slicer/blob/master/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def setUp(self):
        """ Do whatever is needed to reset the state - typically a scene clear will be enough.
        """
        slicer.mrmlScene.Clear(0)

    def runTest(self):
        """Run as few or as many tests as needed here.
        """
        self.setUp()
        self.test_ExtractCenterlineParameterSets()
        # Last, so that the scene it leaves is the one Clip Vessel finds.
        self.setUp()
        self.test_ExtractCenterline1()

    def moduleWidget(self):
        """The module's own widget, the one the application drives.

        Slicer builds it, parents it, gives it the scene and runs setup(), so this is the same
        object a user has in front of them. Selecting the module is what normally builds it, but
        that needs the module selector in the main window, which a test run started with
        --no-main-window has not got; getModuleWidget builds the representation on demand either
        way, so the selection is best effort.
        """
        try:
            slicer.util.selectModule("ExtractCenterline")
        except RuntimeError:
            pass
        return slicer.util.getModuleWidget("ExtractCenterline")

    def test_ExtractCenterlineParameterSets(self):
        """Switching between parameter sets leaves each with its own nodes and settings.

        A scene that extracts two centerlines holds two parameter sets, each pointing at its own
        surface and outputs. Showing one in the panel must not write into it what the panel
        showed before, or Apply then writes one surface's centerline over the other's outputs.
        Nothing is computed, so the nodes need no data.
        """
        self.delayDisplay("Starting the parameter set test")

        widget = self.moduleWidget()

        outputClassNames = {
            "EndPoints": "vtkMRMLMarkupsFiducialNode",
            "NetworkModel": "vtkMRMLModelNode",
            "NetworkCurve": "vtkMRMLMarkupsCurveNode",
            "NetworkProperties": "vtkMRMLTableNode",
            "CenterlineModel": "vtkMRMLModelNode",
            "CenterlineCurve": "vtkMRMLMarkupsCurveNode",
            "CenterlineProperties": "vtkMRMLTableNode",
            "PreprocessedSurface": "vtkMRMLModelNode",
            "MeshErrors": "vtkMRMLMarkupsFiducialNode",
            "VoronoiDiagram": "vtkMRMLModelNode",
        }

        # The second set's input is a segment, and not the first one, so that a segment the
        # segment selector picks by itself would show.
        segmentationNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLSegmentationNode", "Vessels")
        segmentationNode.GetSegmentation().AddEmptySegment("first", "first")
        segmentationNode.GetSegmentation().AddEmptySegment("second", "second")
        inputs = [
            (slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", "Surface 1"), ""),
            (segmentationNode, "second"),
        ]

        # Settings that differ in every value between the two sets.
        settings = [
            {"TargetNumberOfPoints": 5000.0, "DecimationAggressiveness": 4.0, "CurveSamplingDistance": 1.0,
             "PreprocessInputSurface": "true", "SubdivideInputSurface": "false"},
            {"TargetNumberOfPoints": 8000.0, "DecimationAggressiveness": 6.5, "CurveSamplingDistance": 0.5,
             "PreprocessInputSurface": "false", "SubdivideInputSurface": "true"},
        ]

        # Each set is made, shown, and then filled in while it is shown, as a user picking its
        # nodes in the panel does.
        parameterSets = []
        for index, ((inputNode, segmentId), setting) in enumerate(zip(inputs, settings), start=1):
            references = {"InputSurface": inputNode}
            for roleName, className in outputClassNames.items():
                references[roleName] = slicer.mrmlScene.AddNewNodeByClass(className, f"{roleName} {index}")

            parameterNode = slicer.vtkMRMLScriptedModuleNode()
            parameterNode.SetName(f"ExtractCenterline {index}")
            parameterNode.SetAttribute("ModuleName", "ExtractCenterline")
            slicer.mrmlScene.AddNode(parameterNode)
            widget.ui.parameterNodeSelector.setCurrentNode(parameterNode)

            for roleName, node in references.items():
                parameterNode.SetNodeReferenceID(roleName, node.GetID())
            parameterNode.SetParameter("InputSegmentID", segmentId)
            for parameterName, value in setting.items():
                parameterNode.SetParameter(parameterName, str(value))
            parameterSets.append((parameterNode, references, segmentId, setting))

        def differences(parameterNode, references, segmentId, setting):
            """What the parameter node, or the panel showing it, holds that it was not given."""
            found = []
            for roleName, node in references.items():
                referenced = parameterNode.GetNodeReference(roleName)
                if referenced is not node:
                    found.append(f"{roleName} is {referenced.GetName() if referenced else None}, not {node.GetName()}")
            for nodeSelector, roleName in widget.nodeSelectors:
                shown = nodeSelector.currentNode()
                if shown is not references[roleName]:
                    found.append(f"the panel shows {shown.GetName() if shown else None} as {roleName}")
            if parameterNode.GetParameter("InputSegmentID") != segmentId:
                found.append(f"InputSegmentID is {parameterNode.GetParameter('InputSegmentID')!r}, not {segmentId!r}")
            for parameterName, value in setting.items():
                stored = parameterNode.GetParameter(parameterName)
                if isinstance(value, float) and stored and abs(float(stored) - value) < 1e-6:
                    continue
                if stored != value:
                    found.append(f"{parameterName} is {stored!r}, not {value!r}")
            return found

        # The second set is on show. Back to the first, and between the two once more: each has to
        # come back as it was left.
        for parameterNode, references, segmentId, setting in parameterSets + parameterSets:
            widget.ui.parameterNodeSelector.setCurrentNode(parameterNode)
            self.assertIs(widget.ui.parameterNodeSelector.currentNode(), parameterNode)
            found = differences(parameterNode, references, segmentId, setting)
            if found:
                self.fail(f"switching to {parameterNode.GetName()} changed it:\n  " + "\n  ".join(found))

        # What is changed in the panel still reaches the set on show.
        centerlineModelNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", "Another centerline")
        widget.ui.outputCenterlineModelSelector.setCurrentNode(centerlineModelNode)
        widget.ui.decimationAggressivenessWidget.value = 9.0
        self.assertIs(parameterNode.GetNodeReference("CenterlineModel"), centerlineModelNode)
        self.assertEqual(float(parameterNode.GetParameter("DecimationAggressiveness")), 9.0)

        self.delayDisplay("Test passed. Each parameter set kept its own nodes and settings.")

    def test_ExtractCenterline1(self):
        """Extract a centerline from a real vessel, and leave it in the scene ready to be clipped."""
        self.delayDisplay("Starting the test")

        import SampleData
        inputSurfaceModelNode = SampleData.downloadFromURL(
            fileNames="aorta-surface.stl",
            nodeNames="aorta-surface",
            uris="https://raw.githubusercontent.com/vmtk/vmtk-test-data/master/input/aorta-surface.stl")[0]
        self.assertGreater(inputSurfaceModelNode.GetPolyData().GetNumberOfPoints(), 0)

        # The parameter node first, and filled in before anything can look at it: the module's
        # parameter node selector picks up a node of its own class as soon as one is in the scene,
        # and reads every parameter off it the moment it does. One that has not had its defaults
        # set yet is read as empty strings.
        logic = ExtractCenterlineLogic()
        parameterNode = logic.getParameterNode()
        logic.setDefaultParameters(parameterNode)

        widget = self.moduleWidget()

        # The outputs a user picks in the Outputs section. Every one of them is optional, and the
        # module does the work each is asked for and no more, so asking for all of them is what
        # puts the whole pipeline through its paces.
        outputs = [
            ("PreprocessedSurface", "vtkMRMLModelNode", "Preprocessed surface"),
            ("MeshErrors", "vtkMRMLMarkupsFiducialNode", "Mesh errors"),
            ("NetworkModel", "vtkMRMLModelNode", "Network model"),
            ("NetworkCurve", "vtkMRMLMarkupsCurveNode", "Network curve"),
            ("NetworkProperties", "vtkMRMLTableNode", "Network properties"),
            ("CenterlineModel", "vtkMRMLModelNode", inputSurfaceModelNode.GetName() + " centerline"),
            ("CenterlineCurve", "vtkMRMLMarkupsCurveNode", "Centerline curve"),
            ("CenterlineProperties", "vtkMRMLTableNode", "Centerline properties"),
            ("VoronoiDiagram", "vtkMRMLModelNode", "Voronoi diagram"),
        ]
        outputNodes = {}
        for roleName, className, nodeName in outputs:
            outputNodes[roleName] = slicer.mrmlScene.AddNewNodeByClass(className, nodeName)

        # Everything the user would set, put on the parameter node rather than into the widgets:
        # the parameter node is what the module reads, and what a saved scene restores.
        parameterNode.SetNodeReferenceID("InputSurface", inputSurfaceModelNode.GetID())
        for roleName, node in outputNodes.items():
            parameterNode.SetNodeReferenceID(roleName, node.GetID())
        # Decimating first is what makes the centerline extraction affordable: it works on a
        # Voronoi diagram of the surface, which grows with the number of points.
        parameterNode.SetParameter("PreprocessInputSurface", "true")
        parameterNode.SetParameter("SubdivideInputSurface", "false")
        parameterNode.SetParameter("TargetNumberOfPoints", "5000")
        parameterNode.SetParameter("DecimationAggressiveness", "4.0")
        parameterNode.SetParameter("CurveSamplingDistance", "1.0")

        # ...and then shown in the GUI, which is what the parameter node selector at the top of
        # the module does. From here on the widget is driven by its own buttons.
        widget.setParameterNode(parameterNode)
        self.assertIs(widget.ui.parameterNodeSelector.currentNode(), parameterNode,
                      "the parameter node was not shown in the module")
        self.assertIs(widget.ui.inputSurfaceSelector.currentNode(), inputSurfaceModelNode,
                      "the input surface did not reach the GUI")

        # "Auto-detect endpoints": the module finds the vessel ends from the network and makes
        # the markups node to put them in, since none was chosen.
        self.delayDisplay("Auto-detecting the endpoints")
        widget.onAutoDetectEndPoints()

        endPointsMarkupsNode = parameterNode.GetNodeReference("EndPoints")
        self.assertIsNotNone(endPointsMarkupsNode, "auto-detection made no endpoints node")
        # The aorta surface has one inlet and two iliac outlets
        self.assertGreaterEqual(endPointsMarkupsNode.GetNumberOfControlPoints(), 3)

        # "Apply": preprocess, look for mesh errors, extract the network, then the centerline.
        self.delayDisplay("Applying")
        widget.onApplyButton()

        preprocessedPolyData = outputNodes["PreprocessedSurface"].GetPolyData()
        self.assertIsNotNone(preprocessedPolyData)
        self.assertGreater(preprocessedPolyData.GetNumberOfPoints(), 0)
        self.assertLess(preprocessedPolyData.GetNumberOfPoints(),
                        inputSurfaceModelNode.GetPolyData().GetNumberOfPoints(),
                        "the surface was not decimated")

        networkPolyData = outputNodes["NetworkModel"].GetPolyData()
        self.assertIsNotNone(networkPolyData)
        self.assertGreater(networkPolyData.GetNumberOfPoints(), 0)
        self.assertGreater(outputNodes["NetworkProperties"].GetTable().GetNumberOfRows(), 0)

        centerlinePolyData = outputNodes["CenterlineModel"].GetPolyData()
        self.assertIsNotNone(centerlinePolyData)
        self.assertGreater(centerlinePolyData.GetNumberOfPoints(), 0)
        self.assertGreater(centerlinePolyData.GetNumberOfCells(), 0)
        # The radius is what everything downstream is built on: Clip Vessel sizes its clip planes
        # by it, and the curve tree reports it as a measurement.
        self.assertIsNotNone(centerlinePolyData.GetPointData().GetArray("Radius"),
                             "the centerline carries no radius")
        self.assertGreater(outputNodes["VoronoiDiagram"].GetPolyData().GetNumberOfPoints(), 0)
        self.assertGreater(outputNodes["CenterlineProperties"].GetTable().GetNumberOfRows(), 0)
        self.assertGreater(outputNodes["CenterlineCurve"].GetNumberOfControlPoints(), 1)

        # The centerline is what Clip Vessel is pointed at, so it is the one left visible.
        centerlineModelNode = outputNodes["CenterlineModel"]
        centerlineModelNode.CreateDefaultDisplayNodes()
        centerlineModelNode.GetDisplayNode().SetVisibility(True)
        centerlineModelNode.GetDisplayNode().SetLineWidth(3)

        self.delayDisplay("Test passed. The scene holds the centerline, ready to be clipped.")

