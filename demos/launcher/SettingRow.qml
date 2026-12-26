import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts
import "../common" as Common

// One setting with its name and a control that fits its kind.
RowLayout {
    id: row
    required property var setting
    required property var panel
    readonly property string configKey: setting.key
    readonly property string configProp: "value"
    property var value: null

    // Whether "no value" can be chosen, for example to keep what the array stores
    readonly property bool optional: setting.none !== ""
    readonly property string reason: panel.obstacle(setting)
    readonly property string help: [reason, setting.help].filter(text => text !== "").join("\n")
    readonly property bool wide: setting.control === "feed" && !optional || setting.kind === "sensors"
    // Values without a control for "no value" get a check box for it
    readonly property bool checkable: optional && (["number", "sensors"].includes(setting.kind) || setting.kind === "text" && setting.stored)
    readonly property bool chosen: value !== null && value !== undefined
    readonly property var allowed: setting.limited_by ? panel.allowed(setting, panel.value(setting.limited_by)) : null

    objectName: setting.key
    enabled: reason === ""
    spacing: 12

    function choose(chosen) {
        chosen = chosen ?? null
        if (setting.kind === "number" && chosen !== null) {
            if (allowed) chosen = Math.max(allowed[0], Math.min(allowed[1], chosen))
            // Scaled values such as 350 ms have rounding errors
            chosen = setting.whole ? Math.round(chosen) : Number(chosen.toPrecision(10))
            // Settings that limit each other, such as both ends of a range
            const margin = setting.step || Number.EPSILON
            if (setting.below && typeof panel.value(setting.below) === "number") chosen = Math.min(chosen, panel.value(setting.below) - margin)
            if (setting.above && typeof panel.value(setting.above) === "number") chosen = Math.max(chosen, panel.value(setting.above) + margin)
        }
        value = chosen
        panel.configManager.onControlChanged(this)
        panel.adaptTo(setting.key, chosen)
    }
    // A program update must not move a control that the user holds
    function isUserActive() { return control.item?.active ?? false }

    Component.onCompleted: panel.configManager.register(this)
    Component.onDestruction: panel.configManager?.unregister(this)

    ColumnLayout {
        spacing: 0
        Layout.preferredWidth: row.panel.labelWidth
        Layout.fillWidth: true
        Layout.minimumWidth: 60
        Label {
            text: row.setting.label
            color: row.enabled ? "#ffffff" : "#80ffffff"
            wrapMode: Text.WordWrap
            Layout.fillWidth: true
        }
        Label {
            visible: text !== ""
            text: row.help
            color: "#7d909b"
            font.pixelSize: 13
            wrapMode: Text.WordWrap
            Layout.fillWidth: true
        }
    }

    ColumnLayout {
        spacing: 0
        Layout.fillWidth: false
        Layout.preferredWidth: row.wide ? implicitWidth : 260
        CheckBox {
            objectName: "none"
            visible: row.checkable
            text: row.setting.none
            font.pixelSize: 14
            leftPadding: 0
            Binding on checked { value: !row.chosen; restoreMode: Binding.RestoreNone }
            onToggled: row.choose(checked ? null : row.setting.default ?? row.setting.range[1])
        }
        Loader {
            id: control
            enabled: row.chosen || !row.checkable
            Layout.fillWidth: true
            Layout.minimumHeight: 40
            sourceComponent: {
                if (row.setting.key in row.panel.choices) return listControl
                switch (row.setting.kind) {
                case "switch": return row.optional ? listControl : switchControl
                case "choice": return row.setting.control === "feed" && !row.optional ? feedControl : listControl
                case "number": return numberControl
                case "sensors": return sensorsControl
                default: return textControl
                }
            }
        }
    }

    Component {
        id: switchControl
        Item {
            readonly property bool active: toggle.down
            implicitHeight: toggle.implicitHeight
            Switch {
                id: toggle
                objectName: "control"
                anchors.verticalCenter: parent.verticalCenter
                leftPadding: 0
                Accessible.name: row.setting.label
                Binding on checked { value: row.value === true; restoreMode: Binding.RestoreNone }
                onToggled: row.choose(checked)
            }
        }
    }

    Component {
        id: listControl
        ComboBox {
            id: list
            objectName: "control"
            readonly property bool active: down || popup.visible
            readonly property var options: {
                let options = row.setting.kind === "switch" ? [{value: true, text: "On"}, {value: false, text: "Off"}]
                    : row.setting.key in row.panel.choices ? row.panel.choices[row.setting.key]
                    : row.setting.options
                if (row.allowed) options = options.map(option => Object.assign({}, option, {blocked: !row.allowed.includes(option.value)}))
                if (row.optional) options = [{value: null, text: row.setting.none}].concat(options)
                // The array can also have a value that is not offered here
                if (row.value !== null && row.value !== undefined && !options.some(option => option.value === row.value))
                    options = options.concat([{value: row.value, text: String(row.value)}])
                return options
            }
            model: options
            textRole: "text"
            displayText: currentIndex >= 0 ? currentText : "Not the same everywhere"
            Accessible.name: row.setting.label
            function showValue() { currentIndex = options.findIndex(option => option.value === row.value) }
            onModelChanged: showValue()
            Component.onCompleted: showValue()
            Connections { target: row; function onValueChanged() { list.showValue() } }
            // The keyboard also reaches the options that are greyed out
            onActivated: index => options[index].blocked ? showValue() : row.choose(options[index].value)
            delegate: MenuItem {
                required property var modelData
                required property int index
                width: ListView.view.width
                text: modelData.text
                enabled: !modelData.blocked
                Material.foreground: list.currentIndex === index ? Material.accent : list.Material.foreground
                highlighted: list.highlightedIndex === index
            }
        }
    }

    Component {
        id: feedControl
        Common.RFSwitchControl {
            objectName: "control"
            readonly property bool active: isUserActive()
            feeds: row.setting.options.map(option => option.value)
            Binding on value { value: row.value ?? ""; restoreMode: Binding.RestoreNone }
            onActivated: feed => row.choose(feed)
        }
    }

    Component {
        id: sensorsControl
        GridLayout {
            readonly property bool active: false
            columns: 4
            columnSpacing: 0
            rowSpacing: 0
            Repeater {
                model: 8
                CheckBox {
                    required property int index
                    text: index.toString()
                    padding: 4
                    readonly property bool selected: row.value?.includes(index) ?? false
                    enabled: !(selected && row.value.length === 1)
                    Binding on checked { value: selected; restoreMode: Binding.RestoreNone }
                    onToggled: row.choose(checked ? row.value.concat([index]).sort() : row.value.filter(sensor => sensor !== index))
                }
            }
        }
    }

    Component {
        id: numberControl
        ColumnLayout {
            id: number
            readonly property bool active: slider.pressed
            readonly property real scale: row.setting.scale
            readonly property real low: (row.allowed ?? row.setting.range)[0] ?? -1e9
            readonly property real high: (row.allowed ?? row.setting.range)[1] ?? 1e9
            readonly property bool sliding: row.setting.step > 0 && (high - low) / row.setting.step <= 500
            readonly property real shown: (row.value ?? row.setting.default ?? high) / scale
            function describe(shown) {
                const special = row.setting.texts.find(entry => entry.value === shown * scale)
                if (special) return special.text
                const step = row.setting.step / scale
                const decimals = step > 0 && step < 1 ? Math.min(3, Math.ceil(-Math.log(step) / Math.LN10 - 1e-9)) : step > 0 ? 0 : 3
                const text = step > 0 && step < 1 ? shown.toFixed(decimals) : Number(shown.toFixed(decimals)).toString()
                return text + (row.setting.unit ? " " + row.setting.unit : "")
            }
            spacing: 0
            Common.GainSlider {
                id: slider
                objectName: "control"
                visible: number.sliding
                Layout.fillWidth: true
                from: number.low / number.scale
                to: number.high / number.scale
                stepSize: row.setting.step / number.scale
                title: row.setting.label
                unit: row.setting.unit
                valueText: row.chosen ? number.describe(value) : "–"
                valueWidthSample: number.describe(to).length > number.describe(from).length ? number.describe(to) : number.describe(from)
                Binding on value { value: number.shown; restoreMode: Binding.RestoreNone }
                onValueChanged: if (pressed) row.choose(value * number.scale)
                onEdited: row.choose(value * number.scale)
            }
            Common.NumberButton {
                objectName: "control"
                visible: !number.sliding
                Layout.fillWidth: true
                title: row.setting.label
                unit: row.setting.unit
                minimum: number.low / number.scale
                maximum: number.high / number.scale
                decimals: row.setting.whole && number.scale === 1 ? 0 : 3
                assignOnEdit: false
                value: number.shown
                text: row.chosen ? number.describe(value) : "–"
                onEdited: entered => row.choose(entered * number.scale)
            }
        }
    }

    Component {
        id: textControl
        TextField {
            objectName: "control"
            readonly property bool active: activeFocus
            opacity: enabled ? 1 : 0.4
            readonly property var entries: row.setting.several ? text.split(",").map(entry => entry.trim()).filter(entry => entry !== "") : [text.trim()]
            // JavaScript has a flag instead of (?i)
            readonly property bool valid: entries.every(entry => entry === "" || new RegExp("^(?:" + (row.setting.pattern.replace("(?i)", "") || ".*") + ")$", "i").test(entry))
            placeholderText: text ? "" : row.optional ? row.setting.none : row.setting.example ? "e.g. " + row.setting.example : ""
            color: valid ? "#ffffff" : "#ff6b6b"
            Accessible.name: row.setting.label
            Binding on text { value: row.setting.several ? (row.value ?? []).join(", ") : row.value ?? ""; restoreMode: Binding.RestoreNone }
            onEditingFinished: if (valid) row.choose(row.setting.several ? entries : entries[0] === "" && row.optional ? null : entries[0])
        }
    }
}
