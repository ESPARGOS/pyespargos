import QtQuick
import QtQuick3D
import "."

// The boards of a setup in 3D. Waves arrive from where the pointer is, and the
// antennas light up with the phase that such a wave would have at each of them.
Item {
    id: scene
    property var tiles: []
    property bool searching: false
    property bool frontal: false         // for placing boards: fixed view, always labelled
    property var labels: ({})            // board name -> text
    property bool active: true
    property bool interactive: true
    property real offsetX: 0             // moves the array away from the middle, in pixels
    property real offsetY: 0
    readonly property var meshes: launcher3d.createMeshes()
    signal boardClicked(string board, string host)

    readonly property real cell: 60      // antenna spacing in mm
    readonly property real columns: Math.max(1, ...tiles.map(t => t.x + t.columns))
    readonly property real rows: Math.max(1, ...tiles.map(t => t.y + t.rows))
    readonly property real fit: {
        const tangent = Math.tan(camera.fieldOfView * Math.PI / 360)
        const margin = frontal ? 1.12 : 1.35
        return margin * Math.max(rows * cell / 2 / tangent, columns * cell / 2 / tangent / Math.max(0.2, (width - 2 * Math.abs(offsetX)) / Math.max(1, height))) + 30
    }

    // Where the waves come from, as the sine of azimuth and elevation
    property real driftTime: 0
    NumberAnimation on driftTime { from: 0; to: 2 * Math.PI; duration: 19000; loops: Animation.Infinite; running: scene.active && scene.visible }
    readonly property point pointer: mouse.containsMouse && !frontal
        ? Qt.point(Math.max(-0.75, Math.min(0.75, ((mouse.mouseX - offsetX) / width - 0.5) * 1.7)), Math.max(-0.75, Math.min(0.75, (0.5 - (mouse.mouseY - offsetY) / height) * 1.7)))
        : Qt.point(0.5 * Math.sin(driftTime), 0.3 * Math.sin(2 * driftTime + 1))
    property real directionX: pointer.x
    property real directionY: pointer.y
    Behavior on directionX { SmoothedAnimation { velocity: 1.6 } }
    Behavior on directionY { SmoothedAnimation { velocity: 1.6 } }
    readonly property real directionZ: Math.sqrt(Math.max(0.05, 1 - directionX * directionX - directionY * directionY))

    property real wave: 0
    NumberAnimation on wave { from: 0; to: 1; duration: 1800; loops: Animation.Infinite; running: scene.active && scene.visible }

    property real ripple: 0
    NumberAnimation on ripple { from: 0; to: 1; duration: 5200; loops: Animation.Infinite; running: scene.active && scene.visible }

    property real yaw: 0
    property real pitch: 0
    readonly property bool anyOnline: tiles.some(t => t.online)
    function resetView() { yaw = 0; pitch = 0 }
    Behavior on yaw { enabled: !mouse.dragging; NumberAnimation { duration: 500; easing.type: Easing.OutCubic } }
    Behavior on pitch { enabled: !mouse.dragging; NumberAnimation { duration: 500; easing.type: Easing.OutCubic } }

    View3D {
        id: view
        camera: camera
        anchors.fill: parent
        environment: SceneEnvironment {
            backgroundMode: SceneEnvironment.Transparent
            antialiasingMode: SceneEnvironment.MSAA
            antialiasingQuality: SceneEnvironment.High
        }
        PerspectiveCamera {
            id: camera
            fieldOfView: 28
            clipNear: 10
            clipFar: 10000
            readonly property real pixel: 2 * scene.fit * Math.tan(fieldOfView * Math.PI / 360) / Math.max(1, scene.height)
            position: Qt.vector3d(-scene.offsetX * pixel, scene.offsetY * pixel, scene.fit)
        }
        DirectionalLight { eulerRotation: Qt.vector3d(-35, -30, 0); brightness: 1.15; ambientColor: Qt.rgba(0.42, 0.45, 0.45, 1) }
        DirectionalLight { eulerRotation: Qt.vector3d(20, 140, 0); brightness: 0.7 }
        // A glint that follows the waves
        PointLight { position: Qt.vector3d(scene.directionX * 320, scene.directionY * 320, 220); brightness: 0.7; color: "#ffe9b0"; linearFade: 0.4; quadraticFade: 0.2 }

        Node {
            eulerRotation: scene.frontal ? Qt.vector3d(0, 0, 0)
                : Qt.vector3d(16 + scene.pitch + 2.5 * Math.sin(scene.driftTime * 2), -26 + scene.yaw + 7 * Math.sin(scene.driftTime), 0)

            // Qt forgets a mesh when its last user goes away, as happens when the boards are replaced
            Model { visible: false; geometry: scene.meshes.body }
            Model { visible: false; geometry: scene.meshes.face }

            Repeater3D {
                id: boards
                model: scene.tiles.length
                Node {
                    id: board
                    required property int index
                    readonly property var tile: scene.tiles[index] ?? ({x: 0, y: 0, columns: 4, rows: 2, rotation: 0, online: false, board: "", host: ""})
                    readonly property bool online: tile.online ?? false
                    property real flash: 0
                    function blink() { flashing.restart() }
                    SequentialAnimation {
                        id: flashing
                        loops: 8
                        NumberAnimation { target: board; property: "flash"; to: 1; duration: 90 }
                        PauseAnimation { duration: 170 }
                        NumberAnimation { target: board; property: "flash"; to: 0; duration: 120 }
                        PauseAnimation { duration: 170 }
                    }
                    x: (tile.x + tile.columns / 2 - scene.columns / 2) * scene.cell
                    y: -(tile.y + tile.rows / 2 - scene.rows / 2) * scene.cell
                    eulerRotation.z: -(tile.rotation ?? 0)
                    // Boards arrive with a little hop
                    property real arrival: 0
                    z: 90 * (1 - arrival)
                    NumberAnimation on arrival { from: 0; to: 1; duration: 700; easing.type: Easing.OutBack }

                    Model {
                        geometry: scene.meshes.body
                        materials: PrincipledMaterial {
                            baseColor: "#1f9a4c"
                            roughness: 0.42
                            metalness: 0
                            cullMode: Material.NoCulling
                        }
                    }
                    Model {
                        property int boardIndex: board.index
                        pickable: true
                        geometry: scene.meshes.face
                        materials: PrincipledMaterial {
                            // Only empty places of a kit are dark. Otherwise, the glow tells whether a board is connected.
                            baseColor: scene.frontal && !board.online ? "#5c6a70" : "#ffffff"
                            baseColorMap: Texture { source: launcher3d.boardTexture; generateMipmaps: true; mipFilter: Texture.Linear }
                            roughness: 0.4
                            metalness: 0.1
                            cullMode: Material.NoCulling
                            Behavior on baseColor { ColorAnimation { duration: 700 } }
                        }
                    }
                    Repeater3D {
                        model: 8
                        Model {
                            required property int index
                            readonly property real antennaX: (index % 4 - 1.5) * scene.cell
                            readonly property real antennaY: (0.5 - Math.floor(index / 4)) * scene.cell
                            // Position after the board's rotation. A wavelength is about two cells.
                            readonly property real turn: board.eulerRotation.z * Math.PI / 180
                            readonly property real path: ((board.x + antennaX * Math.cos(turn) - antennaY * Math.sin(turn)) * scene.directionX
                                                        + (board.y + antennaX * Math.sin(turn) + antennaY * Math.cos(turn)) * scene.directionY) / (2 * scene.cell)
                            readonly property real level: 0.5 + 0.5 * Math.cos(2 * Math.PI * (scene.wave + path))
                            source: "#Rectangle"
                            position: Qt.vector3d(antennaX, antennaY, 1.2)
                            scale: Qt.vector3d(0.62, 0.62, 1)
                            visible: opacity > 0.01
                            opacity: Math.max(board.flash, board.online ? 0.12 + 0.75 * level * level : 0)
                            Behavior on opacity { enabled: !board.online; NumberAnimation { duration: 400 } }
                            materials: PrincipledMaterial {
                                lighting: PrincipledMaterial.NoLighting
                                baseColor: board.flash > 0.02 ? "#ffffff" : Qt.rgba(1, 0.76 + 0.17 * parent.level, 0.18 + 0.45 * parent.level * parent.level, 1)
                                opacityMap: Texture { source: "img/glow.png" }
                                alphaMode: PrincipledMaterial.Blend
                                depthDrawMode: Material.NeverDepthDraw
                            }
                        }
                    }
                }
            }

            // Arriving waves. During a search, waves run outwards instead.
            Repeater3D {
                model: scene.frontal ? 0 : 4
                Model {
                    required property int index
                    readonly property real progress: (scene.ripple + index / 4) % 1
                    readonly property real reach: 40 + 80 * Math.max(scene.columns, scene.rows)
                    readonly property real distance: reach * (scene.searching ? progress : 1 - progress)
                    source: "#Rectangle"
                    position: Qt.vector3d(scene.directionX * distance, scene.directionY * distance, 14 + scene.directionZ * distance)
                    eulerRotation: Qt.vector3d(-Math.asin(scene.directionY) * 180 / Math.PI, Math.atan2(scene.directionX, scene.directionZ) * 180 / Math.PI, 0)
                    scale: { const s = (90 + distance * 0.75) / 100; return Qt.vector3d(s, s, 1) }
                    visible: scene.searching || scene.anyOnline
                    opacity: 0.55 * Math.sin(Math.PI * progress)
                    materials: PrincipledMaterial {
                        lighting: PrincipledMaterial.NoLighting
                        baseColor: Theme.accent
                        opacityMap: Texture { source: "img/ring.png" }
                        alphaMode: PrincipledMaterial.Blend
                        cullMode: Material.NoCulling
                        depthDrawMode: Material.NeverDepthDraw
                    }
                }
            }
        }
    }
    function boardAt(x, y) {
        const hit = view.pick(x, y).objectHit
        return hit !== null && hit.boardIndex !== undefined ? hit.boardIndex : -1
    }

    // Names, for kits and while placing boards
    Repeater {
        model: scene.tiles.length
        Rectangle {
            id: tag
            required property int index
            readonly property var tile: scene.tiles[index] ?? ({board: "", host: ""})
            readonly property string label: scene.labels[tile.board] ?? ""
            readonly property vector3d spot: {
                scene.driftTime; scene.yaw; scene.pitch; camera.position; scene.width; scene.height
                const node = boards.count > index ? boards.objectAt(index) : null
                return node ? view.mapFrom3DScene(node.scenePosition) : Qt.vector3d(0, 0, 0)
            }
            visible: label !== "" && (scene.frontal || hoveredBoard === index)
            property int hoveredBoard: scene.hoveredBoard
            x: spot.x - width / 2
            y: spot.y - height / 2
            width: text.contentWidth + 18
            height: text.implicitHeight + 8
            radius: 6
            color: "#e011191e"
            border { width: 1; color: tile.online ? Theme.accent : "#4a5a63" }
            Text {
                id: text
                anchors.centerIn: parent
                // Side by side, the names must not cover each other
                width: scene.frontal ? Math.max(14, (tag.tile.columns ?? 4) * scene.cell / camera.pixel - 26) : implicitWidth
                text: tag.label
                color: Theme.text
                font.pixelSize: 14
                horizontalAlignment: Text.AlignHCenter
                wrapMode: scene.frontal ? Text.WrapAnywhere : Text.NoWrap
                maximumLineCount: scene.frontal ? Math.max(1, Math.floor(((tag.tile.rows ?? 2) * scene.cell / camera.pixel - 14) / 18)) : 2
                elide: scene.frontal ? Text.ElideRight : Text.ElideNone
            }
        }
    }

    property int hoveredBoard: -1
    // Not pointer handlers, which would also react to clicks on a dialog in front of the scene
    MouseArea {
        id: mouse
        anchors.fill: parent
        enabled: scene.interactive
        hoverEnabled: true
        cursorShape: scene.hoveredBoard >= 0 ? Qt.PointingHandCursor : Qt.ArrowCursor
        property bool dragging: false
        property point start
        property real startYaw: 0
        property real startPitch: 0
        onPressed: { dragging = false; start = Qt.point(mouseX, mouseY); startYaw = scene.yaw; startPitch = scene.pitch }
        onPositionChanged: {
            scene.hoveredBoard = scene.boardAt(mouseX, mouseY)
            if (!pressed || scene.frontal) return
            const x = mouseX - start.x, y = mouseY - start.y
            if (Math.hypot(x, y) > Application.styleHints.startDragDistance) dragging = true
            if (!dragging) return
            scene.yaw = startYaw + x * 0.4
            scene.pitch = Math.max(-75, Math.min(60, startPitch + y * 0.3))
        }
        onReleased: Qt.callLater(() => dragging = false)
        onCanceled: dragging = false
        onExited: scene.hoveredBoard = -1
        onClicked: {
            const index = dragging ? -1 : scene.boardAt(mouseX, mouseY)
            if (index >= 0) scene.boardClicked(scene.tiles[index].board, scene.tiles[index].host)
        }
        onDoubleClicked: scene.resetView()
    }
    function blink(name) {
        for (let i = 0; i < tiles.length; ++i)
            if (tiles[i].board === name) boards.objectAt(i)?.blink()
    }
}
