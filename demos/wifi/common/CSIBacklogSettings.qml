import QtQuick
import QtQuick.Controls
import "../../common" as Common

Common.BacklogWindowSettings {
    id: root
    property bool showFormatControls: true
    ageKey: ""
    maximumPackets: 128

    // Which channel estimates to keep. This follows the preamble format and is not a setting of its own.
    component FormatSwitch: Switch {
        required property string format
        visible: root.showFormatControls
        checked: backend.storedFormats.includes(format)
        onToggled: {
            backend.storeFormat(format, checked)
            checked = Qt.binding(() => backend.storedFormats.includes(format))
        }
    }

    Label { text: "Store L-LTF"; visible: root.showFormatControls }
    FormatSwitch { format: "lltf" }
    Label { text: "Store HT20"; visible: root.showFormatControls }
    FormatSwitch { format: "ht20" }
    Label { text: "Store HT40"; visible: root.showFormatControls }
    FormatSwitch { format: "ht40" }
    Label { text: "Store HE20"; visible: root.showFormatControls }
    FormatSwitch { format: "he20" }
    Label { text: "Exclude 11b" }
    Switch {
        property string configKey: "packets.exclude_11b"
        property string configProp: "checked"
        Component.onCompleted: root.configManager.register(this)
        onToggled: root.configManager.onControlChanged(this)
    }
}
