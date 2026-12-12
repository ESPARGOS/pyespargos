import QtQuick
import "../common" as WiFi

WiFi.TDOAsWindow {
    receiverDrawerComponent: Component { WiFi.WiFiTransceiverDrawer {} }
}
