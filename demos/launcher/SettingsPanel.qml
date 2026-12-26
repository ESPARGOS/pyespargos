import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Controls for all settings of a demo, drawn from their descriptions (see demos/common/settings.py)
ColumnLayout {
    id: root
    required property var groups
    required property var configManager
    // Include the settings for experts. ShowAllSwitch turns this on
    property bool showAll: false
    // Options as {value, text} that only the launcher knows, by setting name
    property var choices: ({})
    // Reasons why settings have no effect at the moment, by setting name
    property var unavailable: ({})
    property int labelWidth: 150

    // The essential settings of all groups come first
    readonly property var essentials: groups.reduce((found, group) => found.concat(group.settings.filter(setting => setting.level === "essential")), [])
    readonly property var shownGroups: (essentials.length ? [{key: "", title: "Most important", help: "", settings: essentials}] : []).concat(
        groups.map(group => Object.assign({}, group, {settings: group.settings.filter(setting => setting.level !== "essential")})).filter(group => group.settings.length))
    readonly property bool hasExpertSettings: groups.some(group => group.settings.some(setting => setting.level === "expert"))

    function value(key) {
        return configManager.value(key)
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
            spacing: 6
            Layout.fillWidth: true
            Layout.topMargin: index > 0 ? 18 : 0
            visible: modelData.settings.some(setting => root.relevant(setting) && (root.showAll || setting.level !== "expert"))

            Label {
                text: group.modelData.title
                color: "#ffffff"
                font { pixelSize: 18; bold: true }
                Layout.fillWidth: true
            }
            Label {
                text: group.modelData.help
                visible: text.length > 0
                color: "#ffffff"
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
}
