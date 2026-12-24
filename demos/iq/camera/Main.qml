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

    receiverDrawerComponent: Component { IQ.IQRxDrawer { controller: iqcontrol; referenceControls: false } }

    appDrawerComponent: Component {
        Camera.CameraDrawer {
            settings.known: ({"receiver.trigger.mode": backend.captureTriggerMode})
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
