import QtQuick
import "../../common/camera" as Camera

Camera.CameraOverlay {
    updateInterval: overlayModel.polarizationVisible ? 33 : 50
    CSIReceiverOverlay { anchors.fill: parent }
}
