import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts
import "../../common" as Common

Common.ReceiverDrawer {
	id: root
	property bool needCalibration: false
	readonly property string tuning: configManager.value("channel") + "/" + configManager.value("secondary_channel")
	onTuningChanged: if (opened) needCalibration = true

	Common.CalibrationButton {
		needCalibration: root.needCalibration
		onClicked: {
			root.configManager.action("calibrate")
			root.needCalibration = false
		}
	}
	RowLayout {
		Layout.columnSpan: 2
		Layout.fillWidth: true
		Button {
			text: "Read from array"
			font.capitalization: Font.MixedCase
			Layout.fillWidth: true
			onClicked: root.configManager.action("reload_config")
		}
		Button {
			text: "Reset to defaults"
			font.capitalization: Font.MixedCase
			Layout.fillWidth: true
			onClicked: root.configManager.action("reset_config")
		}
	}
	CheckBox {
		Layout.columnSpan: 2
		text: "Disable tooltips"
		checked: !(ApplicationWindow.window?.tooltipsEnabled ?? true)
		onToggled: if (ApplicationWindow.window) ApplicationWindow.window.tooltipsEnabled = !checked
	}
}
