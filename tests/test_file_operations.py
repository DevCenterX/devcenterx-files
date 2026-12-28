import os
import tempfile
import unittest
from pathlib import Path

from PyQt6.QtCore import QCoreApplication, QEventLoop, QTimer
from PyQt6.QtGui import QGuiApplication

PACKAGE_ROOT = os.environ.get("DCX_FILES_PACKAGE_ROOT")
if PACKAGE_ROOT:
    import sys
    sys.path.insert(0, PACKAGE_ROOT)

from devcenterx_files.app import Files


class FileOperationsRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])
        # Files owns recurring Qt timers and background workers; retain one
        # instance for the process lifetime instead of destroying it per test.
        cls.fm = Files()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="dcx-files-tests-")
        self.root = Path(self.temp.name)
        self.source_dir = self.root / "origen"
        self.dest_dir = self.root / "destino"
        self.source_dir.mkdir()
        self.dest_dir.mkdir()
        self.fm = type(self).fm
        QGuiApplication.clipboard().clear()
        QCoreApplication.processEvents()

    def tearDown(self):
        QGuiApplication.clipboard().clear()
        QCoreApplication.processEvents()
        self.temp.cleanup()

    def _process_events(self, milliseconds=40):
        loop = QEventLoop()
        QTimer.singleShot(milliseconds, loop.quit)
        loop.exec()

    def _wait_for_job(self, starter, timeout_ms=12000):
        loop = QEventLoop()
        result = []
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)

        def finished(title, error):
            result.append((title, error))
            loop.quit()

        self.fm.jobFinished.connect(finished)
        starter()
        timer.start(timeout_ms)
        loop.exec()
        try:
            self.fm.jobFinished.disconnect(finished)
        except (TypeError, RuntimeError):
            pass
        self.assertTrue(result, "La operación no emitió jobFinished antes del timeout")
        return result[-1]

    def test_cut_paths_tracks_clipboard_and_copy_clears_it(self):
        source = self.source_dir / "foto con acento á.jpg"
        source.write_bytes(b"imagen de prueba")

        self.fm.setClipboard([str(source)], True)
        self.assertEqual(getattr(self.fm, "cutPaths", []), [str(source)])

        self.fm.setClipboard([str(source)], False)
        self.assertEqual(getattr(self.fm, "cutPaths", []), [])

    def test_cut_paste_moves_file_and_clears_clipboard(self):
        source = self.source_dir / "archivo con espacio y á.txt"
        target = self.dest_dir / source.name
        source.write_text("contenido de prueba", encoding="utf-8")
        self.fm.setClipboard([str(source)], True)

        title, error = self._wait_for_job(lambda: self.fm.paste(str(self.dest_dir)))

        self.assertEqual(error, "")
        self.assertFalse(source.exists())
        self.assertEqual(target.read_text(encoding="utf-8"), "contenido de prueba")
        self.assertEqual(getattr(self.fm, "cutPaths", []), [])

    def test_failed_paste_keeps_cut_item(self):
        source = self.source_dir / "conservar.txt"
        source.write_text("original", encoding="utf-8")
        self.fm.setClipboard([str(source)], True)

        self.fm.paste(str(self.root / "destino-inexistente"))
        self._process_events()

        self.assertTrue(source.exists())
        self.assertEqual(source.read_text(encoding="utf-8"), "original")
        self.assertEqual(getattr(self.fm, "cutPaths", []), [str(source)])

    def test_rename_file_emits_parent_refresh(self):
        source = self.source_dir / "antes.txt"
        target = self.source_dir / "renombrado ñ.txt"
        source.write_text("contenido", encoding="utf-8")
        refreshed = []
        slot = lambda path: refreshed.append(path)
        self.fm.dirChanged.connect(slot)

        error = self.fm.rename(str(source), target.name)
        self._process_events()
        try:
            self.fm.dirChanged.disconnect(slot)
        except (TypeError, RuntimeError):
            pass

        self.assertEqual(error, "")
        self.assertTrue(target.exists())
        self.assertIn(str(self.source_dir), refreshed)

    def test_rename_collision_with_dangling_symlink_does_not_overwrite(self):
        source = self.source_dir / "origen-symlink.txt"
        destination = self.source_dir / "destino-symlink.txt"
        missing_target = self.source_dir / "objetivo-ausente.txt"
        source.write_text("origen", encoding="utf-8")
        os.symlink(str(missing_target), destination)
        refreshed = []
        slot = lambda path: refreshed.append(path)
        self.fm.dirChanged.connect(slot)

        error = self.fm.rename(str(source), destination.name)
        self._process_events()
        try:
            self.fm.dirChanged.disconnect(slot)
        except (TypeError, RuntimeError):
            pass

        self.assertTrue(error)
        self.assertTrue(source.exists())
        self.assertEqual(source.read_text(encoding="utf-8"), "origen")
        self.assertTrue(destination.is_symlink())
        self.assertEqual(os.readlink(destination), str(missing_target))
        self.assertNotIn(str(self.source_dir), refreshed)

    def test_rename_collision_does_not_overwrite_or_refresh(self):
        source = self.source_dir / "origen.txt"
        target = self.source_dir / "destino.txt"
        source.write_text("origen", encoding="utf-8")
        target.write_text("destino", encoding="utf-8")
        refreshed = []
        slot = lambda path: refreshed.append(path)
        self.fm.dirChanged.connect(slot)

        error = self.fm.rename(str(source), target.name)
        self._process_events()
        try:
            self.fm.dirChanged.disconnect(slot)
        except (TypeError, RuntimeError):
            pass

        self.assertTrue(error)
        self.assertEqual(source.read_text(encoding="utf-8"), "origen")
        self.assertEqual(target.read_text(encoding="utf-8"), "destino")
        self.assertNotIn(str(self.source_dir), refreshed)


