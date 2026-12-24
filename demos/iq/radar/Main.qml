import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../../common" as Common

Common.ESPARGOSApplication {
    id: window
    title: backend.pulse ? "Pulse compression radar" : "MIMO Radar"
    width: 1500
    height: 900
    receiverDrawerLabel: "⚙ Radar"
    readonly property var display: backend.display
    readonly property real floorDb: display.floor_db
    readonly property real displayMaximumDb: Math.max(floorDb + 1, display.ceiling_db, display.automatic_maximum ? backend.maximumDb : display.ceiling_db)
    readonly property real displaySpanDb: displayMaximumDb - floorDb
    readonly property bool linearScale: display.linear_scale
    readonly property real velocitySpan: display.full_velocity_range ? backend.velocityLimit : Math.min(2, backend.velocityLimit)

    readonly property var echo: {
        if (!backend.sweepStep || !backend.revision)
            return null
        const point = polarPlot.probe || velocityPlot.probe
        if (!point)
            return null
        const result = backend.inspectEcho(!!polarPlot.probe, point.x, point.y, velocityPlot.velocityPerPixel)
        return result.level === undefined ? null : result
    }

    footer: ToolBar {
        background: Rectangle { color: "#19252b" }
        Label {
            objectName: "radarStatus"
            width: parent.width
            padding: 8
            leftPadding: 24
            text: backend.status
            wrapMode: Text.WordWrap
            color: "#bac6cc"
        }
    }

    receiverDrawerComponent: Component {
        Common.AppDrawer {
            objectName: "radarDrawer"
            implicitHeight: window.height - headerHeight - window.footer.height
            edge: Qt.LeftEdge
            title: "Radar Settings"
            sections: ["transmitter", "receiver", "scan", "calibration"]
            // Each change interrupts the radar
            settings.live: false
            settings.enabled: !backend.busy
            Button {
                objectName: "mainTransmitButton"
                Layout.columnSpan: 2
                Layout.fillWidth: true
                text: backend.transmitting ? "■ Stop transmission" : "▶ Start transmission"
                enabled: !backend.busy
                onClicked: backend.command("run", backend.transmitting ? 0 : 1)
            }
            Button {
                objectName: "calibrateButton"
                Layout.columnSpan: 2
                Layout.fillWidth: true
                text: "Calibrate RX + TX"
                enabled: !backend.busy
                onClicked: backend.command("calibrate", 0)
            }
            Label {
                visible: backend.sweepStep > 0
                Layout.columnSpan: 2
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                text: (2 * backend.sweepLimit / Math.max(1, backend.sweepStep) + 1) + " angles in " + backend.sweepSeconds.toFixed(2) + " s"
            }
        }
    }
    appDrawerComponent: Component {
        Common.AppDrawer {
            objectName: "radarDisplayDrawer"
            implicitHeight: window.height - headerHeight - window.footer.height
            title: "Display Settings"
            sections: ["processing", "display"]
            settings.unavailable: backend.busy ? ({"processing.integration_time": "The radar is busy", "processing.range_maximum": "The radar is busy", "processing.short_windows": "The radar is busy"}) : ({})
            Label {
                Layout.columnSpan: 2
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                text: "Showing " + (backend.pulse ? backend.blindRange.toFixed(1) : "0") + " to " + backend.rangeMaximum.toFixed(1) + " m. Echoes from more than " + backend.unambiguousRange.toFixed(1) + " m would appear too close."
            }
        }
    }
    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 24
        spacing: 16
        RowLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 18
            RadarPlot {
                id: velocityPlot
                echo: window.echo
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.preferredWidth: 1
                title: backend.sweepStep ? "Range–Doppler across the sweep"
                                         : backend.pulse ? "Range–Doppler at boresight" : "Range–Doppler"
                textureName: "doppler"
                rangeMaximum: backend.rangeMaximum
                axisLabel: "Radial velocity (m/s, positive receding)"
                minimum: -window.velocitySpan
                maximum: window.velocitySpan
                dataMinimum: backend.velocityMinimum
                dataMaximum: backend.velocityLimit
                floorDb: window.floorDb
                spanDb: window.displaySpanDb
                linearScale: window.linearScale
            }
            RadarPolarPlot {
                id: polarPlot
                echo: window.echo
                rangeMaximum: backend.rangeMaximum
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.preferredWidth: 1.25
                floorDb: window.floorDb
                spanDb: window.displaySpanDb
                linearScale: window.linearScale
            }
        }
        RowLayout {
            Layout.alignment: Qt.AlignHCenter
            spacing: 12
            Label { text: window.linearScale ? Math.pow(10, window.floorDb / 10).toFixed(1) : window.floorDb.toFixed(0) }
            ShaderEffect {
                Layout.preferredWidth: 260
                Layout.preferredHeight: 16
                property var source: legendSource
                property real floorDb: 0
                property real spanDb: 1
                property real xLow: 0
                property real xHigh: 1
                property real beamspacePeriod: backend.beamspacePeriod
                property real polar: 0
                property real legend: 1
                property real linearScale: window.linearScale ? 1 : 0
                vertexShader: "heatmap.vert.qsb"
                fragmentShader: "heatmap.frag.qsb"
            }
            Image { id: legendSource; visible: false; source: "image://radar/doppler/" + backend.revision }
            Label { text: window.linearScale ? Math.pow(10, (window.floorDb + window.displaySpanDb) / 10).toFixed(1) + " × estimated noise power" : (window.floorDb + window.displaySpanDb).toFixed(0) + " dB above estimated noise" }
        }
        Label {
            Layout.alignment: Qt.AlignHCenter
            objectName: "echoReadout"
            text: window.echo ? window.echo.distance.toFixed(1) + " m · " + window.echo.angle + "° · "
                                + window.echo.velocity.toFixed(2) + " m/s · " + window.echo.level.toFixed(1) + " dB above estimated noise"
                  : backend.pulse ? backend.pulseDescription + " · Blind range: " + backend.blindRange.toFixed(1) + " m · " + (window.display.zero_doppler_filter ? "Moving echoes only" : "Stationary echoes included")
                                : "Move toward or away from the array. Stationary returns are suppressed."
            color: "#bac6cc"
        }
    }
}
