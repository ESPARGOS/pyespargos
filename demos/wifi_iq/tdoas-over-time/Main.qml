import QtQuick
import "../../wifi/common" as WiFi
import "../common" as WiFiIQ

WiFi.TDOAsWindow {
    selectablePreamble: false
    receiverDrawerComponent: Component { WiFiIQ.ReceiverDrawer {} }
}
