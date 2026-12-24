import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts
import "../../common" as Common

/**
 * Receiver drawer for demos that record IQ samples: calibration, the receiver
 * settings and, if wanted, manual control of the reference signal.
 *
 *     receiverDrawerComponent: Component {
 *         IQ.IQRxDrawer { controller: iqcontrol }
 *     }
 */
Common.ReceiverDrawer {
	id: root

	// IQController backend (context property provided by the application)
	property var controller: null
	property bool referenceControls: true

	implicitWidth: 420
	// Each change takes a moment to reach the array
	settings.live: false
	settings.enabled: Boolean(controller) && !controller.referenceBusy

	onOpened: configManager.action("reload_config")

	Button {
		objectName: "syncCalibrationButton"
		Layout.columnSpan: 2
		Layout.fillWidth: true
		text: "Sync + Calibration"
		enabled: root.settings.enabled
		Material.background: !root.controller || root.controller.syncNeeded ? "#c53d3d" : "#227b3d"
		Material.foreground: "#ffffff"
		onClicked: root.controller.sync_async()
		ToolTip.visible: hovered
		ToolTip.text: "Synchronize and calibrate all sensors with broadband noise from the reference, then restore the receiver settings."
	}

	Label {
		Layout.columnSpan: 2
		Layout.fillWidth: true
		text: root.controller?.calibrationError ?? ""
		visible: text.length > 0 && !root.controller?.referenceBusy
		wrapMode: Text.Wrap
		color: "#ffb4ab"
	}

	footer: Loader {
		active: root.referenceControls
		visible: active
		Layout.fillWidth: true
		sourceComponent: Component { ReftxToneSettings { controller: root.controller } }
	}
}
