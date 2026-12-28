import QtQuick

Item {
    id: sv

    property var drive: ({})
    property var report: ({})
    property bool scanning: false
    property bool mounting: false
    property int filesSeen: 0
    property int foldersSeen: 0
    property string phase: ""
    property string error: ""

    readonly property bool hasReport: report && report.files !== undefined && !report.partial && !report.cancelled
    readonly property bool compact: width < 760
    readonly property bool narrow: width < 520
    readonly property int pageMargin: narrow ? 12 : compact ? 18 : 24
    readonly property int gap: narrow ? 8 : 12
    readonly property int statColumns: body.width >= 900 ? 4 : body.width >= 440 ? 2 : 1
    readonly property int panelColumns: body.width >= 900 ? 2 : 1
    readonly property real usedBytes: report.volumeUsed !== undefined ? Number(report.volumeUsed) : Math.max(0, Number(drive.size || 0) - Number(drive.free || 0))
    readonly property real freeBytes: report.volumeFree !== undefined ? Number(report.volumeFree) : Number(drive.free || 0)
    readonly property real totalBytes: report.volumeTotal !== undefined ? Number(report.volumeTotal) : Number(drive.size || 0)
    readonly property real usedPercent: totalBytes > 0 ? Math.max(0, Math.min(100, usedBytes * 100 / totalBytes)) : Number(drive.used || 0) * 100
    readonly property string statusTitle: mounting ? "Preparando unidad" : phase === "Comparando duplicados" ? "Comparando duplicados" : "Recorriendo desde la raíz"
    readonly property string accentCss: theme.accent.toString()
    readonly property string mutedCss: theme.muted.toString()
    readonly property string lineCss: theme.line.toString()

    signal closeRequested()
    signal refreshRequested()
    signal openPath(string path)

    function panelWidth(columns) {
        return columns === 1 ? body.width : Math.max(0, (body.width - gap * (columns - 1)) / columns);
    }
    function sizeText(value) {
        var n = Math.max(0, Number(value || 0));
        var units = ["B", "KB", "MB", "GB", "TB", "PB"];
        var index = 0;
        while (n >= 1024 && index < units.length - 1) {
            n /= 1024;
            index++;
        }
        return (index === 0 ? Math.round(n) : n.toFixed(n >= 100 ? 0 : n >= 10 ? 1 : 2)) + " " + units[index];
    }
    function ratio(value, maximum) {
        return maximum > 0 ? Math.max(0, Math.min(1, Number(value || 0) / maximum)) : 0;
    }
    function largestValue(items) {
        var value = 1;
        for (var i = 0; i < (items || []).length; i++)
            value = Math.max(value, Number(items[i].size || 0));
        return value;
    }

    Rectangle { anchors.fill: parent; color: theme.bg }

    Flickable {
        id: scroll
        anchors.fill: parent
        contentWidth: width
        contentHeight: body.implicitHeight + sv.pageMargin * 2
        clip: true
        boundsBehavior: Flickable.StopAtBounds

        Column {
            id: body
            x: sv.pageMargin
            y: sv.pageMargin
            width: Math.max(0, parent.width - sv.pageMargin * 2)
            spacing: sv.gap

            Row {
                width: parent.width
                height: sv.compact ? 48 : 56
                spacing: 10

                Rectangle {
                    width: sv.compact ? 40 : 46
                    height: width
                    radius: 12
                    color: theme.cardHi
                    anchors.verticalCenter: parent.verticalCenter
                    Sym { anchors.centerIn: parent; text: "storage"; size: 22; color: theme.accent }
                }
                Column {
                    width: Math.max(0, parent.width - 126)
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 2
                    T {
                        width: parent.width
                        text: "Almacenamiento"
                        font.pixelSize: sv.compact ? 18 : 21
                        font.weight: Font.DemiBold
                    }
                    T {
                        width: parent.width
                        text: (sv.drive.name || "Unidad") + "  ·  " + (sv.drive.mount || sv.report.path || "Sin montar")
                        font.pixelSize: 11
                        color: theme.muted
                    }
                }
                Item { width: 1; height: 1 }
                Btn {
                    width: 36; height: 36; flat: true
                    icon: "refresh"; tip: "Volver a analizar"
                    enabled_: !sv.mounting
                    anchors.verticalCenter: parent.verticalCenter
                    onClicked: sv.refreshRequested()
                }
                Btn {
                    width: 36; height: 36; flat: true
                    icon: "close"; tip: "Cerrar análisis"
                    anchors.verticalCenter: parent.verticalCenter
                    onClicked: sv.closeRequested()
                }
            }

            Rectangle {
                visible: sv.scanning || sv.mounting || sv.error !== ""
                width: parent.width
                height: progressColumn.implicitHeight + 24
                radius: theme.r + 2
                color: theme.card
                border.width: 1
                border.color: theme.line

                Column {
                    id: progressColumn
                    x: 14; y: 12
                    width: parent.width - 28
                    spacing: 8

                    Row {
                        width: parent.width
                        spacing: 8
                        Sym {
                            text: sv.error !== "" ? "error_outline" : sv.mounting ? "hourglass_top" : "radar"
                            size: 18
                            color: sv.error !== "" ? theme.danger : theme.accent
                            anchors.verticalCenter: parent.verticalCenter
                        }
                        T {
                            width: parent.width - 28
                            text: sv.error !== "" ? sv.error : sv.statusTitle
                            font.pixelSize: 13
                            font.weight: Font.DemiBold
                        }
                    }
                    T {
                        visible: sv.scanning
                        width: parent.width
                        text: sv.filesSeen.toLocaleString() + " archivos  ·  " + sv.foldersSeen.toLocaleString() + " carpetas"
                        font.pixelSize: 11
                        color: theme.muted
                    }
                    Rectangle {
                        id: progressTrack
                        visible: sv.scanning || sv.mounting
                        width: parent.width
                        height: 5
                        radius: 3
                        clip: true
                        color: theme.cardHi
                        Rectangle {
                            id: progressSweep
                            width: Math.max(42, progressTrack.width * 0.22)
                            height: parent.height
                            radius: 3
                            color: theme.accentStrong
                            SequentialAnimation {
                                running: sv.scanning || sv.mounting
                                loops: Animation.Infinite
                                NumberAnimation {
                                    target: progressSweep; property: "x"
                                    from: -progressSweep.width
                                    to: progressTrack.width
                                    duration: 1250
                                    easing.type: Easing.InOutCubic
                                }
                            }
                        }
                    }
                    T {
                        visible: sv.error !== ""
                        width: parent.width
                        text: "Comprueba la unidad y vuelve a intentarlo"
                        font.pixelSize: 11
                        color: theme.muted
                    }
                }
            }

            Rectangle {
                width: parent.width
                height: capacityColumn.implicitHeight + 28
                radius: theme.r + 2
                color: theme.card
                border.width: 1
                border.color: theme.line

                Column {
                    id: capacityColumn
                    x: 16; y: 13
                    width: parent.width - 32
                    spacing: 10

                    Row {
                        width: parent.width
                        T { text: "Espacio de la unidad"; font.pixelSize: 14; font.weight: Font.DemiBold }
                        Item { width: Math.max(0, parent.width - 190); height: 1 }
                        T {
                            text: sv.totalBytes > 0 ? sv.usedPercent.toFixed(1) + "% usado" : "—"
                            font.pixelSize: 12
                            font.weight: Font.DemiBold
                            color: theme.accent
                        }
                    }
                    Rectangle {
                        width: parent.width
                        height: 9
                        radius: 5
                        color: theme.cardHi
                        clip: true
                        Rectangle {
                            width: parent.width * sv.usedPercent / 100
                            height: parent.height
                            radius: 5
                            color: theme.accentStrong
                            Behavior on width { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
                        }
                    }
                    Row {
                        width: parent.width
                        spacing: 8
                        Column {
                            width: (parent.width - 16) / 3
                            spacing: 2
                            T { text: "Usado"; font.pixelSize: 10; color: theme.muted }
                            T { width: parent.width; text: sv.totalBytes > 0 ? sv.sizeText(sv.usedBytes) : "—"; font.pixelSize: 12; font.weight: Font.DemiBold }
                        }
                        Column {
                            width: (parent.width - 16) / 3
                            spacing: 2
                            T { text: "Disponible"; font.pixelSize: 10; color: theme.muted }
                            T { width: parent.width; text: sv.totalBytes > 0 ? sv.sizeText(sv.freeBytes) : "—"; font.pixelSize: 12; font.weight: Font.DemiBold }
                        }
                        Column {
                            width: (parent.width - 16) / 3
                            spacing: 2
                            T { text: "Capacidad"; font.pixelSize: 10; color: theme.muted }
                            T { width: parent.width; text: sv.totalBytes > 0 ? sv.sizeText(sv.totalBytes) : "—"; font.pixelSize: 12; font.weight: Font.DemiBold }
                        }
                    }
                }
            }

            Flow {
                width: parent.width
                spacing: sv.gap
                visible: sv.hasReport
                Repeater {
                    model: [
                        { title: "Archivos", value: (sv.report.files || 0).toLocaleString(), icon: "insert_drive_file" },
                        { title: "Carpetas", value: (sv.report.folders || 0).toLocaleString(), icon: "folder" },
                        { title: "Duplicados", value: sv.report.duplicateBytesText || "0 B", icon: "content_copy" },
                        { title: "Cachés", value: sv.report.cacheBytesText || "0 B", icon: "cached" }
                    ]
                    Rectangle {
                        required property var modelData
                        width: sv.panelWidth(sv.statColumns)
                        height: 74
                        radius: theme.r
                        color: theme.card
                        border.width: 1
                        border.color: theme.line
                        Row {
                            anchors.fill: parent
                            anchors.margins: 12
                            spacing: 10
                            Sym { text: modelData.icon; size: 19; color: theme.muted; anchors.verticalCenter: parent.verticalCenter }
                            Column {
                                width: parent.width - 32
                                anchors.verticalCenter: parent.verticalCenter
                                spacing: 2
                                T { width: parent.width; text: modelData.title; font.pixelSize: 11; color: theme.muted }
                                T { width: parent.width; text: modelData.value; font.pixelSize: 17; font.weight: Font.DemiBold }
                            }
                        }
                    }
                }
            }

            Flow {
                width: parent.width
                spacing: sv.gap
                visible: sv.hasReport

                Rectangle {
                    width: sv.panelWidth(sv.panelColumns)
                    height: treeColumn.implicitHeight + 26
                    radius: theme.r + 2
                    color: theme.card
                    border.width: 1
                    border.color: theme.line
                    Column {
                        id: treeColumn
                        x: 13; y: 12
                        width: parent.width - 26
                        spacing: 5
                        Row {
                            width: parent.width
                            spacing: 8
                            Sym { text: "account_tree"; size: 18; color: theme.accent }
                            T { width: parent.width - 28; text: "Carpetas desde la raíz"; font.pixelSize: 14; font.weight: Font.DemiBold }
                        }
                        Repeater {
                            model: (sv.report.folderTree || []).slice(0, 33)
                            Item {
                                required property var modelData
                                width: treeColumn.width
                                height: 34
                                Rectangle {
                                    anchors.fill: parent
                                    radius: 7
                                    color: treeMouse.containsMouse ? theme.cardHi : "transparent"
                                    Behavior on color { ColorAnimation { duration: 110 } }
                                }
                                Sym {
                                    x: 8 + Math.min(Number(modelData.depth || 0), 2) * 17
                                    width: 19; height: 24
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: modelData.isRoot ? "hard_drive" : modelData.depth === 1 ? "folder" : "subdirectory_arrow_right"
                                    size: 16
                                    color: modelData.isRoot ? theme.accent : theme.muted
                                }
                                T {
                                    x: 34 + Math.min(Number(modelData.depth || 0), 2) * 17
                                    width: parent.width - x - 82
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: modelData.isRoot ? (sv.drive.name || modelData.name) : modelData.name
                                    font.pixelSize: 11
                                    font.weight: modelData.isRoot ? Font.DemiBold : Font.Normal
                                }
                                T {
                                    anchors.right: parent.right
                                    anchors.verticalCenter: parent.verticalCenter
                                    width: 76
                                    horizontalAlignment: Text.AlignRight
                                    text: modelData.sizeText || "0 B"
                                    color: theme.muted
                                    font.pixelSize: 10
                                }
                                MouseArea {
                                    id: treeMouse
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: sv.openPath(modelData.path)
                                }
                            }
                        }
                        T {
                            visible: Number(sv.report.folderTreeOmitted || 0) > 0
                            width: parent.width
                            text: "+" + sv.report.folderTreeOmitted + " carpetas principales más"
                            font.pixelSize: 10
                            color: theme.muted
                        }
                        T {
                            visible: !(sv.report.folderTree || []).length
                            text: "No hay subcarpetas que mostrar"
                            font.pixelSize: 11
                            color: theme.muted
                        }
                    }
                }

                Rectangle {
                    width: sv.panelWidth(sv.panelColumns)
                    height: filesColumn.implicitHeight + 26
                    radius: theme.r + 2
                    color: theme.card
                    border.width: 1
                    border.color: theme.line
                    Column {
                        id: filesColumn
                        x: 13; y: 12
                        width: parent.width - 26
                        spacing: 6
                        Row {
                            width: parent.width
                            spacing: 8
                            Sym { text: "leaderboard"; size: 18; color: theme.accent }
                            T { width: parent.width - 28; text: "Archivos más grandes"; font.pixelSize: 14; font.weight: Font.DemiBold }
                        }
                        Repeater {
                            model: (sv.report.largestFiles || []).slice(0, 7)
                            Item {
                                required property var modelData
                                width: filesColumn.width
                                height: 43
                                Rectangle {
                                    anchors.fill: parent
                                    radius: 7
                                    color: fileMouse.containsMouse ? theme.cardHi : "transparent"
                                }
                                Column {
                                    x: 7
                                    width: parent.width - 95
                                    anchors.verticalCenter: parent.verticalCenter
                                    spacing: 1
                                    T { width: parent.width; text: modelData.name; font.pixelSize: 11; font.weight: Font.DemiBold }
                                    T { width: parent.width; text: modelData.path; font.pixelSize: 9; color: theme.muted }
                                }
                                T {
                                    anchors.right: parent.right
                                    anchors.verticalCenter: parent.verticalCenter
                                    width: 80
                                    horizontalAlignment: Text.AlignRight
                                    text: modelData.sizeText || "0 B"
                                    color: theme.accent
                                    font.pixelSize: 10
                                }
                                MouseArea {
                                    id: fileMouse
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: sv.openPath(modelData.path)
                                }
                            }
                        }
                        T {
                            visible: !(sv.report.largestFiles || []).length
                            text: "No se encontraron archivos"
                            font.pixelSize: 11
                            color: theme.muted
                        }
                    }
                }
            }

            Flow {
                width: parent.width
                spacing: sv.gap
                visible: sv.hasReport

                Rectangle {
                    width: sv.panelWidth(sv.panelColumns)
                    height: typesColumn.implicitHeight + 26
                    radius: theme.r + 2
                    color: theme.card
                    border.width: 1
                    border.color: theme.line
                    Column {
                        id: typesColumn
                        x: 13; y: 12
                        width: parent.width - 26
                        spacing: 8
                        Row {
                            width: parent.width
                            spacing: 8
                            Sym { text: "category"; size: 18; color: theme.accent }
                            T { width: parent.width - 28; text: "Tipos de archivo"; font.pixelSize: 14; font.weight: Font.DemiBold }
                        }
                        Repeater {
                            model: (sv.report.fileTypes || []).slice(0, 6)
                            Row {
                                required property var modelData
                                width: typesColumn.width
                                spacing: 8
                                Column {
                                    width: parent.width - 78
                                    spacing: 3
                                    T { width: parent.width; text: modelData.type; font.pixelSize: 10; font.weight: Font.DemiBold }
                                    Rectangle {
                                        width: parent.width
                                        height: 4
                                        radius: 2
                                        color: theme.cardHi
                                        clip: true
                                        Rectangle {
                                            width: parent.width * sv.ratio(modelData.size, Number(sv.report.fileTypeTotalSize || 0))
                                            height: parent.height
                                            radius: 2
                                            color: theme.accentStrong
                                        }
                                    }
                                }
                                T {
                                    width: 70
                                    horizontalAlignment: Text.AlignRight
                                    text: modelData.sizeText || "0 B"
                                    font.pixelSize: 10
                                    color: theme.muted
                                }
                            }
                        }
                        T { visible: !(sv.report.fileTypes || []).length; text: "No hay archivos que clasificar"; font.pixelSize: 11; color: theme.muted }
                    }
                }

                Rectangle {
                    width: sv.panelWidth(sv.panelColumns)
                    height: duplicatesColumn.implicitHeight + 26
                    radius: theme.r + 2
                    color: theme.card
                    border.width: 1
                    border.color: theme.line
                    Column {
                        id: duplicatesColumn
                        x: 13; y: 12
                        width: parent.width - 26
                        spacing: 6
                        Row {
                            width: parent.width
                            spacing: 8
                            Sym { text: "content_copy"; size: 18; color: theme.muted }
                            T { width: parent.width - 28; text: "Archivos duplicados"; font.pixelSize: 14; font.weight: Font.DemiBold }
                        }
                        T {
                            visible: (sv.report.duplicateGroups || []).length > 0
                            text: sv.report.duplicateBytesText || "0 B"
                            font.pixelSize: 17
                            font.weight: Font.DemiBold
                            color: theme.accent
                        }
                        Repeater {
                            model: (sv.report.duplicateGroups || []).slice(0, 6)
                            Item {
                                required property var modelData
                                width: duplicatesColumn.width
                                height: 34
                                Column {
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.verticalCenter: parent.verticalCenter
                                    spacing: 1
                                    T { width: parent.width; text: modelData.name + "  ·  " + modelData.copies + " copias"; font.pixelSize: 10; font.weight: Font.DemiBold }
                                    T { width: parent.width; text: modelData.recoverableText + " repetidos"; font.pixelSize: 9; color: theme.muted }
                                }
                            }
                        }
                        T {
                            visible: !(sv.report.duplicateGroups || []).length
                            text: "No se encontraron duplicados"
                            font.pixelSize: 11
                            color: theme.muted
                        }
                        T {
                            visible: !!sv.report.duplicateScanLimited
                            text: "Comparación limitada para mantener el equipo fluido"
                            font.pixelSize: 9
                            color: theme.muted
                            wrapMode: Text.WordWrap
                            width: parent.width
                        }
                    }
                }

                Rectangle {
                    width: sv.panelWidth(sv.panelColumns)
                    height: cacheColumn.implicitHeight + 26
                    radius: theme.r + 2
                    color: theme.card
                    border.width: 1
                    border.color: theme.line
                    Column {
                        id: cacheColumn
                        x: 13; y: 12
                        width: parent.width - 26
                        spacing: 6
                        Row {
                            width: parent.width
                            spacing: 8
                            Sym { text: "cached"; size: 18; color: theme.muted }
                            T { width: parent.width - 28; text: "Cachés"; font.pixelSize: 14; font.weight: Font.DemiBold }
                        }
                        T {
                            visible: (sv.report.cacheDirectories || []).length > 0
                            text: sv.report.cacheBytesText || "0 B"
                            font.pixelSize: 17
                            font.weight: Font.DemiBold
                            color: theme.accent
                        }
                        Repeater {
                            model: (sv.report.cacheDirectories || []).slice(0, 6)
                            Item {
                                required property var modelData
                                width: cacheColumn.width
                                height: 34
                                Column {
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.verticalCenter: parent.verticalCenter
                                    spacing: 1
                                    T { width: parent.width; text: modelData.name; font.pixelSize: 10; font.weight: Font.DemiBold }
                                    T { width: parent.width; text: modelData.sizeText || "0 B"; font.pixelSize: 9; color: theme.muted }
                                }
                                MouseArea {
                                    anchors.fill: parent
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: sv.openPath(modelData.path)
                                }
                            }
                        }
                        T {
                            visible: !(sv.report.cacheDirectories || []).length
                            text: "No se detectaron cachés habituales"
                            font.pixelSize: 11
                            color: theme.muted
                        }
                    }
                }
            }

            Row {
                width: parent.width
                spacing: 7
                visible: sv.hasReport
                Sym { text: "shield"; size: 15; color: theme.muted }
                T {
                    width: parent.width - 24
                    text: "Solo lectura  ·  " + (sv.report.duration || 0) + " s" +
                          (Number(sv.report.errors || 0) > 0 ? "  ·  " + sv.report.errors + " omitidos por acceso" : "")
                    font.pixelSize: 10
                    color: theme.muted
                }
            }
        }
    }
}
