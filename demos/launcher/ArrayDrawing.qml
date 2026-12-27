import QtQuick
import "."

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
    function blink(name) {
        for (let i = 0; i < tiles.length; ++i)
            if (tiles[i].board === name) boards.itemAt(i)?.blink()
    }

    readonly property real columns: Math.max(1, ...tiles.map(t => t.x + t.columns))
    readonly property real rows: Math.max(1, ...tiles.map(t => t.y + t.rows))
    readonly property real unit: Math.min((width - 2 * Math.abs(offsetX)) * 0.9 / columns, height * 0.9 / rows, 90)
    property real phase: 0
    NumberAnimation on phase { from: 0; to: 1; duration: 2600; loops: Animation.Infinite; running: view.visible && view.active }

    Repeater {
        model: view.searching ? 3 : 0
        Rectangle {
            required property int index
            readonly property real progress: (view.phase + index / 3) % 1
            anchors { centerIn: parent; horizontalCenterOffset: view.offsetX; verticalCenterOffset: view.offsetY }
            width: view.unit * 1.5 + progress * view.width
            height: width
            radius: width / 2
            color: "transparent"
            border { color: Theme.accent; width: 2 }
            opacity: 0.6 * (1 - progress)
        }
    }
    Item {
        anchors { centerIn: parent; horizontalCenterOffset: view.offsetX; verticalCenterOffset: view.offsetY }
        width: view.columns * view.unit
        height: view.rows * view.unit
        Repeater {
            id: boards
            model: view.tiles.length
            Rectangle {
                id: board
                required property int index
                readonly property var tile: view.tiles[index] ?? ({x: 0, y: 0, columns: 4, rows: 2, board: "", host: ""})
                readonly property bool online: tile.online ?? false
                property real flash: 0
                function blink() { flashing.restart() }
                SequentialAnimation {
                    id: flashing
                    loops: 8
                    NumberAnimation { target: board; property: "flash"; to: 1; duration: 90 }
                    PauseAnimation { duration: 170 }
                    NumberAnimation { target: board; property: "flash"; to: 0; duration: 290 }
                }
                x: tile.x * view.unit + 2
                y: tile.y * view.unit + 2
                width: tile.columns * view.unit - 4
                height: tile.rows * view.unit - 4
                radius: 6
                color: online ? "#17653a" : "#25323a"
                border { width: 2; color: online ? "#c9a84a" : "#3a4a53" }
                Repeater {
                    model: board.tile.columns * board.tile.rows
                    Rectangle {
                        required property int index
                        readonly property int column: index % board.tile.columns
                        readonly property int row: Math.floor(index / board.tile.columns)
                        readonly property real level: 0.5 + 0.5 * Math.cos(2 * Math.PI * (view.phase - (board.tile.x + column) * 0.09 - (board.tile.y + row) * 0.05))
                        width: view.unit * 0.66
                        height: width
                        radius: width / 2
                        x: (column + 0.5) * view.unit - width / 2 - 2
                        y: (row + 0.5) * view.unit - height / 2 - 2
                        color: Qt.tint(board.online ? Qt.tint("#9b8430", Qt.rgba(1, 0.92, 0.5, 0.8 * level)) : "#38474f", Qt.rgba(1, 1, 1, board.flash))
                    }
                }
                Rectangle {
                    visible: view.frontal && text.text !== ""
                    anchors.centerIn: parent
                    width: text.contentWidth + 16
                    height: text.height + 8
                    radius: 6
                    color: "#e011191e"
                    Text { id: text; anchors.centerIn: parent; width: board.width - 22; text: view.labels[board.tile.board] ?? ""; color: Theme.text; font.pixelSize: 14; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WrapAnywhere; maximumLineCount: Math.max(1, Math.floor((board.height - 14) / 18)); elide: Text.ElideRight }
                }
                MouseArea { anchors.fill: parent; enabled: view.interactive; onClicked: view.boardClicked(board.tile.board, board.tile.host) }
            }
        }
    }
}
