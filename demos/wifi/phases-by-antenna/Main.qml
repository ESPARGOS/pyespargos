import "../common" as WiFi
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtCharts
import "../../common" as Common

Common.ESPARGOSApplication {
	id: window
	receiverDrawerComponent: Component { WiFi.WiFiTransceiverDrawer {} }
	visible: true
	minimumWidth: 800
	minimumHeight: 500

	color: "#11191e"
	title: "Phases by Antenna"

    Common.PhaseArrays {
        id: antennaArray
        anchors.fill: parent
        rowCount: backend.numberOfRows
        columns: backend.numberOfColumns
    }

	Timer {
		interval: 1 / 60 * 1000
		running: true
		repeat: true
		onTriggered: {
			backend.updateRequest()
		}
	}

	Connections {
		target: backend

        function onUpdatePhases(panels) { antennaArray.panels = panels }
    }
}
