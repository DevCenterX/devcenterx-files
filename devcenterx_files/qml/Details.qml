import QtQuick

// Panel de detalles (a la derecha): vista previa y datos de lo seleccionado, con
// botones para lo más usado según el tipo (abrir, fondo de pantalla, descomprimir).
Rectangle {
    id: d
    // Resumen calculado en Python: con 100.000 seleccionados no se
    // materializa la lista en JS ni se recorre aquí.
    property var summary: ({ count: 0, size: 0, folders: 0, one: null, first: null, typesText: "", previewThumb: "", previewName: "" })
    property string folder: ""
    readonly property int count: summary ? (summary.count || 0) : 0
    readonly property var one: summary && summary.count === 1 ? summary.one : null
    readonly property var previewEntry: summary && summary.previewThumb
        ? ({ thumb: summary.previewThumb, name: summary.previewName || "" }) : null
    readonly property bool isImage: !!one && one.type.indexOf("image/") === 0
    readonly property bool isShellScript: !!one && !one.dir && one.name.toLowerCase().endsWith(".sh")
    readonly property string iconTarget: one && one.dir ? one.path : (!count && folderInfo && folderInfo.dir ? folderInfo.path : "")
    signal openEntry(var entry)
    signal customizeIcon(string path)
    color: theme.side

    property var folderInfo: null
    property string folderSizePath: ""
    property string folderSizeText: ""
    property string checksumPath: ""
    property string checksumText: ""

    function refreshFolderSize() {
        const target = d.one && d.one.dir ? d.one.path
            : (!d.count && d.folderInfo && d.folderInfo.dir ? d.folderInfo.path : "");
        d.folderSizePath = target;
        d.folderSizeText = target ? "Calculando…" : "";
        fm.requestFolderSize(target);
    }

    onFolderChanged: {
        folderInfo = folder ? fm.info(folder) : null;
        refreshFolderSize();
    }
    onSummaryChanged: { d.checksumPath = ""; d.checksumText = ""; refreshFolderSize(); }
    Component.onCompleted: refreshFolderSize()

    Connections {
        target: fm
        function onFolderSizeReady(path, size) {
            if (path === d.folderSizePath) d.folderSizeText = size;
        }
        function onChecksumReady(path, digest, error) {
            if (path === d.checksumPath)
                d.checksumText = error ? error : digest;
        }
    }

    Rectangle { width: 1; height: parent.height; color: theme.line }

    Flickable {
        id: detailsScroll
        anchors.fill: parent
        contentHeight: col.implicitHeight + 40
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        interactive: false
        contentWidth: width
        WheelHandler {
            target: null
            acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
            onWheel: event => {
                const delta = event.pixelDelta.y !== 0 ? event.pixelDelta.y : event.angleDelta.y * 0.42;
                const maxY = Math.max(0, detailsScroll.contentHeight - detailsScroll.height);
                detailsScroll.contentY = Math.max(0, Math.min(maxY, detailsScroll.contentY - delta));
                event.accepted = true;
            }
        }
        Column {
            id: col
            x: 22; y: 22; width: d.width - 44; spacing: 14

            // vista previa
            Rectangle {
                width: parent.width; height: Math.round(width * 0.68); radius: theme.r
                color: theme.cardHi; clip: true
                Image {
                    id: prev
                    anchors.fill: parent
                    // Los iconos .ico se muestran completos; las fotos conservan el recorte habitual.
                    fillMode: d.previewEntry && d.previewEntry.name.toLowerCase().endsWith(".ico") ? Image.PreserveAspectFit : Image.PreserveAspectCrop
                    asynchronous: true
                    source: d.previewEntry ? d.previewEntry.thumb : ""
                    sourceSize: Qt.size(640, 440)
                }
                Image {
                    visible: prev.status !== Image.Ready
                    anchors.centerIn: parent
                    width: parent.height * 0.6; height: width
                    sourceSize: Qt.size(160, 160)
                    source: d.count > 1 ? theme.icon("edit-copy,folder-documents")
                          : d.one ? (d.one.dir ? theme.icon((fm.prefs, fm.folderIcon(d.one.path) || "folder") + ",folder") : theme.icon(d.one.icon))
                          : theme.folderIcon("")
                }
                Rectangle {
                    visible: d.count > 1
                    anchors.right: parent.right; anchors.top: parent.top; anchors.margins: 10
                    width: 30; height: 30; radius: 15; color: theme.accentStrong
                    T { anchors.centerIn: parent; text: d.count; font.weight: Font.Bold; font.pixelSize: 13; color: theme.accentFg }
                }
            }

            T {
                width: parent.width; wrapMode: Text.WrapAnywhere; maximumLineCount: 3
                font.pixelSize: 17; font.weight: Font.Bold
                text: d.count > 1 ? d.count + " elementos seleccionados"
                    : d.one ? d.one.name : (d.folderInfo ? d.folderInfo.name : "")
            }
            T {
                visible: d.count > 1
                width: parent.width
                text: d.count > 1 && d.summary.first ? d.summary.first.name + " y " + (d.count - 1) + " más" : ""
                color: theme.muted; font.pixelSize: 13
            }
            Rectangle { width: parent.width; height: 1; color: theme.line }

            Repeater {
                model: {
                    if (d.count > 1) {
                        return [["Tipo", d.summary.typesText || "Varios tipos"],
                                ["Tamaño total", fm.sizeText(d.summary.size || 0)],
                                ["Carpetas", String(d.summary.folders || 0)]];
                    }
                    const e = d.one || d.folderInfo;
                    if (!e) return [];
                    const where = fm.parentOf(e.path);
                    const out = [["Tipo", e.desc]];
                    if (e.dir) out.push(["Tamaño total", d.folderSizePath === e.path && d.folderSizeText ? d.folderSizeText : "Calculando…"]);
                    else out.push(["Tamaño", e.sizeText || fm.sizeText(e.size)]);
                    out.push(["Ubicación", where.indexOf(fm.home) === 0 ? (where.slice(fm.home.length + 1).split("/").join(" › ") || fm.userName) : where, where]);
                    out.push(["Modificado", fm.dateText(e.mtime)]);
                    const full = fm.info(e.path);
                    if (full.permissions) out.push(["Permisos", full.permissions]);
                    if (full.owner) out.push(["Propietario", full.owner]);
                    if (full.freeText) out.push(["Espacio libre", full.freeText]);
                    if (!e.dir && d.checksumPath === e.path && d.checksumText)
                        out.push(["SHA-256", d.checksumText.length > 24 ? d.checksumText.slice(0, 24) + "…" : d.checksumText, d.checksumText]);
                    if (e.origin) out.push(["Estaba en", e.origin]);
                    return out;
                }
                Item {
                    required property var modelData
                    width: col.width; height: Math.max(22, val.implicitHeight)
                    T { text: parent.modelData[0]; font.pixelSize: 13; color: theme.muted }
                    T {
                        id: val
                        anchors.right: parent.right
                        width: parent.width - 110
                        horizontalAlignment: Text.AlignRight
                        wrapMode: Text.Wrap; maximumLineCount: 3
                        text: parent.modelData[1]; font.pixelSize: 13
                        color: parent.modelData[0] === "Ubicación" ? theme.accent : theme.fg
                    }
                    MouseArea {
                        anchors.fill: val
                        visible: parent.modelData[0] === "Ubicación" || parent.modelData[0] === "SHA-256"
                        cursorShape: Qt.PointingHandCursor
                        onClicked: parent.modelData[0] === "SHA-256"
                            ? fm.copyTextLabel(String(parent.modelData[2] || ""), "SHA-256 copiado")
                            : fm.copyText(String(parent.modelData[2] || parent.modelData[1]))
                    }
                }
            }
            Rectangle { width: parent.width; height: 1; color: theme.line; visible: d.iconTarget !== "" && fm.canCustomizeFolderIcon(d.iconTarget) }

            Btn {
                width: parent.width
                visible: d.iconTarget !== "" && fm.canCustomizeFolderIcon(d.iconTarget)
                icon: "palette"
                label: "Personalizar icono"
                onClicked: d.customizeIcon(d.iconTarget)
            }
            Rectangle { width: parent.width; height: 1; color: theme.line; visible: !!d.one && d.iconTarget !== "" && fm.canCustomizeFolderIcon(d.iconTarget) }

            Btn {
                width: parent.width
                visible: !!d.one
                icon: "open_in_new"
                label: "Abrir"
                primary: true
                onClicked: d.openEntry(d.one)
            }

            Flow {
                width: parent.width; spacing: 8
                visible: !!d.one
                Btn { visible: d.isImage; icon: "wallpaper"; label: "Usar como fondo"; on: true; onClicked: fm.setWallpaper(d.one.path) }
                Btn { visible: !!d.one && fm.isArchive(d.one.path); icon: "unarchive"; label: "Descomprimir aquí"; on: true; onClicked: fm.extract(d.one.path) }
                Btn { visible: !!d.one && d.one.dir && !fm.isVaultPath(d.one.path); icon: "star"; label: (fm.prefs.favorites || []).indexOf(d.one ? d.one.path : "") >= 0 ? "Quitar de Favoritos" : "Agregar a Favoritos"; on: true; onClicked: fm.toggleFavorite(d.one.path) }
                Btn { visible: !!d.one && !d.one.dir && !d.one.symlink; icon: "fingerprint"; label: d.checksumPath === (d.one ? d.one.path : "") && d.checksumText === "Calculando…" ? "Calculando SHA-256…" : "SHA-256"; on: true; onClicked: { d.checksumPath = d.one.path; d.checksumText = "Calculando…"; fm.requestChecksum(d.one.path); } }
                Btn { visible: !!d.one && d.one.dir; icon: "push_pin"; label: d.one && d.one.dir && fm.isQuickAccess(d.one.path) ? "Quitar acceso rápido" : "Añadir a acceso rápido"; on: true; onClicked: fm.toggleQuickAccess(d.one.path) }
            }

            Btn {
                width: parent.width
                visible: d.isShellScript
                icon: "terminal"
                label: "Ejecutar"
                on: true
                onClicked: fm.executeShellScript(d.one.path)
            }
        }
    }
}
