import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Controls for settings, drawn from their descriptions (see demos/common/settings.py).
// The demos and the launcher use the same root.
ColumnLayout {
    id: root
    required property var groups
    required property var configManager
    // The part of the setting names that the configuration manager leaves out, such as "receiver."
    property string prefix: ""
    // Apply sliders while they move
    property bool live: true
    // Let settings go back to the value that the array stores
    property bool offerStored: false
    // Collect the essential settings of all groups at the top
    property bool essentialsFirst: false
    // Write the explanations below the names instead of showing them as tool tips
    property bool inlineHelp: false
    property bool showAll: false
    // Values of settings that another configuration manager holds
    property var known: ({})
    // Options as {value, text} that only the running program knows, by setting name
    property var choices: ({})
    // Reasons why settings have no effect at the moment, by setting name
    property var unavailable: ({})
    property int labelWidth: 150

    readonly property var essentials: essentialsFirst ? groups.reduce((found, group) => found.concat(group.settings.filter(setting => setting.level === "essential")), []) : []
    readonly property var shownGroups: (essentials.length ? [{key: "", title: "Most important", help: "", settings: essentials}] : []).concat(
        groups.map(group => Object.assign({}, group, {settings: group.settings.filter(setting => !essentials.length || setting.level !== "essential")})).filter(group => group.settings.length))
    readonly property bool hasExpertSettings: groups.some(group => group.settings.some(setting => setting.level === "expert"))

    function value(key) {
        if (key in known) return known[key]
        return configManager.value(key.startsWith(prefix) ? key.slice(prefix.length) : key)
    }
    // The options or the range that another setting leaves to this one
    function allowed(setting, other) {
        return setting.limits.find(limit => limit.value === other)?.allowed ?? null
    }
    // Move the settings that this one limits to options which are still available
    function adaptTo(key, value) {
        for (const setting of groups.reduce((all, group) => all.concat(group.settings), [])) {
            if (setting.limited_by !== key) continue
            const limits = allowed(setting, value), current = root.value(setting.key)
            if (!limits || current === null || current === undefined) continue
            const closest = setting.kind === "number" ? Math.max(limits[0], Math.min(limits[1], current))
                : limits.includes(current) ? current
                : typeof current === "number" ? limits.reduce((best, option) => Math.abs(option - current) < Math.abs(best - current) ? option : best) : limits[0]
            if (closest !== current) configManager.controls.find(control => control.setting?.key === setting.key)?.choose(closest)
        }
    }
    function relevant(setting) {
        return setting.when.every(condition => condition.values.includes(value(condition.key)))
    }

    spacing: 4
    Layout.fillWidth: true

    Repeater {
        model: root.shownGroups
        ColumnLayout {
            id: group
            required property var modelData
            required property int index
            spacing: root.inlineHelp ? 6 : 2
            Layout.fillWidth: true
            Layout.topMargin: index > 0 ? (root.inlineHelp ? 18 : 10) : 0
            visible: modelData.settings.some(setting => root.relevant(setting) && (root.showAll || setting.level !== "expert"))

            Label {
                text: group.modelData.title
                color: "#9fb3c8"
                font { pixelSize: root.inlineHelp ? 18 : 15; bold: true }
                Layout.fillWidth: true
            }
            Label {
                text: group.modelData.help
                visible: text.length > 0
                color: "#7d909b"
                font.pixelSize: 13
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
                Layout.bottomMargin: 4
            }
            Repeater {
                model: group.modelData.settings
                SettingRow {
                    required property var modelData
                    setting: modelData
                    panel: root
                    visible: root.relevant(modelData) && (root.showAll || modelData.level !== "expert")
                    Layout.fillWidth: true
                }
            }
        }
    }

    Switch {
        objectName: "showAllSettings"
        text: "Show all settings"
        visible: root.hasExpertSettings
        checked: root.showAll
        onToggled: root.showAll = checked
        Layout.topMargin: 6
    }
}
