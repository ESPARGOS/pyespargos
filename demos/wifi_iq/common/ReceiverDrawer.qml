import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts
import "../../common" as Common

Drawer {
    id: drawer
    property int headerHeight: 0
    readonly property int rfSwitchMode: feed.value
    // The pool's feed names, indexed by the values of the RF input buttons.
    readonly property var feeds: ["isolated", "reference", "antenna_r", "antenna_l", "random"]
    implicitHeight: parent ? parent.height - headerHeight : 0
    implicitWidth: 400
    y: headerHeight
    edge: Qt.LeftEdge
    modal: false
    Material.theme: Material.Dark
    Material.primary: "#227b3d"
    Material.accent: Material.primary
    Material.roundedScale: Material.notRounded
    background: Rectangle { color: "#222a2f" }

    component Section: Label {
        Layout.columnSpan: 2
        color: "#9fb3c8"
    }

    component FieldLabel: Label {
        color: "#ffffff"
        horizontalAlignment: Text.AlignRight
        Layout.alignment: Qt.AlignRight
        Layout.fillWidth: true
    }

    function readSettings() {
        const cfg = wifiIQControls.settings
        if (cfg.channel === undefined) return
        channel.currentIndex = cfg.channel - 1
        secondary.currentIndex = secondary.values.indexOf(cfg.secondary_channel ?? 0)
        gainMode.currentIndex = gainMode.modes.indexOf(cfg.gain_mode)
        if (!gain.pressed && typeof cfg.rx_gain === "number") gain.value = cfg.rx_gain
        feed.value = feeds.indexOf(cfg.feed)
        shared.checked = cfg.boot_sync
        triggers.mask = cfg.boot_trigger_mask ?? 255
        if (typeof cfg.max_pps === "number") rate.value = cfg.max_pps
        const bonded = !!cfg.secondary_channel
        const minimum = bonded ? (cfg.boot_sync ? 4096 : 3072) : 1024
        const words = Math.min(4096, Math.max(cfg.ofdm_words, cfg.dsss_words, minimum))
        capture.model = [...new Set([1024, 1536, 2048, 3072, 4096, words])].filter(n => n >= minimum).sort((a,b) => a-b)
        capture.currentIndex = capture.model.indexOf(words)
        filter.currentIndex = cfg.filter_bw_mhz === 255 ? 1 : cfg.filter_bw_mhz > 0 ? 2 : 0
        if (!bandwidth.pressed) bandwidth.value = filter.currentIndex === 2 ? cfg.filter_bw_mhz : 20
    }
    Common.ConfigManager {
        id: trainingConfig
        endpoint: csiconfig
        Component.onCompleted: fetchAndApply()
    }
    Component.onCompleted: readSettings()
    Connections {
        target: wifiIQControls
        function onSettingsChanged() { drawer.readSettings() }
    }

    ScrollView {
        id: scroll
        anchors.fill: parent
        anchors.leftMargin: 20
        anchors.rightMargin: 20
        contentWidth: availableWidth
        clip: true
        GridLayout {
            width: scroll.availableWidth
            columns: 2
            columnSpacing: 16
            rowSpacing: 10
            enabled: !backend.initializing
            Label { Layout.columnSpan: 2; text: "Receiver Settings"; font.pixelSize: 18; topPadding: 20; color: "#ffffff" }
            Section { text: "Channel" }
            FieldLabel { text: "Channel" }
            Common.WiFiChannelSelector {
                id: channel
                channelCount: 14
                onActivated: secondary.tune(currentIndex + 1, secondary.values[secondary.currentIndex])
            }
            FieldLabel { text: "Secondary" }
            ComboBox {
                id: secondary
                Layout.fillWidth: true
                model: ["None (20 MHz)", "Above (+20 MHz)", "Below (−20 MHz)"]
                readonly property var values: [0, 1, -1]
                function allowed(primary, side) {
                    const other = primary + 4 * side
                    return !side || (primary <= 13 && other >= 1 && other <= 13)
                }
                function tune(primary, side) {
                    if (!allowed(primary, side)) side = 0
                    const rate = side ? 40 : 20
                    const patch = {channel: primary, secondary_channel: side}
                    if (rate !== capture.rate) {
                        const words = side ? 4096 : Math.ceil(capture.currentValue / 16) * 8
                        patch.ofdm_words = patch.dsss_words = words
                    }
                    wifiIQControls.apply(patch)
                }
                delegate: ItemDelegate {
                    required property int index
                    required property string modelData
                    text: modelData
                    width: secondary.width
                    enabled: secondary.allowed(channel.currentIndex + 1, secondary.values[index])
                }
                onActivated: tune(channel.currentIndex + 1, values[currentIndex])
            }
            Section { text: "Calibration" }
            Common.CalibrationButton {
                enabled: !wifiIQControls.busy
                needCalibration: !wifiIQControls.calibrated
                onClicked: wifiIQControls.calibrate()
            }
            Label {
                Layout.columnSpan: 2
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                text: wifiIQControls.status
                visible: !wifiIQControls.busy && text.length > 0 && text !== "Calibrated" && text !== "Configured"
            }
            Section { text: "Signal Path / Format" }
            FieldLabel { text: "Spatial stream" }
            ComboBox {
                property string configKey: "space_time_stream"
                property string configProp: "currentIndex"
                property var encode: index => index === 0 ? "auto" : index - 1
                property var decode: stream => stream === "auto" ? 0 : stream + 1
                model: ["Auto", "Common preamble", ...Array.from({length: 8}, (_, i) => "Stream " + (i + 1))]
                Component.onCompleted: trainingConfig.register(this)
                onActivated: trainingConfig.onControlChanged(this)
            }
            FieldLabel { text: "RF input" }
            Common.RFSwitchControl { id: feed; modes: [0, 2, 3, 4, 1]; onActivated: wifiIQControls.apply({feed: drawer.feeds[value]}) }
            FieldLabel { text: "Analog RX filter" }
            ComboBox { id: filter; onActivated: wifiIQControls.apply({filter_bw_mhz: [0, 255, bandwidth.value][currentIndex]}); model: ["Native", "Open", "Manual"]; enabled: wifiIQControls.settings.filter_bw_mhz !== undefined }
            FieldLabel { text: "Bandwidth" }
            Common.GainSlider {
                id: bandwidth
                onEdited: wifiIQControls.apply({filter_bw_mhz: value})
                Layout.fillWidth: true
                enabled: filter.currentIndex === 2
                from: 13; to: 40; valueText: Math.round(value) + " MHz"
            }
            Section { text: "Gain" }
            FieldLabel { text: "Gain mode" }
            ComboBox {
                id: gainMode
                readonly property var modes: ["auto", "manual"]
                model: ["Automatic", "Manual"]
                displayText: currentIndex >= 0 ? currentText : wifiIQControls.settings.gain_mode === "expert" ? "Expert" : "Per sensor"
                onActivated: wifiIQControls.apply({gain_mode: modes[currentIndex]})
            }
            FieldLabel { text: "RX Gain" }
            Common.GainSlider {
                id: gain
                enabled: gainMode.currentIndex === 1
                valueText: !pressed && Array.isArray(wifiIQControls.settings.rx_gain) ? "Per sensor" : Math.round(value).toString()
                onValueChanged: if (pressed && !gainUpdate.running) gainUpdate.start()
                onEdited: { gainUpdate.stop(); wifiIQControls.apply({rx_gain: value}) }
                Timer { id: gainUpdate; interval: 100; onTriggered: wifiIQControls.apply({rx_gain: gain.value}) }
            }
            Section { text: "Packet capture" }
            FieldLabel { text: "Shared trigger" }
            Switch { id: shared; onToggled: wifiIQControls.apply({boot_sync: checked}) }
            FieldLabel { text: "Trigger sensors" }
            GridLayout {
                id: triggers
                property int mask: 255
                columns: 4
                columnSpacing: 0
                rowSpacing: 0
                enabled: shared.checked && wifiIQControls.settings.boot_trigger_mask !== undefined
                Repeater {
                    model: 8
                    CheckBox {
                        required property int index
                        text: index.toString()
                        checked: Boolean(triggers.mask & (1 << index))
                        enabled: triggers.mask !== (1 << index)
                        onToggled: { triggers.mask ^= 1 << index; wifiIQControls.apply({boot_trigger_mask: triggers.mask}) }
                    }
                }
            }
            FieldLabel { text: "Capture window" }
            ComboBox {
                id: capture
                enabled: count > 1
                readonly property int rate: wifiIQControls.settings.secondary_channel ? 40 : 20
                onActivated: wifiIQControls.apply({ofdm_words: currentValue, dsss_words: currentValue})
                displayText: currentValue === undefined ? "" : currentValue / capture.rate + " µs"
                delegate: ItemDelegate { required property int modelData; text: modelData / capture.rate + " µs"; width: capture.width }
            }
            FieldLabel { text: "Rate / sensor" }
            SpinBox { id: rate; onValueModified: wifiIQControls.apply({max_pps: value}); from: 1; to: 500; editable: true; Accessible.name: "Packets per second per sensor" }
            Section { text: "Channel estimation" }
            FieldLabel { text: "Waveform fields" }
            ComboBox {
                id: estimator
                readonly property var modes: ["training", "headers", "payload"]
                model: ["Training only", "Training + header", "Training + header + payload"]
                currentIndex: modes.indexOf(wifiIQControls.estimator)
                onActivated: wifiIQControls.setEstimator(modes[currentIndex])
            }
            Section { text: "Source MAC filter (host)"; visible: backend.hasBacklog }
            FieldLabel { text: "Enable Filter"; visible: backend.hasBacklog }
            Switch {
                visible: backend.hasBacklog
                enabled: checked || mac.acceptableInput
                checked: wifiIQControls.macFilter !== ""
                onClicked: wifiIQControls.setMacFilter(checked ? mac.text : "")
            }
            FieldLabel { text: "MAC Address"; visible: backend.hasBacklog }
            TextField {
                id: mac
                visible: backend.hasBacklog
                implicitWidth: 180
                placeholderText: "00:11:22:33:44:55"
                validator: RegularExpressionValidator { regularExpression: /[0-9A-Fa-f]{12}|([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}/ }
                onEditingFinished: if (wifiIQControls.macFilter && acceptableInput) wifiIQControls.setMacFilter(text)
                Connections {
                    target: wifiIQControls
                    function onFilterChanged() {
                        if (wifiIQControls.macFilter) mac.text = wifiIQControls.macFilter
                    }
                }
            }
        }
    }
}
