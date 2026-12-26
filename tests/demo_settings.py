"""Settings of the demos for tests that do not start them."""

from demos.common.config_manager import ConfigManager, deep_update
from demos.common.settings import Schema, flatten


def settings(demo, **groups):
    """The settings at the start, as the demo itself has them. ``groups`` has changes by group."""
    config = Schema.of(demo).defaults()
    return deep_update(config, groups)


def flat_settings(demo, changes=None):
    """The same with one name for each setting, such as ``receiver.rx_gain``."""
    return {**flatten(settings(demo)), **(changes or {})}


def config_manager(demo, **groups):
    return ConfigManager(settings(demo, **groups))


def setting_row(window, name):
    """The row of a setting in the launcher's panel. Its ``choose`` method changes the setting like its control does."""
    from PyQt6 import QtCore, QtQuick  # noqa: F401 (the second one lets PyQt return items instead of plain objects)

    def search(item):
        if item.objectName() == name:
            return item
        return next((found for child in item.childItems() if (found := search(child))), None)

    # Items made by a Repeater are only children of the visible tree, and drawers have a tree of their own
    roots = [popup.property("contentItem") for popup in window.findChildren(QtCore.QObject) if popup.inherits("QQuickPopup")]
    roots.append(window.property("contentItem"))
    return next((found for root in roots if root is not None and (found := search(root))), None)
