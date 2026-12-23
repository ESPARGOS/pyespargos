import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts
import "../../common" as Common
import QtQuick.Dialogs
import ESPARGOS.Tx 1.0

GridLayout {
    id: root
    required property var controller
    property int beamIndex: 0
    readonly property var state: controller.state
    readonly property var beam: state.beams[beamIndex]
    readonly property bool chirp: beam.type === "lfm" || beam.type === "nlfm"
    onStateChanged: { if (beamIndex >= state.count) beamIndex = state.count-1 }
    columns: width < 720 ? 1 : 2
    columnSpacing: 24
    rowSpacing: 20
    Layout.minimumHeight: columns === 1 ? 900 : 560
    enabled: state.authorized && !state.exclusive && !state.closing
    TabBar {
        Layout.columnSpan: root.columns
        Layout.fillWidth: true
        currentIndex: root.beamIndex
        Repeater {
            model: root.state.count
            delegate: TabButton {
                required property int index
                text: "Beam " + (index+1)
                onClicked: root.beamIndex = index
            }
        }
    }
    ColumnLayout {
        Layout.leftMargin: 15
        Layout.rightMargin: root.columns === 1 ? 15 : 0
        Layout.bottomMargin: 15
        Layout.preferredWidth: root.columns === 1 ? -1 : 320
        Layout.maximumWidth: root.columns === 1 ? Infinity : 340
        Layout.fillWidth: true
        Layout.fillHeight: true
        Label { text: "Waveform"; font.pixelSize: 18; Layout.bottomMargin: 10 }
        Rectangle {
            Layout.fillWidth: true
            Layout.bottomMargin: 12
            Layout.preferredHeight: 220
            Layout.minimumHeight: 220
            Layout.maximumHeight: 220
            color: "#11191e"
            border.color: "#405159"
            radius: 4
            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 10
                RowLayout {
                    Label { text: "Waveform preview"; Layout.fillWidth: true }
                    Label { text: "I"; color: "#60c7ef" }
                    Label { text: "Q"; color: "#ffa760" }
                }
                IQTxPlot {
                    objectName: "txWaveformPreview"
                    controller: root.controller
                    beamIndex: root.beamIndex
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    ToolTip.visible: previewHover.hovered
                    ToolTip.text: "Scroll to zoom at the pointer. Drag to pan. Shift + scroll zooms amplitude. Double-click to reset."
                    HoverHandler { id: previewHover }
                }
            }
        }
        GridLayout {
            Layout.fillWidth: true
            columns: 2
            columnSpacing: 16
            rowSpacing: 8
            Label { text: "Type" }
            ComboBox {
                Layout.fillWidth: true
                textRole: "label"
                valueRole: "value"
                model: [
                    {label: "Complex tone (CW)", value: "cw"},
                    {label: "Two tones", value: "two-tone"},
                    {label: "Linear chirp (LFM)", value: "lfm"},
                    {label: "Nonlinear chirp (NLFM)", value: "nlfm"},
                    {label: "Random noise", value: "noise"},
                    {label: "QPSK", value: "qpsk"},
                    {label: "I/Q file", value: "file"}
                ]
                currentIndex: ["cw","two-tone","lfm","nlfm","noise","qpsk","file"].indexOf(root.beam.type)
                onActivated: root.controller.setBeam(root.beamIndex,"type",currentValue)
            }
            Label { text: "Peak amplitude" }
            RowLayout {
                Layout.fillWidth: true
                Slider {
                    id: txAmplitude
                    objectName: "txAmplitude"
                    Layout.fillWidth: true
                    from: 0
                    to: root.state.unlocked ? 1 : 0.4
                    stepSize: 0.001
                    value: root.beam.amplitude
                    onMoved: root.controller.setBeam(root.beamIndex,"amplitude",value)
                }
                Common.SliderReadout { slider: txAmplitude; title: "Amplitude"; text: root.beam.amplitude.toFixed(3); assign: false; onEdited: number => root.controller.setBeam(root.beamIndex, "amplitude", number) }
            }
            Label { text: "Offset (MHz)"; visible: root.beam.type === "cw" }
            IQTxNumber { Layout.fillWidth: true; visible: root.beam.type === "cw"; value: root.beam.offset_mhz; minimum: -40; maximum: 40; onEdited: number => root.controller.setBeam(root.beamIndex,"offset_mhz",number) }
            Label { text: "First offset (MHz)"; visible: root.beam.type === "two-tone" }
            IQTxNumber { Layout.fillWidth: true; visible: root.beam.type === "two-tone"; value: root.beam.first_mhz; minimum: -40; maximum: 40; onEdited: number => root.controller.setBeam(root.beamIndex,"first_mhz",number) }
            Label { text: "Second offset (MHz)"; visible: root.beam.type === "two-tone" }
            IQTxNumber { Layout.fillWidth: true; visible: root.beam.type === "two-tone"; value: root.beam.second_mhz; minimum: -40; maximum: 40; onEdited: number => root.controller.setBeam(root.beamIndex,"second_mhz",number) }
            Label { text: "Sweep (MHz)"; visible: root.chirp }
            RowLayout {
                visible: root.chirp
                IQTxNumber { Layout.preferredWidth: 80; value: root.beam.start_mhz; minimum: -40; maximum: 40; onEdited: number => root.controller.setBeam(root.beamIndex,"start_mhz",number) }
                Label { text: "to" }
                IQTxNumber { Layout.preferredWidth: 80; value: root.beam.stop_mhz; minimum: -40; maximum: 40; onEdited: number => root.controller.setBeam(root.beamIndex,"stop_mhz",number) }
            }
            Label { text: "Duration (µs)"; visible: root.chirp }
            IQTxNumber { Layout.fillWidth: true; visible: root.chirp; value: root.beam.duration_us; minimum: 0.0125; maximum: 102.4; decimals: 4; onEdited: number => root.controller.setBeam(root.beamIndex,"duration_us",number) }
            Label { text: "Delay (µs)"; visible: root.chirp }
            IQTxNumber { Layout.fillWidth: true; visible: root.chirp; value: root.beam.delay_us; minimum: 0; maximum: 102.4; decimals: 4; onEdited: number => root.controller.setBeam(root.beamIndex,"delay_us",number) }
            Button { text: "Upload I/Q file"; visible: root.beam.type === "file"; Layout.columnSpan: 2; onClicked: fileDialog.open() }
            Label { text: root.beam.file.split('/').pop() || "Choose a file"; visible: root.beam.type === "file"; Layout.columnSpan: 2; elide: Text.ElideMiddle; Layout.maximumWidth: 330 }
        }
        Item { Layout.fillHeight: true }
    }
    ColumnLayout {
        Layout.leftMargin: root.columns === 1 ? 15 : 0
        Layout.rightMargin: 15
        Layout.bottomMargin: 15
        Layout.fillWidth: true
        Layout.fillHeight: true
        Layout.minimumHeight: 360
        Label { text: "Steering"; font.pixelSize: 18; Layout.bottomMargin: 10 }
        IQTxBeamspace {
            controller: root.controller
            beamIndex: root.beamIndex
            onBeamSelected: index => root.beamIndex = index
            Layout.fillWidth: true
            Layout.fillHeight: true
        }
        GridLayout {
            Layout.fillWidth: true
            Layout.topMargin: 8
            columns: 2
            columnSpacing: 16
            rowSpacing: 8
            Label { text: "Beamformer" }
            ComboBox {
                objectName: "txBeamformer"
                Layout.fillWidth: true
                textRole: "label"
                valueRole: "value"
                model: [
                    {label: "Bartlett (conventional)", value: "bartlett"},
                    {label: "MVDR (null steering)", value: "mvdr"}
                ]
                currentIndex: ["bartlett","mvdr"].indexOf(root.beam.beamformer)
                onActivated: root.controller.setBeam(root.beamIndex,"beamformer",currentValue)
            }
            Label { text: "Taper"; visible: root.beam.beamformer === "bartlett" }
            ComboBox {
                objectName: "txTaper"
                visible: root.beam.beamformer === "bartlett"
                Layout.fillWidth: true
                textRole: "label"
                valueRole: "value"
                model: [
                    {label: "None", value: "none"},
                    {label: "Chebyshev", value: "chebyshev"},
                    {label: "Hamming", value: "hamming"}
                ]
                currentIndex: ["none","chebyshev","hamming"].indexOf(root.beam.taper)
                onActivated: root.controller.setBeam(root.beamIndex,"taper",currentValue)
            }
            Label { text: "Sidelobe level (dB)"; visible: root.beam.beamformer === "bartlett" && root.beam.taper === "chebyshev" }
            IQTxNumber { Layout.fillWidth: true; visible: root.beam.beamformer === "bartlett" && root.beam.taper === "chebyshev"; value: root.beam.sidelobe_db; minimum: 10; maximum: 60; decimals: 0; onEdited: number => root.controller.setBeam(root.beamIndex,"sidelobe_db",number) }
            Label { text: "Focus on a point" }
            RowLayout {
                Layout.fillWidth: true
                Switch {
                    objectName: "txFocus"
                    checked: root.beam.focus
                    onToggled: root.controller.setBeam(root.beamIndex,"focus",checked)
                    ToolTip.visible: hovered
                    ToolTip.text: "Focus the beam at a distance in front of the array, for receivers close to it. Off: the receiver is far away."
                }
                Label { text: "Distance (m)"; visible: root.beam.focus }
                IQTxNumber { Layout.fillWidth: true; visible: root.beam.focus; value: root.beam.distance_m; minimum: 0.05; maximum: 100; decimals: 2; onEdited: number => root.controller.setBeam(root.beamIndex,"distance_m",number) }
            }
            Label { text: "Null the other beams"; visible: root.beam.beamformer === "mvdr" }
            Switch {
                objectName: "txNullOthers"
                visible: root.beam.beamformer === "mvdr"
                checked: root.beam.null_others
                onToggled: root.controller.setBeam(root.beamIndex,"null_others",checked)
                ToolTip.visible: hovered
                ToolTip.text: "Suppress this beam in the directions of the other beams. With one beam, MVDR equals Bartlett."
            }
        }
    }
    FileDialog { id: fileDialog; title: "Complex I/Q samples"; nameFilters: ["I/Q samples (*.npy *.csv *.txt)"]; onAccepted: root.controller.setBeam(root.beamIndex,"file",selectedFile.toString()) }
}
