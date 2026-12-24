import QtQuick
import "../../wifi/common" as WiFi
import "../common" as WiFiIQ

WiFi.TDOAsWindow {
    receiverDrawerComponent: Component { WiFiIQ.ReceiverDrawer {} }
}
