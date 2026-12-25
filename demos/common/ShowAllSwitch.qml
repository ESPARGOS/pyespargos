import QtQuick
import QtQuick.Controls

// Shows the settings for experts in a SettingsPanel. Belongs into the title row above it.
Switch {
    required property SettingsPanel panel
    objectName: "showAllSettings"
    text: "Show all"
    visible: panel.hasExpertSettings
    checked: panel.showAll
    onToggled: panel.showAll = checked
}
