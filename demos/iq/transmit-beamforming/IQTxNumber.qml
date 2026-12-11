import QtQuick
import "../../common" as Common

// The controller state supplies the value. An edit goes to the controller, which answers with the new state.
Common.NumberButton {
    assignOnEdit: false
}
