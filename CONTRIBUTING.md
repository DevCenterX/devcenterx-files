# Contribuir a DevCenterX Files

Gracias por tu interés en mejorar DevCenterX Files, el explorador de archivos
nativo de DevCenterX (Python, PyQt6 y Qt Quick/QML).

## Ejecutar en desarrollo

Desde una sesión gráfica Linux con Python 3, PyQt6, PyGObject/Gio y las
bibliotecas Qt necesarias:

```bash
./run.sh
```

Para probar otro backend Qt:

```bash
DEVCENTERX_FILES_QPA_PLATFORM=wayland ./run.sh
```

## Ejecutar las pruebas

```bash
QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests -v
```

## Reportar un problema

Abre una issue e incluye:

- Qué hiciste, paso a paso, y qué esperabas que pasara.
- Qué pasó en realidad (mensaje de error completo si lo hay).
- Tu distribución Linux, versión de Python y si usas X11 o Wayland.
- Si el fallo es de rendimiento, cuántos archivos tenía la carpeta.

No incluyas contraseñas, claves ni rutas con datos personales en las issues.

## Enviar un cambio

1. Crea una rama desde `main` con un nombre corto, por ejemplo
   `fix/renombrado` o `docs/readme`.
2. Haz un cambio pequeño y enfocado; evita mezclar temas distintos.
3. Ejecuta las pruebas antes de abrir la pull request.
4. Describe en la pull request qué cambia, por qué, y cómo lo probaste.

## Estructura rápida

- `devcenterx_files/app.py`: lógica del explorador y operaciones de archivos.
- `devcenterx_files/qml/`: ventana, navegación, pestañas y menús.
- `devcenterx_files/assets/`: recursos SVG propios.
- `tests/`: pruebas de regresión.
