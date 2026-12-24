import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../../common" as Common

Common.ReceiverDrawer {
    objectName: "bleReceiverDrawer"
    // Each change takes a moment to reach the array
    settings.live: false

    Common.CalibrationButton {
        objectName: "bleCalibrate"
        text: bleController.calibrating ? "Calibrating…" : "Trigger Calibration"
        enabled: bleController.ready && !bleController.busy && bleController.calibrationSupported
        needCalibration: bleController.needsCalibration && bleController.calibrationSupported
        onClicked: bleController.calibrate()
    }
    Label {
        Layout.columnSpan: 2
        Layout.fillWidth: true
        text: bleController.status
        textFormat: Text.PlainText
        wrapMode: Text.WordWrap
        visible: text.length > 0
        color: "#b6c6cf"
    }
}
