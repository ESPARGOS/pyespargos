import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts

// Input of the receivers, by its name in pool.configure()
RowLayout {
    id: root
    property string value: "antenna_r"
    property var feeds: ["isolated", "antenna_r", "antenna_l", "reference"]
    readonly property var appearance: ({
        isolated: {name: "Isolated", text: "Iso", icon: ""},
        antenna_r: {name: "Antennas, first polarization", text: "", icon: "img/polarization.svg"},
        antenna_l: {name: "Antennas, second polarization", text: "", icon: "img/polarization-second.svg"},
        random: {name: "Antennas, random polarization", text: "", icon: "img/shuffle.svg"},
        reference: {name: "Reference network", text: "Ref", icon: ""}
    })
    signal activated(string feed)
    spacing: 0

    function isUserActive() {
        for (let i = 0; i < buttons.count; ++i)
            if (buttons.itemAt(i).down) return true
        return false
    }

    Repeater {
        id: buttons
        model: Object.keys(root.appearance).filter(feed => root.feeds.includes(feed))
        delegate: Button {
            id: button
            required property string modelData
            required property int index
            readonly property var look: root.appearance[modelData]
            objectName: "rfSwitch_" + modelData
            Layout.preferredWidth: 48
            Layout.minimumWidth: 44
            Layout.preferredHeight: 48
            topInset: 0
            bottomInset: 0
            leftPadding: 8
            rightPadding: 8
            Material.background: checked ? Material.accent : "#34434b"
            Material.foreground: "white"
            Material.roundedScale: Material.NotRounded
            Material.elevation: 0
            checkable: true
            autoExclusive: true
            checked: root.value === modelData
            Accessible.name: look.name
            ToolTip.visible: hovered
            ToolTip.text: look.name
            onClicked: {
                root.value = modelData
                root.activated(modelData)
            }
            text: look.text
            // Material normally draws checked button text in the accent color.
            Binding {
                target: button.contentItem
                property: "color"
                value: "white"
                when: button.enabled && button.checked && button.text.length > 0
            }
            icon.source: look.icon
            icon.color: "white"
            icon.width: 24
            icon.height: 24
            Rectangle {
                anchors.left: parent.left
                anchors.top: parent.top
                anchors.bottom: parent.bottom
                anchors.topMargin: 8
                anchors.bottomMargin: 8
                width: 1
                color: "#607580"
                visible: index > 0
            }
        }
    }
}
