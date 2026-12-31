# DevCenterX Files

Código fuente del explorador de archivos DevCenterX Files (Python, PyQt6 y Qt Quick/QML).

**Versión 1.3.4** (2026-12-22): segunda pasada de estabilidad con muchos archivos. Los datos ya no se duplican en JS (`rawItems`/`items` eliminados): entradas ligeras `Entry` (__slots__), selección y conjunto de cortados en Python, ordenación en un hilo aplicada de una vez, mostrar/ocultar ocultos solo refiltra (antes reordenaba la lista JS con Intl.Collator: 3,6 s a 20.000 y a 100.000 no terminaba), portapapeles masivo preparado en un hilo sin re-analizar el propio, papelera leída en un hilo y acciones de selección sin convertir rutas a JS. Medido en ventana real bajo carga: abrir 100.000 planos hueco UI máx. 57 ms (antes 717), ordenar 81-90 ms (antes 648-1.219), seleccionar todo 31 ms (antes 376), cortar 116 ms (antes 625), mostrar ocultos 21 ms; RAM 476 MB frente a 1.039 MB.

**Versión 1.3.3** (2026-12-22): carpetas con muchísimos archivos ya no congelan la ventana («no responde»). Cazado con carpeta plana de 100.000 en ventana real: se ordenaba en JS en cada lote de lectura, el modelo JS se reseteaba por lote, `cutPaths` se re-analizaba por delegado y su iteración desde QML era O(n²) (cortar 20.000 dejaba la app muerta >90 s), el tamaño de la selección hacía stat por archivo y la preparación de operaciones masivas era síncrona. Ahora: modelo Qt (`EntriesModel`) con inserción por lotes, ordenación una sola vez al terminar de cargar y en Python, conjunto de cortados como dict, tamaño de selección sin tocar el disco, lotes acumulados con debounce, refresco suave sin cambios no toca la vista, preferencias escalares (guardar uso de carpeta no reordena) y preparación masiva en segundo plano.

**Versión 1.3.2** (2026-12-22): copiar hacia FAT/exFAT vía FUSE ya no falla con «Function not implemented» al copiar metadatos (chmod/fecha no admitidos); los metadatos son a mejor esfuerzo y el contenido manda. Cazado en la pasada final de estabilidad.

**Versión 1.3.1** (2026-12-22): copiar/mover/renombrar hacia USB NTFS/FAT ya funciona (ntfs-3g no admite RENAME_NOREPLACE y toda publicación fallaba con «Invalid argument»; ahora hay vía compatible sin sobrescribir, cazado en pruebas de estrés).

**Versión 1.3.0** (2026-12-21): motor de transferencias rehecho para que la ventana no se trabe al copiar/mover.

## Estructura

- `devcenterx_files/app.py`: lógica del explorador, operaciones del sistema de archivos, cachés y workers.
- `devcenterx_files/qml/`: ventana, navegación, pestañas, Inicio, cuadrículas, vista de detalles y menús.
- `devcenterx_files/assets/`: recursos SVG propios.
- `devcenterx_files/privileged_helper.py`: auxiliar separado para operaciones que requieren autorización.
- `devcenterx_files/vault.py` y `devcenterx_files/qml/VaultView.qml`: cofre cifrado.
- `tests/`: pruebas de regresión (operaciones, muchos archivos, renombrado en la interfaz, seguridad/estabilidad y transferencias). Ejecutar con `QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests -v`.
- `tools/maintenance_report.py`: genera el reporte diario de mantenimiento en `docs/mantenimiento/` (conserva los últimos 30).
- `docs/`: planes, especificaciones y reportes de mantenimiento del proyecto.
- `CONTRIBUTING.md` y `SECURITY.md`: cómo contribuir y cómo reportar un problema de seguridad.
- `deps/` (opcional, solo en instalaciones locales): paquetes auxiliares que `run.sh` añade a `PYTHONPATH` si existen; no forma parte de este repositorio.
- `run.sh`: lanzador de desarrollo para Linux.
- `instalar.sh`: sincroniza esta fuente con la instalación en `~/.local/lib/devcenterx-files/` (no borra respaldos históricos).

## Ejecutar

Desde una sesión gráfica Linux con Python 3, PyQt6, PyGObject/Gio y las bibliotecas Qt necesarias:

```bash
./run.sh
```

El lanzador prepara `PYTHONPATH` para los paquetes locales incluidos y usa XWayland (`xcb`) en la configuración predeterminada de esta instalación. Para probar otro backend Qt:

