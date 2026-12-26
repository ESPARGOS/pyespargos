import "../common" as WiFi
import "."

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Controls.Material
import "../../common" as Common
import "../../common/camera" as Camera

Common.ESPARGOSApplication {
	id: window
	property bool selectablePreamble: true
	visible: true
	minimumWidth: 800
	minimumHeight: 500

	color: "#333333"
	

	appDrawerComponent: Component {
		Common.AppDrawer {
			id: appDrawer
			title: "App Settings"
			endpoint: appconfig

			CheckBox {
				id: advancedSettings
				Layout.columnSpan: 2
				text: "Show advanced"
				checked: false
				indicator.width: 18
				indicator.height: 18
			}

            Camera.CameraSettings { configManager: appDrawer.configManager }
			Label { Layout.columnSpan: 2; text: "Receiver"; color: "#9fb3c8" }
			Label { text: "MAC List"; color: "#ffffff"; horizontalAlignment: Text.AlignRight; Layout.alignment: Qt.AlignRight; Layout.fillWidth: true }
			Switch {
				id: macListEnabled
				property string configKey: "display.senders"
				property string configProp: "checked"
				Component.onCompleted: appDrawer.configManager.register(this)
				onCheckedChanged: appDrawer.configManager.onControlChanged(this)
				implicitWidth: 80
				checked: false
			}

			Label { Layout.columnSpan: 2; text: "Beamforming"; color: "#9fb3c8" }
			Label { text: "Method"; color: "#ffffff"; horizontalAlignment: Text.AlignRight; Layout.alignment: Qt.AlignRight; Layout.fillWidth: true }
			ComboBox {
				id: beamformerType
				property string configKey: "beamformer.method"
				property string configProp: "currentValue"
				Component.onCompleted: appDrawer.configManager.register(this)
                objectName: "beamformingMethod"
                readonly property bool hasDelay: currentValue === "Bartlett"
                onActivated: appDrawer.configManager.onControlChanged(this)
				implicitWidth: 210
				model: ["Bartlett", "MVDR", "MUSIC"].concat(rootMusicAvailable ? ["Root-MUSIC"] : [])
				currentValue: "Bartlett"
			}

            Common.MultipathSettings { configManager: appDrawer.configManager; method: beamformerType.currentText }
            Common.PolarizationDisplaySettings { configManager: appDrawer.configManager }

			Label { text: "Azimuth pixels"; color: "#ffffff"; horizontalAlignment: Text.AlignRight; Layout.alignment: Qt.AlignRight; Layout.fillWidth: true; visible: advancedSettings.checked }
			Common.GainSlider {
				id: resolutionAzimuth
				property string configKey: "beamformer.resolution_azimuth"
				property string configProp: "value"
				property var encode: function(v) { return Math.round(v) }
				property var decode: function(v) { return Number(v) }
				from: 4
				to: 128
				stepSize: 1
				implicitWidth: 210
				Component.onCompleted: appDrawer.configManager.register(this)
				onValueChanged: appDrawer.configManager.onControlChanged(this)
				value: 64
				visible: advancedSettings.checked
			}

			Label { text: "Elevation pixels"; color: "#ffffff"; horizontalAlignment: Text.AlignRight; Layout.alignment: Qt.AlignRight; Layout.fillWidth: true; visible: advancedSettings.checked }
			Common.GainSlider {
				id: resolutionElevation
				property string configKey: "beamformer.resolution_elevation"
				property string configProp: "value"
				property var encode: function(v) { return Math.round(v) }
				property var decode: function(v) { return Number(v) }
				from: 4
				to: 128
				stepSize: 1
				implicitWidth: 210
				Component.onCompleted: appDrawer.configManager.register(this)
				onValueChanged: appDrawer.configManager.onControlChanged(this)
				value: 32
				visible: advancedSettings.checked
			}

			// Bartlett retains the complex field at each subcarrier.
			Label { text: "Color"; color: "#ffffff"; horizontalAlignment: Text.AlignRight; Layout.alignment: Qt.AlignRight; Layout.fillWidth: true; visible: beamformerType.hasDelay }
			ComboBox {
				id: colorizeDelay
				property string configKey: "display.colors"
				property string configProp: "currentIndex"
				// One setting covers this list and the overlay below
				property var encode: function(v) { return overlayMode.currentIndex === 1 ? "power" : v === 1 ? "delay" : "brightness" }
				property var decode: function(v) { return v === "power" ? currentIndex : v === "delay" ? 1 : 0 }
				Component.onCompleted: appDrawer.configManager.register(this)
				onCurrentIndexChanged: appDrawer.configManager.onControlChanged(this)
				implicitWidth: 210
				model: ["Power", "Relative delay"]
				currentIndex: 0
				visible: beamformerType.hasDelay
			}

			Label { text: "Max Delay"; color: "#ffffff"; horizontalAlignment: Text.AlignRight; Layout.alignment: Qt.AlignRight; Layout.fillWidth: true; visible: beamformerType.hasDelay && colorizeDelay.currentIndex === 1 }
			Common.GainSlider {
				id: maxDelay
				property string configKey: "display.max_delay"
				property string configProp: "value"
				from: 0.01
				to: 2.8
				stepSize: 0.01
				implicitWidth: 210
				Component.onCompleted: appDrawer.configManager.register(this)
				onValueChanged: appDrawer.configManager.onControlChanged(this)
				value: 0.2
				visible: beamformerType.hasDelay && colorizeDelay.currentIndex === 1
				valueText: value.toFixed(2)
				valueWidthSample: "0.00"
				toolTipText: "In samples. Color hue indicates relative delay up to this maximum."
			}

			Label { Layout.columnSpan: 2; text: "Visualization"; color: "#9fb3c8" }

			Label { text: "Overlay"; color: "#ffffff"; horizontalAlignment: Text.AlignRight; Layout.alignment: Qt.AlignRight; Layout.fillWidth: true }
			ComboBox {
				id: overlayMode
				property string configKey: "display.colors"
				property string configProp: "currentIndex"
				property var encode: function(v) { return v === 1 ? "power" : colorizeDelay.currentIndex === 1 ? "delay" : "brightness" }
				property var decode: function(v) { return v === "power" ? 1 : 0 }
				Component.onCompleted: appDrawer.configManager.register(this)
				onCurrentIndexChanged: appDrawer.configManager.onControlChanged(this)
				implicitWidth: 210
				model: ["Default", "Power"]
				currentIndex: 0
			}

			Label {
				Layout.columnSpan: 2
				text: "Exposure Settings"
				color: "#9fb3c8"
				visible: overlayMode.currentIndex === 0
			}

			Label { text: "Manual"; color: "#ffffff"; horizontalAlignment: Text.AlignRight; Layout.alignment: Qt.AlignRight; Layout.fillWidth: true; visible: overlayMode.currentIndex === 0 }
			Switch {
				id: manualExposure
				property string configKey: "display.exposure"
				property string configProp: "checked"
				// Without a value, the exposure is automatic
				property var encode: function(v) { return v ? exposureSlider.value : null }
				property var decode: function(v) { return v !== null }
				Component.onCompleted: appDrawer.configManager.register(this)
				onCheckedChanged: appDrawer.configManager.onControlChanged(this)
				implicitWidth: 80
				checked: false
				visible: overlayMode.currentIndex === 0
			}

			Label { text: "Brightness"; color: "#ffffff"; horizontalAlignment: Text.AlignRight; Layout.alignment: Qt.AlignRight; Layout.fillWidth: true; visible: overlayMode.currentIndex === 0 && manualExposure.checked }
			Common.GainSlider {
				id: exposureSlider
				property string configKey: "display.exposure"
				property string configProp: "value"
				property var decode: function(v) { return v ?? value }
				from: 0.0
				to: 1.0
				stepSize: 0.01
				implicitWidth: 210
				Component.onCompleted: appDrawer.configManager.register(this)
				onValueChanged: if (manualExposure.checked) appDrawer.configManager.onControlChanged(this)
				value: 0.5
				visible: overlayMode.currentIndex === 0 && manualExposure.checked
				valueText: value.toFixed(2)
				valueWidthSample: "0.00"
			}

			Loader {
                active: window.selectablePreamble
                visible: false
                sourceComponent: Component {
                    WiFi.CSIAppSettings { insertBefore: genericAppSettingsAnchor }
                }
			}

			Item {
				id: genericAppSettingsAnchor
				Layout.columnSpan: 2
				width: 0
				height: 0
				visible: false
			}

			WiFi.CSIBacklogSettings {
				configManager: appDrawer.configManager
				showFormatControls: window.selectablePreamble
				ageKey: "packets.max_age"
				minimumAgeMs: 0
				maximumAgeMs: 2000
				ageStepMs: 50
			}

			// Spacer
			Rectangle {
				id: endSpacer
				Layout.columnSpan: 2
				width: 1; height: 30
				color: "transparent"
			}
		}
	}

	CameraOverlay {
		anchors.fill: parent
	}
}
