import QtQuick
import QtQuick.Layouts
import "."

Rectangle {
    id: card
    required property var demo
    property var obstacle: ({text: "", hint: ""})
    property bool arrayOnline: true
    readonly property bool ready: obstacle.text === ""
    // The array works, but not for this demo
    readonly property bool locked: !ready && arrayOnline
    signal launched()
    signal explained()

    implicitHeight: Math.max(84, texts.implicitHeight + 22)
    radius: 12
    color: mouse.containsMouse ? "#22313a" : Theme.raised
    border { width: activeFocus ? 2 : 1; color: activeFocus ? Theme.text : mouse.containsMouse && ready ? Theme.accent : Theme.border }
    scale: mouse.pressed ? 0.97 : 1
    Behavior on color { ColorAnimation { duration: 150 } }
    Behavior on scale { NumberAnimation { duration: 90 } }

    activeFocusOnTab: true
    Accessible.role: Accessible.Button
    Accessible.name: demo.name
    Accessible.description: ready ? demo.description : obstacle.text + ". " + demo.description
    Accessible.onPressAction: activate()
    Keys.onReturnPressed: activate()
    Keys.onSpacePressed: activate()
    function activate() { ready ? launched() : explained() }

    RowLayout {
        anchors { fill: parent; leftMargin: 12; rightMargin: 10; topMargin: 8; bottomMargin: 8 }
        spacing: 12
        Image {
            id: icon
            source: card.demo.icon
            sourceSize: Qt.size(128, 128)
            mipmap: true
            Layout.preferredWidth: 62
            Layout.preferredHeight: 62
            opacity: card.ready ? 1 : 0.38
            scale: mouse.containsMouse && card.ready ? 1.07 : 1
            Behavior on scale { NumberAnimation { duration: 260; easing.type: Easing.OutBack; easing.overshoot: 3 } }
        }
        ColumnLayout {
            id: texts
            Layout.fillWidth: true
            spacing: 1
            Text {
                Layout.fillWidth: true
                Layout.rightMargin: card.locked ? 18 : 0
                text: card.demo.name
                color: card.ready ? Theme.text : Theme.muted
                font { pixelSize: 18; bold: true }
                elide: Text.ElideRight
            }
            Text {
                Layout.fillWidth: true
                visible: card.locked
                text: card.obstacle.text
                color: Theme.warning
                font.pixelSize: 14
                wrapMode: Text.WordWrap
            }
            Text {
                Layout.fillWidth: true
                text: card.demo.description
                color: Theme.muted
                opacity: card.ready ? 1 : 0.65
                font.pixelSize: 14
                lineHeight: 0.95
                wrapMode: Text.WordWrap
            }
        }
    }
    Rectangle {
        visible: card.locked
        anchors { right: parent.right; top: parent.top; margins: 9 }
        width: 20; height: 20; radius: 10
        color: mouse.containsMouse ? Theme.warning : "transparent"
        border { width: 1.5; color: Theme.warning }
        Text { anchors.centerIn: parent; text: "i"; color: mouse.containsMouse ? Theme.background : Theme.warning; font { pixelSize: 14; bold: true } }
    }
    // Not a TapHandler, which would also react to clicks on a dialog in front of the card
    MouseArea { id: mouse; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: card.activate() }
}