```bash
DEVCENTERX_FILES_QPA_PLATFORM=wayland ./run.sh
```

## Mejoras incluidas en esta versión

- **Transferencias sin trabar la ventana (1.3.0):** causa raíz de los tirones: la carpeta destino se refrescaba cada segundo durante la copia (recreando la vista y las miniaturas) y el watcher recargaba al publicar cada archivo. Ahora origen/destino quedan suprimidos durante la tarea y se refrescan una sola vez al terminar; los refrescos externos son suaves (sin vaciar la vista, máximo uno cada 3 s) y las miniaturas se decodifican en segundo plano.
- **Motor secuencial y con prioridad baja (1.3.0):** un solo escritor por defecto (dos se peleaban por el mismo disco USB/HDD), hilos de trabajo con nice/ionice para que la interfaz mande, y máximo dos operaciones simultáneas en cola. El modo rápido sigue permitiendo paralelismo.
- **Progreso real (1.3.0):** total de bytes y archivos analizado en segundo plano, velocidad suavizada y tiempo estimado por velocidad reciente, archivo actual y conteo de archivos.
- **Errores sin tumbar el lote (1.3.0):** un archivo ilegible ya no cancela todo el árbol ni las demás fuentes; se copia el resto, se resume el fallo en español y queda botón «Reintentar». En mover con errores el origen no se retira.
- **Verificación eficiente (1.3.0):** el SHA-256 de copias grandes se calcula mientras se copia (una lectura del origen en vez de dos) y hay un solo fsync por archivo en vez de dos.
- **Deshacer entre discos (1.3.0):** Ctrl+Z de un movimiento entre sistemas de archivos corre en segundo plano con progreso y cancelación.

- **Seguridad (1.2.0):** raíces del sistema, carpeta personal de cualquier usuario y raíces de montaje protegidas también en el auxiliar privilegiado; restaurar solo acepta elementos de la Papelera local; la Papelera nunca se usa a través de un enlace simbólico; copiar no sigue enlaces ni se cuelga con archivos especiales (FIFO); comprimir admite nombres que empiezan con guion sin inyección de opciones y descomprimir se detiene antes de llenar el disco; lanzadores `.desktop` no ejecutables no se ejecutan; dispositivos de montaje/expulsión validados; configuración corrupta se respalda en `.bak` y no impide arrancar; registro de errores acotado y privado (0600); registro del cofre con respaldo si se daña y fusión entre ventanas.
- **Estabilidad (1.2.0):** preferencias fusionadas entre ventanas abiertas, caché rápida acotada (64 carpetas), reintentos ante colisiones de nombre al crear/restaurar/comprimir/extraer, y verificación SHA-256 automática al copiar archivos de 128 MB o más.
- **Novedades (1.2.0):** deshacer con **Ctrl+Z** (renombrar, mover, copiar y enviar a la Papelera), botón **SHA-256** en el panel de detalles (clic en el resultado para copiarlo) y propiedades con permisos, propietario y espacio libre de la unidad.

- **Renombrar reparado (1.1.0):** el área de clic de cada tarjeta/fila quedaba encima del campo de nombre y robaba el foco al hacer clic para colocar el cursor, cancelando la edición. Ahora el editor manda mientras se renombra, conserva lo tecleado si la lista se refresca, muestra el error sin cerrarse y recupera el foco para corregirlo; Escape cancela limpio.
- **Atajos seguros al editar texto (1.1.0):** Supr, Retroceso, Ctrl+C/X/V, Ctrl+A y F2 no actúan sobre la selección mientras se escribe en renombrar, búsqueda, ruta, iconos, unidad o cofre.
- **Validaciones claras (1.1.0):** nombres vacíos, con «/» o demasiado largos se rechazan con mensaje en español sin tocar el original; renombrar solo mayúsculas/minúsculas funciona también en USB FAT/exFAT; crear carpeta/archivo valida el nombre; pegar un corte en su misma carpeta avisa «Ya está en esta carpeta» y suelta el corte; raíz, carpeta personal y raíces de montaje están protegidas contra papelera/borrado/renombrado.
- **Fuente reconciliada (1.1.0):** esta carpeta contiene ahora todo lo que tenía la instalación (cofre, unidades, .deb, modo productivo…) y se mantiene sincronizada con `~/.local/lib/devcenterx-files/`. Los errores inesperados quedan en `~/.local/state/devcenterx-files/errores.log`.

