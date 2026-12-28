import QtQuick
import QtQuick.Window

// Archivos: ventana principal. Sin barra de título del sistema: las pestañas y los
// botones de ventana van arriba, como en Windows 11 (se arrastra desde ahí).
Window {
    id: win
    width: 1320; height: 820
    minimumWidth: 760; minimumHeight: 480
    visible: true
    property bool allowClose: false
    property bool closeGuardOpen: false
    property bool closeAfterJobs: false
    onClosing: close => {
        if (allowClose) return;
        if (debInstallerBusy) {
            close.accepted = false;
            toast("Espera a que termine la instalación del paquete.");
            return;
        }
        if (fm.jobs.length > 0) {
            close.accepted = false;
            closeGuardOpen = true;
        }
    }
    title: (storageOpen ? "Almacenamiento · " + (storageDrive.name || "Unidad") : currentTitle) + " — DevCenterX Files"
    color: "transparent"
    flags: Qt.Window | Qt.FramelessWindowHint

    Theme { id: theme }
    ListModel { id: quickOrderModel }

    // ---------------------------------------------------------------- pestañas e historial
    // Rutas especiales: devcenterx:home, devcenterx:recent, devcenterx:favorites, devcenterx:trash, devcenterx:search
    property var tabs: []
    property int cur: 0
    property string vaultReturnPath: ""
    readonly property var tab: tabs[cur] || { path: "devcenterx:home", back: [], fwd: [] }
    readonly property string path: tab.path
    readonly property bool special: path.indexOf("devcenterx:") === 0
    function vaultRecordForPath(value) {
        const target = String(value || "");
        if (!target) return null;
        const records = fm.vaults || [];
        for (const record of records) {
            const mount = String(record.mount || "");
            const base = mount.endsWith("/") ? mount.slice(0, -1) : mount;
            if (base && (target === base || target.indexOf(base + "/") === 0))
                return record;
        }
        return null;
    }
    function vaultForPath(value) {
        const record = vaultRecordForPath(value);
        return record && record.mounted ? record : null;
    }
    function isVaultPathFor(value) { return vaultForPath(value) !== null; }
    readonly property string vaultContextPath: path === "devcenterx:search" ? searchFolder : path
    readonly property var currentVault: vaultForPath(vaultContextPath)
    readonly property bool isVaultPath: currentVault !== null
    readonly property string currentTitle: titleFor(path)
    property string searchQuery: ""
    property string searchFolder: ""
    property int searchToken: 0
    property bool searching: false
    property int directoryRequest: -1
    property string mountingDrive: ""
    property bool directoryLoading: false
    property bool softReloading: false
    property double lastSoftReload: 0
    property string loadError: ""
    property string pendingIconPath: ""
    property bool iconDialogOpen: false
    property bool quickOrderOpen: false
    property string iconTargetPath: ""
    property string iconDraft: "folder"
    property bool iconColorsOpen: false
    property var selectedIconFamily: ({})
    property string iconCategory: "Carpetas"
    property string iconSearch: ""
    property int iconRequestId: 0
    property int iconTotal: 0
    property bool iconLoading: false
    property var iconRecords: []
    property bool drivePropertiesOpen: false
    property var driveProperties: ({})
    property string drivePropertiesTab: "home"
    property bool driveInfoExpanded: false
    property bool driveResetConfirmOpen: false
    property bool driveResetRunning: false
    property int driveFormatStep: 0
    property bool driveRenameOpen: false
    property bool driveRenameRunning: false
    property string driveRenameValue: ""
    property bool observedShowHidden: !!fm.prefs.showHidden
    property bool showDetails: fm.prefDetails
    property bool storageOpen: false
    property var storageDrive: ({})
    property var pendingStorageDrive: ({})
    property var storageReport: ({})
    property bool storageLoading: false
    property bool storageMounting: false
    property string storageError: ""
    property bool debInstallerOpen: false
    property bool debInstallerLoading: false
    property bool debInstallerBusy: false
    property bool debAuthPending: false
    property bool debInstalled: false
    property string debPath: ""
    property string debError: ""
    property string debInstallLog: ""
    property var debInfo: ({})
    property string storagePhase: ""
    property string pendingStorageDev: ""
    property int storageScanToken: -1
    // Hay un campo de texto en edición: los atajos de archivo (Supr,
    // Retroceso, Ctrl+C/X/V…) no deben actuar sobre la selección.
    readonly property bool textEditing: browser.renaming !== "" || search.activeFocus
        || pathEdit.activeFocus || iconSearchInput.activeFocus
        || driveRenameInput.activeFocus || vaultView.textEditing
    property int storageFilesSeen: 0
    property int storageFoldersSeen: 0

    onIconDialogOpenChanged: {
        if (!iconDialogOpen) {
            iconColorsOpen = false;
            iconSearchDelay.stop();
            fm.cancelFolderIconRequests();
        }
    }
    onIconSearchChanged: {
        if (iconSearchInput && iconSearchInput.text !== iconSearch)
            iconSearchInput.text = iconSearch;
    }

    function loadIconRecords(reset) {
        if (!iconDialogOpen) return;
        const offset = reset ? 0 : iconRecords.length;
        if (reset) {
            iconRecords = [];
            iconTotal = 0;
        }
        iconLoading = true;
        iconRequestId += 1;
        fm.requestFolderIconBatch(iconRequestId, iconCategory, iconSearch, offset, 48);
    }
    function openIconPicker(p) {
        if (!p || !fm.canCustomizeFolderIcon(p)) {
            toast("Selecciona una carpeta disponible");
            return;
        }
        iconTargetPath = p;
        iconDraft = fm.folderIcon(p) || "folder";
        selectedIconFamily = fm.folderIconFamily(iconDraft);
        if (!selectedIconFamily || !(selectedIconFamily.variants || []).length)
            selectedIconFamily = fm.folderIconFamily("folder");
        iconCategory = "Útiles";
        iconSearch = "";
        iconColorsOpen = false;
        iconDialogOpen = true;
        iconSectionsScroller.contentY = 0;
    }
    function selectIconCategory(category) {
        if (iconCategory === category) return;
        iconCategory = category;
        loadIconRecords(true);
    }
    function selectIconFamily(record) {
        if (!record) return;
        selectedIconFamily = record;
        iconDraft = record.defaultName || record.name || "folder";
        iconColorsOpen = false;
    }
    function selectIconVariant(variant) {
        if (variant && variant.name) iconDraft = variant.name;
    }
    function activeIconVariant() {
        const variants = selectedIconFamily.variants || [];
        for (let i = 0; i < variants.length; i++) {
            if (variants[i].name === iconDraft) return variants[i];
        }
        return variants.length ? variants[0] : { label: "Original", color: "original", hex: "#4389D5" };
    }
    function applyFolderIcon() {
        if (!iconDialogOpen || !iconTargetPath) return;
        fm.setFolderIcon(iconTargetPath, iconDraft);
        iconDialogOpen = false;
    }
    function titleFor(p) {
        if (p === "devcenterx:home") return "Inicio";
        if (p === "devcenterx:recent") return "Recientes";
        if (p === "devcenterx:favorites") return "Favoritos";
        if (p === "devcenterx:trash") return "Papelera";
        if (p === "devcenterx:vault") return "Cofre cifrado";
        if (p === "devcenterx:search") return "Buscar «" + searchQuery + "»";
        const vault = vaultForPath(p);
        if (vault) {
            if (p === vault.mount) return vault.name;
            return p.split("/").pop() || vault.name;
        }
        if (p === fm.home) return fm.userName;
        if (p === "/") return "DevCenterX";
        const pl = fm.quickAccessPlaces.find(x => x.path === p) || fm.places.find(x => x.path === p);
        if (pl) return pl.name;
        const dr = fm.drives.find(x => x.mount === p);
        if (dr) return dr.name;
        return p.split("/").pop();
    }
    function iconFor(p) {
        return p === "devcenterx:home" ? "home" : p === "devcenterx:recent" ? "schedule" : p === "devcenterx:favorites" ? "star"
             : p === "devcenterx:trash" ? "delete" : p === "devcenterx:search" ? "search" : "folder";
    }
    function setTab(t) {
        if (t.path && t.path.indexOf("devcenterx:") !== 0) fm.recordFolderVisit(t.path);
        const a = tabs.slice(); a[cur] = t; tabs = a;
    }
    function go(p, push, knownDirectory) {
        if (!p) return;
        if (p.indexOf("devcenterx:") !== 0 && !knownDirectory && !fm.isDir(p)) { toast("Esa carpeta no existe"); return; }
        if (p === "devcenterx:vault" && path !== "devcenterx:vault")
            vaultReturnPath = special ? "" : path;
        if (storageOpen) closeStorage();
        if (p === path && push !== false) { reload(); return; }
        const t = Object.assign({}, tab);
        if (push !== false) { t.back = tab.back.concat([tab.path]).slice(-50); t.fwd = []; }
        t.path = p;
        setTab(t);
        reload();
    }
    function openVaultSection() {
        if (isVaultPath) {
            go("devcenterx:vault");
            return;
        }
        const opened = (fm.vaults || []).filter(v => v.mounted);
        if (opened.length === 1)
            go(opened[0].mount, true, true);
        else
            go("devcenterx:vault");
    }
    function requestVaultLock(vaultId) {
        const record = (fm.vaults || []).find(v => v.id === vaultId);
        if (!record) { toast("No se encontró ese cofre."); return; }
        const mount = String(record.mount || "");
        const inVault = value => {
            const target = String(value || "");
            return mount && (target === mount || target.indexOf(mount + "/") === 0);
        };
        const currentTarget = path === "devcenterx:search" ? searchFolder : path;
        const wasInside = inVault(currentTarget);
        const next = Object.assign({}, tab);
        next.back = (tab.back || []).filter(value => !inVault(value));
        next.fwd = (tab.fwd || []).filter(value => !inVault(value));
        if (wasInside) next.path = "devcenterx:vault";
        if (next.path !== tab.path || next.back.length !== tab.back.length || next.fwd.length !== tab.fwd.length) {
            setTab(next);
            if (next.path !== tab.path) reload();
        }
        fm.lockVault(vaultId);
    }
    function lockCurrentVault() {
        if (!isVaultPath || !currentVault) return;
        requestVaultLock(currentVault.id);
    }
    function openVaultForPath(folder) {
        const target = String(folder || "");
        if (!target || target.indexOf("devcenterx:") === 0 || !fm.isDir(target)) {
            toast("Selecciona una carpeta válida para proteger.");
            return;
        }
        if (storageOpen) closeStorage();
        vaultReturnPath = target;
        if (path !== "devcenterx:vault") {
            const t = Object.assign({}, tab);
            t.back = tab.back.concat([tab.path]).slice(-50);
            t.fwd = [];
            t.path = "devcenterx:vault";
            setTab(t);
        }
        reload();
    }
    function goBack() { if (!tab.back.length) return; if (storageOpen) closeStorage(); const t = Object.assign({}, tab); t.fwd = [t.path].concat(t.fwd); t.path = t.back[t.back.length - 1]; t.back = t.back.slice(0, -1); setTab(t); reload(); }
    function goForward() { if (!tab.fwd.length) return; if (storageOpen) closeStorage(); const t = Object.assign({}, tab); t.back = t.back.concat([t.path]); t.path = t.fwd[0]; t.fwd = t.fwd.slice(1); setTab(t); reload(); }
    function goUp() {
        if (isVaultPath && currentVault && path === currentVault.mount) {
            go("devcenterx:vault");
            return;
        }
        if (!special && path !== "/") go(fm.parentOf(path));
    }
    function newTab(p) {
        if (storageOpen) closeStorage();
        const target = p || "devcenterx:home";
        if (target.indexOf("devcenterx:") !== 0) fm.recordFolderVisit(target);
        tabs = tabs.concat([{ path: target, back: [], fwd: [] }]);
        cur = tabs.length - 1;
        reload();
    }
    function closeTab(i) {
        if (tabs.length === 1) { win.close(); return; }
        const a = tabs.slice(); a.splice(i, 1); tabs = a;
        if (cur >= tabs.length) cur = tabs.length - 1; else if (i < cur) cur--;
        reload();
    }
    function switchTab(i) {
        if (storageOpen) closeStorage();
        cur = i;
        if (tab.path && tab.path.indexOf("devcenterx:") !== 0) fm.recordFolderVisit(tab.path);
        reload();
    }

    function reload(selectPath, renameOnLoad) {
        softReloading = false;
        const candidate = selectPath || browser.pendingSelect;
        const pendingPath = candidate && fm.parentOf(candidate) === path ? candidate : "";
        const pendingRename = !!pendingPath && (selectPath ? renameOnLoad === true : browser.pendingRename);
        browser.pendingSelect = "";
        browser.pendingRename = false;
        fm.cancelList();
        fm.cancelSearch();
        loadError = "";
        directoryRequest = -1;
        directoryLoading = false;
        browser.renaming = "";
        if (path !== "devcenterx:search") { searching = false; }
        if (path === "devcenterx:home") { home.refresh(); fm.clearEntriesModel(); return; }
        if (path === "devcenterx:vault") { fm.clearEntriesModel(); return; }
        if (path === "devcenterx:trash") { fm.loadSpecial("trash"); return; }
        if (path === "devcenterx:recent") { fm.loadSpecial("recent"); return; }
        if (path === "devcenterx:favorites") { fm.loadSpecial("favorites"); return; }
        if (path === "devcenterx:search") return;
        if (pendingPath) {
            browser.pendingSelect = pendingPath;
            browser.pendingRename = pendingRename;
        }
        directoryLoading = true;
        directoryRequest = fm.list(path, false);
    }
    // Refresco suave: conserva lo que se ve (sin vaciar ni recrear delegados
    // cada segundo) y sustituye la lista de una vez cuando llega la nueva.
    // Como máximo uno cada 3 s: nada de tormentas durante transferencias.
    function reloadSoft() {
        if (special || browser.renaming !== "") return;
        const now = Date.now();
        if (now - lastSoftReload < 3000) { softReloadTimer.restart(); return; }
        lastSoftReload = now;
        softReloading = true;
        directoryRequest = fm.list(path, true);
    }
    Timer {
        id: softReloadTimer
        interval: 3000
        onTriggered: win.reloadSoft()
    }
    function startSearch(q) {
        q = q.trim();
        if (!q) { if (path === "devcenterx:search") goBack(); return; }
        if (storageOpen) closeStorage();
        searchQuery = q;
        searchFolder = special ? (path === "devcenterx:search" ? searchFolder : fm.home) : path;
        if (path !== "devcenterx:search") go("devcenterx:search"); else setTab(tab);
        fm.clearEntriesModel();
        searching = true;
        searchToken = fm.search(searchFolder, q);
    }
    Connections {
        target: browser
        function onSelectionChanged() { win.selSummary = fm.selectionSummary(); }
    }
    Connections {
        target: fm
        function onPrefSortChanged() { fm.refreshEntriesModel(); }
        function onPrefShowHiddenChanged() { fm.refreshEntriesModel(); }
        function onSearchResults(token, total, done) {
            if (token !== win.searchToken || win.path !== "devcenterx:search") return;
            if (done) win.searching = false;
        }
        function onDirChanged(p) {
            // El cambio de carpeta recién creada no debe cerrar el editor de nombre.
            if (p === win.path && browser.renaming === "") win.reloadSoft();
        }
        function onFolderIconBatch(requestId, offset, batch, total) {
            if (requestId !== win.iconRequestId || !win.iconDialogOpen) return;
            win.iconRecords = offset === 0 ? batch : win.iconRecords.concat(batch);
            win.iconTotal = total;
            win.iconLoading = false;
        }
        function onDirectoryBatch(token, p, total, invalid) {
            // Los lotes van directos al modelo Python; aquí no hay objetos JS.
            if (token !== win.directoryRequest || p !== win.path) return;
        }
        function onDirectoryLoaded(token, p, error) {
            if (token !== win.directoryRequest || p !== win.path) return;
            win.directoryLoading = false;
            win.softReloading = false;
            win.loadError = error;
            if (error && browser.pendingSelect && fm.parentOf(browser.pendingSelect) === p) {
                browser.pendingSelect = "";
                browser.pendingRename = false;
            }
            browser.checkPendingSelect();
            if (win.pendingIconPath === p) {
                const info = fm.info(p);
                win.selSummary = { count: 1, size: info.size || 0, folders: info.dir ? 1 : 0,
                                   one: info, first: info, typesText: info.desc,
                                   previewThumb: info.thumb || "", previewName: info.name };
                win.pendingIconPath = "";
            }
        }
        function onStorageProgress(token, files, folders, phase) {
            if (token !== win.storageScanToken || !win.storageOpen) return;
            win.storageFilesSeen = files;
            win.storageFoldersSeen = folders;
            win.storagePhase = phase;
        }
        function onStorageUpdate(token, report) {
            if (token !== win.storageScanToken || !win.storageOpen) return;
            win.storageReport = report || ({});
            win.storageFilesSeen = win.storageReport.files || 0;
            win.storageFoldersSeen = win.storageReport.folders || 0;
            win.storagePhase = win.storageReport.phase || win.storagePhase;
        }
        function onStorageFinished(token, report) {
            if (token !== win.storageScanToken || !win.storageOpen) return;
            win.storageLoading = false;
            win.storageReport = report || ({});
            if (win.storageReport.error) win.storageError = win.storageReport.error;
            else if (win.storageReport.cancelled) win.storageError = "El análisis se canceló.";
            else win.storageError = "";
        }
        function onMountFinished(dev, mountPath, error) {
            if (dev === win.pendingStorageDev) {
                win.pendingStorageDev = "";
                win.storageMounting = false;
                if (!win.storageOpen) return;
                if (error !== "") { win.storageError = error; win.toast(error); return; }
                if (mountPath !== "") win.startStorageScan(mountPath);
                else win.storageError = "La unidad se montó, pero no se encontró su ubicación.";
                return;
            }
            if (dev !== win.mountingDrive) return;
            win.mountingDrive = "";
            if (error !== "") { win.toast(error); return; }
            if (mountPath !== "") win.go(mountPath);
        }
        function onItemsRemoved(paths) {
            // El modelo Python ya retiró las rutas y podó la selección.
        }
        function onToast(msg) { win.toast(msg); }
        function onJobsChanged() {
            if (win.closeAfterJobs && fm.jobs.length === 0) {
                win.allowClose = true;
                win.closeAfterJobs = false;
                win.closeGuardOpen = false;
                Qt.callLater(function() { win.close(); });
            }
        }
        function onJobFinished(title, err) {
            win.toast(err ? (err === "Cancelado" ? "Cancelado" : err) : "Listo: " + title.charAt(0).toLowerCase() + title.slice(1));
        }
        function onPrefsChanged() {
            if (win.path === "devcenterx:favorites") win.reload();
            if (win.observedShowHidden !== !!fm.prefs.showHidden) {
                // Sin re-escanear: la lista ya trae los ocultos marcados y
                // el modelo/items filtran en local. Releer una carpeta de
                // 100.000 solo por mostrar ocultos congelaba la ventana.
                win.observedShowHidden = !!fm.prefs.showHidden;
            }
        }
        function onPrivilegedChanged() {
            if (win.debAuthPending && !fm.privilegedBusy) {
                win.debAuthPending = false;
                if (fm.privilegedReady) win.runDebInstall();
                else win.debError = "No se autorizó la instalación. Puedes volver a intentarlo.";
            }
            if (!win.special && !fm.privilegedBusy) win.reload();
        }
        function onDebInfoReady(p, info, error) {
            if (!win.debInstallerOpen || p !== win.debPath) return;
            win.debInstallerLoading = false;
            win.debInfo = info || ({});
            win.debError = error || "";
        }
        function onDebInstallProgress(line) {
            if (!win.debInstallerOpen) return;
            const next = win.debInstallLog ? win.debInstallLog + "\n" + line : line;
            win.debInstallLog = next.length > 12000 ? next.slice(-12000) : next;
        }
        function onDebInstallFinished(p, result, error) {
            if (p !== win.debPath) return;
            win.debInstallerBusy = false;
            win.debAuthPending = false;
            if (error) {
                win.debError = error;
            } else {
                win.debInstalled = true;
                win.debInfo = Object.assign({}, win.debInfo, {
                    canInstall: false,
                    actionLabel: "Instalación completada",
                    installedVersion: win.debInfo.version
                });
                const output = result && result.output ? String(result.output) : "Instalación completada correctamente.";
                win.debInstallLog = output.length > 12000 ? output.slice(-12000) : output;
            }
        }
        function onVaultsChanged() {
            const record = win.vaultRecordForPath(win.vaultContextPath);
            if (record && !record.mounted) {
                win.go("devcenterx:vault", false);
                return;
            }
            if (win.isVaultPath) win.reload();
        }
        function onDrivesChanged() {
            if (win.path === "devcenterx:home") home.refresh();
            if (win.drivePropertiesOpen && win.driveProperties.serial) {
                const refreshed = (fm.drives || []).find(d => d.serial === win.driveProperties.serial);
                if (refreshed) win.driveProperties = Object.assign({}, refreshed);
            }
        }
        function onDriveResetFinished(dev, error) {
            win.driveResetRunning = false;
            win.driveResetConfirmOpen = false;
            win.driveFormatStep = 0;
            fm.refreshDrives();
            if (error === "USB_EN_USO")
                win.toast("La USB está en uso. Cierra sus ventanas y espera a que terminen las copias antes de volver a intentarlo.");
            else if (/not authorized|authentication agent|dismissed|authorization was denied/i.test(error))
                win.toast("No se autorizó el formateo. Acepta la solicitud de seguridad del sistema para continuar.");
            else if (error.indexOf("FORMATO_OK:MOUNT_ERROR:") === 0)
                win.toast("USB formateada en exFAT, pero no se montó: " + error.substring(23));
            else if (error !== "") win.toast("No se formateó: " + error);
            else win.toast("USB formateada en exFAT. Ya puedes abrirla.");
        }
        function onDriveCheckFinished(dev, report) { win.toast(report || "Comprobación finalizada."); }
        function onDriveRenameFinished(dev, error) {
            win.driveRenameRunning = false;
            win.driveRenameOpen = false;
            win.driveRenameValue = "";
            fm.refreshDrives();
            if (error.indexOf("ETIQUETA_OK:MOUNT_ERROR:") === 0)
                win.toast("Nombre cambiado, pero no se montó la USB: " + error.substring(24));
            else if (error !== "") win.toast("No se renombró: " + error);
            else win.toast("Nombre de la unidad actualizado.");
        }
    }

    Component.onCompleted: {
        const start = startPaths && startPaths.length ? startPaths : ["devcenterx:home"];
        tabs = start.map(p => ({ path: p, back: [], fwd: [] }));
        cur = 0;
        reload();
        if (demoAction) demo.start();
    }

    // ---------------------------------------------------------------- acciones
    property var selSummary: ({ count: 0, size: 0, folders: 0, one: null, first: null, typesText: "", previewThumb: "", previewName: "" })
    function selPaths() { return fm.selectedPathsList(); }
    function openEntry(e) {
        if (!e) return;
        if (e.dir) { if (e.newTab) newTab(e.path); else go(e.path, true, true); }
        else if (path === "devcenterx:trash") toast("Restáuralo para abrirlo");
        else if (/\.deb$/i.test(e.path)) openDebInstaller(e.path);
        else if (fm.prefs.productiveMode && /\.(sh|zsh|fish|bat|exe|py|js|mjs|ts|lua|rb|pl|php|go)$/i.test(e.path)) fm.executeProductiveFile(e.path);
        else fm.open([e.path]);
    }
    function openDebInstaller(p) {
        if (!p || !String(p).toLowerCase().endsWith(".deb")) return;
        debPath = String(p);
        debInfo = ({});
        debError = "";
        debInstallLog = "";
        debInstallerLoading = true;
        debInstallerBusy = false;
        debAuthPending = false;
        debInstalled = false;
        debInstallerOpen = true;
        fm.inspectDeb(debPath);
    }
    function closeDebInstaller() {
        if (debInstallerBusy || debAuthPending) return;
        debInstallerOpen = false;
        debInstallerLoading = false;
        debInfo = ({});
        debError = "";
        debInstallLog = "";
    }
    function runDebInstall() {
        if (!debInstallerOpen || debInstallerBusy || !debInfo.canInstall) return;
        debError = "";
        debInstallLog = "";
        debInstallerBusy = true;
        fm.installDeb(debPath, String(debInfo.package), String(debInfo.version), String(debInfo.architecture));
    }
    function requestDebInstall() {
        if (!debInfo.canInstall || debInstallerBusy || debAuthPending) return;
        if (fm.privilegedReady) {
            runDebInstall();
            return;
        }
        debAuthPending = true;
        debError = "";
        fm.requestPrivilegedAccess();
    }
    function customizeFolder(p) { openIconPicker(p); }
    function copy() { if (browser.selCount > 0 && path !== "devcenterx:trash") fm.copySelection(false); }
    function cut() { if (browser.selCount > 0 && path !== "devcenterx:trash") fm.copySelection(true); }
    function copyPaths() { fm.copySelectionPaths(); }
    function copyLocation() {
        if (special) return;
        fm.copyText('"' + path.replace(/"/g, '\\"') + '"');
        toast("Ubicación copiada");
    }
    function paste() { if (!special) fm.paste(path); }
    function rename() { const sum = fm.selectionSummary(); if (sum.count === 1 && sum.one && path !== "devcenterx:trash") browser.startRename(sum.one.path); }
    function del(forever) {
        if (browser.selCount === 0) return;
        if (forever || path === "devcenterx:trash") confirm.askCount(browser.selCount);
        else fm.trashSelection();
    }
    function newFolder() {
        if (special) return;
        const p = fm.newFolder(path, "Nueva carpeta");
        if (!p) return;
        // Conserva la ruta creada hasta que llegue la lista; Browser abre el editor automáticamente.
        reload(p, true);
    }
    function newFile() {
        if (special) return;
        const p = fm.newFile(path, "Documento nuevo.txt");
        if (p) reload(p, true);
    }
    function startStorageScan(mountPath) {
        if (!storageOpen || !mountPath) return;
        storageDrive = Object.assign({}, storageDrive || {}, { mount: mountPath });
        storageReport = ({});
        storageError = "";
        storageFilesSeen = 0;
        storageFoldersSeen = 0;
        storagePhase = "Preparando análisis…";
        storageLoading = true;
        storageScanToken = fm.scanStorage(mountPath);
        if (storageScanToken < 0) {
            storageLoading = false;
            storageError = "No se pudo iniciar el análisis de esta unidad.";
        }
    }
    function openStorage(d) {
        menu.close();
        if (!d || !d.dev) return;
        if (pendingStorageDev !== "") {
            if (pendingStorageDev === d.dev) { storageOpen = true; return; }
            toast("Ya se está preparando otra unidad para analizarla.");
            return;
        }
        if (storageLoading) fm.cancelStorageScan();
        storageDrive = d;
        pendingStorageDrive = d;
        storageOpen = true;
        storageReport = ({});
        storageError = "";
        storageLoading = false;
        storageFilesSeen = 0;
        storageFoldersSeen = 0;
        if (d.mount) {
            storageMounting = false;
            pendingStorageDev = "";
            startStorageScan(d.mount);
            return;
        }
        if (pendingStorageDev !== "" || mountingDrive !== "") {
            storageError = "Hay otra unidad preparándose. Cierra esta vista e inténtalo de nuevo.";
            return;
        }
        pendingStorageDev = d.dev;
        storageMounting = true;
        toast("Preparando " + d.name + " para analizarla…");
        fm.mountAsync(d.dev);
    }
    function refreshStorage() {
        if (!storageOpen || storageMounting) return;
        if (storageLoading) fm.cancelStorageScan();
        if (storageDrive.mount) startStorageScan(storageDrive.mount);
        else storageError = "La unidad no tiene una ubicación montada.";
    }
    function closeStorage() {
        if (storageLoading) fm.cancelStorageScan();
        storageOpen = false;
        storageLoading = false;
        storageMounting = false;
        pendingStorageDev = "";
        storageScanToken = -1;
        storageError = "";
    }
    function openStoragePath(p) {
        if (!p) return;
        closeStorage();
        if (fm.isDir(p)) { go(p); return; }
        const parent = fm.parentOf(p);
        go(parent);
        browser.pendingSelect = p;
    }
    function showDriveProperties(d) {
        driveProperties = Object.assign({}, d || {});
        drivePropertiesTab = "home";
        driveInfoExpanded = false;
        drivePropertiesOpen = true;
    }
    function openDrive(d) {
        if (storageOpen) closeStorage();
        if (d.available === false) { showDriveProperties(d); return; }
        if (d.mount) { go(d.mount); return; }
        if (mountingDrive !== "") {
            toast("Ya se está preparando otra unidad…");
            return;
        }
        mountingDrive = d.dev;
        toast("Abriendo " + d.name + " en segundo plano…");
        fm.mountAsync(d.dev);
    }
    function openQuickOrder() {
        menu.close();
        quickOrderModel.clear();
        for (const place of (fm.quickAccessPlaces || [])) {
            quickOrderModel.append({
                name: place.name,
                path: place.path,
                img: theme.icon((fm.folderIcon(place.path) || ("folder-" + theme.folderColor)) + ",folder")
            });
        }
        quickOrderOpen = true;
    }
    function quickOrderIndex(path) {
        for (let i = 0; i < quickOrderModel.count; i++) {
            if (quickOrderModel.get(i).path === path) return i;
        }
        return -1;
    }
    function moveQuickOrder(path, targetIndex) {
        const from = quickOrderIndex(path);
        if (from < 0 || targetIndex < 0 || targetIndex >= quickOrderModel.count || from === targetIndex) return;
        quickOrderModel.move(from, targetIndex, 1);
    }
    function saveQuickOrder() {
        const order = [];
        for (let i = 0; i < quickOrderModel.count; i++) order.push(quickOrderModel.get(i).path);
        fm.setPref("quickAccessOrder", order);
        toast("Orden de accesos rápidos actualizado");
    }
    function quickAccessMenu(x, y) {
        const visible = (fm.quickAccessPlaces || []).slice();
        const hidden = (fm.places || []).filter(p => !fm.isQuickAccess(p.path));
        if (!fm.isQuickAccess(fm.home)) hidden.push({ key: "home", name: fm.userName, path: fm.home });
        const actions = [];
        if (!special && fm.isDir(path) && !fm.isQuickAccess(path)) {
            actions.push({ icon: "add", text: "Añadir carpeta actual", run: () => fm.toggleQuickAccess(path) });
        }
        if (visible.length) {
            actions.push({ icon: "tune", text: "Gestionar accesos rápidos", sub: visible.map(p => ({
                img: theme.icon((fm.folderIcon(p.path) || "folder") + ",folder"),
                text: "Quitar «" + p.name + "»",
                run: () => fm.removeQuickAccess(p.path)
            })) });
            actions.push({ icon: "sort", text: "Ordenar accesos rápidos", run: () => win.openQuickOrder() });
        }
        if (hidden.length) {
            actions.push({ icon: "add", text: "Restaurar ubicaciones estándar", sub: hidden.map(p => ({
                img: theme.folderIcon(p.key), text: p.name, run: () => fm.toggleQuickAccess(p.path)
            })) });
        }
        if (actions.length) actions.push({ sep: true });
        actions.push({
            icon: "restart_alt", text: "Restablecer accesos rápidos",
            run: () => {
                fm.setPref("hiddenPlaces", []);
                fm.setPref("quickAccess", []);
                fm.setPref("quickAccessOrder", []);
                toast("Accesos rápidos restablecidos");
            }
        });
        menu.popup(x, y, actions);
    }
    function sidebarMenu(item, kind, x, y) {
        let actions = [];
        if (kind === "place") {
            actions = [
                { icon: "folder_open", text: "Abrir", bold: true, run: () => go(item.path) },
                { icon: "tab", text: "Abrir en una pestaña nueva", run: () => newTab(item.path) },
                { icon: "palette", text: "Personalizar icono", run: () => openIconPicker(item.path) },
                { sep: true },
                { icon: "keep_off", text: "Quitar de Accesos rápidos", run: () => fm.removeQuickAccess(item.path) }
            ];
        } else if (kind === "drive") {
            actions = [
                { icon: "folder_open", text: "Abrir", bold: true, run: () => openDrive(item) },
                { icon: "info", text: "Propiedades", visible: !!item.removable || item.kind === "android", run: () => showDriveProperties(item) },
                { icon: "pie_chart", text: "Almacenamiento", visible: item.available !== false, run: () => openStorage(item) },
                { icon: "info", text: item.text || "Unidad no disponible", visible: item.available === false, enabled: false },
                { icon: "tab", text: "Abrir en una pestaña nueva", visible: !!item.mount, run: () => newTab(item.mount) },
                { sep: true, visible: !!item.removable },
                { icon: "eject", text: "Expulsar unidad", visible: !!item.removable, run: () => { if (item.mount && path.indexOf(item.mount) === 0) go("devcenterx:home"); fm.eject(item.dev); } }
            ];
        } else {
            const target = kind === "home" ? fm.home : item.target;
            actions = [
                { icon: "folder_open", text: "Abrir", bold: true, run: () => go(target) },
                { icon: "tab", text: "Abrir en una pestaña nueva", run: () => newTab(target) }
            ];
        }
        menu.popup(x, y, actions);
    }

    // menús de clic derecho
    function itemMenu(e, x, y) {
        const many = browser.selCount > 1;
        const trash = path === "devcenterx:trash";
        if (trash) {
            menu.popup(x, y, [
                { icon: "restore_from_trash", text: "Restaurar", run: () => fm.restoreSelection() },
                { sep: true },
                { icon: "delete_forever", text: "Eliminar para siempre", danger: true, run: () => del(true) }
            ]);
            return;
        }
        const apps = fm.appsFor(e.path);
        const openWith = apps.map(a => ({ img: theme.icon(a.icon), text: a.name + (a["default"] ? "  ·  predeterminada" : ""), run: () => fm.openSelectionWith(a.id, false) }));
        const isImg = e.type && e.type.indexOf("image/") === 0;
        const fav = (fm.prefs.favorites || []).indexOf(e.path) >= 0;
        const quick = fm.isQuickAccess(e.path);
        menu.popup(x, y, [
            { icon: "open_in_new", text: "Abrir", keys: "Enter", bold: true, run: () => many ? fm.openSelectionFiles() : openEntry(e) },
            { icon: "tab", text: "Abrir en una pestaña nueva", visible: e.dir && !many, run: () => newTab(e.path) },
            { icon: "apps", text: "Abrir con", visible: !e.dir && openWith.length > 0, sub: openWith },
            { sep: true },
            { icon: "wallpaper", text: "Usar como fondo de pantalla", visible: isImg && !many && !win.isVaultPathFor(e.path), run: () => fm.setWallpaper(e.path) },
            { icon: "folder_zip", text: "Comprimir en ZIP", run: () => fm.compressSelection(fm.parentOf(e.path)) },
            { icon: "unarchive", text: "Descomprimir aquí", visible: !many && fm.isArchive(e.path), run: () => fm.extract(e.path) },
            { icon: "star", text: fav ? "Quitar de Favoritos" : "Agregar a Favoritos", visible: !many && !win.isVaultPathFor(e.path), run: () => fm.toggleFavorite(e.path) },
            { icon: "push_pin", text: quick ? "Quitar de Accesos rápidos" : "Añadir a Accesos rápidos", visible: e.dir && !many && !win.isVaultPathFor(e.path), run: () => quick ? fm.removeQuickAccess(e.path) : fm.toggleQuickAccess(e.path) },
            { icon: "shield_lock", text: "Proteger carpeta con el Cofre", visible: e.dir && !many && !win.isVaultPathFor(e.path), run: () => openVaultForPath(e.path) },
            { icon: "palette", text: "Personalizar icono", visible: e.dir && !many, run: () => openIconPicker(e.path) },
            { icon: "terminal", text: "Abrir terminal aquí", visible: e.dir && !many, run: () => fm.terminal(e.path) },
            { icon: "content_copy", text: "Copiar como ruta", keys: "Ctrl+Mayús+C", run: copyPaths },
            { icon: "folder_open", text: "Abrir la ubicación", visible: special && !many, run: () => go(fm.parentOf(e.path)) },
            { sep: true },
            { icon: "dock_to_left", text: "Mostrar detalles", keys: "Alt+Enter", run: () => fm.setPref("details", true) }
        ], [
            { icon: "content_cut", text: "Cortar (Ctrl+X)", run: cut },
            { icon: "content_copy", text: "Copiar (Ctrl+C)", run: copy },
            { icon: "drive_file_rename_outline", text: "Renombrar (F2)", enabled: !many, run: rename },
            { icon: "delete", text: "Enviar a la Papelera (Supr)", run: () => del(false) }
        ]);
    }
    function bgMenu(x, y) {
        if (path === "devcenterx:trash") {
            menu.popup(x, y, [{ icon: "delete_sweep", text: "Vaciar la Papelera", danger: true, run: () => confirm.askEmpty() }]);
            return;
        }
        if (special) return;
        menu.popup(x, y, [
            { icon: "add", text: "Nuevo", sub: [
                { img: theme.folderIcon(""), text: "Carpeta", keys: "Ctrl+Mayús+N", run: newFolder },
                { img: theme.icon("text-x-generic"), text: "Documento de texto", run: newFile }
            ] },
            { icon: "content_paste", text: "Pegar", keys: "Ctrl+V", visible: fm.canPaste, run: paste },
            { sep: true },
            { icon: "swap_vert", text: "Ordenar por", sub: sortItems() },
            { icon: fm.prefView === "list" ? "view_list" : "grid_view", text: "Ver", sub: viewItems() },
            { icon: fm.prefs.showHidden ? "visibility_off" : "visibility", text: fm.prefs.showHidden ? "Esconder archivos ocultos" : "Mostrar archivos ocultos", keys: "Ctrl+H", run: () => fm.setShowHidden(!fm.prefs.showHidden) },
            { icon: fm.privilegedReady ? "lock_open" : "shield_lock", text: fm.privilegedBusy ? "Autorizando acceso…" : fm.privilegedReady ? "Cerrar acceso protegido" : "Autorizar acceso protegido…", enabled: !fm.privilegedBusy, run: () => fm.privilegedReady ? fm.closePrivilegedAccess() : fm.requestPrivilegedAccess() },
            { sep: true },
            { icon: "select_all", text: "Seleccionar todo", keys: "Ctrl+A", run: () => browser.selectAll() },
            { icon: "terminal", text: "Abrir terminal aquí", run: () => fm.terminal(path) },
            { icon: "shield_lock", text: "Cifrar esta carpeta con el Cofre", run: () => openVaultForPath(path) },
            { icon: "content_copy", text: "Copiar ubicación actual", run: copyLocation },
            { icon: "push_pin", text: fm.isQuickAccess(path) ? "Quitar de Accesos rápidos" : "Añadir a Accesos rápidos", visible: !win.isVaultPath, run: () => fm.toggleQuickAccess(path) },
            { icon: "star", text: (fm.prefs.favorites || []).indexOf(path) >= 0 ? "Quitar de Favoritos" : "Agregar a Favoritos", visible: !win.isVaultPath, run: () => fm.toggleFavorite(path) }
        ]);
    }
    function sortItems() {
        const k = fm.prefs.sortKey || "name";
        return [
            { icon: "sort_by_alpha", text: "Nombre", checked: k === "name", run: () => { fm.setPref("sortKey", "name"); fm.setPref("sortAsc", true); } },
            { icon: "schedule", text: "Fecha de modificación", checked: k === "mtime", run: () => { fm.setPref("sortKey", "mtime"); fm.setPref("sortAsc", false); } },
            { icon: "category", text: "Tipo", checked: k === "type", run: () => { fm.setPref("sortKey", "type"); fm.setPref("sortAsc", true); } },
            { icon: "straighten", text: "Tamaño", checked: k === "size", run: () => { fm.setPref("sortKey", "size"); fm.setPref("sortAsc", false); } },
            { sep: true },
            { icon: fm.prefs.sortAsc !== false ? "arrow_upward" : "arrow_downward", text: fm.prefs.sortAsc !== false ? "Ascendente" : "Descendente", run: () => fm.setPref("sortAsc", fm.prefs.sortAsc === false) }
        ];
    }
    function viewItems() {
        const v = fm.prefView, z = fm.prefIconSize || 1;
        return [
            { icon: "grid_view", text: "Íconos grandes", checked: v !== "list" && z >= 1.2, run: () => { fm.setPref("view", "grid"); fm.setPref("iconSize", 1.3); } },
            { icon: "grid_view", text: "Íconos medianos", checked: v !== "list" && z < 1.2 && z >= 0.85, run: () => { fm.setPref("view", "grid"); fm.setPref("iconSize", 1.0); } },
            { icon: "apps", text: "Íconos pequeños", checked: v !== "list" && z < 0.85, run: () => { fm.setPref("view", "grid"); fm.setPref("iconSize", 0.72); } },
            { icon: "view_list", text: "Detalles", checked: v === "list", run: () => fm.setPref("view", "list") }
        ];
    }

    // avisos cortos abajo al centro
    property string toastText: ""
    function toast(t) { toastText = t; toastTimer.restart(); }
    Timer { id: toastTimer; interval: 2800; onTriggered: win.toastText = "" }

    // ---------------------------------------------------------------- marco de la ventana
    Rectangle {
        id: frame
        anchors.fill: parent
        anchors.margins: win.visibility === Window.Maximized || win.visibility === Window.FullScreen ? 0 : 1
        radius: win.visibility === Window.Maximized ? 0 : theme.r
        color: theme.bg
        border.width: win.visibility === Window.Maximized ? 0 : 1
        border.color: theme.serp ? theme.alpha(theme.accent, 0.2) : theme.alpha(theme.fg, 0.1)
        clip: true

        // halo de Serpantium
        Rectangle { visible: theme.serp; x: parent.width * 0.55; y: -parent.height * 0.4; width: parent.width * 0.75; height: width; radius: width / 2; color: Qt.rgba(1, 1, 1, 0.012); border.width: 1; border.color: theme.alpha(theme.accent, 0.05) }

        // -------------------------------- pestañas + botones de ventana
        Item {
            id: tabsBar
            width: parent.width; height: 46
            MouseArea {
                anchors.fill: parent
                onPressed: win.startSystemMove()
                onDoubleClicked: win.visibility = win.visibility === Window.Maximized ? Window.Windowed : Window.Maximized
            }
            Row {
                x: 10; anchors.bottom: parent.bottom; spacing: 4
                Repeater {
                    model: win.tabs
                    Rectangle {
                        id: tb
                        required property var modelData
                        required property int index
                        readonly property bool on: index === win.cur
                        width: Math.min(220, (tabsBar.width - 260) / Math.max(1, win.tabs.length)); height: 38
                        radius: theme.serp ? 8 : 12
                        color: on ? theme.side : tma.containsMouse ? theme.alpha(theme.fg, 0.05) : "transparent"
                        Behavior on color { ColorAnimation { duration: 150; easing.type: Easing.OutCubic } }
                        scale: tma.pressed ? 0.985 : 1
                        Behavior on scale { NumberAnimation { duration: 120; easing.type: Easing.OutCubic } }
                        Rectangle { visible: tb.on; anchors.bottom: parent.bottom; width: parent.width; height: 12; color: theme.side }
                        Row {
                            x: 12; anchors.verticalCenter: parent.verticalCenter; spacing: 8
                            Sym { anchors.verticalCenter: parent.verticalCenter; text: win.iconFor(tb.modelData.path); size: 17; fill: 1; color: tb.on ? theme.accent : theme.muted }
                            T { anchors.verticalCenter: parent.verticalCenter; width: tb.width - 76; text: win.titleFor(tb.modelData.path); font.pixelSize: 13; color: tb.on ? theme.fg : theme.muted }
                        }
                        MouseArea {
                            id: tma; anchors.fill: parent; hoverEnabled: true
                            acceptedButtons: Qt.LeftButton | Qt.MiddleButton
                            onClicked: e => e.button === Qt.MiddleButton ? win.closeTab(tb.index) : win.switchTab(tb.index)
                        }
                        Btn {
                            anchors.right: parent.right; anchors.rightMargin: 6; anchors.verticalCenter: parent.verticalCenter
                            width: 26; height: 26; flat: true; icon: "close"
                            visible: tb.on || tma.containsMouse
                            onClicked: win.closeTab(tb.index)
                        }
                    }
                }
                Btn { anchors.verticalCenter: parent.verticalCenter; width: 34; height: 34; flat: true; icon: "add"; tip: "Pestaña nueva (Ctrl+T)"; onClicked: win.newTab(win.special ? "devcenterx:home" : win.path) }
            }
            Row {
                anchors.right: parent.right; anchors.rightMargin: 8; anchors.verticalCenter: parent.verticalCenter; spacing: 2
                Repeater {
                    model: [["remove", () => win.showMinimized()], ["crop_square", () => win.visibility = win.visibility === Window.Maximized ? Window.Windowed : Window.Maximized], ["close", () => win.close()]]
                    Rectangle {
                        id: wb
                        required property var modelData
                        required property int index
                        width: 44; height: 32; radius: 8
                        color: wma.containsMouse ? (index === 2 ? "#E5484D" : theme.alpha(theme.fg, 0.08)) : "transparent"
                        Sym { anchors.centerIn: parent; text: wb.index === 1 && win.visibility === Window.Maximized ? "filter_none" : wb.modelData[0]; size: wb.index === 1 ? 16 : 19; color: wma.containsMouse && wb.index === 2 ? "white" : theme.fg }
                        MouseArea { id: wma; anchors.fill: parent; hoverEnabled: true; onClicked: wb.modelData[1]() }
                    }
                }
            }
        }

        // -------------------------------- navegación: ruta y búsqueda
        Rectangle {
            id: nav
            y: tabsBar.height; width: parent.width; height: 60; color: theme.side
            Row {
                x: 12; anchors.verticalCenter: parent.verticalCenter; spacing: 2
                Btn { flat: true; icon: "arrow_back"; tip: "Atrás (Alt+←)"; enabled_: win.tab.back.length > 0; onClicked: win.goBack() }
                Btn { flat: true; icon: "arrow_forward"; tip: "Adelante (Alt+→)"; enabled_: win.tab.fwd.length > 0; onClicked: win.goForward() }
                Btn { flat: true; icon: "arrow_upward"; tip: "Subir (Alt+↑)"; enabled_: !win.special && win.path !== "/"; onClicked: win.goUp() }
                Btn { flat: true; icon: "refresh"; tip: "Actualizar (F5)"; onClicked: win.reload() }
            }
            // ruta: trozos clicables; clic en el espacio libre (o Ctrl+L) para escribirla
            Rectangle {
                id: pathBar
                x: 176; anchors.verticalCenter: parent.verticalCenter
                width: parent.width - x - searchBox.width - 30; height: 40; radius: theme.pillR
                color: theme.card; border.width: 1; border.color: pathEdit.activeFocus ? theme.accent : theme.line
                property bool editing: false
                MouseArea { anchors.fill: parent; cursorShape: Qt.IBeamCursor; onClicked: pathBar.edit() }
                function edit() { if (win.special) return; editing = true; pathEdit.text = win.path; pathEdit.forceActiveFocus(); pathEdit.selectAll(); }
                Row {
                    visible: !pathBar.editing
                    x: 12; anchors.verticalCenter: parent.verticalCenter; spacing: 2
                    clip: true
                    width: parent.width - 24
                    Sym { anchors.verticalCenter: parent.verticalCenter; text: win.iconFor(win.path) === "folder" ? "folder_open" : win.iconFor(win.path); size: 18; fill: 1; color: theme.accent; width: 26 }
                    Repeater {
                        model: win.special ? [{ name: win.currentTitle, path: win.path }] : fm.crumbs(win.path)
                        Row {
                            required property var modelData
                            required property int index
                            spacing: 2
                            Sym { anchors.verticalCenter: parent.verticalCenter; visible: parent.index > 0; text: "chevron_right"; size: 18; color: theme.muted }
                            Rectangle {
                                anchors.verticalCenter: parent.verticalCenter
                                width: ct.implicitWidth + 16; height: 28; radius: 7
                                color: cma.containsMouse || cdrop.containsDrag ? theme.accentSoft : "transparent"
                                T { id: ct; anchors.centerIn: parent; text: parent.parent.modelData.name; font.pixelSize: 14 }
                                MouseArea { id: cma; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: win.go(parent.parent.modelData.path) }
                                DropArea { id: cdrop; anchors.fill: parent; enabled: !win.special; onDropped: d => browser.handleDrop(d, parent.parent.modelData.path) }
                            }
                        }
                    }
                }
                TextInput {
                    id: pathEdit
                    visible: pathBar.editing
                    anchors.fill: parent; anchors.leftMargin: 16; anchors.rightMargin: 16
                    verticalAlignment: TextInput.AlignVCenter
                    font.family: theme.font; font.pixelSize: 14; color: theme.fg
                    selectionColor: theme.accentStrong; selectedTextColor: theme.accentFg
                    clip: true
                    onAccepted: { pathBar.editing = false; win.go(fm.expand(text)); browser.forceActiveFocus(); }
                    Keys.onEscapePressed: { pathBar.editing = false; browser.forceActiveFocus(); }
                    onActiveFocusChanged: if (!activeFocus) pathBar.editing = false
                }
            }
            Rectangle {
                id: searchBox
                anchors.right: parent.right; anchors.rightMargin: 16; anchors.verticalCenter: parent.verticalCenter
                width: Math.min(340, parent.width * 0.26); height: 40; radius: theme.pillR
                color: theme.card; border.width: 1; border.color: search.activeFocus ? theme.accent : theme.line
                Sym { x: 12; anchors.verticalCenter: parent.verticalCenter; text: win.searching ? "progress_activity" : "search"; size: 19; color: theme.muted
                      RotationAnimation on rotation { running: win.searching; from: 0; to: 360; duration: 900; loops: Animation.Infinite } }
                TextInput {
                    id: search
                    anchors.fill: parent; anchors.leftMargin: 42; anchors.rightMargin: 36
                    verticalAlignment: TextInput.AlignVCenter
                    font.family: theme.font; font.pixelSize: 14; color: theme.fg
                    selectionColor: theme.accentStrong; selectedTextColor: theme.accentFg
                    clip: true
                    onTextChanged: searchTimer.restart()
                    onAccepted: { searchTimer.stop(); win.startSearch(text); }
                    Keys.onEscapePressed: { text = ""; browser.forceActiveFocus(); }
                    T {
                        anchors.verticalCenter: parent.verticalCenter
                        visible: !search.text
                        width: parent.width
                        text: "Buscar en " + (win.special ? (win.path === "devcenterx:search" ? win.titleFor(win.searchFolder) : "tu carpeta") : win.currentTitle)
                        color: theme.muted
                    }
                }
                Timer { id: searchTimer; interval: 450; onTriggered: if (search.text.trim().length >= 2 || (search.text === "" && win.path === "devcenterx:search")) win.startSearch(search.text) }
                Btn { visible: search.text !== ""; anchors.right: parent.right; anchors.rightMargin: 4; anchors.verticalCenter: parent.verticalCenter; width: 30; height: 30; flat: true; icon: "close"; onClicked: { search.text = ""; win.startSearch(""); } }
            }
        }

        // -------------------------------- barra de comandos
        Rectangle {
            id: cmd
            y: nav.y + nav.height; width: parent.width; height: 54; color: theme.side
            Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 1; color: theme.line }
            readonly property bool trash: win.path === "devcenterx:trash"
            Row {
                x: 12; anchors.verticalCenter: parent.verticalCenter; spacing: 6
                visible: !cmd.trash
                Btn { icon: "add"; label: "Nuevo"; primary: true; enabled_: !win.special
                      onClicked: { const p = mapToItem(null, 0, height + 6); menu.popup(p.x, p.y, [
                          { img: theme.folderIcon(""), text: "Carpeta", keys: "Ctrl+Mayús+N", run: win.newFolder },
                          { img: theme.icon("text-x-generic"), text: "Documento de texto", run: win.newFile }]); } }
                Rectangle { width: 1; height: 26; anchors.verticalCenter: parent.verticalCenter; color: theme.line }
                Btn { icon: "content_cut"; tip: "Cortar (Ctrl+X)"; enabled_: browser.selCount > 0 && !win.special || (win.special && browser.selCount > 0); onClicked: win.cut() }
                Btn { icon: "content_copy"; tip: "Copiar (Ctrl+C)"; enabled_: browser.selCount > 0; onClicked: win.copy() }
                Btn { icon: "content_paste"; tip: "Pegar (Ctrl+V)"; enabled_: fm.canPaste && !win.special; onClicked: win.paste() }
                Btn { icon: "drive_file_rename_outline"; tip: "Renombrar (F2)"; enabled_: browser.selCount === 1; onClicked: win.rename() }
                Btn { icon: "delete"; tip: "Enviar a la Papelera (Supr)"; enabled_: browser.selCount > 0; onClicked: win.del(false) }
                Rectangle { width: 1; height: 26; anchors.verticalCenter: parent.verticalCenter; color: theme.line }
                Btn { icon: "swap_vert"; label: "Ordenar"; onClicked: { const p = mapToItem(null, 0, height + 6); menu.popup(p.x, p.y, win.sortItems()); } }
                Btn { icon: fm.prefView === "list" ? "view_list" : "grid_view"; label: "Ver"; onClicked: { const p = mapToItem(null, 0, height + 6); menu.popup(p.x, p.y, win.viewItems()); } }
            }
            Row {
                x: 12; anchors.verticalCenter: parent.verticalCenter; spacing: 6
                visible: cmd.trash
                Btn { icon: "restore_from_trash"; label: "Restaurar"; primary: true; enabled_: browser.selCount > 0; onClicked: fm.restoreSelection() }
                Btn { icon: "delete_forever"; label: "Eliminar para siempre"; enabled_: browser.selCount > 0; onClicked: win.del(true) }
                Btn { icon: "delete_sweep"; label: "Vaciar la Papelera"; enabled_: browser.itemsCount > 0; onClicked: confirm.askEmpty() }
            }
            Row {
                anchors.right: parent.right; anchors.rightMargin: 12; anchors.verticalCenter: parent.verticalCenter; spacing: 6
                Btn { icon: fm.prefs.showHidden ? "visibility" : "visibility_off"; label: "Ocultos"; on: !!fm.prefs.showHidden; onClicked: fm.setShowHidden(!fm.prefs.showHidden) }
                Btn { icon: "dock_to_left"; label: "Detalles"; on: win.showDetails; onClicked: fm.setPref("details", !win.showDetails) }
            }
        }

        // -------------------------------- barra lateral
        Rectangle {
            id: sidebar
            y: cmd.y + cmd.height; width: 250; height: parent.height - y; color: theme.side
            Rectangle { anchors.right: parent.right; width: 1; height: parent.height; color: theme.line }
            component SideItem: Rectangle {
                id: si
                property string icon: ""
                property string img: ""
                property string text: ""
                property string target: ""
                property string kind: "builtin"
                property var entryData: ({})
                property bool on: target === "devcenterx:vault" ?
                    (win.path === target || win.isVaultPath) : win.path === target
                property bool eject: false
                signal clicked()
                signal contextClicked(real x, real y)
                signal ejectClicked()
                width: parent ? parent.width : 0; height: 36; radius: theme.serp ? 8 : 10
                color: on ? theme.accentSoft : sdrop.containsDrag ? theme.alpha(theme.accent, 0.25) : sma.containsMouse ? theme.alpha(theme.fg, 0.05) : "transparent"
                scale: sma.pressed ? 0.98 : sma.containsMouse ? 1.012 : 1
                Behavior on color { ColorAnimation { duration: 150; easing.type: Easing.OutCubic } }
                Behavior on scale { NumberAnimation { duration: 150; easing.type: Easing.OutCubic } }
                Rectangle { visible: si.on; anchors.verticalCenter: parent.verticalCenter; width: 3; height: 18; radius: 2; color: theme.accent }
                Image { visible: si.img !== ""; x: 12; anchors.verticalCenter: parent.verticalCenter; width: 22; height: 22; source: si.img; sourceSize: Qt.size(44, 44) }
                Sym { visible: si.img === ""; x: 12; anchors.verticalCenter: parent.verticalCenter; width: 22; text: si.icon; fill: si.on ? 1 : 0; color: si.on ? theme.accent : theme.fg }
                T { x: 44; anchors.verticalCenter: parent.verticalCenter; width: parent.width - 44 - (si.eject ? 38 : 10); text: si.text; font.weight: si.on ? Font.DemiBold : Font.Normal }
                MouseArea {
                    id: sma; anchors.fill: parent; hoverEnabled: true
                    acceptedButtons: Qt.LeftButton | Qt.RightButton
                    cursorShape: Qt.PointingHandCursor
                    onClicked: e => {
                        if (e.button === Qt.RightButton) {
                            const p = si.mapToItem(null, e.x, e.y);
                            si.contextClicked(p.x, p.y);
                        } else si.clicked();
                    }
                }
                Btn { visible: si.eject; anchors.right: parent.right; anchors.rightMargin: 4; anchors.verticalCenter: parent.verticalCenter; width: 30; height: 30; flat: true; icon: "eject"; tip: "Expulsar"; onClicked: si.ejectClicked() }
                DropArea { id: sdrop; anchors.fill: parent; enabled: si.target !== "" && si.target.indexOf("devcenterx:") !== 0; onDropped: d => browser.handleDrop(d, si.target) }
            }
            Flickable {
                id: sideScroll
                anchors.fill: parent
                contentWidth: width
                contentHeight: Math.max(height, side.childrenRect.height + 24)
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                interactive: false
                WheelHandler {
                    target: null
                    acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
                    onWheel: event => {
                        const delta = event.pixelDelta.y !== 0 ? event.pixelDelta.y : event.angleDelta.y * 0.42;
                        const maxY = Math.max(0, sideScroll.contentHeight - sideScroll.height);
                        sideScroll.contentY = Math.max(0, Math.min(maxY, sideScroll.contentY - delta));
                        event.accepted = true;
                    }
                }
                Column {
                    id: side
                    x: 10; y: 12; width: sidebar.width - 20; spacing: 2
                    SideItem { icon: "home"; text: "Inicio"; target: "devcenterx:home"; onClicked: win.go(target); onContextClicked: (x, y) => win.sidebarMenu(({ target: target }), kind, x, y) }
                    SideItem { icon: "schedule"; text: "Recientes"; target: "devcenterx:recent"; onClicked: win.go(target); onContextClicked: (x, y) => win.sidebarMenu(({ target: target }), kind, x, y) }
                    SideItem { icon: "star"; text: "Favoritos"; target: "devcenterx:favorites"; onClicked: win.go(target); onContextClicked: (x, y) => win.sidebarMenu(({ target: target }), kind, x, y) }
                    SideItem { icon: "shield_lock"; text: "Cofre cifrado"; target: "devcenterx:vault"; onClicked: win.openVaultSection(); onContextClicked: (x, y) => win.sidebarMenu(({ target: target }), kind, x, y) }
                    Item { width: 1; height: 10 }
                    T {
                        id: quickAccessTitle
                        x: 12; height: 22
                        text: theme.serp ? "ACCESOS RÁPIDOS" : "Accesos rápidos"
                        font.pixelSize: 11; font.weight: Font.Bold; color: theme.muted
                        MouseArea {
                            anchors.fill: parent
                            acceptedButtons: Qt.RightButton
                            onClicked: e => {
                                const p = quickAccessTitle.mapToItem(null, e.x, e.y);
                                win.quickAccessMenu(p.x, p.y);
                            }
                        }
                    }
                    Repeater {
                        model: fm.quickAccessPlaces
                        SideItem {
                            required property var modelData
                            kind: "place"; entryData: modelData
                            img: (fm.prefs, theme.icon((fm.folderIcon(modelData.path) || ("folder-" + theme.folderColor + (modelData.key ? "-" + modelData.key : ""))) + ",folder")); text: modelData.name; target: modelData.path
                            onClicked: win.go(target)
                            onContextClicked: (x, y) => win.sidebarMenu(entryData, kind, x, y)
                        }
                    }
                    Item { width: 1; height: 10 }
                    T { x: 12; height: 22; text: theme.serp ? "ESTE EQUIPO" : "Este equipo"; font.pixelSize: 11; font.weight: Font.Bold; color: theme.muted }
                    Repeater {
                        model: fm.drives
                        SideItem {
                            required property var modelData
                            kind: "drive"; entryData: modelData
                            img: theme.icon(modelData.icon + ",drive-harddisk"); text: modelData.name
                            target: modelData.mount
                            eject: modelData.removable && modelData.mount !== ""
                            onClicked: win.openDrive(modelData)
                            onContextClicked: (x, y) => win.sidebarMenu(entryData, kind, x, y)
                            onEjectClicked: { if (modelData.mount && win.path.indexOf(modelData.mount) === 0) win.go("devcenterx:home"); fm.eject(modelData.dev); }
                        }
                    }
                    Item { width: 1; height: 10 }
                    SideItem {
                        kind: "builtin"; img: theme.icon("user-trash-full,user-trash")
                        text: "Papelera"; target: "devcenterx:trash"; onClicked: win.go(target)
                        onContextClicked: (x, y) => win.sidebarMenu(({ target: "devcenterx:trash" }), kind, x, y)
                    }
                }
            }
        }

        // -------------------------------- contenido
        Item {
            id: content
            x: sidebar.width; y: sidebar.y
            width: parent.width - x - (details.visible ? details.width : 0); height: parent.height - y - status.height

            HomeView {
                id: home
                anchors.fill: parent
                visible: !win.storageOpen && win.path === "devcenterx:home"
                onGo: p => win.go(p)
                onOpenFile: p => win.openEntry({ path: p, dir: false })
                onOpenDrive: d => win.openDrive(d)
                onMenuFor: (e, x, y) => { browser.clear(); win.itemMenuHome(e, x, y); }
            }
            Rectangle {
                id: vaultFilesBar
                x: 10
                y: 7
                width: parent.width - 20
                height: 48
                radius: 13
                visible: !win.storageOpen && win.isVaultPath && win.path !== "devcenterx:vault"
                color: theme.side
                border.width: 1
                border.color: theme.alpha(theme.accent, 0.22)
                Row {
                    anchors.fill: parent
                    anchors.leftMargin: 9
                    anchors.rightMargin: 9
                    spacing: 8
                    Rectangle {
                        width: 30; height: 30
                        radius: 10
                        anchors.verticalCenter: parent.verticalCenter
                        color: theme.accentSoft
                        Sym { anchors.centerIn: parent; text: "shield_lock"; size: 17; color: theme.accent; fill: 1 }
                    }
                    Column {
                        width: Math.max(90, parent.width - 230)
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 1
                        T {
                            width: parent.width
                            text: win.currentVault ? win.currentVault.name : "Cofre cifrado"
                            font.pixelSize: 12
                            font.weight: Font.DemiBold
                        }
                        T {
                            width: parent.width
                            text: "Volumen cifrado activo · los cambios se cifran al guardarse"
                            font.pixelSize: 9
                            color: theme.muted
                            elide: Text.ElideRight
                        }
                    }
                    Btn {
                        anchors.verticalCenter: parent.verticalCenter
                        label: "Cofres"
                        icon: "apps"
                        height: 32
                        onClicked: win.go("devcenterx:vault")
                    }
                    Btn {
                        anchors.verticalCenter: parent.verticalCenter
                        label: "Bloquear"
                        icon: "lock"
                        height: 32
                        enabled_: !fm.vaultBusy
                        onClicked: win.lockCurrentVault()
                    }
                }
            }
            Browser {
                id: browser
                anchors.fill: parent
                anchors.topMargin: win.isVaultPath ? vaultFilesBar.height + 8 : 0
                visible: !win.storageOpen && win.path !== "devcenterx:home" && win.path !== "devcenterx:vault" && win.loadError === ""
                folder: win.special ? "" : win.path
                loading: win.directoryLoading || win.searching
                trashMode: win.path === "devcenterx:trash"
                searchMode: win.path === "devcenterx:search"
                emptyText: win.directoryLoading ? "Cargando carpeta…" : trashMode ? "La Papelera está vacía" : searchMode ? (win.searching ? "Buscando…" : "No encontré nada con «" + win.searchQuery + "»… supongo")
                         : win.path === "devcenterx:favorites" ? "Todavía no tienes favoritos" : win.path === "devcenterx:recent" ? "Nada reciente por aquí" : "Esta carpeta está vacía"
                emptyHint: win.directoryLoading ? "Leyendo el contenido en segundo plano." : trashMode ? "Lo que borres llega aquí y lo puedes recuperar." : searchMode ? "Busco en " + win.titleFor(win.searchFolder) + " y sus subcarpetas."
                         : win.path === "devcenterx:favorites" ? "Clic derecho en una carpeta → «Agregar a Favoritos»." : win.special ? "" : "Arrastra archivos aquí o usa «Nuevo»."
                onActivate: e => win.openEntry(e)
                onMenuAt: (e, x, y) => e ? win.itemMenu(e, x, y) : win.bgMenu(x, y)
                onDropped: (paths, dest, copy) => fm.transfer(paths, dest, !copy)
            }
            VaultView {
                id: vaultView
                anchors.fill: parent
                visible: !win.storageOpen && win.path === "devcenterx:vault"
                designTheme: theme
                vaults: fm.vaults
                currentPath: win.vaultReturnPath
                available: fm.vaultAvailable
                busy: fm.vaultBusy
                message: fm.vaultMessage
                onCreateRequested: (name, password, confirmation) => fm.createVault(name, password, confirmation)
                onUnlockRequested: (vaultId, password) => fm.unlockVault(vaultId, password)
                onLockRequested: vaultId => win.requestVaultLock(vaultId)
                onProtectRequested: (folder, password, confirmation) => fm.protectFolder(folder, password, confirmation)
                onOpenRequested: folder => win.go(folder, true, true)
            }
            StorageView {
                id: storageView
                anchors.fill: parent
                visible: win.storageOpen
                drive: win.storageDrive
                report: win.storageReport
                scanning: win.storageLoading
                mounting: win.storageMounting
                filesSeen: win.storageFilesSeen
                foldersSeen: win.storageFoldersSeen
                phase: win.storagePhase
                error: win.storageError
                onCloseRequested: win.closeStorage()
                onRefreshRequested: win.refreshStorage()
                onOpenPath: p => win.openStoragePath(p)
            }
            Column {
                anchors.centerIn: parent
                visible: !win.storageOpen && win.loadError !== "" && win.path !== "devcenterx:home"
                spacing: 10
                Sym { anchors.horizontalCenter: parent.horizontalCenter; text: "lock"; size: 56; color: theme.alpha(theme.fg, 0.3) }
                T { anchors.horizontalCenter: parent.horizontalCenter; text: win.loadError; font.pixelSize: 16; color: theme.muted }
            }
        }

        Details {
            id: details
            anchors.right: parent.right
            y: sidebar.y; width: 320; height: parent.height - y - status.height
            visible: !win.storageOpen && win.showDetails && win.path !== "devcenterx:home" && win.path !== "devcenterx:vault" && parent.width > 1000
            summary: win.selSummary
            folder: win.special ? "" : win.path
            onOpenEntry: e => win.openEntry(e)
            onCustomizeIcon: p => win.openIconPicker(p)
        }

        // -------------------------------- barra de estado
        Rectangle {
            id: status
            anchors.bottom: parent.bottom; width: parent.width; height: 34; color: theme.side
            Rectangle { width: parent.width; height: 1; color: theme.line }
            T {
                x: sidebar.width + 18; anchors.verticalCenter: parent.verticalCenter; font.pixelSize: 12; color: theme.muted
                text: {
                    if (win.storageOpen) return win.storageLoading ? "Analizando almacenamiento…" : win.storageReport.files !== undefined ? win.storageReport.files.toLocaleString() + " archivos analizados" : "Análisis de almacenamiento";
                    if (win.path === "devcenterx:home") return fm.quickAccessPlaces.length + " accesos rápidos · " + fm.drives.length + (fm.drives.length === 1 ? " disco" : " discos");
                    if (win.path === "devcenterx:vault") return fm.vaults.length + (fm.vaults.length === 1 ? " cofre protegido" : " cofres protegidos");
                    if (win.directoryLoading) return "Cargando carpeta…";
                    const n = browser.itemsCount;
                    let t = n === 1 ? "1 elemento" : n + " elementos";
                    if (browser.selCount > 0) t += " · " + browser.selCount + (browser.selCount === 1 ? " seleccionado" : " seleccionados") + " (" + fm.sizeText(browser.selSize) + ")";
                    return t;
                }
            }
            Row {
                anchors.right: parent.right; anchors.rightMargin: 14; anchors.verticalCenter: parent.verticalCenter; spacing: 6
                visible: !win.storageOpen && win.path !== "devcenterx:home" && win.path !== "devcenterx:vault"
                Btn { width: 28; height: 28; flat: true; icon: "view_list"; on: fm.prefView === "list"; tip: "Detalles"; onClicked: fm.setPref("view", "list") }
                Btn { width: 28; height: 28; flat: true; icon: "grid_view"; on: fm.prefView !== "list"; tip: "Íconos"; onClicked: fm.setPref("view", "grid") }
                // tamaño de los íconos
                Item {
                    width: 120; height: 28
                    visible: fm.prefView !== "list"
                    Rectangle {
                        id: zt
                        anchors.verticalCenter: parent.verticalCenter; width: parent.width; height: 4; radius: 2; color: theme.cardHi
                        readonly property real k: ((fm.prefIconSize || 1) - 0.6) / 1.0
                        Rectangle { width: parent.width * zt.k; height: 4; radius: 2; color: theme.accentStrong }
                        Rectangle { x: parent.width * zt.k - 6; anchors.verticalCenter: parent.verticalCenter; width: 12; height: 12; radius: 6; color: theme.fg }
                    }
                    MouseArea {
                        anchors.fill: parent
                        function set(x) { fm.setPref("iconSize", Math.round((0.6 + Math.max(0, Math.min(1, x / width))) * 20) / 20); }
                        onPressed: e => set(e.x)
                        onPositionChanged: e => { if (pressed) set(e.x); }
                    }
                }
            }
        }

        // -------------------------------- tareas en curso (copias, papelera…)
        Column {
            anchors.right: parent.right; anchors.bottom: status.top; anchors.margins: 18
            spacing: 10
            z: 50
            Repeater {
                model: fm.jobs
                Rectangle {
                    id: job
                    required property var modelData
                    width: 420; height: 104; radius: theme.r
                    color: theme.serp ? "#1A1318" : Qt.lighter(theme.card, 1.08)
                    border.width: 1; border.color: theme.serp ? theme.alpha(theme.accent, 0.3) : theme.alpha(theme.fg, 0.12)
                    Rectangle { z: -1; anchors.fill: parent; anchors.topMargin: 6; anchors.bottomMargin: -8; radius: parent.radius + 2; color: "black"; opacity: 0.25 }
                    Sym { x: 18; y: 18; text: "content_copy"; size: 26; color: theme.accent }
                    T { x: 58; y: 14; width: parent.width - 150; text: job.modelData.title; font.weight: Font.DemiBold }
                    T {
                        x: 58; y: 36; width: parent.width - 80
                        text: job.modelData.indeterminate
                            ? (job.modelData.phase || "Preparando…") + (job.modelData.parallel ? " · paralelo" : "") + (job.modelData.paused ? " · en pausa" : "")
                            : Math.round(job.modelData.frac * 100) + " %" + (job.modelData.left ? " · " + job.modelData.left : "") + (job.modelData.parallel ? " · paralelo" : "") + (job.modelData.paused ? " · en pausa" : "")
                        font.pixelSize: 12; color: theme.muted
                    }
                    T {
                        x: 58; y: 54; width: parent.width - 80
                        text: (job.modelData.label || "") + (job.modelData.label && job.modelData.detail ? " · " : "") + (job.modelData.detail || "")
                        font.pixelSize: 11; color: theme.muted; opacity: 0.9; elide: Text.ElideRight
                    }
                    Row {
                        anchors.right: parent.right; anchors.rightMargin: 10; y: 10; spacing: 2
                        visible: job.modelData.cancellable
                        Btn { width: 32; height: 32; flat: true; icon: job.modelData.paused ? "play_arrow" : "pause"; tip: job.modelData.paused ? "Seguir" : "Pausar"; onClicked: fm.pauseJob(job.modelData.id) }
                        Btn { width: 32; height: 32; flat: true; icon: "close"; tip: "Cancelar"; onClicked: fm.cancelJob(job.modelData.id) }
                    }
                    Rectangle {
                        id: progressTrack
                        x: 18; y: 80; width: parent.width - 36; height: 8; radius: 4
                        color: theme.cardHi; clip: true
                        Rectangle {
                            id: progressFill
                            property real sweepX: 0
                            x: job.modelData.indeterminate ? sweepX : 0
                            width: job.modelData.indeterminate ? Math.max(42, parent.width * 0.28) : Math.max(0, parent.width * job.modelData.frac)
                            height: 8; radius: 4
                            visible: job.modelData.indeterminate || job.modelData.frac > 0
                            Behavior on width { NumberAnimation { duration: 180 } }
                            NumberAnimation {
                                target: progressFill; property: "sweepX"
                                from: 0; to: Math.max(0, progressTrack.width - progressFill.width)
                                duration: 850; loops: Animation.Infinite
                                running: job.modelData.indeterminate && !job.modelData.paused
                            }
                            gradient: Gradient {
                                orientation: Gradient.Horizontal
                                GradientStop { position: 0; color: theme.serp ? "#F4A7C9" : "#4FD8FF" }
                                GradientStop { position: 1; color: theme.serp ? "#E07BAA" : "#B14DFF" }
                            }
                        }
                    }
                }
            }
        }

        // Sin refresco periódico de la carpeta destino durante la copia: eso
        // recreaba la vista cada segundo y trababa la ventana. El progreso va
        // en la tarjeta de tarea y la carpeta se refresca una vez al terminar.
        Rectangle {
            anchors.right: parent.right; anchors.bottom: status.top; anchors.margins: 18
            anchors.bottomMargin: 18 + (fm.jobs.length > 0 ? 118 : 0)
            width: 420; height: 52; radius: theme.r; z: 50
            visible: fm.failedTransferCount > 0
            color: theme.serp ? "#1A1318" : Qt.lighter(theme.card, 1.08)
            border.width: 1; border.color: theme.alpha(theme.accent, 0.3)
            T {
                x: 18; anchors.verticalCenter: parent.verticalCenter
                width: parent.width - 170
                text: fm.failedTransferCount + " elemento(s) no se pudieron transferir"
                font.pixelSize: 12; color: theme.fg; elide: Text.ElideRight
            }
            Btn {
                anchors.right: parent.right; anchors.rightMargin: 12
                anchors.verticalCenter: parent.verticalCenter
                icon: "replay"; label: "Reintentar"
                onClicked: fm.retryFailedTransfer()
            }
        }

        // GVfs/MTP no siempre emite eventos de carpeta por FUSE. Revalida con calma
        // la vista del teléfono, sin competir con lecturas ni transferencias activas.
        Timer {
            id: mtpDirectoryRefresh
            interval: 12000
            repeat: true
            running: !win.special && win.path.indexOf("/gvfs/mtp:host=") >= 0 &&
                     !fm.jobs.some(j => j.mtpTransfer) &&
                     !win.directoryLoading
            onTriggered: {
                if (!win.directoryLoading &&
                    !fm.jobs.some(j => j.mtpTransfer))
                    win.reload();
            }
        }

        // aviso corto
        Rectangle {
            anchors.horizontalCenter: content.horizontalCenter
            anchors.bottom: status.top; anchors.bottomMargin: 18
            width: tt.implicitWidth + 36; height: 42; radius: 21
            color: theme.serp ? "#2A2027" : "#2E2D3A"
            border.width: 1; border.color: theme.alpha(theme.accent, 0.3)
            opacity: win.toastText ? 1 : 0
            scale: win.toastText ? 1 : 0.9
            Behavior on opacity { NumberAnimation { duration: 160 } }
            Behavior on scale { NumberAnimation { duration: 200; easing.type: Easing.OutBack } }
            z: 60
            T { id: tt; anchors.centerIn: parent; text: win.toastText; color: "white"; font.pixelSize: 13 }
        }

        // -------------------------------- confirmar borrar para siempre
        Rectangle {
            id: confirm
            anchors.fill: parent
            z: 900
            color: Qt.rgba(0, 0, 0, 0.45)
            visible: count > 0 || emptying
            property int count: 0
            property bool emptying: false
            function askCount(n) { count = n; emptying = false; }
            function askEmpty() { count = 0; emptying = true; }
            MouseArea { anchors.fill: parent; onClicked: { confirm.count = 0; confirm.emptying = false; } }
            Rectangle {
                anchors.centerIn: parent
                width: 460; height: cc.implicitHeight + 48; radius: theme.r + 6
                color: theme.card; border.width: 1; border.color: theme.line
                MouseArea { anchors.fill: parent }
                Column {
                    id: cc
                    x: 24; y: 24; width: parent.width - 48; spacing: 12
                    Sym { text: "delete_forever"; size: 36; color: theme.danger }
                    T { width: parent.width; wrapMode: Text.WordWrap; font.pixelSize: 18; font.weight: Font.Bold
                        text: confirm.emptying ? "¿Vaciar la Papelera?" : confirm.count === 1 ? "¿Eliminar para siempre?" : "¿Eliminar " + confirm.count + " elementos para siempre?" }
                    T { width: parent.width; wrapMode: Text.WordWrap; color: theme.muted
                        text: "No se puede deshacer: no pasa por la Papelera." }
                    Row {
                        anchors.right: parent.right; spacing: 10
                        Btn { label: "Cancelar"; onClicked: { confirm.count = 0; confirm.emptying = false; } }
                        Btn { label: "Eliminar"; icon: "delete_forever"; primary: true
                              onClicked: { if (confirm.emptying) fm.emptyTrash(); else fm.deleteSelectionForever(); confirm.count = 0; confirm.emptying = false; } }
                    }
                }
            }
        }

        // Instalador Debian integrado: el doble clic revisa el paquete dentro de DevCenterX Files.
        Rectangle {
            id: debInstallerDialog
            anchors.fill: parent
            z: 1450
            visible: win.debInstallerOpen
            color: Qt.rgba(0, 0, 0, 0.58)
            MouseArea { anchors.fill: parent; onClicked: win.closeDebInstaller() }
            Rectangle {
                id: debInstallerCard
                anchors.centerIn: parent
                width: Math.min(parent.width - 36, 760)
                height: Math.min(parent.height - 36, 690)
                radius: theme.r + 8
                color: theme.card
                border.width: 1
                border.color: theme.line
                MouseArea { anchors.fill: parent; onClicked: {} }
                Column {
                    anchors.fill: parent
                    anchors.margins: 24
                    spacing: 13
                    Row {
                        width: parent.width
                        spacing: 12
                        Sym { text: "deployed_code"; size: 28; color: theme.accent; anchors.verticalCenter: parent.verticalCenter }
                        Column {
                            width: parent.width - 84
                            spacing: 2
                            T { text: "Instalador de paquetes"; font.pixelSize: 20; font.weight: Font.Bold; color: theme.fg }
                            T { text: "DevCenterX Files · revisión local con APT"; font.pixelSize: 12; color: theme.muted }
                        }
                        Btn { icon: "close"; tip: "Cerrar"; enabled_: !win.debInstallerBusy && !win.debAuthPending; onClicked: win.closeDebInstaller() }
                    }
                    Rectangle { width: parent.width; height: 1; color: theme.line }
                    Flickable {
                        id: debInstallerScroll
                        width: parent.width
                        height: Math.max(130, parent.height - 158)
                        clip: true
                        contentWidth: width
                        contentHeight: debInstallerBody.implicitHeight + 8
                        boundsBehavior: Flickable.StopAtBounds
                        Column {
                            id: debInstallerBody
                            width: parent.width
                            spacing: 12
                            Row {
                                width: parent.width
                                spacing: 10
                                Sym { text: win.debInstalled ? "check_circle" : "package_2"; size: 34; color: win.debInstalled ? theme.accent : theme.fg; anchors.verticalCenter: parent.verticalCenter }
                                Column {
                                    width: parent.width - 48
                                    spacing: 3
                                    T { width: parent.width; text: win.debInfo.package || win.debPath.split("/").pop(); font.pixelSize: 17; font.weight: Font.DemiBold; color: theme.fg; elide: Text.ElideRight }
                                    T { width: parent.width; text: win.debInfo.version ? ("Versión " + win.debInfo.version + " · " + (win.debInfo.architecture || "")) : "Analizando el paquete…"; font.pixelSize: 12; color: theme.muted }
                                }
                            }
                            Rectangle {
                                visible: win.debInstallerLoading
                                width: parent.width; height: 54; radius: theme.r
                                color: theme.alpha(theme.accent, 0.08)
                                Row {
                                    anchors.centerIn: parent
                                    spacing: 10
                                    Sym { text: "sync"; size: 19; color: theme.accent; anchors.verticalCenter: parent.verticalCenter }
                                    T { text: "Leyendo el paquete y calculando dependencias…"; color: theme.muted; font.pixelSize: 13; anchors.verticalCenter: parent.verticalCenter }
                                }
                            }
                            Column {
                                visible: !!win.debInfo.package && !win.debInstallerLoading
                                width: parent.width
                                spacing: 8
                                Row {
                                    spacing: 8
                                    Rectangle { radius: 12; color: theme.alpha(win.debInfo.action === "upgrade" ? theme.accent : theme.fg, 0.10); width: debActionText.implicitWidth + 20; height: 27
                                        T { id: debActionText; anchors.centerIn: parent; text: win.debInfo.actionLabel || "Paquete Debian"; font.pixelSize: 12; font.weight: Font.DemiBold; color: theme.accent }
                                    }
                                    T { text: win.debInfo.installedVersion ? ("Instalada: " + win.debInfo.installedVersion) : "No está instalada"; font.pixelSize: 12; color: theme.muted; anchors.verticalCenter: parent.verticalCenter }
                                }
                                T { width: parent.width; visible: !!win.debInfo.description; text: win.debInfo.description || ""; wrapMode: Text.WordWrap; maximumLineCount: 5; elide: Text.ElideRight; font.pixelSize: 13; color: theme.fg }
                                T { width: parent.width; visible: !!win.debInfo.depends; text: "Dependencias: " + (win.debInfo.depends || ""); wrapMode: Text.WordWrap; font.pixelSize: 12; color: theme.muted }
                                T { width: parent.width; visible: !!win.debInfo.recommends; text: "Recomendados: " + (win.debInfo.recommends || ""); wrapMode: Text.WordWrap; font.pixelSize: 12; color: theme.muted }
                                Rectangle {
                                    width: parent.width; height: 74; radius: theme.r
                                    color: theme.alpha(theme.accent, 0.08)
                                    Column { anchors.fill: parent; anchors.margins: 12; spacing: 4
                                        T { text: "Cambios previstos en el sistema"; font.pixelSize: 13; font.weight: Font.DemiBold; color: theme.fg }
                                        T { width: parent.width; text: win.debInfo.planSummary || "No hay cambios previstos"; font.pixelSize: 13; color: theme.accent; wrapMode: Text.WordWrap }
                                        T { width: parent.width; text: "APT resolverá las dependencias; no se permitirá eliminar otros paquetes."; font.pixelSize: 11; color: theme.muted; wrapMode: Text.WordWrap }
                                    }
                                }
                                T { width: parent.width; text: "Detalle de APT"; font.pixelSize: 13; font.weight: Font.DemiBold; color: theme.fg }
                                Rectangle {
                                    width: parent.width; height: 142; radius: theme.r
                                    color: theme.alpha(theme.fg, 0.045); border.width: 1; border.color: theme.line
                                    Flickable {
                                        anchors.fill: parent; anchors.margins: 10; clip: true
                                        contentWidth: width; contentHeight: debPlanText.implicitHeight
                                        T { id: debPlanText; width: parent.width; text: win.debInfo.planText || "APT todavía no ha generado un plan."; font.pixelSize: 11; color: theme.muted; wrapMode: Text.WordWrap }
                                    }
                                }
                            }
                            Rectangle {
                                visible: !!win.debInfo.warning && !win.debInstallerLoading
                                width: parent.width; height: debWarningText.implicitHeight + 22; radius: theme.r
                                color: theme.alpha(theme.danger, 0.09)
                                Row { anchors.fill: parent; anchors.margins: 10; spacing: 8
                                    Sym { text: "warning"; size: 18; color: theme.danger }
                                    T { id: debWarningText; width: parent.width - 34; text: win.debInfo.warning || ""; font.pixelSize: 12; color: theme.fg; wrapMode: Text.WordWrap }
                                }
                            }
                            T {
                                width: parent.width
                                text: "Seguridad: un paquete .deb puede ejecutar scripts con privilegios de administrador. Instala únicamente archivos de fuentes en las que confíes."
                                font.pixelSize: 11; color: theme.muted; wrapMode: Text.WordWrap
                            }
                            Rectangle {
                                visible: win.debInstallerBusy
                                width: parent.width; height: 124; radius: theme.r
                                color: theme.alpha(theme.fg, 0.045); border.width: 1; border.color: theme.line
                                Column { anchors.fill: parent; anchors.margins: 10; spacing: 6
                                    Row {
                                        spacing: 8
                                        Sym { text: "downloading"; size: 18; color: theme.accent }
                                        T { text: "Instalando con APT…"; font.pixelSize: 13; font.weight: Font.DemiBold; color: theme.fg }
                                    }
                                    Flickable { width: parent.width; height: 72; clip: true; contentWidth: width; contentHeight: debInstallLogText.implicitHeight
                                        T { id: debInstallLogText; width: parent.width; text: win.debInstallLog || "Preparando la transacción…"; font.pixelSize: 10; color: theme.muted; wrapMode: Text.WordWrap }
                                    }
                                }
                            }
                            Rectangle {
                                visible: win.debInstalled && !!win.debInstallLog
                                width: parent.width; height: 1; color: theme.line
                            }
                            Rectangle {
                                visible: !!win.debError
                                width: parent.width; height: debErrorText.implicitHeight + 22; radius: theme.r
                                color: theme.alpha(theme.danger, 0.10)
                                T { id: debErrorText; anchors.fill: parent; anchors.margins: 10; text: win.debError; font.pixelSize: 12; color: theme.fg; wrapMode: Text.WordWrap }
                            }
                            T { visible: win.debInstalled; width: parent.width; text: "El paquete terminó de instalarse correctamente."; font.pixelSize: 13; font.weight: Font.DemiBold; color: theme.accent }
                        }
                    }
                    Row {
                        width: parent.width
                        spacing: 10
                        Item { width: 1; height: 1 }
                        Item { width: parent.width - installCancel.implicitWidth - installAction.implicitWidth - 10; height: 1 }
                        Btn { id: installCancel; label: win.debInstalled ? "Cerrar" : "Cancelar"; enabled_: !win.debInstallerBusy && !win.debAuthPending; onClicked: win.closeDebInstaller() }
                        Btn {
                            id: installAction
                            visible: !win.debInstalled
                            label: win.debInstallerBusy ? "Instalando…" : win.debAuthPending ? "Esperando autorización…" : "Autorizar e instalar"
                            icon: win.debInstallerBusy ? "sync" : "install_desktop"
                            primary: true
                            enabled_: !!win.debInfo.canInstall && !win.debInstallerLoading && !win.debInstallerBusy && !win.debAuthPending
                            onClicked: win.requestDebInstall()
                        }
                    }
                }
            }
        }

        Menu { id: menu }

        // Orden visual de accesos rápidos: arrastrar y soltar con guardado inmediato.
        Rectangle {
            id: quickOrderDialog
            anchors.fill: parent
            z: 1100
            visible: win.quickOrderOpen
            color: Qt.rgba(0, 0, 0, 0.58)
            MouseArea { anchors.fill: parent; onClicked: win.quickOrderOpen = false }

            Rectangle {
                id: quickOrderPanel
                anchors.centerIn: parent
                width: Math.min(580, parent.width - 32)
                height: Math.min(180 + Math.min(quickOrderModel.count, 8) * 55, parent.height - 32)
                radius: 18
                color: theme.card
                border.width: 1
                border.color: theme.alpha(theme.fg, 0.13)
                clip: true
                MouseArea { anchors.fill: parent }

                Column {
                    anchors.fill: parent
                    anchors.margins: 20
                    spacing: 10

                    Row {
                        width: parent.width
                        height: 42
                        spacing: 10
                        Column {
                            anchors.verticalCenter: parent.verticalCenter
                            width: parent.width - 48
                            spacing: 2
                            T { text: "Ordenar accesos rápidos"; font.pixelSize: 18; font.weight: Font.DemiBold }
                            T { text: "Mantén pulsada el asa de puntos y arrastra"; color: theme.muted; font.pixelSize: 11 }
                        }
                        Btn {
                            width: 36; height: 36; flat: true
                            icon: "close"; tip: "Cerrar"
                            onClicked: win.quickOrderOpen = false
                        }
                    }
                    Rectangle { width: parent.width; height: 1; color: theme.line }
                    ListView {
                        id: quickOrderList
                        width: parent.width
                        height: Math.min(440, Math.max(50, quickOrderModel.count * 55))
                        clip: true
                        spacing: 5
                        model: quickOrderModel
                        boundsBehavior: Flickable.StopAtBounds
                        displaced: Transition {
                            NumberAnimation { properties: "y"; duration: 150; easing.type: Easing.OutCubic }
                        }
                        delegate: DropArea {
                            id: quickOrderRow
                            required property int index
                            required property string name
                            required property string path
                            required property string img
                            width: quickOrderList.width
                            height: 50
                            onEntered: drag => win.moveQuickOrder(drag.source.itemPath, quickOrderRow.index)

                            Rectangle {
                                id: quickOrderVisual
                                x: 2; y: 2
                                width: quickOrderRow.width - 4
                                height: quickOrderRow.height - 4
                                radius: 10
                                color: quickOrderRow.containsDrag ? theme.accentSoft : theme.side
                                border.width: 1
                                border.color: quickOrderRow.containsDrag ? theme.alpha(theme.accent, 0.55) : theme.line
                                Drag.active: quickOrderHandle.drag.active
                                Drag.source: quickOrderHandle
                                Drag.hotSpot.x: width - 24
                                Drag.hotSpot.y: height / 2
                                states: State {
                                    when: quickOrderHandle.drag.active
                                    ParentChange { target: quickOrderVisual; parent: quickOrderList }
                                    PropertyChanges { target: quickOrderVisual; z: 1400; opacity: 0.92 }
                                }
                                Row {
                                    anchors.fill: parent
                                    anchors.leftMargin: 12
                                    anchors.rightMargin: 8
                                    spacing: 10
                                    Image {
                                        width: 28; height: 28
                                        anchors.verticalCenter: parent.verticalCenter
                                        source: quickOrderRow.img
                                        sourceSize: Qt.size(56, 56)
                                    }
                                    T {
                                        width: parent.width - 82
                                        height: parent.height
                                        verticalAlignment: Text.AlignVCenter
                                        text: quickOrderRow.name
                                        font.pixelSize: 13
                                        elide: Text.ElideMiddle
                                    }
                                    Item { width: 1; height: 1 }
                                }
                            }
                            MouseArea {
                                id: quickOrderHandle
                                x: quickOrderRow.width - 48
                                y: 2
                                width: 44
                                height: quickOrderRow.height - 4
                                property string itemPath: quickOrderRow.path
                                property bool moved: false
                                hoverEnabled: true
                                cursorShape: drag.active ? Qt.ClosedHandCursor : Qt.OpenHandCursor
                                drag.target: quickOrderVisual
                                drag.axis: Drag.YAxis
                                onPressed: moved = false
                                onPositionChanged: if (drag.active) moved = true
                                onReleased: {
                                    if (quickOrderVisual.Drag.target !== null) quickOrderVisual.Drag.drop();
                                    if (moved) win.saveQuickOrder();
                                    moved = false;
                                }
                                Sym {
                                    anchors.centerIn: parent
                                    text: "drag_indicator"
                                    size: 22
                                    color: quickOrderHandle.containsMouse ? theme.accent : theme.muted
                                }
                            }
                        }
                    }
                    Rectangle { width: parent.width; height: 1; color: theme.line }
                    Row {
                        width: parent.width
                        height: 38
                        Item { width: parent.width - 92; height: 1 }
                        Btn {
                            width: 92
                            label: "Listo"
                            icon: "check"
                            primary: true
                            onClicked: win.quickOrderOpen = false
                        }
                    }
                }
            }
        }

        // Selector de iconos: categorías, cuadrícula ordenada y color independiente.
        Rectangle {
            id: iconDialog
            anchors.fill: parent
            z: 1200
            visible: win.iconDialogOpen
            color: Qt.rgba(0, 0, 0, 0.62)
            MouseArea { anchors.fill: parent; onClicked: win.iconDialogOpen = false }

            Rectangle {
                id: iconPanel
                anchors.centerIn: parent
                width: Math.min(1040, parent.width - 32)
                height: Math.min(win.iconColorsOpen ? 840 : 720, parent.height - 24)
                radius: 18
                color: theme.card
                border.width: 1
                border.color: theme.alpha(theme.fg, 0.13)
                clip: true
                MouseArea { anchors.fill: parent }

                Column {
                    anchors.fill: parent
                    anchors.margins: 20
                    spacing: 8

                    Row {
                        width: parent.width
                        height: 44
                        spacing: 10
                        Column {
                            anchors.verticalCenter: parent.verticalCenter
                            width: parent.width - 50
                            spacing: 3
                            T {
                                text: "Personalizar icono"
                                font.pixelSize: 18
                                font.weight: Font.DemiBold
                            }
                            T {
                                width: parent.width
                                text: win.iconTargetPath.split("/").pop() || win.iconTargetPath
                                color: theme.muted
                                font.pixelSize: 11
                                elide: Text.ElideMiddle
                            }
                        }
                        Btn {
                            width: 36
                            height: 36
                            anchors.verticalCenter: parent.verticalCenter
                            flat: true
                            icon: "close"
                            tip: "Cerrar"
                            onClicked: win.iconDialogOpen = false
                        }
                    }

                    Rectangle { width: parent.width; height: 1; color: theme.line }

                    Row {
                        width: parent.width
                        height: 54
                        spacing: 12
                        Rectangle {
                            width: 52
                            height: 52
                            radius: 12
                            color: theme.bg
                            border.width: 1
                            border.color: theme.line
                            Image {
                                anchors.centerIn: parent
                                width: 42
                                height: 42
                                source: theme.icon(win.iconDraft + ",folder")
                                sourceSize: Qt.size(76, 76)
                                asynchronous: true
                            }
                        }
                        Column {
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 3
                            T {
                                text: (win.selectedIconFamily.label || "Carpeta") + " · " +
                                      fm.folderIconLabel(win.iconDraft).split(" · ").slice(-1)[0]
                                font.pixelSize: 13
                                font.weight: Font.DemiBold
                                color: theme.fg
                            }
                            T {
                                text: "Vista previa"
                                color: theme.muted
                                font.pixelSize: 11
                            }
                        }
                    }

                    Column {
                        width: parent.width
                        height: win.iconColorsOpen ? 300 : 400
                        spacing: 8

                        Rectangle {
                            width: parent.width
                            height: 38
                            radius: 10
                            color: theme.bg
                            border.width: 1
                            border.color: iconSearchInput.activeFocus ? theme.accent : theme.line
                            Sym {
                                x: 11
                                anchors.verticalCenter: parent.verticalCenter
                                text: "search"
                                size: 17
                                color: theme.muted
                            }
                            T {
                                x: 37
                                anchors.verticalCenter: parent.verticalCenter
                                visible: iconSearchInput.text.length === 0
                                text: "Buscar en todas las categorías"
                                color: theme.muted
                                font.pixelSize: 12
                            }
                            TextInput {
                                id: iconSearchInput
                                x: 37
                                anchors.verticalCenter: parent.verticalCenter
                                width: parent.width - 48
                                height: parent.height - 4
                                verticalAlignment: TextInput.AlignVCenter
                                color: theme.fg
                                selectionColor: theme.accent
                                selectedTextColor: theme.accentFg
                                font.family: theme.font
                                font.pixelSize: 12
                                selectByMouse: true
                                text: win.iconSearch
                                onTextChanged: win.iconSearch = text
                            }
                        }

                        Flickable {
                            id: iconSectionsScroller
                            width: parent.width
                            height: parent.height - 46
                            clip: true
                            contentWidth: width
                            contentHeight: iconSectionsColumn.implicitHeight
                            boundsBehavior: Flickable.StopAtBounds
                            interactive: contentHeight > height
                            WheelHandler {
                                target: null
                                acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
                                onWheel: event => {
                                    const delta = event.pixelDelta.y !== 0 ? event.pixelDelta.y : event.angleDelta.y * 0.42;
                                    const maxY = Math.max(0, iconSectionsScroller.contentHeight - iconSectionsScroller.height);
                                    iconSectionsScroller.contentY = Math.max(0, Math.min(maxY, iconSectionsScroller.contentY - delta));
                                    event.accepted = true;
                                }
                            }

                            Column {
                                id: iconSectionsColumn
                                width: iconSectionsScroller.width
                                spacing: 15

                                Repeater {
                                    model: fm.folderIconCategories
                                    delegate: Column {
                                        id: iconSection
                                        required property var modelData
                                        property var visibleRecords: {
                                            const term = win.iconSearch.trim().toLowerCase();
                                            if (!term) return modelData.records;
                                            return modelData.records.filter(function(record) {
                                                return (record.label + " " + record.defaultName).toLowerCase().includes(term);
                                            });
                                        }
                                        width: iconSectionsColumn.width
                                        spacing: 7
                                        visible: visibleRecords.length > 0

                                        Row {
                                            width: parent.width
                                            height: 25
                                            spacing: 8
                                            Sym {
                                                anchors.verticalCenter: parent.verticalCenter
                                                text: modelData.icon
                                                size: 17
                                                color: theme.accent
                                            }
                                            T {
                                                anchors.verticalCenter: parent.verticalCenter
                                                text: modelData.name
                                                font.pixelSize: 13
                                                font.weight: Font.DemiBold
                                                color: theme.fg
                                            }
                                            Rectangle {
                                                anchors.verticalCenter: parent.verticalCenter
                                                width: sectionCount.implicitWidth + 14
                                                height: 19
                                                radius: 9
                                                color: theme.bg
                                                border.width: 1
                                                border.color: theme.line
                                                T {
                                                    id: sectionCount
                                                    anchors.centerIn: parent
                                                    text: iconSection.visibleRecords.length.toString()
                                                    font.pixelSize: 9
                                                    color: theme.muted
                                                }
                                            }
                                        }

                                        GridView {
                                            id: iconSectionGrid
                                            property int columnsCount: width >= 900 ? 7 : width >= 720 ? 6 : width >= 520 ? 5 : 4
                                            width: parent.width
                                            height: iconSection.visibleRecords.length > 0
                                                ? Math.ceil(iconSection.visibleRecords.length / columnsCount) * cellHeight : 0
                                            cellWidth: Math.floor(width / columnsCount)
                                            cellHeight: 88
                                            model: iconSection.visibleRecords
                                            clip: false
                                            interactive: false
                                            reuseItems: true
                                            boundsBehavior: Flickable.StopAtBounds

                                            delegate: Rectangle {
                                                required property var modelData
                                                width: iconSectionGrid.cellWidth - 7
                                                height: 81
                                                radius: 10
                                                color: win.selectedIconFamily.id === modelData.id
                                                    ? theme.accentSoft
                                                    : familyMouse.containsMouse ? theme.alpha(theme.fg, 0.055) : theme.bg
                                                border.width: win.selectedIconFamily.id === modelData.id ? 1.5 : 1
                                                border.color: win.selectedIconFamily.id === modelData.id ? theme.accent : theme.line
                                                Behavior on color { ColorAnimation { duration: 120 } }
                                                Behavior on border.color { ColorAnimation { duration: 120 } }

                                                Column {
                                                    anchors.fill: parent
                                                    anchors.margins: 5
                                                    spacing: 3
                                                    Image {
                                                        anchors.horizontalCenter: parent.horizontalCenter
                                                        width: 42
                                                        height: 42
                                                        source: theme.icon(modelData.defaultName + ",folder")
                                                        sourceSize: Qt.size(84, 84)
                                                        asynchronous: true
                                                    }
                                                    T {
                                                        width: parent.width
                                                        text: modelData.label
                                                        horizontalAlignment: Text.AlignHCenter
                                                        font.pixelSize: 10
                                                        font.weight: win.selectedIconFamily.id === modelData.id ? Font.DemiBold : Font.Medium
                                                        color: theme.fg
                                                        elide: Text.ElideRight
                                                    }
                                                }
                                                Rectangle {
                                                    visible: win.selectedIconFamily.id === modelData.id
                                                    anchors.top: parent.top
                                                    anchors.right: parent.right
                                                    anchors.margins: 4
                                                    width: 16
                                                    height: 16
                                                    radius: 8
                                                    color: theme.accentStrong
                                                    Sym {
                                                        anchors.centerIn: parent
                                                        text: "check"
                                                        size: 10
                                                        color: theme.accentFg
                                                    }
                                                }
                                                MouseArea {
                                                    id: familyMouse
                                                    anchors.fill: parent
                                                    hoverEnabled: true
                                                    cursorShape: Qt.PointingHandCursor
                                                    onClicked: win.selectIconFamily(modelData)
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }

                    Btn {
                        width: parent.width
                        height: 36
                        icon: "palette"
                        visible: (win.selectedIconFamily.variants || []).length > 1
                        label: win.iconColorsOpen ? "Ocultar colores" : "Color · " + win.activeIconVariant().label
                        primary: win.iconColorsOpen
                        enabled_: (win.selectedIconFamily.variants || []).length > 1
                        onClicked: win.iconColorsOpen = !win.iconColorsOpen
                    }

                    Rectangle {
                        width: parent.width
                        height: win.iconColorsOpen ? 268 : 0
                        visible: win.iconColorsOpen
                        radius: 15
                        color: theme.bg
                        border.width: 1
                        border.color: theme.line
                        clip: true

                        Column {
                            anchors.fill: parent
                            anchors.margins: 11
                            spacing: 8

                            Rectangle {
                                width: parent.width
                                height: 44
                                radius: 11
                                color: theme.alpha(theme.accent, 0.09)
                                border.width: 1
                                border.color: theme.alpha(theme.accent, 0.22)
                                Row {
                                    anchors.fill: parent
                                    anchors.leftMargin: 9
                                    anchors.rightMargin: 10
                                    spacing: 9
                                    Rectangle {
                                        width: 32
                                        height: 32
                                        radius: 9
                                        anchors.verticalCenter: parent.verticalCenter
                                        color: theme.card
                                        border.width: 1
                                        border.color: theme.line
                                        Image {
                                            anchors.centerIn: parent
                                            width: 25
                                            height: 25
                                            source: theme.icon(win.iconDraft + ",folder")
                                            sourceSize: Qt.size(50, 50)
                                            asynchronous: true
                                        }
                                    }
                                    Column {
                                        anchors.verticalCenter: parent.verticalCenter
                                        spacing: 2
                                        T {
                                            text: "COLOR DE CARPETA"
                                            font.pixelSize: 10
                                            font.weight: Font.DemiBold
                                            color: theme.fg
                                        }
                                        T {
                                            text: "Personaliza el tono del icono"
                                            font.pixelSize: 9
                                            color: theme.muted
                                        }
                                    }
                                    Item { width: Math.max(0, parent.width - 245); height: 1 }
                                    Rectangle {
                                        width: selectedColorLabel.implicitWidth + 35
                                        height: 26
                                        radius: 9
                                        anchors.verticalCenter: parent.verticalCenter
                                        color: theme.card
                                        border.width: 1
                                        border.color: theme.alpha(theme.accent, 0.3)
                                        Row {
                                            anchors.centerIn: parent
                                            spacing: 6
                                            Rectangle {
                                                width: 14
                                                height: 14
                                                radius: 7
                                                anchors.verticalCenter: parent.verticalCenter
                                                color: win.activeIconVariant().hex || "#4389D5"
                                                border.width: win.activeIconVariant().color === "white" ? 1 : 0
                                                border.color: theme.line
                                            }
                                            T {
                                                id: selectedColorLabel
                                                anchors.verticalCenter: parent.verticalCenter
                                                text: win.activeIconVariant().label || "Original"
                                                font.pixelSize: 10
                                                font.weight: Font.DemiBold
                                                color: theme.accent
                                            }
                                        }
                                    }
                                }
                            }

                            GridView {
                                id: iconColorGrid
                                width: parent.width
                                height: 192
                                cellWidth: Math.floor(width / 5)
                                cellHeight: 39
                                model: win.selectedIconFamily.variants || []
                                clip: true
                                interactive: false
                                boundsBehavior: Flickable.StopAtBounds

                                delegate: Rectangle {
                                    required property var modelData
                                    width: iconColorGrid.cellWidth - 7
                                    height: 34
                                    radius: 10
                                    color: win.iconDraft === modelData.name ? theme.accentSoft
                                          : colorMouse.containsMouse ? theme.alpha(theme.fg, 0.075) : theme.card
                                    border.width: win.iconDraft === modelData.name ? 1.5 : 1
                                    border.color: win.iconDraft === modelData.name ? theme.accent : theme.line
                                    Behavior on color { ColorAnimation { duration: 110 } }
                                    Behavior on border.color { ColorAnimation { duration: 110 } }

                                    Row {
                                        anchors.fill: parent
                                        anchors.leftMargin: 8
                                        anchors.rightMargin: 6
                                        spacing: 8
                                        Item {
                                            width: 20
                                            height: 20
                                            anchors.verticalCenter: parent.verticalCenter
                                            Image {
                                                anchors.centerIn: parent
                                                width: 20
                                                height: 20
                                                visible: modelData.color === "original"
                                                source: visible ? theme.icon(modelData.name + ",folder") : ""
                                                sourceSize: Qt.size(40, 40)
                                                asynchronous: true
                                            }
                                            Rectangle {
                                                anchors.centerIn: parent
                                                width: 16
                                                height: 16
                                                radius: 8
                                                visible: modelData.color !== "original"
                                                color: modelData.hex
                                                border.width: modelData.color === "white" ? 1 : 0
                                                border.color: theme.line
                                            }
                                        }
                                        T {
                                            anchors.verticalCenter: parent.verticalCenter
                                            width: parent.width - 32
                                            text: modelData.label
                                            font.pixelSize: 10
                                            font.weight: win.iconDraft === modelData.name ? Font.DemiBold : Font.Medium
                                            color: win.iconDraft === modelData.name ? theme.accent : theme.fg
                                            elide: Text.ElideRight
                                        }
                                    }
                                    Sym {
                                        anchors.right: parent.right
                                        anchors.top: parent.top
                                        anchors.margins: 3
                                        visible: win.iconDraft === modelData.name
                                        text: "check-circle"
                                        size: 11
                                        color: theme.accent
                                    }
                                    MouseArea {
                                        id: colorMouse
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: win.selectIconVariant(modelData)
                                    }
                                }
                            }
                        }
                    }

                    Row {
                        width: parent.width
                        height: 44
                        spacing: 10
                        Item { width: parent.width - 216; height: 1 }
                        Btn {
                            width: 94
                            height: 38
                            label: "Cancelar"
                            onClicked: win.iconDialogOpen = false
                        }
                        Btn {
                            width: 102
                            height: 38
                            label: "Aplicar"
                            icon: "check"
                            primary: true
                            onClicked: win.applyFolderIcon()
                        }
                    }
                }
            }
        }
    }

    // -------------------------------- propiedades de unidades externas
    Rectangle {
        id: drivePropertiesOverlay
        anchors.fill: parent
        visible: win.drivePropertiesOpen
        z: 500
        color: "#A0000000"

        // Un clic fuera del panel cierra Propiedades; antes este MouseArea
        // interceptaba el clic y no ejecutaba ninguna acción.
        MouseArea {
            anchors.fill: parent
            onClicked: {
                if (!win.driveResetRunning && !win.driveRenameRunning) {
                    win.driveResetConfirmOpen = false;
                    win.driveRenameOpen = false;
                    win.driveFormatStep = 0;
                    win.drivePropertiesOpen = false;
                }
            }
        }

        Rectangle {
            id: drivePropertiesCard
            property real drawerOffset: 28
            width: Math.min(480, parent.width - 24)
            height: parent.height - 24
            anchors.right: parent.right
            anchors.rightMargin: 12
            anchors.verticalCenter: parent.verticalCenter
            radius: 22
            transform: Translate { x: drivePropertiesCard.drawerOffset }
            Behavior on drawerOffset { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
            Connections {
                target: win
                function onDrivePropertiesOpenChanged() {
                    drivePropertiesCard.drawerOffset = win.drivePropertiesOpen ? 0 : 28;
                }
            }
            color: theme.bg
            border.width: 1
            border.color: theme.line

            MouseArea { anchors.fill: parent }

            Column {
                anchors.fill: parent
                anchors.margins: 20
                spacing: 12

                Row {
                    width: parent.width
                    height: 48
                    spacing: 12
                    Rectangle {
                        width: 44; height: 44; radius: 13
                        color: theme.side
                        anchors.verticalCenter: parent.verticalCenter
                        Image {
                            anchors.centerIn: parent
                            width: 30; height: 30
                            source: theme.icon((win.driveProperties.icon || "drive-removable-media-usb-pendrive") + ",drive-harddisk")
                            sourceSize: Qt.size(60, 60)
                        }
                    }
                    Column {
                        width: parent.width - 104
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 3
                        T {
                            width: parent.width
                            text: "Propiedades"
                            font.pixelSize: 20
                            font.weight: Font.Bold
                            color: theme.fg
                        }
                        T {
                            width: parent.width
                            text: (win.driveProperties.name || "Dispositivo") + "  ·  " + (win.driveProperties.status || "Unidad externa")
                            font.pixelSize: 12
                            color: theme.muted
                            elide: Text.ElideRight
                        }
                    }
                    Btn {
                        width: 36; height: 36
                        flat: true
                        icon: "close"
                        tip: "Cerrar propiedades"
                        anchors.verticalCenter: parent.verticalCenter
                        onClicked: {
                            win.driveResetConfirmOpen = false;
                            win.driveRenameOpen = false;
                            win.driveFormatStep = 0;
                            win.drivePropertiesOpen = false;
                        }
                    }
                }

                Rectangle { width: parent.width; height: 1; color: theme.line }

                Row {
                    id: drivePropertiesTabs
                    width: parent.width
                    height: 38
                    spacing: 8
                    Btn {
                        width: (parent.width - 8) / 2
                        height: 36
                        label: "Home"
                        icon: "home"
                        on: win.drivePropertiesTab === "home"
                        onClicked: {
                            win.drivePropertiesTab = "home";
                            drivePropertiesScroll.contentY = 0;
                        }
                    }
                    Btn {
                        width: (parent.width - 8) / 2
                        height: 36
                        label: "Herramientas"
                        icon: "tune"
                        on: win.drivePropertiesTab === "tools"
                        onClicked: {
                            win.drivePropertiesTab = "tools";
                            drivePropertiesScroll.contentY = 0;
                        }
                    }
                }

                Flickable {
                    id: drivePropertiesScroll
                    width: parent.width
                    height: Math.max(150, parent.height - 180)
                    clip: true
                    contentWidth: width
                    contentHeight: drivePropertiesContent.implicitHeight
                    boundsBehavior: Flickable.StopAtBounds

                    Column {
                        id: drivePropertiesContent
                        width: drivePropertiesScroll.width
                        spacing: 12

                        Rectangle {
                            width: parent.width
                            height: 52
                            radius: 13
                            color: theme.side
                            border.width: 1
                            border.color: theme.line
                            Row {
                                anchors.fill: parent
                                anchors.leftMargin: 13
                                anchors.rightMargin: 13
                                spacing: 10
                                Rectangle {
                                    width: 30; height: 30; radius: 9
                                    anchors.verticalCenter: parent.verticalCenter
                                    color: theme.accentSoft
                                    Sym { anchors.centerIn: parent; text: win.driveProperties.available === false ? "error_outline" : "check_circle"; color: theme.accent; size: 19 }
                                }
                                Column {
                                    width: parent.width - 108
                                    anchors.verticalCenter: parent.verticalCenter
                                    spacing: 2
                                    T {
                                        width: parent.width
                                        text: win.driveProperties.available === false ? "Unidad no disponible" : (win.driveProperties.mount ? "Unidad conectada y montada" : "Unidad detectada · sin montar")
                                        color: theme.fg
                                        font.pixelSize: 13
                                        font.weight: Font.DemiBold
                                    }
                                    T {
                                        width: parent.width
                                        text: win.driveProperties.status || win.driveProperties.text || "Dispositivo externo"
                                        color: theme.muted
                                        font.pixelSize: 11
                                        elide: Text.ElideRight
                                    }
                                }
                                T {
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: win.driveProperties.sizeText || "—"
                                    color: theme.fg
                                    font.pixelSize: 12
                                    font.weight: Font.DemiBold
                                }
                            }
                        }

                        Column {
                            width: parent.width
                            spacing: 9
                            visible: win.drivePropertiesTab === "home"

                            T { text: "Acceso rápido"; color: theme.fg; font.pixelSize: 14; font.weight: Font.DemiBold }
                            Row {
                                width: parent.width
                                spacing: 8
                                Btn {
                                    width: (parent.width - 8) / 2
                                    height: 42
                                    label: "Renombrar"
                                    icon: "edit"
                                    visible: !!win.driveProperties.removable && win.driveProperties.disk !== "/dev/sda" && win.driveProperties.serial !== "2N382LQK9DYC" && ["vfat", "exfat", "ntfs"].indexOf(String(win.driveProperties.filesystem || "").toLowerCase()) >= 0
                                    enabled_: !win.driveRenameRunning && !win.driveResetRunning
                                    primary: true
                                    onClicked: {
                                        win.driveRenameValue = String(win.driveProperties.name || "").replace(/ · Sin formato$/, "");
                                        driveRenameInput.text = win.driveRenameValue;
                                        win.driveRenameOpen = true;
                                        driveRenameInput.forceActiveFocus();
                                        driveRenameInput.selectAll();
                                    }
                                }
                                Btn {
                                    width: (parent.width - 8) / 2
                                    height: 42
                                    label: "Copiar información"
                                    icon: "content_copy"
                                    onClicked: {
                                        const d = win.driveProperties;
                                        fm.copyText("Unidad: " + (d.name || "") +
                                            "\nDisco: " + (d.disk || d.dev || "") +
                                            "\nPartición: " + (d.device || d.dev || "") +
                                            "\nSerie: " + (d.serial || "") +
                                            "\nModelo: " + (d.model || d.vendor || "") +
                                            "\nCapacidad: " + (d.sizeText || "") +
                                            "\nFormato: " + (d.filesystem || "") +
                                            "\nUUID: " + (d.uuid || "") +
                                            "\nMontaje: " + (d.mount || ""));
                                        win.toast("Información copiada");
                                    }
                                }
                            }

                            Rectangle {
                                width: parent.width
                                radius: 13
                                color: theme.side
                                border.width: 1
                                border.color: theme.line
                                height: infoHomeColumn.implicitHeight + 26
                                Column {
                                    id: infoHomeColumn
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.top: parent.top
                                    anchors.margins: 13
                                    spacing: 10
                                    Row {
                                        width: parent.width
                                        T { width: parent.width - 150; text: "Información"; color: theme.fg; font.pixelSize: 13; font.weight: Font.DemiBold }
                                        Btn {
                                            width: 142; height: 30
                                            flat: true
                                            label: win.driveInfoExpanded ? "Ocultar detalles" : "Ver información"
                                            icon: "info"
                                            onClicked: win.driveInfoExpanded = !win.driveInfoExpanded
                                        }
                                    }
                                    Repeater {
                                        model: [
                                            ["Nombre", win.driveProperties.name || "Sin etiqueta"],
                                            ["Modelo", win.driveProperties.model || win.driveProperties.vendor || "No disponible"],
                                            ["Formato", win.driveProperties.filesystem || "No detectado"],
                                            ["Estado", win.driveProperties.status || win.driveProperties.text || "Desconocido"]
                                        ]
                                        delegate: Row {
                                            required property var modelData
                                            width: infoHomeColumn.width
                                            spacing: 8
                                            T { width: 70; text: modelData[0]; color: theme.muted; font.pixelSize: 11 }
                                            T { width: parent.width - 78; text: modelData[1]; color: theme.fg; font.pixelSize: 11; wrapMode: Text.WrapAnywhere }
                                        }
                                    }
                                    Column {
                                        width: parent.width
                                        spacing: 7
                                        visible: win.driveInfoExpanded
                                        Repeater {
                                            model: [
                                                ["Dispositivo", win.driveProperties.device || win.driveProperties.dev || "—"],
                                                ["Disco", win.driveProperties.disk || "—"],
                                                ["Serie", win.driveProperties.serial || "No disponible"],
                                                ["Transporte", win.driveProperties.transport || "—"],
                                                ["UUID", win.driveProperties.uuid || "No disponible"],
                                                ["Montaje", win.driveProperties.mount || "Sin montar"]
                                            ]
                                            delegate: Row {
                                                required property var modelData
                                                width: infoHomeColumn.width
                                                spacing: 8
                                                T { width: 70; text: modelData[0]; color: theme.muted; font.pixelSize: 11 }
                                                T { width: parent.width - 78; text: modelData[1]; color: theme.fg; font.pixelSize: 11; wrapMode: Text.WrapAnywhere }
                                            }
                                        }
                                    }
                                }
                            }

                            Rectangle {
                                width: parent.width
                                radius: 15
                                color: theme.side
                                border.width: 1
                                border.color: theme.line
                                height: spaceHomeColumn.implicitHeight + 26
                                Column {
                                    id: spaceHomeColumn
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.top: parent.top
                                    anchors.margins: 13
                                    spacing: 11
                                    Row {
                                        width: parent.width
                                        spacing: 8
                                        T { text: "Almacenamiento"; color: theme.fg; font.pixelSize: 14; font.weight: Font.DemiBold }
                                        Item { width: 1; height: 1 }
                                        T {
                                            text: win.driveProperties.mount && Number(win.driveProperties.size || 0) > 0 ? Math.round(Math.max(0, Math.min(1, Number(win.driveProperties.used || 0))) * 100) + "% usado" : "Sin medición"
                                            color: theme.muted
                                            font.pixelSize: 11
                                        }
                                    }
                                    Row {
                                        width: parent.width
                                        spacing: 12
                                        Column {
                                            width: 88
                                            height: 88
                                            Item {
                                                width: 88; height: 88
                                                Canvas {
                                                    id: driveSpaceDonut
                                                    anchors.fill: parent
                                                    onPaint: {
                                                        const ctx = getContext("2d");
                                                        ctx.clearRect(0, 0, width, height);
                                                        ctx.lineWidth = 9;
                                                        ctx.lineCap = "round";
                                                        ctx.strokeStyle = theme.bg;
                                                        ctx.beginPath();
                                                        ctx.arc(width/2, height/2, 34, 0, Math.PI*2, false);
                                                        ctx.stroke();
                                                        if (win.driveProperties.mount && Number(win.driveProperties.size || 0) > 0) {
                                                            const ratio = Math.max(0, Math.min(1, Number(win.driveProperties.used || 0)));
                                                            ctx.strokeStyle = ratio > 0.9 ? theme.danger : ratio > 0.75 ? theme.warn : theme.accent;
                                                            ctx.beginPath();
                                                            ctx.arc(width/2, height/2, 34, -Math.PI/2, -Math.PI/2 + ratio*Math.PI*2, false);
                                                            ctx.stroke();
                                                        }
                                                    }
                                                    Connections {
                                                        target: win
                                                        function onDrivePropertiesChanged() { driveSpaceDonut.requestPaint(); }
                                                    }
                                                    Component.onCompleted: requestPaint()
                                                }
                                                T {
                                                    anchors.centerIn: parent
                                                    text: win.driveProperties.mount && Number(win.driveProperties.size || 0) > 0 ? Math.round(Math.max(0, Math.min(1, Number(win.driveProperties.used || 0))) * 100) + "%" : "—"
                                                    color: theme.fg
                                                    font.pixelSize: 17
                                                    font.weight: Font.Bold
                                                }
                                            }
                                        }
                                        Column {
                                            width: parent.width - 100
                                            anchors.verticalCenter: parent.verticalCenter
                                            spacing: 8
                                            Row {
                                                width: parent.width
                                                spacing: 7
                                                Rectangle { width: 8; height: 8; radius: 4; color: theme.accent; anchors.verticalCenter: parent.verticalCenter }
                                                Column {
                                                    width: parent.width - 15
                                                    spacing: 1
                                                    T { text: "Utilizado"; color: theme.muted; font.pixelSize: 10 }
                                                    T {
                                                        text: win.driveProperties.mount && Number(win.driveProperties.size || 0) > 0 ? fm.sizeText(Math.max(0, Number(win.driveProperties.size || 0) - Number(win.driveProperties.free || 0))) : "No disponible"
                                                        color: theme.fg; font.pixelSize: 12; font.weight: Font.DemiBold
                                                    }
                                                }
                                            }
                                            Row {
                                                width: parent.width
                                                spacing: 7
                                                Rectangle { width: 8; height: 8; radius: 4; color: theme.cardHi; anchors.verticalCenter: parent.verticalCenter }
                                                Column {
                                                    width: parent.width - 15
                                                    spacing: 1
                                                    T { text: "Disponible"; color: theme.muted; font.pixelSize: 10 }
                                                    T {
                                                        text: win.driveProperties.mount && Number(win.driveProperties.size || 0) > 0 ? fm.sizeText(Number(win.driveProperties.free || 0)) : "No disponible"
                                                        color: theme.fg; font.pixelSize: 12; font.weight: Font.DemiBold
                                                    }
                                                }
                                            }
                                            T {
                                                width: parent.width
                                                text: "Total: " + (win.driveProperties.sizeText || "No disponible")
                                                color: theme.muted; font.pixelSize: 10
                                            }
                                        }
                                    }
                                    Rectangle {
                                        width: parent.width
                                        height: 8
                                        radius: 4
                                        color: theme.bg
                                        Rectangle {
                                            height: parent.height
                                            radius: 4
                                            width: parent.width * (win.driveProperties.mount ? Math.max(0, Math.min(1, Number(win.driveProperties.used || 0))) : 0)
                                            color: Number(win.driveProperties.used || 0) > 0.9 ? theme.danger : Number(win.driveProperties.used || 0) > 0.75 ? theme.warn : theme.accent
                                        }
                                    }
                                    T {
                                        width: parent.width
                                        text: win.driveProperties.mount ? "Datos de espacio obtenidos del sistema de archivos montado." : "Monta la unidad para consultar el espacio utilizado y disponible."
                                        color: theme.muted
                                        font.pixelSize: 10
                                        wrapMode: Text.WordWrap
                                    }
                                }
                            }
                        }

                        Column {
                            width: parent.width
                            spacing: 12
                            visible: win.drivePropertiesTab === "tools"

                            T { text: "Archivos y almacenamiento"; color: theme.fg; font.pixelSize: 14; font.weight: Font.DemiBold }
                            Flow {
                                width: parent.width
                                spacing: 8
                                Btn {
                                    width: (parent.width - 8) / 2; height: 40
                                    label: "Ver archivos"; icon: "folder_open"; primary: true
                                    enabled_: win.driveProperties.available !== false
                                    onClicked: {
                                        const d = Object.assign({}, win.driveProperties);
                                        win.drivePropertiesOpen = false;
                                        win.openDrive(d);
                                    }
                                }
                                Btn {
                                    width: (parent.width - 8) / 2; height: 40
                                    label: "Analizar espacio"; icon: "pie_chart"
                                    visible: win.driveProperties.available !== false
                                    onClicked: {
                                        const d = Object.assign({}, win.driveProperties);
                                        win.drivePropertiesOpen = false;
                                        win.openStorage(d);
                                    }
                                }
                                Btn {
                                    width: (parent.width - 8) / 2; height: 40
                                    label: "Nueva pestaña"; icon: "tab"
                                    visible: !!win.driveProperties.mount
                                    onClicked: win.newTab(win.driveProperties.mount)
                                }
                                Btn {
                                    width: (parent.width - 8) / 2; height: 40
                                    label: "Actualizar"; icon: "refresh"
                                    onClicked: {
                                        fm.refreshDrives();
                                        win.toast("Actualizando unidades…");
                                    }
                                }
                            }

                            T { text: "Mantenimiento"; color: theme.fg; font.pixelSize: 14; font.weight: Font.DemiBold }
                            Flow {
                                width: parent.width
                                spacing: 8
                                Btn {
                                    width: (parent.width - 8) / 2; height: 40
                                    label: "Comprobar"; icon: "fact_check"
                                    visible: !!win.driveProperties.removable && !!win.driveProperties.serial && !!win.driveProperties.disk
                                    onClicked: {
                                        fm.checkUsb(win.driveProperties.disk, win.driveProperties.serial);
                                        win.toast("Comprobación de solo lectura iniciada…");
                                    }
                                }
                                Btn {
                                    width: (parent.width - 8) / 2; height: 40
                                    label: "Desmontar"; icon: "remove_circle_outline"
                                    visible: !!win.driveProperties.removable && !!win.driveProperties.mount
                                    enabled_: !win.driveResetRunning
                                    onClicked: fm.unmountDrive(win.driveProperties.device || win.driveProperties.dev)
                                }
                                Btn {
                                    width: (parent.width - 8) / 2; height: 40
                                    label: "Expulsar"; icon: "eject"
                                    visible: !!win.driveProperties.removable
                                    enabled_: !win.driveResetRunning
                                    onClicked: {
                                        const d = Object.assign({}, win.driveProperties);
                                        win.drivePropertiesOpen = false;
                                        if (d.mount && win.path.indexOf(d.mount) === 0) win.go("devcenterx:home");
                                        fm.eject(d.device || d.dev);
                                    }
                                }
                            }

                            Rectangle {
                                width: parent.width
                                radius: 13
                                color: theme.side
                                border.width: 1
                                border.color: theme.line
                                visible: !!win.driveProperties.removable && win.driveProperties.kind === "usb" && !!win.driveProperties.serial && !!win.driveProperties.disk && win.driveProperties.disk !== "/dev/sda" && win.driveProperties.serial !== "2N382LQK9DYC" && Number(win.driveProperties.size || 0) > 0 && Number(win.driveProperties.size || 0) <= 256 * 1024 * 1024 * 1024
                                height: formatUsbColumn.implicitHeight + 24
                                Column {
                                    id: formatUsbColumn
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.top: parent.top
                                    anchors.margins: 12
                                    spacing: 8
                                    Row {
                                        width: parent.width
                                        T { text: "Formato de la unidad"; color: theme.fg; font.pixelSize: 13; font.weight: Font.DemiBold }
                                        Item { width: 1; height: 1 }
                                        T { text: "EXFAT"; color: theme.muted; font.pixelSize: 11; font.weight: Font.DemiBold }
                                    }
                                    T {
                                        width: parent.width
                                        text: "Recrea las particiones y prepara la memoria en exFAT."
                                        color: theme.muted
                                        font.pixelSize: 11
                                        wrapMode: Text.WordWrap
                                    }
                                    Btn {
                                        width: parent.width
                                        height: 42
                                        label: "Formatear USB"
                                        icon: "delete_forever"
                                        primary: true
                                        enabled_: !win.driveResetRunning
                                        onClicked: {
                                            win.driveFormatStep = 1;
                                            win.driveResetConfirmOpen = true;
                                        }
                                    }
                                }
                            }
                            T {
                                width: parent.width
                                text: "La comprobación no modifica archivos. El formateo borra la memoria: revisarás la unidad antes de confirmar."
                                color: theme.muted
                                font.pixelSize: 11
                                wrapMode: Text.WordWrap
                            }
                        }
                    }
                }

                Row {
                    width: parent.width
                    height: 38
                    spacing: 10
                    T {
                        width: parent.width - 112
                        anchors.verticalCenter: parent.verticalCenter
                        text: "Panel de unidad · Inicio y herramientas"
                        color: theme.muted
                        font.pixelSize: 11
                        elide: Text.ElideRight
                    }
                    Btn {
                        width: 104; height: 38
                        label: "Cerrar"
                        onClicked: {
                            win.driveResetConfirmOpen = false;
                            win.driveFormatStep = 0;
                            win.drivePropertiesOpen = false;
                        }
                    }
                }
            }
        }

        Rectangle {
            anchors.fill: parent
            visible: win.driveResetConfirmOpen
            z: 1000
            color: "#B8000000"
            MouseArea {
                anchors.fill: parent
                onClicked: {
                    if (!win.driveResetRunning) {
                        win.driveResetConfirmOpen = false;
                        win.driveFormatStep = 0;
                    }
                }
            }
            Rectangle {
                width: Math.min(480, parent.width - 32)
                height: 382
                anchors.centerIn: parent
                radius: 20
                color: theme.bg
                border.width: 1
                border.color: theme.line
                MouseArea { anchors.fill: parent }
                Column {
                    anchors.fill: parent
                    anchors.margins: 22
                    spacing: 12
                    Row {
                        width: parent.width
                        T {
                            width: parent.width - 45
                            text: win.driveFormatStep === 1 ? "Preparar memoria USB" : "Confirmar formateo"
                            font.pixelSize: 19
                            font.weight: Font.Bold
                            color: theme.fg
                        }
                        Btn {
                            width: 32; height: 32
                            flat: true
                            icon: "close"
                            enabled_: !win.driveResetRunning
                            onClicked: {
                                win.driveResetConfirmOpen = false;
                                win.driveFormatStep = 0;
                            }
                        }
                    }
                    T {
                        width: parent.width
                        text: win.driveFormatStep === 1
                            ? "Se eliminarán los archivos y las particiones actuales. Se creará una única partición exFAT."
                            : "Última revisión: confirma que el nombre, la capacidad y el número de serie de arriba corresponden a la memoria que quieres borrar."
                        color: theme.muted
                        font.pixelSize: 13
                        wrapMode: Text.WordWrap
                    }
                    Rectangle {
                        width: parent.width
                        height: 96
                        radius: 12
                        color: theme.side
                        border.width: 1
                        border.color: theme.line
                        Column {
                            anchors.fill: parent
                            anchors.margins: 10
                            spacing: 3
                            T {
                                width: parent.width
                                text: win.driveProperties.name || "Memoria USB"
                                font.pixelSize: 13
                                font.weight: Font.DemiBold
                                color: theme.fg
                                elide: Text.ElideRight
                            }
                            T {
                                width: parent.width
                                text: (win.driveProperties.sizeText || "Capacidad desconocida") + "  ·  " + (win.driveProperties.disk || "Disco no identificado")
                                font.pixelSize: 11
                                color: theme.muted
                                elide: Text.ElideRight
                            }
                            T {
                                width: parent.width
                                text: "Serie: " + (win.driveProperties.serial || "No disponible")
                                font.pixelSize: 10
                                color: theme.muted
                                elide: Text.ElideRight
                            }
                            T {
                                width: parent.width
                                text: "Formato actual: " + (win.driveProperties.filesystem === "vfat" ? "FAT32" : (win.driveProperties.filesystem || "No detectado"))
                                font.pixelSize: 10
                                color: theme.muted
                                elide: Text.ElideRight
                            }
                        }
                    }
                    T {
                        width: parent.width
                        text: win.driveFormatStep === 1
                            ? "Haz una copia de tus archivos importantes antes de continuar."
                            : "Al pulsar «Formatear ahora» se borrará esta unidad de forma irreversible. Después autoriza la operación del sistema."
                        color: theme.accent
                        font.pixelSize: 12
                        font.weight: Font.DemiBold
                        wrapMode: Text.WordWrap
                    }
                    Item { width: 1; height: 1 }
                    Row {
                        width: parent.width
                        spacing: 10
                        Item { width: parent.width - 250; height: 1 }
                        Btn {
                            width: 112; height: 38
                            label: win.driveFormatStep === 1 ? "Cancelar" : "Volver"
                            enabled_: !win.driveResetRunning
                            onClicked: {
                                if (win.driveFormatStep === 1) {
                                    win.driveResetConfirmOpen = false;
                                    win.driveFormatStep = 0;
                                } else {
                                    win.driveFormatStep = 1;
                                }
                            }
                        }
                        Btn {
                            width: 128; height: 38
                            label: win.driveResetRunning ? "Procesando…" : (win.driveFormatStep === 1 ? "Revisar unidad" : "Formatear ahora")
                            icon: win.driveFormatStep === 1 ? "arrow_forward" : "delete_forever"
                            primary: true
                            enabled_: !win.driveResetRunning
                            onClicked: {
                                if (win.driveFormatStep === 1) {
                                    win.driveFormatStep = 2;
                                } else {
                                    win.driveResetRunning = true;
                                    fm.resetUsb(win.driveProperties.disk, win.driveProperties.serial);
                                    win.toast("Solicitando autorización para formatear…");
                                }
                            }
                        }
                    }
                }
            }
        }

    }

    // en Inicio, el clic derecho de un acceso rápido o un reciente
    function itemMenuHome(e, x, y) {
        const fav = (fm.prefs.favorites || []).indexOf(e.path) >= 0;
        const quick = e.dir && fm.isQuickAccess(e.path);
        menu.popup(x, y, [
            { icon: "open_in_new", text: "Abrir", bold: true, run: () => e.dir ? go(e.path) : fm.open([e.path]) },
            { icon: "tab", text: "Abrir en una pestaña nueva", visible: e.dir, run: () => newTab(e.path) },
            { icon: "folder_open", text: "Abrir la ubicación", visible: !e.dir, run: () => go(fm.parentOf(e.path)) },
            { icon: "star", text: fav ? "Quitar de Favoritos" : "Agregar a Favoritos", visible: e.dir, run: () => fm.toggleFavorite(e.path) },
            { icon: "push_pin", text: quick ? "Quitar de Accesos rápidos" : "Añadir a Accesos rápidos", visible: e.dir, run: () => quick ? fm.removeQuickAccess(e.path) : fm.toggleQuickAccess(e.path) },
            { icon: "palette", text: "Personalizar icono", visible: e.dir, run: () => openIconPicker(e.path) },
            { icon: "terminal", text: "Abrir terminal aquí", visible: e.dir, run: () => fm.terminal(e.path) }
        ]);
    }

        Rectangle {
            anchors.fill: parent
            visible: win.driveRenameOpen
            z: 1100
            color: "#B8000000"
            MouseArea {
                anchors.fill: parent
                onClicked: if (!win.driveRenameRunning) win.driveRenameOpen = false
            }
            Rectangle {
                width: Math.min(440, parent.width - 32)
                height: 350
                anchors.centerIn: parent
                radius: 20
                color: theme.bg
                border.width: 1
                border.color: theme.line
                MouseArea { anchors.fill: parent }
                Column {
                    anchors.fill: parent
                    anchors.margins: 22
                    spacing: 13
                    Row {
                        width: parent.width
                        T { width: parent.width - 44; text: "Renombrar unidad"; color: theme.fg; font.pixelSize: 19; font.weight: Font.Bold }
                        Btn {
                            width: 32; height: 32; flat: true; icon: "close"
                            enabled_: !win.driveRenameRunning
                            onClicked: win.driveRenameOpen = false
                        }
                    }
                    T {
                        width: parent.width
                        text: "Cambia la etiqueta de la unidad sin formatearla ni borrar tus archivos."
                        color: theme.muted; font.pixelSize: 12; wrapMode: Text.WordWrap
                    }
                    T { text: "Nombre nuevo"; color: theme.fg; font.pixelSize: 12; font.weight: Font.DemiBold }
                    Rectangle {
                        width: parent.width; height: 46; radius: 11
                        color: theme.side; border.width: 1; border.color: theme.line
                        TextInput {
                            id: driveRenameInput
                            anchors.fill: parent; anchors.margins: 12
                            verticalAlignment: TextInput.AlignVCenter
                            color: theme.fg; selectionColor: theme.accent; selectedTextColor: theme.bg
                            font.pixelSize: 15
                            maximumLength: String(win.driveProperties.filesystem || "").toLowerCase() === "vfat" ? 11 : String(win.driveProperties.filesystem || "").toLowerCase() === "exfat" ? 15 : 128
                            selectByMouse: true
                            onTextChanged: win.driveRenameValue = text
                            Text {
                                anchors.fill: parent; verticalAlignment: Text.AlignVCenter
                                visible: !driveRenameInput.text && !driveRenameInput.activeFocus
                                text: "Escribe el nombre de la USB"; color: theme.muted; font.pixelSize: 13
                            }
                            Keys.onReturnPressed: driveRenameSaveButton.clicked()
                        }
                    }
                    T {
                        width: parent.width
                        text: String(win.driveProperties.filesystem || "").toLowerCase() === "vfat" ? "FAT32 admite hasta 11 caracteres." : String(win.driveProperties.filesystem || "").toLowerCase() === "exfat" ? "exFAT admite hasta 15 caracteres." : "NTFS admite hasta 128 caracteres."
                        color: theme.muted; font.pixelSize: 11
                    }
                    Item { width: 1; height: 30 }
                    Row {
                        width: parent.width; spacing: 10
                        Item { width: parent.width - 260; height: 1 }
                        Btn {
                            width: 112; height: 38; label: "Cancelar"
                            enabled_: !win.driveRenameRunning
                            onClicked: win.driveRenameOpen = false
                        }
                        Btn {
                            id: driveRenameSaveButton
                            width: 128; height: 38
                            label: win.driveRenameRunning ? "Guardando…" : "Guardar nombre"
                            icon: "check"; primary: true
                            enabled_: !win.driveRenameRunning && win.driveRenameValue.trim().length > 0 && win.driveRenameValue.trim() !== String(win.driveProperties.name || "")
                            onClicked: {
                                const d = win.driveProperties;
                                win.driveRenameRunning = true;
                                fm.renameUsbLabel(d.disk, d.device || d.dev, d.serial, d.filesystem, win.driveRenameValue.trim());
                                win.toast("Solicitando autorización para cambiar el nombre…");
                            }
                        }
                    }
                }
            }
        }

    // -------------------------------- bordes para cambiar el tamaño
    Repeater {
        model: [[Qt.LeftEdge, Qt.SizeHorCursor], [Qt.RightEdge, Qt.SizeHorCursor], [Qt.TopEdge, Qt.SizeVerCursor], [Qt.BottomEdge, Qt.SizeVerCursor],
                [Qt.LeftEdge | Qt.TopEdge, Qt.SizeFDiagCursor], [Qt.RightEdge | Qt.BottomEdge, Qt.SizeFDiagCursor],
                [Qt.RightEdge | Qt.TopEdge, Qt.SizeBDiagCursor], [Qt.LeftEdge | Qt.BottomEdge, Qt.SizeBDiagCursor]]
        MouseArea {
            required property var modelData
            readonly property int e: modelData[0]
            enabled: win.visibility !== Window.Maximized
            cursorShape: modelData[1]
            x: (e & Qt.RightEdge) ? win.width - 6 : 0
            y: (e & Qt.BottomEdge) ? win.height - 6 : 0
            width: (e & (Qt.LeftEdge | Qt.RightEdge)) && !(e & (Qt.TopEdge | Qt.BottomEdge)) ? 6 : (e & (Qt.TopEdge | Qt.BottomEdge)) && !(e & (Qt.LeftEdge | Qt.RightEdge)) ? win.width : 12
            height: (e & (Qt.TopEdge | Qt.BottomEdge)) && !(e & (Qt.LeftEdge | Qt.RightEdge)) ? 6 : (e & (Qt.LeftEdge | Qt.RightEdge)) && !(e & (Qt.TopEdge | Qt.BottomEdge)) ? win.height : 12
            onPressed: win.startSystemResize(e)
        }
    }

    Timer {
        id: iconSearchDelay
        interval: 220
        repeat: false
        onTriggered: win.loadIconRecords(true)
    }

    // -------------------------------- atajos (como en Windows)
    Shortcut { sequences: [StandardKey.Copy]; enabled: !win.textEditing; onActivated: win.copy() }
    Shortcut { sequences: [StandardKey.Cut]; enabled: !win.textEditing; onActivated: win.cut() }
    Shortcut { sequences: [StandardKey.Paste]; enabled: !win.textEditing; onActivated: win.paste() }
    Shortcut { sequences: [StandardKey.Undo]; enabled: !win.textEditing; onActivated: fm.undoLast() }
    Shortcut { sequence: StandardKey.SelectAll; enabled: !win.textEditing; onActivated: browser.selectAll() }
    Shortcut { sequence: "F2"; enabled: !win.textEditing; onActivated: win.rename() }
    Shortcut { sequence: "Delete"; enabled: !win.textEditing; onActivated: win.del(false) }
    Shortcut { sequence: "Shift+Delete"; enabled: !win.textEditing; onActivated: win.del(true) }
    Shortcut { sequence: "Ctrl+T"; onActivated: win.newTab(win.special ? "devcenterx:home" : win.path) }
    Shortcut { sequence: "Ctrl+W"; onActivated: win.closeTab(win.cur) }
    Shortcut { sequence: "Ctrl+Tab"; onActivated: win.switchTab((win.cur + 1) % win.tabs.length) }
    Shortcut { sequence: "Ctrl+Shift+Tab"; onActivated: win.switchTab((win.cur + win.tabs.length - 1) % win.tabs.length) }
    Shortcut { sequences: ["Alt+Left", "Back"]; onActivated: win.goBack() }
    Shortcut { sequences: ["Alt+Right", "Forward"]; onActivated: win.goForward() }
    Shortcut { sequence: "Alt+Up"; onActivated: win.goUp() }
    Shortcut { sequence: "Backspace"; enabled: !win.textEditing; onActivated: win.goBack() }
    Shortcut { sequences: ["Ctrl+L", "F4"]; onActivated: pathBar.edit() }
    Shortcut { sequences: ["Ctrl+F", "F3"]; onActivated: { search.forceActiveFocus(); search.selectAll(); } }
    Shortcut { sequence: "Ctrl+H"; onActivated: fm.setShowHidden(!fm.prefs.showHidden) }
    Shortcut { sequences: ["F5", "Ctrl+R"]; enabled: browser.renaming === ""; onActivated: win.reload() }
    Shortcut { sequence: "Ctrl+Shift+N"; enabled: !win.textEditing; onActivated: win.newFolder() }
    Shortcut { sequence: "Ctrl+Shift+C"; enabled: !win.textEditing; onActivated: win.copyPaths() }
    Shortcut { sequence: "Alt+Return"; onActivated: fm.setPref("details", !win.showDetails) }
    Shortcut { sequences: ["Ctrl+=", "Ctrl++"]; onActivated: fm.setPref("iconSize", Math.min(1.6, (fm.prefIconSize || 1) + 0.1)) }
    Shortcut { sequence: "Ctrl+-"; onActivated: fm.setPref("iconSize", Math.max(0.6, (fm.prefIconSize || 1) - 0.1)) }
    Shortcut { sequence: "Escape"; onActivated: { if (browser.renaming !== "") { browser.cancelRename(); browser.forceActiveFocus(); } else if (closeGuardOpen) { if (!closeAfterJobs) closeGuardOpen = false; } else if (driveRenameOpen) { if (!driveRenameRunning) driveRenameOpen = false; } else if (driveResetConfirmOpen) { if (!driveResetRunning) { driveResetConfirmOpen = false; driveFormatStep = 0; } } else if (drivePropertiesOpen) drivePropertiesOpen = false; else if (iconDialogOpen) iconDialogOpen = false; else if (quickOrderOpen) quickOrderOpen = false; else if (menu.open) menu.close(); else browser.clear(); } }

    // -------------------------------- capturas de prueba (DEVCENTERX_FILES_DEMO)
    // ej.: "select:1,2,5;menu:5;job" → selecciona, abre el menú de clic derecho y guarda la captura
    Timer {
        id: demo
        interval: 1500
        onTriggered: {
            for (const part of demoAction.split(";")) {
                const [k, v] = part.split(":");
                if (k === "select") { for (const i of v.split(",")) { const it = fm.entryAt(+i); if (it) browser.selectOnly(it.path); } }
                if (k === "menu") win.itemMenu(fm.entryAt(+v), sidebar.width + 330, 420);
                if (k === "view") fm.setPref("view", v);
                if (k === "toast") win.toast(v);
            }
            if (shotPath) shot.start();
        }
    }
    Timer { id: shot; interval: 900; onTriggered: frame.grabToImage(r => { r.saveToFile(shotPath); Qt.quit(); }) }

    Rectangle {
        anchors.fill: parent
        z: 10000
        visible: win.closeGuardOpen
        color: "#B8000000"
        MouseArea { anchors.fill: parent; onClicked: {} }
        Rectangle {
            width: Math.min(500, parent.width - 32)
            height: closeDialogContent.implicitHeight + 42
            anchors.centerIn: parent
            radius: 22
            color: theme.card
            border.width: 1
            border.color: theme.alpha(theme.accent, 0.32)
            Column {
                id: closeDialogContent
                anchors.fill: parent
                anchors.margins: 22
                spacing: 13
                Row {
                    width: parent.width
                    spacing: 10
                    Rectangle {
                        width: 42; height: 42; radius: 14
                        color: theme.accentSoft
                        Sym { anchors.centerIn: parent; text: "sync"; size: 23; color: theme.accent }
                    }
                    Column {
                        width: parent.width - 54
                        spacing: 3
                        T {
                            width: parent.width
                            text: win.closeAfterJobs ? "Terminando operaciones seguras" : "Hay operaciones en curso"
                            font.pixelSize: 17
                            font.weight: Font.Bold
                        }
                        T {
                            width: parent.width
                            text: win.closeAfterJobs
                                ? "Se están cancelando las tareas pendientes. Las fases que protegen archivos ya copiados terminarán antes de cerrar."
                                : "No cierres el explorador mientras copia, mueve, restaura o comprime archivos. Podrías interrumpir una operación."
                            color: theme.muted
                            font.pixelSize: 11
                            wrapMode: Text.WordWrap
                        }
                    }
                }
                Rectangle { width: parent.width; height: 1; color: theme.line }
                T {
                    width: parent.width
                    text: win.closeAfterJobs
                        ? "Pendientes: " + fm.jobs.length + " · " + fm.jobs.map(j => j.title).slice(0, 3).join(" · ")
                        : fm.jobs.length + " operación(es): " + fm.jobs.map(j => j.title).slice(0, 3).join(" · ")
                    font.pixelSize: 11
                    color: theme.muted
                    wrapMode: Text.WordWrap
                }
                Row {
                    width: parent.width
                    spacing: 9
                    Item { width: parent.width - 265; height: 1 }
                    Btn {
                        width: 112; height: 38
                        label: "Seguir aquí"
                        enabled_: !win.closeAfterJobs
                        onClicked: win.closeGuardOpen = false
                    }
                    Btn {
                        width: 144; height: 38
                        label: win.closeAfterJobs ? "Esperando…" : "Cancelar y salir"
                        icon: win.closeAfterJobs ? "hourglass_top" : "stop_circle"
                        primary: true
                        enabled_: !win.closeAfterJobs
                        onClicked: {
                            win.closeAfterJobs = true;
                            fm.cancelAllJobs();
                            if (fm.jobs.length === 0) {
                                win.allowClose = true;
                                win.closeAfterJobs = false;
                                win.closeGuardOpen = false;
                                Qt.callLater(function() { win.close(); });
                            }
                        }
                    }
                }
            }
        }
    }
}
