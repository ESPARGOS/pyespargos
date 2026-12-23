import QtQuick
import QtMultimedia
import QtQuick.Controls
import QtQuick.Layouts

Rectangle {
    property int updateInterval: overlayModel.polarizationVisible ? 33 : 50
	color: "black"

	CaptureSession {
		id: captureSession
		camera: CameraView.enabled ? WebCam : null
		videoOutput: videoOutput
	}

	VideoOutput {
		id: videoOutput
        objectName: "cameraVideo"
        anchors.fill: parent
	}

	ShaderEffect {
		id: spatialSpectrumShader
		width: CameraView.enabled && videoOutput.contentRect.width > 0 ? videoOutput.contentRect.width : parent.width
		height: CameraView.enabled && videoOutput.contentRect.height > 0 ? videoOutput.contentRect.height : parent.height
		anchors.verticalCenter: videoOutput.verticalCenter
		anchors.horizontalCenter: videoOutput.horizontalCenter

        property variant spatialSpectrumCanvasSource: Image {
            source: overlayModel.spatialImageSource
            visible: false
            cache: false
            smooth: true
        }
        property variant polarizationCanvasSource: Image {
            source: overlayModel.polarizationImageSource
            visible: false
            cache: false
            smooth: true
        }

		mesh: GridMesh {
			// Polarization is sampled at vertices. Direction colors use interpolated UVs.
			resolution: spatialSpectrumShader.polarizationVisible ? Qt.size(180, 90) : Qt.size(64, 32)
		}

		vertexShader: "spatialspectrum_vert.qsb"

		property bool rawBeamspace: overlayModel.visualizationSpace === "beamspace"
		property bool flipCamera: CameraView.flipCamera
		property bool flipOverlay: CameraView.flipOverlay
		property vector2d fov: Qt.vector2d(CameraView.fovAzimuth, CameraView.fovElevation)
		property real time: 0
		Timer {
			interval: 16
			repeat: true
			property real lastTick: 0
			running: spatialSpectrumShader.polarizationVisible && overlayModel.polarizationSpeed > 0
			onRunningChanged: lastTick = Date.now()
			// Explicit pacing also bounds GPU work when swap waiting is disabled.
			onTriggered: {
				const now = Date.now()
				const elapsed = Math.min(0.1, (now - lastTick) / 1000)
				lastTick = now
				spatialSpectrumShader.time = (spatialSpectrumShader.time
					+ Math.PI * overlayModel.polarizationSpeed * elapsed) % (2 * Math.PI)
			}
		}
		property bool polarizationVisible: overlayModel.polarizationVisible
        property int renderStyle: overlayModel.renderStyle
		property vector2d polarizationTexelSize: Qt.vector2d(1.0 / overlayModel.resolutionAzimuth, 1.0 / overlayModel.resolutionElevation)
		property real gridSpacing: overlayModel.gridSpacing
		// In device pixels, like the grid spacing
		property vector2d overlaySize: Qt.vector2d(width * Screen.devicePixelRatio, height * Screen.devicePixelRatio)
		property real azimuthCorrection: overlayModel.azimuth_correction
		property real elevationCorrection: overlayModel.elevation_correction

		fragmentShader: "spatialspectrum.qsb"

		// This is the source for the webcam image
		property variant cameraImage: ShaderEffectSource {
			sourceItem: videoOutput;
			sourceRect: videoOutput.contentRect;
			hideSource: true
			smooth: false
		}
	}

    Image {
        objectName: "beamspaceAxes"
        x: spatialSpectrumShader.x
        y: spatialSpectrumShader.y
        width: spatialSpectrumShader.width
        height: spatialSpectrumShader.height
        visible: overlayModel.visualizationSpace === "beamspace"
        // Positive azimuth is on the left, unless the overlay is flipped
        source: CameraView.flipOverlay ? "img/beamspace_transform_flipped.svg" : "img/beamspace_transform.svg"
        sourceSize: Qt.size(width, height)
        fillMode: Image.Stretch
    }

    Repeater {
        model: overlayModel.markers.length
        Item {
            id: directionMarker
            required property int index
            // Numeric models keep their delegates while a direction moves.
            // During removal the final delegate may briefly outlive its entry.
            readonly property var point: overlayModel.markers[index] ?? ({x: 0, y: 0, label: "", offscreen: false, rotation: 0})
            x: spatialSpectrumShader.x + point.x * spatialSpectrumShader.width
            y: spatialSpectrumShader.y + point.y * spatialSpectrumShader.height
            Rectangle { visible: !parent.point.offscreen; anchors.centerIn: parent; width: 16; height: 16; radius: 8; color: "transparent"; border.color: "#e9fbff" }
            Text { visible: parent.point.offscreen; anchors.centerIn: parent; text: "➤"; rotation: parent.point.rotation; color: "#ffd970"; font.pixelSize: 22 }
            Rectangle {
                x: directionMarker.point.x > 0.7 ? -width - 12 : 12
                y: directionMarker.point.y * spatialSpectrumShader.height < height + 10 ? 10 : -height - 10
                width: directionLabel.implicitWidth + 8
                height: directionLabel.implicitHeight + 6
                color: "#c0182229"
                radius: 3
                Text {
                    id: directionLabel
                    anchors.centerIn: parent
                    text: directionMarker.point.label
                    color: directionMarker.point.offscreen ? "#ffd970" : "white"
                    font.pixelSize: 13
                }
            }
        }
    }

    Timer { interval: parent.updateInterval; repeat: true; running: !backend.initializing; onTriggered: backend.updateSpatialSpectrum() }

}
