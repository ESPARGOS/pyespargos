import "../common" as WiFi
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Controls.Material
import "../../common" as Common

Common.ESPARGOSApplication {
	id: window
	receiverDrawerComponent: Component { WiFi.WiFiTransceiverDrawer {} }
	visible: true
	minimumWidth: 980
	minimumHeight: 640

	color: "#11191e"
	title: "Radar Schedule Check"

	appDrawerComponent: Component {
		Common.AppDrawer {
			Button {
				Layout.columnSpan: 2
				Layout.fillWidth: true
				text: "Transmit with these settings"
				font.capitalization: Font.MixedCase
				onClicked: backend.applyRadarSchedule()
			}
			Button {
				Layout.columnSpan: 2
				Layout.fillWidth: true
				text: "Stop"
				font.capitalization: Font.MixedCase
				onClicked: backend.disableRadarSchedule()
			}
		}
	}

	ColumnLayout {
		anchors.fill: parent
		anchors.margins: 36
		spacing: 18

		Label {
			text: backend.statusText
			color: "#ffffff"
			font.pixelSize: 22
		}

		Label {
			text: backend.latestSource
			color: "#9fb3c8"
			font.pixelSize: 16
		}

		Label {
			text: "Radar packets processed: " + backend.packetCount
			color: "#9fb3c8"
			font.pixelSize: 16
		}

		Label {
			text: "Rolling mean error and standard deviation to the expected transmit time in the common reference clock"
			color: "#d9e6ee"
			font.pixelSize: 14
		}

		Rectangle {
			Layout.fillWidth: true
			Layout.minimumHeight: 210
			radius: 8
			color: "#0d1418"
			border.color: "#2e4656"
			border.width: 1

			ScrollView {
				anchors.fill: parent
				anchors.margins: 12
				clip: true

				Label {
					text: backend.txRxTimestampTableText
					color: "#b7f7c0"
					font.pixelSize: 13
					font.family: "monospace"
				}
			}
		}

		GridLayout {
			Layout.fillWidth: true
			Layout.fillHeight: true
			columns: 4
			columnSpacing: 14
			rowSpacing: 14

			Repeater {
				model: backend.sensorCount

				Rectangle {
					Layout.fillWidth: true
					Layout.minimumWidth: 150
					Layout.minimumHeight: 110
					radius: 8
					color: "#1a252d"
					border.color: "#2e4656"
					border.width: 1

					Column {
						anchors.centerIn: parent
						spacing: 8

						Label {
							text: "Sensor " + index.toString().padStart(2, " ")
							color: "#ffffff"
							font.pixelSize: 18
							font.family: "monospace"
							horizontalAlignment: Text.AlignHCenter
						}

						Label {
							text: backend.radarResidualTexts[index]
							color: "#8be28b"
							font.pixelSize: 22
							font.bold: true
							font.family: "monospace"
							horizontalAlignment: Text.AlignHCenter
						}
					}
				}
			}
		}
	}
}
