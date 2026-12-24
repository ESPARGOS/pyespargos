import QtQuick
import ".." as Common

// Settings of a demo that shows directions on a camera image.
Common.AppDrawer {
    settings.choices: ({
        "camera.device": WebCam.availableDevices.map(device => ({value: device, text: device.replace(/^.*?: /, "")})),
        "camera.format": WebCam.availableFormats.map(format => ({value: format, text: format.replace(/ @ ([0-9]+)\.[0-9]+ FPS /, " · $1 fps ")}))
    })
    settings.unavailable: overlayModel.polarizationAvailable ? ({}) : ({
        "display.polarization": "Needs measurements from both feeds of the antennas. Select the random polarization as RF input"
    })
}
