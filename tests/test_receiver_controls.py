"""Shared QML receiver controls preserve firmware values across button order."""

import os
from pathlib import Path
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PyQt6 import QtCore, QtQml, QtQuick, QtWidgets
except ImportError:
    QtWidgets = None


@unittest.skipIf(QtWidgets is None, "Install the optional PyQt6 demo dependencies")
class ReceiverControls(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def test_ble_drawer_shows_and_changes_the_receiver_settings(self):
        from unittest.mock import Mock
        from demo_settings import config_manager, setting_row
        from demos.ble.common.application import ESPARGOSBluetoothApplication
        from demos.common.config_manager import ConfigManager
        from demos.common.settings import Schema

        class Backend(QtCore.QObject):
            settingGroups = QtCore.pyqtProperty("QVariantList", constant=True, fget=lambda self: Schema.of(ESPARGOSBluetoothApplication).describe(running=True))
            kioskMode = QtCore.pyqtProperty(bool, constant=True, fget=lambda self: False)

        class Controller(QtCore.QObject):
            calibrated = Mock()
            calibrating = busy = QtCore.pyqtProperty(bool, constant=True, fget=lambda self: False)
            ready = needsCalibration = calibrationSupported = QtCore.pyqtProperty(bool, constant=True, fget=lambda self: True)
            status = QtCore.pyqtProperty(str, constant=True, fget=lambda self: "Receiving")

            @QtCore.pyqtSlot()
            def calibrate(self):
                self.calibrated()

        engine = QtQml.QQmlApplicationEngine()
        config = ConfigManager(config_manager(ESPARGOSBluetoothApplication).get("receiver"))
        backend, controller = Backend(), Controller()
        for name, value in dict(backend=backend, bleController=controller, receiverconfig=config, appconfig=config).items():
            engine.rootContext().setContextProperty(name, value)
        common = (Path(__file__).resolve().parents[1] / "demos/ble/common").as_uri()
        engine.loadData(f'import QtQuick.Controls\nimport "{common}" as BLE\nApplicationWindow {{ BLE.BLERxDrawer {{}} }}'.encode())
        (root,) = engine.rootObjects()
        config.set(dict(channel=38, rx_gain=55, feed="random", phy="LE2M", gain_mode="manual", decimation=2))
        for _ in range(5):
            self.app.processEvents()
        self.assertEqual(setting_row(root, "receiver.feed").property("value"), "random")
        self.assertEqual(setting_row(root, "receiver.rx_gain").property("value"), 55)
        self.assertEqual(config.chosen, set())
        edits = []
        config.updateAppState.connect(edits.append)
        QtCore.QMetaObject.invokeMethod(setting_row(root, "receiver.channel"), "choose", QtCore.Q_ARG("QVariant", 39))
        self.app.processEvents()
        self.assertEqual(edits, [{"channel": 39}])
        QtCore.QMetaObject.invokeMethod(setting_row(root, "bleCalibrate"), "clicked")
        controller.calibrated.assert_called_once()
        engine.deleteLater()
        self.app.processEvents()

    def test_rf_values_and_programmatic_gain_do_not_apply_settings(self):
        engine = QtQml.QQmlEngine()
        component = QtQml.QQmlComponent(engine)
        common = (Path(__file__).resolve().parents[1] / "demos/common").as_uri()
        component.setData(
            (
                '''
import QtQuick
import "'''
                + common
                + """" as Common
Item {
    property int edits: 0
    Common.RFSwitchControl {
        objectName: "routes"
        feeds: ["isolated", "antenna_r", "antenna_l", "random", "reference"]
        onActivated: parent.edits++
    }
    Common.GainSlider {
        objectName: "gain"
        onEdited: parent.edits++
    }
}
"""
            ).encode(),
            QtCore.QUrl(),
        )
        self.assertFalse(component.isError(), [e.toString() for e in component.errors()])
        root = component.create()
        self.assertIsNotNone(root)
        routes = root.findChild(QtCore.QObject, "routes")
        gain = root.findChild(QtCore.QObject, "gain")
        buttons = {item.objectName(): item for item in routes.childItems() if item.objectName().startswith("rfSwitch")}
        gain.setProperty("value", 55)
        routes.setProperty("value", "reference")
        self.assertEqual(root.property("edits"), 0)
        self.assertTrue(buttons["rfSwitch_reference"].property("checked"))
        for value in ("isolated", "antenna_r", "antenna_l", "random", "reference"):
            button = buttons["rfSwitch_" + value]
            QtCore.QMetaObject.invokeMethod(button, "clicked")
            self.assertEqual(routes.property("value"), value)
            self.assertTrue(button.property("checked"))
        self.assertEqual(root.property("edits"), 5)
        self.assertEqual(gain.property("value"), 55)
        root.deleteLater()
        self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
