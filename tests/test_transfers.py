"""Regresiones del motor de transferencias 1.3.0 (solo directorios temporales).

La queja que originó esta versión: «se traba la ventana» al copiar/mover.
Estas pruebas miden que el hilo de la interfaz sigue respondiendo (un
QTimer de 25 ms no debe quedarse sin disparar más de medio segundo)
mientras se copia un archivo grande y miles de archivos pequeños.
"""
import errno
import hashlib
import os
import shutil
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

from devcenterx_files.app import Files, _rename_no_replace_fallback


def _write_pattern(path, size_mb):
    unit = b"DevCenterX-Files-1.3.0-"
    block = (unit * (1024 * 1024 // len(unit) + 1))[: 1024 * 1024]
    with open(path, "wb") as stream:
        for _ in range(size_mb):
            stream.write(block)


class TransferEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])
        cls.fm = Files()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="dcx-transfer-tests-")
        self.root = Path(self.temp.name)
        self.src = self.root / "origen"; self.src.mkdir()
        self.dst = self.root / "destino"; self.dst.mkdir()
        self.fm = type(self).fm
        with self.fm._undo_lock:
            self.fm._undo_stack.clear()
        self.fm._last_failed_transfer = None

    def tearDown(self):
        QGuiApplication.clipboard().clear()
        QCoreApplication.processEvents()
        # Restaura permisos de archivos ilegibles creados en las pruebas.
        for root, dirs, files in os.walk(self.root):
            for name in files:
                try:
                    os.chmod(os.path.join(root, name), 0o644)
                except OSError:
                    pass
        self.temp.cleanup()

    def _wait_job(self, starter, timeout_ms=60000):
        loop = QEventLoop(); result = []
        timer = QTimer(); timer.setSingleShot(True); timer.timeout.connect(loop.quit)
        def finished(title, error):
            result.append((title, error)); loop.quit()
        self.fm.jobFinished.connect(finished)
        starter(); timer.start(timeout_ms); loop.exec()
        try:
            self.fm.jobFinished.disconnect(finished)
        except (TypeError, RuntimeError):
            pass
        self.assertTrue(result, "sin jobFinished")
        return result[-1]

    def _wait_job_measuring_ui(self, starter, timeout_ms=120000):
        """Espera el trabajo midiendo el hueco máximo entre ticks de la UI."""
        loop = QEventLoop(); result = []; ticks = []
        ticker = QTimer(); ticker.setInterval(25)
        ticker.timeout.connect(lambda: ticks.append(time.monotonic()))
        timer = QTimer(); timer.setSingleShot(True); timer.timeout.connect(loop.quit)
        def finished(title, error):
            result.append((title, error)); loop.quit()
        self.fm.jobFinished.connect(finished)
        ticker.start()
        starter(); timer.start(timeout_ms); loop.exec()
        ticker.stop()
        try:
            self.fm.jobFinished.disconnect(finished)
        except (TypeError, RuntimeError):
            pass
        self.assertTrue(result, "sin jobFinished")
        gaps = [b - a for a, b in zip(ticks, ticks[1:])]
        return result[-1], (max(gaps) if gaps else 0.0), len(ticks)

    # ---------------------------------------------------------- UI responde
    def test_large_file_copy_ui_stays_responsive(self):
        source = self.src / "grande.bin"
        _write_pattern(source, 640)
        expected = hashlib.sha256(source.read_bytes()).hexdigest()
        old = Files._VERIFY_COPY_BYTES
        Files._VERIFY_COPY_BYTES = 1024 * 1024  # ejercita hash en una pasada
        try:
            (title, error), max_gap, ticks = self._wait_job_measuring_ui(
                lambda: self.fm.transfer([str(source)], str(self.dst), False))
        finally:
            Files._VERIFY_COPY_BYTES = old
        self.assertEqual(error, "")
        self.assertEqual(
            hashlib.sha256((self.dst / "grande.bin").read_bytes()).hexdigest(),
            expected)
        self.assertGreater(ticks, 3, "la UI apenas disparó ticks durante la copia")
        self.assertLess(max_gap, 0.5,
                        f"la ventana se trabó {max_gap:.2f}s durante la copia")

    def test_many_small_files_ui_stays_responsive(self):
        tree = self.src / "arbol"; tree.mkdir()
        total = 0
        for folder in range(30):
            sub = tree / f"carpeta-{folder:02d}"; sub.mkdir()
            for index in range(100):
                (sub / f"archivo-{index:03d}.txt").write_text(f"{folder}-{index}")
                total += 1
        (title, error), max_gap, ticks = self._wait_job_measuring_ui(
            lambda: self.fm.transfer([str(tree)], str(self.dst), False))
        self.assertEqual(error, "")
        copied = sum(1 for _ in (self.dst / "arbol").rglob("*.txt"))
        self.assertEqual(copied, total)
        self.assertLess(max_gap, 0.5,
                        f"la ventana se trabó {max_gap:.2f}s copiando miles de archivos")

    # ---------------------------------------------------------- cancelación
    def test_cancel_large_copy_keeps_source_and_no_partial(self):
        source = self.src / "cancelable.bin"
        _write_pattern(source, 512)
        jid = self.fm.transfer([str(source)], str(self.dst), True)
        self.assertTrue(jid)
        QTimer.singleShot(120, lambda: self.fm.cancelJob(jid))
        # Espera a que la tarea termine (cancelada) sin bloquear la UI.
        loop = QEventLoop(); result = []
        def finished(title, error):
            result.append((title, error)); loop.quit()
        self.fm.jobFinished.connect(finished)
        guard = QTimer(); guard.setSingleShot(True); guard.timeout.connect(loop.quit)
        guard.start(60000); loop.exec()
        try:
            self.fm.jobFinished.disconnect(finished)
        except (TypeError, RuntimeError):
            pass
        self.assertTrue(result)
        # Si la copia fue tan rápida que terminó antes de cancelar, el
        # resultado válido es el movimiento completo; nunca un parcial.
        if result[-1][1] == "Cancelado":
            self.assertTrue(source.exists(), "el origen debe conservarse al cancelar")
            self.assertFalse((self.dst / "cancelable.bin").exists())
        else:
            self.assertEqual(result[-1][1], "")
            self.assertTrue((self.dst / "cancelable.bin").exists())
        leftovers = [p.name for p in self.dst.iterdir()
                     if p.name.startswith(".devcenterx-")]
        self.assertEqual(leftovers, [], f"temporales sin limpiar: {leftovers}")

    # ---------------------------------------------------------- entre discos
    def test_move_across_filesystems_and_undo(self):
        # self.root vive en /tmp (tmpfs); el destino en el home (otro FS).
        home_temp = Path(tempfile.mkdtemp(prefix="dcx-transfer-home-",
                                          dir=str(Path.home() / ".cache")))
        try:
            if os.stat(self.root).st_dev == os.stat(home_temp).st_dev:
                self.skipTest("tmp y home comparten sistema de archivos")
            source = self.src / "entre-discos.bin"
            _write_pattern(source, 32)
            title, error = self._wait_job(
                lambda: self.fm.transfer([str(source)], str(home_temp), True))
            self.assertEqual(error, "")
            self.assertFalse(source.exists())
            self.assertEqual((home_temp / "entre-discos.bin").stat().st_size,
                             32 * 1024 * 1024)
            # Deshacer entre discos también va en segundo plano.
            title, error = self._wait_job(lambda: self.fm.undoLast())
            self.assertEqual(error, "")
            self.assertTrue(source.exists())
            self.assertFalse((home_temp / "entre-discos.bin").exists())
        finally:
            shutil.rmtree(home_temp, ignore_errors=True)

    # ---------------------------------------------------------- errores
    def test_unreadable_file_does_not_abort_batch(self):
        tree = self.src / "mixto"; tree.mkdir()
        (tree / "bueno-1.txt").write_text("uno")
        bad = tree / "ilegible.txt"; bad.write_text("secreto")
        (tree / "bueno-2.txt").write_text("dos")
        os.chmod(bad, 0o000)
        if os.access(bad, os.R_OK):
            self.skipTest("el usuario puede leer pese a 000 (root)")
        loose = self.src / "suelto.txt"; loose.write_text("suelto")
        title, error = self._wait_job(
            lambda: self.fm.transfer([str(tree), str(loose)], str(self.dst), False))
        # El lote reporta el fallo, pero todo lo demás sí se copió.
        self.assertIn("No se pudieron transferir", error)
        self.assertTrue((self.dst / "mixto" / "bueno-1.txt").exists())
        self.assertTrue((self.dst / "mixto" / "bueno-2.txt").exists())
        self.assertTrue((self.dst / "suelto.txt").exists())
        self.assertGreaterEqual(self.fm.failedTransferCount, 1)

    def test_move_with_unreadable_file_keeps_source(self):
        tree = self.src / "mover-mixto"; tree.mkdir()
        (tree / "bueno.txt").write_text("bien")
        bad = tree / "ilegible.txt"; bad.write_text("secreto")
        os.chmod(bad, 0o000)
        if os.access(bad, os.R_OK):
            self.skipTest("el usuario puede leer pese a 000 (root)")
        # Destino en otro sistema de archivos: si no, mover es un rename
        # instantáneo y ni siquiera necesita leer el archivo ilegible.
        home_temp = Path(tempfile.mkdtemp(prefix="dcx-transfer-home-",
                                          dir=str(Path.home() / ".cache")))
        try:
            if os.stat(self.root).st_dev == os.stat(home_temp).st_dev:
                self.skipTest("tmp y home comparten sistema de archivos")
            title, error = self._wait_job(
                lambda: self.fm.transfer([str(tree)], str(home_temp), True))
            self.assertIn("No se pudieron transferir", error)
            # El origen NO se retira si la copia quedó incompleta.
            self.assertTrue((tree / "bueno.txt").exists())
            self.assertTrue(bad.exists())
            self.assertTrue((home_temp / "mover-mixto" / "bueno.txt").exists())
        finally:
            shutil.rmtree(home_temp, ignore_errors=True)

    def test_conflict_never_overwrites_and_symlink_preserved(self):
        (self.dst / "choque.txt").write_text("original destino")
        source = self.src / "choque.txt"; source.write_text("nuevo")
        target = self.src / "destino-real.txt"; target.write_text("real")
        link = self.src / "enlace.txt"; os.symlink(target, link)
        title, error = self._wait_job(
            lambda: self.fm.transfer([str(source), str(link)], str(self.dst), False))
        self.assertEqual(error, "")
        self.assertEqual((self.dst / "choque.txt").read_text(), "original destino")
        self.assertEqual((self.dst / "choque (2).txt").read_text(), "nuevo")
        self.assertTrue((self.dst / "enlace.txt").is_symlink())

    def test_progress_totals_reported(self):
        tree = self.src / "progreso"; tree.mkdir()
        for index in range(3000):
            (tree / f"f-{index}.bin").write_bytes(b"x" * 2048)
        snapshots = []
        ticker = QTimer(); ticker.setInterval(10)
        ticker.timeout.connect(lambda: snapshots.extend(self.fm.jobs))
        ticker.start()
        try:
            title, error = self._wait_job(
                lambda: self.fm.transfer([str(tree)], str(self.dst), False))
        finally:
            ticker.stop()
        self.assertEqual(error, "")
        self.assertTrue(snapshots, "sin instantáneas de progreso")
        self.assertTrue(any("archivos" in snap["detail"] for snap in snapshots),
                        snapshots[-1]["detail"] if snapshots else "")


    def test_copystat_unsupported_does_not_fail_copy(self):
        # FAT/exFAT vía FUSE rechaza chmod/utime con ENOSYS: el contenido
        # ya copiado no debe perderse por los metadatos.
        source = self.src / "metadatos.bin"
        source.write_bytes(b"contenido completo")
        original = shutil.copystat
        def unsupported(*args, **kwargs):
            raise OSError(errno.ENOSYS, "Function not implemented")
        shutil.copystat = unsupported
        try:
            (title, error), _gap, _ticks = self._wait_job_measuring_ui(
                lambda: self.fm.transfer([str(source)], str(self.dst), False))
        finally:
            shutil.copystat = original
        self.assertEqual(error, "")
        self.assertEqual((self.dst / "metadatos.bin").read_bytes(),
                         b"contenido completo")


