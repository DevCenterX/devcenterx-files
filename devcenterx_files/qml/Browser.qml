import QtQuick

// Contenido de una carpeta, en cuadrícula (miniaturas) o en lista (detalles).
// Selección como en Windows: clic, Ctrl + clic, Mayús + clic y arrastrar un recuadro
// sobre el espacio vacío. Se puede arrastrar archivos a otras carpetas o a otras apps.
Item {
    id: br

    // Los datos viven en el modelo Python (fm.entriesModel); aquí no hay
    // arrays JS de archivos: con 100.000 planos, ordenar/filtrar/seleccionar
    // en JS bloqueaba la ventana segundos (mostrar ocultos: 3,6 s a 20.000).
    readonly property int itemsCount: fm.entriesCount
    property string folder: ""            // carpeta donde caen los archivos soltados ("" = no se puede)
    property bool trashMode: false
    property bool searchMode: false
    property bool loading: false
    property string emptyText: "Esta carpeta está vacía"
    property string emptyHint: "Arrastra archivos aquí o usa «Nuevo»."
    readonly property bool listMode: fm.prefView === "list"
    readonly property real zoom: fm.prefIconSize || 1

    signal activate(var entry)
    signal menuAt(var entry, real x, real y)
    signal dropped(var paths, string dest, bool copy)
    signal selectionChanged()

    // ---------------------------------------------------------------- selección (en Python)
    readonly property int selCount: fm.selCount
    readonly property real selSize: fm.selSize
    property int anchor: -1
    property int current: -1
    property string pendingSelect: ""
    property bool pendingRename: false
    Connections {
        target: fm
        function onSelectionChanged() { br.selectionChanged(); }
        function onEntriesCountChanged() { br.checkPendingSelect(); }
    }
    function checkPendingSelect() {
        if (pendingSelect === "") return;
        const idx = fm.indexOfPath(pendingSelect);
        if (idx < 0) return;
        const target = pendingSelect;
        const shouldRename = pendingRename;
        pendingSelect = "";
        pendingRename = false;
        selectOnly(target);
        if (shouldRename) {
            Qt.callLater(function() {
                if (fm.indexOfPath(target) >= 0 && (!br.renaming || br.renaming === target))
                    br.startRename(target);
            });
        }
    }
    function selectedPaths() { return fm.selectedPathsList(); }
    function clear() { fm.clearSelection(); }
    function selectAll() { fm.selectAllEntries(); }
    function selectOnly(path) {
        const idx = fm.selectOnlyPath(path);
        current = anchor = idx;
        if (idx >= 0) view.positionViewAtIndex(idx, GridView.Contain);
    }
    function clickSelect(index, mods) {
        anchor = fm.clickSelectEntry(index, mods, anchor);
        current = index;
    }
    function move(dx, dy, mods) {
        if (!itemsCount) return;
        const cols = listMode ? 1 : Math.max(1, Math.floor(view.width / view.cellWidth));
        let i = current < 0 ? 0 : current + dx + dy * cols;
        i = Math.max(0, Math.min(itemsCount - 1, i));
        if (mods & Qt.ShiftModifier) clickSelect(i, Qt.ShiftModifier);
        else clickSelect(i, 0);
        view.positionViewAtIndex(i, GridView.Contain);
    }

    // ---------------------------------------------------------------- renombrar en el lugar
    property string renaming: ""
    property string renameError: ""
    property string renameDraft: ""
    property string renameDraftPath: ""
    function startRename(path) {
        if (fm.indexOfPath(path) < 0) return;
        selectOnly(path);
        renameDraft = "";
        renameDraftPath = path;
        renameError = "";
        renaming = path;
    }
    function cancelRename() {
        renaming = "";
        renameError = "";
        renameDraft = "";
        renameDraftPath = "";
    }
    function finishRename(path, text) {
        if (renaming !== path) return true;
        const it = fm.entryForPath(path);
        const clean = String(text).trim();
        if (!it) { cancelRename(); return true; }
        if (clean === it.name) { cancelRename(); return true; }
        const err = fm.rename(path, clean);
        if (err) { renameError = err; return false; }
        pendingSelect = fm.parentOf(path) + "/" + clean;
        cancelRename();
        return true;
    }

    // ---------------------------------------------------------------- arrastrar
    property bool dragging: false
    property string draggingPath: ""
    function startDrag(entry) {
        if (!fm.isSelected(entry.path)) selectOnly(entry.path);
        const paths = fm.selectedPathsList();
        if (!paths.length) return;
        draggingPath = entry.path;
        dragging = true;
        try {
            fm.startExternalDrag(paths);
        } finally {
            dragging = false;
            draggingPath = "";
        }
    }
    function handleDrop(drop, dest) {
        if (!dest || !drop.hasUrls) return;
        const paths = fm.localPaths(drop.urls).filter(p => p !== dest && !dest.startsWith(p.replace(/\/$/, "") + "/"));
        if (!paths.length) return;
        const copy = !br.dragging || (drop.modifiers & Qt.ControlModifier);
        drop.acceptProposedAction();
        br.dropped(paths, dest, copy);
    }

    // ---------------------------------------------------------------- vistas
    GridView {
        id: view
        anchors.fill: parent
        anchors.leftMargin: br.listMode ? 0 : 18
        anchors.topMargin: br.listMode ? 0 : 14
        clip: true
        model: fm.entriesModel
        cellWidth: br.listMode ? width : Math.round(176 * br.zoom)
        cellHeight: br.listMode ? 44 : Math.round(176 * br.zoom) + 4
        boundsBehavior: Flickable.StopAtBounds
        interactive: false                    // el desplazamiento se controla explícitamente con la rueda
        WheelHandler {
            target: null
            acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
            onWheel: event => {
                const delta = event.pixelDelta.y !== 0 ? event.pixelDelta.y : event.angleDelta.y * 0.42;
                const minY = view.originY;
                const maxY = Math.max(minY, view.contentHeight - view.height + view.originY);
                view.contentY = Math.max(minY, Math.min(maxY, view.contentY - delta));
                event.accepted = true;
            }
        }
        header: br.listMode ? listHeader : null
        cacheBuffer: 320
        reuseItems: true
        delegate: br.listMode ? rowDelegate : tileDelegate
        // Aparición y desplazamiento suaves, al estilo del Explorador de Windows.
        // Con listas enormes se desactivan: animar delegados en cada lote
        // y en cada reordenación solo añade trabajo al hilo de la ventana.
        property Transition addTrans: Transition {
            ParallelAnimation {
                NumberAnimation { properties: "opacity"; from: 0; to: 1; duration: 130; easing.type: Easing.OutCubic }
                NumberAnimation { properties: "scale"; from: 0.94; to: 1; duration: 180; easing.type: Easing.OutCubic }
            }
        }
        property Transition removeTrans: Transition {
            ParallelAnimation {
                NumberAnimation { properties: "opacity"; to: 0; duration: 100; easing.type: Easing.InCubic }
                NumberAnimation { properties: "scale"; to: 0.96; duration: 100; easing.type: Easing.InCubic }
            }
        }
        property Transition displacedTrans: Transition { NumberAnimation { properties: "x,y"; duration: 180; easing.type: Easing.OutCubic } }
        add: br.itemsCount > 4000 ? null : addTrans
        remove: br.itemsCount > 4000 ? null : removeTrans
        addDisplaced: br.itemsCount > 4000 ? null : displacedTrans
        removeDisplaced: br.itemsCount > 4000 ? null : displacedTrans
        move: br.itemsCount > 4000 ? null : displacedTrans
        moveDisplaced: br.itemsCount > 4000 ? null : displacedTrans

        // recuadro de selección sobre el espacio vacío (coordenadas del contenido)
        MouseArea {
            id: band
            z: -1
            parent: view.contentItem
            x: 0; y: view.originY
            width: Math.max(view.width, view.contentWidth); height: Math.max(view.height, view.contentHeight) + 400
            acceptedButtons: Qt.LeftButton | Qt.RightButton
            preventStealing: true
            property point p0
            property bool active: false
            property var base: []
            property bool additive: false
            function at(e) { return mapToItem(view.contentItem, e.x, e.y); }
            onPressed: e => {
                br.forceActiveFocus();
                if (e.button === Qt.RightButton) return;
                p0 = at(e); active = false;
                additive = !!(e.modifiers & Qt.ControlModifier);
                base = additive ? fm.selectedPathsList() : [];
                if (!(e.modifiers & (Qt.ControlModifier | Qt.ShiftModifier))) br.clear();
            }
            onPositionChanged: e => {
                if (!(e.buttons & Qt.LeftButton)) return;
                const p = at(e);
                if (!active && Math.abs(p.x - p0.x) + Math.abs(p.y - p0.y) < 6) return;
                active = true;
                rect.x = Math.min(p0.x, p.x); rect.y = Math.min(p0.y, p.y);
                rect.width = Math.abs(p.x - p0.x); rect.height = Math.abs(p.y - p0.y);
                const indices = [];
                const cols = br.listMode ? 1 : Math.max(1, Math.floor(view.width / view.cellWidth));
                const first = view.itemAtIndex(0);
                const top = first ? first.y : (br.listMode ? 36 : 0);
                const rows = Math.ceil(br.itemsCount / cols);
                const rowStart = Math.max(0, Math.floor((rect.y - top) / view.cellHeight));
                const rowEnd = Math.min(rows - 1, Math.floor((rect.y + rect.height - top) / view.cellHeight));
                const colStart = br.listMode ? 0 : Math.max(0, Math.floor(rect.x / view.cellWidth));
                const colEnd = br.listMode ? 0 : Math.min(cols - 1, Math.floor((rect.x + rect.width) / view.cellWidth));
                const cw = br.listMode ? view.width : view.cellWidth - 14;
                const ch = view.cellHeight - (br.listMode ? 2 : 14);
                // Solo inspecciona las celdas que intersectan el rectángulo; no miles
                // de elementos ajenos a la selección en cada movimiento del ratón.
                for (let row = rowStart; row <= rowEnd; row++) {
                    for (let col = colStart; col <= colEnd; col++) {
                        const i = row * cols + col;
                        if (i < 0 || i >= br.itemsCount) continue;
                        const cx = br.listMode ? 0 : col * view.cellWidth;
                        const cy = top + row * view.cellHeight;
                        if (cx < rect.x + rect.width && cx + cw > rect.x
                                && cy < rect.y + rect.height && cy + ch > rect.y)
                            indices.push(i);
                    }
                }
                fm.setBandSelection(indices, additive, base);
                // al llegar al borde, se desplaza
                const vy = p.y - view.contentY;
                if (vy > view.height - 20) view.contentY = Math.min(view.contentY + 14, view.originY + Math.max(0, view.contentHeight - view.height));
                else if (vy < 20) view.contentY = Math.max(view.originY, view.contentY - 14);
            }
            onReleased: { active = false; rect.width = 0; }
            onClicked: e => {
                if (e.button === Qt.RightButton) {
                    br.clear();
                    const p = mapToItem(null, e.x, e.y); br.menuAt(null, p.x, p.y);
                }
            }
        }
        Rectangle {
            id: rect
            parent: view.contentItem
            z: 50
            visible: band.active && width > 0
            color: theme.alpha(theme.accentStrong, 0.15)
            border.width: 1; border.color: theme.accent
            radius: 4
        }
        DropArea {
            anchors.fill: parent
            parent: view
            z: -2
            id: backgroundDrop
            enabled: br.folder !== ""
            onDropped: drop => br.handleDrop(drop, br.folder)
        }
    }
    Rectangle {
        anchors.fill: parent
        z: 30
        visible: backgroundDrop.containsDrag || opacity > 0.01
        opacity: backgroundDrop.containsDrag ? 1 : 0
        scale: backgroundDrop.containsDrag ? 1 : 0.985
        radius: theme.r
        color: theme.alpha(theme.accent, 0.10)
        border.width: backgroundDrop.containsDrag ? 2 : 0
        border.color: theme.accentStrong
        Behavior on opacity { NumberAnimation { duration: 150; easing.type: Easing.OutCubic } }
        Behavior on scale { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
        Behavior on border.width { NumberAnimation { duration: 130 } }
        Row {
            anchors.centerIn: parent
            spacing: 9
            Sym { text: "drive_file_move"; size: 21; color: theme.accent }
            T {
                text: br.dragging ? "Soltar para mover aquí" : "Soltar para copiar aquí"
                font.pixelSize: 13
                font.weight: Font.DemiBold
                color: theme.accent
            }
        }
    }

    // vacía
    Column {
        anchors.centerIn: parent
        visible: br.itemsCount === 0
        spacing: 10
        Sym { anchors.horizontalCenter: parent.horizontalCenter; text: br.trashMode ? "delete" : br.searchMode ? "search_off" : "folder_open"; size: 64; color: theme.alpha(theme.fg, 0.25) }
        T { anchors.horizontalCenter: parent.horizontalCenter; text: br.emptyText; font.pixelSize: 17; font.weight: Font.DemiBold; color: theme.muted }
        T { anchors.horizontalCenter: parent.horizontalCenter; text: br.emptyHint; font.pixelSize: 13; color: theme.muted; opacity: 0.8 }
    }

    // ---------------------------------------------------------------- cuadrícula
    Component {
        id: tileDelegate
        Item {
            id: tile
            required property string name
            required property string path
            required property bool dir
            required property real size
            required property real mtime
            required property bool hidden
            required property string icon
            required property string thumb
            required property string desc
            required property string type
            required property bool symlink
            required property bool broken
            required property string origin
            required property int index
            readonly property var modelData: ({ name: name, path: path, dir: dir, size: size,
                mtime: mtime, hidden: hidden, icon: icon, thumb: thumb, desc: desc,
                type: type, symlink: symlink, broken: broken, origin: origin })
            readonly property bool on: (fm.selVersion, fm.isSelected(modelData.path))
            readonly property bool cut: (fm.clipboardVersion, fm.isCut(modelData.path))
            readonly property bool shellScript: !modelData.dir && modelData.name.toLowerCase().endsWith(".sh")
            width: view.cellWidth; height: view.cellHeight
            readonly property bool dragLift: br.draggingPath === modelData.path
            property real folderOpenProgress: 0
            z: dragLift ? 30 : 0
            scale: dragLift ? 1.05 : 1
            rotation: dragLift ? 1.25 : 0
            opacity: dragLift ? 0.94 : cut ? 0.58 : 1
            Behavior on scale { NumberAnimation { duration: 210; easing.type: Easing.OutBack } }
            Behavior on rotation { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
            Behavior on opacity { NumberAnimation { duration: 170; easing.type: Easing.OutCubic } }
            Rectangle {
                anchors.fill: parent; anchors.rightMargin: 14; anchors.bottomMargin: 14
                anchors.topMargin: 5; anchors.leftMargin: 5
                radius: theme.r + 2
                color: theme.alpha(theme.fg, 0.16)
                opacity: tile.dragLift ? 0.9 : 0
                scale: tile.dragLift ? 1 : 0.96
                Behavior on opacity { NumberAnimation { duration: 180 } }
                Behavior on scale { NumberAnimation { duration: 210; easing.type: Easing.OutCubic } }
            }
            Rectangle {
                id: bgTile
                anchors.fill: parent; anchors.rightMargin: 14; anchors.bottomMargin: 14
                radius: theme.r
                color: tile.on ? theme.accentSoft : tma.containsMouse || drop.containsDrag ? theme.alpha(theme.fg, 0.06) : "transparent"
                border.color: drop.containsDrag ? theme.accentStrong : theme.accent
                scale: tile.dragLift ? 1.05 : tile.on ? 0.985 : tma.pressed ? 0.975 : tma.containsMouse ? 1.012 : 1
                border.width: tile.dragLift || tile.on || drop.containsDrag ? 2 : 0
                Behavior on scale { NumberAnimation { duration: 210; easing.type: Easing.OutBack } }
                Behavior on border.width { NumberAnimation { duration: 120 } }
                Behavior on color { ColorAnimation { duration: 150 } }

                // miniatura o ícono
                Item {
                    id: pic
                    x: 10; y: 10; width: parent.width - 20; height: parent.height - 52
                    scale: tma.containsMouse && !tile.dragLift ? 1.035 : 1
                    Behavior on scale { NumberAnimation { duration: 190; easing.type: Easing.OutBack } }
                    Rectangle {
                        anchors.fill: parent; radius: theme.r - 4; color: theme.cardHi; clip: true
                        visible: thumbImg.status === Image.Ready
                        Image {
                            id: thumbImg
                            anchors.fill: parent
                            fillMode: Image.PreserveAspectCrop
                            asynchronous: true; cache: true
                            source: tile.modelData.thumb
                            sourceSize: Qt.size(Math.round(320 * br.zoom), Math.round(240 * br.zoom))
                        }
                    }
                    Image {
                        visible: thumbImg.status !== Image.Ready
                        anchors.centerIn: parent
                        width: Math.min(parent.width, parent.height) * 0.86; height: width
                        source: tile.shellScript
                            ? theme.icon("devcenterx-shell-script,text-x-script")
                            : tile.modelData.dir ? (fm.folderIconsVersion, theme.icon((fm.folderIcon(tile.modelData.path) || ("folder-" + theme.folderColor)) + ",folder")) : theme.icon(tile.modelData.icon)
                        sourceSize: Qt.size(128, 128)
                        asynchronous: true
                        opacity: tile.modelData.dir && drop.containsDrag ? 0 : tile.modelData.hidden ? 0.55 : 1
                        Behavior on opacity { NumberAnimation { duration: 120; easing.type: Easing.OutCubic } }
                    }
                    Image {
                        visible: tile.modelData.dir && thumbImg.status !== Image.Ready
                        anchors.centerIn: parent
                        width: Math.min(parent.width, parent.height) * 0.86
                        height: width
                        source: theme.icon("folder-open")
                        sourceSize: Qt.size(128, 128)
                        asynchronous: true
                        opacity: drop.containsDrag ? 1 : 0
                        scale: drop.containsDrag ? 1.05 : 0.84
                        Behavior on opacity { NumberAnimation { duration: 130; easing.type: Easing.OutCubic } }
                        Behavior on scale { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
                    }
                }
                Rectangle {
                    visible: tile.dragLift && br.selCount > 1
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.rightMargin: 12
                    anchors.topMargin: 12
                    z: 5
                    width: 30
                    height: 26
                    radius: 13
                    color: theme.accentStrong
                    T {
                        anchors.centerIn: parent
                        text: "+" + (br.selCount - 1)
                        font.pixelSize: 11
                        font.weight: Font.Bold
                        color: theme.accentFg
                    }
                }
                // check de seleccionado
                Rectangle {
                    opacity: tile.on ? 1 : 0
                    scale: tile.on ? 1 : 0.62
                    x: 16; y: 16; width: 24; height: 24; radius: 12; color: theme.accentStrong
                    Behavior on opacity { NumberAnimation { duration: 140 } }
                    Behavior on scale { NumberAnimation { duration: 180; easing.type: Easing.OutBack } }
                    Sym { anchors.centerIn: parent; text: "check"; size: 17; color: theme.accentFg }
                }
                // estado de corte
                Rectangle {
                    visible: tile.cut
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.rightMargin: 16
                    anchors.topMargin: 16
                    z: 6
                    width: 25; height: 25; radius: 13
                    color: theme.accentSoft
                    border.width: 1
                    border.color: theme.alpha(theme.accent, 0.28)
                    opacity: tile.cut ? 1 : 0
                    scale: tile.cut ? 1 : 0.82
                    Behavior on opacity { NumberAnimation { duration: 150; easing.type: Easing.OutCubic } }
                    Behavior on scale { NumberAnimation { duration: 180; easing.type: Easing.OutBack } }
                    Sym { anchors.centerIn: parent; text: "content_cut"; size: 14; color: theme.accent }
                }
                // nombre (o campo para renombrar)
                T {
                    visible: br.renaming !== tile.modelData.path
                    x: 8; y: pic.y + pic.height + 6; width: parent.width - 16; height: 34
                    horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignTop
                    wrapMode: Text.WrapAnywhere; maximumLineCount: 2; elide: Text.ElideRight
                    text: tile.modelData.name; font.pixelSize: 13; lineHeight: 0.95
                    font.weight: tile.on ? Font.DemiBold : Font.Normal
                    color: theme.fg
                    opacity: tile.modelData.hidden ? 0.6 : 1
                }
                Loader {
                    active: br.renaming === tile.modelData.path
                    x: 4; y: pic.y + pic.height + 2; width: parent.width - 8; height: 30
                    sourceComponent: renameField
                    onLoaded: {
                        item.entry = tile.modelData;
                        item.focusInput();
                    }
                }
                MouseArea {
                    id: tma
                    anchors.fill: parent
                    // Mientras se renombra, el campo de texto manda: esta área
                    // va encima del editor y le robaba el clic y el foco,
                    // cancelando la edición al intentar colocar el cursor.
                    enabled: br.renaming !== tile.modelData.path
                    hoverEnabled: true
                    acceptedButtons: Qt.LeftButton | Qt.RightButton | Qt.MiddleButton
                    cursorShape: Qt.PointingHandCursor
                    property point p0
                    property bool armed: false
                    property bool dragEligible: false
                    property bool dragReady: false
                    Timer {
                        id: tileDragHold
                        interval: 140
                        repeat: false
                        onTriggered: if (tma.pressed && tma.dragEligible) tma.dragReady = true
                    }
                    onPressed: e => {
                        br.forceActiveFocus();
                        p0 = Qt.point(e.x, e.y);
                        armed = e.button === Qt.LeftButton;
                        const selectionModifier = !!(e.modifiers & (Qt.ControlModifier | Qt.ShiftModifier));
                        dragEligible = e.button === Qt.LeftButton && !selectionModifier;
                        dragReady = false;
                        tileDragHold.stop();
                        if (e.button === Qt.LeftButton && !(e.modifiers & (Qt.ControlModifier | Qt.ShiftModifier))) br.clickSelect(tile.index, 0);
                        if (dragEligible) tileDragHold.restart();
                    }
                    onPositionChanged: e => {
                        if (armed && dragEligible && dragReady && !br.trashMode
                                && Math.abs(e.x - p0.x) + Math.abs(e.y - p0.y) > 22) {
                            armed = false; tileDragHold.stop(); br.startDrag(tile.modelData);
                        }
                    }
                    onReleased: { armed = false; tileDragHold.stop(); dragEligible = false; dragReady = false; }
                    onCanceled: { armed = false; tileDragHold.stop(); dragEligible = false; dragReady = false; }
                    onClicked: e => {
                        if (e.button === Qt.RightButton) {
                            if (!tile.on) br.clickSelect(tile.index, 0);
                            const p = mapToItem(null, e.x, e.y); br.menuAt(tile.modelData, p.x, p.y);
                        } else if (e.button === Qt.MiddleButton && tile.modelData.dir) {
                            br.activate(Object.assign({ newTab: true }, tile.modelData));
                        } else if (tile.on && !(e.modifiers & (Qt.ShiftModifier | Qt.ControlModifier)) && br.selCount > 1) {
                            br.clickSelect(tile.index, 0);
                        } else if (e.modifiers & (Qt.ControlModifier | Qt.ShiftModifier)) {
                            br.clickSelect(tile.index, e.modifiers);
                        }
                    }
                    onDoubleClicked: e => { if (e.button === Qt.LeftButton) br.activate(tile.modelData); }
                }
                Timer {
                    id: hoverOpenTimer
                    interval: 760
                    repeat: false
                    onTriggered: if (drop.containsDrag && tile.modelData.dir && !br.trashMode) br.activate(tile.modelData)
                }
                NumberAnimation {
                    id: hoverOpenProgressAnimation
                    target: tile
                    property: "folderOpenProgress"
                    from: 0; to: 1
                    duration: hoverOpenTimer.interval
                    easing.type: Easing.Linear
                }
                DropArea {
                    id: drop
                    anchors.fill: parent
                    enabled: tile.modelData.dir && !tile.on && !br.trashMode
                    onEntered: {
                        tile.folderOpenProgress = 0;
                        hoverOpenProgressAnimation.restart();
                        hoverOpenTimer.restart();
                    }
                    onExited: {
                        hoverOpenTimer.stop();
                        hoverOpenProgressAnimation.stop();
                        tile.folderOpenProgress = 0;
                    }
                    onDropped: d => {
                        hoverOpenTimer.stop();
                        hoverOpenProgressAnimation.stop();
                        tile.folderOpenProgress = 0;
                        br.handleDrop(d, tile.modelData.path);
                    }
                }
                Rectangle {
                    anchors.fill: parent
                    visible: drop.containsDrag || opacity > 0.01
                    opacity: drop.containsDrag ? 1 : 0
                    scale: drop.containsDrag ? 1 : 0.93
                    radius: theme.r
                    color: theme.alpha(theme.accent, 0.19)
                    border.width: drop.containsDrag ? 2 : 0
                    border.color: theme.accentStrong
                    Behavior on opacity { NumberAnimation { duration: 140; easing.type: Easing.OutCubic } }
                    Behavior on scale { NumberAnimation { duration: 190; easing.type: Easing.OutBack } }
                    Behavior on border.width { NumberAnimation { duration: 130 } }
                    Column {
                        anchors.centerIn: parent
                        spacing: 5
                        Sym { anchors.horizontalCenter: parent.horizontalCenter; text: "drive_file_move"; size: 26; color: theme.accent }
                        T {
                            anchors.horizontalCenter: parent.horizontalCenter
                            text: br.dragging ? "Mover aquí" : "Copiar aquí"
                            font.pixelSize: 12
                            font.weight: Font.DemiBold
                            color: theme.accent
                        }
                    }
                    Rectangle {
                        anchors.horizontalCenter: parent.horizontalCenter
                        anchors.bottom: parent.bottom
                        anchors.bottomMargin: 7
                        width: Math.max(0, parent.width - 32)
                        height: 3
                        radius: 2
                        color: theme.alpha(theme.accent, 0.18)
                        Rectangle {
                            width: parent.width * tile.folderOpenProgress
                            height: parent.height
                            radius: 2
                            color: theme.accentStrong
                        }
                    }
                }
            }
        }
    }

    // ---------------------------------------------------------------- lista con detalles
    readonly property var cols: [0.46, 0.22, 0.2, 0.12]
    Component {
        id: listHeader
        Item {
            width: view.width; height: 36
            Row {
                x: 18; anchors.verticalCenter: parent.verticalCenter
                Repeater {
                    model: [["name", "Nombre"], ["mtime", "Modificado"], ["type", "Tipo"], ["size", "Tamaño"]]
                    Item {
                        required property var modelData
                        required property int index
                        width: (view.width - 36) * br.cols[index]; height: 30
                        Row {
                            anchors.verticalCenter: parent.verticalCenter; spacing: 4
                            T { text: parent.parent.modelData[1]; font.pixelSize: 12; font.weight: Font.Bold; color: fm.prefSortKey === parent.parent.modelData[0] ? theme.accent : theme.muted }
                            Sym { visible: fm.prefSortKey === parent.parent.modelData[0]; text: fm.prefSortAsc ? "arrow_upward" : "arrow_downward"; size: 14; color: theme.accent }
                        }
                        MouseArea {
                            anchors.fill: parent; cursorShape: Qt.PointingHandCursor
                            onClicked: {
                                const k = parent.modelData[0];
                                if (fm.prefSortKey === k) fm.setPref("sortAsc", !fm.prefSortAsc);
                                else { fm.setPref("sortKey", k); fm.setPref("sortAsc", k === "name" || k === "type"); }
                            }
                        }
                    }
                }
            }
            Rectangle { anchors.bottom: parent.bottom; x: 10; width: parent.width - 20; height: 1; color: theme.line }
        }
    }
    Component {
        id: rowDelegate
        Item {
            id: row
            required property string name
            required property string path
            required property bool dir
            required property real size
            required property real mtime
            required property bool hidden
            required property string icon
            required property string thumb
            required property string desc
            required property string type
            required property bool symlink
            required property bool broken
            required property string origin
            required property int index
            readonly property var modelData: ({ name: name, path: path, dir: dir, size: size,
                mtime: mtime, hidden: hidden, icon: icon, thumb: thumb, desc: desc,
                type: type, symlink: symlink, broken: broken, origin: origin })
            readonly property bool on: (fm.selVersion, fm.isSelected(modelData.path))
            readonly property bool cut: (fm.clipboardVersion, fm.isCut(modelData.path))
            readonly property bool shellScript: !modelData.dir && modelData.name.toLowerCase().endsWith(".sh")
            width: view.width; height: view.cellHeight
            readonly property bool dragLift: br.draggingPath === modelData.path
            property real folderOpenProgress: 0
            scale: dragLift ? 0.985 : 1
            opacity: dragLift ? 0.76 : cut ? 0.58 : 1
            Behavior on scale { NumberAnimation { duration: 170; easing.type: Easing.OutCubic } }
            Behavior on opacity { NumberAnimation { duration: 150; easing.type: Easing.OutCubic } }
            Rectangle {
                anchors.fill: parent; anchors.leftMargin: 8; anchors.rightMargin: 8; anchors.topMargin: 1; anchors.bottomMargin: 1
                radius: 8
                color: row.on ? theme.accentSoft : rma.containsMouse || rdrop.containsDrag ? theme.alpha(theme.fg, 0.05) : "transparent"
                scale: rdrop.containsDrag ? 1.008 : rma.pressed ? 0.994 : 1
                Behavior on scale { NumberAnimation { duration: 150; easing.type: Easing.OutCubic } }
                border.width: row.on || rdrop.containsDrag ? 1 : 0
                border.color: rdrop.containsDrag ? theme.accentStrong : theme.alpha(theme.accent, 0.6)
                Behavior on color { ColorAnimation { duration: 150 } }
                Behavior on border.width { NumberAnimation { duration: 120 } }
                Image {
                    x: 10; anchors.verticalCenter: parent.verticalCenter; width: 26; height: 26
                    source: row.shellScript ? theme.icon("devcenterx-shell-script,text-x-script")
                        : row.modelData.dir ? (fm.folderIconsVersion, theme.icon((fm.folderIcon(row.modelData.path) || ("folder-" + theme.folderColor)) + ",folder")) : theme.icon(row.modelData.icon)
                    sourceSize: Qt.size(52, 52); asynchronous: true
                    opacity: row.modelData.dir && rdrop.containsDrag ? 0 : row.modelData.hidden ? 0.55 : 1
                    Behavior on opacity { NumberAnimation { duration: 120; easing.type: Easing.OutCubic } }
                }
                Image {
                    x: 10; anchors.verticalCenter: parent.verticalCenter
                    width: 26; height: 26
                    source: theme.icon("folder-open")
                    sourceSize: Qt.size(52, 52); asynchronous: true
                    opacity: row.modelData.dir && rdrop.containsDrag ? 1 : 0
                    scale: rdrop.containsDrag ? 1.05 : 0.84
                    Behavior on opacity { NumberAnimation { duration: 130; easing.type: Easing.OutCubic } }
                    Behavior on scale { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
                }
                Rectangle {
                    opacity: row.on ? 1 : 0
                    scale: row.on ? 1 : 0.6
                    x: 27; anchors.verticalCenter: parent.verticalCenter
                    width: 16; height: 16; radius: 8; color: theme.accentStrong
                    Behavior on opacity { NumberAnimation { duration: 140 } }
                    Behavior on scale { NumberAnimation { duration: 180; easing.type: Easing.OutBack } }
                    Sym { anchors.centerIn: parent; text: "check"; size: 12; color: theme.accentFg }
                }
                readonly property real w: view.width - 36
                T {
                    visible: br.renaming !== row.modelData.path
                    x: 46; width: Math.max(0, parent.w * br.cols[0] - (row.cut ? 68 : 40)); anchors.verticalCenter: parent.verticalCenter
                    text: row.modelData.name
                    font.weight: row.on ? Font.DemiBold : Font.Normal
                    color: theme.fg
                }
                Loader {
                    active: br.renaming === row.modelData.path
                    x: 42; width: Math.max(0, parent.w * br.cols[0] - (row.cut ? 68 : 40)); height: 30; anchors.verticalCenter: parent.verticalCenter
                    sourceComponent: renameField
                    onLoaded: {
                        item.entry = row.modelData;
                        item.focusInput();
                    }
                }
                Rectangle {
                    visible: row.cut
                    x: 46 + parent.w * br.cols[0] - 25
                    anchors.verticalCenter: parent.verticalCenter
                    width: 21; height: 21; radius: 11
                    color: theme.accentSoft
                    border.width: 1
                    border.color: theme.alpha(theme.accent, 0.28)
                    Sym { anchors.centerIn: parent; text: "content_cut"; size: 13; color: theme.accent }
                }
                T { x: 10 + parent.w * br.cols[0]; width: parent.w * br.cols[1]; anchors.verticalCenter: parent.verticalCenter; text: br.trashMode ? (row.modelData.origin || "") : fm.dateText(row.modelData.mtime); color: theme.muted; font.pixelSize: 13 }
                T {
                    x: 10 + parent.w * (br.cols[0] + br.cols[1]); width: parent.w * br.cols[2]
                    anchors.verticalCenter: parent.verticalCenter
                    text: row.modelData.desc
                    color: theme.muted
                    font.pixelSize: 13
                }
                T { x: 10 + parent.w * (br.cols[0] + br.cols[1] + br.cols[2]); width: parent.w * br.cols[3]; anchors.verticalCenter: parent.verticalCenter; text: row.modelData.dir ? "" : fm.sizeText(row.modelData.size); color: theme.muted; font.pixelSize: 13 }
                MouseArea {
                    id: rma
                    anchors.fill: parent
                    enabled: br.renaming !== row.modelData.path
                    hoverEnabled: true
                    acceptedButtons: Qt.LeftButton | Qt.RightButton | Qt.MiddleButton
                    property point p0
                    property bool armed: false
                    property bool dragEligible: false
                    property bool dragReady: false
                    Timer {
                        id: rowDragHold
                        interval: 140
                        repeat: false
                        onTriggered: if (rma.pressed && rma.dragEligible) rma.dragReady = true
                    }
                    onPressed: e => {
                        br.forceActiveFocus();
                        p0 = Qt.point(e.x, e.y);
                        armed = e.button === Qt.LeftButton;
                        const selectionModifier = !!(e.modifiers & (Qt.ControlModifier | Qt.ShiftModifier));
                        dragEligible = e.button === Qt.LeftButton && !selectionModifier;
                        dragReady = false;
                        rowDragHold.stop();
                        if (e.button === Qt.LeftButton && !(e.modifiers & (Qt.ControlModifier | Qt.ShiftModifier))) br.clickSelect(row.index, 0);
                        if (dragEligible) rowDragHold.restart();
                    }
                    onPositionChanged: e => {
                        if (armed && dragEligible && dragReady && !br.trashMode
                                && Math.abs(e.x - p0.x) + Math.abs(e.y - p0.y) > 22) {
                            armed = false; rowDragHold.stop(); br.startDrag(row.modelData);
                        }
                    }
                    onReleased: { armed = false; rowDragHold.stop(); dragEligible = false; dragReady = false; }
                    onCanceled: { armed = false; rowDragHold.stop(); dragEligible = false; dragReady = false; }
                    onClicked: e => {
                        if (e.button === Qt.RightButton) {
                            if (!row.on) br.clickSelect(row.index, 0);
                            const p = mapToItem(null, e.x, e.y); br.menuAt(row.modelData, p.x, p.y);
                        } else if (e.button === Qt.MiddleButton && row.modelData.dir) {
                            br.activate(Object.assign({ newTab: true }, row.modelData));
                        } else if (row.on && !(e.modifiers & (Qt.ShiftModifier | Qt.ControlModifier)) && br.selCount > 1) {
                            br.clickSelect(row.index, 0);
                        } else if (e.modifiers & (Qt.ControlModifier | Qt.ShiftModifier)) {
                            br.clickSelect(row.index, e.modifiers);
                        }
                    }
                    onDoubleClicked: e => { if (e.button === Qt.LeftButton) br.activate(row.modelData); }
                }
                Timer {
                    id: rowHoverOpenTimer
                    interval: 760
                    repeat: false
                    onTriggered: if (rdrop.containsDrag && row.modelData.dir && !br.trashMode) br.activate(row.modelData)
                }
                NumberAnimation {
                    id: rowHoverOpenProgress
                    target: row
                    property: "folderOpenProgress"
                    from: 0; to: 1
                    duration: rowHoverOpenTimer.interval
                    easing.type: Easing.Linear
                }
                DropArea {
                    id: rdrop
                    anchors.fill: parent
                    enabled: row.modelData.dir && !row.on && !br.trashMode
                    onEntered: {
                        row.folderOpenProgress = 0;
                        rowHoverOpenProgress.restart();
                        rowHoverOpenTimer.restart();
                    }
                    onExited: {
                        rowHoverOpenTimer.stop();
                        rowHoverOpenProgress.stop();
                        row.folderOpenProgress = 0;
                    }
                    onDropped: d => {
                        rowHoverOpenTimer.stop();
                        rowHoverOpenProgress.stop();
                        row.folderOpenProgress = 0;
                        br.handleDrop(d, row.modelData.path);
                    }
                }
                Rectangle {
                    anchors.fill: parent
                    visible: rdrop.containsDrag || opacity > 0.01
                    opacity: rdrop.containsDrag ? 1 : 0
                    scale: rdrop.containsDrag ? 1 : 0.985
                    radius: 8
                    color: theme.alpha(theme.accent, 0.16)
                    border.width: rdrop.containsDrag ? 2 : 0
                    border.color: theme.accentStrong
                    Behavior on opacity { NumberAnimation { duration: 140; easing.type: Easing.OutCubic } }
                    Behavior on scale { NumberAnimation { duration: 170; easing.type: Easing.OutCubic } }
                    Behavior on border.width { NumberAnimation { duration: 120 } }
                    Row {
                        anchors.centerIn: parent
                        spacing: 7
                        Sym { text: "drive_file_move"; size: 18; color: theme.accent }
                        T {
                            text: br.dragging ? "Mover aquí" : "Copiar aquí"
                            font.pixelSize: 11
                            font.weight: Font.DemiBold
                            color: theme.accent
                        }
                    }
                    Rectangle {
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.bottom: parent.bottom
                        height: 2
                        radius: 1
                        color: theme.alpha(theme.accent, 0.18)
                        Rectangle {
                            width: parent.width * row.folderOpenProgress
                            height: parent.height
                            radius: 1
                            color: theme.accentStrong
                        }
                    }
                }
            }
        }
    }

    // campo para renombrar: selecciona el nombre sin la extensión, como Windows
    Component {
        id: renameField
        Rectangle {
            id: renameEditor
            property var entry
            function focusInput() {
                const target = renameEditor.entry ? renameEditor.entry.path : "";
                Qt.callLater(function() {
                    if (!target || br.renaming !== target) return;
                    ti.prepare();
                    // Segundo ciclo: asegura el foco después de que el Loader y el GridView se acomoden.
                    Qt.callLater(function() {
                        if (renameEditor.entry && br.renaming === target) {
                            ti.forceActiveFocus();
                            const dot = !renameEditor.entry.dir ? ti.text.lastIndexOf(".") : -1;
                            ti.select(0, dot > 0 ? dot : ti.text.length);
                        }
                    });
                });
            }
            opacity: 0
            scale: 0.96
            ParallelAnimation {
                id: renameEditorEnter
                NumberAnimation { target: renameEditor; property: "opacity"; from: 0; to: 1; duration: 120; easing.type: Easing.OutCubic }
                NumberAnimation { target: renameEditor; property: "scale"; from: 0.96; to: 1; duration: 170; easing.type: Easing.OutCubic }
            }
            Component.onCompleted: renameEditorEnter.start()
            radius: 6; color: theme.bg
            border.width: 2; border.color: br.renameError ? theme.danger : theme.accent
            TextInput {
                id: ti
                anchors.fill: parent; anchors.leftMargin: 6; anchors.rightMargin: 6
                verticalAlignment: TextInput.AlignVCenter
                horizontalAlignment: br.listMode ? TextInput.AlignLeft : TextInput.AlignHCenter
                font.family: theme.font; font.pixelSize: 13; color: theme.fg
                selectionColor: theme.accentStrong; selectedTextColor: theme.accentFg
                clip: true
                // el archivo llega después de crear el campo (Loader.onLoaded): se prepara ahí
                function prepare() {
                    if (!parent.entry) return;
                    text = (br.renameDraftPath === parent.entry.path && br.renameDraft !== "")
                        ? br.renameDraft : parent.entry.name;
                    forceActiveFocus();
                    const dot = !parent.entry.dir ? text.lastIndexOf(".") : -1;
                    select(0, dot > 0 ? dot : text.length);
                }
                function commit() {
                    if (!parent.entry) return;
                    if (!br.finishRename(parent.entry.path, text)) {
                        // Error (duplicado, sin permiso…): el editor sigue
                        // abierto y recupera el foco para corregir el nombre.
                        Qt.callLater(function() {
                            if (ti.parent.entry && br.renaming === ti.parent.entry.path) {
                                ti.forceActiveFocus();
                                ti.selectAll();
                            }
                        });
                    }
                }
                Connections { target: ti.parent; function onEntryChanged() { ti.prepare(); } }
                Component.onCompleted: prepare()
                selectByMouse: true
                onTextChanged: {
                    if (parent.entry && br.renaming === parent.entry.path) {
                        br.renameDraft = text;
                        br.renameDraftPath = parent.entry.path;
                        if (br.renameError !== "") br.renameError = "";
                    }
                }
                onAccepted: commit()
                Keys.onEscapePressed: { br.cancelRename(); br.forceActiveFocus(); }
                onActiveFocusChanged: if (!activeFocus && parent.entry && br.renaming === parent.entry.path) commit()
            }
            Rectangle {
                visible: br.renameError !== ""
                anchors.top: parent.bottom; anchors.topMargin: 4
                width: Math.min(et.implicitWidth + 16, 300); height: et.implicitHeight + 10; radius: 6; color: theme.danger; z: 10
                T { id: et; anchors.centerIn: parent; width: Math.min(implicitWidth, 284); wrapMode: Text.Wrap; horizontalAlignment: Text.AlignHCenter; text: br.renameError; font.pixelSize: 12; color: "white" }
            }
        }
    }

    // ---------------------------------------------------------------- teclado (flechas y Enter)
    focus: true
    Keys.onLeftPressed: e => move(-1, 0, e.modifiers)
    Keys.onRightPressed: e => move(1, 0, e.modifiers)
    Keys.onUpPressed: e => move(0, -1, e.modifiers)
    Keys.onDownPressed: e => move(0, 1, e.modifiers)
    function openSelected() {
        const sum = fm.selectionSummary();
        if (sum.count === 1 && sum.one) br.activate(sum.one);
        else if (sum.count > 1) fm.openSelectionFiles();
    }
    Keys.onReturnPressed: openSelected()
    Keys.onEnterPressed: openSelected()
}
