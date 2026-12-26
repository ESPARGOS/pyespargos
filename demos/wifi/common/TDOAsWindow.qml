import "../common" as WiFi
import QtQuick.Controls.Material
import QtQuick.Controls
import QtQuick.Layouts
import QtCharts
import QtQuick
import "../../common" as Common

Common.ESPARGOSApplication {
	id: window
	property bool selectablePreamble: true
	visible: true
	minimumWidth: 800
	minimumHeight: 500

	color: "#11191e"
	title: "Perceived TDOAs over Time"

	// Tab20 color cycle reordered: https://github.com/matplotlib/matplotlib/blob/main/lib/matplotlib/_cm.py#L1293
	property var colorCycle: ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd", "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22", "#17becf", "#aec7e8", "#ffbb78", "#98df8a", "#ff9896", "#c5b0d5", "#c49c94", "#f7b6d2", "#c7c7c7", "#dbdb8d", "#9edae5"]
	property color textColor: "#DDDDDD"

	appDrawerComponent: Component {
		Common.AppDrawer {
			id: appDrawer
			title: "Settings"
			endpoint: appconfig

			Label { Layout.columnSpan: 2; text: "TDoA Settings"; color: "#9fb3c8" }

			Label { text: "Algorithm"; color: "#ffffff"; horizontalAlignment: Text.AlignRight; Layout.alignment: Qt.AlignRight; Layout.fillWidth: true }
			ComboBox {
				id: algorithmCombo
				property string configKey: "display.algorithm"
				property string configProp: "currentValue"
				Component.onCompleted: appDrawer.configManager.register(this)
				onCurrentValueChanged: appDrawer.configManager.onControlChanged(this)
				implicitWidth: 210

				model: [
					{ value: "phase_slope", text: "Phase Slope" },
					{ value: "music", text: "Root-MUSIC" },
					{ value: "unwrap", text: "Phase Unwrap" },
					{ value: "sensor_timestamp", text: "Sensor Timestamp" }
				]
				textRole: "text"
				valueRole: "value"
				currentValue: "phase_slope"
			}

			Label { text: "Average"; color: "#ffffff"; horizontalAlignment: Text.AlignRight; Layout.alignment: Qt.AlignRight; Layout.fillWidth: true }
			Switch {
				id: averageSwitch
				property string configKey: "display.average"
				property string configProp: "checked"
				Component.onCompleted: appDrawer.configManager.register(this)
				onCheckedChanged: appDrawer.configManager.onControlChanged(this)
				implicitWidth: 80
				checked: false
			}

			Label { text: "Max Age (s)"; color: "#ffffff"; horizontalAlignment: Text.AlignRight; Layout.alignment: Qt.AlignRight; Layout.fillWidth: true }
			SpinBox {
				id: maxAgeSpinBox
				property string configKey: "display.time_span"
				property string configProp: "value"
				property var encode: function(v) { return v }
				property var decode: function(v) { return Number(v) }
				Component.onCompleted: appDrawer.configManager.register(this)
				onValueChanged: appDrawer.configManager.onControlChanged(this)
				implicitWidth: 210
				from: 1
				to: 60
				value: 10
			}

			Loader {
				active: window.selectablePreamble
				visible: false
				sourceComponent: Component { WiFi.CSIAppSettings { insertBefore: genericAppSettingsAnchor } }
			}

			Item {
				id: genericAppSettingsAnchor
				Layout.columnSpan: 2
				width: 0
				height: 0
				visible: false
			}

			WiFi.CSIBacklogSettings {
				showFormatControls: window.selectablePreamble
				configManager: appDrawer.configManager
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

	Rectangle {
		anchors.fill: parent
		anchors.margins: 10
		color: "#151f26"
		opacity: 1

		ColumnLayout {
			anchors.fill: parent
			Layout.alignment: Qt.AlignCenter

			ChartView {
				Layout.alignment: Qt.AlignCenter

				id: tdoasOverTime
				legend.visible: false
				Layout.fillWidth: true
				Layout.fillHeight: true
				Layout.margins: 10

				antialiasing: true
				backgroundColor: "#11191e"

				property real adaptiveYMargin: 0.15

				function rescaleYAxis() {
					let minY = Infinity
					let maxY = -Infinity

					for (let ant = 0; ant < tdoasOverTime.count; ++ant) {
						let s = tdoasOverTime.series(ant)
						for (let i = 0; i < s.count; ++i) {
							let point = s.at(i)
							if (isNaN(point.y))
								continue
							minY = Math.min(minY, point.y)
							maxY = Math.max(maxY, point.y)
						}
					}

					if (!isFinite(minY) || !isFinite(maxY)) {
						tdoasOverTimeYAxis.min = -40
						tdoasOverTimeYAxis.max = 40
						return
					}

					if (minY === maxY) {
						let halfSpan = Math.max(5, Math.abs(minY) * 0.2)
						tdoasOverTimeYAxis.min = minY - halfSpan
						tdoasOverTimeYAxis.max = maxY + halfSpan
						return
					}

					let span = maxY - minY
					let margin = Math.max(2, span * tdoasOverTime.adaptiveYMargin)
					tdoasOverTimeYAxis.min = minY - margin
					tdoasOverTimeYAxis.max = maxY + margin
				}

				axes: [
					ValueAxis {
						id: tdoasOverTimeXAxis

						min: 0
						max: 20
						titleText: "<font color=\"#e0e0e0\">Elapsed Time [s]</font>"
						titleFont.bold: false
						gridLineColor: "#c0c0c0"
						tickInterval: 5
						tickType: ValueAxis.TicksDynamic
						labelsColor: "#e0e0e0"
					},
					ValueAxis {
						id: tdoasOverTimeYAxis

						min: -40
						max: 40
						titleText: "<font color=\"#e0e0e0\">Time of Arrival Difference [ns]</font>"
						titleFont.bold: false
						gridLineColor: "#c0c0c0"
						tickCount: 7
						minorTickCount: 0
						labelsColor: "#e0e0e0"
					}
				]

				function createTraces(antennas) {
					removeAllSeries()
					for (let ant = 0; ant < antennas; ++ant) {
						let phaseSeries = tdoasOverTime.createSeries(ChartView.SeriesTypeLine, "rx-" + ant, tdoasOverTimeXAxis, tdoasOverTimeYAxis)
						phaseSeries.pointsVisible = false
						phaseSeries.color = colorCycle[ant % colorCycle.length]
						phaseSeries.useOpenGL = Qt.platform.os === "linux"
					}
				}

				Timer {
					interval: 1 * 1000
					running: true
					repeat: true
					onTriggered: {
						// All antennas share a time axis, even if one stops reporting.
						for (let ant = 0; ant < tdoasOverTime.count; ++ant) {
							let s = tdoasOverTime.series(ant)
							let expired = 0
							while (expired < s.count && s.at(expired).x < tdoasOverTimeXAxis.min)
								++expired
							if (expired) s.removePoints(0, expired)
						}

						tdoasOverTime.rescaleYAxis()
					}
				}

				Timer {
					interval: 1 / 30 * 1000
					running: true
					repeat: true
					onTriggered: {
						backend.update()
					}
				}

				Connections {
					target: backend

					function onResetPlot() {
						tdoasOverTime.removeAllSeries()
					}

					function onUpdateTDOAs(time, tdoas) {
						const chart = tdoasOverTime
						const first = chart.count !== tdoas.length
						if (first) chart.createTraces(tdoas.length)
						tdoasOverTimeXAxis.max = time
						tdoasOverTimeXAxis.min = time - backend.maxCSIAge
						let rescale = first
						for (let ant = 0; ant < tdoas.length; ++ant) {
							const y = tdoas[ant]
							if (!isFinite(y)) continue
							chart.series(ant).append(time, y)
							if (y < tdoasOverTimeYAxis.min || y > tdoasOverTimeYAxis.max)
								rescale = true
						}
						if (rescale) chart.rescaleYAxis()
					}
				}
			}
		}
	}
}
