import QtQuick
import QtQuick.Layouts
import QtQuick.Controls
import QtQuick.Controls.Material
import "." as Common

// Panel for the settings of the demo. Demos can add their own controls above the settings.
Drawer {
	id: appdrawer

	property int headerHeight: 0
	property string title: "App Settings"
	default property alias content: contentLayout.data
	// Controls below the settings
	property alias footer: footerLayout.data
	property alias configManager: appConfigManager
	property alias settings: settingsPanel
	property var endpoint: appconfig
	// Groups of settings to show, by the first part of their names
	property var sections: backend.settingGroups.map(group => group.key.split(".")[0]).filter(section => section !== "generic" && section !== "receiver")

	implicitHeight: parent ? parent.height - headerHeight : 0
	y: headerHeight
	implicitWidth: 400
	edge: Qt.RightEdge
	dragMargin: 50
	modal: false

	background: Rectangle {
		radius: 0
		color: "#222a2f"
	}

	ScrollView {
		id: scrollView
		anchors.fill: parent
		anchors.leftMargin: 20
		anchors.rightMargin: 20
		contentWidth: availableWidth
		clip: true

		ColumnLayout {
			width: scrollView.availableWidth
			spacing: 10

			RowLayout {
				Layout.topMargin: 10
				Layout.minimumHeight: 48
				Label {
					text: appdrawer.title
					font.pixelSize: 18
					color: "#ffffff"
					elide: Text.ElideRight
					Layout.fillWidth: true
				}
				Common.ShowAllSwitch { panel: settingsPanel }
			}

			GridLayout {
				id: contentLayout
				visible: children.length > 0
				columns: 2
				columnSpacing: 16
				rowSpacing: 10
				Layout.fillWidth: true
			}

			Common.SettingsPanel {
				id: settingsPanel
				groups: backend.settingGroups.filter(group => appdrawer.sections.includes(group.key.split(".")[0]))
				configManager: appConfigManager
			}

			ColumnLayout {
				id: footerLayout
				visible: children.length > 0
				Layout.fillWidth: true
			}

			Button {
				objectName: "copySettings"
				visible: !backend.kioskMode
				text: copied.running ? "Copied" : "Copy settings as YAML"
				font.capitalization: Font.MixedCase
				Layout.alignment: Qt.AlignHCenter
				Layout.bottomMargin: 20
				ToolTip.visible: hovered && !copied.running
				ToolTip.text: "Everything that you changed, for a configuration file (-c) or the launcher"
				onClicked: {
					backend.copySettings()
					copied.restart()
				}
				Timer { id: copied; interval: 1500 }
			}
		}
	}

	Common.ConfigManager {
		id: appConfigManager
		endpoint: appdrawer.endpoint
	}

	Component.onCompleted: appConfigManager.fetchAndApply()
}
