import QtQuick
import QtQuick.Controls

// Uses an array together with others. The launcher decides whether it is ticked.
CheckBox {
    id: box
    property bool ticked: false
    leftPadding: 10
    rightPadding: 6
    checked: ticked
    nextCheckState: () => ticked ? Qt.Checked : Qt.Unchecked
}
