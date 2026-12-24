import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../../common" as Common

Common.ReceiverDrawer {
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
}
