# Corrección de cortar, pegar y renombrar — diseño

**Objetivo.** Hacer que DevCenterX Files muestre con claridad los elementos cortados y que el renombrado actualice la carpeta inmediatamente después de completarse.

**Estado y causa confirmada.** El motor instalado ya completa correctamente un movimiento de prueba y limpia el portapapeles al terminar. La interfaz QML, en cambio, fija `cut: false` para las tarjetas y no consulta el estado real del portapapeles. El renombrado del motor también funciona en una prueba temporal, pero la vista depende de `QFileSystemWatcher` para refrescar la lista; algunos proveedores y montajes no garantizan esa notificación.

**Alcance.**
- Exponer como propiedad QML la lista de rutas realmente marcadas como cortadas en `x-special/gnome-copied-files`.
- Invalidar el estado de corte al sustituir el portapapeles, y conservarlo ante un pegado fallido o cancelado.
- Atenuar suavemente los elementos cortados y mostrar un indicador de tijeras tanto en cuadrícula como en lista; restaurar su aspecto cuando el movimiento se complete.
- Tras un renombrado correcto, solicitar explícitamente la recarga de la carpeta y seleccionar el nombre nuevo, sin depender del watcher.
- Mantener el motor de transferencia existente: no sobrescribir destinos, no retirar el origen antes de confirmar la copia en transferencias entre sistemas de archivos y mantener el comportamiento de progreso y errores.

**Fuera de alcance.** No rehacer el motor de transferencias, no cambiar la organización del explorador ni modificar archivos personales. No reemplazar la versión instalada por la copia de código fuente antigua; portar solo los cambios compatibles a ambas copias.

**Enfoques considerados.**
1. Añadir estado observable del portapapeles y un evento explícito de recarga en el QML existente — elegido: aprovecha el motor actual, corrige las dos causas observadas y reduce el riesgo.
2. Sustituir el motor completo de archivos — descartado: el movimiento y el renombrado del motor instalado ya pasaron pruebas temporales; sustituirlo ampliaría innecesariamente el riesgo.
3. Corregir el módulo HTML de herramientas en lugar de DevCenterX Files — descartado: la aplicación que se está ejecutando es la aplicación nativa PyQt6/Qt Quick.

**Diseño visual.** Los elementos cortados se verán ligeramente atenuados, con un pequeño indicador de tijeras usando los símbolos ya disponibles en el tema. La transición será breve y limitada a opacidad/color; no se animará el diseño ni se añadirán destellos.

**Compatibilidad y seguridad.** Mantener Python/PyQt6 y Qt Quick/QML; sin dependencias nuevas. La misma lógica se portará a fuente e instalación sin copiar encima las funciones adicionales de la versión instalada ni perder las diferencias existentes. Las pruebas usarán exclusivamente carpetas temporales.
