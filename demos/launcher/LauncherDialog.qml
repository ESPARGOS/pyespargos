import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import "."

Dialog {
    id: dialog
    anchors.centerIn: parent
    modal: true
    padding: 24
    Material.theme: Material.Dark
    Material.accent: Theme.accent
    background: Rectangle { color: Theme.panel; radius: 14; border { width: 1; color: "#33434d" } }
    Overlay.modal: Rectangle { color: "#b4070c0f" }
    header: Text {
        text: dialog.title
        visible: text !== ""
        color: Theme.text
        font { pixelSize: 24; bold: true }
        padding: 24
        bottomPadding: 0
        elide: Text.ElideRight
    }
    enter: Transition {
        NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 140 }
        NumberAnimation { property: "scale"; from: 0.95; to: 1; duration: 180; easing.type: Easing.OutCubic }
    }
    exit: Transition { NumberAnimation { property: "opacity"; to: 0; duration: 100 } }
}
