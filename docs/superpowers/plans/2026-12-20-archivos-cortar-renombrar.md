# Corrección de cortar, pegar y renombrar — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Hacer visible el estado de corte y asegurar que el explorador refresque y seleccione un elemento después de renombrarlo correctamente.

**Architecture:** Mantener el motor de archivos existente. Añadir una propiedad Qt derivada del portapapeles para que QML represente los archivos cortados y emitir `dirChanged(parent)` de forma diferida al terminar un renombrado válido. Portar los mismos cambios pequeños a la fuente y a la instalación, que actualmente contienen versiones distintas de `app.py`.

**Tech Stack:** Python 3, PyQt6, Qt Quick/QML, unittest.

**Spec:** `docs/superpowers/specs/2026-12-20-archivos-cortar-renombrar-design.md`

## Global Constraints

- No instalar dependencias nuevas.
- Todas las pruebas de operaciones destructivas usan carpetas temporales.
- No sobrescribir destinos existentes.
- El portapapeles de corte solo se limpia después de un movimiento completado sin error.
- No retirar el origen antes de completar la copia cuando el movimiento cruza sistemas de archivos.
- Mantener la implementación más nueva de la instalación; no copiar encima archivos completos desde la fuente antigua.
- Mantener animaciones breves de opacidad/color y respetar el tema existente.

## Review Focus

- Portapapeles vacío o reemplazado por una copia/texto: la propiedad de corte debe quedar vacía.
- Pegado inválido, cancelado o fallido: el origen y la marca de corte deben permanecer.
- Rutas con espacios, acentos y nombres ocultos: conservar rutas válidas sin truncar ni alterar caracteres.
- Colisión de nombre al renombrar: no sobrescribir el destino ni emitir un refresco de éxito.
- Renombrado en un montaje sin notificación fiable de watcher: la lista debe actualizarse mediante la señal explícita diferida.

---

### Task 1: Pruebas de regresión para el motor activo

**Files:**
- Create: `tests/test_file_operations.py`

**Interfaces:**
- Consume: `Files.setClipboard(paths, cut)`, `Files.paste(destination)`, `Files.rename(path, new_name)`, `Files.dirChanged`, y la propiedad futura `Files.cutPaths -> list[str]`.
- Produces: pruebas unittest ejecutables contra el paquete señalado por `DCX_FILES_PACKAGE_ROOT`.

- [x] **Step 1: Escribir pruebas que cubran el contrato**
  - `test_cut_paths_tracks_clipboard_and_copy_clears_it`: marcar una ruta con corte, comprobar que aparece en `cutPaths`; sustituir el portapapeles por copia y comprobar que la lista queda vacía.
  - `test_cut_paste_moves_file_and_clears_clipboard`: cortar un archivo con espacio y acento, pegarlo en otra carpeta temporal, esperar `jobFinished`, comprobar contenido, ausencia del origen y portapapeles limpio.
  - `test_failed_paste_keeps_cut_item`: intentar pegar en un destino inexistente; comprobar que el origen y la marca de corte permanecen.
  - `test_rename_file_emits_parent_refresh`: renombrar un archivo con nombre UTF-8 y comprobar nombre nuevo y señal `dirChanged` para su carpeta padre.
  - `test_rename_collision_with_dangling_symlink_does_not_overwrite`: crear un enlace simbólico roto como destino, comprobar error, conservar el origen y el enlace, y no emitir `dirChanged`.
  - `test_rename_collision_does_not_overwrite_or_refresh`: crear el destino previamente, comprobar error, conservar ambos contenidos y no emitir `dirChanged`.

- [x] **Step 2: Ejecutar para confirmar RED**
  Run: `DCX_FILES_PACKAGE_ROOT="/home/justin/.local/lib/devcenterx-files" QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests -v`
  Expected: FAIL inicialmente porque `cutPaths` no existe y el renombrado no emite una recarga explícita.

### Task 2: Estado fiable del portapapeles y refresco tras renombrar

**Files:**
- Modify: `devcenterx_files/app.py`
- Modify: `/home/justin/.local/lib/devcenterx-files/devcenterx_files/app.py`

