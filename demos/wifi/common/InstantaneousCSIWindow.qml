import "../common" as WiFi
import QtQuick.Controls.Material
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick
import QtCharts
import "../../common" as Common

Common.ESPARGOSApplication {
	id: window
    property Component symbolPlot
    readonly property bool showingSymbols: symbolPlot !== null && backend.displayMode === "symbols"
	visible: true
	minimumWidth: 800
	minimumHeight: 500

	color: "#11191e"
	title: "Instantaneous CSI: " + (showingSymbols ? "Data symbol constellation" : backend.constellation ? "Constellation" : (backend.timeDomain ? "Time Domain" : (backend.superResolution ? "Superresolution Time Domain" : "Frequency Domain")))

	// Tab20 color cycle reordered: https://github.com/matplotlib/matplotlib/blob/main/lib/matplotlib/_cm.py#L1293
	property var colorCycle: ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd", "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22", "#17becf", "#aec7e8", "#ffbb78", "#98df8a", "#ff9896", "#c5b0d5", "#c49c94", "#f7b6d2", "#c7c7c7", "#dbdb8d", "#9edae5"]

	ColumnLayout {
		height: parent.height
		width: parent.width

        Loader {
            Layout.fillWidth: true
            Layout.fillHeight: true
            active: window.showingSymbols
            visible: active
            sourceComponent: window.symbolPlot
        }

		Item {
			id: csiConstellationPane
			Layout.alignment: Qt.AlignTop
			Layout.fillWidth: true
			Layout.fillHeight: true
			visible: backend.constellation

			ChartView {
				id: csiConstellation
				anchors.centerIn: parent
				width: Math.min(parent.width, parent.height)
				height: width
				legend.visible: false
				legend.labelColor: "#e0e0e0"
				antialiasing: true
				backgroundColor: "#151f26"

				axes: [
					ValueAxis {
						id: csiConstellationIAxis

						min: -128
						max: 127
						titleText: "<font color=\"#e0e0e0\">I</font>"
						titleFont.bold: false
						gridLineColor: "#c0c0c0"
						tickInterval: Math.max(1, Math.round((max - min + 1) / 8))
						tickType: ValueAxis.TicksDynamic
						labelsColor: "#e0e0e0"
						labelFormat: "%d"
					},
					ValueAxis {
						id: csiConstellationQAxis

						min: -128
						max: 127
						titleText: "<font color=\"#e0e0e0\">Q</font>"
						titleFont.bold: false
						gridLineColor: "#c0c0c0"
						tickInterval: Math.max(1, Math.round((max - min + 1) / 8))
						tickType: ValueAxis.TicksDynamic
						labelsColor: "#e0e0e0"
						labelFormat: "%d"
					}
				]

				Component.onCompleted : {
					for (let ant = 0; ant < backend.sensorCount; ++ant) {
						let series = csiConstellation.createSeries(ChartView.SeriesTypeScatter, "tx-" + ant, csiConstellationIAxis, csiConstellationQAxis)
						series.markerSize = 7
						series.color = colorCycle[ant % colorCycle.length]
						series.borderColor = colorCycle[ant % colorCycle.length]
						series.useOpenGL = Qt.platform.os === "linux"
					}
				}
			}
		}

		ChartView {
			id: csiAmplitude
			Layout.alignment: Qt.AlignTop
			legend.visible: false
			legend.labelColor: "#e0e0e0"
			Layout.fillWidth: true
			Layout.fillHeight: true
			antialiasing: true
			backgroundColor: "#151f26"
			visible: !window.showingSymbols && !backend.constellation

			axes: [
				ValueAxis {
					id: csiAmplitudeSubcarrierAxis

					min: (backend.timeDomain || backend.superResolution) ? -backend.delayAxisLimit : -Math.floor(backend.subcarrierCount / 2)
					max: (backend.timeDomain || backend.superResolution) ? backend.delayAxisLimit : Math.floor(backend.subcarrierCount / 2)
					titleText: (backend.timeDomain || backend.superResolution) ? "<font color=\"#e0e0e0\">Delay [tap]</font>" : "<font color=\"#e0e0e0\">Subcarrier Index</font>"
					titleFont.bold: false
					gridLineColor: "#c0c0c0"
					tickInterval: backend.superResolution ? (backend.delayAxisLimit > 7 ? 5 : 1) : 20
					tickType: ValueAxis.TicksDynamic
					labelsColor: "#e0e0e0"
					labelFormat: "%d"
				},
				ValueAxis {
					id: csiAmplitudeAxis

					min: 0
					max: 0.02
					titleText: (backend.timeDomain || backend.superResolution) ? "<font color=\"#e0e0e0\">Power [linear]</font>" : "<font color=\"#e0e0e0\">Power [dB]</font>"
					titleFont.bold: false
					gridLineColor: "#c0c0c0"
					tickInterval: (backend.timeDomain || backend.superResolution)
						? Math.max(0.2, (max - min) / 6)
						: 5
					tickType: ValueAxis.TicksDynamic
					labelsColor: "#e0e0e0"
				}
			]

			Component.onCompleted : {
				for (let ant = 0; ant < backend.sensorCount; ++ant) {
					let series = csiAmplitude.createSeries(ChartView.SeriesTypeLine, "tx-" + ant, csiAmplitudeSubcarrierAxis, csiAmplitudeAxis)
					series.pointsVisible = false
					series.color = colorCycle[ant % colorCycle.length]
					series.useOpenGL = Qt.platform.os === "linux"
				}
			}
		}

		ChartView {
			id: csiPhase
			Layout.alignment: Qt.AlignTop
			legend.visible: false
			legend.labelColor: "#e0e0e0"
			Layout.fillWidth: true
			Layout.fillHeight: true
			antialiasing: true
			backgroundColor: "#151f26"
			visible: !window.showingSymbols && !backend.superResolution && !backend.constellation

			axes: [
				ValueAxis {
					id: csiPhaseSubcarrierAxis

					min: (backend.timeDomain || backend.superResolution) ? -backend.delayAxisLimit : -Math.floor(backend.subcarrierCount / 2)
					max: (backend.timeDomain || backend.superResolution) ? backend.delayAxisLimit : Math.floor(backend.subcarrierCount / 2)
					titleText: (backend.timeDomain || backend.superResolution) ? "<font color=\"#e0e0e0\">Delay [tap]</font>" : "<font color=\"#e0e0e0\">Subcarrier Index</font>"
					titleFont.bold: false
					gridLineColor: "#c0c0c0"
					tickInterval: backend.superResolution ? 5 : 20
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

			Component.onCompleted : {
				for (let ant = 0; ant < backend.sensorCount; ++ant) {
					let series = csiPhase.createSeries(ChartView.SeriesTypeLine, "tx-" + ant, csiPhaseSubcarrierAxis, csiPhaseAxis)
					series.pointsVisible = false
					series.color = colorCycle[ant % colorCycle.length]
					series.useOpenGL = Qt.platform.os === "linux"
				}
			}
		}
	}

	Timer {
		id: updateTimer
		interval: (backend.superResolution ? 1 / 30 : 1 / 60) * 1000
		running: !window.showingSymbols
		repeat: true
		onTriggered: {
			let amplitudeSeries = [];
			let phaseSeries = [];
			for (let i = 0; i < backend.sensorCount; ++i) {
				amplitudeSeries.push(backend.constellation ? csiConstellation.series(i) : csiAmplitude.series(i));
				phaseSeries.push(csiPhase.series(i));
			}

			backend.updateCSI(
				amplitudeSeries,
				phaseSeries,
				backend.constellation ? csiConstellationIAxis : csiAmplitudeSubcarrierAxis,
				backend.constellation ? csiConstellationQAxis : csiAmplitudeAxis
			)
		}
	}
}