class RenameNoReplaceFallbackTests(unittest.TestCase):
    """USB NTFS/FAT (ntfs-3g/FUSE) rechaza RENAME_NOREPLACE con EINVAL."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="dcx-rename-fallback-")
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_file_published_and_source_removed(self):
        src = self.root / "tmp.bin"; src.write_bytes(b"datos")
        _rename_no_replace_fallback(str(src), str(self.root / "final.bin"))
        self.assertFalse(src.exists())
        self.assertEqual((self.root / "final.bin").read_bytes(), b"datos")

    def test_existing_destination_never_overwritten(self):
        src = self.root / "tmp.bin"; src.write_bytes(b"nuevo")
        dst = self.root / "final.bin"; dst.write_bytes(b"original")
        with self.assertRaises(FileExistsError):
            _rename_no_replace_fallback(str(src), str(dst))
        self.assertEqual(dst.read_bytes(), b"original")
        self.assertTrue(src.exists())

    def test_directory_and_symlink(self):
        tree = self.root / "arbol"; tree.mkdir(); (tree / "a.txt").write_text("a")
        _rename_no_replace_fallback(str(tree), str(self.root / "arbol-final"))
        self.assertTrue((self.root / "arbol-final" / "a.txt").exists())
        link = self.root / "enlace"; os.symlink("/tmp", link)
        _rename_no_replace_fallback(str(link), str(self.root / "enlace-final"))
        self.assertTrue((self.root / "enlace-final").is_symlink())
        self.assertFalse(os.path.lexists(link))


if __name__ == "__main__":
    unittest.main()
