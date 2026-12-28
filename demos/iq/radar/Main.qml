import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../../common" as Common

Common.ESPARGOSApplication {
    id: window
    title: backend.duplex ? "Duplex Pulse Radar" : backend.pulse ? "Pulse compression radar" : "MIMO Radar"
    width: 1500
    height: 900
    receiverDrawerLabel: "⚙ Radar"
    property bool suppressStationary: true
    property real minimumVelocity: 0
    property real floorDb: 12
    property real ceilingDb: 24
    property bool linearScale: true
    property bool automaticMaximum: true
    readonly property real displayMaximumDb: Math.max(floorDb + 1, ceilingDb, automaticMaximum ? backend.maximumDb : ceilingDb)
    readonly property real displaySpanDb: displayMaximumDb - floorDb
    property bool fullVelocityRange: false
    readonly property real velocitySpan: fullVelocityRange ? backend.velocityLimit : Math.min(2, backend.velocityLimit)

    readonly property var echo: {
        if (!backend.sweepStep || !backend.revision)
            return null
        const point = polarPlot.probe || velocityPlot.probe
        if (!point)
            return null
        const result = backend.inspectEcho(!!polarPlot.probe, point.x, point.y, velocityPlot.velocityPerPixel)
        return result.level === undefined ? null : result
    }

    Common.ConfigManager {
        id: settings
        endpoint: appconfig
        Component.onCompleted: fetchAndApply()
    }
    QtObject {
        property string configKey: "display.zero_doppler_filter"
        property string configProp: "value"
        property alias value: window.suppressStationary
        Component.onCompleted: if (backend.pulse) settings.register(this)
        onValueChanged: if (backend.pulse) settings.onControlChanged(this)
    }
    QtObject {
        property string configKey: "display.minimum_velocity"
        property string configProp: "value"
        property alias value: window.minimumVelocity
        Component.onCompleted: if (backend.pulse) settings.register(this)
        onValueChanged: if (backend.pulse) settings.onControlChanged(this)
    }
    QtObject {
        property string configKey: "display.floor_db"
        property string configProp: "value"
        property alias value: window.floorDb
        Component.onCompleted: settings.register(this)
        onValueChanged: settings.onControlChanged(this)
    }
    QtObject {
        property string configKey: "display.ceiling_db"
        property string configProp: "value"
        property alias value: window.ceilingDb
        Component.onCompleted: settings.register(this)
        onValueChanged: settings.onControlChanged(this)
    }
    QtObject {
        property string configKey: "display.linear_scale"
        property string configProp: "value"
        property alias value: window.linearScale
        Component.onCompleted: settings.register(this)
        onValueChanged: settings.onControlChanged(this)
    }
    QtObject {
        property string configKey: "display.automatic_maximum"
        property string configProp: "value"
        property alias value: window.automaticMaximum
        Component.onCompleted: settings.register(this)
        onValueChanged: settings.onControlChanged(this)
    }
    QtObject {
        property string configKey: "display.full_velocity_range"
        property string configProp: "value"
        property alias value: window.fullVelocityRange
        Component.onCompleted: settings.register(this)
        onValueChanged: settings.onControlChanged(this)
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
            id: radarDrawer
            implicitHeight: window.height - headerHeight - window.footer.height
            edge: Qt.LeftEdge
            title: "Radar"
            contentLayout.width: Math.max(0, radarDrawer.width - 40)
            Button {
                objectName: "mainTransmitButton"
                Layout.columnSpan: 2
                Layout.fillWidth: true
                text: backend.transmitting ? "■ Stop transmission" : "▶ Start transmission"
                enabled: !backend.busy
                onClicked: backend.command("run", backend.transmitting ? 0 : 1)
            }
            Label { visible: !backend.duplex; text: "TX calibration" }
            ComboBox {
                visible: !backend.duplex
                objectName: "txCalibrationSelector"
                Layout.fillWidth: true
                model: ["Automatic", "Monitor", "Reciprocity"]
                enabled: !backend.busy
                property string configKey: "calibration.method"
                property string configProp: "currentIndex"
                function decode(value) { return ["auto", "monitor", "reciprocity"].indexOf(value) }
                function encode(value) { return ["auto", "monitor", "reciprocity"][value] }
                Component.onCompleted: if (!backend.duplex) settings.register(this)
                onActivated: settings.onControlChanged(this)
            }
            Label { text: "Frequency (MHz)" }
            Common.NumberButton {
                objectName: "frequencyInput"
                Layout.fillWidth: true
                enabled: !backend.busy
                title: "Frequency"
                unit: "MHz"
                minimum: 1
                maximum: 10000
                decimals: 3
                property string configKey: "transmitter.frequency_hz"
                property string configProp: "value"
                function decode(hertz) { return hertz / 1e6 }
                function encode(megahertz) { return Math.round(megahertz * 1e6) }
                Component.onCompleted: settings.register(this)
                onEdited: settings.onControlChanged(this)
            }
            Label { text: "TX amplitude" }
            Common.GainSlider {
                objectName: "amplitudeInput"
                Layout.fillWidth: true
                enabled: !backend.busy
                title: "TX amplitude"
                from: 0.01
                to: 1
                stepSize: 0.01
                valueText: value.toFixed(2)
                valueWidthSample: "0.00"
                property string configKey: "transmitter.amplitude"
                property string configProp: "value"
                Component.onCompleted: settings.register(this)
                onEdited: settings.onControlChanged(this)
            }
            Label { visible: backend.pulse; text: "Azimuth" }
            ComboBox {
                objectName: "sweepSelector"
                visible: backend.pulse
                Layout.fillWidth: true
                enabled: !backend.busy
                model: ["Fixed at 0°", "Sweep in 5° steps", "Sweep in 10° steps", "Sweep in 20° steps"]
                property string configKey: "scan.step"
                property string configProp: "currentIndex"
                function decode(v) { return [0, 5, 10, 20].indexOf(v) }
                function encode(i) { return [0, 5, 10, 20][i] }
                Component.onCompleted: if (backend.pulse) settings.register(this)
                onActivated: settings.onControlChanged(this)
            }
            Label { visible: backend.sweepStep > 0; text: "Scan sector" }
            ComboBox {
                objectName: "sectorSelector"
                visible: backend.sweepStep > 0
                Layout.fillWidth: true
                enabled: !backend.busy
                model: ["−20° to +20°", "−40° to +40°", "−60° to +60°"]
                property string configKey: "scan.limit"
                property string configProp: "currentIndex"
                function decode(v) { return v / 20 - 1 }
                function encode(i) { return (i + 1) * 20 }
                Component.onCompleted: if (backend.pulse) settings.register(this)
                onActivated: settings.onControlChanged(this)
            }
            Label { visible: backend.sweepStep > 0; text: "Windows per angle" }
            Common.GainSlider {
                id: sweepWindows
                objectName: "sweepTimeInput"
                visible: backend.sweepStep > 0
                Layout.fillWidth: true
                enabled: !backend.busy
                title: "Integration windows per angle"
                from: 8
                to: Math.round(4 / backend.windowSeconds)
                stepSize: 1
                valueWidthSample: "698"
                function decode(seconds) { return Math.round(seconds / backend.windowSeconds) }
                function encode(count) { return Math.min(4, Math.round(count) * backend.windowSeconds) }
                property string configKey: "scan.integration_time"
                property string configProp: "value"
                Component.onCompleted: if (backend.pulse) settings.register(this)
                onEdited: settings.onControlChanged(this)
            }
            Label {
                visible: backend.sweepStep > 0
                Layout.columnSpan: 2
                text: Math.round(sweepWindows.value * backend.windowSeconds * 1000) + " ms integration · " + (2 * backend.sweepLimit / Math.max(1, backend.sweepStep) + 1) + " angles" + (backend.duplex ? " + steering time" : " in " + backend.sweepSeconds.toFixed(2) + " s")
            }
            Label { visible: !backend.sweepStep; text: "Integration time (s)" }
            Common.GainSlider {
                objectName: "integration_timeInput"
                visible: !backend.sweepStep
                Layout.fillWidth: true
                enabled: !backend.busy
                title: "Integration time"
                unit: "s"
                from: 0.1
                to: backend.pulse ? 4 : 2
                stepSize: 0.05
                valueText: value.toFixed(2) + " s"
                valueWidthSample: "0.00 s"
                property string configKey: "processing.integration_time"
                property string configProp: "value"
                Component.onCompleted: settings.register(this)
                onEdited: settings.onControlChanged(this)
            }
            Label { visible: !backend.duplex; text: "Automatic RX gain" }
            Switch {
                id: automaticGain
                visible: !backend.duplex
                objectName: "automatic_gainSwitch"
                Layout.alignment: Qt.AlignLeft
                enabled: !backend.busy
                Accessible.name: "Automatic RX gain"
                property string configKey: "receiver.gain_mode"
                property string configProp: "checked"
                function decode(mode) { return mode === "auto" }
                function encode(automatic) { return automatic ? "auto" : "manual" }
                Component.onCompleted: if (!backend.duplex) settings.register(this)
                onToggled: settings.onControlChanged(this)
            }
            Label { text: "RX gain" }
            Common.GainSlider {
                objectName: "rx_gainInput"
                Layout.fillWidth: true
                enabled: !backend.busy && (backend.duplex || !automaticGain.checked)
                title: "RX gain"
                from: 0
                to: 76
                stepSize: 1
                property string configKey: "receiver.rx_gain"
                property string configProp: "value"
                Component.onCompleted: settings.register(this)
                onEdited: settings.onControlChanged(this)
            }
            Label { visible: backend.pulse; text: "TX gain A" }
            Common.GainSlider {
                objectName: "tx_gain_aInput"
                Layout.fillWidth: true
                visible: backend.pulse
                enabled: !backend.busy
                title: "TX gain A"
                from: 0
                to: 7
                stepSize: 1
                property string configKey: "transmitter.gain_a"
                property string configProp: "value"
                Component.onCompleted: if (backend.pulse) settings.register(this)
                onEdited: settings.onControlChanged(this)
            }
            Label { visible: backend.pulse; text: "TX gain B" }
            Common.GainSlider {
                objectName: "tx_gain_bInput"
                Layout.fillWidth: true
                visible: backend.pulse
                enabled: !backend.busy
                title: "TX gain B"
                from: 0
                to: 7
                stepSize: 1
                property string configKey: "transmitter.gain_b"
                property string configProp: "value"
                Component.onCompleted: if (backend.pulse) settings.register(this)
                onEdited: settings.onControlChanged(this)
            }
            Label { visible: backend.pulse && !backend.duplex; text: "TX pulse (RX samples)" }
            Common.GainSlider {
                objectName: "pulseSamplesInput"
                Layout.fillWidth: true
                visible: backend.pulse && !backend.duplex
                enabled: !backend.busy
                title: "TX pulse length in RX samples"
                from: 1
                to: 64
                toolTipText: "Longer pulses reveal weaker echoes but increase the blind range. Very short pulses can spread beyond the selected chirp bandwidth."
                stepSize: 1
                property string configKey: "transmitter.pulse_samples"
                property string configProp: "value"
                Component.onCompleted: if (backend.pulse && !backend.duplex) settings.register(this)
                onEdited: settings.onControlChanged(this)
            }
            Label { visible: backend.pulse && !backend.duplex; text: "Pulse period" }
            ComboBox {
                objectName: "pulsePeriodInput"
                Layout.fillWidth: true
                visible: backend.pulse && !backend.duplex
                enabled: !backend.busy
                model: ["256 RX samples", "512 RX samples", "1024 RX samples"]
                property string configKey: "transmitter.pulse_period_chunks"
                property string configProp: "currentIndex"
                function decode(value) { return [1, 2, 4].indexOf(value) }
                function encode(value) { return [1, 2, 4][value] }
                Component.onCompleted: if (backend.pulse && !backend.duplex) settings.register(this)
                onActivated: settings.onControlChanged(this)
            }
            Label { visible: backend.pulse; text: "Short windows" }
            Switch {
                objectName: "short_windowsSwitch"
                visible: backend.pulse
                enabled: !backend.busy
                Accessible.name: "Short windows for fast targets"
                ToolTip.visible: hovered
                ToolTip.text: backend.duplex ? "Use batches of eight 3.072 ms windows for faster targets." : "Follow velocities up to ±19 m/s at the default frequency. Turn off for slow targets."
                property string configKey: "processing.short_windows"
                property string configProp: "checked"
                Component.onCompleted: if (backend.pulse) settings.register(this)
                onToggled: settings.onControlChanged(this)
            }
            Label { visible: backend.pulse && !backend.duplex; text: "TX RF blanking" }
            Switch {
                objectName: "tx_blankingSwitch"
                visible: backend.pulse && !backend.duplex
                enabled: !backend.busy
                Accessible.name: "TX RF blanking"
                property string configKey: "transmitter.blanking"
                property string configProp: "checked"
                Component.onCompleted: if (backend.pulse && !backend.duplex) settings.register(this)
                onToggled: settings.onControlChanged(this)
            }
            Label { visible: backend.pulse && !backend.duplex; text: "RX RF blanking" }
            Switch {
                objectName: "rx_blankingSwitch"
                visible: backend.pulse && !backend.duplex
                enabled: !backend.busy
                Accessible.name: "RX RF blanking"
                property string configKey: "receiver.blanking"
                property string configProp: "checked"
                Component.onCompleted: if (backend.pulse && !backend.duplex) settings.register(this)
                onToggled: settings.onControlChanged(this)
            }
            Label { visible: backend.pulse; text: "Discard RX samples" }
            Common.GainSlider {
                objectName: "blank_samplesInput"
                Layout.fillWidth: true
                visible: backend.pulse
                enabled: !backend.busy
                title: "Discard RX samples"
                from: -1
                valueText: value < 0 ? "Auto" : Math.round(value).toString()
                valueWidthSample: "Auto"
                toolTipText: backend.duplex ? "Auto discards the first 56 samples to suppress switching and leakage." : "Auto skips the pulse, receiver recovery and any switching before the next pulse. A manual count skips only the start of the capture."
                to: 231
                stepSize: 1
                property string configKey: "receiver.blank_samples"
                property string configProp: "value"
                function decode(count) { return count ?? -1 }
                function encode(count) { return count < 0 ? null : count }
                Component.onCompleted: if (backend.pulse) settings.register(this)
                onEdited: settings.onControlChanged(this)
            }
            Label { visible: !backend.duplex; text: "RX sample rate" }
            ComboBox {
                visible: !backend.duplex
                objectName: "sampleRateSelector"
                Layout.fillWidth: true
                model: backend.sampleRates
                enabled: !backend.busy
                property string configKey: "receiver.sample_rate_hz"
                property string configProp: "currentIndex"
                function decode(value) { return backend.sampleRateValues.indexOf(value) }
                function encode(value) { return backend.sampleRateValues[value] }
                Component.onCompleted: if (!backend.duplex) settings.register(this)
                onActivated: settings.onControlChanged(this)
            }
            Label { visible: backend.pulse && !backend.duplex; text: "RX analog filter" }
            ComboBox {
                objectName: "rxBandwidthInput"
                Layout.fillWidth: true
                visible: backend.pulse && !backend.duplex
                enabled: !backend.busy
                model: ["Auto", "Wide open", "13 MHz", "20 MHz", "30 MHz", "40 MHz"]
                property string configKey: "receiver.bandwidth_hz"
                property string configProp: "currentIndex"
                readonly property var widths: [null, 0, 13e6, 20e6, 30e6, 40e6]
                function decode(value) { return widths.indexOf(value) }
                function encode(value) { return widths[value] }
                Component.onCompleted: if (backend.pulse && !backend.duplex) settings.register(this)
                onActivated: settings.onControlChanged(this)
            }
            Label { visible: !backend.duplex; text: "TX antenna feed" }
            ComboBox {
                visible: !backend.duplex
                objectName: "txFeedSelector"
                Layout.fillWidth: true
                model: ["Left", "Right"]
                enabled: !backend.busy
                property string configKey: "transmitter.feed"
                property string configProp: "currentIndex"
                function decode(value) { return ["antenna_l", "antenna_r"].indexOf(value) }
                function encode(value) { return ["antenna_l", "antenna_r"][value] }
                Component.onCompleted: if (!backend.duplex) settings.register(this)
                onActivated: settings.onControlChanged(this)
            }
            Label { text: backend.duplex ? "Antenna feed" : "RX antenna feed" }
            ComboBox {
                objectName: "rxFeedSelector"
                Layout.fillWidth: true
                model: ["Left", "Right"]
                enabled: !backend.busy
                property string configKey: "receiver.feed"
                property string configProp: "currentIndex"
                function decode(value) { return ["antenna_l", "antenna_r"].indexOf(value) }
                function encode(value) { return ["antenna_l", "antenna_r"][value] }
                Component.onCompleted: settings.register(this)
                onActivated: settings.onControlChanged(this)
            }
            Button {
                objectName: "calibrateButton"
                Layout.columnSpan: 2
                Layout.fillWidth: true
                text: "Calibrate RX + TX"
                enabled: !backend.busy
                onClicked: backend.command("calibrate", 0)
            }
        }
    }
    appDrawerComponent: Component {
        Common.AppDrawer {
            id: displayDrawer
            implicitHeight: window.height - headerHeight - window.footer.height
            title: "Radar display"
            contentLayout.width: Math.max(0, displayDrawer.width - 40)
            Label {
                visible: backend.pulse
                text: "Zero-Doppler filter"
            }
            Switch {
                checked: window.suppressStationary
                objectName: "zeroDopplerFilter"
                visible: backend.pulse
                Layout.alignment: Qt.AlignLeft
                Accessible.name: "Zero-Doppler filter"
                onToggled: window.suppressStationary = checked
            }
            Label {
                visible: backend.pulse
                enabled: window.suppressStationary
                text: "Hide below"
                Layout.preferredWidth: 105
                Layout.maximumWidth: 105
                wrapMode: Text.WordWrap
            }
            Common.NumberButton {
                objectName: "minimumVelocityInput"
                visible: backend.pulse
                Layout.fillWidth: true
                enabled: window.suppressStationary
                title: "Hide movement below"
                unit: "m/s"
                minimum: 0
                maximum: 5
                decimals: 2
                value: window.minimumVelocity
                assignOnEdit: false
                onEdited: number => window.minimumVelocity = number
            }
            Label {
                text: "Max range (m)"
                Layout.preferredWidth: 105
                Layout.maximumWidth: 105
                wrapMode: Text.WordWrap
            }
            Common.NumberButton {
                objectName: "rangeMaximumInput"
                Layout.fillWidth: true
                enabled: !backend.busy
                title: "Maximum range"
                unit: "m"
                minimum: 0
                maximum: 100000
                decimals: 1
                property string configKey: "processing.range_maximum"
                property string configProp: "value"
                function decode(metres) { return metres ?? 0 }
                function encode(metres) { return metres > 0 ? metres : null }
                Component.onCompleted: settings.register(this)
                onEdited: settings.onControlChanged(this)
            }
            Label {
                Layout.columnSpan: 2
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                text: backend.duplex ? "Approximate distances. Check the range offset against a known target." : backend.pulse ? "Showing " + backend.blindRange.toFixed(1) + " to " + backend.rangeMaximum.toFixed(1) + " m."
                    : "0 = automatic. Showing 0–" + backend.rangeMaximum.toFixed(1)
                    + " m. Limited to the unambiguous range ("
                    + backend.unambiguousRange.toFixed(1) + " m)."
                font.pixelSize: 12
            }

            Label {
                Layout.preferredWidth: 105
                Layout.maximumWidth: 105
                text: "Color scale"
            }
            ComboBox {
                objectName: "colorScale"
                Layout.fillWidth: true
                model: ["dB", "Linear power"]
                currentIndex: window.linearScale ? 1 : 0
                onActivated: window.linearScale = currentIndex === 1
            }
            Label {
                Layout.preferredWidth: 105
                Layout.maximumWidth: 105
                text: "Color limits"
            }
            RowLayout {
                Layout.fillWidth: true
                Label { text: window.floorDb.toFixed(0) }
                RangeSlider {
                    id: colorLimits
                    objectName: "colorLimits"
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    Accessible.name: "Color limits (dB above noise)"
                    from: 0; to: 70; stepSize: 1
                    first.value: window.floorDb
                    second.value: window.ceilingDb
                    first.onMoved: {
                        first.value = Math.min(first.value, second.value - 1)
                        window.floorDb = first.value
                    }
                    second.onMoved: {
                        second.value = Math.max(second.value, first.value + 1)
                        window.ceilingDb = second.value
                    }
                }
                Label { text: window.ceilingDb.toFixed(0) }
            }
            Label {
                Layout.columnSpan: 2
                text: "Color limits are in dB above noise."
                opacity: 0.7
            }
            Label {
                Layout.preferredWidth: 105
                Layout.maximumWidth: 105
                text: "Auto-adjust"
            }
            Switch {
                objectName: "automaticMaximum"
                Layout.alignment: Qt.AlignLeft
                Accessible.name: "Auto-adjust upper limit"
                checked: window.automaticMaximum
                onToggled: window.automaticMaximum = checked
            }
            Label {
                Layout.columnSpan: 2
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                text: "Raise the upper color limit for stronger returns."
                opacity: 0.7
            }
            Label {
                Layout.preferredWidth: 105
                Layout.maximumWidth: 105
                text: "Velocity view"
            }
            ComboBox {
                Layout.fillWidth: true
                model: ["±2 m/s", "Full range"]
                currentIndex: window.fullVelocityRange ? 1 : 0
                onActivated: window.fullVelocityRange = currentIndex === 1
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
                  : backend.pulse ? backend.pulseDescription + " · Blind range: " + backend.blindRange.toFixed(1) + " m · " + (!window.suppressStationary ? "Stationary echoes included" : window.minimumVelocity > 0 ? "Echoes above " + Number(window.minimumVelocity.toFixed(2)) + " m/s only" : "Moving echoes only")
                                : "Move toward or away from the array. Stationary returns are suppressed."
            color: "#bac6cc"
        }
    }
}