**Interfaces:**
- Consumes: `QGuiApplication.clipboard()`, MIME `x-special/gnome-copied-files`, señal existente `clipboardChanged`, señal existente `dirChanged(str)`.
- Produces:
  - `Files.cutPaths`: propiedad Qt `QVariant` con rutas locales solo cuando el encabezado del MIME indica `cut`.
  - `Files._clipboard_changed()`: sincroniza `self._cut` y emite `clipboardChanged`.
  - `Files.rename()`: después de éxito local o privilegiado, agenda `dirChanged(parent)` mediante `QTimer.singleShot(0, ...)`; errores y colisiones no notifican éxito.

- [x] **Step 1: Implementar `cutPaths` y `_clipboard_changed` en ambas variantes de `app.py`**
  Conectar `QClipboard.dataChanged` al manejador; devolver una lista vacía para MIME ausente, copia o portapapeles vacío. Conservar la lista de rutas URL locales para operaciones marcadas como corte.

- [x] **Step 2: Implementar el refresco diferido en `rename`**
  Tras un renombrado completado, programar una única señal `dirChanged` para la carpeta padre. Aplicar el mismo comportamiento a éxito con permisos elevados. Mantener intactos el tratamiento de errores y el mecanismo de renombrado sin sobrescritura de la instalación.

- [x] **Step 3: Ejecutar las pruebas de backend**
  Run: `DCX_FILES_PACKAGE_ROOT="/home/justin/.local/lib/devcenterx-files" QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests -v`
  Expected: PASS para las cinco pruebas.

### Task 3: Indicador de corte en cuadrícula y lista

**Files:**
- Modify: `devcenterx_files/qml/Browser.qml`
- Modify: `/home/justin/.local/lib/devcenterx-files/devcenterx_files/qml/Browser.qml`

**Interfaces:**
- Consume: `fm.cutPaths` y `clipboardChanged` (notificación de la propiedad).
- Produces: propiedad derivada `cut` por delegado; el elemento se atenúa y muestra el icono `content_cut` hasta que el portapapeles deja de marcarlo como cortado.

- [x] **Step 1: Conectar la cuadrícula al estado real**
  Sustituir `readonly property bool cut: false` por una consulta a `fm.cutPaths`. Añadir transición breve de opacidad y un indicador de tijeras discreto, sin alterar tamaños ni posiciones de la cuadrícula.

- [x] **Step 2: Conectar la lista al mismo estado**
  Aplicar atenuación y el indicador de tijeras a la fila, conservando selección, resaltado de destino y vista de detalles.

- [x] **Step 3: Validar QML y ambas copias**
  Cargar el QML en modo offscreen y comparar los cuatro archivos QML de fuente/instalación; deben cargar sin errores y las dos vistas deben consultar `fm.cutPaths`.

### Task 4: Regresión final y respaldo

**Files:**
- Create backup copies under: `/home/justin/.local/share/devcenterx-files/backups/20261220-cut-rename-fix/`
- Verify: fuente e instalación, sin reemplazar sus diferencias preexistentes.

- [x] **Step 1: Respaldar los archivos antes de editarlos**
  Guardar copias exactas de `app.py` y `Browser.qml` de fuente e instalación.

- [x] **Step 2: Ejecutar la misma suite contra la fuente**
  Run: `PYTHONPATH="/run/media/justin/Justin/DevCenterX/Proyectos/DevCenterX Files/deps/usr/lib/python3/dist-packages" DCX_FILES_PACKAGE_ROOT="/run/media/justin/Justin/DevCenterX/Proyectos/DevCenterX Files" QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests -v`
  Expected: PASS.

- [x] **Step 3: Verificar sintaxis Python y carga QML**
  Run: `python3 -m compileall -q devcenterx_files` desde la fuente y desde la instalación.
  Cargar la ventana con `QT_QPA_PLATFORM=offscreen` y comprobar que no hay errores QML.

- [x] **Step 4: Revisar cambios y documentar**
  Comprobar que los únicos archivos funcionales modificados sean las dos variantes de `app.py` y `qml/Browser.qml`, además de las pruebas; `Main.qml` permanece intacto porque ya consume `dirChanged` y filtra por carpeta activa. Registrar los resultados y dejar las instancias ya abiertas sin terminarlas; los procesos existentes necesitan cerrarse y reabrirse para cargar el código nuevo.
