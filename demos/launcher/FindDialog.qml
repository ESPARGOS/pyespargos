import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts
import "."

// Find arrays, use one of them or put several together as a kit.
LauncherDialog {
    id: dialog
    required property var launcher
    property bool kitMode: false
    property string chosen: ""      // address of the board to place next
    property var places: ({})       // board name in the kit -> address
    property int kitIndex: 0
    readonly property var kit: launcher.kits[kitIndex]
    readonly property int missing: kit.tiles.length - Object.keys(places).length
    readonly property int ticked: launcher.selectedHosts.length
    readonly property var usable: launcher.found.filter(board => board.problem === "")

    width: Math.min(parent.width - 40, 1000)
    height: Math.min(parent.height - 40, 680)
    title: kitMode ? "Build a kit" : "Find arrays"
    // A click beside the dialog must not throw away a kit in the making
    closePolicy: kitMode ? Popup.CloseOnEscape : Popup.CloseOnEscape | Popup.CloseOnPressOutside
    onAboutToShow: {
        kitMode = false
        if (!where.edited) where.text = launcher.localNetworks()
        if (!launcher.searching) scan()
    }

    function scan() { launcher.search(where.text) }

    function startKit() {
        const fitting = launcher.kits.findIndex(kit => kit.tiles.length === usable.length)
        chooseKit(Math.max(0, fitting))
        kitMode = true
    }
    function chooseKit(index) {
        kitIndex = index
        places = {}
        chosen = usable.length > 0 ? usable[0].host : ""
    }
    // Put the chosen board here. Without one, or with the same one, clear the place.
    function place(slot) {
        const next = Object.assign({}, places)
        const before = next[slot]
        for (const other in next)
            if (next[other] === chosen) delete next[other]
        delete next[slot]
        if (chosen !== "" && before !== chosen) next[slot] = chosen
        places = next
        const free = usable.find(board => !Object.values(next).includes(board.host))
        chosen = free ? free.host : ""
    }
    function nameOf(host) { return launcher.found.find(board => board.host === host)?.name ?? host }

    contentItem: GridLayout {
        columns: dialog.width > 720 ? 2 : 1
        columnSpacing: 20
        rowSpacing: 12

        ColumnLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.horizontalStretchFactor: 2
            Layout.preferredWidth: 400
            spacing: 12

            Text {
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                color: Theme.muted
                font.pixelSize: 16
                visible: dialog.kitMode
                text: "Not sure which board is which? Let it blink. Then tap its place in the kit."
            }

            // Where to look, and what came out of it
            RowLayout {
                visible: !dialog.kitMode
                spacing: 8
                TextField {
                    id: where
                    objectName: "where"
                    property bool edited: false
                    Layout.fillWidth: true
                    Layout.preferredHeight: 46
                    placeholderText: "Network or address"
                    font.pixelSize: 16
                    selectByMouse: true
                    onTextEdited: edited = text.trim() !== ""
                    onAccepted: dialog.scan()
                    Accessible.name: "Network or address to scan"
                }
                LauncherButton {
                    objectName: "scanButton"
                    text: dialog.launcher.searching ? "Stop" : "Scan network"
                    highlighted: !dialog.launcher.searching && dialog.launcher.found.length === 0
                    onClicked: dialog.launcher.searching ? dialog.launcher.stopSearch() : dialog.scan()
                }
                LauncherButton { text: "Scan USB"; enabled: !dialog.launcher.searching; onClicked: dialog.launcher.searchUsb() }
            }
            ScanProgress { Layout.fillWidth: true; visible: !dialog.kitMode; launcher: dialog.launcher }
            Text {
                Layout.fillWidth: true
                objectName: "scanText"
                visible: !dialog.kitMode
                text: dialog.launcher.scan.text
                color: dialog.launcher.scan.failed ? Theme.warning : Theme.muted
                font.pixelSize: 15
                wrapMode: Text.WordWrap
            }
            Text {
                Layout.fillWidth: true
                visible: !dialog.kitMode
                text: "Tick several arrays to use them side by side. If they form one large array, build a kit instead."
                color: Theme.muted
                font.pixelSize: 15
                wrapMode: Text.WordWrap
            }
            Item {
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumHeight: 140
                ListView {
                    id: found
                    objectName: "foundList"
                    anchors.fill: parent
                    clip: true
                    spacing: 8
                    // By number, so that a new scan does not replace the rows, and a click on one is not lost
                    model: dialog.launcher.found.length
                    ScrollBar.vertical: ScrollBar { }
                    delegate: Rectangle {
                        id: row
                        required property int index
                        readonly property var modelData: dialog.launcher.found[index] ?? {host: "", usb: false, name: "", role: "", problem: "", usedBy: ""}
                        readonly property bool usable: modelData.problem === ""
                        readonly property bool chosen: dialog.kitMode && dialog.chosen === modelData.host
                        readonly property bool current: dialog.launcher.tiles.length === 1 && dialog.launcher.tiles[0].host === modelData.host
                        readonly property bool placed: dialog.kitMode && Object.values(dialog.places).includes(modelData.host)
                        width: ListView.view.width
                        height: 64
                        radius: 10
                        color: chosen ? "#1b3a2b" : Theme.raised
                        border { width: chosen ? 2 : 1; color: chosen ? Theme.accent : Theme.border }
                        MouseArea { anchors.fill: parent; enabled: dialog.kitMode && row.usable; onClicked: dialog.chosen = row.modelData.host }
                        RowLayout {
                            anchors { fill: parent; leftMargin: box.visible ? 4 : 14; rightMargin: 10 }
                            spacing: 4
                            TickBox {
                                id: box
                                objectName: "find:" + row.modelData.name
                                visible: !dialog.kitMode
                                enabled: row.usable
                                ticked: dialog.launcher.selectedHosts.includes(row.modelData.host)
                                Accessible.name: "Use " + row.modelData.name + " too"
                                onClicked: dialog.launcher.toggleBoard(row.modelData.host)
                            }
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 0
                                Text { Layout.fillWidth: true; text: (row.placed ? "✓ " : "") + row.modelData.name; color: row.placed ? Theme.accent : Theme.text; font { pixelSize: 17; bold: true } elide: Text.ElideRight }
                                Text {
                                    Layout.fillWidth: true
                                    text: row.usable ? (row.modelData.usb ? "USB  ·  " + row.modelData.host.slice(5) : row.modelData.host) + (row.modelData.role === "master" ? "  ·  clock master" : "") + (row.modelData.usedBy !== "" ? "  ·  in use by " + row.modelData.usedBy : "") : "Firmware not supported"
                                    color: row.usable ? Theme.muted : Theme.warning
                                    font.pixelSize: 14
                                    elide: Text.ElideRight
                                }
                            }
                            LauncherButton { visible: !dialog.kitMode; enabled: !row.modelData.usb; text: "Web interface"; flat: true; onClicked: dialog.launcher.openWebInterface(row.modelData.host) }
                            LauncherButton { enabled: row.usable; text: "Blink"; flat: true; onClicked: { if (dialog.kitMode) dialog.chosen = row.modelData.host; dialog.launcher.blink(row.modelData.host) } }
                            LauncherButton { visible: !dialog.kitMode; enabled: row.usable; text: row.current ? "Selected" : dialog.ticked > 1 ? "Only this" : "Use"; highlighted: !row.current && dialog.ticked < 2; flat: dialog.ticked > 1; onClicked: { dialog.launcher.useBoard(row.modelData.host); dialog.close() } }
                        }
                    }
                }
                Text {
                    anchors.centerIn: parent
                    visible: found.count === 0 && dialog.launcher.searching
                    text: "Arrays appear here as soon as they answer."
                    color: Theme.muted
                    font.pixelSize: 16
                }
                // Nothing at all
                ColumnLayout {
                    anchors.centerIn: parent
                    width: Math.min(parent.width, 520)
                    visible: found.count === 0 && !dialog.launcher.searching
                    spacing: 14
                    Text {
                        Layout.fillWidth: true
                        horizontalAlignment: Text.AlignHCenter
                        wrapMode: Text.WordWrap
                        color: Theme.text
                        font.pixelSize: 16
                        text: "Is the array powered and connected?\n\nA new array has the address 192.168.1.2. To reach it directly, give your computer an address such as 192.168.1.10 with the netmask 255.255.0.0."
                    }
                }
            }
        }

        Rectangle {
            visible: dialog.kitMode
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.horizontalStretchFactor: 3
            Layout.preferredWidth: 540
            Layout.minimumHeight: 240
            radius: 12
            gradient: Gradient {
                GradientStop { position: 0; color: "#182a2b" }
                GradientStop { position: 1; color: Theme.background }
            }
            ColumnLayout {
                anchors { fill: parent; margins: 14 }
                Flow {
                    Layout.fillWidth: true
                    spacing: 6
                    Repeater {
                        model: dialog.launcher.kits
                        LauncherButton {
                            required property int index
                            required property var modelData
                            text: modelData.name
                            flat: index !== dialog.kitIndex
                            onClicked: dialog.chooseKit(index)
                        }
                    }
                }
                // Created when it is needed, because a 3D view has to start out in a window
                Loader {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    active: dialog.visible && dialog.kitMode
                    sourceComponent: ArrayView {
                        objectName: "kitView"
                        frontal: true
                        tiles: dialog.kit.tiles.map(tile => Object.assign({}, tile, {online: dialog.places[tile.board] !== undefined}))
                        labels: {
                            const labels = {}
                            for (const tile of dialog.kit.tiles) {
                                const host = dialog.places[tile.board]
                                const name = host ? dialog.nameOf(host) : ""
                                labels[tile.board] = !host ? (dialog.chosen !== "" ? "+" : "empty") : name === host ? host : name + "\n" + host
                            }
                            return labels
                        }
                        onBoardClicked: board => dialog.place(board)
                    }
                }
                Text { Layout.alignment: Qt.AlignHCenter; text: "Seen from the antenna side"; color: Theme.muted; font.pixelSize: 14 }
            }
        }
    }

    footer: Item {
        implicitHeight: 66
        Row {
            anchors { right: parent.right; rightMargin: 24; top: parent.top }
            spacing: 8
            LauncherButton { text: dialog.kitMode ? "Back" : dialog.ticked > 1 ? "Use " + dialog.ticked + " arrays" : "Close"; flat: !highlighted; highlighted: !dialog.kitMode && dialog.ticked > 1; onClicked: dialog.kitMode ? dialog.kitMode = false : dialog.close() }
            LauncherButton { objectName: "buildKit"; visible: !dialog.kitMode; enabled: dialog.usable.length > 1; text: "Build a kit"; onClicked: dialog.startKit() }
            LauncherButton {
                objectName: "useKit"
                visible: dialog.kitMode
                highlighted: true
                enabled: dialog.missing === 0
                text: dialog.missing === 0 ? "Use kit" : dialog.missing + (dialog.missing === 1 ? " board to go" : " boards to go")
                onClicked: if (dialog.launcher.createKit(dialog.kitIndex, dialog.places)) dialog.close()
            }
        }
    }
}
