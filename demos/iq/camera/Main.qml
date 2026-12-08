pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../../common" as Common
import "../common" as IQ
import "../../common/camera" as Camera

Common.ESPARGOSApplication {
    id: window
    title: "IQ Camera"
    visible: true
    minimumWidth: 800
    minimumHeight: 520

    receiverDrawerComponent: Component {
        IQ.IQRxDrawer {
            controller: iqcontrol
            allowStreaming: true
            allowSignal: !controller || controller.boardCount === 1
            thresholdControl: backend
            triggerDefaults: backend.triggerDefaults
            compact: true
        }
    }

    appDrawerComponent: Component {
        Common.AppDrawer {
            id: drawer
            readonly property bool accumulating: backend.captureTriggerMode === "accumulate" || backend.captureTriggerMode === "batched_accumulate"
            title: "IQ Camera"
            endpoint: appconfig
            implicitWidth: 400

            Label { text: "Beamforming"; color: "#9fb3c8"; Layout.columnSpan: 2 }
            Label { text: "Method"; color: "white"; Layout.preferredWidth: 120 }
            ComboBox {
                id: methodSelector
                Layout.fillWidth: true
                property string configKey: "beamformer.type"
                property string configProp: "currentValue"
                model: ["Bartlett", "MVDR", "MUSIC"].concat(rootMusicAvailable ? ["Root-MUSIC"] : [])
                Component.onCompleted: drawer.configManager.register(this)
                onActivated: drawer.configManager.onControlChanged(this)
            }

            Common.MultipathSettings { configManager: drawer.configManager; method: methodSelector.currentText }

            Label { text: "Limit band"; color: "white" }
            Switch {
                id: limitBand
                Accessible.name: "Limit beamforming to the selected frequency range"
                ToolTip.visible: hovered
                ToolTip.text: Accessible.name
                property string configKey: "beamformer.band_limit"
                property string configProp: "checked"
                Component.onCompleted: drawer.configManager.register(this)
                onToggled: drawer.configManager.onControlChanged(this)
            }
            Label { text: "Range [MHz]"; color: "white"; visible: limitBand.checked }
            RowLayout {
                visible: limitBand.checked
                Layout.fillWidth: true
                component FrequencyField: TextField {
                    required property string configKey
                    readonly property string configProp: "text"
                    function encode(v) { return Number(v) }
                    function decode(v) { return String(v) }
                    Layout.fillWidth: true
                    Layout.preferredWidth: 75
                    validator: DoubleValidator { bottom: 0; notation: DoubleValidator.StandardNotation; locale: "C" }
                    Component.onCompleted: drawer.configManager.register(this)
                    onEditingFinished: if (acceptableInput) drawer.configManager.onControlChanged(this)
                }
                FrequencyField { configKey: "beamformer.band_low_mhz"; Accessible.name: "Lower frequency in MHz" }
                Label { text: "to" }
                FrequencyField { configKey: "beamformer.band_high_mhz"; Accessible.name: "Upper frequency in MHz" }
            }
            Label {
                text: "Backlog"
                Layout.columnSpan: 2
                color: "#9fb3c8"
                visible: backend.captureTriggerMode === "interval" || backend.captureTriggerMode === "signal" || drawer.accumulating || backend.captureTriggerMode === "downsample"
            }
            component BacklogSlider: Camera.ValueSlider {
                required property string configKey
                readonly property string configProp: "value"
                Layout.fillWidth: true
                from: 1
                stepSize: 1
                Component.onCompleted: drawer.configManager.register(this)
                onEdited: drawer.configManager.onControlChanged(this)
            }
            Label { text: "Bursts"; color: "white"; visible: backend.captureTriggerMode === "interval" }
            BacklogSlider {
                visible: backend.captureTriggerMode === "interval"
                configKey: "beamformer.interval_bursts"
                to: 100
            }
            Label { text: "Triggers"; color: "white"; visible: backend.captureTriggerMode === "signal" }
            BacklogSlider {
                visible: backend.captureTriggerMode === "signal"
                configKey: "beamformer.signal_triggers"
                to: 16
            }

            Label { text: "Windows"; color: "white"; visible: drawer.accumulating }
            BacklogSlider {
                visible: drawer.accumulating
                configKey: "beamformer.accumulation_windows"
                to: 100
            }

            Label { text: "Frames"; color: "white"; visible: backend.captureTriggerMode === "downsample" }
            BacklogSlider {
                visible: backend.captureTriggerMode === "downsample"
                configKey: "beamformer.stream_frames"
                to: 512
                toolTipText: (value * 0.032).toFixed(2) + " s"
                valueWidthSample: "888"
            }

            Label { text: "Display"; color: "#9fb3c8"; Layout.columnSpan: 2 }
            Label { text: "Direction labels"; color: "white" }
            Switch {
                property string configKey: "visualization.markers"
                property string configProp: "checked"
                Component.onCompleted: drawer.configManager.register(this)
                onToggled: drawer.configManager.onControlChanged(this)
            }
            Label { text: "Waterfall"; color: "white" }
            Switch {
                property string configKey: "visualization.waterfall"
                property string configProp: "checked"
                Component.onCompleted: drawer.configManager.register(this)
                onToggled: drawer.configManager.onControlChanged(this)
            }

            Camera.CameraSettings { configManager: drawer.configManager }
        }
    }

    Camera.CameraOverlay {
        updateInterval: 25
        anchors.fill: parent
    }

    Label {
        anchors.top: parent.top
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.topMargin: 10
        visible: overlayModel.captureStatus !== "Calibrated"
        text: overlayModel.captureStatus
        color: "white"
        padding: 6
        background: Rectangle { color: "#d0101418"; radius: 4 }
    }

    IQ.IQWaterfall {
        visible: overlayModel.waterfallVisible
        timeDescription: overlayModel.waterfallTimeDescription
        model: overlayModel
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        anchors.margins: 14
        width: Math.min(500, parent.width * 0.42)
        height: Math.min(230, parent.height * 0.30)
    }
}
