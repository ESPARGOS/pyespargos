import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../../common" as Common
import "../common" as BLE
import "../../common/camera" as Camera

Common.ESPARGOSApplication {
    id: window
    title: "ESPARGOS BLE Camera"
    minimumWidth: 800
    minimumHeight: 500
    receiverDrawerComponent: Component { BLE.BLERxDrawer {} }

    appDrawerComponent: Component { Camera.CameraDrawer { objectName: "bleAppDrawer" } }

    Camera.CameraOverlay {
        anchors.fill: parent

        BLE.AdvertiserOverlay {
            advertiserModel: advertisers
            onSelectionRequested: (identity, selected) => advertisers.select(identity, selected)
        }

    }
}