- Primera tanda de archivos visible antes de terminar el recorrido de una carpeta grande; el resultado final sustituye la vista parcial y conserva todos los metadatos.
- Reutilización de delegados en la cuadrícula y mayor búfer de desplazamiento.
- Animaciones de aparición, eliminación y desplazamiento de elementos con transiciones breves tipo Explorador de Windows.
- Arrastre con vista previa del elemento, elevación visual y contador cuando se mueven varios elementos.
- Los destinos de arrastre abren su icono, resaltan el área de entrega y muestran el progreso de apertura al mantener el elemento encima; disponible en cuadrícula y lista.
- Las carpetas nuevas quedan seleccionadas y entran automáticamente en edición, con el nombre preparado para escribir y una transición de entrada.
- Apertura automática de carpetas al mantener un elemento arrastrado sobre ellas.
- Iconos automáticos dedicados para el árbol DevCenterX: asignaciones por ruta y nombre para IA, claves, ISO, multimedia, proyectos, MetaTrader, redes, hardware y subcarpetas. El selector ofrece 163 opciones en 12 categorías con símbolos disponibles del tema; las elecciones manuales tienen prioridad y no se escriben metadatos dentro de las carpetas.
- Arrastre externo nativo con QDrag y QMimeData.setUrls: archivos múltiples, carpetas y cualquier extensión se pueden soltar en otras aplicaciones mediante text/uri-list.
- El arranque lee directamente las cachés persistentes del catálogo de iconos, sin recorrer recursivamente los temas instalados antes de mostrar la ventana.
- La precarga intensiva del Modo rápido empieza después de que la ventana tenga tiempo de pintarse, manteniendo los 8 trabajadores y toda la cobertura de anclados.
- Selección rectangular optimizada: evalúa únicamente las celdas que intersectan la selección.
- Copiar rutas seleccionadas con Ctrl+Mayús+C y copiar la ubicación actual desde el menú del fondo.
- Transición visual suave entre pestañas.
- Análisis de almacenamiento en segundo plano con progreso compacto y limitado a intervalos; el panel no reconstruye gráficos y listas durante cada lote.
- Recorrido determinista desde la raíz, con tamaños de carpetas agregados de abajo hacia arriba y una vista jerárquica de raíz, carpetas principales y subcarpetas.
- Comparación de duplicados con pausas cooperativas y comprobaciones de cancelación durante la lectura de archivos.
- Panel de almacenamiento resumido: capacidad, cifras esenciales, árbol de carpetas y listas breves de archivos grandes, tipos, duplicados y cachés.

Modo productivo: ejecuta `.sh`, `.zsh`, `.fish`, `.py`, `.js`, `.mjs`, `.ts`, `.lua`, `.rb`, `.pl`, `.php` y `.go` en Kitty con su intérprete o runtime; `.bat` usa Wine en Kitty y `.exe` se inicia directamente con Wine. Los runtimes opcionales se detectan antes de ejecutar y se muestra un aviso si falta alguno.

Se mantienen el Modo rápido, los accesos anclados, favoritos, recientes, pestañas, historial, búsqueda, papelera, selección múltiple, arrastrar y soltar, vistas de cuadrícula/detalles, personalización de iconos y gestión de unidades.

## Pruebas realizadas

- Compilación Python con `compileall`.
- Prueba funcional de carga incremental: 224 elementos, primera tanda de 96 y metadatos completos al finalizar.
- Inicio de la aplicación instalada sin errores en el registro de arranque.
- Prueba del escáner sobre unidad temporal: 3 archivos, 4 carpetas, tamaño raíz 10 KB, sumas jerárquicas correctas y un grupo duplicado de 4 KB.
- Render del panel de almacenamiento: 1120×920; árbol raíz y subcarpetas, capacidad, métricas y listas.
- Carga del QML principal en modo offscreen: salida correcta sin errores de carga.

Esta carpeta contiene el código fuente de DevCenterX Files y se mantiene sincronizada con la versión instalada.

## Papelera de unidades USB

Los elementos que se envían a la Papelera desde un sistema de archivos distinto al del equipo se copian primero a `$XDG_DATA_HOME/Trash/files` y sus metadatos de origen se guardan en `$XDG_DATA_HOME/Trash/info`. Solo después de completar la copia local se retira el original. No se crea `.Trash` en la USB.

