import QtQuick

// The boards of a setup: the 3D scene, or a drawing where Qt Quick 3D is missing.
Item {
    id: view
    property var tiles: []
    property bool searching: false
    property bool frontal: false
    property var labels: ({})
    property bool active: true
    property bool interactive: true
    property real offsetX: 0
    property real offsetY: 0
    signal boardClicked(string board, string host)
    function blink(board) { if (loader.item) loader.item.blink(board) }

    readonly property bool is3d: loader.item !== null && loader.usingScene
    Loader {
        id: loader
        anchors.fill: parent
        property bool usingScene: launcher3d !== null && GraphicsInfo.api !== GraphicsInfo.Software
        source: usingScene ? "ArrayScene.qml" : "ArrayDrawing.qml"
        onStatusChanged: if (status === Loader.Error && usingScene) usingScene = false
        onLoaded: {
            for (const name of ["tiles", "searching", "frontal", "labels", "active", "interactive", "offsetX", "offsetY"])
                item[name] = Qt.binding(() => view[name])
        }
    }
    Connections {
        target: loader.item
        function onBoardClicked(board, host) { view.boardClicked(board, host) }
    }
}
