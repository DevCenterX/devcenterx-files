"""Regresiones 1.3.3: carpetas planas con muchísimos archivos.

Queja de Justin: «con muchos archivos gestionando, moviendo o haciendo
algo con ellos el explorador se traba» y «a veces aparece el aviso de que
no responde». Causas cazadas con ventana real y carpeta plana de 100.000:
ordenar en JS en cada lote, modelo JS reseteado por lote, cutPaths
re-analizado por delegado (y su iteración desde QML era O(n^2)), tamaño
de selección con stat por archivo y preparación síncrona de operaciones
masivas. Estas pruebas fijan el comportamiento nuevo.
"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

from PyQt6.QtCore import QCoreApplication, QEventLoop, QTimer
from PyQt6.QtGui import QGuiApplication

PACKAGE_ROOT = os.environ.get("DCX_FILES_PACKAGE_ROOT")
if PACKAGE_ROOT:
    sys.path.insert(0, PACKAGE_ROOT)

from devcenterx_files.app import EntriesModel, Files


def _entry(name, size=0, mtime=0, is_dir=False, hidden=False):
    return {"name": name, "nameKey": name.casefold(), "path": "/x/" + name,
            "dir": is_dir, "size": size, "mtime": mtime, "hidden": hidden,
            "icon": "text-x-generic", "thumb": "", "desc": "Texto",
            "type": "text/plain", "symlink": False, "broken": False, "origin": ""}


class EntriesModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def test_append_sort_filter_remove(self):
        model = EntriesModel()
        model.append([_entry("b.txt", size=2), _entry("a.txt", size=1),
                      _entry(".oculto", hidden=True), _entry("carpeta", is_dir=True)])
        self.assertEqual(model.rowCount(), 3)  # oculto filtrado
        model.refresh("name", True, False)
        names = [model.data(model.index(i), EntriesModel._ROLE_IDS and
                            list(EntriesModel._ROLE_IDS)[0]) for i in range(model.rowCount())]
        self.assertEqual(names, ["carpeta", "a.txt", "b.txt"])  # carpetas primero
        model.refresh("size", False, True)
        self.assertEqual(model.rowCount(), 4)
        model.remove_paths(["/x/a.txt"])
        self.assertEqual(model.rowCount(), 3)


class ManyFilesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])
        cls.fm = Files()

    def test_flat_folder_20000_loads_without_ui_freeze(self):
        fm = type(self).fm
        with tempfile.TemporaryDirectory(prefix="dcx-many-") as tmp:
            for i in range(20000):
                Path(tmp, f"archivo-{i:05d}.txt").touch()
            loop = QEventLoop()
            gaps = []
            last = [time.perf_counter()]
            heartbeat = QTimer()
            heartbeat.setInterval(10)

            def beat():
                now = time.perf_counter()
                gaps.append(now - last[0])
                last[0] = now

            heartbeat.timeout.connect(beat)
            result = {}

            def loaded(token, path, error):
                result.update(error=error)
                loop.quit()

            fm.directoryLoaded.connect(loaded)
            timeout = QTimer()
            timeout.setSingleShot(True)
            timeout.timeout.connect(loop.quit)
            try:
                heartbeat.start()
                started = time.perf_counter()
                fm.list(tmp)
                timeout.start(60000)
                loop.exec()
                elapsed = time.perf_counter() - started
            finally:
                heartbeat.stop()
                fm.directoryLoaded.disconnect(loaded)
            self.assertEqual(result.get("error"), "")
            # Todo llegó por lotes al modelo Python, sin objetos JS.
            self.assertEqual(fm.entriesModel.rowCount(), 20000)
            self.assertLess(elapsed, 20)
            self.assertLess(max(gaps or [0]), 0.5,
                            f"hueco UI de {max(gaps or [0]):.2f}s")

    def test_cut_set_is_dict_and_clipboard_cache(self):
        fm = type(self).fm
        paths = [f"/tmp/dcx-no-existe-{i}.txt" for i in range(5000)]
        fm.setClipboard(paths, True)
        QCoreApplication.processEvents()
        self.assertIsInstance(fm.cutSet, dict)
        self.assertEqual(len(fm.cutSet), 5000)
        self.assertTrue(fm.cutSet[paths[0]])
        QGuiApplication.clipboard().clear()
        QCoreApplication.processEvents()

    def test_hidden_toggle_and_selection_20000_fast(self):
        # Regresión 1.3.4: mostrar ocultos reordenaba la lista JS con
        # Intl.Collator (3,6 s a 20.000; a 100.000 no terminaba) y la
        # selección construía objetos JS. Ahora todo vive en Python.
        fm = type(self).fm
        model = fm.entriesModel
        entries = [_entry(f"archivo-{i:05d}.txt", size=3) for i in range(20000)]
        entries += [_entry(f".oculto-{i:03d}.txt", hidden=True) for i in range(100)]
        model.set_entries(entries, "name", True, False)
        deadline = time.time() + 10
        while not model._sorted and time.time() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.01)
        self.assertEqual(model.rowCount(), 20000)
        started = time.perf_counter()
        model.refresh("name", True, True)
        self.assertLess(time.perf_counter() - started, 0.2)
        self.assertEqual(model.rowCount(), 20100)
        started = time.perf_counter()
        model.refresh("name", True, False)
        self.assertLess(time.perf_counter() - started, 0.2)
        self.assertEqual(model.rowCount(), 20000)
        started = time.perf_counter()
        model.select_all()
        self.assertLess(time.perf_counter() - started, 0.2)
        self.assertEqual(model.sel_count, 20000)
        self.assertEqual(model.sel_size, 60000)
        summary = model.selection_summary()
        self.assertEqual(summary["count"], 20000)
        self.assertEqual(len(model.selected_paths()), 20000)
        model.clear_selection()
        self.assertEqual(model.sel_count, 0)

    def test_sort_20000_async_applies(self):
        fm = type(self).fm
        model = fm.entriesModel
        entries = [_entry(f"archivo-{i:05d}.txt", size=i, mtime=i)
                   for i in range(20000)]
        model.set_entries(entries, "size", False, False)
        deadline = time.time() + 10
        while not model._sorted and time.time() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.01)
        self.assertTrue(model._sorted)
        first = model.entry_at(0)
        self.assertEqual(first.size, 19999)

    def test_massive_trash_preparation_does_not_block_ui(self):
        fm = type(self).fm
        paths = [f"/tmp/dcx-no-existe-{i}.txt" for i in range(20000)]
        started = time.perf_counter()
        fm.trash(paths)  # preparación diferida a un hilo
        self.assertLess(time.perf_counter() - started, 0.5)


if __name__ == "__main__":
    unittest.main()