Al restaurar, se comprueba que la ubicación original exista. Si la unidad está desconectada, el elemento permanece en la Papelera; no se crean carpetas de montaje falsas en el disco interno. Cuando vuelvas a conectar la unidad, puedes restaurarlo a su ubicación original. La copia y la restauración se realizan en segundo plano.

## Análisis de almacenamiento

Desde el menú contextual de una unidad (clic derecho → Almacenamiento) se abre un informe de solo lectura con capacidad libre/usada, archivos y carpetas más grandes, distribución por extensiones, carpetas de caché comunes y duplicados comparados mediante SHA-256. El recorrido se realiza en segundo plano y no atraviesa otros sistemas de archivos montados dentro de la unidad. No elimina ni cambia archivos. La comparación de duplicados limita el volumen de lectura para evitar análisis excesivamente pesados y avisa cuando alcanza ese límite.

## Actualización en vivo y navegación

El análisis emite instantáneas mientras recorre la unidad (por avance de archivos y por intervalo temporal), de modo que los archivos más grandes, tipos, carpetas y cachés aparecen antes de terminar. La fase posterior va incorporando duplicados conforme se verifican por SHA-256. Al navegar a otra ubicación, abrir otra pestaña o cambiar de pestaña, la vista se cierra y el análisis se cancela; los resultados tardíos de análisis anteriores se descartan mediante un identificador de generación.

## Panel visual y progreso del análisis

El recorrido de archivos utiliza un indicador de actividad sin porcentaje porque el total de archivos no se conoce hasta completar el recorrido. Los contadores de archivos, carpetas y bytes se actualizan durante el proceso. La verificación SHA-256 calcula previamente el número exacto de archivos candidatos dentro de los límites de seguridad y muestra una barra y porcentaje reales (comparados / planificados). El panel incluye anillos de capacidad, composición por tipos de archivos y espacio duplicado, además de una gráfica de evolución del análisis.

El panel adapta márgenes, separación, alturas, tamaño de anillos y distribución de tarjetas al ancho real de su zona de contenido. Las métricas usan hasta cuatro columnas; las gráficas pasan de una a tres columnas según el espacio disponible y las listas inferiores usan una o dos. Los colores y superficies se toman del tema activo de DevCenterX Files para conservar la apariencia en modo claro y oscuro.

## Modo rápido en análisis de almacenamiento

Cuando Modo rápido está activado, el panel puede mostrar una vista previa provisional con los metadatos de directorios ya precargados, mientras el recorrido normal verifica el contenido real. También conserva localmente hashes SHA-256 de archivos comparados anteriormente. Un hash solo se reutiliza cuando coinciden dispositivo, inode, tamaño, fecha de modificación y fecha de cambio; al variar cualquiera de estos datos, el archivo vuelve a comprobarse. Desactivar Modo rápido limpia esta caché adicional.

Los resultados nuevos aparecen con animación escalonada. Las filas de archivos, carpetas, cachés y duplicados ajustan altura, énfasis tipográfico y barras de tamaño según la cantidad de resultados y el tamaño relativo de cada elemento.

## Dependencias y tipografías en Linux

En Kali/Debian, instala las dependencias del sistema con:

```bash
sudo apt install python3-gi python3-pyqt6 python3-pyqt6.qtqml python3-pyqt6.qtquick fonts-ibm-plex libarchive-tools
```

DevCenterX Files incluye Material Symbols Rounded en devcenterx_files/assets/fonts/ y la registra antes de cargar QML, para que los iconos se representen mediante ligaduras aunque la fuente no esté instalada globalmente. Su licencia Apache 2.0 y atribución se incluyen junto al archivo de fuente. IBM Plex Sans y IBM Plex Mono se proporcionan mediante el paquete del sistema fonts-ibm-plex.

libarchive-tools proporciona bsdtar, utilizado para comprimir y extraer archivos. La aplicación instalada en el directorio del usuario no depende de que la unidad USB del proyecto esté montada.
Asignación automática afinada por ruta: 570 carpetas comprobadas, 541 diseños originales distintos (de 541 recursos visuales disponibles); se priorizan logos específicos y estilos reales del tema, con repeticiones limitadas a los casos restantes. Las elecciones manuales continúan teniendo prioridad.

Asignación automática refinada: 586 rutas en el mapa, 541 recursos visuales únicos y 45 reutilizaciones; se priorizan logos dedicados y diseños originales del tema. Las selecciones manuales conservan prioridad.
