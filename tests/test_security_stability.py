"""Regresiones de seguridad/estabilidad 1.2.0 (todo en directorios temporales)."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from PyQt6.QtCore import QCoreApplication, QEventLoop, QTimer
from PyQt6.QtGui import QGuiApplication

PACKAGE_ROOT = os.environ.get("DCX_FILES_PACKAGE_ROOT")
if PACKAGE_ROOT:
    sys.path.insert(0, PACKAGE_ROOT)

from devcenterx_files import app as app_module
from devcenterx_files.app import Files, _is_protected_path, _load_prefs_file, _sanitize_prefs
from devcenterx_files import privileged_helper
from devcenterx_files.vault import VaultManager, VaultError


class SecurityStabilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])
        cls.fm = Files()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="dcx-sec-tests-")
        self.root = Path(self.temp.name)
        self.src = self.root / "origen"; self.src.mkdir()
        self.dst = self.root / "destino"; self.dst.mkdir()
        self.fm = type(self).fm
        with self.fm._undo_lock:
            self.fm._undo_stack.clear()

    def tearDown(self):
        QGuiApplication.clipboard().clear()
        QCoreApplication.processEvents()
        self.temp.cleanup()

    def _wait_job(self, starter, timeout_ms=20000):
        loop = QEventLoop(); result = []
        timer = QTimer(); timer.setSingleShot(True); timer.timeout.connect(loop.quit)
        def finished(title, error):
            result.append((title, error)); loop.quit()
        self.fm.jobFinished.connect(finished)
        starter(); timer.start(timeout_ms); loop.exec()
        try: self.fm.jobFinished.disconnect(finished)
        except (TypeError, RuntimeError): pass
        self.assertTrue(result, "sin jobFinished")
        return result[-1]

    # ------------------------------------------------------------- protegidos
    def test_protected_paths(self):
        for path in ("/", "/etc", "/usr", "/home", "/home/otro-usuario", str(Path.home())):
            self.assertTrue(_is_protected_path(path), path)
        self.assertFalse(_is_protected_path(str(self.src / "archivo.txt")))
        self.assertTrue(self.fm.rename("/etc", "etc2"))
        self.assertTrue(os.path.isdir("/etc"))

    def test_privileged_helper_refuses_protected(self):
        with self.assertRaises(PermissionError):
            privileged_helper.handle({"op": "delete", "path": "/etc"})
        with self.assertRaises(PermissionError):
            privileged_helper.handle({"op": "rename", "path": "/usr", "name": "usr2"})
        with self.assertRaises(ValueError):
            privileged_helper._free_name(str(self.dst), "a/b")

    def test_rename_shell_metachars_are_literal(self):
        source = self.src / "normal.txt"; source.write_text("x")
        marker = self.root / "pwned"
        evil = "a';$(touch pwned);'.txt"
        self.assertEqual(self.fm.rename(str(source), evil), "")
        self.assertTrue((self.src / evil).exists())
        self.assertFalse(marker.exists())

    def test_rename_unicode_emoji_newline(self):
        source = self.src / "línea\ncon salto.txt"; source.write_text("x")
        self.assertEqual(self.fm.rename(str(source), "emoji 😀 ñ.txt"), "")
        self.assertTrue((self.src / "emoji 😀 ñ.txt").exists())

    # ------------------------------------------------------------- deshacer
    def test_undo_rename(self):
        source = self.src / "antes.txt"; source.write_text("x")
        self.assertEqual(self.fm.rename(str(source), "despues.txt"), "")
        self.assertTrue(self.fm.canUndo())
        self.fm.undoLast()
        self.assertTrue(source.exists())
        self.assertFalse((self.src / "despues.txt").exists())

    def test_undo_move_and_copy_recorded(self):
        source = self.src / "mover.txt"; source.write_text("datos")
        self.fm.setClipboard([str(source)], True)
        title, error = self._wait_job(lambda: self.fm.paste(str(self.dst)))
        self.assertEqual(error, "")
        self.assertTrue((self.dst / "mover.txt").exists())
        self.fm.undoLast()
        self.assertTrue(source.exists())
        self.assertFalse((self.dst / "mover.txt").exists())

    # ------------------------------------------------------------- checksum/info
    def test_checksum_and_symlink_rejected(self):
        target = self.src / "datos.bin"; target.write_bytes(b"hola mundo" * 100)
        expected = hashlib.sha256(target.read_bytes()).hexdigest()
        results = []
        loop = QEventLoop(); timer = QTimer(); timer.setSingleShot(True); timer.timeout.connect(loop.quit)
        def ready(path, digest, error):
            results.append((path, digest, error)); loop.quit()
        self.fm.checksumReady.connect(ready)
        try:
            self.fm.requestChecksum(str(target)); timer.start(10000); loop.exec()
            self.assertEqual(results[-1], (str(target), expected, ""))
            link = self.src / "enlace"; os.symlink(target, link)
            results.clear()
            self.fm.requestChecksum(str(link)); timer.start(10000); loop.exec()
            self.assertTrue(results[-1][2])
        finally:
            self.fm.checksumReady.disconnect(ready)
        info = self.fm.info(str(self.src))
        self.assertIn("libres de", info["freeText"])
        self.assertTrue(info["permissions"])
        self.assertTrue(info["owner"])

    def test_copy_large_verification_path(self):
        source = self.src / "grande.bin"; source.write_bytes(os.urandom(300000))
        old = Files._VERIFY_COPY_BYTES
        Files._VERIFY_COPY_BYTES = 1
        try:
            self.fm.setClipboard([str(source)], False)
            title, error = self._wait_job(lambda: self.fm.paste(str(self.dst)))
        finally:
            Files._VERIFY_COPY_BYTES = old
        self.assertEqual(error, "")
        self.assertEqual((self.dst / "grande.bin").read_bytes(), source.read_bytes())

    def test_copy_fifo_does_not_hang(self):
        fifo = self.src / "tubo"; os.mkfifo(fifo)
        with self.assertRaises(OSError):
            self.fm._copy_file_stream(str(fifo), str(self.dst / "tubo"))

    # ------------------------------------------------------------- comprimir/extraer
    def test_compress_dash_names_and_extract_good(self):
        (self.src / "-h").write_text("guion")
        (self.src / "--checkpoint=1").write_text("opcion")
        title, error = self._wait_job(lambda: self.fm.compress(
            [str(self.src / "-h"), str(self.src / "--checkpoint=1")], str(self.src)))
        self.assertEqual(error, "")
        zips = list(self.src.glob("*.zip"))
        self.assertEqual(len(zips), 1)
        with zipfile.ZipFile(zips[0]) as archive:
            self.assertEqual(sorted(archive.namelist()), ["--checkpoint=1", "-h"])
        title, error = self._wait_job(lambda: self.fm.extract(str(zips[0])))
        self.assertEqual(error, "")
        extracted = [p for p in self.src.iterdir() if p.is_dir()]
        self.assertTrue(any((p / "-h").exists() for p in extracted))

    def test_extract_malicious_archive_blocked(self):
        evil = self.src / "malo.zip"
        with zipfile.ZipFile(evil, "w") as archive:
            archive.writestr("../fuera.txt", "evil")
            archive.writestr("bueno.txt", "ok")
            info = zipfile.ZipInfo("enlace"); info.create_system = 3
            info.external_attr = (0o120777 << 16)
            archive.writestr(info, str(self.root))
            archive.writestr("enlace/atraves.txt", "evil")
        title, error = self._wait_job(lambda: self.fm.extract(str(evil)))
        self.assertFalse((self.root / "fuera.txt").exists())
        self.assertFalse((self.root / "atraves.txt").exists())
        self.assertFalse((self.src / "malo").exists() and (self.src / "malo" / "fuera.txt").exists())

    # ------------------------------------------------------------- config
    def test_prefs_sanitize_and_corrupt_backup(self):
        clean = _sanitize_prefs({"view": "hack", "iconSize": 99, "favorites": ["/tmp", 3, "/tmp"],
                                 "quickMode": "sí", "folderUsage": {"/tmp": 5, "rel": 2}})
        self.assertEqual(clean["view"], "grid")
        self.assertEqual(clean["iconSize"], 1.6)
        self.assertEqual(clean["favorites"], ["/tmp"])
        self.assertFalse(clean["quickMode"])
        old_prefs = app_module.PREFS
        corrupt = self.root / "files.json"; corrupt.write_text("[1,2,3")
        app_module.PREFS = corrupt
        try:
            loaded = _load_prefs_file()
        finally:
            app_module.PREFS = old_prefs
        self.assertEqual(loaded["view"], "grid")
        self.assertTrue((self.root / "files.json.bak").exists())

    # ------------------------------------------------------------- validaciones UI
    def test_invalid_device_and_app_and_terminal(self):
        toasts = []
        slot = lambda msg: toasts.append(msg)
        self.fm.toast.connect(slot)
        try:
            self.fm.eject("--help")
            self.fm.mount("/etc/passwd")
            self.fm.openWith("../../etc/passwd", [str(self.src)], False)
            self.fm.terminal(str(self.root / "no-existe"))
            self.fm.setWallpaper(str(self.src / "foto,con-coma.jpg"))
            QCoreApplication.processEvents()
        finally:
            self.fm.toast.disconnect(slot)
        self.assertGreaterEqual(len(toasts), 4)

    def test_desktop_launcher_not_executable_not_run(self):
        launcher = self.src / "trampa.desktop"
        marker = self.root / "desktop-pwned"
        launcher.write_text(f"[Desktop Entry]\nType=Application\nExec=touch {marker}\n")
        os.chmod(launcher, 0o644)
        self.fm.open([str(launcher)])
        QCoreApplication.processEvents()
        self.assertFalse(marker.exists())

    def test_restore_rejects_outside_trash(self):
        victim = self.src / "victima.txt"; victim.write_text("x")
        title, error = self._wait_job(lambda: self.fm.restore([str(victim)]))
        self.assertTrue(victim.exists())

    # ------------------------------------------------------------- papelera e2e (HOME temporal)
    def test_trash_restore_empty_end_to_end_temp_home(self):
        home = self.root / "home"; home.mkdir()
        work = home / "trabajo"; work.mkdir()
        target = work / "borrame ñ.txt"; target.write_text("contenido")
        code = r'''
import os, sys
from pathlib import Path
from PyQt6.QtCore import QEventLoop, QTimer
from PyQt6.QtGui import QGuiApplication
app = QGuiApplication([])
from devcenterx_files.app import Files
fm = Files()
target = Path(sys.argv[1])
def wait(starter):
    loop = QEventLoop(); out = []
    timer = QTimer(); timer.setSingleShot(True); timer.timeout.connect(loop.quit)
    def fin(t, e): out.append(e); loop.quit()
    fm.jobFinished.connect(fin); starter(); timer.start(20000); loop.exec()
    fm.jobFinished.disconnect(fin)
    assert out and out[-1] == "", out
wait(lambda: fm.trash([str(target)]))
assert not target.exists()
items = fm.trashList(); assert len(items) == 1, items
assert items[0]["origin"] == str(target), items
wait(lambda: fm.restore([items[0]["path"]]))
assert target.read_text() == "contenido"
wait(lambda: fm.trash([str(target)]))
wait(lambda: fm.emptyTrash())
assert fm.trashList() == []
print("TRASH-E2E-OK")
'''
        env = dict(os.environ, HOME=str(home), XDG_DATA_HOME=str(home / ".local/share"),
                   XDG_CONFIG_HOME=str(home / ".config"), XDG_STATE_HOME=str(home / ".local/state"),
                   XDG_CACHE_HOME=str(home / ".cache"), QT_QPA_PLATFORM="offscreen")
        root = PACKAGE_ROOT or str(Path(__file__).resolve().parent.parent)
        env["PYTHONPATH"] = root + os.pathsep + env.get("PYTHONPATH", "")
        result = subprocess.run([sys.executable, "-c", code, str(target)],
                                capture_output=True, text=True, timeout=90, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("TRASH-E2E-OK", result.stdout)

    # ------------------------------------------------------------- cofre e2e temporal
    def test_vault_end_to_end_temp(self):
        if not VaultManager.available():
            self.skipTest("gocryptfs/FUSE no disponible")
        home = self.root / "home"; home.mkdir()
        manager = VaultManager(self.root / "state/vaults.json", self.root / "data",
                               home, self.root / "state")
        password = "contraseña-larga-de-prueba-123"
        record = manager.create("Prueba", password)
        mount = Path(record["mount"])
        secret = mount / "secreto.txt"; secret.write_text("solo dentro")
        manager.lock(record["id"])
        self.assertFalse(secret.exists())
        with self.assertRaises(VaultError):
            manager.unlock(record["id"], "contraseña-incorrecta-123")
        manager.unlock(record["id"], password)
        self.assertEqual(secret.read_text(), "solo dentro")
        failures = manager.lock_owned_vaults()
        self.assertEqual(failures, [])
        registry = self.root / "state/vaults.json"
        self.assertEqual(oct(registry.stat().st_mode & 0o777), "0o600")
        self.assertNotIn(password, registry.read_text())

    def test_vault_corrupt_registry_backup(self):
        state = self.root / "state"; state.mkdir()
        registry = state / "vaults.json"; registry.write_text("{roto")
        home = self.root / "home"; home.mkdir()
        manager = VaultManager(registry, self.root / "data", home, state)
        self.assertEqual(manager.list(), [])
        self.assertTrue((state / "vaults.json.bak").exists())
        self.assertIn("dañado", manager.recovery_message)


if __name__ == "__main__":
    unittest.main()
