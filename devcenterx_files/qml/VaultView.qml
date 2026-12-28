import QtQuick

Item {
    id: root
    property var designTheme
    property var vaults: []
    property string currentPath: ""
    property bool available: false
    property bool busy: false
    property string message: ""

    signal createRequested(string name, string password, string confirmation)
    signal unlockRequested(string vaultId, string password)
    signal lockRequested(string vaultId)
    signal protectRequested(string path, string password, string confirmation)
    signal openRequested(string path)

    readonly property bool textEditing: nameInput.activeFocus || passwordInput.activeFocus || confirmInput.activeFocus
    property bool dialogOpen: false
    property string dialogMode: "create"
    property string dialogVaultId: ""
    property string dialogPath: ""
    property string dialogName: "Cofre principal"
    property bool revealPassword: false
    property bool showSecurityInfo: false

    readonly property bool narrow: width < 560
    readonly property bool compact: width < 850
    readonly property int pageMargin: narrow ? 16 : compact ? 22 : 28
    readonly property int gap: narrow ? 10 : 14
    readonly property int statColumns: width >= 960 ? 3 : width >= 600 ? 2 : 1
    readonly property real statWidth: (body.width - gap * (statColumns - 1)) / statColumns
    readonly property int vaultColumns: width >= 1040 && vaults.length > 1 ? 2 : 1
    readonly property real vaultCardWidth: (body.width - gap * (vaultColumns - 1)) / vaultColumns
    readonly property int unlockedCount: vaults.filter(v => v.mounted).length
    readonly property int lockedCount: Math.max(0, vaults.length - unlockedCount)
    readonly property bool hasMainVault: vaults.some(v => v.kind === "main")
    readonly property bool canProtectCurrent: currentPath !== "" &&
        currentPath.indexOf("devcenterx:") !== 0 &&
        !vaults.some(v => currentPath === v.mount || currentPath.indexOf(v.mount + "/") === 0)
    readonly property int passwordScore: passwordInput.text.length >= 20 ? 4 :
        passwordInput.text.length >= 16 ? 3 : passwordInput.text.length >= 12 ? 2 :
        passwordInput.text.length >= 8 ? 1 : 0
    readonly property bool passwordsMatch: confirmInput.text === passwordInput.text

    function showCreate() {
        dialogMode = "create";
        dialogVaultId = "";
        dialogPath = "";
        dialogName = "Cofre principal";
        passwordInput.text = "";
        confirmInput.text = "";
        revealPassword = false;
        dialogOpen = true;
    }
    function showUnlock(id) {
        dialogMode = "unlock";
        dialogVaultId = id;
        const selectedVault = vaults.find(v => v.id === id);
        dialogName = selectedVault ? selectedVault.name : "Tu cofre";
        dialogPath = "";
        passwordInput.text = "";
        confirmInput.text = "";
        revealPassword = false;
        dialogOpen = true;
    }
    function showProtect(path) {
        dialogMode = "protect";
        dialogVaultId = "";
        dialogPath = path;
        passwordInput.text = "";
        confirmInput.text = "";
        revealPassword = false;
        dialogOpen = true;
    }
    function submitDialog() {
        if (busy || !passwordInput.text) return;
        if (dialogMode !== "unlock") {
            if (passwordInput.text.length < 12 || !passwordsMatch) return;
            if (dialogMode === "create" && !dialogName.trim()) return;
        }
        const secret = passwordInput.text;
        const confirmation = confirmInput.text;
        const name = dialogName.trim();
        passwordInput.text = "";
        confirmInput.text = "";
        dialogOpen = false;
        if (dialogMode === "create")
            createRequested(name, secret, confirmation);
        else if (dialogMode === "unlock")
            unlockRequested(dialogVaultId, secret);
        else
            protectRequested(dialogPath, secret, confirmation);
    }
    function strengthText() {
        if (passwordInput.text.length < 8) return "Muy corta";
        if (passwordInput.text.length < 12) return "Aún no alcanza el mínimo";
        if (passwordInput.text.length < 16) return "Longitud mínima aceptada";
        if (passwordInput.text.length < 20) return "Buena longitud";
        return "Longitud amplia";
    }
    function strengthColor(index) {
        if (index >= passwordScore) return designTheme.line;
        return passwordScore >= 3 ? "#4CCB91" : "#DDA45A";
    }

    onDialogOpenChanged: {
        if (!dialogOpen) {
            passwordInput.text = "";
            confirmInput.text = "";
            revealPassword = false;
        } else {
            Qt.callLater(function() {
                if (dialogOpen) {
                    if (dialogMode === "create" && nameInput) nameInput.forceActiveFocus();
                    else if (passwordInput) passwordInput.forceActiveFocus();
                }
            });
        }
    }

    Flickable {
        id: page
        anchors.fill: parent
        contentWidth: width
        contentHeight: body.implicitHeight + 48
        clip: true
        boundsBehavior: Flickable.StopAtBounds

        Column {
            id: body
            x: root.pageMargin
            y: 22
            width: page.width - root.pageMargin * 2
            spacing: 16

            Rectangle {
                id: hero
                width: parent.width
                height: heroLayout.implicitHeight + 44
                radius: 24
                clip: true
                color: designTheme.card
                border.width: 1
                border.color: designTheme.alpha(designTheme.accent, 0.24)

                Rectangle {
                    width: 310
                    height: 310
                    radius: 155
                    x: hero.width - 260
                    y: -178
                    color: designTheme.alpha(designTheme.accent, 0.065)
                }
                Rectangle {
                    width: 210
                    height: 210
                    radius: 105
                    x: hero.width - 205
                    y: 44
                    color: designTheme.alpha(designTheme.accentStrong, 0.07)
                    border.width: 1
                    border.color: designTheme.alpha(designTheme.accent, 0.12)
                }

                Row {
                    id: heroLayout
                    x: 24
                    y: 22
                    width: parent.width - 48
                    spacing: 18

                    Column {
                        id: heroCopy
                        width: root.compact ? heroLayout.width : heroLayout.width - 270
                        spacing: 10

                        Rectangle {
                            width: securityTag.implicitWidth + 18
                            height: 26
                            radius: 13
                            color: designTheme.accentSoft
                            Row {
                                id: securityTag
                                anchors.centerIn: parent
                                spacing: 6
                                Sym { text: "verified_user"; size: 15; color: designTheme.accent }
                                T { text: "PRIVACIDAD LOCAL"; font.pixelSize: 10; font.weight: Font.Bold; color: designTheme.accent }
                            }
                        }
                        T {
                            width: parent.width
                            text: "Tu espacio privado"
                            font.pixelSize: root.narrow ? 25 : 30
                            font.weight: Font.Bold
                        }
                        T {
                            width: parent.width
                            text: "Guarda tus archivos en un volumen cifrado. El contenido solo queda accesible mientras el cofre está desbloqueado."
                            color: designTheme.muted
                            font.pixelSize: 13
                            wrapMode: Text.WordWrap
                            lineHeight: 1.22
                        }
                        Row {
                            width: parent.width
                            spacing: 8
                            Btn {
                                visible: !root.hasMainVault
                                label: "Crear cofre principal"
                                icon: "add_moderator"
                                primary: true
                                enabled_: root.available && !root.busy
                                onClicked: root.showCreate()
                            }
                            Btn {
                                visible: root.canProtectCurrent && root.available && root.hasMainVault
                                label: "Proteger carpeta abierta"
                                icon: "shield_lock"
                                enabled_: !root.busy
                                onClicked: root.showProtect(root.currentPath)
                            }
                            Btn {
                                label: root.showSecurityInfo ? "Ocultar detalles" : "Cómo funciona"
                                icon: "info"
                                flat: true
                                onClicked: root.showSecurityInfo = !root.showSecurityInfo
                            }
                        }
                    }

                    Rectangle {
                        id: heroVisual
                        visible: !root.compact
                        width: 252
                        height: 154
                        radius: 20
                        color: designTheme.alpha(designTheme.bg, 0.62)
                        border.width: 1
                        border.color: designTheme.alpha(designTheme.accent, 0.22)

                        Rectangle {
                            anchors.centerIn: parent
                            width: 82
                            height: 82
                            radius: 25
                            color: designTheme.accentSoft
                            border.width: 1
                            border.color: designTheme.alpha(designTheme.accent, 0.25)
                            Sym {
                                anchors.centerIn: parent
                                text: "shield_lock"
                                size: 42
                                fill: 1
                                color: designTheme.accent
                            }
                        }
                        Rectangle {
                            x: 16; y: 16
                            width: 9; height: 9; radius: 5
                            color: "#4CCB91"
                        }
                        Column {
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.bottom: parent.bottom
                            anchors.margins: 13
                            spacing: 2
                            T {
                                width: parent.width
                                text: "XChaCha20-Poly1305"
                                font.pixelSize: 11
                                font.weight: Font.Bold
                                horizontalAlignment: Text.AlignHCenter
                            }
                            T {
                                width: parent.width
                                text: "Cifrado autenticado"
                                font.pixelSize: 10
                                color: designTheme.muted
                                horizontalAlignment: Text.AlignHCenter
                            }
                        }
                    }
                }
            }

            Flow {
                width: parent.width
                spacing: root.gap
                Repeater {
                    model: [
                        { icon: "inventory_2", title: "Cofres registrados", value: String(root.vaults.length), foot: "En este equipo" },
                        { icon: "lock_open", title: "Desbloqueados", value: String(root.unlockedCount), foot: "Montajes activos" },
                        { icon: "lock", title: "Bloqueados", value: String(root.lockedCount), foot: "Cerrados ahora" }
                    ]
                    delegate: Rectangle {
                        required property var modelData
                        width: root.statWidth
                        height: 82
                        radius: 16
                        color: designTheme.side
                        border.width: 1
                        border.color: designTheme.line
                        Row {
                            anchors.fill: parent
                            anchors.margins: 13
                            spacing: 11
                            Rectangle {
                                width: 38; height: 38; radius: 12
                                anchors.verticalCenter: parent.verticalCenter
                                color: designTheme.accentSoft
                                Sym {
                                    anchors.centerIn: parent
                                    text: modelData.icon
                                    color: designTheme.accent
                                    size: 20
                                }
                            }
                            Column {
                                anchors.verticalCenter: parent.verticalCenter
                                width: parent.width - 49
                                spacing: 2
                                Row {
                                    width: parent.width
                                    spacing: 6
                                    T {
                                        text: modelData.value
                                        font.pixelSize: 21
                                        font.weight: Font.Bold
                                        color: designTheme.fg
                                    }
                                    T {
                                        anchors.verticalCenter: parent.verticalCenter
                                        width: parent.width - 34
                                        text: modelData.title
                                        font.pixelSize: 11
                                        color: designTheme.muted
                                        elide: Text.ElideRight
                                    }
                                }
                                T { text: modelData.foot; color: designTheme.muted; font.pixelSize: 10 }
                            }
                        }
                    }
                }
            }

            Rectangle {
                visible: !available
                width: parent.width
                radius: 16
                color: designTheme.alpha("#DDA45A", 0.09)
                border.width: 1
                border.color: designTheme.alpha("#DDA45A", 0.34)
                height: unavailableContent.implicitHeight + 28
                Column {
                    id: unavailableContent
                    x: 16; y: 14
                    width: parent.width - 32
                    spacing: 5
                    Row {
                        width: parent.width
                        spacing: 8
                        Sym { text: "warning_amber"; color: "#DDA45A"; size: 20 }
                        T { text: "Motor de cifrado no disponible"; font.pixelSize: 14; font.weight: Font.DemiBold }
                    }
                    T {
                        width: parent.width
                        text: "Hace falta gocryptfs, FUSE y fusermount3. Los cofres existentes no se eliminan ni se modifican por esta ausencia."
                        color: designTheme.muted
                        font.pixelSize: 12
                        wrapMode: Text.WordWrap
                    }
                }
            }

            Rectangle {
                visible: root.showSecurityInfo
                width: parent.width
                radius: 16
                color: designTheme.side
                border.width: 1
                border.color: designTheme.line
                height: securityContent.implicitHeight + 28
                Column {
                    id: securityContent
                    x: 16; y: 14
                    width: parent.width - 32
                    spacing: 11
                    T { text: "Cómo protege tus archivos"; font.pixelSize: 15; font.weight: Font.DemiBold }
                    Flow {
                        width: parent.width
                        spacing: 12
                        Repeater {
                            model: [
                                { icon: "encrypted", title: "Contenido cifrado", detail: "Los archivos se cifran al escribirse en el montaje." },
                                { icon: "drive_file_rename_outline", title: "Nombres protegidos", detail: "Los nombres también se guardan cifrados." },
                                { icon: "key", title: "Contraseña", detail: "Se entrega al motor mediante un descriptor temporal." }
                            ]
                            delegate: Row {
                                required property var modelData
                                width: root.compact ? parent.width : (parent.width - 24) / 3
                                spacing: 8
                                Sym { text: modelData.icon; color: designTheme.accent; size: 19 }
                                Column {
                                    width: parent.width - 30
                                    spacing: 2
                                    T { width: parent.width; text: modelData.title; font.pixelSize: 12; font.weight: Font.DemiBold }
                                    T { width: parent.width; text: modelData.detail; color: designTheme.muted; font.pixelSize: 10; wrapMode: Text.WordWrap }
                                }
                            }
                        }
                    }
                }
            }

            Row {
                width: parent.width
                spacing: 10
                T {
                    text: "Tus cofres"
                    font.pixelSize: 17
                    font.weight: Font.Bold
                    anchors.verticalCenter: parent.verticalCenter
                }
                Rectangle {
                    anchors.verticalCenter: parent.verticalCenter
                    width: countText.implicitWidth + 14
                    height: 22
                    radius: 11
                    color: designTheme.accentSoft
                    T {
                        id: countText
                        anchors.centerIn: parent
                        text: String(root.vaults.length)
                        color: designTheme.accent
                        font.pixelSize: 10
                        font.weight: Font.Bold
                    }
                }
                Item { width: Math.max(0, parent.width - 116); height: 1 }
            }

            Rectangle {
                visible: root.vaults.length === 0 && root.available
                width: parent.width
                height: emptyContent.implicitHeight + 34
                radius: 20
                color: designTheme.side
                border.width: 1
                border.color: designTheme.line
                Column {
                    id: emptyContent
                    anchors.horizontalCenter: parent.horizontalCenter
                    width: Math.min(parent.width - 36, 520)
                    y: 23
                    spacing: 9
                    Rectangle {
                        anchors.horizontalCenter: parent.horizontalCenter
                        width: 64; height: 64; radius: 21
                        color: designTheme.accentSoft
                        Sym {
                            anchors.centerIn: parent
                            text: "lock_person"
                            size: 34
                            color: designTheme.accent
                        }
                    }
                    T {
                        width: parent.width
                        text: "Tu primer cofre te espera"
                        font.pixelSize: 18
                        font.weight: Font.Bold
                        horizontalAlignment: Text.AlignHCenter
                    }
                    T {
                        width: parent.width
                        text: "Crea un espacio cifrado con una contraseña única. Al desbloquearlo aparecerá como una carpeta normal; al bloquearlo, su contenido volverá a quedar fuera de alcance."
                        color: designTheme.muted
                        font.pixelSize: 12
                        wrapMode: Text.WordWrap
                        horizontalAlignment: Text.AlignHCenter
                    }
                    Btn {
                        anchors.horizontalCenter: parent.horizontalCenter
                        label: "Configurar mi cofre"
                        icon: "shield_lock"
                        primary: true
                        enabled_: !root.busy
                        onClicked: root.showCreate()
                    }
                }
            }

            Flow {
                width: parent.width
                spacing: root.gap
                Repeater {
                    model: root.vaults
                    delegate: Rectangle {
                        required property var modelData
                        width: root.vaultCardWidth
                        height: vaultCardContent.implicitHeight + 30
                        radius: 18
                        color: designTheme.card
                        border.width: 1
                        border.color: modelData.mounted ?
                            designTheme.alpha("#4CCB91", 0.35) : designTheme.line

                        Column {
                            id: vaultCardContent
                            x: 16; y: 15
                            width: parent.width - 32
                            spacing: 10

                            Row {
                                width: parent.width
                                spacing: 10
                                Rectangle {
                                    width: 42; height: 42; radius: 14
                                    color: modelData.mounted ?
                                        designTheme.alpha("#4CCB91", 0.13) : designTheme.accentSoft
                                    Sym {
                                        anchors.centerIn: parent
                                        text: modelData.mounted ? "lock_open" : "lock"
                                        size: 22
                                        fill: 1
                                        color: modelData.mounted ? "#4CCB91" : designTheme.accent
                                    }
                                }
                                Column {
                                    width: parent.width - 142
                                    anchors.verticalCenter: parent.verticalCenter
                                    spacing: 2
                                    T {
                                        width: parent.width
                                        text: modelData.name
                                        font.pixelSize: 15
                                        font.weight: Font.Bold
                                    }
                                    T {
                                        width: parent.width
                                        text: modelData.kind === "main" ? "Cofre principal" : "Carpeta protegida"
                                        color: designTheme.muted
                                        font.pixelSize: 10
                                    }
                                }
                                Rectangle {
                                    anchors.verticalCenter: parent.verticalCenter
                                    width: stateText.implicitWidth + 16
                                    height: 24
                                    radius: 12
                                    color: modelData.mounted ?
                                        designTheme.alpha("#4CCB91", 0.14) :
                                        designTheme.alpha(designTheme.fg, 0.055)
                                    T {
                                        id: stateText
                                        anchors.centerIn: parent
                                        text: modelData.mounted ? "ABIERTO" : "BLOQUEADO"
                                        color: modelData.mounted ? "#4CCB91" : designTheme.muted
                                        font.pixelSize: 9
                                        font.weight: Font.Bold
                                    }
                                }
                            }

                            Rectangle {
                                width: parent.width
                                height: 1
                                color: designTheme.line
                            }

                            T {
                                text: "PUNTO DE ACCESO"
                                color: designTheme.muted
                                font.pixelSize: 9
                                font.weight: Font.Bold
                            }
                            Rectangle {
                                width: parent.width
                                height: 38
                                radius: 10
                                color: designTheme.alpha(designTheme.fg, 0.045)
                                Row {
                                    anchors.fill: parent
                                    anchors.leftMargin: 10
                                    anchors.rightMargin: 10
                                    spacing: 7
                                    Sym {
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: "folder"
                                        color: designTheme.muted
                                        size: 16
                                    }
                                    T {
                                        width: parent.width - 25
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: modelData.mount
                                        color: designTheme.muted
                                        font.pixelSize: 10
                                        elide: Text.ElideMiddle
                                    }
                                }
                            }

                            Row {
                                width: parent.width
                                spacing: 8
                                Btn {
                                    visible: modelData.mounted
                                    label: "Abrir carpeta"
                                    icon: "folder_open"
                                    primary: true
                                    enabled_: !root.busy
                                    onClicked: root.openRequested(modelData.mount)
                                }
                                Btn {
                                    visible: modelData.mounted
                                    label: "Bloquear"
                                    icon: "lock"
                                    enabled_: !root.busy
                                    onClicked: root.lockRequested(modelData.id)
                                }
                                Btn {
                                    visible: !modelData.mounted
                                    label: "Desbloquear"
                                    icon: "lock_open"
                                    primary: true
                                    enabled_: !root.busy && root.available
                                    onClicked: root.showUnlock(modelData.id)
                                }
                            }
                        }
                    }
                }
            }

            Rectangle {
                visible: root.canProtectCurrent
                width: parent.width
                radius: 18
                color: designTheme.side
                border.width: 1
                border.color: designTheme.line
                height: protectContent.implicitHeight + 30
                Column {
                    id: protectContent
                    x: 16; y: 15
                    width: parent.width - 32
                    spacing: 9
                    Row {
                        width: parent.width
                        spacing: 9
                        Rectangle {
                            width: 38; height: 38; radius: 12
                            color: designTheme.accentSoft
                            Sym { anchors.centerIn: parent; text: "shield_lock"; size: 21; color: designTheme.accent }
                        }
                        Column {
                            width: parent.width - 50
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 2
                            T { text: "Proteger la carpeta que estabas usando"; font.pixelSize: 14; font.weight: Font.DemiBold }
                            T { text: "Convertirla en una ruta cifrada"; color: designTheme.muted; font.pixelSize: 10 }
                        }
                    }
                    T {
                        width: parent.width
                        text: "El contenido se copiará al volumen cifrado y se verificará antes de retirar el original. Durante la conversión se conserva una copia temporal de recuperación."
                        color: designTheme.muted
                        font.pixelSize: 11
                        wrapMode: Text.WordWrap
                    }
                    Rectangle {
                        width: parent.width
                        height: 38
                        radius: 10
                        color: designTheme.alpha(designTheme.fg, 0.045)
                        T {
                            anchors.fill: parent
                            anchors.leftMargin: 10
                            anchors.rightMargin: 10
                            verticalAlignment: Text.AlignVCenter
                            text: root.currentPath
                            color: designTheme.muted
                            font.pixelSize: 10
                            elide: Text.ElideMiddle
                        }
                    }
                    Btn {
                        label: "Cifrar esta carpeta"
                        icon: "shield_lock"
                        primary: true
                        enabled_: !root.busy && root.available
                        onClicked: root.showProtect(root.currentPath)
                    }
                }
            }

            Rectangle {
                visible: root.busy || root.message !== ""
                width: parent.width
                radius: 14
                color: root.busy ? designTheme.accentSoft : designTheme.side
                border.width: 1
                border.color: root.busy ? designTheme.alpha(designTheme.accent, 0.32) : designTheme.line
                height: operationContent.implicitHeight + 24
                Column {
                    id: operationContent
                    x: 14; y: 12
                    width: parent.width - 28
                    spacing: 8
                    Row {
                        width: parent.width
                        spacing: 8
                        Sym {
                            text: root.busy ? "sync" : "info"
                            color: root.busy ? designTheme.accent : designTheme.muted
                            size: 18
                            SequentialAnimation on rotation {
                                running: root.busy
                                loops: Animation.Infinite
                                NumberAnimation { from: 0; to: 360; duration: 1200 }
                            }
                        }
                        T {
                            width: parent.width - 28
                            text: root.message || "Trabajando con el cofre…"
                            color: designTheme.fg
                            font.pixelSize: 12
                            wrapMode: Text.WordWrap
                        }
                    }
                    Rectangle {
                        visible: root.busy
                        width: parent.width
                        height: 4
                        radius: 2
                        color: designTheme.alpha(designTheme.fg, 0.10)
                        clip: true
                        Rectangle {
                            width: parent.width * 0.28
                            height: parent.height
                            radius: 2
                            color: designTheme.accentStrong
                            SequentialAnimation on x {
                                running: root.busy
                                loops: Animation.Infinite
                                NumberAnimation { from: -width; to: parent.width; duration: 1450; easing.type: Easing.InOutCubic }
                            }
                        }
                    }
                }
            }

            Rectangle {
                width: parent.width
                radius: 14
                color: designTheme.alpha("#DDA45A", 0.075)
                border.width: 1
                border.color: designTheme.alpha("#DDA45A", 0.22)
                height: cautionContent.implicitHeight + 24
                Column {
                    id: cautionContent
                    x: 13; y: 11
                    width: parent.width - 26
                    spacing: 5
                    Row {
                        width: parent.width
                        spacing: 7
                        Sym { text: "info"; color: "#DDA45A"; size: 17 }
                        T { text: "Antes de bloquear"; font.pixelSize: 12; font.weight: Font.DemiBold }
                    }
                    T {
                        width: parent.width
                        text: "Bloquea el cofre antes de cerrar sesión o apagar el equipo. Cierra primero los archivos y aplicaciones que lo estén usando. No hay contraseña maestra: si pierdes la tuya, los datos pueden quedar irrecuperables. Al proteger una carpeta en un SSD, los restos anteriores sin cifrar podrían seguir siendo recuperables."
                        color: designTheme.muted
                        font.pixelSize: 10
                        wrapMode: Text.WordWrap
                    }
                }
            }
        }
    }

    Rectangle {
        anchors.fill: parent
        visible: root.dialogOpen
        z: 100
        color: "#B8000000"
        MouseArea {
            anchors.fill: parent
            onClicked: if (!root.busy) root.dialogOpen = false
        }
        Rectangle {
            id: dialogCard
            width: Math.min(520, parent.width - 28)
            height: Math.min(parent.height - (root.narrow ? 10 : 28), dialogMode === "protect" ? 520 : dialogMode === "create" ? 486 : 280)
            anchors.centerIn: parent
            radius: 22
            color: designTheme.bg
            border.width: 1
            border.color: designTheme.alpha(designTheme.accent, 0.28)
            MouseArea { anchors.fill: parent }
            Column {
                anchors.fill: parent
                anchors.margins: root.narrow ? 12 : 20
                spacing: root.narrow ? 7 : 12

                Row {
                    width: parent.width
                    spacing: 9
                    Rectangle {
                        width: 40; height: 40; radius: 13
                        color: designTheme.accentSoft
                        Sym {
                            anchors.centerIn: parent
                            text: dialogMode === "unlock" ? "lock_open" : "shield_lock"
                            size: 22
                            color: designTheme.accent
                        }
                    }
                    Column {
                        width: parent.width - 100
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 2
                        T {
                            width: parent.width
                            text: dialogMode === "create" ? "Crear cofre cifrado" :
                                dialogMode === "unlock" ? "Desbloquear cofre" : "Proteger carpeta"
                            font.pixelSize: 17
                            font.weight: Font.Bold
                        }
                        T {
                            width: parent.width
                            text: dialogMode === "unlock" ? "Introduce tu contraseña para montar el volumen." :
                                "Configura una contraseña que puedas conservar de forma segura."
                            color: designTheme.muted
                            font.pixelSize: 10
                            wrapMode: Text.WordWrap
                        }
                    }
                    Btn {
                        width: 32; height: 32
                        flat: true
                        icon: "close"
                        enabled_: !root.busy
                        onClicked: root.dialogOpen = false
                    }
                }

                Flickable {
                    width: parent.width
                    height: Math.max(0, parent.height - (root.narrow ? 88 : 116))
                    contentWidth: width
                    contentHeight: dialogFields.implicitHeight + 8
                    clip: true
                    boundsBehavior: Flickable.StopAtBounds
                    Column {
                        id: dialogFields
                        width: parent.width
                        spacing: root.narrow ? 7 : 11

                        Rectangle {
                            visible: dialogMode === "protect"
                            width: parent.width
                            radius: 11
                            color: designTheme.alpha("#DDA45A", 0.10)
                            border.width: 1
                            border.color: designTheme.alpha("#DDA45A", 0.30)
                            height: protectWarning.implicitHeight + 20
                            Column {
                                id: protectWarning
                                x: 10; y: 9
                                width: parent.width - 20
                                spacing: 4
                                Row {
                                    width: parent.width
                                    spacing: 6
                                    Sym { text: "warning_amber"; color: "#DDA45A"; size: 17 }
                                    T { text: "Migración de carpeta"; font.pixelSize: 11; font.weight: Font.DemiBold }
                                }
                                T {
                                    width: parent.width
                                    text: "El proceso verifica la copia cifrada antes de retirar el original. No apagues el equipo ni desconectes la unidad durante la operación."
                                    color: designTheme.muted
                                    font.pixelSize: 10
                                    wrapMode: Text.WordWrap
                                }
                            }
                        }

                        Rectangle {
                            visible: dialogMode === "protect"
                            width: parent.width
                            height: 40
                            radius: 10
                            color: designTheme.alpha(designTheme.fg, 0.045)
                            border.width: 1
                            border.color: designTheme.line
                            Row {
                                anchors.fill: parent
                                anchors.leftMargin: 10
                                anchors.rightMargin: 10
                                spacing: 7
                                Sym {
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: "folder"
                                    color: designTheme.muted
                                    size: 17
                                }
                                T {
                                    width: parent.width - 25
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: dialogPath
                                    color: designTheme.muted
                                    font.pixelSize: 10
                                    elide: Text.ElideMiddle
                                }
                            }
                        }

                        Column {
                            visible: dialogMode === "create"
                            width: parent.width
                            spacing: 5
                            T { text: "Nombre del cofre"; font.pixelSize: 11; font.weight: Font.DemiBold; color: designTheme.muted }
                            Rectangle {
                                width: parent.width
                                height: 44
                                radius: 11
                                color: designTheme.side
                                border.width: 1
                                border.color: nameInput.activeFocus ? designTheme.accent : designTheme.line
                                TextInput {
                                    id: nameInput
                                    anchors.fill: parent
                                    anchors.margins: 11
                                    text: root.dialogName
                                    onTextChanged: root.dialogName = text
                                    color: designTheme.fg
                                    selectionColor: designTheme.accent
                                    verticalAlignment: TextInput.AlignVCenter
                                    font.family: designTheme.font
                                    font.pixelSize: 12
                                    maximumLength: 64
                                    selectByMouse: true
                                    Keys.onReturnPressed: passwordInput.forceActiveFocus()
                                }
                            }
                        }

                        T {
                            visible: dialogMode === "unlock"
                            width: parent.width
                            text: "Vas a desbloquear: " + root.dialogName
                            color: designTheme.muted
                            font.pixelSize: 11
                            font.weight: Font.DemiBold
                        }

                        Column {
                            width: parent.width
                            spacing: 5
                            T {
                                text: dialogMode === "unlock" ? "Contraseña del cofre" : "Crea una contraseña"
                                font.pixelSize: 11
                                font.weight: Font.DemiBold
                                color: designTheme.muted
                            }
                            Rectangle {
                                width: parent.width
                                height: 46
                                radius: 11
                                color: designTheme.side
                                border.width: 1
                                border.color: passwordInput.activeFocus ? designTheme.accent : designTheme.line
                                Row {
                                    anchors.fill: parent
                                    anchors.leftMargin: 11
                                    anchors.rightMargin: 5
                                    spacing: 4
                                    TextInput {
                                        id: passwordInput
                                        width: parent.width - 42
                                        height: parent.height
                                        echoMode: root.revealPassword ? TextInput.Normal : TextInput.Password
                                        color: designTheme.fg
                                        selectionColor: designTheme.accent
                                        verticalAlignment: TextInput.AlignVCenter
                                        font.family: designTheme.font
                                        font.pixelSize: 13
                                        maximumLength: 1024
                                        selectByMouse: true
                                        Keys.onReturnPressed: {
                                            if (dialogMode === "unlock") root.submitDialog();
                                            else confirmInput.forceActiveFocus();
                                        }
                                    }
                                    Btn {
                                        width: 34; height: 34
                                        anchors.verticalCenter: parent.verticalCenter
                                        flat: true
                                        icon: root.revealPassword ? "visibility_off" : "visibility"
                                        tip: root.revealPassword ? "Ocultar contraseña" : "Mostrar contraseña"
                                        onClicked: root.revealPassword = !root.revealPassword
                                    }
                                }
                                T {
                                    x: 11
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: dialogMode === "unlock" ? "Contraseña" : "Mínimo 12 caracteres"
                                    color: designTheme.muted
                                    font.pixelSize: 11
                                    visible: !passwordInput.text
                                    enabled: false
                                }
                            }
                        }

                        Column {
                            visible: dialogMode !== "unlock"
                            width: parent.width
                            spacing: 5
                            T { text: "Confirma la contraseña"; font.pixelSize: 11; font.weight: Font.DemiBold; color: designTheme.muted }
                            Rectangle {
                                width: parent.width
                                height: 46
                                radius: 11
                                color: designTheme.side
                                border.width: 1
                                border.color: confirmInput.activeFocus ?
                                    designTheme.accent : (!confirmInput.text || root.passwordsMatch ? designTheme.line : "#D96B75")
                                Row {
                                    anchors.fill: parent
                                    anchors.leftMargin: 11
                                    anchors.rightMargin: 5
                                    spacing: 4
                                    TextInput {
                                        id: confirmInput
                                        width: parent.width - 42
                                        height: parent.height
                                        echoMode: root.revealPassword ? TextInput.Normal : TextInput.Password
                                        color: designTheme.fg
                                        selectionColor: designTheme.accent
                                        verticalAlignment: TextInput.AlignVCenter
                                        font.family: designTheme.font
                                        font.pixelSize: 13
                                        maximumLength: 1024
                                        selectByMouse: true
                                        Keys.onReturnPressed: root.submitDialog()
                                    }
                                    Btn {
                                        width: 34; height: 34
                                        anchors.verticalCenter: parent.verticalCenter
                                        flat: true
                                        icon: root.revealPassword ? "visibility_off" : "visibility"
                                        tip: "Mostrar u ocultar contraseña"
                                        onClicked: root.revealPassword = !root.revealPassword
                                    }
                                }
                                T {
                                    x: 11
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: "Repite la contraseña"
                                    color: designTheme.muted
                                    font.pixelSize: 11
                                    visible: !confirmInput.text
                                    enabled: false
                                }
                            }
                            T {
                                visible: confirmInput.text.length > 0 && !root.passwordsMatch
                                text: "Las contraseñas no coinciden."
                                color: "#D96B75"
                                font.pixelSize: 10
                            }
                        }

                        T {
                            visible: dialogMode !== "unlock" && root.narrow
                            width: parent.width
                            text: "Mínimo 12 caracteres. Una frase única y larga es más fácil de conservar."
                            color: designTheme.muted
                            font.pixelSize: 10
                            wrapMode: Text.WordWrap
                        }

                        Column {
                            visible: dialogMode !== "unlock" && !root.narrow
                            width: parent.width
                            spacing: 6
                            Row {
                                width: parent.width
                                T {
                                    text: root.strengthText()
                                    font.pixelSize: 10
                                    color: root.passwordScore >= 3 ? "#4CCB91" :
                                        root.passwordScore >= 2 ? "#DDA45A" : designTheme.muted
                                }
                                Item { width: parent.width - 170; height: 1 }
                                T {
                                    text: passwordInput.text.length + " / 16+ caracteres"
                                    font.pixelSize: 10
                                    color: designTheme.muted
                                }
                            }
                            Row {
                                width: parent.width
                                spacing: 5
                                Repeater {
                                    model: 4
                                    Rectangle {
                                        required property int index
                                        width: (parent.width - 15) / 4
                                        height: 5
                                        radius: 3
                                        color: root.strengthColor(index)
                                        Behavior on color { ColorAnimation { duration: 130 } }
                                    }
                                }
                            }
                            T {
                                width: parent.width
                                text: "La longitud ayuda, pero usa una frase única que no reutilices en otros servicios."
                                color: designTheme.muted
                                font.pixelSize: 10
                                wrapMode: Text.WordWrap
                            }
                        }

                        T {
                            visible: dialogMode === "unlock"
                            width: parent.width
                            text: dialogPath
                            color: designTheme.muted
                            font.pixelSize: 10
                            wrapMode: Text.WrapAnywhere
                            maximumLineCount: 3
                        }
                    }

                    Rectangle {
                        width: 3
                        radius: 2
                        x: parent.width - 4
                        height: Math.min(parent.height, Math.max(26,
                            parent.height * parent.height / Math.max(1, parent.contentHeight)))
                        y: parent.contentY + (parent.height - height) *
                            (parent.contentY / Math.max(1, parent.contentHeight - parent.height))
                        visible: parent.contentHeight > parent.height + 2
                        color: designTheme.accent
                        opacity: 0.62
                    }
                }

                Row {
                    width: parent.width
                    spacing: 8
                    Item { width: Math.max(0, parent.width - 232); height: 1 }
                    Btn {
                        width: 102; height: 38
                        label: "Cancelar"
                        enabled_: !root.busy
                        onClicked: root.dialogOpen = false
                    }
                    Btn {
                        width: 114; height: 38
                        primary: true
                        enabled_: !root.busy && passwordInput.text.length > 0 &&
                            (dialogMode === "unlock" ||
                            (passwordInput.text.length >= 12 && root.passwordsMatch &&
                            (dialogMode !== "create" || dialogName.trim().length > 0)))
                        label: dialogMode === "create" ? "Crear cofre" :
                            dialogMode === "unlock" ? "Desbloquear" : "Proteger"
                        icon: dialogMode === "unlock" ? "lock_open" : "shield_lock"
                        onClicked: root.submitDialog()
                    }
                }
            }
        }
    }
}
