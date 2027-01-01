# Preguntas frecuentes para empezar en Linux

## ¿Qué necesito?

Para abrir la ventana necesitas una sesión gráfica de Linux, Python 3,
PyGObject (Gio), PyQt6 y los módulos de Qt para QML y Qt Quick.
En un sistema con APT que ofrezca estos paquetes, el [README](../README.md)
indica cómo instalar también las fuentes y las herramientas de archivos:

```bash
sudo apt install python3-gi python3-pyqt6 python3-pyqt6.qtqml python3-pyqt6.qtquick fonts-ibm-plex libarchive-tools
```

## ¿Cómo lo abro desde el código fuente?

Abre una terminal en la carpeta del proyecto, donde está `run.sh`, y ejecuta:

```bash
./run.sh
```

El lanzador prepara las rutas de Python y usa `xcb` de forma predeterminada.
Si estás en una sesión Wayland y quieres probar su backend nativo:

```bash
DEVCENTERX_FILES_QPA_PLATFORM=wayland ./run.sh
```

## ¿Qué hago si falta PyQt6 o no carga QML?

Si aparece `No module named 'PyQt6'`, comprueba que el Python 3 que usa
el lanzador tenga acceso a `python3-pyqt6`. Un entorno virtual puede ocultar
los paquetes del sistema. Si el error menciona QtQml o QtQuick, revisa
`python3-pyqt6.qtqml` y `python3-pyqt6.qtquick` en la lista de arriba.
Cambiar a Wayland no instala esos módulos.

## ¿Cómo ejecuto las pruebas?

Desde la misma carpeta, ejecuta:

```bash
QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests -v
```

El modo `offscreen` permite ejecutar las pruebas sin mostrar las ventanas.
También necesita las bibliotecas de Qt. Si una prueba falla, anota su nombre
y el mensaje de error. Elimina las rutas personales antes de compartirlos.