if __name__ == "__main__":
    unittest.main()



class RenameAndStabilityTests(FileOperationsRegressionTests):
    """Regresiones de estabilidad diaria (2026-12-21)."""

    def test_rename_rejects_invalid_names_and_keeps_original(self):
        source = self.source_dir / "original.txt"
        source.write_text("datos", encoding="utf-8")
        for bad in ("", "   ", ".", "..", "a/b.txt", "x" * 300):
            error = self.fm.rename(str(source), bad)
            self.assertTrue(error, f"debió rechazar {bad!r}")
            self.assertEqual(source.read_text(encoding="utf-8"), "datos")

    def test_rename_same_name_and_trim_and_case_only(self):
        source = self.source_dir / "Foto.JPG"
        source.write_text("img", encoding="utf-8")
        self.assertEqual(self.fm.rename(str(source), "Foto.JPG"), "")
        self.assertEqual(self.fm.rename(str(source), "  foto.jpg  "), "")
        self.assertTrue((self.source_dir / "foto.jpg").exists())
        self.assertFalse(source.exists())

    def test_rename_hidden_file(self):
        source = self.source_dir / ".oculto"
        source.write_text("h", encoding="utf-8")
        self.assertEqual(self.fm.rename(str(source), ".renombrado"), "")
        self.assertTrue((self.source_dir / ".renombrado").exists())

    def test_rename_without_permission_keeps_original(self):
        locked = self.root / "sin-permiso"
        locked.mkdir()
        source = locked / "protegido.txt"
        source.write_text("datos", encoding="utf-8")
        os.chmod(locked, 0o555)
        try:
            error = self.fm.rename(str(source), "nuevo.txt")
            self.assertTrue(error)
            self.assertEqual(source.read_text(encoding="utf-8"), "datos")
        finally:
            os.chmod(locked, 0o755)

    def test_rename_missing_source(self):
        error = self.fm.rename(str(self.source_dir / "no-existe.txt"), "x.txt")
        self.assertTrue(error)

    def test_new_folder_and_file_reject_slash(self):
        self.assertEqual(self.fm.newFolder(str(self.source_dir), "a/b"), "")
        self.assertEqual(self.fm.newFile(str(self.source_dir), "a/b.txt"), "")
        self.assertFalse((self.source_dir / "a").exists())
        created = self.fm.newFolder(str(self.source_dir), "Carpeta ñ")
        self.assertTrue(os.path.isdir(created))
        created_file = self.fm.newFile(str(self.source_dir), "nota.txt")
        self.assertTrue(os.path.isfile(created_file))

    def test_copy_paste_conflict_never_overwrites(self):
        source = self.source_dir / "doc.txt"
        existing = self.dest_dir / "doc.txt"
        source.write_text("nuevo", encoding="utf-8")
        existing.write_text("viejo", encoding="utf-8")
        self.fm.setClipboard([str(source)], False)
        title, error = self._wait_for_job(lambda: self.fm.paste(str(self.dest_dir)))
        self.assertEqual(error, "")
        self.assertEqual(existing.read_text(encoding="utf-8"), "viejo")
        copies = [p for p in self.dest_dir.iterdir() if p.name != "doc.txt"]
        self.assertEqual(len(copies), 1)
        self.assertEqual(copies[0].read_text(encoding="utf-8"), "nuevo")
        self.assertTrue(source.exists())

    def test_cut_paste_same_folder_is_clear_noop(self):
        source = self.source_dir / "quieto.txt"
        source.write_text("datos", encoding="utf-8")
        self.fm.setClipboard([str(source)], True)
        toasts = []
        slot = lambda msg: toasts.append(msg)
        self.fm.toast.connect(slot)
        try:
            self.fm.paste(str(self.source_dir))
            self._process_events(200)
        finally:
            self.fm.toast.disconnect(slot)
        self.assertTrue(source.exists())
        self.assertEqual(getattr(self.fm, "cutPaths", []), [])
        self.assertTrue(any("Ya está en esta carpeta" in t for t in toasts), toasts)

    def test_transfer_into_own_subfolder_rejected(self):
        folder = self.source_dir / "padre"
        child = folder / "hijo"
        child.mkdir(parents=True)
        self.fm.transfer([str(folder)], str(child), True)
        self._process_events(200)
        self.assertTrue(child.is_dir())
        self.assertTrue(folder.is_dir())

    def test_delete_forever_temp_and_protected_home(self):
        victim = self.source_dir / "borrar.txt"
        victim.write_text("x", encoding="utf-8")
        title, error = self._wait_for_job(lambda: self.fm.deleteForever([str(victim)]))
        self.assertEqual(error, "")
        self.assertFalse(victim.exists())
        # HOME está protegido: no debe iniciar trabajo ni tocar nada.
        self.fm.deleteForever([os.path.expanduser("~")])
        self._process_events(200)
        self.assertTrue(os.path.isdir(os.path.expanduser("~")))

    def test_broken_symlink_entry_and_rename(self):
        link = self.source_dir / "enlace-roto"
        os.symlink(str(self.source_dir / "ausente"), link)
        entry = self.fm.info(str(link))
        self.assertTrue(entry["symlink"])
        self.assertTrue(entry["broken"])
        self.assertEqual(self.fm.rename(str(link), "enlace-renombrado"), "")
        self.assertTrue((self.source_dir / "enlace-renombrado").is_symlink())

    def test_list_large_folder_batches_and_completes(self):
        big = self.root / "grande"
        big.mkdir()
        for i in range(1100):
            (big / f"archivo-{i:04d}.txt").write_text("x", encoding="utf-8")
        batches, loaded = [], []
        loop = QEventLoop()
        timer = QTimer(); timer.setSingleShot(True); timer.timeout.connect(loop.quit)

        def on_batch(token, path, total, invalid):
            batches.append(total)

        def on_loaded(token, path, error):
            loaded.append((self.fm.entriesModel.rowCount(), error))
            loop.quit()

        self.fm.directoryBatch.connect(on_batch)
        self.fm.directoryLoaded.connect(on_loaded)
        try:
            self.fm.list(str(big))
            timer.start(15000)
            loop.exec()
        finally:
            self.fm.directoryBatch.disconnect(on_batch)
            self.fm.directoryLoaded.disconnect(on_loaded)
        self.assertTrue(loaded, "list() no completó")
        self.assertEqual(loaded[-1], (1100, ""))
        self.assertTrue(batches, "debió emitir tandas antes de terminar")

    def test_search_finds_nested_file(self):
        nested = self.source_dir / "sub" / "profunda"
        nested.mkdir(parents=True)
        (nested / "buscame-ñ.txt").write_text("x", encoding="utf-8")
        results = []
        loop = QEventLoop()
        timer = QTimer(); timer.setSingleShot(True); timer.timeout.connect(loop.quit)

        def on_results(token, total, done):
            if done:
                for i in range(self.fm.entriesModel.rowCount()):
                    results.append(self.fm.entryAt(i))
                loop.quit()

        self.fm.searchResults.connect(on_results)
        try:
            self.fm.search(str(self.source_dir), "buscame")
            timer.start(10000)
            loop.exec()
        finally:
            self.fm.searchResults.disconnect(on_results)
        self.assertTrue(any(i["name"] == "buscame-ñ.txt" for i in results))
