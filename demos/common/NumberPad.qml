import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts

// Modal number entry with an on-screen keypad, for touchscreens without a keyboard.
Popup {
    id: root
    property string title: ""
    property string unit: ""
    property real minimum: -1e9
    property real maximum: 1e9
    property int decimals: 3
    property string entry: ""
    // The first key replaces the value shown on opening.
    property bool fresh: true
    readonly property real number: Number(entry)
    readonly property bool valid: entry.length > 0 && entry !== "-" && entry !== "." && entry !== "-." && isFinite(number) && number >= minimum && number <= maximum
    signal accepted(real number)

    function format(value) { return Number(Number(value).toFixed(decimals)).toString() }
    function show(value) {
        entry = isFinite(value) ? format(value) : ""
        fresh = true
        open()
    }
    function press(key) {
        if (key === "⌫") {
            entry = fresh ? "" : entry.slice(0, -1)
        } else if (key === "±") {
            if (minimum < 0)
                entry = entry.startsWith("-") ? entry.slice(1) : "-" + entry
        } else if (key === ".") {
            if (decimals > 0) {
                if (fresh)
                    entry = ""
                if (entry.indexOf(".") < 0)
                    entry += entry.length === 0 || entry === "-" ? "0." : "."
            }
        } else {
            if (fresh)
                entry = ""
            const point = entry.indexOf(".")
            if (point < 0 || entry.length - point - 1 < decimals)
                entry += key
        }
        fresh = false
    }
    function accept() {
        if (!valid)
            return
        accepted(number)
        close()
    }

    parent: Overlay.overlay
    anchors.centerIn: parent
    modal: true
    focus: true
    padding: 20
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside

    contentItem: ColumnLayout {
        spacing: 12
        focus: true
        // A keyboard still works where one is attached.
        Keys.onPressed: event => {
            if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter)
                root.accept()
            else if (event.key === Qt.Key_Backspace)
                root.press("⌫")
            else if (event.text === "-")
                root.press("±")
            else if (event.text === "." || event.text === ",")
                root.press(".")
            else if (/^[0-9]$/.test(event.text))
                root.press(event.text)
            else
                return
            event.accepted = true
        }
        Label {
            visible: root.title.length > 0
            text: root.title
            font.pixelSize: 18
            Layout.fillWidth: true
            elide: Text.ElideRight
        }
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: 64
            radius: 6
            color: "transparent"
            border.width: 2
            border.color: root.valid ? Material.accent : Material.color(Material.Red)
            RowLayout {
                anchors.fill: parent
                anchors.margins: 12
                Label {
                    objectName: "numberPadEntry"
                    Layout.fillWidth: true
                    text: root.entry.length ? root.entry : " "
                    font.pixelSize: 30
                    horizontalAlignment: Text.AlignRight
                    elide: Text.ElideLeft
                    opacity: root.fresh ? 0.6 : 1
                }
                Label { visible: root.unit.length > 0; text: root.unit; font.pixelSize: 20; opacity: 0.7 }
            }
        }
        Label {
            Layout.fillWidth: true
            horizontalAlignment: Text.AlignRight
            opacity: 0.7
            color: root.valid || root.entry.length === 0 ? Material.foreground : Material.color(Material.Red)
            text: root.format(root.minimum) + " to " + root.format(root.maximum) + (root.unit.length ? " " + root.unit : "")
            visible: root.minimum > -1e9 || root.maximum < 1e9
        }
        GridLayout {
            columns: 4
            rowSpacing: 8
            columnSpacing: 8
            Layout.alignment: Qt.AlignHCenter
            Repeater {
                model: ["7", "8", "9", "⌫", "4", "5", "6", "±", "1", "2", "3", ".", "0"]
                delegate: Button {
                    required property string modelData
                    objectName: "numberPadKey" + modelData
                    text: modelData
                    font.pixelSize: 24
                    implicitWidth: modelData === "0" ? 232 : 72
                    implicitHeight: 64
                    Layout.columnSpan: modelData === "0" ? 3 : 1
                    focusPolicy: Qt.NoFocus
                    enabled: modelData === "±" ? root.minimum < 0 : modelData === "." ? root.decimals > 0 : true
                    onClicked: root.press(modelData)
                }
            }
            Button {
                objectName: "numberPadClear"
                text: "C"
                font.pixelSize: 24
                implicitWidth: 72
                implicitHeight: 64
                focusPolicy: Qt.NoFocus
                onClicked: { root.entry = ""; root.fresh = false }
            }
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            Button {
                objectName: "numberPadCancel"
                text: "Cancel"
                Layout.fillWidth: true
                implicitHeight: 56
                focusPolicy: Qt.NoFocus
                onClicked: root.close()
            }
            Button {
                objectName: "numberPadAccept"
                text: "OK"
                highlighted: true
                enabled: root.valid
                Layout.fillWidth: true
                implicitHeight: 56
                focusPolicy: Qt.NoFocus
                onClicked: root.accept()
            }
        }
    }
}
