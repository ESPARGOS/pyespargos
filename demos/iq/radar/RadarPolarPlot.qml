import QtQuick
import QtQuick.Controls

Rectangle {
    id: plot
    color: "#192329"
    radius: 6
    property var echo
    readonly property var probe: {
        if (!cursor.containsMouse || !cursor.enabled)
            return null
        const x = cursor.mouseX - cursor.width / 2
        const y = cursor.height - cursor.mouseY
        return Qt.point(Math.hypot(x, y) * rangeMaximum / cursor.height, Math.atan2(x, y) * 180 / Math.PI)
    }
    property real rangeMaximum: 15
    property real floorDb: 12
    property real spanDb: 12
    property bool linearScale: true

    Label {
        anchors.top: parent.top
        anchors.topMargin: 18
        anchors.horizontalCenter: parent.horizontalCenter
        text: backend.sweepStep ? "Azimuth sweep · " + backend.sweepSeconds.toFixed(2) + " s" : "Range–azimuth"
        font.pixelSize: 22
    }
    Label {
        anchors.top: parent.top
        anchors.topMargin: 50
        anchors.horizontalCenter: parent.horizontalCenter
        visible: backend.sweepStep > 0 && backend.measuredAngle >= -90
        text: "Last measurement at " + backend.measuredAngle + "°"
        color: "#b1ecd9"
    }
    Image {
        id: samples
        visible: false
        cache: false
        smooth: true
        source: "image://radar/azimuth/" + backend.revision
    }
    Item {
        anchors.fill: parent
        anchors.margins: 44
        anchors.topMargin: 90
        anchors.bottomMargin: 80
        Item {
            id: chart
            width: Math.min(parent.width, parent.height * 2)
            height: width / 2
            anchors.centerIn: parent
            ShaderEffect {
                anchors.fill: parent
                property var source: samples
                property real floorDb: plot.floorDb
                property real spanDb: plot.spanDb
                property real linearScale: plot.linearScale ? 1 : 0
                property real xLow: 0
                property real xHigh: 1
                property real legend: 0
                property real beamspacePeriod: backend.beamspacePeriod
                property real polar: 1
                vertexShader: "heatmap.vert.qsb"
                fragmentShader: "heatmap.frag.qsb"
            }
            Canvas {
                anchors.fill: parent
                readonly property real blindRadius: height * backend.blindRange / plot.rangeMaximum
                readonly property real sector: backend.sweepStep ? backend.sweepLimit * Math.PI / 180 : Math.PI / 2
                onSectorChanged: requestPaint()
                onBlindRadiusChanged: requestPaint()
                onWidthChanged: requestPaint()
                onHeightChanged: requestPaint()
                onPaint: {
                    const ctx = getContext("2d");
                    ctx.reset();
                    if (sector < Math.PI / 2) {
                        for (let side of [-1, 1]) {
                            const boundary = 1.5 * Math.PI + side * sector
                            ctx.beginPath()
                            ctx.moveTo(width / 2, height)
                            ctx.arc(width / 2, height, height, boundary, side < 0 ? Math.PI : 2 * Math.PI, side < 0)
                            ctx.closePath()
                            ctx.fillStyle = "#85081117"
                            ctx.fill()
                        }
                    }
                    if (blindRadius > 0) {
                        ctx.beginPath();
                        ctx.arc(width / 2, height, blindRadius, Math.PI, 2 * Math.PI);
                        ctx.fillStyle = "#384f6070";
                        ctx.fill();
                        ctx.strokeStyle = "#afbed0";
                        ctx.stroke();
                    }
                    ctx.strokeStyle = "#40ffffff";
                    ctx.lineWidth = 1;
                    for (let ring = 1; ring <= 3; ++ring) {
                        ctx.beginPath();
                        ctx.arc(width / 2, height, height * ring / 3, Math.PI, 2 * Math.PI);
                        ctx.stroke();
                    }
                    for (let angle = -90; angle <= 90; angle += 30) {
                        const a = angle * Math.PI / 180;
                        ctx.beginPath();
                        ctx.moveTo(width / 2, height);
                        ctx.lineTo(width / 2 + height * Math.sin(a), height - height * Math.cos(a));
                        ctx.stroke();
                    }
                }
            }
            Rectangle {
                visible: backend.sweepStep > 0 && backend.measuredAngle >= -90
                x: chart.width / 2 - width / 2
                width: 2
                height: chart.height
                color: "#b0c1ffea"
                transformOrigin: Item.Bottom
                id: sweepCursor
                objectName: "sweepCursor"
                property int measured: backend.measuredAngle
                rotation: -180
                onMeasuredChanged: {
                    // Follow actual observations. Jump back at the start
                    // of a pass so the cursor never implies a reverse scan.
                    advance.stop()
                    if (rotation < -90 || measured <= rotation || measured - rotation > 2 * backend.sweepStep) {
                        rotation = measured
                    } else {
                        advance.to = measured
                        advance.start()
                    }
                }
                NumberAnimation {
                    id: advance
                    target: sweepCursor
                    property: "rotation"
                    duration: Math.round(1000 * backend.sweepSeconds / (1 + 2 * backend.sweepLimit / Math.max(1, backend.sweepStep)))
                }
            }
            MouseArea {
                id: cursor
                objectName: "azimuthCursor"
                anchors.fill: parent
                enabled: backend.sweepStep > 0
                hoverEnabled: true
                cursorShape: Qt.CrossCursor
            }
            EchoMarker {
                visible: !!plot.echo
                readonly property real angle: visible ? plot.echo.angle * Math.PI / 180 : 0
                readonly property real distance: visible ? chart.height * plot.echo.distance / plot.rangeMaximum : 0
                x: chart.width / 2 + distance * Math.sin(angle) - width / 2
                y: chart.height - distance * Math.cos(angle) - height / 2
            }
            Label {
                visible: backend.blindRange > 0
                anchors.horizontalCenter: chart.horizontalCenter
                y: chart.height + 14
                color: "#c5d3e2"
                text: "Blind to " + backend.blindRange.toFixed(1) + " m"
                font.pixelSize: 15
            }
            Repeater {
                model: 7
                Label {
                    required property int index
                    readonly property real angle: (index * 30 - 90) * Math.PI / 180
                    x: chart.width / 2 + (chart.height + 22) * Math.sin(angle) - width / 2
                    y: chart.height - (chart.height + 22) * Math.cos(angle) - height / 2
                    text: (index * 30 - 90) + "°"
                    font.pixelSize: 15
                }
            }
            Repeater {
                model: 3
                Label {
                    required property int index
                    x: chart.width / 2 + chart.height * (index + 1) / 3 - width / 2
                    y: chart.height + 14
                    text: ((index + 1) * plot.rangeMaximum / 3).toFixed(0) + " m"
                    font.pixelSize: 15
                }
            }
        }
    }
}
