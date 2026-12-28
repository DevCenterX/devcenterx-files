"""Cofres cifrados por gocryptfs. Las contraseñas solo pasan por descriptores anónimos."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
import time
import uuid
from pathlib import Path


class VaultError(RuntimeError):
    pass


class VaultManager:
    def __init__(self, registry_file: Path, data_root: Path, home: Path, state_root: Path):
        self.registry_file = Path(registry_file)
        self.data_root = Path(data_root)
        self.home = Path(home)
        self.state_root = Path(state_root)
        self.pending_file = self.registry_file.with_name("vault-pending.json")
        self.recovery_message = ""
        self._records = self._load()
        # Cada instancia solo debe desmontar cofres que ella misma abrió.
        # Otra instancia de Files puede estar usando el mismo montaje FUSE.
        self._owned_vault_ids = set()
        self._mount_processes = {}
        self._recover_pending()
        # Una carpeta desmontada nunca debe aceptar escrituras en claro por accidente.
        for record in self._records:
            mount = Path(record["mount"])
            try:
                if not self._mounted(str(mount)) and mount.is_dir() and not mount.is_symlink():
                    os.chmod(mount, 0)
            except OSError:
                pass

    @staticmethod
    def available() -> bool:
        return shutil.which("gocryptfs") is not None and Path("/dev/fuse").exists() and shutil.which("fusermount3") is not None

    def _load(self):
        try:
            with open(self.registry_file, "rb") as stream:
                data = stream.read(1024 * 1024 + 1)
            if len(data) > 1024 * 1024:
                raise ValueError("registro demasiado grande")
            raw = json.loads(data.decode("utf-8"))
            if not isinstance(raw, dict) or raw.get("version") != 1 or not isinstance(raw.get("vaults"), list):
                raise ValueError("registro no válido")
            records = []
            for item in raw["vaults"]:
                if not isinstance(item, dict):
                    continue
                if not all(isinstance(item.get(k), str) and item.get(k) for k in ("id", "name", "cipher", "mount")):
                    continue
                if not (os.path.isabs(item["cipher"]) and os.path.isabs(item["mount"])):
                    continue
                records.append({k: item[k] for k in ("id", "name", "cipher", "mount")} |
                               {"kind": str(item.get("kind", "vault")), "created": str(item.get("created", ""))})
            return records
        except FileNotFoundError:
            return []
        except (OSError, ValueError, TypeError, AttributeError):
            # Nunca perder el registro en silencio: copia .bak y aviso.
            try:
                if self.registry_file.is_file() and not self.registry_file.is_symlink():
                    backup = self.registry_file.with_name(self.registry_file.name + ".bak")
                    fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
                    try:
                        os.write(fd, self.registry_file.read_bytes()[:1024 * 1024])
                    finally:
                        os.close(fd)
                    self.recovery_message = ("El registro de cofres estaba dañado y se guardó una copia en "
                                             + str(backup) + ". No se borró ningún cofre.")
            except OSError:
                pass
            return []

    def _save(self):
        # Otra ventana pudo registrar un cofre: fusiona por id para no pisarlo.
        try:
            disk = VaultManager.__new__(VaultManager)
            disk.registry_file = self.registry_file
            disk.recovery_message = ""
            merged = {r["id"]: r for r in disk._load()}
            merged.update({r["id"]: r for r in self._records})
            self._records = list(merged.values())
        except Exception:
            pass
        self.registry_file.parent.mkdir(parents=True, exist_ok=True)
        try: os.chmod(self.registry_file.parent, 0o700)
        except OSError: pass
        fd, temporary = tempfile.mkstemp(prefix=".vaults-", suffix=".tmp", dir=str(self.registry_file.parent))
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump({"version": 1, "vaults": self._records}, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.registry_file)
            os.chmod(self.registry_file, 0o600)
            try:
                dir_fd = os.open(self.registry_file.parent, os.O_RDONLY)
                try: os.fsync(dir_fd)
                finally: os.close(dir_fd)
            except OSError:
                pass
        finally:
            try:
                os.unlink(temporary)
            except OSError:
                pass

    def _save_pending(self, data):
        self.pending_file.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".vault-pending-", suffix=".tmp",
                                         dir=str(self.pending_file.parent))
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.pending_file)
            os.chmod(self.pending_file, 0o600)
        finally:
            try:
                os.unlink(temporary)
            except OSError:
                pass

    def _clear_pending(self):
        try:
            self.pending_file.unlink(missing_ok=True)
        except OSError:
            pass

    def _recover_pending(self):
        try:
            pending = json.loads(self.pending_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError, TypeError):
            self.recovery_message = "Hay un registro de recuperación del cofre que no se pudo leer. No modifiques las carpetas auxiliares ocultas."
            return
        required = ("id", "path", "backup", "cipher", "pid")
        if not isinstance(pending, dict) or not all(k in pending for k in required):
            self.recovery_message = "El registro de recuperación del cofre está incompleto. No se modificaron archivos."
            return
        try:
            path, backup, cipher = (Path(pending[k]) for k in ("path", "backup", "cipher"))
            if not all(p.is_absolute() for p in (path, backup, cipher)):
                raise ValueError("rutas no absolutas")
            if path.parent != backup.parent or path.parent != cipher.parent or path in (Path("/"), self.home):
                raise ValueError("rutas fuera de una misma carpeta")
        except (TypeError, ValueError):
            self.recovery_message = "El registro de recuperación contiene rutas no válidas. No se modificaron archivos."
            return

        existing = next((r for r in self._records if r["id"] == str(pending["id"])), None)
        if existing or pending.get("phase") == "committed":
            if backup.exists():
                self.recovery_message = (
                    "El cofre ya está protegido, pero queda una copia temporal sin cifrar en: "
                    + str(backup) + ". Revísala y elimínala cuando confirmes que todo está en el cofre."
                )
            else:
                self._clear_pending()
            return

        # Si la instancia que inició el trabajo aún existe, no intervenir en su montaje.
        try:
            owner_pid = int(pending["pid"])
        except (TypeError, ValueError):
            owner_pid = -1
        if owner_pid > 0 and owner_pid != os.getpid() and Path(f"/proc/{owner_pid}").exists():
            self.recovery_message = "Hay una conversión cifrada en curso en otra instancia de DevCenterX Files."
            return

        if not path.parent.is_dir() or path.parent.stat().st_uid != os.getuid():
            self.recovery_message = "La unidad que contiene una conversión interrumpida no está disponible. Conéctala antes de recuperar la ruta."
            return

        if self._mounted(str(path)):
            try:
                unmount = subprocess.run(["fusermount3", "-u", str(path)],
                                         capture_output=True, text=True, timeout=25)
            except (OSError, subprocess.SubprocessError) as exc:
                self.recovery_message = "No se pudo desmontar la ruta en recuperación: " + str(exc)
                return
            if unmount.returncode != 0 or self._mounted(str(path)):
                detail = (unmount.stderr or unmount.stdout or "").strip()
                self.recovery_message = (
                    "La ruta cifrada sigue en uso; cierra los archivos abiertos y vuelve a abrir DevCenterX Files. "
                    + detail[-250:]
                )
                return

        if backup.exists():
            try:
                if path.exists():
                    if path.is_symlink() or not path.is_dir():
                        self.recovery_message = "La ruta de recuperación cambió de tipo. Se conservó la copia original en: " + str(backup)
                        return
                    os.chmod(path, 0o700)
                    if any(path.iterdir()):
                        partial = path.parent / f".{path.name}.dcx-partial-recovery-{str(pending['id'])[:8]}"
                        if partial.exists():
                            self.recovery_message = "Hay archivos parciales y una ruta de recuperación existente. Se conservó la copia original en: " + str(backup)
                            return
                        os.replace(path, partial)
                        self.recovery_message = "Se conservaron archivos parciales en " + str(partial) + ". "
                    else:
                        path.rmdir()
                os.replace(backup, path)
                shutil.rmtree(cipher, ignore_errors=True)
                self._clear_pending()
                self.recovery_message += "La conversión interrumpida se revirtió y la carpeta original se restauró."
            except OSError as exc:
                self.recovery_message += "No se pudo completar la recuperación automática: " + str(exc)
            return

        # Si todavía no se había movido el original, la carpeta está intacta.
        if pending.get("phase") in ("starting", "prepared") and path.exists() and not self._mounted(str(path)):
            shutil.rmtree(cipher, ignore_errors=True)
            self._clear_pending()
            return
        self.recovery_message = "Hay una conversión interrumpida y no se encontró la copia original esperada. Se conservaron los datos auxiliares; no los elimines manualmente."

    @staticmethod
    def _mounted(path: str) -> bool:
        return os.path.ismount(path)

    def list(self):
        available = self.available()
        result = []
        for record in self._records:
            mounted = self._mounted(record["mount"])
            result.append({
                "id": record["id"], "name": record["name"], "mount": record["mount"],
                "cipher": record["cipher"], "kind": record["kind"],
                "mounted": mounted, "locked": not mounted, "available": available,
            })
        return result

    def default_mount(self) -> str:
        return str(self.home / "Cofre DevCenterX")

    def _find(self, vault_id):
        for record in self._records:
            if record["id"] == str(vault_id):
                return record
        raise VaultError("No se encontró ese cofre.")

    def _check_backend(self):
        missing = [name for name in ("gocryptfs", "fusermount3") if shutil.which(name) is None]
        if not Path("/dev/fuse").exists():
            missing.append("/dev/fuse")
        if missing:
            raise VaultError("Falta el soporte de cifrado: " + ", ".join(missing))

    @staticmethod
    def _secret_fd(password: str) -> int:
        if not hasattr(os, "memfd_create"):
            raise VaultError("Este kernel no admite descriptores de contraseña protegidos en memoria.")
        value = bytearray(password if isinstance(password, (bytes, bytearray)) else str(password).encode("utf-8"))
        if not value:
            raise VaultError("Escribe la contraseña del cofre.")
        try:
            fd = os.memfd_create("devcenterx-vault-pass", flags=0)
            os.write(fd, value + b"\n")
            os.lseek(fd, 0, os.SEEK_SET)
            return fd
        finally:
            for index in range(len(value)):
                value[index] = 0

    def _init_cipher(self, cipher: Path, password: str):
        fd = self._secret_fd(password)
        try:
            result = subprocess.run(
                ["gocryptfs", "-init", "-xchacha", "-passfile", f"/proc/self/fd/{fd}", str(cipher)],
                pass_fds=(fd,), capture_output=True, text=True, timeout=90,
                env=self._environment(),
            )
        finally:
            os.close(fd)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "No se pudo inicializar el cofre.").strip()
            raise VaultError(detail[-900:])
        config = cipher / "gocryptfs.conf"
        try:
            flags = json.loads(config.read_text(encoding="utf-8")).get("FeatureFlags", [])
        except (OSError, ValueError, TypeError):
            flags = []
        if "XChaCha20Poly1305" not in flags:
            raise VaultError("El cofre no confirmó XChaCha20-Poly1305; no se continuará.")
        try: os.chmod(config, 0o600)
        except OSError: pass

    @staticmethod
    def _environment():
        env = os.environ.copy()
        env["PATH"] = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
        return env

    def _mount(self, cipher: Path, mountpoint: Path, password: str):
        self._check_backend()
        if self._mounted(str(mountpoint)):
            return False
        if not (cipher / "gocryptfs.conf").is_file():
            raise VaultError("No se encontró la configuración cifrada del cofre.")
        if mountpoint.is_symlink():
            raise VaultError("La carpeta de montaje es un enlace simbólico; no se usará.")
        mountpoint.mkdir(parents=True, exist_ok=True)
        if mountpoint.is_symlink() or not mountpoint.is_dir():
            raise VaultError("La carpeta de montaje no es segura.")
        if mountpoint.stat().st_uid != os.getuid():
            raise VaultError("La carpeta de montaje no pertenece a tu usuario.")
        # Tras bloquear queda en 000; ya validado dueño/enlace, se reabre a 0700
        # solo para comprobar que sigue vacía antes de montar.
        os.chmod(mountpoint, 0o700)
        if any(mountpoint.iterdir()):
            os.chmod(mountpoint, 0)
            raise VaultError("La carpeta de montaje no está vacía. No se sobrescribirá su contenido.")
        fd = self._secret_fd(password)
        self.state_root.mkdir(parents=True, exist_ok=True)
        log_path = self.state_root / "vault-mount.log"
        os.chmod(self.state_root, 0o700)
        try:
            if log_path.is_file() and not log_path.is_symlink() and log_path.stat().st_size > 1024 * 1024:
                os.replace(log_path, self.state_root / "vault-mount.log.1")
        except OSError:
            pass
        log_fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
        log = os.fdopen(log_fd, "a", encoding="utf-8")
        try:
            process = subprocess.Popen(
                ["gocryptfs", "-fg", "-passfile", f"/proc/self/fd/{fd}", str(cipher), str(mountpoint)],
                pass_fds=(fd,), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=log, env=self._environment(), start_new_session=True,
            )
        finally:
            os.close(fd)
            log.close()
        self._mount_processes[str(mountpoint)] = process
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            if self._mounted(str(mountpoint)):
                return True
            code = process.poll()
            if code is not None:
                detail = self._read_log()
                raise VaultError("No se pudo desbloquear el cofre. " + detail)
            time.sleep(0.12)
        try:
            subprocess.run(["fusermount3", "-u", str(mountpoint)], capture_output=True, timeout=8)
        except (OSError, subprocess.SubprocessError):
            pass
        raise VaultError("gocryptfs no confirmó el montaje a tiempo. " + self._read_log())

    def _read_log(self):
        try:
            return (self.state_root / "vault-mount.log").read_text(encoding="utf-8", errors="replace")[-900:]
        except OSError:
            return ""

    def create(self, name: str, password: str):
        self._check_backend()
        name = str(name or "Cofre principal").strip()[:64] or "Cofre principal"
        if len(password) < 12:
            raise VaultError("Usa una contraseña de al menos 12 caracteres; recomendamos 16 o más.")
        if any(r["kind"] == "main" for r in self._records):
            raise VaultError("Ya existe un cofre principal.")
        vault_id = uuid.uuid4().hex
        root = self.data_root / "vaults" / vault_id
        cipher = root / "cipher"
        mountpoint = Path(self.default_mount())
        if mountpoint.exists():
            if mountpoint.is_symlink() or not mountpoint.is_dir() or mountpoint.stat().st_uid != os.getuid():
                raise VaultError("La ruta reservada al cofre no es una carpeta segura de tu usuario.")
            os.chmod(mountpoint, 0o700)
            if any(mountpoint.iterdir()):
                raise VaultError("La ruta «Cofre DevCenterX» ya contiene archivos. No se sobrescribirán.")
        if self._mounted(str(mountpoint)):
            raise VaultError("La ruta del cofre ya está montada.")
        root.mkdir(parents=True, mode=0o700)
        cipher.mkdir(mode=0o700)
        mountpoint.mkdir(parents=True, exist_ok=True)
        os.chmod(root, 0o700)
        os.chmod(cipher, 0o700)
        try:
            self._init_cipher(cipher, password)
            record = {"id": vault_id, "name": name, "cipher": str(cipher),
                      "mount": str(mountpoint), "kind": "main", "created": time.strftime("%Y-%m-%d")}
            self._records.append(record)
            self._save()
            mounted_here = self._mount(cipher, mountpoint, password)
            if mounted_here:
                self._owned_vault_ids.add(vault_id)
            return record
        except Exception:
            if self._records and self._records[-1]["id"] == vault_id:
                self._records.pop()
                self._save()
            if mountpoint.exists() and not self._mounted(str(mountpoint)):
                try:
                    os.chmod(mountpoint, 0)
                except OSError:
                    pass
            raise

    def unlock(self, vault_id: str, password: str):
        self._check_backend()
        record = self._find(vault_id)
        if self._mounted(record["mount"]):
            # Ya estaba abierto por otra instancia/sesión. No reclamar su propiedad.
            return record
        try:
            mounted_here = self._mount(Path(record["cipher"]), Path(record["mount"]), password)
            if mounted_here:
                self._owned_vault_ids.add(record["id"])
        except Exception:
            try:
                if not self._mounted(record["mount"]):
                    os.chmod(record["mount"], 0)
            except OSError:
                pass
            raise
        return record

    def lock(self, vault_id: str):
        record = self._find(vault_id)
        mount = record["mount"]
        if self._mounted(mount):
            # No desmontar algo que no sea el FUSE del cofre (registro alterado).
            try:
                target = os.path.abspath(mount)
                for line in Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="replace").splitlines():
                    parts = line.split(" - ")
                    if len(parts) != 2:
                        continue
                    fields = parts[0].split()
                    if len(fields) >= 5 and fields[4].replace("\\040", " ") == target:
                        fstype = parts[1].split()[0] if parts[1].split() else ""
                        if "fuse" not in fstype:
                            raise VaultError("Esa ruta está montada por otro sistema; no se desmontará.")
                        break
            except VaultError:
                raise
            except OSError:
                pass
        if not self._mounted(mount):
            self._owned_vault_ids.discard(record["id"])
            return record
        result = subprocess.run(
            ["fusermount3", "-u", mount], capture_output=True, text=True, timeout=30,
            env=self._environment(),
        )
        if result.returncode != 0 or self._mounted(mount):
            detail = (result.stderr or result.stdout or "").strip()
            if "busy" in detail.lower() or "device or resource busy" in detail.lower():
                raise VaultError("No se puede bloquear: hay archivos o aplicaciones usando el cofre. Cierra esas ventanas y vuelve a intentarlo.")
            raise VaultError("No se pudo bloquear el cofre: " + (detail[-600:] or "el montaje sigue activo."))
        process = self._mount_processes.pop(mount, None)
        if process is not None:
            try:
                process.wait(timeout=5)
            except Exception:
                pass
        try:
            os.chmod(mount, 0)
        except OSError as exc:
            raise VaultError("El cofre se desmontó, pero no se pudo bloquear el acceso a la carpeta vacía: " + str(exc)) from exc
        self._owned_vault_ids.discard(record["id"])
        return record

    def protect_folder(self, folder: str, password, progress=None):
        self._check_backend()
        if len(password) < 12:
            raise VaultError("Usa una contraseña de al menos 12 caracteres; recomendamos 16 o más.")
        path = Path(os.path.abspath(os.path.expanduser(str(folder or ""))))
        if not path.is_dir() or path.is_symlink():
            raise VaultError("Selecciona una carpeta existente, no un archivo ni un enlace.")
        if path == Path("/") or path == self.home or self._mounted(str(path)):
            raise VaultError("No se puede convertir una raíz o un punto de montaje en un cofre.")
        info = path.lstat()
        parent_info = path.parent.stat()
        if info.st_uid != os.getuid() or parent_info.st_uid != os.getuid():
            raise VaultError("La carpeta y su ubicación deben pertenecer a tu usuario.")
        for record in self._records:
            for protected in (record["mount"], record["cipher"]):
                if not os.path.isabs(protected):
                    continue
                common = os.path.commonpath([protected, str(path)])
                if common == protected or common == str(path):
                    raise VaultError("Esta ruta se solapa con otro cofre; no se permiten cofres anidados.")
        vault_id = uuid.uuid4().hex
        parent = path.parent
        cipher = parent / f".{path.name}.dcx-cipher-{vault_id[:8]}"
        backup = parent / f".{path.name}.dcx-plaintext-recovery-{vault_id[:8]}"
        if cipher.exists() or backup.exists():
            raise VaultError("Ya existe una carpeta auxiliar con ese nombre; no se modificó nada.")
        original_mode = stat.S_IMODE(info.st_mode)
        cipher.mkdir(mode=0o700)
        moved_original = False
        mounted = False
        committed = False
        pending = {"id": vault_id, "pid": os.getpid(), "phase": "starting",
                   "path": str(path), "backup": str(backup), "cipher": str(cipher)}
        self._save_pending(pending)
        try:
            self._init_cipher(cipher, password)
            pending["phase"] = "prepared"
            self._save_pending(pending)
            os.replace(path, backup)
            moved_original = True
            pending["phase"] = "moved"
            self._save_pending(pending)
            path.mkdir(mode=original_mode or 0o700)
            self._mount(cipher, path, password)
            mounted = True

            # Copia por árbol conservando nombres, permisos, fechas y enlaces.
            # La carpeta de destino está montada: cada escritura se cifra al vuelo.
            copied = 0
            for root, dirs, files in os.walk(backup, topdown=True, followlinks=False):
                relative = Path(root).relative_to(backup)
                current = path / relative
                real_dirs = []
                for dirname in dirs:
                    source_dir = Path(root) / dirname
                    destination_dir = current / dirname
                    if source_dir.is_symlink():
                        os.symlink(os.readlink(source_dir), destination_dir)
                        copied += 1
                        if progress:
                            progress(f"Cifrando y verificando… {copied:,} archivos")
                    else:
                        destination_dir.mkdir(exist_ok=True)
                        real_dirs.append(dirname)
                dirs[:] = real_dirs
                for name in files:
                    source = Path(root) / name
                    destination = current / name
                    if source.is_symlink():
                        os.symlink(os.readlink(source), destination)
                    elif source.is_file():
                        shutil.copy2(source, destination, follow_symlinks=False)
                    else:
                        raise VaultError(f"No se puede convertir el elemento especial «{name}».")
                    copied += 1
                    if progress:
                        progress(f"Cifrando y verificando… {copied:,} archivos")

            self._verify_tree(backup, path)
            os.sync()
            record = {"id": vault_id, "name": path.name, "cipher": str(cipher),
                      "mount": str(path), "kind": "protected-path", "created": time.strftime("%Y-%m-%d")}
            self._records.append(record)
            self._save()
            committed = True
            self._owned_vault_ids.add(vault_id)
            pending["phase"] = "committed"
            self._save_pending(pending)
            try:
                shutil.rmtree(backup)
            except OSError as exc:
                raise VaultError(
                    "La carpeta ya está cifrada y montada, pero no se pudo retirar la copia temporal sin cifrar: "
                    + str(backup) + ". Revisa y elimínala manualmente cuando confirmes el contenido."
                ) from exc
            self._clear_pending()
            return record
        except Exception:
            if not committed:
                if mounted or self._mounted(str(path)):
                    try:
                        subprocess.run(["fusermount3", "-u", str(path)], capture_output=True, timeout=20)
                    except (OSError, subprocess.SubprocessError):
                        pass
                restored = False
                if moved_original and backup.exists():
                    try:
                        if path.exists() and not self._mounted(str(path)):
                            os.chmod(path, 0o700)
                            if any(path.iterdir()):
                                partial = parent / f".{path.name}.dcx-partial-recovery-{vault_id[:8]}"
                                if not partial.exists():
                                    os.replace(path, partial)
                            else:
                                path.rmdir()
                        if not path.exists():
                            os.replace(backup, path)
                            restored = True
                    except OSError:
                        pass
                elif path.exists() and not self._mounted(str(path)):
                    restored = True
                if restored:
                    shutil.rmtree(cipher, ignore_errors=True)
                    self._clear_pending()
                else:
                    self.recovery_message = (
                        "La conversión se interrumpió y requiere recuperación. "
                        "La copia original se conserva en: " + str(backup)
                        + ". Cierra los archivos que estén usando esa ruta y vuelve a abrir DevCenterX Files."
                    )
                raise

    def lock_owned_vaults(self):
        """Bloquea solo los cofres abiertos por esta instancia, nunca los ajenos."""
        failures = []
        for vault_id in list(self._owned_vault_ids):
            try:
                self.lock(vault_id)
            except Exception as exc:
                failures.append(str(exc))
        return failures

    @staticmethod
    def _verify_tree(source: Path, destination: Path):
        def digest(path):
            h = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    h.update(block)
            return h.digest()

        for root, dirs, files in os.walk(source, topdown=True, followlinks=False):
            relative = Path(root).relative_to(source)
            target_root = destination / relative
            if not target_root.is_dir():
                raise VaultError("La verificación no encontró una carpeta copiada: " + str(relative))
            real_dirs = []
            for dirname in dirs:
                src_dir = Path(root) / dirname
                dst_dir = target_root / dirname
                if src_dir.is_symlink():
                    if not dst_dir.is_symlink() or os.readlink(src_dir) != os.readlink(dst_dir):
                        raise VaultError("La verificación de enlaces no coincide: " + str(relative / dirname))
                else:
                    if not dst_dir.is_dir() or dst_dir.is_symlink():
                        raise VaultError("La verificación de carpetas no coincide: " + str(relative / dirname))
                    real_dirs.append(dirname)
            dirs[:] = real_dirs
            for filename in files:
                src = Path(root) / filename
                dst = target_root / filename
                if src.is_symlink():
                    if not dst.is_symlink() or os.readlink(src) != os.readlink(dst):
                        raise VaultError("La verificación de enlaces no coincide: " + str(relative / filename))
                elif src.is_file():
                    if not dst.is_file() or dst.stat().st_size != src.stat().st_size or digest(src) != digest(dst):
                        raise VaultError("La verificación de datos no coincide: " + str(relative / filename))
                else:
                    raise VaultError("No se admite un archivo especial: " + str(relative / filename))
