import QtQuick

// Drawn here, because the character for it is missing in many fonts
Image {
    property color color: "white"
    readonly property string drawing: "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'><path fill='" + color + "' fill-rule='evenodd' d='" + outline() + "'/></svg>"

    function outline() {
        const point = (radius, turn) => (12 + radius * Math.cos(2 * Math.PI * turn)).toFixed(2) + " " + (12 + radius * Math.sin(2 * Math.PI * turn)).toFixed(2)
        const corners = []
        for (let tooth = 0; tooth < 8; ++tooth)
            for (const [radius, offset] of [[8.4, -0.29], [11.5, -0.18], [11.5, 0.18], [8.4, 0.29]])
                corners.push(point(radius, (tooth + offset) / 8))
        return "M " + corners.join(" L ") + " Z M 15.6 12 A 3.6 3.6 0 1 0 8.4 12 A 3.6 3.6 0 1 0 15.6 12 Z"
    }

    width: 18
    height: 18
    sourceSize: Qt.size(54, 54)
    mipmap: true
    source: "data:image/svg+xml;utf8," + encodeURIComponent(drawing)
}
