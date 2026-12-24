import "../common" as WiFi
import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts
import QtQuick3D
import QtQuick3D.AssetUtils
import "../../common" as Common

Common.ESPARGOSApplication {
    id: window
    receiverDrawerComponent: Component { WiFi.WiFiTransceiverDrawer {} }
    visible: true
    minimumWidth: 1024
    minimumHeight: 768

    color: "#11191e"
    title: "3D Radiation Pattern"

    appDrawerComponent: Component {
        Common.AppDrawer {
            Button {
                Layout.columnSpan: 2
                Layout.fillWidth: true
                text: "Reset view"
                font.capitalization: Font.MixedCase
                onClicked: {
                    cameraYaw = -20
                    cameraPitch = 25
                    cameraDistance = 300
                }
            }
        }
    }

    // --- Camera orbit state ---
    property real cameraYaw: -20
    property real cameraPitch: 25
    property real cameraDistance: 300

    // --- 3D View ---
    View3D {
        id: view3d
        anchors.fill: parent

        environment: SceneEnvironment {
            clearColor: "#11191e"
            backgroundMode: SceneEnvironment.Color
            antialiasingMode: SceneEnvironment.MSAA
            antialiasingQuality: SceneEnvironment.High
        }

        // Camera on an orbit around the origin
        PerspectiveCamera {
            id: camera
            fieldOfView: 60
            clipNear: 1
            clipFar: 2000

            position: {
                var yawRad = cameraYaw * Math.PI / 180
                var pitchRad = cameraPitch * Math.PI / 180
                var x = cameraDistance * Math.cos(pitchRad) * Math.sin(yawRad)
                var y = cameraDistance * Math.sin(pitchRad)
                var z = cameraDistance * Math.cos(pitchRad) * Math.cos(yawRad)
                return Qt.vector3d(x, y, z)
            }

            eulerRotation: {
                return Qt.vector3d(-cameraPitch, cameraYaw, 0)
            }
        }

        // Lighting
        DirectionalLight {
            eulerRotation: Qt.vector3d(-30, -30, 0)
            brightness: 0.8
            ambientColor: Qt.rgba(0.3, 0.3, 0.3, 1.0)
        }

        DirectionalLight {
            eulerRotation: Qt.vector3d(30, 150, 0)
            brightness: 0.4
        }

        // Array board 3D models
        Node {
            visible: backend.showArray

            Repeater3D {
                model: backend.boardPlacements
                Node {
                    // Board placement in combined array
                    position: Qt.vector3d(modelData.x, modelData.y, 0)
                    eulerRotation: Qt.vector3d(0, 0, modelData.z_rot)
                    RuntimeLoader {
                        source: backend.arrayModelSource
                        // Shift from corner origin to board center
                        position: Qt.vector3d(backend.arrayModelOriginOffset.y, backend.arrayModelOriginOffset.x, 0)
                        // Rotate to face boresight (Z axis)
                        eulerRotation: Qt.vector3d(-90, 0, 0)
                        scale: Qt.vector3d(backend.arrayModelScale, backend.arrayModelScale, backend.arrayModelScale)
                    }
                }
            }
        }

        // Coordinate axes helper
        Node {
            visible: backend.showAxes

            // X axis (red)
            Model {
                source: "#Cylinder"
                scale: Qt.vector3d(0.005, 0.6, 0.005)
                position: Qt.vector3d(30, 0, 0)
                eulerRotation: Qt.vector3d(0, 0, -90)
                materials: DefaultMaterial { diffuseColor: "#ff3333" }
            }
            // Y axis (green)
            Model {
                source: "#Cylinder"
                scale: Qt.vector3d(0.005, 0.6, 0.005)
                position: Qt.vector3d(0, 30, 0)
                materials: DefaultMaterial { diffuseColor: "#33ff33" }
            }
            // Z axis (blue)
            Model {
                source: "#Cylinder"
                scale: Qt.vector3d(0.005, 0.6, 0.005)
                position: Qt.vector3d(0, 0, 30)
                eulerRotation: Qt.vector3d(90, 0, 0)
                materials: DefaultMaterial { diffuseColor: "#3377ff" }
            }
        }

        // Radiation pattern mesh
        Model {
            id: patternModel
            geometry: patternGeometry
            materials: [
                PrincipledMaterial {
                    lighting: PrincipledMaterial.NoLighting
                    vertexColorsEnabled: true
                    alphaMode: PrincipledMaterial.Opaque
                    cullMode: PrincipledMaterial.NoCulling
                }
            ]
        }
    }

    // Pinch to zoom. The MouseArea must be inside, otherwise the PinchArea takes the touches meant for rotating.
    PinchArea {
        anchors.fill: parent
        property real startDistance: 0

        onPinchStarted: {
            startDistance = cameraDistance
        }

        onPinchUpdated: (pinch) => {
            cameraDistance = Math.max(50, Math.min(800, startDistance / pinch.scale))
        }

        // Mouse / touch interaction for orbit camera
        MouseArea {
            id: dragArea
            anchors.fill: parent
            acceptedButtons: Qt.LeftButton | Qt.RightButton

            property real lastX: 0
            property real lastY: 0

            onPressed: (mouse) => {
                lastX = mouse.x
                lastY = mouse.y
            }

            onPositionChanged: (mouse) => {
                var dx = mouse.x - lastX
                var dy = mouse.y - lastY
                lastX = mouse.x
                lastY = mouse.y

                if (mouse.buttons & Qt.LeftButton) {
                    cameraYaw += dx * 0.3
                    cameraPitch = Math.max(-89, Math.min(89, cameraPitch + dy * 0.3))
                }
            }

            onWheel: (wheel) => {
                var delta = wheel.angleDelta.y / 120
                cameraDistance = Math.max(50, Math.min(800, cameraDistance - delta * 20))
            }
        }
    }

    // Update timer
    Timer {
        interval: 1000 / 30
        running: !backend.initializing
        repeat: true
        onTriggered: backend.updateRequest()
    }
}
