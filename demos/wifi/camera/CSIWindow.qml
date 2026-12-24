import "../common" as WiFi
import "."

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Controls.Material
import "../../common" as Common
import "../../common/camera" as Camera

Common.ESPARGOSApplication {
	id: window
	visible: true
	minimumWidth: 800
	minimumHeight: 500

	color: "#333333"
	

	appDrawerComponent: Component { Camera.CameraDrawer {} }

	CameraOverlay {
		anchors.fill: parent
	}
}
