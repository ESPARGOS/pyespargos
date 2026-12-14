import QtQuick

Rectangle {
    width: 18
    height: width
    radius: width / 2
    color: "transparent"
    border.color: "#14222b"
    Rectangle {
        anchors.fill: parent
        anchors.margins: 1
        radius: width / 2
        color: "transparent"
        border.color: "white"
        border.width: 2
    }
}
