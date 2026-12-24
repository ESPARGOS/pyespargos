import "../common" as WiFi
import QtQuick.Controls.Material
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick
import "../../common" as Common

Common.ESPARGOSApplication {
	id: window
	receiverDrawerComponent: Component { WiFi.WiFiTransceiverDrawer {} }
	visible: true
	minimumWidth: 600
	minimumHeight: 400

	color: "#11191e"
	title: "CSI Speedtest"

	property color textColor: "#DDDDDD"

	// Central throughput display
	Column {
		anchors.centerIn: parent
		spacing: 10
		visible: !backend.initializing

		Label {
			text: backend.throughput.toFixed(1)
			font.pixelSize: Math.max(80, window.width / 8)
			font.bold: true
			color: "#ffffff"
			anchors.horizontalCenter: parent.horizontalCenter
			horizontalAlignment: Text.AlignHCenter
		}

		Label {
			text: "packets / second"
			font.pixelSize: Math.max(20, window.width / 40)
			color: "#9fb3c8"
			anchors.horizontalCenter: parent.horizontalCenter
			horizontalAlignment: Text.AlignHCenter
		}

		Label {
			text: "Packets that at least " + backend.minAntennas + " of " + backend.sensorCount + " antennas received"
			font.pixelSize: Math.max(14, window.width / 60)
			color: "#667788"
			anchors.horizontalCenter: parent.horizontalCenter
			horizontalAlignment: Text.AlignHCenter
			topPadding: 20
		}
	}
}
