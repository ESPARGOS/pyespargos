import "../common" as WiFi
import QtQuick.Controls.Material
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick
import QtCharts
import "../../common" as Common

Common.ESPARGOSApplication {
	id: window
	receiverDrawerComponent: Component { WiFi.WiFiTransceiverDrawer {} }
	visible: true
	minimumWidth: 1000
	minimumHeight: 650

	color: "#11191e"
	title: "Radar CSI"

	// Tab20 color cycle reordered: https://github.com/matplotlib/matplotlib/blob/main/lib/matplotlib/_cm.py#L1293
	property var colorCycle: ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd", "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22", "#17becf", "#aec7e8", "#ffbb78", "#98df8a", "#ff9896", "#c5b0d5", "#c49c94", "#f7b6d2", "#c7c7c7", "#dbdb8d", "#9edae5"]
	property var amplitudeSeries: []
	property var phaseSeries: []

	appDrawerComponent: Component {
		Common.AppDrawer {
			settings.live: false
			Switch {
				Layout.columnSpan: 2
				text: "Transmit"
				checked: true
				onToggled: checked ? backend.applyRadarSchedule() : backend.disableRadarSchedule()
			}
		}
	}

	ColumnLayout {
		anchors.fill: parent

		ChartView {
			id: csiAmplitude
			Layout.fillWidth: true
			Layout.fillHeight: true
			legend.visible: false
			antialiasing: true
			animationOptions: ChartView.NoAnimation
			backgroundColor: "#151f26"

			axes: [
				ValueAxis {
					id: csiAmplitudeSubcarrierAxis
					min: -Math.floor(backend.subcarrierCount / 2)
					max: Math.floor(backend.subcarrierCount / 2) - 1
					titleText: "<font color=\"#e0e0e0\">Subcarrier Index</font>"
					titleFont.bold: false
					gridLineColor: "#c0c0c0"
					tickInterval: 20
					tickType: ValueAxis.TicksDynamic
					labelsColor: "#e0e0e0"
					labelFormat: "%d"
				},
				ValueAxis {
					id: csiAmplitudeAxis
					min: -70
					max: 70
					titleText: "<font color=\"#e0e0e0\">Power [dB]</font>"
					titleFont.bold: false
					gridLineColor: "#c0c0c0"
					tickInterval: 10
					tickType: ValueAxis.TicksDynamic
					labelsColor: "#e0e0e0"
				}
			]

			Component.onCompleted: {
				amplitudeSeries = []
				for (let link = 0; link < backend.linkCount; ++link) {
					let series = csiAmplitude.createSeries(ChartView.SeriesTypeLine, backend.linkName(link), csiAmplitudeSubcarrierAxis, csiAmplitudeAxis)
					series.pointsVisible = false
					series.color = colorCycle[link % colorCycle.length]
					series.useOpenGL = Qt.platform.os === "linux"
					amplitudeSeries.push(series)
				}
			}
		}

		ChartView {
			id: csiPhase
			Layout.fillWidth: true
			Layout.fillHeight: true
			legend.visible: false
			antialiasing: true
			animationOptions: ChartView.NoAnimation
			backgroundColor: "#151f26"

			axes: [
				ValueAxis {
					id: csiPhaseSubcarrierAxis
					min: -Math.floor(backend.subcarrierCount / 2)
					max: Math.floor(backend.subcarrierCount / 2) - 1
					titleText: "<font color=\"#e0e0e0\">Subcarrier Index</font>"
					titleFont.bold: false
					gridLineColor: "#c0c0c0"
					tickInterval: 20
					tickType: ValueAxis.TicksDynamic
					labelsColor: "#e0e0e0"
					labelFormat: "%d"
				},
				ValueAxis {
					id: csiPhaseAxis
					min: -3.14
					max: 3.14
					titleText: "<font color=\"#e0e0e0\">Phase [rad]</font>"
					titleFont.bold: false
					gridLineColor: "#c0c0c0"
					tickInterval: 2
					tickType: ValueAxis.TicksDynamic
					labelsColor: "#e0e0e0"
				}
			]

			Component.onCompleted: {
				phaseSeries = []
				for (let link = 0; link < backend.linkCount; ++link) {
					let series = csiPhase.createSeries(ChartView.SeriesTypeLine, backend.linkName(link), csiPhaseSubcarrierAxis, csiPhaseAxis)
					series.pointsVisible = false
					series.color = colorCycle[link % colorCycle.length]
					series.useOpenGL = Qt.platform.os === "linux"
					phaseSeries.push(series)
				}
			}
		}
	}

	Timer {
		id: updateTimer
		interval: 40
		running: !backend.initializing
		repeat: true
		onTriggered: backend.updateCSI(amplitudeSeries, phaseSeries, csiAmplitudeAxis)
	}
}
