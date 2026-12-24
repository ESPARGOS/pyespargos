import QtQuick
import "." as Common

// Panel for the settings of the receiver, which are applied to the array.
Common.AppDrawer {
	title: "Receiver Settings"
	edge: Qt.LeftEdge
	endpoint: receiverconfig
	sections: ["receiver"]
	settings.prefix: "receiver."
	// The inputs decide whether the demo can receive anything, so the window warns about some of them
	readonly property string feed: configManager.value("feed") ?? ""
}
