"""Regresión UI: renombrar en el lugar debe sobrevivir a un clic en el campo.

Bug 2026-12-21: el MouseArea de la tarjeta/fila quedaba encima del editor,
robaba el foco al hacer clic para colocar el cursor y la edición se
cancelaba («no me deja renombrar»).
"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PACKAGE_ROOT = os.environ.get("DCX_FILES_PACKAGE_ROOT")
if PACKAGE_ROOT:
    sys.path.insert(0, PACKAGE_ROOT)
else:
    PACKAGE_ROOT = str(Path(__file__).resolve().parent.parent)
    sys.path.insert(0, PACKAGE_ROOT)

from PyQt6.QtCore import QMetaObject, QPoint, QPointF, Qt, Q_ARG, QUrl  # noqa: E402
from PyQt6.QtGui import QGuiApplication  # noqa: E402
from PyQt6.QtQml import QQmlApplicationEngine  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402

from devcenterx_files.app import Files, IconProvider, ThumbProvider  # noqa: E402


class RenameUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def _pump(self, ms=500):
        end = time.time() + ms / 1000
        while time.time() < end:
            self.app.processEvents()
            QTest.qWait(20)

    def test_click_in_editor_keeps_editing_and_enter_renames(self):
        with tempfile.TemporaryDirectory(prefix="dcx-rename-ui-") as tmp:
            target = os.path.join(tmp, "antes.txt")
            Path(target).write_text("hola", encoding="utf-8")
            fm = Files()
            engine = QQmlApplicationEngine()
            engine.addImageProvider("icon", IconProvider())
            engine.addImageProvider("thumb", ThumbProvider())
            ctx = engine.rootContext()
            ctx.setContextProperty("fm", fm)
            ctx.setContextProperty("startPaths", [tmp])
            ctx.setContextProperty("shotPath", "")
            ctx.setContextProperty("demoAction", "")
            qml = Path(PACKAGE_ROOT) / "devcenterx_files" / "qml" / "Main.qml"
            engine.load(QUrl.fromLocalFile(str(qml)))
            roots = engine.rootObjects()
            self.assertTrue(roots, "Main.qml no cargó")
            win = roots[0]
            try:
                self._pump(1500)
                # Localiza el Browser por sus propiedades.
                browser, stack, seen, keep = None, [win], set(), []  # keep: evita reutilizar id() de wrappers Qt
                while stack and browser is None:
                    obj = stack.pop()
                    if id(obj) in seen:
                        continue
                    seen.add(id(obj)); keep.append(obj)
                    try:
                        if obj.property("renaming") is not None and obj.property("pendingSelect") is not None:
                            browser = obj
                            break
                    except Exception:
                        pass
                    stack.extend(obj.children())
                    if hasattr(obj, "childItems"):
                        try:
                            stack.extend(obj.childItems())
                        except Exception:
                            pass
                self.assertIsNotNone(browser, "no se encontró el Browser")
                QMetaObject.invokeMethod(browser, "selectOnly", Q_ARG("QVariant", target))
                self._pump(200)
                QMetaObject.invokeMethod(browser, "startRename", Q_ARG("QVariant", target))
                self._pump(600)
                self.assertEqual(browser.property("renaming"), target)
                editor = QGuiApplication.focusObject()
                self.assertIsNotNone(editor, "el editor no recibió el foco")
                self.assertEqual(editor.property("text"), "antes.txt")
                # Clic en el centro del campo, como para colocar el cursor.
                pos = editor.mapToScene(QPointF(editor.property("width") / 2,
                                                 editor.property("height") / 2))
                QTest.mouseClick(win, Qt.MouseButton.LeftButton,
                                 Qt.KeyboardModifier.NoModifier,
                                 QPoint(int(pos.x()), int(pos.y())))
                self._pump(400)
                self.assertEqual(browser.property("renaming"), target,
                                 "el clic en el editor canceló el renombrado")
                editor = QGuiApplication.focusObject()
                self.assertIsNotNone(editor)
                editor.setProperty("cursorPosition", 0)
                QMetaObject.invokeMethod(editor, "selectAll")
                for ch in "nuevo":
                    QTest.keyClick(win, getattr(Qt.Key, "Key_" + ch.upper()))
                QTest.keyClick(win, Qt.Key.Key_Period)
                for ch in "txt":
                    QTest.keyClick(win, getattr(Qt.Key, "Key_" + ch.upper()))
                self._pump(200)
                QTest.keyClick(win, Qt.Key.Key_Return)
                self._pump(800)
                self.assertEqual(browser.property("renaming"), "")
                self.assertTrue(os.path.isfile(os.path.join(tmp, "nuevo.txt")),
                                f"contenido: {os.listdir(tmp)}")
                self.assertFalse(os.path.exists(target))
            finally:
                win.close()
                engine.deleteLater()
                self._pump(300)


if __name__ == "__main__":
    unittest.main()
