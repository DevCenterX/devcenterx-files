"""Archivos: el explorador de archivos de DevCenterX (PyQt6 + QML).

Se ve como el escritorio que uses (Caelestial o Serpantium) y funciona como el
Explorador de Windows: pestañas, barra de ruta, accesos rápidos, discos y USB,
copiar/cortar/pegar con progreso, papelera, comprimir y descomprimir.

Uso: DevCenterX Files [CARPETA ...]
Para desarrollo: DEVCENTERX_FILES_SCREENSHOT=captura.png guarda una captura y sale.
"""
import errno
import ctypes
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from collections import OrderedDict
import hashlib
import json
import mimetypes
import pwd
import os
import queue
import re
import shutil
import stat
import signal
import subprocess
import sys
import threading
from types import SimpleNamespace
import time
import tempfile
import urllib.parse
from functools import lru_cache
import xml.etree.ElementTree as ET
from pathlib import Path

import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from PyQt6.QtCore import (Qt, QFileSystemWatcher, QMimeData, QObject, QPoint, QSize, QTimer, QUrl,
                          QAbstractListModel, QModelIndex,
                          QMimeDatabase, pyqtProperty, pyqtSignal, pyqtSlot)  # noqa: E402
from PyQt6.QtGui import QDrag, QGuiApplication, QColor, QFontDatabase, QIcon, QImage, QImageReader, QPainter  # noqa: E402
from PyQt6.QtQml import QQmlApplicationEngine  # noqa: E402
from PyQt6.QtQuick import QQuickImageProvider  # noqa: E402

from .vault import VaultManager, VaultError  # noqa: E402

__version__ = "1.3.4"


def _rename_no_replace_fallback(source, destination):
    """Publica sin sobrescribir en FS sin RENAME_NOREPLACE (ntfs-3g/FUSE,
    FAT/exFAT de USB devuelven EINVAL: copiar/mover/renombrar hacia la USB
    fallaba siempre). Archivos y enlaces: link() es atómico y falla con
    EEXIST si el destino ya existe; después se retira el origen. Carpetas:
    no hay link de directorios, así que se comprueba que el destino no
    exista y se renombra (la app ya reserva el nombre libre; la ventana de
    carrera externa es mínima frente a no poder usar la USB)."""
    if os.path.lexists(destination):
        raise FileExistsError(errno.EEXIST, "El destino ya existe", destination)
    if not os.path.isdir(source) or os.path.islink(source):
        try:
            os.link(source, destination, follow_symlinks=False)
        except FileExistsError:
            raise
        except OSError:
            pass  # sin hardlinks (FAT): cae al rename comprobado de abajo
        else:
            os.unlink(source)
            return
    if os.path.lexists(destination):
        raise FileExistsError(errno.EEXIST, "El destino ya existe", destination)
    os.rename(source, destination)


def _rename_no_replace(source, destination):
    """Renombra atómicamente sin reemplazar jamás un destino existente."""
    source = os.fspath(source)
    destination = os.fspath(destination)
    if os.path.abspath(source) == os.path.abspath(destination):
        return
    libc = ctypes.CDLL(None, use_errno=True)
    renameat2 = getattr(libc, "renameat2", None)
    if renameat2 is None:
        _rename_no_replace_fallback(source, destination)
        return
    renameat2.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    renameat2.restype = ctypes.c_int
    ctypes.set_errno(0)
    result = renameat2(-100, os.fsencode(source), -100, os.fsencode(destination), 1)  # AT_FDCWD, RENAME_NOREPLACE
    if result != 0:
        code = ctypes.get_errno() or errno.EIO
        if code in (errno.EINVAL, errno.ENOSYS, errno.ENOTSUP,
                    getattr(errno, "EOPNOTSUPP", errno.ENOTSUP)):
            # El sistema de archivos no admite RENAME_NOREPLACE (USB
            # NTFS/FAT vía FUSE): publicar sin sobrescribir por la vía
            # compatible en vez de fallar toda la transferencia.
            _rename_no_replace_fallback(source, destination)
            return
        error_type = FileExistsError if code == errno.EEXIST else (FileNotFoundError if code == errno.ENOENT else OSError)
        raise error_type(code, os.strerror(code), destination)



def _error_es(exc):
    """Mensaje de error en español para los fallos más comunes."""
    code = getattr(exc, "errno", None)
    messages = {
        errno.ENOSPC: "No hay espacio suficiente en el destino",
        getattr(errno, "EDQUOT", -1): "Se alcanzó la cuota de espacio del destino",
        getattr(errno, "EFBIG", -2): "El archivo es demasiado grande para el destino",
        errno.EACCES: "Sin permiso para acceder",
        errno.EPERM: "Operación no permitida",
        errno.ENOENT: "El elemento ya no existe",
        errno.EEXIST: "El destino ya existe",
        errno.ENAMETOOLONG: "El nombre es demasiado largo",
        errno.EINVAL: "Operación no válida en este sistema de archivos",
        errno.ENOSYS: "Operación no admitida en este sistema de archivos",
        errno.ENOTSUP: "Operación no admitida en este sistema de archivos",
        getattr(errno, "EOPNOTSUPP", -3): "Operación no admitida en este sistema de archivos",
        errno.EROFS: "El destino es de solo lectura",
        errno.EIO: "Error de lectura/escritura en el dispositivo",
        errno.EXDEV: "No se puede mover directamente entre dispositivos",
        errno.EBUSY: "El elemento está en uso",
        errno.ENOTEMPTY: "La carpeta no está vacía",
        errno.EISDIR: "Es una carpeta",
        errno.ENOTDIR: "No es una carpeta",
    }
    if code in messages:
        return messages[code]
    return str(getattr(exc, "strerror", None) or exc)

def _fsync_directory(path):
    """Hace durable el cambio de nombres tras un commit atómico cuando el FS lo admite."""
    directory = os.fspath(path)
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(directory, flags)
    except OSError as exc:
        if exc.errno in (errno.EINVAL, errno.ENOSYS, errno.ENOTSUP, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP)):
            return
        raise
    try:
        try:
            os.fsync(fd)
        except OSError as exc:
            if exc.errno not in (errno.EINVAL, errno.ENOSYS, errno.EROFS, errno.ENOTSUP,
                                 getattr(errno, "EOPNOTSUPP", errno.ENOTSUP)):
                raise
    finally:
        os.close(fd)


def _syncfs_directory(path):
    """syncfs del sistema de archivos que contiene `path` (una sola vez).

    Se usa antes de retirar un origen ya copiado a otro disco: garantiza la
    copia completa sin pagar un fsync por cada archivo pequeño.
    """
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(os.fspath(path), flags)
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.syncfs(fd) != 0:
            code = ctypes.get_errno() or errno.EIO
            if code not in (errno.EINVAL, errno.ENOSYS, errno.EROFS):
                raise OSError(code, os.strerror(code), os.fspath(path))
    finally:
        os.close(fd)


def _valid_entry_name(name):
    """Valida un nombre de archivo/carpeta suelto; devuelve (nombre, error)."""
    clean = str(name or "").strip()
    if not clean:
        return "", "Escribe un nombre."
    if clean in (".", ".."):
        return "", "Ese nombre no sirve."
    if "/" in clean or "\x00" in clean:
        return "", "El nombre no puede contener «/»."
    if len(os.fsencode(clean)) > 255:
        return "", "El nombre es demasiado largo (máximo 255 bytes)."
    return clean, ""


HERE = Path(__file__).resolve().parent
HOME = Path.home()
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME", HOME / ".config"))
STATE = Path(os.environ.get("XDG_STATE_HOME", HOME / ".local" / "state")) / "devcenterx-files"
DATA = Path(os.environ.get("XDG_DATA_HOME", HOME / ".local" / "share"))
PREFS = CONFIG / "devcenterx-files" / "files.json"
TRASH = DATA / "Trash"
ICON_OPTIONS_CACHE = Path(os.environ.get("XDG_CACHE_HOME", HOME / ".cache")) / "devcenterx-files" / "folder-icon-names.json"
ICON_ASSET_PATHS_CACHE = Path(os.environ.get("XDG_CACHE_HOME", HOME / ".cache")) / "devcenterx-files" / "icon-asset-paths.json"
STORAGE_HASH_CACHE = Path(os.environ.get("XDG_CACHE_HOME", HOME / ".cache")) / "devcenterx-files" / "storage-hashes.json"
DEFAULT_PREFS = {"view": "grid", "iconSize": 1.0, "showHidden": False, "sortKey": "name", "sortAsc": True,
                 "details": True, "favorites": [], "hiddenPlaces": [], "quickAccess": [], "quickAccessOrder": [],
                 "folderIcons": {}, "quickMode": False, "autoMountDrives": True, "productiveMode": False, "folderUsage": {}}

_PROTECTED_EXACT = {
    "/", "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/lib32", "/lib64",
    "/opt", "/proc", "/root", "/run", "/sbin", "/srv", "/sys", "/usr", "/var",
    "/media", "/mnt", "/run/media", "/run/user",
}

def _is_protected_path(path):
    """Raíces que nunca se renombran/mueven/envían a papelera/borran desde la UI."""
    try:
        candidate = os.path.normpath(os.path.abspath(os.path.expanduser(str(path or ""))))
    except (TypeError, ValueError):
        return True
    if candidate in _PROTECTED_EXACT or candidate == str(HOME):
        return True
    # Carpeta personal de cualquier usuario (pero no su contenido).
    if os.path.dirname(candidate) == "/home":
        return True
    try:
        return os.path.ismount(candidate)
    except OSError:
        return False

def _read_text_limited(path, limit=1024 * 1024):
    with open(path, "rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("archivo demasiado grande")
    return data.decode("utf-8")

def _sha256_fd(fd, size, checkpoint=None):
    digest = hashlib.sha256()
    offset = 0
    while offset < size:
        if checkpoint is not None:
            checkpoint()
        chunk = os.pread(fd, min(4 * 1024 * 1024, size - offset), offset)
        if not chunk:
            raise OSError(errno.EIO, "Lectura incompleta al verificar integridad")
        digest.update(chunk)
        offset += len(chunk)
    return digest.hexdigest()


class _PartialCopyError(Exception):
    """Algunos elementos de un árbol no se copiaron; el resto sí quedó publicado."""

    def __init__(self, errors):
        self.errors = list(errors)
        first = self.errors[0] if self.errors else "error desconocido"
        super().__init__(
            f"No se pudieron copiar {len(self.errors)} elemento(s): {first}"
        )

_BLOCK_DEVICE_RE = re.compile(
    r"/dev/(?:sd[a-z]+[0-9]*|nvme[0-9]+n[0-9]+(?:p[0-9]+)?|mmcblk[0-9]+(?:p[0-9]+)?|"
    r"vd[a-z]+[0-9]*|xvd[a-z]+[0-9]*|loop[0-9]+|sr[0-9]+)"
)
def _valid_block_device(dev):
    return bool(_BLOCK_DEVICE_RE.fullmatch(str(dev or "")))

def _sanitize_prefs(raw):
    prefs = dict(DEFAULT_PREFS)
    if not isinstance(raw, dict):
        return prefs
    if raw.get("view") in ("grid", "list"):
        prefs["view"] = raw["view"]
    if raw.get("sortKey") in ("name", "mtime", "size", "type"):
        prefs["sortKey"] = raw["sortKey"]
    try:
        prefs["iconSize"] = max(0.6, min(1.6, float(raw.get("iconSize", 1.0))))
    except (TypeError, ValueError):
        pass
    for key in ("showHidden", "sortAsc", "details", "quickMode", "autoMountDrives", "productiveMode"):
        if isinstance(raw.get(key), bool):
            prefs[key] = raw[key]
    for key in ("favorites", "hiddenPlaces", "quickAccess", "quickAccessOrder"):
        value = raw.get(key)
        if isinstance(value, list):
            prefs[key] = list(dict.fromkeys(
                item for item in value[:512]
                if isinstance(item, str) and item and "\x00" not in item and len(item) <= 4096
            ))
    icons = raw.get("folderIcons")
    if isinstance(icons, dict):
        prefs["folderIcons"] = {
            str(k)[:4096]: str(v)[:256] for k, v in list(icons.items())[:2048]
            if isinstance(k, str) and isinstance(v, str)
        }
    usage = raw.get("folderUsage")
    if isinstance(usage, dict):
        clean = {}
        for folder, count in usage.items():
            if isinstance(folder, str) and os.path.isabs(folder) and type(count) is int and count >= 1:
                clean[os.path.normpath(folder)] = min(count, 100000)
        prefs["folderUsage"] = dict(sorted(clean.items(), key=lambda i: i[1], reverse=True)[:24])
    return prefs

def _load_prefs_file():
    """Config corrupta o ajena nunca impide arrancar; se conserva copia .bak."""
    try:
        raw = json.loads(_read_text_limited(PREFS, 1024 * 1024))
        if not isinstance(raw, dict):
            raise ValueError("la configuración no es un objeto")
        return _sanitize_prefs(raw)
    except FileNotFoundError:
        return dict(DEFAULT_PREFS)
    except (OSError, ValueError, TypeError):
        try:
            backup = PREFS.with_name(PREFS.name + ".bak")
            if PREFS.is_file() and not PREFS.is_symlink():
                data = PREFS.read_bytes()[:1024 * 1024]
                fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
                try:
                    os.write(fd, data)
                finally:
                    os.close(fd)
        except OSError:
            pass
        return dict(DEFAULT_PREFS)


METATRADER_ICON_ROOT = os.path.normpath("/run/media/justin/Justin/DevCenterX/METATRADER 5")
METATRADER_FILE_ICONS = {
    ".mq5": "devcenterx-mt5-source",
    ".ex5": "devcenterx-mt5-compiled",
}

def _folder_icon_theme_names():
    """Temas disponibles y heredados para ofrecer solo iconos que Qt puede resolver."""
    names = []
    try:
        result = subprocess.run(["gsettings", "get", "org.gnome.desktop.interface", "icon-theme"],
                                capture_output=True, text=True, timeout=2)
        active = result.stdout.strip().strip("'")
        if active:
            names.append(active)
    except (OSError, subprocess.SubprocessError):
        pass
    names.extend([
        "Papirus-Dark", "Papirus", "Papirus-Light",
        "Flat-Remix-Blue-Dark", "Flat-Remix-Blue-Light",
        "breeze-dark", "Adwaita", "hicolor"
    ])
    roots = [HOME / ".local/share/icons", Path("/usr/local/share/icons"), Path("/usr/share/icons")]
    # Incluye también los temas instalados adicionales (Flat-Remix, WhiteSur, etc.).
    # IconProvider conservará la ruta del recurso para poder mostrarlo aunque no
    # pertenezca al tema activo de Qt.
    for root in roots:
        try:
            for folder in sorted(root.iterdir(), key=lambda p: p.name.casefold()):
                if (folder / "index.theme").is_file() and (folder / "places").is_dir():
                    names.append(folder.name)
        except OSError:
            pass
    ordered, seen = [], set()
    pending = list(names)
    while pending:
        theme = pending.pop(0)
        if not theme or theme in seen:
            continue
        seen.add(theme)
        folder = next((root / theme for root in roots if (root / theme / "index.theme").is_file()), None)
        if folder is None:
            continue
        ordered.append(folder)
        try:
            for line in (folder / "index.theme").read_text(errors="ignore").splitlines():
                if line.startswith("Inherits="):
                    pending.extend(x.strip() for x in line.partition("=")[2].split(",") if x.strip())
                    break
        except OSError:
            pass
    return ordered


def _discover_folder_icon_names(theme_dirs=None):
    """Nombres de todos los iconos de carpeta instalados en el tema activo y sus padres."""
    found = {"folder"}
    valid_ext = {".svg", ".svgz", ".png", ".xpm", ".webp"}
    for theme_dir in theme_dirs if theme_dirs is not None else _folder_icon_theme_names():
        visited = set()
        for root, dirs, files in os.walk(theme_dir, followlinks=True):
            try:
                st = os.stat(root)
                key = (st.st_dev, st.st_ino)
                if key in visited:
                    dirs[:] = []
                    continue
                visited.add(key)
            except OSError:
                dirs[:] = []
                continue
            if "places" not in Path(root).parts:
                continue
            for filename in files:
                stem, ext = os.path.splitext(filename)
                if ext.lower() in valid_ext and (stem == "folder" or stem.startswith("folder-") or stem == "user-home"):
                    found.add(stem)
    return found


def _folder_icon_theme_signature(theme_dirs):
    """Firma ligera de los directorios de iconos para invalidar el catálogo en caché."""
    sections = ("actions", "animations", "apps", "categories", "devices", "emblems",
                "mimetypes", "places", "status", "stock", "panel")
    signature = []
    for theme_dir in theme_dirs:
        paths = [theme_dir]
        for section in sections:
            base = theme_dir / section
            paths.append(base)
            try:
                paths.extend(p for p in base.iterdir() if p.is_dir())
            except OSError:
                pass
        for path in paths:
            try:
                info = path.stat()
                signature.append((str(path), info.st_mtime_ns, info.st_size))
            except OSError:
                signature.append((str(path), 0, 0))
    return signature


def _load_folder_icon_names():
    theme_dirs = _folder_icon_theme_names()
    signature = _folder_icon_theme_signature(theme_dirs)
    try:
        cached = json.loads(ICON_OPTIONS_CACHE.read_text(encoding="utf-8"))
        age = time.time() - float(cached.get("created", 0))
        if cached.get("version") == 2 and cached.get("signature") == signature and age < 86400 and isinstance(cached.get("names"), list):
            names = {n for n in cached["names"] if isinstance(n, str)}
            if "folder" in names:
                return names
    except (OSError, ValueError, TypeError, AttributeError):
        pass

    names = _discover_folder_icon_names(theme_dirs)
    temp_path = None
    try:
        ICON_OPTIONS_CACHE.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_path = tempfile.mkstemp(prefix=".folder-icons-", suffix=".tmp", dir=str(ICON_OPTIONS_CACHE.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"version": 2, "created": time.time(), "signature": signature, "names": sorted(names)}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, ICON_OPTIONS_CACHE)
        temp_path = None
    except (OSError, TypeError, ValueError):
        pass
    finally:
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
    return names


def _load_folder_icon_asset_paths(theme_dirs):
    """Catálogo de iconos instalados con una ruta real como respaldo de Qt."""
    signature = _folder_icon_theme_signature(theme_dirs)
    try:
        cached = json.loads(ICON_ASSET_PATHS_CACHE.read_text(encoding="utf-8"))
        age = time.time() - float(cached.get("created", 0))
        paths = cached.get("paths")
        if cached.get("version") == 1 and cached.get("signature") == signature and age < 86400 and isinstance(paths, dict):
            return {name: path for name, path in paths.items() if isinstance(name, str) and isinstance(path, str)}
    except (OSError, ValueError, TypeError, AttributeError):
        pass

    found = {}
    valid_ext = {".svg", ".svgz", ".png", ".xpm", ".webp"}
    icon_sections = {"actions", "animations", "apps", "categories", "devices", "emblems",
                     "mimetypes", "places", "status", "stock", "panel"}
    for theme_dir in theme_dirs:
        visited = set()
        for root, dirs, files in os.walk(theme_dir, followlinks=True):
            parts = set(Path(root).parts)
            if not parts.intersection(icon_sections):
                continue
            try:
                info = os.stat(root)
                inode = (info.st_dev, info.st_ino)
                if inode in visited:
                    dirs[:] = []
                    continue
                visited.add(inode)
            except OSError:
                dirs[:] = []
                continue
            for filename in files:
                stem, ext = os.path.splitext(filename)
                if ext.lower() not in valid_ext or stem.endswith("-symbolic"):
                    continue
                found.setdefault(stem, str(Path(root) / filename))

    temp_path = None
    try:
        ICON_ASSET_PATHS_CACHE.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_path = tempfile.mkstemp(prefix=".icon-assets-", suffix=".tmp", dir=str(ICON_ASSET_PATHS_CACHE.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"version": 1, "created": time.time(), "signature": signature, "paths": found}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, ICON_ASSET_PATHS_CACHE)
        temp_path = None
    except (OSError, TypeError, ValueError):
        pass
    finally:
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
    return found


def _read_folder_icon_cache(path, version, field):
    """Lee el catálogo persistido sin recorrer miles de recursos del sistema al iniciar."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        values = payload.get(field)
        if payload.get("version") != version:
            return None
        if field == "names" and isinstance(values, list):
            return {name for name in values if isinstance(name, str)}
        if field == "paths" and isinstance(values, dict):
            roots = ("/usr/share/icons/", "/usr/local/share/icons/",
                     str(HOME / ".local/share/icons") + "/", str(HOME / ".icons") + "/")
            return {
                name: asset for name, asset in values.items()
                if isinstance(name, str) and isinstance(asset, str)
                and asset.startswith(roots)
                and os.path.splitext(asset)[1].lower() in (".svg", ".svgz", ".png", ".xpm", ".webp")
            }
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


# El descubrimiento completo se mantiene en sus funciones originales, pero no se
# ejecuta al importar el módulo. Las cachés son rápidas y se regeneran al abrir
# el selector si el usuario necesita inspeccionar recursos de iconos.
_cached_icon_names = _read_folder_icon_cache(ICON_OPTIONS_CACHE, 2, "names")
AVAILABLE_FOLDER_ICON_NAMES = _cached_icon_names or {
    "folder", "user-home", "folder-documents", "folder-download",
    "folder-pictures", "folder-music", "folder-video", "folder-games",
}
_cached_icon_assets = _read_folder_icon_cache(ICON_ASSET_PATHS_CACHE, 1, "paths")
FOLDER_ICON_ASSET_PATHS = _cached_icon_assets or {}
TRADING_ICON_PATH = HOME / ".local/share/icons/hicolor/apps/scalable/devcenterx-trading.svg"
if TRADING_ICON_PATH.is_file():
    FOLDER_ICON_ASSET_PATHS["devcenterx-trading"] = str(TRADING_ICON_PATH)
PIKA_BACKUP_ICON_PATH = HOME / ".local/share/icons/WhiteSur-purple/apps/scalable/pika-backup.svg"
if PIKA_BACKUP_ICON_PATH.is_file():
    FOLDER_ICON_ASSET_PATHS["pika-backup"] = str(PIKA_BACKUP_ICON_PATH)
TUX_ICON_PATH = HOME / ".local/share/icons/Papirus/64x64/apps/tux.svg"
if TUX_ICON_PATH.is_file():
    FOLDER_ICON_ASSET_PATHS["tux"] = str(TUX_ICON_PATH)
CRYPTO_ICON_ASSETS = {
    "crypto-bitcoin": "crypto-bitcoin.svg",
    "crypto-ethereum": "crypto-ethereum.svg",
    "crypto-tether": "crypto-tether.svg",
    "crypto-solana": "crypto-solana.svg",
    "crypto-xrp": "crypto-xrp.svg",
    "crypto-cardano": "crypto-cardano.svg",
    "crypto-dogecoin": "crypto-dogecoin.svg",
    "crypto-chainlink": "crypto-chainlink.svg",
    "crypto-polkadot": "crypto-polkadot.svg",
    "crypto-polygon": "crypto-polygon.svg",
    "crypto-litecoin": "crypto-litecoin.svg",
    "crypto-monero": "crypto-monero.svg",
    "crypto-bitcoincash": "crypto-bitcoincash.svg",
}
for icon_name, filename in CRYPTO_ICON_ASSETS.items():
    icon_path = HOME / ".local/share/icons/hicolor/apps/scalable" / filename
    if icon_path.is_file():
        FOLDER_ICON_ASSET_PATHS[icon_name] = str(icon_path)
THEME_ICON_NAMES = frozenset(FOLDER_ICON_ASSET_PATHS)
# Nombres de carpetas históricos y todos los iconos instalados siguen siendo válidos.
FOLDER_ICON_NAMES = AVAILABLE_FOLDER_ICON_NAMES | THEME_ICON_NAMES | {
    "folder-documents", "folder-download", "folder-pictures", "folder-music", "folder-video",
    "folder-games", "folder-important", "folder-code", "folder-projects", "folder-backup",
    "folder-blue", "folder-green", "folder-red", "folder-orange", "folder-violet", "folder-yellow", "folder-pink", "user-home"
}
WINDOWS_PROFILE_RESERVED = {"default", "default user", "public", "all users", "defaultuser0"}
WINDOWS_PERSONAL_FOLDER_ICONS = {
    "desktop": "user-home", "documents": "folder-documents", "downloads": "folder-download",
    "pictures": "folder-pictures", "music": "folder-music", "videos": "folder-video",
    "saved games": "folder-games", "favorites": "folder-important", "links": "folder-network",
    "devcenterx": "folder-code", "copias de seguridad": "folder-backup",
}

# Iconos semánticos del árbol DevCenterX. Solo afectan a esta carpeta y sus
# descendientes; no escriben metadatos ni cambian el contenido de los directorios.
DEVCENTERX_FOLDER_ICON_ROOT = Path(os.path.realpath("/run/media/justin/Justin/DevCenterX"))
DEVCENTERX_FOLDER_ICON_PATHS = {'agent paper panel': 'devassistant',
 'agent paper panel/backups': 'folder-brown-important',
 'agent paper panel/backups/antes de kali 2026 11 25': 'folder-grey-camera',
 'agent paper panel/backups/arbiter agent readonly 20261119 154728': 'folder-violet-gdrive',
 'agent paper panel/data': 'office-database',
 'agent paper panel/logs': 'terminal',
 'ai': 'assistant',
 'ai/agentes': 'folder-private',
 'ai/agentes/agentdesktop': 'folder-public',
 'ai/conexiones': 'folder-network',
 'ai/conexiones/firebase': 'folder-camera',
 'ai/conexiones/metatrader5': 'folder-git',
 'ai/conexiones/whatsapp bot': 'whatsapp',
 'ai/conexiones/whatsapp bot/.pytest cache': 'folder-brown_temp',
 'ai/conexiones/whatsapp bot/backups': 'gemini',
 'ai/conexiones/whatsapp bot/references': 'folder-brown-books',
 'ai/conexiones/whatsapp bot/skills': 'folder-red-books',
 'ai/conexiones/whatsapp chat lite': 'folder',
 'ai/conexiones/whatsapp-chat-lite': 'user-home',
 'ai/conexiones/woopsocial': 'folder-github',
 'ai/conexiones/woopsocial/references': 'folder-images',
 'ai/conexiones/woopsocial/scripts': 'folder-script',
 'ai/memoria': 'org.gnome.Documents',
 'ai/memoria/global': 'folder-cyan-documents',
 'ai/memoria/importantes': 'folder-brown-documents',
 'ai/memoria/proyectos': 'folder-teal-documents',
 'ai/memoria/proyectos/agent mem': 'folder-violet-documents',
 'ai/memoria/proyectos/agentdesktop': 'folder-magenta-documents',
 'ai/memoria/proyectos/devcenterx files': 'folder-yellow-documents',
 'ai/memoria/proyectos/devcenterx tools': 'media-flash',
 'ai/memoria/proyectos/devcenterx tools original': 'folder-mail',
 'ai/memoria/proyectos/devcenterx web': 'web-amazon',
 'ai/memoria/proyectos/kali linux': 'distributor-logo-kali',
 'ai/memoria/proyectos/minador': 'folder-sync',
 'ai/memoria/proyectos/phonebox': 'folder-templates',
 'ai/memoria/proyectos/studio imagenes': 'com.obsproject.Studio',
 'ai/memoria/proyectos/studio videos': 'folder-black-videos',
 'ai/memoria/tareas': 'folder-download',
 'ai/programado': 'folder-desktop',
 'ai/redes sociales': 'network-wireless',
 'ai/redes sociales/bot de discord': 'discord',
 'ai/redes sociales/canal de whatsapp': 'folder-documents',
 'ai/redes sociales/cuentas y permisos': 'folder-bookmark',
 'ai/redes sociales/recursos compartidos': 'folder-open',
 'ai/redes sociales/recursos compartidos/imagenes': 'folder-gdrive',
 'ai/redes sociales/recursos compartidos/videos': 'folder-red-videos',
 'ai/redes sociales/telegram': 'telegram',
 'ai/redes sociales/tiktok': 'folder-yellow-video',
 'ai/redes sociales/whatsapp': 'folder-music',
 'ai/redes sociales/x (twitter)': 'folder-nextcloud',
 'ai/redes sociales/youtube': 'youtube',
 'ai/skills': 'folder-books',
 'ai/skills/adjuntos/local document reader': 'folder-owncloud',
 'ai/skills/cache': 'folder-grey-temp',
 'ai/skills/claude bughunter/.github': 'folder-black-github',
 'ai/skills/claude bughunter/assets': 'image-x-generic',
 'ai/skills/claude bughunter/docs': 'folder-steam',
 'ai/skills/claude bughunter/research': 'folder-favorites',
 'ai/skills/claude bughunter/scripts': 'folder-wine',
 'ai/skills/claude bughunter/skills': 'folder-green-books',
 'ai/skills/cli anything': 'folder-open-recent',
 'ai/skills/cli anything/.github': 'folder-cyan-github',
 'ai/skills/cli anything/assets': 'org.kde.isoimagewriter',
 'ai/skills/cli anything/browser': 'com.github.micahflee.torbrowser-launcher',
 'ai/skills/cli anything/docs': 'folder-tag',
 'ai/skills/cli anything/skills': 'folder-yellow-books',
 'ai/skills/cli anything/web yu pri': 'rclone-browser',
 'ai/skills/cli-anything': 'folder-move',
 'ai/skills/clipwing skills/skills': 'folder-grey-books',
 'ai/skills/design taste frontend': 'folder-new',
 'ai/skills/design taste frontend/assets': 'folder-grey_home',
 'ai/skills/design taste frontend/references': 'folder-violet-books',
 'ai/skills/design taste frontend/scripts': 'folder-green-bookmark',
 'ai/skills/design-taste-frontend': 'folder-magenta-publicshare',
 'ai/skills/earshot': 'microphone',
 'ai/skills/earshot/.github': 'folder-magenta-github',
 'ai/skills/earshot/docs': 'folder-cyan-nextcloud',
 'ai/skills/earshot/skills': 'folder-teal-books',
 'ai/skills/emilkowalski skills/skills': 'folder-orange-books',
 'ai/skills/frontend design': 'folder-blue-open',
 'ai/skills/frontend-design': 'folder-violet-steam',
 'ai/skills/impeccable': 'folder-yellow-steam',
 'ai/skills/impeccable/.agent': 'folder-brown-private',
 'ai/skills/impeccable/.agents': 'folder-yellow-important',
 'ai/skills/impeccable/.github': 'folder-violet-github',
 'ai/skills/impeccable/browser bundle': 'folder-brown-home',
 'ai/skills/impeccable/docs': 'folder-grey-drag-accept',
 'ai/skills/impeccable/scripts': 'folder-teal-remote-nfs',
 'ai/skills/kraken cli/skills': 'folder-black-books',
 'ai/skills/oil motion/.github': 'folder-teal-github',
 'ai/skills/oil motion/agents': 'folder-grey-cloud',
 'ai/skills/oil motion/assets': 'folder-red-wifi',
 'ai/skills/oil motion/references': 'folder-cyan-books',
 'ai/skills/oil motion/scripts': 'folder-yellow-remote',
 'ai/skills/openverse audio': 'audio-input-microphone',
 'ai/skills/openverse audio/scripts': 'folder-grey-sound',
 'ai/skills/openverse-audio': 'folder-yellow-sound',
 'ai/skills/unslop/agents': 'folder-violet-drag-accept',
 'ai/skills/unslop/references': 'folder-magenta-books',
 'ai/skills/unslop/scripts': 'folder-orange-private',
 'ai/skills/videos animados': 'kdenlive',
 'ai/skills/videos animados/videos animados 2d': 'folder-orange-videos',
 'ai/skills/videos-animados': 'folder-brown-videos',
 'ai/skills/vlmkit/agents': 'folder-black_home',
 'ai/skills/web scraper': 'folder-yellow-pictures',
 'ai/skills/web-scraper': 'folder-magenta-home',
 'ai/voicelab': 'audio-recorder',
 'ai/voicelab/cache': 'folder-orange-temp',
 'ai/voicelab/checkpoints v2': 'folder-cyan-remote-nfs',
 'ai/voicelab/kokoro': 'folder-yellow-publicshare',
 'ai/voicelab/logs': 'folder-teal-private',
 'ai/voicelab/models': 'folder-black-text',
 'ai/voicelab/outputs': 'folder-teal-download',
 'ai/voicelab/temp': 'folder-red_temp',
 'ai/voicelab/voices': 'folder-green-text',
 'android studio': 'android-studio',
 'android studio/cake labs': 'folder-violet-android',
 'android studio/cake labs/.github': 'folder-orange-github',
 'android studio/cake labs/.github/assets': 'folder-brown-github',
 'android studio/cake labs/.idea/caches': 'folder-cyan-android',
 'android studio/cake labs/android': 'folder-android',
 'android studio/cake labs/assets': 'folder-orange-android',
 'android studio/cake labs/assets/images': 'folder-brown-images',
 'android studio/cake labs/cw bitcoin': 'visual-studio-code',
 'android studio/cake labs/cw bitcoin cash': 'folder-brown-favorites',
 'android studio/cake labs/cw decred/android': 'folder-brown-android',
 'android studio/cake labs/cw decred/ios': 'folder-grey',
 'android studio/cake labs/cw monero': 'folder-yellow-nextcloud',
 'android studio/cake labs/cw monero/linux': 'distributor-logo-archlinux',
 'android studio/cake labs/cw mweb/android': 'folder-yellow-android',
 'android studio/cake labs/cw mweb/ios': 'folder-magenta-bookmarks',
 'android studio/cake labs/cw shared external/android': 'folder-red-android',
 'android studio/cake labs/cw shared external/ios': 'folder-brown-music',
 'android studio/cake labs/docs': 'folder-red-git',
 'android studio/cake labs/integration test/robots': 'folder-black-nextcloud',
 'android studio/cake labs/ios': 'folder-yellow-favorites',
 'android studio/cake labs/lib/bitcoin': 'folder-brown-camera',
 'android studio/cake labs/lib/bitcoin cash': 'folder-cyan-virtualbox',
 'android studio/cake labs/lib/monero': 'folder-yellow-private',
 'android studio/cake labs/linux': 'distributor-logo-linux-mint',
 'android studio/cake labs/res/pictures': 'folder-cyan-pictures',
 'android studio/cake labs/scripts': 'folder-red-pictures',
 'android studio/cake labs/scripts/android': 'folder-grey-android',
 'android studio/cake labs/scripts/ios': 'folder-development',
 'android studio/cake labs/scripts/linux': 'tux',
 'android studio/cake labs/scripts/monero c': 'camera',
 'android studio/cake labs/test/wallet connect': 'folder-green',
 'android studio/devcenterx': 'folder-cyan-important',
 'android studio/devcenterx/.idea/caches': 'folder-brown-nextcloud',
 'android studio/devcenterx/monero kit android': 'folder-magenta-android',
 'android studio/devcenterx/monero-kit-android': 'folder-black-android',
 'android studio/devcenterx/scripts': 'folder-black-cloud',
 'android studio/devxclient': 'folder-teal-gdrive',
 'android studio/devxclient/.idea/caches': 'folder-brown-remote-ftp',
 'android studio/finanzas': 'taxes-finances',
 'android studio/finanzas/.idea/caches': 'folder-green-downloads',
 'android studio/finanzas/docs': 'folder-red-bookmark',
 'android studio/finanzas/scripts': 'folder-black-mail',
 'api keys': 'org.keepassxc.KeePassXC-locked',
 'api keys/cuentas': 'pgp-keys',
 'api keys/cuentas/telegram bot': 'folder-green-network',
 'api keys/modelos ai': 'network-wired',
 'copias de seguridad': 'backup',
 'copias de seguridad/agent mem': 'lock',
 'copias de seguridad/devcenterx crypto': 'security-medium',
 'copias de seguridad/devcenterx crypto/2026 11 03 09 26 pm/devcenterx': 'nm-secure-lock',
 'copias de seguridad/devcenterx crypto/2026 11 03 10 11 p.\u202fm/devcenterx': 'folder-orange-remote-ssh',
 'copias de seguridad/devcenterx crypto/2026 11 03 10 22 pm/devcenterx': 'folder-yellow_download',
 'copias de seguridad/devcenterx crypto/2026 11 03 10 49 pm/devcenterx': 'folder-yellow-bookmarks',
 'copias de seguridad/devcenterx crypto/2026 11 04 02 54 p.\u202fm/monero kit android': 'wallet-closed',
 'copias de seguridad/devcenterx crypto/2026 11 04 02 54 p.\u202fm/scripts': 'folder-red-nextcloud',
 'copias de seguridad/devcenterx files': 'folder-brown-cloud',
 'copias de seguridad/devcenterx files/2026 11 27 arrastre entre aplicaciones': 'folder-red-private',
 'copias de seguridad/devcenterx tools original': 'folder-violet',
 'copias de seguridad/devcenterx tools original/2026 11 03 09 22 56 p.\u202fm professional polish/build exe': 'folder-cyan_download',
 'copias de seguridad/devcenterx tools original/2026 11 03 09 22 56 p.\u202fm professional polish/system': 'preferences-system-firewall',
 'copias de seguridad/devcenterx tools original/2026 11 04 design polish continuation/build exe': 'folder-green-private',
 'copias de seguridad/devcenterx tools original/2026 11 04 design polish continuation/system': 'folder-copy',
 'copias de seguridad/devcenterx tools original/2026 11 04 professional final/build exe': 'folder-cyan-development',
 'copias de seguridad/devcenterx tools original/2026 11 04 professional final/system': 'applications-system',
 'copias de seguridad/elgrullo minecraft': 'folder-orange-games',
 'copias de seguridad/elgrullo teleport panel': '1password-panel-locked',
 'copias de seguridad/minecraft web clones': 'folder-violet-games',
 'docker cache': 'folder-cloud',
 'docker cache/cargo/cargo/git': 'folder-violet-git',
 'docker cache/pub/pub/temp': 'folder-yellow-temp',
 'docker cache/pub/temp': 'folder-magenta_temp',
 'imagenes': 'folder-yellow-home',
 'imagenes/pictures': 'folder-green-pictures',
 'imagenes/pictures/redmagic/android': 'folder-teal-pictures',
 'imagenes/tiktok': 'folder-violet-video',
 'iso': 'drive-optical',
 'juegos': 'org.gnome.Games',
 'juegos/minecraft': 'folder-magenta-games',
 'laboratorio': 'applications-science',
 'laboratorio/devcenterx agent': 'folder-brown-saved-search',
 'laboratorio/devcenterx agent/.github': 'folder-red-github',
 'laboratorio/devcenterx agent/account': 'folder-red-favorites',
 'laboratorio/devcenterx agent/ajustes': 'preferences-system',
 'laboratorio/devcenterx agent/api': 'folder-violet_download',
 'laboratorio/devcenterx agent/apps': 'folder-violet-camera',
 'laboratorio/devcenterx agent/assets': 'folder-grey-mail',
 'laboratorio/devcenterx agent/chat': 'folder-grey-private',
 'laboratorio/devcenterx agent/chat/backup prompts': 'folder-red_home',
 'laboratorio/devcenterx agent/crear app': 'folder-orange-bookmarks',
 'laboratorio/devcenterx agent/docs': 'folder-green-nextcloud',
 'laboratorio/devcenterx agent/docs/assets': 'folder-green-development',
 'laboratorio/devcenterx agent/eliminacion datos': 'folder-violet-script',
 'laboratorio/devcenterx agent/images': 'folder-grey-images',
 'laboratorio/devcenterx agent/programar': 'folder-magenta-cloud',
 'laboratorio/devcenterx agent/published apps': 'folder-cyan-mail',
 'laboratorio/devcenterx agent/scripts': 'folder-blue-saved-search',
 'laboratorio/devcenterx agent/usage': 'folder-red-templates',
 'laboratorio/devcenterx tools': 'system-file-manager',
 'laboratorio/devcenterx tools/.backups': 'folder-orange-steam',
 'laboratorio/devcenterx tools/.backups/20261127 web logo red': 'folder-violet-development',
 'laboratorio/devcenterx tools/.backups/20261128 mobile agentix n8n ui': 'folder-magenta-script',
 'laboratorio/devcenterx tools/.backups/20261205 agentes limpieza': 'folder-grey-steam',
 'laboratorio/devcenterx tools/.backups/20261206 public downloads prep': 'folder-grey-public',
 'laboratorio/devcenterx tools/.backups/20261207 live motion security': 'folder-grey-bookmark',
 'laboratorio/devcenterx tools/.backups/20261209 orden proyecto': 'folder-grey-saved-search',
 'laboratorio/devcenterx tools/.backups/20261209 temporal': 'folder-cyan-private',
 'laboratorio/devcenterx tools/.backups/20261210 capa agentes': 'folder-violet-favorites',
 'laboratorio/devcenterx tools/.backups/20261210 pvp ai visual': 'folder-yellow',
 'laboratorio/devcenterx tools/.backups/20261211 rauter api claves': 'folder-yellow-drag-accept',
 'laboratorio/devcenterx tools/.backups/20261211 temporal': 'folder-red-games',
 'laboratorio/devcenterx tools/.backups/20261218 ollama log tests': 'folder-magenta-private',
 'laboratorio/devcenterx tools/.backups/adb universal android 20261201': 'folder-green_home',
 'laboratorio/devcenterx tools/.backups/adb usb mobile installer 20261201': 'usb',
 'laboratorio/devcenterx tools/.backups/android sections 20261130': 'folder-grey-text',
 'laboratorio/devcenterx tools/.backups/app android before full tools 20261128': 'folder-magenta-camera',
 'laboratorio/devcenterx tools/.backups/better sqlite3 linux rebuild 20261130': 'folder-orange-virtualbox',
 'laboratorio/devcenterx tools/.backups/linux port autoselect 20261126 214423': 'folder-cyan-saved-search',
 'laboratorio/devcenterx tools/.backups/mcp commander autostart 20261130 network wait': 'folder-black-important',
 'laboratorio/devcenterx tools/.backups/openclaw agent 20261204': 'folder-violet-owncloud',
 'laboratorio/devcenterx tools/.backups/remote pc mobile 20261128': 'folder-violet-remote-ftp',
 'laboratorio/devcenterx tools/.backups/translator android 20261128 162135': 'folder-orange-gdrive',
 'laboratorio/devcenterx tools/.github': 'folder-green-github',
 'laboratorio/devcenterx tools/app android': 'folder-orange-text',
 'laboratorio/devcenterx tools/app android/.backups': 'folder-black-steam',
 'laboratorio/devcenterx tools/app web': 'folder-grey-virtualbox',
 'laboratorio/devcenterx tools/app/agentes': 'folder-green-steam',
 'laboratorio/devcenterx tools/app/agentix': 'folder-orange-development',
 'laboratorio/devcenterx tools/app/android': 'folder-black-templates',
 'laboratorio/devcenterx tools/app/automatización': 'folder-red_download',
 'laboratorio/devcenterx tools/app/comunidad': 'folder-black-camera',
 'laboratorio/devcenterx tools/app/editor html': 'folder-brown-public-html',
 'laboratorio/devcenterx tools/app/estudio multimedia': 'folder-black-gdrive',
 'laboratorio/devcenterx tools/app/finanzas': 'folder-brown-development',
 'laboratorio/devcenterx tools/app/herramientas': 'folder-teal-script',
 'laboratorio/devcenterx tools/app/red': 'folder-violet-templates',
 'laboratorio/devcenterx tools/app/servidores': 'folder-magenta-favorites',
 'laboratorio/devcenterx tools/app/sin categoría': 'folder-red-script',
 'laboratorio/devcenterx tools/app/sistema': 'folder-black-pictures',
 'laboratorio/devcenterx tools/docs': 'folder-brown-templates',
 'laboratorio/devcenterx tools/scripts': 'folder-black-bookmark',
 'laboratorio/devcenterx web': 'folder-magenta-saved-search',
 'laboratorio/devcenterx web/agent connector': 'folder-cyan-favorites',
 'laboratorio/devcenterx web/api': 'folder-yellow-development',
 'laboratorio/devcenterx web/api/agent': 'folder-magenta-mail',
 'laboratorio/devcenterx web/assets': 'folder-violet-nextcloud',
 'laboratorio/devcenterx web/docs': 'folder-teal-camera',
 'laboratorio/devcenterxos': 'folder-teal-games',
 'laboratorio/devcenterxos/upstream/raye linux': 'folder-teal-mail',
 'laboratorio/phonebox cx': 'folder-red-virtualbox',
 'laboratorio/phonebox cx/backups': 'folder-brown-script',
 'laboratorio/phonebox cx/backups/agent 0.10.86 before quote client fix': 'folder-green-gdrive',
 'laboratorio/phonebox cx/backups/agent before 0.10.86 20261208': 'folder-cyan-gdrive',
 'laboratorio/phonebox cx/backups/mining no disk three resources 20261208 201404': 'folder-grey-nextcloud',
 'laboratorio/phonebox cx/backups/mining pools phonebox 0.10.61 20261206 1735': 'folder-red',
 'laboratorio/phonebox cx/backups/phonebox adaptivecooling 0.11.21 20261211 211435': 'folder-yellow-desktop',
 'laboratorio/phonebox cx/backups/phonebox agent autorollback 20261211 080155': 'folder-green-owncloud',
 'laboratorio/phonebox cx/backups/phonebox agent autorollback 20261211 140230': 'folder-magenta-development',
 'laboratorio/phonebox cx/backups/phonebox agent autorollback 20261211 204749': 'folder-brown',
 'laboratorio/phonebox cx/backups/phonebox agent autorollback 20261211 205452': 'folder-green-cloud',
 'laboratorio/phonebox cx/backups/phonebox agent autorollback 20261211 215353': 'folder-orange-saved-search',
 'laboratorio/phonebox cx/backups/phonebox agent autorollback 20261211 215756': 'folder-teal-bookmark',
 'laboratorio/phonebox cx/backups/phonebox agent cooling 20261208 2115': 'folder-orange-owncloud',
 'laboratorio/phonebox cx/backups/phonebox agent cooling touch 20261208': 'folder-orange-templates',
 'laboratorio/phonebox cx/backups/phonebox agent internalbackups 20261209': 'folder-teal-virtualbox',
 'laboratorio/phonebox cx/backups/phonebox calendargooglestyle protonpicker 20261204 155429': 'folder-violet-virtualbox',
 'laboratorio/phonebox cx/backups/phonebox cooling normal simple 20261209 221834': 'folder-cyan-owncloud',
 'laboratorio/phonebox cx/backups/phonebox cooling normal simple 20261209 222023': 'folder-black',
 'laboratorio/phonebox cx/backups/phonebox cooling quicktap 20261209 222701': 'folder-yellow-cloud',
 'laboratorio/phonebox cx/backups/phonebox cooling ultrasimple xmr switch 20261209 223408': 'folder-teal-important',
 'laboratorio/phonebox cx/backups/phonebox coolingminingtoggle 20261211 094011': 'folder-teal-development',
 'laboratorio/phonebox cx/backups/phonebox coolingpolicy 50c 20261211 095151': 'folder-brown-virtualbox',
 'laboratorio/phonebox cx/backups/phonebox cpuandliquidtemperature 20261211 134604': 'folder-violet-mail',
 'laboratorio/phonebox cx/backups/phonebox cx connection autostart 20261203 151945': 'folder-magenta-templates',
 'laboratorio/phonebox cx/backups/phonebox cx full backup 0.10.17 20261201 200144': 'folder-yellow-gdrive',
 'laboratorio/phonebox cx/backups/phonebox cx full backup 0.10.18 20261201 200717': 'folder-visiting',
 'laboratorio/phonebox cx/backups/phonebox cx full backup 0.10.59 20261204 2035': 'distributor-logo-ubuntu',
 'laboratorio/phonebox cx/backups/phonebox cx pre music vpn redesign 20261201 162718': 'folder-orange-music',
 'laboratorio/phonebox cx/backups/phonebox full restorepoint 0.11.10 20261209 224315': 'distributor-logo-debian',
 'laboratorio/phonebox cx/backups/phonebox independenttempthresholds 20261211 135643': 'distributor-logo-fedora',
 'laboratorio/phonebox cx/backups/phonebox install ready 0.11.22 20261215 214745': 'distributor-logo-opensuse',
 'laboratorio/phonebox cx/backups/phonebox intelligentcooling 0.11.19 20261211 2046': 'distributor-logo-manjaro',
 'laboratorio/phonebox cx/backups/phonebox intelligentcooling 0.11.19 20261211 final': 'distributor-logo-elementary',
 'laboratorio/phonebox cx/backups/phonebox mining balances redesign 20261209 213847': 'distributor-logo-pop-os',
 'laboratorio/phonebox cx/backups/phonebox mining four cryptos 20261209 221017': 'distributor-logo-gentoo',
 'laboratorio/phonebox cx/backups/phonebox mining pending header 20261209': 'distributor-logo-freebsd',
 'laboratorio/phonebox cx/backups/phonebox mining simple balances 20261209 215441': 'google-chrome',
 'laboratorio/phonebox cx/backups/phonebox mining source labels 20261209 221442': 'firefox',
 'laboratorio/phonebox cx/backups/phonebox mining visual clean 20261209 220531': 'folder-yellow-mail',
 'laboratorio/phonebox cx/backups/phonebox mining visual fit 20261209 220749': 'folder-cyan-steam',
 'laboratorio/phonebox cx/backups/phonebox nightquiet 0.11.22 20261211 final': 'gitkraken',
 'laboratorio/phonebox cx/backups/phonebox nightquiet 0.11.22 pre 20261211 214850': 'calculator',
 'laboratorio/phonebox cx/backups/phonebox personal github home tasks 20261129 211249': 'folder-violet_home',
 'laboratorio/phonebox cx/backups/phonebox preinstall 20261215 213750': 'blender',
 'laboratorio/phonebox cx/backups/phonebox progress 0.11.11 20261210 223325': 'obsidian',
 'laboratorio/phonebox cx/backups/phonebox protonvpn 0.10.15 before fix 20261130': 'com.protonvpn.www.proton-vpn-sign',
 'laboratorio/phonebox cx/backups/phonebox protonvpn 20261130 212803': 'folder-orange-mail',
 'laboratorio/phonebox cx/backups/phonebox protonvpn installaction 20261130 214510': 'folder-green-music',
 'laboratorio/phonebox cx/backups/phonebox quickaccess coinorder 20261211 092250': 'steam',
 'laboratorio/phonebox cx/backups/phonebox quickaccess mining fix 20261210 222314': 'inkscape',
 'laboratorio/phonebox cx/backups/phonebox smooth ui 0.11.20 20261211 205331': 'gimp',
 'laboratorio/phonebox cx/backups/phonebox smooth ui 0.11.20 20261211 final': 'brave',
 'laboratorio/phonebox cx/backups/phonebox tablet fullscreen 20261129 210223': 'spotify',
 'laboratorio/phonebox cx/backups/phonebox ytm timeout 1.2.3 20261201': 'thunderbird',
 'laboratorio/phonebox cx/backups/phonebox ytm timeout 1.2.4 20261201': 'slack',
 'laboratorio/phonebox cx/backups/protonvpn kali glass stability 20261203 2031': 'folder-brown-steam',
 'laboratorio/phonebox cx/backups/true max cpu 20261208 203154': 'cpu',
 'laboratorio/phonebox cx/builds/backups': 'element',
 'laboratorio/phonebox cx/source/.github': 'folder-grey-github',
 'laboratorio/phonebox cx/source/agent': 'vivaldi',
 'laboratorio/phonebox cx/source/android': 'folder-brown-mail',
 'laboratorio/phonebox cx/source/docs': 'folder-green-virtualbox',
 'laboratorio/phonebox cx/source/ios': 'litecoin-qt',
 'laboratorio/phonebox cx/source/scripts': 'folder-black-owncloud',
 'metatrader 5': 'office-chart-line',
 'metatrader 5/backtests': 'org.ethereum.Mist',
 'metatrader 5/backtests/professional/logs': 'folder-cyan-bookmark',
 'metatrader 5/backups': 'kwalletmanager',
 'metatrader 5/buildlogs': 'user-trash',
 'metatrader 5/docs': 'folder-cyan-script',
 'metatrader 5/presets': 'archive',
 'metatrader 5/presets/research': 'drive-harddisk',
 'metatrader 5/research': 'bluetooth',
 'metatrader 5/research/backtest audit': 'vlc',
 'metatrader 5/research/v1.21 risktick/buildlogs': 'music',
 'metatrader 5/research/v1.22 persistentkilllatch/buildlogs': 'application-pdf',
 'metatrader 5/research/v1.23 filebackedkilllatch/buildlogs': 'code-context',
 'mr robot': 'video-player',
 'mr robot/temporada 1': '4diac-ide',
 'mr robot/temporada 2': 'application-java',
 'mr robot/temporada 3': 'application-javascript',
 'mr robot/temporada 4': 'text-x-typescript',
 'proyectos': 'org.eclipse.Javascript',
 'proyectos pendientes': 'folder-important',
 'proyectos pendientes/as video studio': 'folder-teal-video',
 'proyectos pendientes/as video studio/banco/audio': 'folder-cyan-sound',
 'proyectos pendientes/as video studio/cache': 'folder-blue_temp',
 'proyectos pendientes/as video studio/docs': 'folder-green-video',
 'proyectos pendientes/as video studio/herramientas': 'camera-video',
 'proyectos pendientes/as video studio/motores/imagen openai': 'folder-teal-desktop',
 'proyectos pendientes/as video studio/motores/render video': 'folder-cyan-video',
 'proyectos pendientes/as video studio/proyectos': 'folder-brown_download',
 'proyectos pendientes/as video studio/secretos': 'folder-green-saved-search',
 'proyectos pendientes/as video studio/web': 'folder-green-desktop',
 'proyectos pendientes/discord': 'audacity',
 'proyectos pendientes/discord/cliente/scrips': 'folder-orange-favorites',
 'proyectos pendientes/discord/cliente/scripts': 'folder-orange',
 'proyectos pendientes/discord/servidor': 'krita',
 'proyectos pendientes/discord/servidor/logs': 'folder-grey-remote-ftp',
 'proyectos pendientes/discord/servidor/servidor': 'photos',
 'proyectos pendientes/esp32 oled eye': 'folder-violet-important',
 'proyectos pendientes/esp32 oled eye/.vscode/arduino build': 'text-x-arduino',
 'proyectos/devcenterx files': 'audio-speakers',
 'proyectos/devcenterx files/devcenterx files': 'deepin-camera',
 'proyectos/devcenterx files/devcenterx files/assets': 'folder-teal-cloud',
 'proyectos/elgrullo teleport panel': 'folder-yellow-camera',
 'proyectos/elgrullo teleport panel/chrome qa profile/component crx cache': 'folder-green-temp',
 'proyectos/elgrullo teleport panel/chrome qa profile/extensions crx cache': 'folder-black_temp',
 'proyectos/flipperdroid': 'folder-orange-script',
 'proyectos/flipperdroid/flipper irdb/.github': 'folder-yellow-github',
 'proyectos/flipperdroid/flipper irdb/audio and video receivers': 'folder-black-sound',
 'proyectos/flipperdroid/flipper irdb/car multimedia': 'folder-cyan-desktop',
 'proyectos/flipperdroid/flipper irdb/cctv': 'folder-black-saved-search',
 'proyectos/flipperdroid/flipper irdb/multimedia': 'folder-teal-templates',
 'proyectos/flipperdroid/flipper irdb/picture frames': 'folder-yellow-virtualbox',
 'proyectos/flipperdroid/flipperdroid': 'folder-green-android',
 'proyectos/flipperdroid/flipperdroid/.backup': 'folder-teal-android',
 'proyectos/freellmapi': 'network-server',
 'proyectos/freellmapi/.github': 'github',
 'proyectos/freellmapi/client/scripts': 'folder-orange-download',
 'proyectos/freellmapi/desktop/assets': 'folder-orange-desktop',
 'proyectos/freellmapi/desktop/scripts': 'folder-magenta-desktop',
 'proyectos/freellmapi/docs': 'folder-red-text',
 'proyectos/freellmapi/docs/api': 'folder-grey-templates',
 'proyectos/freellmapi/repo assets/agents': 'folder-red-sound',
 'proyectos/freellmapi/scripts': 'folder-black-private',
 'proyectos/freellmapi/server/data': 'folder-magenta-pictures',
 'proyectos/otros': 'org.keepassxc.KeePassXC-unlocked',
 'proyectos/otros/bot wa': 'org.cryptomator.Cryptomator',
 'proyectos/otros/bot wa/.github': 'com.github.skylot.jadx',
 'proyectos/otros/bot wa/assets': 'folder-blue-virtualbox',
 'proyectos/otros/bot wa/data': 'folder-black-wifi',
 'proyectos/otros/bot wa/temp': 'folder-violet_temp',
 'proyectos/otros/devcenterx': '1password',
 'proyectos/otros/gods eye view/.agents': 'BurpSuiteCommunity',
 'proyectos/otros/gods eye view/.gev cache': 'folder-teal-temp',
 'proyectos/otros/gods eye view/.gev logs': 'folder-magenta-virtualbox',
 'proyectos/otros/gods eye view/.github': 'folder-yellow-saved-search',
 'proyectos/otros/gods eye view/docs': 'folder-red-publicshare',
 'proyectos/otros/gods eye view/scripts': 'folder-magenta-owncloud',
 'proyectos/otros/minador': 'application-pgp',
 'proyectos/otros/minador/linux': 'folder-brown-bookmarks',
 'proyectos/otros/sherlock/docs': 'folder-magenta-wifi',
 'proyectos/otros/studio imagenes': 'folder-cyan',
 'proyectos/otros/studio imagenes/50 dias de python': 'python',
 'proyectos/otros/studio imagenes/hacks de python': 'text-x-python3',
 'proyectos/otros/studio videos': 'folder-magenta_open',
 'proyectos/ruview': 'security-high',
 'proyectos/ruview/.claude flow/security': 'folder-green-templates',
 'proyectos/ruview/.claude/agents': 'application-pgp-encrypted',
 'proyectos/ruview/.claude/skills': 'folder-teal-nextcloud',
 'proyectos/ruview/.github': 'folder-grey-owncloud',
 'proyectos/ruview/.github/scripts': 'folder-grey-important',
 'proyectos/ruview/assets': 'folder-violet-cloud',
 'proyectos/ruview/assets/readme': 'folder-grey-gdrive',
 'proyectos/ruview/data': 'folder-magenta',
 'proyectos/ruview/docs': 'folder-teal_open',
 'proyectos/ruview/docs/assets': 'folder-green-camera',
 'proyectos/ruview/docs/research': 'folder-orange-important',
 'proyectos/ruview/docs/security': 'folder-cyan-cloud',
 'proyectos/ruview/examples/research sota': 'wireshark',
 'proyectos/ruview/firmware/esp32 csi node': 'folder-green-drag-accept',
 'proyectos/ruview/firmware/esp32 hello world': 'folder-green-favorites',
 'proyectos/ruview/python': 'folder-black-drag-accept',
 'proyectos/ruview/references': 'folder-red-drag-accept',
 'proyectos/ruview/scripts': 'folder-cyan-drag-accept',
 'proyectos/ruview/ui/mobile': 'nextcloud',
 'proyectos/ruview/v2/docs': 'folder-brown-owncloud',
 'proyectos/ruview/wifi veil/.github': 'folder-magenta-important',
 'proyectos/ruview/wifi veil/docs': 'folder-yellow-owncloud',
 'proyectos/ruview/wifi veil/scripts': 'folder-magenta_download',
 'scrips': 'shellscript',
 'scrips/hackcctv': 'folder-black-public',
 'sdk': 'airvpn',
 'sdk/cake wallet assets source': 'folder-black-development',
 'sdk/cake wallet assets source/assets': 'folder-teal-home',
 'sdk/cake wallet graphics build': 'folder-cyan-home',
 'sdk/cake wallet graphics build/crypto full icons': 'bitcoin',
 'sdk/cake wallet graphics build/crypto minimal icons': 'ethereumwallet',
 'sdk/cake wallet graphics build/hardware wallets': 'computer',
 'sdk/cake wallet graphics build/network icons': 'folder-red-steam',
 'sdk/cake wallet graphics build/trade providers': 'folder-magenta-steam',
 'sdk/cake-wallet-graphics-build': 'folder-green-public',
 'sdk/cargokit gradle9 backups': 'syncthing',
 'sdk/codegenbackup': 'Dropbox',
 'sdk/codegenbackup/cw bitcoin': 'folder-red-desktop',
 'sdk/codegenbackup/cw bitcoin cash': 'folder-red-important',
 'sdk/codegenbackup/cw monero': 'folder-red-gdrive',
 'sdk/codegenbackup/scripts': 'folder-cyan-templates',
 'sdk/compilesdk backups': 'GMail-mail.google.com',
 'sdk/decred libwallet source': 'monitor',
 'sdk/decred libwallet source/.github': 'folder-red-development',
 'sdk/decred libwallet source/doc/release notes': 'drive-harddisk-usb',
 'sdk/decred native': 'chromium',
 'sdk/decred-libwallet-source': 'libreoffice',
 'sdk/decred-native': 'org.gnome.ArchiveManager',
 'sdk/downloadmonitor': 'calendar',
 'sdk/espressif': 'folder',
 'sdk/espressif/esp csi/.github': 'folder-violet-desktop',
 'sdk/espressif/esp csi/docs': 'folder-cyan-git',
 'sdk/espressif/esp idf v5.5.6/.github': 'folder-violet-pictures',
 'sdk/espressif/esp idf v5.5.6/docs': 'folder-teal-favorites',
 'sdk/flutter git test': 'folder-black-git',
 'sdk/flutter git test/.agents': 'folder-grey-git',
 'sdk/flutter git test/.agents/agents': 'folder-brown-git',
 'sdk/flutter git test/.agents/skills': 'folder-green-git',
 'sdk/flutter git test/.github': 'folder-magenta-git',
 'sdk/flutter git test/.github/scripts': 'folder-teal-git',
 'sdk/flutter git test/agent artifacts': 'folder-yellow-git',
 'sdk/flutter git test/dev/bots': 'folder-orange-git',
 'sdk/flutter git test/dev/docs': 'folder-brown-games',
 'sdk/flutter git test/docs': 'folder-red-camera',
 'sdk/flutter git test/engine/scripts': 'folder-red-owncloud',
 'sdk/flutter git test/packages/flutter web plugins': 'folder-orange-pictures',
 'sdk/flutter/.agents': 'folder',
 'sdk/flutter/.agents/agents': 'folder',
 'sdk/flutter/.agents/skills': 'folder-magenta-music',
 'sdk/flutter/.github': 'folder-cyan-games',
 'sdk/flutter/.github/scripts': 'folder-magenta-nextcloud',
 'sdk/flutter/agent artifacts': 'folder',
 'sdk/flutter/bin/cache': 'folder-cyan-temp',
 'sdk/flutter/dev/bots': 'folder',
 'sdk/flutter/dev/docs': 'folder-grey-desktop',
 'sdk/flutter/docs': 'folder-brown-drag-accept',
 'sdk/flutter/engine/scripts': 'folder-yellow-script',
 'sdk/flutter/packages/flutter web plugins': 'folder-green-mail',
 'sdk/git wrapper': 'folder-orange-camera',
 'sdk/gitmake': 'folder',
 'sdk/gitperllib': 'folder',
 'sdk/gitperllib/pod/html': 'folder-violet-public-html',
 'sdk/mweb native': 'folder',
 'sdk/mweb-native': 'folder',
 'sdk/pubcache': 'folder',
 'sdk/reown freezed backup': 'backup',
 'sdk/temurin25portable': 'folder',
 'sdk/texas instruments': 'folder',
 'sdk/texas instruments/mmwave sdk 03.06.02.00 lts': 'folder',
 'sistema': 'org.gnome.SystemMonitor',
 'sistema/agent mem': 'folder-cyan-publicshare',
 'sistema/agent-mem': 'folder-teal-saved-search',
 'sofware': 'applications-utilities',
 'sofware/amazon': 'folder-violet-private',
 'sofware/amazon/megaofertasdeploy/api': 'folder-orange-nextcloud',
 'sofware/empresas': 'folder',
 'sofware/empresas/sofware': 'folder',
 'sofware/empresas/sofware/devcenterx admin panel': 'folder-green-important',
 'sofware/empresas/web': 'folder-black_download',
 'varios': 'folder',
 'varios/01 web y aplicaciones': 'web-browser',
 'varios/01 web y aplicaciones/aplicaciones desktop': 'folder-black-desktop',
 'varios/01 web y aplicaciones/aplicaciones desktop/navegador web': 'folder-brown-desktop',
 'varios/01 web y aplicaciones/empresa 3d/proyecto': 'folder-teal-music',
 'varios/01 web y aplicaciones/minecraft web clones': 'folder-black-games',
 'varios/01 web y aplicaciones/minecraft web clones/ciudad empresarial devcenterx': 'folder-green-games',
 'varios/01 web y aplicaciones/minecraft web clones/minecraft web client': 'folder-grey-games',
 'varios/01 web y aplicaciones/prototipos html': 'folder-orange-public-html',
 'varios/01 web y aplicaciones/proyectos 3d': 'folder-violet-saved-search',
 'varios/01 web y aplicaciones/sitios web': 'folder-grey-script',
 'varios/01 web y aplicaciones/sitios web/web': 'web-google-drive',
 'varios/02 ia y agentes': 'assistant',
 'varios/02 ia y agentes/agentix': 'assistant',
 'varios/02 ia y agentes/agentix/agentix': 'assistant',
 'varios/02 ia y agentes/generacion de video': 'folder-teal-public',
 'varios/02 ia y agentes/scripts python': 'folder-red-mail',
 'varios/02 ia y agentes/shannon/.github': 'folder-yellow-templates',
 'varios/02 ia y agentes/shannon/docs': 'folder-green-script',
 'varios/02 ia y agentes/shannon/python': 'folder-teal-owncloud',
 'varios/02 ia y agentes/shannon/scripts': 'folder-cyan-camera',
 'varios/03 bots y automatizacion': 'folder',
 'varios/03 bots y automatizacion/discord js bot': 'discord',
 'varios/03 bots y automatizacion/discord js bot/.github': 'folder-violet-sound',
 'varios/03 bots y automatizacion/discord js bot/docs': 'folder-teal-steam',
 'varios/03 bots y automatizacion/discord js bot/logs': 'folder-teal',
 'varios/03 bots y automatizacion/discord js bot/scripts': 'folder-grey-development',
 'varios/03 bots y automatizacion/scripts': 'folder-grey-favorites',
 'varios/04 video y multimedia': 'openshot',
 'varios/04 video y multimedia/proyectos': 'folder-grey_download',
 'varios/04 video y multimedia/proyectos/video ai agentica': 'folder-magenta-video',
 'varios/04 video y multimedia/proyectos/viral tiktok video': 'folder-grey-video',
 'varios/04 video y multimedia/videos sueltos': 'folder-red-cloud',
 'varios/05 cripto y monero': 'wallet-open',
 'varios/05 cripto y monero/monero cliente servidor xmrig': 'folder-video',
 'varios/05 cripto y monero/monero cliente servidor xmrig/servidor': 'folder-games',
 'varios/06 trading y metatrader': 'office-chart-bar',
 'varios/06 trading y metatrader/devcenterx pro usdjpy': 'office-chart-line',
 'varios/06 trading y metatrader/robots y ejemplos metatrader': 'office-chart-line',
 'varios/06 trading y metatrader/robots y ejemplos metatrader/free robots': 'office-chart-line',
 'varios/07 hardware y arduino': 'arduino',
 'varios/07 hardware y arduino/esp32 oled eye': 'cpu-frequency-indicator',
 'varios/10 software y utilidades': 'folder',
 'varios/10 software y utilidades/devcenterx tools legacy': 'folder',
 'varios/10 software y utilidades/devcenterx tools legacy/proyecto': 'folder',
 'varios/10 software y utilidades/paquetes originales/devcenterx': 'folder',
 'varios/10 software y utilidades/scripts': 'folder-brown-gdrive',
 'varios/98 pendiente de clasificar': 'folder',
 'varios/98 pendiente de clasificar/backups': 'folder',
 'varios/devcenterx spatial radar': 'folder',
 'varios/devcenterx spatial radar/data': 'folder-black-favorites',
 'varios/devcenterx spatial radar/data/backups': 'folder-red-saved-search',
 'varios/devcenterx spatial radar/firmware/esp32 wifi csi': 'folder-orange_open',
 'varios/devcenterx spatial radar/logs': 'folder-black-script',
 'varios/devcenterx spatial radar/scripts': 'folder-orange-cloud',
 'varios/devcenterx tools original': 'folder',
 'varios/devcenterx tools original/app/agentes': 'assistant',
 'varios/devcenterx tools original/app/agentix': 'folder',
 'varios/devcenterx tools original/app/android': 'folder-orange_home',
 'varios/devcenterx tools original/app/comunidad': 'folder',
 'varios/devcenterx tools original/app/desarrollo': 'folder',
 'varios/devcenterx tools original/app/editor html': 'text-html',
 'varios/devcenterx tools original/app/estudio multimedia': 'folder',
 'varios/devcenterx tools original/app/finanzas': 'folder-black-virtualbox',
 'varios/devcenterx tools original/app/herramientas': 'folder',
 'varios/devcenterx tools original/app/red': 'folder',
 'varios/devcenterx tools original/app/sistema': 'folder-violet-bookmark',
 'varios/devcenterx-tools-original': 'folder',
 'varios/elgrullo-minecraft': 'folder-yellow-games',
 'varios/minador': 'folder',
 'varios/notesx app': 'folder',
 'varios/notesx app/.idea/caches': 'folder',
 'varios/notesx app/android': 'folder-magenta-gdrive',
 'varios/notesx-app': 'folder'}
DEVCENTERX_FOLDER_ICON_NAMES = {
    "agentes": "assistant",
    "agentdesktop": "assistant",
    "agentix": "assistant",
    "bot de discord": "discord",
    "conexiones": "network-server",
    "firebase": "office-database",
    "memoria": "org.gnome.Documents",
    "global": "org.gnome.Documents",
    "importantes": "security-high",
    "tareas": "calendar",
    "programado": "calendar",
    "redes sociales": "network-wireless",
    "skills": "folder-books",
    "voicelab": "microphone",
    "kokoro": "audio-speakers",
    "cuentas": "org.keepassxc.KeePassXC-locked",
    "modelos ai": "applications-science",
    "backups": "backup",
    "backup": "backup",
    "copias de seguridad": "backup",
    "minecraft": "org.gnome.Games",
    "pictures": "org.gnome.Photos",
    "tiktok": "kdenlive",
    "flipperdroid": "android-studio",
    "phonebox cx": "android-studio",
    "freellmapi": "network-server",
    "devcenterx agent": "assistant",
    "devcenterx tools": "system-file-manager",
    "devcenterx web": "web-browser",
    "devcenterxos": "tux",
    "devcenterx files": "system-file-manager",
    "proyectos pendientes": "folder-important",
    "proyectos": "code",
    "scrips": "shellscript",
    "scripts": "shellscript",
    "hackcctv": "security-high",
    "sistema": "org.gnome.SystemMonitor",
    "software": "applications-utilities",
    "sofware": "applications-utilities",
    "juegos": "org.gnome.Games",
    "imagenes": "org.gnome.Photos",
    "varios": "folder-books",
    "sdk": "package-development",
    "discord": "discord",
    "whatsapp": "whatsapp-desktop",
    "telegram": "telegram-desktop",
    "youtube": "youtube",
    "twitter": "web-browser",
    "docs": "org.gnome.Documents",
    "documentacion": "org.gnome.Documents",
    "references": "folder-books",
    "assets": "folder-images",
    "logs": "org.gnome.Terminal",
    "data": "office-database",
    "chat": "assistant",
    "api": "network-server",
    "account": "org.keepassxc.KeePassXC-locked",
    "ajustes": "preferences-system",
    "programar": "visual-studio-code",
    "apps": "applications-system",
    "finanzas": "office-chart-line",
    "red": "network-wireless",
    "servidores": "network-server",
    "editor html": "code",
    "estudio multimedia": "kdenlive",
    "herramientas": "applications-utilities",
    "comunidad": "network-wireless",
    "automatizacion": "shellscript",
    "android": "android-studio",
    "ios": "android-studio",
    "images": "org.gnome.Photos",
    "audio": "audacity",
    "voices": "microphone",
    "outputs": "video-player",
    "cache": "folder-temp",
    "temp": "folder-temp",
    "backtests": "office-chart-line",
    "research": "office-chart-line",
    "presets": "package-development",
    "buildlogs": "org.gnome.Terminal",
    "downloads": "folder-download",
    "downloadmonitor": "folder-download",
    "espressif": "arduino",
    "gitmake": "git",
    "gitperllib": "python",
    "scripts python": "python",
    "video": "video-player",
    "videos": "video-player",
    "multimedia": "kdenlive",
    "prototipos html": "code",
    "proyectos 3d": "blender",
    "sitios web": "web-browser",
    "hardware": "computer",
    "minador": "cpu",
    "notesx app": "obsidian",
}


def _devcenterx_auto_folder_icon(path):
    """Sugiere un icono por ruta/nombre sin reemplazar elecciones manuales."""
    try:
        target = Path(os.path.realpath(os.path.abspath(os.path.expanduser(str(path or "")))))
        relative = target.relative_to(DEVCENTERX_FOLDER_ICON_ROOT)
    except (OSError, RuntimeError, TypeError, ValueError):
        return ""
    if not relative.parts:
        return "folder-development"

    parts = [re.sub(r"[_-]+", " ", part.casefold()).strip() for part in relative.parts]
    key = "/".join(parts)
    # Primero resuelve nombres normalizados y luego la ruta original para conservar
    # alias históricos con guiones o guiones bajos sin perder precisión por carpeta.
    original_key = "/".join(part.casefold() for part in relative.parts)
    icon = (DEVCENTERX_FOLDER_ICON_PATHS.get(key)
            or DEVCENTERX_FOLDER_ICON_PATHS.get(original_key)
            or DEVCENTERX_FOLDER_ICON_NAMES.get(parts[-1], ""))
    name = parts[-1]
    if not icon:
        words = set(re.findall(r"[a-z0-9]+", name))
        has = lambda *values: bool(words.intersection(values))
        if "temporada" in words or has("video", "videos", "multimedia", "pelicula", "peliculas", "movie", "movies", "render"):
            icon = "kdenlive"
        elif has("audio", "musica", "sonido", "voicelab", "voice", "voices", "microfono"):
            icon = "microphone"
        elif has("imagen", "imagenes", "picture", "pictures", "foto", "fotos", "camera", "photography", "images"):
            icon = "org.gnome.Photos"
        elif has("android", "flipperdroid", "phonebox", "mobile", "movil"):
            icon = "android-studio"
        elif has("backup", "backups", "respaldo", "respaldos", "copia", "copias"):
            icon = "backup"
        elif ({"api", "key"} <= words or has("credencial", "credenciales", "secret", "secretos", "privado", "privada", "keys")):
            icon = "org.keepassxc.KeePassXC-locked"
        elif has("security", "seguridad", "cctv", "pentest", "firewall", "audit", "auditoria"):
            icon = "security-high"
        elif has("firebase", "database", "datos", "sqlite", "postgres", "mongodb", "db"):
            icon = "office-database"
        elif has("discord"):
            icon = "discord"
        elif has("conexiones", "conexion", "network", "red", "servidor", "servidores", "freellmapi", "api"):
            icon = "network-server"
        elif has("pendiente", "pendientes", "clasificar", "importante", "todo"):
            icon = "folder-important"
        elif has("script", "scripts", "automatizacion", "automatizaciones", "scrips", "shell", "bash"):
            icon = "shellscript"
        elif has("juego", "juegos", "game", "games", "minecraft"):
            icon = "org.gnome.Games"
        elif has("agente", "agentes", "agent", "agents", "assistant", "bot", "bots", "robot", "robots", "ai", "ia"):
            icon = "assistant"
        elif has("web", "html", "browser", "navegador", "scraper", "sitios"):
            icon = "web-browser"
        elif has("trading", "trade", "finance", "finanzas", "backtest", "backtests", "metatrader", "research"):
            icon = "office-chart-line"
        elif has("crypto", "cripto", "wallet", "monero", "bitcoin"):
            icon = "wallet-open"
        elif has("hardware", "arduino", "esp32", "electronica", "electronics"):
            icon = "arduino"
        elif has("cpu", "minador", "processor", "procesador"):
            icon = "cpu"
        elif has("git", "github", "repositorio", "repositorios"):
            icon = "git"
        elif has("python", "py"):
            icon = "python"
        elif has("iso", "disc", "disk"):
            icon = "drive-optical"
        elif has("download", "downloads", "descargas"):
            icon = "folder-download"
        elif has("linux", "kali"):
            icon = "tux"
        elif has("system", "sistema", "logs", "log"):
            icon = "org.gnome.SystemMonitor"
        elif has("software", "aplicacion", "aplicaciones", "utilities", "utilidades"):
            icon = "applications-utilities"
        elif has("cache", "caches", "temporal", "temporales", "temp"):
            icon = "folder-temp"
        elif has("memoria", "document", "documents", "documentos", "nota", "notas", "notes", "varios", "readme", "docs"):
            icon = "org.gnome.Documents"
        elif has("proyecto", "proyectos", "desarrollo", "laboratorio", "sdk", "devcenterx", "codegen", "build"):
            icon = "applications-development"

    return icon if icon and _valid_folder_icon_name(icon) else ""


def _folder_icon_label(name):
    known = {
        "folder": "Automático", "user-home": "Inicio", "folder-documents": "Documentos",
        "folder-download": "Descargas", "folder-downloads": "Descargas", "folder-pictures": "Imágenes",
        "folder-images": "Imágenes", "folder-music": "Música", "folder-video": "Vídeos",
        "folder-videos": "Vídeos", "folder-games": "Juegos", "folder-important": "Importante",
        "folder-development": "Desarrollo", "folder-code": "Código", "folder-git": "Git",
        "folder-github": "GitHub", "folder-network": "Red", "folder-private": "Privado",
        "folder-locked": "Bloqueado", "folder-cloud": "Nube", "folder-bookmarks": "Marcadores",
        "folder-bookmark": "Marcador", "folder-templates": "Plantillas", "folder-public": "Público",
        "folder-desktop": "Escritorio", "folder-android": "Android", "folder-windows": "Windows",
    }
    if name in known:
        return known[name]
    value = name.removeprefix("folder-").replace("_", " ").replace("-", " ").strip()
    return value[:1].upper() + value[1:] if value else "Carpeta"


FOLDER_ICON_COLORS = {
    # Nombre interno, etiqueta visible, muestra aproximada de la familia de color.
    "blue": ("Azul", "#4389D5"),
    "red": ("Rojo", "#DF5962"),
    "green": ("Verde", "#76AD55"),
    "yellow": ("Amarillo", "#E4BB42"),
    "orange": ("Naranja", "#E9923C"),
    "violet": ("Violeta", "#8A62C8"),
    "pink": ("Rosa", "#D982B1"),
    "cyan": ("Cian", "#45B7CD"),
    "teal": ("Turquesa", "#359B91"),
    "magenta": ("Magenta", "#C451A4"),
    "black": ("Grafito", "#505663"),
    "grey": ("Gris", "#9099A5"),
    "white": ("Blanco", "#DCE2EB"),
    "brown": ("Marrón", "#A67A59"),
    "bluegrey": ("Azul grisáceo", "#718C9F"),
    "carmine": ("Carmín", "#B34D62"),
    "darkcyan": ("Cian oscuro", "#287E88"),
    "deeporange": ("Naranja intenso", "#D96E43"),
    "indigo": ("Índigo", "#5D6DC0"),
    "nordic": ("Nórdico", "#8296AA"),
    "palebrown": ("Marrón claro", "#B7A087"),
    "paleorange": ("Naranja suave", "#D8A477"),
}
FOLDER_ICON_COLOR_ORDER = [
    "blue", "red", "green", "yellow", "orange", "violet", "pink", "cyan", "teal", "magenta",
    "black", "grey", "white", "brown", "bluegrey", "carmine", "darkcyan", "deeporange",
    "indigo", "nordic", "palebrown", "paleorange"
]
FOLDER_ICON_COLOR_PREFIXES = sorted(FOLDER_ICON_COLORS, key=len, reverse=True)


def _valid_folder_icon_name(name):
    if name in FOLDER_ICON_NAMES:
        return True
    if not isinstance(name, str) or not name.startswith("devcenterx-tint|"):
        return False
    parts = name.split("|", 2)
    return (
        len(parts) == 3
        and parts[1] in FOLDER_ICON_COLORS
        and parts[2] in FOLDER_ICON_NAMES
    )

FOLDER_ICON_LABELS = {
    "": "Carpeta clásica", "home": "Carpeta de inicio", "desktop": "Escritorio",
    "documents": "Documentos", "documents-open": "Documentos abiertos",
    "download": "Descargas", "download-open": "Descargas abiertas", "downloads": "Descargas",
    "pictures": "Imágenes", "images": "Imágenes", "image": "Imagen",
    "image-people": "Fotos de personas", "music": "Música", "music-open": "Música abierta",
    "videos": "Vídeos", "video": "Vídeo", "applications": "Aplicaciones",
    "activities": "Actividades", "android": "Android", "apple": "Apple",
    "arduino": "Arduino", "backup": "Copias de seguridad", "book": "Libro",
    "books": "Libros", "bookmark": "Marcador", "bookmarks": "Marcadores",
    "build": "Compilación", "calculate": "Cálculos", "camera": "Cámara",
    "cd": "Disco", "chart": "Gráficos", "cloud": "Nube", "code": "Código",
    "comic": "Cómics", "crash": "Informes de errores", "database": "Bases de datos",
    "deb": "Paquetes DEB", "decrypted": "Desencriptado", "design": "Diseño",
    "development": "Desarrollo", "applications-development": "Herramientas de desarrollo",
    "applications-science": "Investigación", "android-studio": "Android Studio",
    "org.gnome.Photos": "Fotos", "org.gnome.Games": "Juegos",
    "org.gnome.Documents": "Documentos", "org.gnome.SystemMonitor": "Monitor del sistema",
    "org.gnome.Terminal": "Terminal", "office-chart-line": "Gráficos de trading",
    "office-chart-bar": "Gráficos", "office-database": "Base de datos",
    "drive-optical": "Disco óptico", "backup": "Copias de seguridad",
    "shellscript": "Scripts", "video-player": "Reproductor de vídeo",
    "kdenlive": "Kdenlive", "network-server": "Servidor",
    "web-browser": "Navegador", "code": "Código",
    "org.keepassxc.KeePassXC-locked": "KeePassXC bloqueado",
    "org.keepassxc.KeePassXC-unlocked": "KeePassXC desbloqueado",
    "docker": "Docker", "dropbox": "Dropbox",
    "favorites": "Favoritos", "flatpak": "Flatpak", "games": "Juegos",
    "git": "Git", "github": "GitHub", "gitlab": "GitLab",
    "google-drive": "Google Drive", "gdrive": "Google Drive",
    "gnome": "GNOME", "godot": "Godot", "html": "HTML",
    "java": "Java", "kde": "KDE", "linux": "Linux", "mac": "macOS",
    "locked": "Bloqueado", "mail": "Correo", "mail-cloud": "Correo en la nube",
    "mega": "MEGA", "meocloud": "MeoCloud", "network": "Red",
    "nextcloud": "Nextcloud", "notes": "Notas", "obsidian": "Obsidian",
    "onedrive": "OneDrive", "open": "Carpeta abierta",
    "owncloud": "ownCloud", "private": "Privado", "projects": "Proyectos",
    "public": "Público", "remote": "Ubicación remota", "script": "Scripts",
    "snap": "Snap", "steam": "Steam", "sync": "Sincronización",
    "syncthing": "Syncthing", "systemd": "Systemd", "templates": "Plantillas",
    "trash": "Papelera", "torrent": "Torrents", "vbox": "VirtualBox",
    "vmware": "VMware", "wifi": "Wi-Fi", "windows": "Windows",
    "agent": "Agente", "assistant": "Asistente", "robot": "Robot", "brain": "Inteligencia artificial",
    "software": "Software", "skills": "Skills", "movies": "Películas", "movie": "Película",
    "software": "Software", "skills": "Skills", "movies": "Películas", "movie": "Película",
    "agent": "Agente", "assistant": "Asistente", "robot": "Robot", "brain": "Inteligencia artificial",
    "restore": "Restaurar",
    "wine": "Wine", "recent": "Recientes", "library": "Biblioteca",
    "language": "Idiomas", "log": "Registros", "extension": "Extensiones",
    "encrypted": "Cifrado", "appimage": "AppImage",
    "important": "Importante", "picture": "Imagen", "pictures-open": "Imágenes abiertas",
    "public-html": "HTML público", "publicshare-open": "Carpeta compartida abierta",
    "videos-open": "Vídeos abiertos", "photo": "Fotografía", "print": "Impresión",
    "drag-accept": "Aceptar arrastre", "templates-open": "Plantillas abiertas",
    "remote-ftp": "FTP remoto", "remote-nfs": "NFS remoto", "remote-smb": "SMB remoto",
    "remote-ssh": "SSH remoto", "remote-open": "Ubicación remota abierta",
    "unlocked": "Desbloqueado", "visiting": "Visitando", "pcloud": "pCloud",
    "tar": "Archivo TAR", "cd": "Disco", "applications": "Aplicaciones",
    "library": "Biblioteca", "recent": "Recientes", "books": "Libros",
    "add": "Añadir", "drawing": "Dibujo", "new": "Nuevo", "paint": "Pintura",
    "presentation": "Presentaciones", "publicshare": "Carpeta compartida",
    "root": "Raíz", "rpm": "Paquetes RPM", "saved-search": "Búsqueda guardada",
    "saved-search-alt": "Búsqueda guardada alternativa", "sign": "Firma",
    "sound": "Sonido", "table": "Tabla", "temp": "Temporal", "text": "Texto",
    "txt": "Archivo TXT", "videocamera": "Videocámara", "virtualbox": "VirtualBox",
}
FOLDER_ICON_CATEGORIES = [
    {"name": "Carpetas", "subtitle": "Carpetas y ubicaciones", "icon": "folder"},
    {"name": "Desarrollo", "subtitle": "Programación, herramientas y repositorios", "icon": "code"},
    {"name": "Multimedia", "subtitle": "Imagen, vídeo, audio y diseño", "icon": "movie"},
    {"name": "Seguridad", "subtitle": "Cifrado, llaves y protección", "icon": "shield"},
    {"name": "Redes", "subtitle": "Conectividad, servicios y plataformas", "icon": "hub"},
    {"name": "Finanzas", "subtitle": "Trading, gráficos y wallets", "icon": "finance"},
    {"name": "Hardware", "subtitle": "Discos, dispositivos y componentes", "icon": "memory"},
    {"name": "IA", "subtitle": "Asistentes y modelos", "icon": "smart_toy"},
    {"name": "Apps", "subtitle": "Aplicaciones", "icon": "apps"},
    {"name": "Sistemas", "subtitle": "Sistemas operativos y distribuciones", "icon": "computer"},
    {"name": "Crypto", "subtitle": "Criptomonedas y wallets", "icon": "currency_bitcoin"},
    {"name": "Útiles", "subtitle": "Sistema y herramientas", "icon": "build"},
]

# Catálogo ampliado de símbolos originales del tema instalado.
# Las opciones sin recurso visual disponible se omiten automáticamente.
FOLDER_ICON_CATALOG = (
    ("Carpetas", "folder", "Carpeta"),
    ("Carpetas", "user-home", "Inicio"),
    ("Carpetas", "folder-documents", "Docs"),
    ("Carpetas", "folder-music", "Música"),
    ("Carpetas", "folder-video", "Vídeo"),
    ("Carpetas", "folder-games", "Juegos"),
    ("Carpetas", "folder-code", "Código"),
    ("Carpetas", "folder-backup", "Backup"),
    ("Carpetas", "folder-important", "Import."),
    ("Carpetas", "folder-private", "Privado"),
    ("Carpetas", "folder-public", "Público"),
    ("Carpetas", "folder-projects", "Proyectos"),
    ("Carpetas", "folder-book", "Skills"),

    ("Sistemas", "distributor-logo-kali", "Kali Linux"),
    ("Sistemas", "distributor-logo-ubuntu", "Ubuntu"),
    ("Sistemas", "distributor-logo-debian", "Debian"),
    ("Sistemas", "distributor-logo-archlinux", "Arch Linux"),
    ("Sistemas", "distributor-logo-fedora", "Fedora"),
    ("Sistemas", "distributor-logo-opensuse", "openSUSE"),
    ("Sistemas", "distributor-logo-linux-mint", "Mint"),
    ("Sistemas", "distributor-logo-manjaro", "Manjaro"),
    ("Sistemas", "distributor-logo-zorin", "Zorin"),
    ("Sistemas", "distributor-logo-elementary", "elementary"),
    ("Sistemas", "distributor-logo-pop-os", "Pop!_OS"),
    ("Sistemas", "distributor-logo-gentoo", "Gentoo"),
    ("Sistemas", "distributor-logo-nixos", "NixOS"),
    ("Sistemas", "distributor-logo-windows", "Windows"),
    ("Sistemas", "distributor-logo-android", "Android"),
    ("Sistemas", "distributor-logo-mac", "macOS"),
    ("Sistemas", "distributor-logo-alpine", "Alpine"),
    ("Sistemas", "distributor-logo-freebsd", "FreeBSD"),
    ("Sistemas", "tux", "Linux"),

    ("Apps", "google-chrome", "Chrome"),
    ("Apps", "firefox", "Firefox"),
    ("Apps", "visual-studio-code", "VS Code"),
    ("Apps", "terminal", "Terminal"),
    ("Apps", "python", "Python"),
    ("Apps", "docker", "Docker"),
    ("Apps", "github", "GitHub"),
    ("Apps", "gitkraken", "Kraken"),
    ("Apps", "calculator", "Calc"),
    ("Apps", "android-studio", "Android"),
    ("Apps", "arduino", "Arduino"),
    ("Apps", "blender", "Blender"),
    ("Apps", "obsidian", "Obsidian"),
    ("Apps", "steam", "Steam"),
    ("Apps", "inkscape", "Inkscape"),
    ("Apps", "gimp", "GIMP"),
    ("Apps", "brave", "Brave"),
    ("Apps", "discord", "Discord"),
    ("Apps", "telegram", "Telegram"),
    ("Apps", "spotify", "Spotify"),
    ("Apps", "thunderbird", "Thunderbird"),
    ("Apps", "signal", "Signal"),
    ("Apps", "slack", "Slack"),
    ("Apps", "whatsapp", "WhatsApp"),
    ("Apps", "notion", "Notion"),
    ("Apps", "teams", "Teams"),
    ("Apps", "element", "Element"),
    ("Apps", "vivaldi", "Vivaldi"),
    ("Apps", "gitlab", "GitLab"),

    ("Crypto", "crypto-bitcoin", "Bitcoin"),
    ("Crypto", "crypto-ethereum", "Ethereum"),
    ("Crypto", "crypto-tether", "Tether"),
    ("Crypto", "crypto-solana", "Solana"),
    ("Crypto", "crypto-xrp", "XRP"),
    ("Crypto", "crypto-cardano", "Cardano"),
    ("Crypto", "crypto-dogecoin", "Dogecoin"),
    ("Crypto", "crypto-chainlink", "Chainlink"),
    ("Crypto", "crypto-polkadot", "Polkadot"),
    ("Crypto", "crypto-polygon", "Polygon"),
    ("Crypto", "crypto-litecoin", "Litecoin"),
    ("Crypto", "crypto-monero", "Monero"),
    ("Crypto", "crypto-bitcoincash", "Bitcoin Cash"),
    ("Crypto", "bitcoin", "Bitcoin"),
    ("Crypto", "wallet-open", "Wallet"),
    ("Crypto", "wallet-closed", "Wallet bloqueada"),
    ("Crypto", "bitcoin-qt", "Bitcoin Core"),
    ("Crypto", "ethereumwallet", "Ethereum Wallet"),
    ("Crypto", "litecoin-qt", "Litecoin Core"),
    ("Crypto", "org.bitcoincore.bitcoin-qt", "Bitcoin Core"),
    ("Crypto", "org.ethereum.Mist", "Ethereum Mist"),
    ("Crypto", "org.kde.plasma.bitcoinprice", "Bitcoin Price"),
    ("Crypto", "kwalletmanager", "KWallet"),
    ("Crypto", "kwalletmanager2", "KWallet Manager"),
    ("Crypto", "org.kde.kwalletmanager5", "KWallet Manager 5"),

    ("IA", "agent", "Agente"),
    ("IA", "applications-science", "Investigación"),
    ("IA", "openai", "OpenAI"),
    ("IA", "ollama", "Ollama"),
    ("IA", "gemini", "Gemini"),
    ("IA", "claude", "Claude"),
    ("IA", "copilot", "Copilot"),
    ("IA", "anythingllm", "Anything"),
    ("IA", "perplexity", "Perplexity"),
    ("IA", "assistant", "Asist."),
    ("IA", "devassistant", "DevAssist"),
    ("IA", "org.gnome.Prompt", "Prompt"),
    ("IA", "qprompt", "QPrompt"),

    ("Útiles", "user-trash", "Papelera"),
    ("Útiles", "backup", "Restaurar"),
    ("Útiles", "archive", "Archivo"),
    ("Útiles", "drive-harddisk", "Disco"),
    ("Útiles", "network-server", "Servidor"),
    ("Útiles", "computer", "PC"),
    ("Útiles", "network-wireless", "Wi-Fi"),
    ("Útiles", "applications-system", "Sistema"),
    ("Útiles", "preferences-system", "Ajustes"),
    ("Útiles", "lock", "Bloqueo"),
    ("Útiles", "bluetooth", "Bluetooth"),
    ("Útiles", "camera", "Cámara"),
    ("Útiles", "vlc", "VLC"),
    ("Útiles", "image-x-generic", "Imagen"),
    ("Útiles", "music", "Audio"),
    ("Útiles", "application-pdf", "PDF"),
    ("Útiles", "pika-backup", "Copia seg."),
    ("Útiles", "devcenterx-trading", "TradingView"),

    # Carpetas con usos concretos: nube, red, scripts, cámaras y dispositivos.
    ("Carpetas", "folder-camera", "Cámara"),
    ("Carpetas", "folder-cloud", "Nube"),
    ("Carpetas", "folder-git", "Git"),
    ("Carpetas", "folder-github", "GitHub"),
    ("Carpetas", "folder-images", "Imágenes"),
    ("Carpetas", "folder-mail", "Correo"),
    ("Carpetas", "folder-network", "Red"),
    ("Carpetas", "folder-remote", "Remoto"),
    ("Carpetas", "folder-script", "Scripts"),
    ("Carpetas", "folder-sound", "Sonido"),
    ("Carpetas", "folder-sync", "Sincronización"),
    ("Carpetas", "folder-templates", "Plantillas"),
    ("Carpetas", "folder-videos", "Vídeos"),
    ("Carpetas", "folder-wifi", "Wi-Fi"),
    ("Carpetas", "folder-books", "Biblioteca"),
    ("Carpetas", "folder-android", "Android"),
    ("Carpetas", "folder-copy", "Copias"),
    ("Carpetas", "folder-download", "Descargas"),
    ("Carpetas", "folder-desktop", "Escritorio"),
    ("Carpetas", "folder-bookmark", "Marcador"),
    ("Carpetas", "folder-bookmarks", "Marcadores"),
    ("Carpetas", "folder-public-html", "HTML público"),
    ("Carpetas", "folder-open", "Carpeta abierta"),
    ("Carpetas", "folder-gdrive", "Google Drive"),
    ("Carpetas", "folder-nextcloud", "Nextcloud"),
    ("Carpetas", "folder-owncloud", "ownCloud"),
    ("Carpetas", "folder-steam", "Steam"),
    ("Carpetas", "folder-text", "Texto"),
    ("Carpetas", "folder-remote-ftp", "FTP remoto"),
    ("Carpetas", "folder-remote-nfs", "NFS remoto"),
    ("Carpetas", "folder-remote-smb", "SMB remoto"),
    ("Carpetas", "folder-remote-ssh", "SSH remoto"),
    ("Carpetas", "folder-saved-search", "Búsqueda guardada"),
    ("Carpetas", "folder-favorites", "Favoritos"),

    # Desarrollo y programación.
    ("Desarrollo", "applications-development", "Desarrollo"),
    ("Desarrollo", "text-x-python3", "Python 3"),
    ("Desarrollo", "code", "Código"),
    ("Desarrollo", "git", "Git"),
    ("Desarrollo", "gitkraken", "GitKraken"),
    ("Desarrollo", "shellscript", "Shell"),
    ("Desarrollo", "text-x-script", "Script"),
    ("Desarrollo", "package-development", "Paquetes"),
    ("Desarrollo", "system-file-manager", "Explorador"),
    ("Desarrollo", "code-context", "Código contextual"),
    ("Desarrollo", "QtProject-qtcreator", "Qt Creator"),
    ("Desarrollo", "QtProject-qtcreator-qt5", "Qt Creator Qt 5"),
    ("Desarrollo", "GitEye", "GitEye"),
    ("Desarrollo", "GitKraken", "GitKraken"),
    ("Desarrollo", "com.axosoft.GitKraken", "GitKraken"),
    ("Desarrollo", "4diac-ide", "4diac IDE"),
    ("Desarrollo", "application-java", "Java"),
    ("Desarrollo", "application-javascript", "JavaScript"),
    ("Desarrollo", "application-x-java-archive", "JAR"),
    ("Desarrollo", "text-x-python", "Archivo Python"),
    ("Desarrollo", "text-x-typescript", "TypeScript"),
    ("Desarrollo", "text-javascript", "JavaScript"),
    ("Desarrollo", "text-html", "HTML"),
    ("Desarrollo", "text-x-arduino", "Arduino"),
    ("Desarrollo", "org.eclipse.Javascript", "Eclipse JavaScript"),
    ("Desarrollo", "com.github.skylot.jadx", "JADX"),
    ("Desarrollo", "com.github.alecaddd.sequeler", "Sequeler"),
    ("Desarrollo", "com.github.git_cola.git-cola", "Git Cola"),

    # Diseño, audio, fotografía y vídeo.
    ("Multimedia", "kdenlive", "Kdenlive"),
    ("Multimedia", "audacity", "Audacity"),
    ("Multimedia", "krita", "Krita"),
    ("Multimedia", "photos", "Fotos"),
    ("Multimedia", "photo", "Fotografía"),
    ("Multimedia", "video-player", "Reproductor"),
    ("Multimedia", "microphone", "Micrófono"),
    ("Multimedia", "audio-input-microphone", "Entrada de audio"),
    ("Multimedia", "audio-speakers", "Altavoces"),
    ("Multimedia", "camera", "Cámara"),
    ("Multimedia", "youtube", "YouTube"),
    ("Multimedia", "Gnome-Photos", "GNOME Fotos"),
    ("Multimedia", "Blender", "Blender"),
    ("Multimedia", "audacity16", "Audacity clásico"),
    ("Multimedia", "audacity32", "Audacity"),
    ("Multimedia", "camera-video", "Cámara de vídeo"),
    ("Multimedia", "deepin-camera", "Deepin Cámara"),
    ("Multimedia", "openshot", "OpenShot"),
    ("Multimedia", "com.obsproject.Studio", "OBS Studio"),
    ("Multimedia", "applications-photography", "Fotografía"),
    ("Multimedia", "audio-recorder", "Grabadora de audio"),
    ("Multimedia", "photoqt", "PhotoQt"),
    ("Multimedia", "org.photoqt.PhotoQt", "PhotoQt"),

    # Protección, gestores de claves y cifrado.
    ("Seguridad", "org.keepassxc.KeePassXC-locked", "KeePassXC bloqueado"),
    ("Seguridad", "org.keepassxc.KeePassXC-unlocked", "KeePassXC abierto"),
    ("Seguridad", "org.cryptomator.Cryptomator", "Cryptomator"),
    ("Seguridad", "security-high", "Seguridad alta"),
    ("Seguridad", "security-medium", "Seguridad"),
    ("Seguridad", "nm-secure-lock", "Bloqueo seguro"),
    ("Seguridad", "preferences-system-firewall", "Firewall"),
    ("Seguridad", "pgp-keys", "Claves PGP"),
    ("Seguridad", "system-lock-screen", "Pantalla bloqueada"),
    ("Seguridad", "1password", "1Password"),
    ("Seguridad", "1password-panel-locked", "1Password bloqueado"),
    ("Seguridad", "BurpSuiteCommunity", "Burp Suite"),
    ("Seguridad", "cryptomator", "Cryptomator"),
    ("Seguridad", "application-pgp", "OpenPGP"),
    ("Seguridad", "application-pgp-encrypted", "PGP cifrado"),
    ("Seguridad", "application-pgp-keys", "Llaves PGP"),
    ("Seguridad", "application-pgp-signature", "Firma PGP"),
    ("Seguridad", "application-x-keepassxc", "KeePassXC"),
    ("Seguridad", "wireshark", "Wireshark"),

    # Redes sociales, servicios y conectividad.
    ("Redes", "whatsapp-desktop", "WhatsApp"),
    ("Redes", "telegram-desktop", "Telegram"),
    ("Redes", "network-wired", "Red cableada"),
    ("Redes", "nextcloud", "Nextcloud"),
    ("Redes", "web-google-drive", "Google Drive"),
    ("Redes", "web-browser", "Navegador web"),
    ("Redes", "network-server", "Servidor"),
    ("Redes", "web-amazon", "Amazon"),
    ("Redes", "com.protonvpn.www.proton-vpn-sign", "Proton VPN"),
    ("Redes", "com.github.micahflee.torbrowser-launcher", "Tor Browser"),
    ("Redes", "airvpn", "AirVPN"),
    ("Redes", "syncthing", "Syncthing"),
    ("Redes", "rclone-browser", "Rclone"),
    ("Redes", "Dropbox", "Dropbox"),
    ("Redes", "Nextcloud", "Nextcloud"),
    ("Redes", "GMail-mail.google.com", "Gmail"),
    ("Redes", "com.discordapp.Discord", "Discord"),
    ("Redes", "com.github.eneshecan.WhatsAppForLinux", "WhatsApp Desktop"),

    # Finanzas, wallets y análisis de mercados.
    ("Finanzas", "office-chart-line", "Gráfico de líneas"),
    ("Finanzas", "office-chart-bar", "Gráfico de barras"),
    ("Finanzas", "taxes-finances", "Finanzas"),
    ("Finanzas", "calculator", "Calculadora"),

    # Componentes, almacenamiento y dispositivos.
    ("Hardware", "cpu", "Procesador"),
    ("Hardware", "drive-optical", "Disco óptico"),
    ("Hardware", "usb", "USB"),
    ("Hardware", "media-flash", "Memoria flash"),
    ("Hardware", "monitor", "Monitor"),
    ("Hardware", "arduino-arduinoide", "Arduino IDE"),
    ("Hardware", "arduino-ide", "Arduino IDE"),
    ("Hardware", "arduino-icon-small", "Arduino"),
    ("Hardware", "computer-laptop", "Portátil"),
    ("Hardware", "bluetooth", "Bluetooth"),
    ("Hardware", "blueman", "Administrador Bluetooth"),
    ("Hardware", "cpu-frequency-indicator", "Frecuencia de CPU"),
    ("Hardware", "drive-harddisk-usb", "Disco USB"),
    ("Hardware", "drive-removable-media-usb", "Unidad USB extraíble"),

    # Aplicaciones disponibles adicionales.
    ("Apps", "chromium", "Chromium"),
    ("Apps", "org.mozilla.Firefox", "Firefox"),
    ("Apps", "vivaldi", "Vivaldi"),
    ("Apps", "libreoffice", "LibreOffice"),
    ("Apps", "obsidian", "Obsidian"),
    ("Apps", "org.gnome.Documents", "Documentos"),
    ("Apps", "org.gnome.ArchiveManager", "Gestor de archivos comprimidos"),
    ("Apps", "org.gnome.Games", "Juegos"),
    ("Apps", "org.kde.isoimagewriter", "ISO Image Writer"),
)


def _folder_icon_family_key(name):
    if name == "user-home":
        return "__user_home__"
    if name == "folder":
        return ""
    if not name.startswith("folder-"):
        return name
    remainder = name[7:]
    family = remainder.replace("_", "-")
    for color in FOLDER_ICON_COLOR_PREFIXES:
        if remainder == color:
            family = ""
            break
        matched = False
        for separator in ("-", "_"):
            prefix = color + separator
            if remainder.startswith(prefix):
                family = remainder[len(prefix):].replace("_", "-")
                matched = True
                break
        if matched:
            break
    aliases = {
        "downloads": "download",
        "images": "pictures",
        "google-drive": "gdrive",
    }
    for style in ("adwaita", "breeze", "yaru"):
        prefix = style + "-"
        if family.startswith(prefix):
            suffix = family[len(prefix):]
            return prefix + aliases.get(suffix, suffix)
    return aliases.get(family, family)


def _folder_icon_category(key):
    return _icon_category(key)


def _folder_icon_label(name):
    key = _folder_icon_family_key(name)
    if key in FOLDER_ICON_LABELS:
        return FOLDER_ICON_LABELS[key]
    for style in ("adwaita", "breeze", "yaru"):
        if key.startswith(style + "-"):
            rest = key[len(style) + 1:]
            label = FOLDER_ICON_LABELS.get(rest, rest.replace("-", " ").replace("_", " ").title())
            return style.capitalize() + " · " + label
    value = key.removesuffix("-symbolic").replace("-", " ").replace("_", " ").strip()
    return value[:1].upper() + value[1:] if value else "Carpeta"


def _folder_path_key(path):
    return os.path.normcase(os.path.realpath(os.path.abspath(os.path.expanduser(str(path)))))


def human_size(n):
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            if unit == "bytes":
                return f"{n} bytes" if n != 1 else "1 byte"
            return f"{n:.1f} {unit}".replace(".", ",").replace(",0 ", " ")
        n /= 1024.0
    return ""


def xdg_dirs():
    """Carpetas del usuario (Escritorio, Descargas…) según xdg-user-dirs."""
    out = {"desktop": HOME / "Escritorio", "download": HOME / "Descargas", "documents": HOME / "Documentos",
           "pictures": HOME / "Imágenes", "music": HOME / "Música", "videos": HOME / "Vídeos"}
    keys = {"DESKTOP": "desktop", "DOWNLOAD": "download", "DOCUMENTS": "documents",
            "PICTURES": "pictures", "MUSIC": "music", "VIDEOS": "videos"}
    try:
        for line in (CONFIG / "user-dirs.dirs").read_text().splitlines():
            m = re.match(r'XDG_(\w+)_DIR="(.*)"', line)
            if m and m.group(1) in keys:
                out[keys[m.group(1)]] = Path(m.group(2).replace("$HOME", str(HOME)))
    except OSError:
        pass
    return out


@lru_cache(maxsize=1024)
def _content_type_for_ext(ext):
    mime, _ = mimetypes.guess_type("archivo" + ext, strict=False)
    if mime:
        return Gio.content_type_from_mime_type(mime) or mime
    return "application/octet-stream"


def content_type(path, is_dir):
    if is_dir:
        return "inode/directory"
    # Primero usa la extensión (cacheada): evita que GIO inspeccione el
    # archivo en disco para cada elemento de carpetas grandes.
    ext = os.path.splitext(path)[1].lower()
    if ext:
        return _content_type_for_ext(ext)
    # Los archivos sin extensión (README, LICENSE, etc.) se detectan por contenido.
    return Gio.content_type_guess(path, None)[0] or "application/octet-stream"


@lru_cache(maxsize=512)
def icon_names(ctype):
    try:
        return tuple(Gio.content_type_get_icon(ctype).get_names())
    except Exception:
        return ("text-x-generic",)


@lru_cache(maxsize=512)
def content_description(ctype):
    try:
        return (Gio.content_type_get_description(ctype) or "Archivo").capitalize()
    except Exception:
        return "Archivo"


THUMB_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif", "image/bmp", "image/svg+xml", "image/avif",
               "image/x-icon", "image/vnd.microsoft.icon", "image/tiff")


def thumb_cache(path):
    """Miniatura ya generada por el sistema (videos, PDF…), si existe."""
    uri = Gio.File.new_for_path(path).get_uri()
    md5 = hashlib.md5(uri.encode()).hexdigest()
    for size in ("x-large", "large", "normal"):
        p = HOME / ".cache" / "thumbnails" / size / (md5 + ".png")
        if p.exists():
            return str(p)
    return ""


class _ImageLRUCache:
    """Caché de imágenes acotada y segura para peticiones desde varios hilos."""
    def __init__(self, capacity):
        self.capacity = max(1, int(capacity))
        self._items = OrderedDict()
        self._lock = threading.RLock()

    def get(self, key):
        with self._lock:
            image = self._items.get(key)
            if image is None:
                return None
            self._items.move_to_end(key)
            return image.copy()

    def put(self, key, image):
        if image is None or image.isNull():
            return
        with self._lock:
            self._items[key] = image.copy()
            self._items.move_to_end(key)
            while len(self._items) > self.capacity:
                self._items.popitem(last=False)


class IconProvider(QQuickImageProvider):
    """Resuelve iconos del tema, recursos de otros temas y variantes tintadas."""
    def __init__(self):
        super().__init__(QQuickImageProvider.ImageType.Image)
        self._cache = _ImageLRUCache(768)

    @staticmethod
    def _theme_icon(name):
        icon = QIcon.fromTheme(name)
        if not icon.isNull():
            return icon
        path = FOLDER_ICON_ASSET_PATHS.get(name)
        return QIcon(path) if path else QIcon()

    @staticmethod
    def _tinted_image(image, color_name):
        if image.isNull() or color_name not in FOLDER_ICON_COLORS:
            return image
        image = image.convertToFormat(QImage.Format.Format_ARGB32)
        painter = QPainter(image)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
        tint = QColor(FOLDER_ICON_COLORS[color_name][1])
        tint.setAlpha(112)
        painter.fillRect(image.rect(), tint)
        painter.end()
        return image

    def requestImage(self, name, requested):
        name = urllib.parse.unquote(name)
        size = requested if requested.width() > 0 else QSize(96, 96)
        size = QSize(max(16, min(512, size.width())), max(16, min(512, size.height())))
        key = (name, size.width(), size.height())
        cached = self._cache.get(key)
        if cached is not None:
            return cached, cached.size()

        for entry in name.split(","):
            if entry.startswith("devcenterx-tint|"):
                parts = entry.split("|", 2)
                if len(parts) == 3 and parts[1] in FOLDER_ICON_COLORS:
                    icon = self._theme_icon(parts[2])
                    if not icon.isNull():
                        image = icon.pixmap(size).toImage()
                        image = self._tinted_image(image, parts[1])
                        self._cache.put(key, image)
                        return image, image.size()
                continue

            if entry == "devcenterx-shell-script":
                icon = QIcon(str(HERE / "assets" / "shell-script.svg"))
            elif entry in ("devcenterx-mt5-source", "devcenterx-mt5-compiled"):
                asset = HERE / "assets" / (entry + ".svg")
                icon = QIcon(str(asset)) if asset.is_file() else QIcon()
            else:
                icon = self._theme_icon(entry)
            if not icon.isNull():
                image = icon.pixmap(size).toImage()
                self._cache.put(key, image)
                return image, image.size()

        image = QIcon.fromTheme("text-x-generic").pixmap(size).toImage()
        self._cache.put(key, image)
        return image, image.size()


class ThumbProvider(QQuickImageProvider):
    """image://thumb/<ruta> → miniatura de una imagen, reducida al leerla.

    Asíncrono a propósito: decodificar imágenes en el hilo de la ventana
    trababa la interfaz al refrescar carpetas durante una transferencia.
    """
    def __init__(self):
        super().__init__(QQuickImageProvider.ImageType.Image,
                         QQuickImageProvider.Flag.ForceAsynchronousImageLoading)
        self._cache = _ImageLRUCache(256)

    def requestImage(self, path, requested):
        path = urllib.parse.unquote(path)
        s = requested if requested.width() > 0 else QSize(320, 240)
        s = QSize(max(16, min(1024, s.width())), max(16, min(1024, s.height())))
        try:
            info = os.stat(path)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 64 * 1024 * 1024:
                return QImage(), QSize()
            key = (path, info.st_mtime_ns, info.st_size, s.width(), s.height())
        except OSError:
            return QImage(), QSize()
        cached = self._cache.get(key)
        if cached is not None:
            return cached, cached.size()
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        size = reader.size()
        if size.isValid() and size.width() > 0 and size.height() > 0:
            # Una miniatura nunca debe disparar una decodificación de cientos de MP.
            # El archivo original sigue pudiéndose abrir con su aplicación habitual.
            if (size.width() > 50000 or size.height() > 50000
                    or size.width() * size.height() > 48_000_000):
                return QImage(), QSize()
            # Se decodifica ya reducida; Qt no necesita retener el bitmap completo.
            reader.setScaledSize(size.scaled(s, Qt.AspectRatioMode.KeepAspectRatioByExpanding))
        img = reader.read()
        if img.isNull():
            return QImage(), QSize()
        self._cache.put(key, img)
        return img, img.size()


class Entry:
    """Un elemento de carpeta, ligero (__slots__, sin dict por archivo).

    Antes cada archivo era un dict en Python Y un objeto JS en QML
    (rawItems/items): 100.000 planos costaban >800 MB y cualquier acción
    que tocara la lista JS (ordenar, filtrar ocultos, seleccionar,
    copiar) bloqueaba la ventana de 0,3 a varios segundos. Ahora los
    datos viven solo aquí y QML pide delegados visibles y resúmenes.
    """
    __slots__ = ("name", "name_key", "path", "dir", "size", "mtime", "hidden",
                 "icon", "thumb", "desc", "type", "symlink", "broken", "origin")

    def __init__(self, name="", path="", dir=False, size=0, mtime=0, hidden=False,
                 icon="", thumb="", desc="", type="", symlink=False, broken=False,
                 origin=""):
        self.name = name
        self.name_key = name.casefold()
        self.path = path
        self.dir = dir
        self.size = size
        self.mtime = mtime
        self.hidden = hidden
        self.icon = icon
        self.thumb = thumb
        self.desc = desc
        self.type = type
        self.symlink = symlink
        self.broken = broken
        self.origin = origin

    @classmethod
    def from_dict(cls, d):
        if isinstance(d, cls):
            return d
        return cls(name=d.get("name", ""), path=d.get("path", ""),
                   dir=bool(d.get("dir")), size=d.get("size") or 0,
                   mtime=d.get("mtime") or 0, hidden=bool(d.get("hidden")),
                   icon=d.get("icon", ""), thumb=d.get("thumb", ""),
                   desc=d.get("desc", ""), type=d.get("type", ""),
                   symlink=bool(d.get("symlink")), broken=bool(d.get("broken")),
                   origin=d.get("origin", ""))

    def to_dict(self):
        return {"name": self.name, "nameKey": self.name_key, "path": self.path,
                "dir": self.dir, "symlink": self.symlink, "broken": self.broken,
                "size": self.size, "mtime": self.mtime, "type": self.type,
                "icon": self.icon, "thumb": self.thumb, "hidden": self.hidden,
                "desc": self.desc, "origin": self.origin}

    def get(self, key, default=None):
        # Compatibilidad con código que trataba las entradas como dict.
        if key == "nameKey":
            return self.name_key
        return getattr(self, key, default)


def _sort_entries(entries, sort_key, sort_asc):
    """Carpetas primero; dentro, la clave elegida. Sin envoltorios por
    elemento: partición + sorted con attrgetter (C) en vez de lambda con
    tuplas y _Reverse por comparación."""
    from operator import attrgetter
    dirs = [e for e in entries if e.dir]
    files = [e for e in entries if not e.dir]
    rev = not sort_asc
    for part in (dirs, files):
        if sort_key == "mtime":
            part.sort(key=attrgetter("name_key"))
            part.sort(key=attrgetter("mtime"), reverse=rev)
        elif sort_key == "size":
            part.sort(key=attrgetter("name_key"))
            part.sort(key=attrgetter("size"), reverse=rev)
        elif sort_key == "type":
            part.sort(key=attrgetter("name_key"), reverse=rev)
            part.sort(key=attrgetter("desc"), reverse=rev)
        else:
            part.sort(key=attrgetter("name_key"), reverse=rev)
    return dirs + files


class EntriesModel(QAbstractListModel):
    """Modelo de la vista de archivos y dueño de la selección.

    La vista solo pide delegados visibles; los lotes se insertan sin
    resetear; ordenar 100.000 se hace en un hilo y se aplica de una vez;
    mostrar/ocultar ocultos solo refiltra en Python (antes la lista JS
    se reordenaba con Intl.Collator y mostrar ocultos a 20.000 bloqueaba
    3,6 s; a 100.000 no terminaba). La selección es un set de rutas en
    Python: seleccionar/copiar/cortar 100.000 ya no construye objetos JS.
    """

    _ROLES = ("name", "path", "dir", "size", "mtime", "hidden", "icon",
              "thumb", "desc", "type", "symlink", "broken", "origin", "nameKey")
    _ROLE_IDS = {Qt.ItemDataRole.UserRole + i: key for i, key in enumerate(_ROLES)}
    _ROLE_ATTR = {Qt.ItemDataRole.UserRole + i: ("name_key" if key == "nameKey" else key)
                  for i, key in enumerate(_ROLES)}

    countChanged = pyqtSignal()
    selectionChanged = pyqtSignal()
    _sortReady = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._all = []
        self._view = []
        self._show_hidden = False
        self._sort_key = "name"
        self._sort_asc = True
        self._sorted = True
        self._generation = 0
        self._sel = set()
        self._sel_size = 0
        self._sel_folders = 0
        self._sel_version = 0
        self._sortReady.connect(self._apply_sorted)

    def roleNames(self):
        return {role: key.encode() for role, key in self._ROLE_IDS.items()}

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._view)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._view)):
            return None
        attr = self._ROLE_ATTR.get(role)
        if attr is None:
            return None
        return getattr(self._view[index.row()], attr)

    # -- selección --
    @property
    def sel_count(self):
        return len(self._sel)

    @property
    def sel_size(self):
        return self._sel_size

    @property
    def sel_version(self):
        return self._sel_version

    def _emit_selection(self):
        self._sel_version += 1
        self.selectionChanged.emit()

    def _set_selection(self, paths):
        """paths: set de rutas presentes en la vista (o subconjunto)."""
        if paths == self._sel:
            return
        self._sel = set(paths)
        size = 0
        folders = 0
        if self._sel:
            sel = self._sel
            for e in self._view:
                if e.path in sel:
                    size += e.size or 0
                    if e.dir:
                        folders += 1
        self._sel_size = size
        self._sel_folders = folders
        self._emit_selection()

    def clear_selection(self):
        if self._sel:
            self._sel = set()
            self._sel_size = 0
            self._sel_folders = 0
            self._emit_selection()

    def select_all(self):
        self._sel = {e.path for e in self._view}
        self._sel_size = sum(e.size or 0 for e in self._view)
        self._sel_folders = sum(1 for e in self._view if e.dir)
        self._emit_selection()

    def select_only(self, path):
        for i, e in enumerate(self._view):
            if e.path == path:
                self._sel = {path}
                self._sel_size = e.size or 0
                self._sel_folders = 1 if e.dir else 0
                self._emit_selection()
                return i
        return -1

    def click_select(self, index, mods, anchor):
        """Devuelve el nuevo ancla. mods: Qt.KeyboardModifiers como int."""
        if not (0 <= index < len(self._view)):
            return anchor
        shift = bool(mods & 0x02000000)
        ctrl = bool(mods & 0x04000000)
        if shift and 0 <= anchor < len(self._view):
            lo, hi = min(anchor, index), max(anchor, index)
            paths = {e.path for e in self._view[lo:hi + 1]}
            if ctrl:
                paths |= self._sel
            self._set_selection(paths)
            return anchor
        if ctrl:
            paths = set(self._sel)
            path = self._view[index].path
            if path in paths:
                paths.discard(path)
            else:
                paths.add(path)
            self._set_selection(paths)
            return index
        e = self._view[index]
        self._sel = {e.path}
        self._sel_size = e.size or 0
        self._sel_folders = 1 if e.dir else 0
        self._emit_selection()
        return index

    def set_band_selection(self, indices, additive, base_paths):
        paths = set(base_paths) if additive else set()
        view = self._view
        for i in indices:
            if 0 <= i < len(view):
                paths.add(view[i].path)
        if paths == self._sel:
            return
        # Tamaño sin escanear 100.000: solo las rutas del recuadro y la base.
        size = 0
        folders = 0
        seen = set()
        for i in indices:
            if 0 <= i < len(view):
                e = view[i]
                if e.path not in seen:
                    seen.add(e.path)
                    size += e.size or 0
                    if e.dir:
                        folders += 1
        if additive:
            # La base era la selección al empezar el recuadro.
            extra = paths - seen
            if extra:
                for e in view:
                    if e.path in extra:
                        size += e.size or 0
                        if e.dir:
                            folders += 1
        self._sel = paths
        self._sel_size = size
        self._sel_folders = folders
        self._emit_selection()

    def is_selected(self, path):
        return path in self._sel

    def selected_paths(self):
        if not self._sel:
            return []
        sel = self._sel
        return [e.path for e in self._view if e.path in sel]

    def selected_entries(self):
        if not self._sel:
            return []
        sel = self._sel
        return [e for e in self._view if e.path in sel]

    def selection_summary(self):
        count = len(self._sel)
        if not count:
            return {"count": 0, "size": 0, "folders": 0, "one": None,
                    "first": None, "typesText": "", "previewThumb": "",
                    "previewName": ""}
        sel = self._sel
        first = None
        preview = None
        types = set()
        for e in self._view:
            if e.path in sel:
                if first is None:
                    first = e
                if preview is None and e.thumb:
                    preview = e
                types.add(e.desc)
                if first is not None and preview is not None and len(types) > 1 and count > 1:
                    # basta para el resumen; no recorrer 100.000 por tipos
                    if count > 2000:
                        break
        return {"count": count, "size": self._sel_size,
                "folders": self._sel_folders,
                "one": first.to_dict() if count == 1 and first else None,
                "first": first.to_dict() if first else None,
                "typesText": next(iter(types)) if len(types) == 1 else "Varios tipos",
                "previewThumb": preview.thumb if preview else "",
                "previewName": preview.name if preview else ""}

    def entry_at(self, index):
        if 0 <= index < len(self._view):
            return self._view[index]
        return None

    def index_of_path(self, path):
        for i, e in enumerate(self._view):
            if e.path == path:
                return i
        return -1

    # -- mutaciones (siempre en el hilo de la ventana) --
    def clear(self):
        self._generation += 1
        self._sorted = True
        had_sel = bool(self._sel)
        self._sel = set()
        self._sel_size = 0
        self._sel_folders = 0
        if self._view:
            self.beginResetModel()
            self._all = []
            self._view = []
            self.endResetModel()
        else:
            self._all = []
        self.countChanged.emit()
        if had_sel:
            self._emit_selection()

    def append(self, entries):
        entries = [Entry.from_dict(e) for e in entries]
        if not entries:
            return
        # Invalida una ordenación en hilo pendiente: su foto no incluye
        # estos elementos y al aplicarla se perderían.
        self._generation += 1
        self._all.extend(entries)
        self._sorted = False
        visible = [e for e in entries if self._show_hidden or not e.hidden]
        if visible:
            first = len(self._view)
            self.beginInsertRows(QModelIndex(), first, first + len(visible) - 1)
            self._view.extend(visible)
            self.endInsertRows()
            self.countChanged.emit()

    def set_entries(self, entries, sort_key="name", sort_asc=True, show_hidden=False):
        self._generation += 1
        self._all = [Entry.from_dict(e) for e in entries]
        self._show_hidden = bool(show_hidden)
        self._sort_key = sort_key
        self._sort_asc = bool(sort_asc)
        self.clear_selection()
        self._request_sort()

    def refresh(self, sort_key="name", sort_asc=True, show_hidden=False):
        sort_changed = (sort_key != self._sort_key or bool(sort_asc) != self._sort_asc
                        or not self._sorted)
        self._show_hidden = bool(show_hidden)
        self._sort_key = sort_key
        self._sort_asc = bool(sort_asc)
        if sort_changed:
            self._request_sort()
        else:
            # Solo cambió mostrar ocultos: refiltrar, sin reordenar.
            self._generation += 1
            self._rebuild_view()

    def finish_loading(self, sort_key="name", sort_asc=True, show_hidden=False):
        self._show_hidden = bool(show_hidden)
        self._sort_key = sort_key
        self._sort_asc = bool(sort_asc)
        self._request_sort()

    def _request_sort(self):
        self._generation += 1
        generation = self._generation
        entries = self._all
        if len(entries) <= 4000:
            self._all = _sort_entries(list(entries), self._sort_key, self._sort_asc)
            self._sorted = True
            self._rebuild_view()
            return
        # Ordenar en un hilo: la ventana sigue respondiendo y el resultado
        # se aplica de una vez. Si llega otra ordenación/carpeta, se descarta.
        self._sorted = False
        sort_key, sort_asc = self._sort_key, self._sort_asc
        snapshot = list(entries)

        def work():
            ordered = _sort_entries(snapshot, sort_key, sort_asc)
            self._sortReady.emit((generation, ordered))

        threading.Thread(target=work, daemon=True, name="DevCenterX-sort").start()
        # Mientras tanto la vista muestra el orden de lectura ya cargado.
        self._rebuild_view()

    def _apply_sorted(self, payload):
        generation, ordered = payload
        if generation != self._generation:
            return
        self._all = ordered
        self._sorted = True
        self._rebuild_view()

    def _rebuild_view(self):
        view = [e for e in self._all if self._show_hidden or not e.hidden]
        self.beginResetModel()
        self._view = view
        self.endResetModel()
        self.countChanged.emit()
        if self._sel:
            visible = {e.path for e in view}
            keep = self._sel & visible
            if keep != self._sel:
                self._set_selection(keep)
            else:
                # La selección sigue; avisar para refrescar detalles/estado.
                self._emit_selection()

    def remove_paths(self, paths):
        removed = set(paths or [])
        if not removed:
            return
        self._generation += 1
        self._all = [e for e in self._all if e.path not in removed]
        self.beginResetModel()
        self._view = [e for e in self._view if e.path not in removed]
        self.endResetModel()
        self.countChanged.emit()
        if self._sel & removed:
            self._set_selection(self._sel - removed)

    def signature(self):
        return {e.path: (e.size, e.mtime) for e in self._all}


def _entry_sort_key(entry, sort_key, sort_asc):
    # Compatibilidad: ya no se usa para ordenar la vista (ver _sort_entries).
    e = Entry.from_dict(entry)
    primary = {"mtime": e.mtime, "size": e.size, "type": e.desc}.get(sort_key, e.name_key)
    return (0 if e.dir else 1, primary, e.name_key)


class Files(QObject):
    _VERIFY_COPY_BYTES = 128 * 1024 * 1024  # SHA-256 de verificación en copias grandes
    colorsChanged = pyqtSignal()
    prefsChanged = pyqtSignal()
    # Señales por preferencia: guardar el uso de carpetas (folderUsage) no
    # debe reordenar ni resetear la vista de 100.000 elementos.
    prefViewChanged = pyqtSignal()
    prefIconSizeChanged = pyqtSignal()
    prefShowHiddenChanged = pyqtSignal()
    prefSortChanged = pyqtSignal()
    prefDetailsChanged = pyqtSignal()
    folderIconsVersionChanged = pyqtSignal()
    drivesChanged = pyqtSignal()
    _drivesRefreshRequested = pyqtSignal()
    _mtpVolumeChanged = pyqtSignal()
    dirChanged = pyqtSignal(str)
    jobsChanged = pyqtSignal()
    jobFinished = pyqtSignal(str, str)          # título, error ("" si salió bien)
    itemsRemoved = pyqtSignal("QVariant")          # rutas que ya desaparecieron de la vista
    searchResults = pyqtSignal(int, int, bool)  # token, total, terminado (sin objetos JS)
    entriesCountChanged = pyqtSignal()
    selectionChanged = pyqtSignal()
    clipboardChanged = pyqtSignal()
    toast = pyqtSignal(str)
    mountFinished = pyqtSignal(str, str, str)  # dispositivo, punto de montaje, error
    driveResetFinished = pyqtSignal(str, str)
    driveRenameFinished = pyqtSignal(str, str)
    driveCheckFinished = pyqtSignal(str, str)
    vaultsChanged = pyqtSignal()
    vaultBusyChanged = pyqtSignal()
    vaultMessageChanged = pyqtSignal()
    _vaultOperationFinished = pyqtSignal(bool, str)
    _vaultProgress = pyqtSignal(str)
    _mountCompleted = pyqtSignal(str, str, str)
    placesChanged = pyqtSignal()
    directoryLoaded = pyqtSignal(int, str, str)  # token, ruta, error (los datos van al modelo)
    directoryBatch = pyqtSignal(int, str, int, bool)  # token, ruta, total leído, invalidar
    # desde los hilos de fondo se avisa con señales (Qt las pasa al hilo de la ventana)
    _jobEnded = pyqtSignal(str, str, str)  # id, título, error
    _drivesRefreshFinished = pyqtSignal(object)
    folderIconBatch = pyqtSignal(int, int, "QVariant", int)  # request id, offset, batch, total
    folderSizeReady = pyqtSignal(str, str)  # ruta, tamaño total legible
    _folderSizeFinished = pyqtSignal(int, str, str)  # generación, ruta, resultado
    storageProgress = pyqtSignal(int, int, int, str)  # token, archivos, carpetas, fase
    storageUpdate = pyqtSignal(int, object)  # token, informe parcial en vivo
    storageFinished = pyqtSignal(int, object)  # token, informe final
    privilegedChanged = pyqtSignal()
    _privilegedAuthFinished = pyqtSignal(bool, str)
    debInfoReady = pyqtSignal(str, "QVariant", str)  # ruta, metadatos y plan APT, error
    debInstallProgress = pyqtSignal(str)
    debInstallFinished = pyqtSignal(str, "QVariant", str)  # ruta, resultado, error
    checksumReady = pyqtSignal(str, str, str)  # ruta, sha256, error
    failedTransferChanged = pyqtSignal()
    _clearClipboardIfMatches = pyqtSignal("QVariant")
    _modelBatch = pyqtSignal(object)
    _modelFinish = pyqtSignal()
    _modelReplace = pyqtSignal(object)
    _modelReplaceIfChanged = pyqtSignal(object)
    _clipboardReady = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self._colors, self._serp = {}, False
        self._prefs = _load_prefs_file()
        self._undo_stack = []
        self._undo_lock = threading.RLock()
        self._folder_icon_options = None
        self._folder_icon_records = None
        self._folder_icon_records_lock = threading.Lock()
        self._folder_icon_request_lock = threading.Lock()
        self._folder_icon_request_generation = 0
        # Los permisos elevados nunca se guardan entre sesiones. La visibilidad de
        # archivos ocultos se reinicia de forma independiente a la autorización.
        self._prefs["showHidden"] = False
        self._privileged_process = None
        self._privileged_lock = threading.RLock()
        self._privileged_ready = False
        self._privileged_busy = False
        self._privileged_open_copies = set()
        self._deb_install_busy = False
        self._deb_install_state_lock = threading.RLock()
        self._privilegedAuthFinished.connect(self._privileged_auth_end)
        app = QGuiApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._shutdown_privileged)
        self._drives = []
        self._mounting = set()
        self._drive_resetting = set()
        self._drive_checking = set()
        self._quick_cache = {}
        self._quick_cache_lock = threading.RLock()
        self._quick_prefetch_generation = 0
        self._quick_refreshing = set()
        self._quick_refresh_timer = QTimer(self, singleShot=True, interval=900,
                                           timeout=self._refresh_quick_cache)
        self._quick_usage_timer = QTimer(self, singleShot=True, interval=1400,
                                         timeout=self._persist_folder_usage)
        app = QGuiApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._persist_folder_usage)
        self._auto_mount_attempted = set()
        self._auto_mount_queue = []
        self._auto_mount_current = ""
        self._places = self._build_places()
        self._list_seq = 0
        self._jobs = {}
        self._jobs_lock = threading.RLock()
        # Modo normal: hasta dos operaciones simultáneas (más solo se pelean por
        # el mismo disco y traban la ventana). Modo rápido: evita
        # este semáforo y deja que todas las operaciones arranquen sin cola.
        self._io_job_slots = threading.BoundedSemaphore(2)
        self._job_seq = 0
        self._name_reservations = set()
        self._name_reservations_lock = threading.RLock()
        self._drives_refresh_lock = threading.Lock()
        self._drives_refreshing = False
        self._drives_refresh_pending = False
        self._drivesRefreshRequested.connect(self._refresh_drives)
        self._mtpVolumeChanged.connect(self._schedule_mtp_refresh)
        self._volume_monitor = Gio.VolumeMonitor.get()
        self._mtp_devices = []
        self._mtp_refresh_timer = QTimer(self, singleShot=True, interval=450,
                                         timeout=self._request_drives_refresh)
        for event_name in ("volume-added", "volume-removed", "volume-changed",
                           "mount-added", "mount-removed", "mount-changed"):
            try:
                self._volume_monitor.connect(event_name, self._on_mtp_volume_event)
            except (TypeError, RuntimeError):
                pass
        self._vault_manager = VaultManager(
            STATE / "vaults.json", DATA / "devcenterx-files", HOME, STATE
        )
        self._vault_busy = False
        self._vault_message = self._vault_manager.recovery_message
        self._vaultOperationFinished.connect(self._vault_operation_done)
        self._vaultProgress.connect(self._vault_progress_changed)
        if app is not None:
            app.aboutToQuit.connect(self._lock_vaults_on_exit)
        self._search_token = 0
        self._folder_size_generation = 0
        self._folder_size_lock = threading.Lock()
        self._storage_scan_lock = threading.Lock()
        self._storage_scan_generation = 0
        self._storage_scan_cancel = threading.Event()
        self._storage_hash_cache = OrderedDict()
        self._storage_hash_lock = threading.RLock()
        self._storage_hash_cache_limit = 8192
        if self._prefs.get("quickMode", False):
            self._load_storage_hash_cache()
        self._folderSizeFinished.connect(self._folder_size_finished)
        self._cut = False
        self._watch_suppression_lock = threading.RLock()
        self._suppressed_watch_dirs = set()
        self.watcher = QFileSystemWatcher(self)
        self.watcher.directoryChanged.connect(lambda p: self._debounce_dir(p))
        self._dir_timer = QTimer(self, singleShot=True, interval=700, timeout=self._emit_dir)
        self._pending_dir = ""
        self._load_theme()
        QTimer(self, interval=8000, timeout=self._load_theme).start()
        self._request_drives_refresh()
        QTimer(self, interval=12000, timeout=self._request_drives_refresh).start()
        if self._prefs.get("quickMode", False):
            # Primero se deja pintar la ventana; la precarga intensiva empieza después.
            QTimer.singleShot(1100, self._refresh_quick_cache)
        self._job_timer = QTimer(self, interval=500, timeout=self._tick_jobs)
        self._last_failed_transfer = None
        self._cut_paths_cache = []
        self._cut_set = set()
        self._clipboard_version = 0
        self._own_clipboard = False
        self._own_clipboard_paths = None
        self._clipboard_generation = 0
        self._folder_icons_version = 0
        self._entries_model = EntriesModel(self)
        self._modelBatch.connect(self._model_append)
        self._modelFinish.connect(self._model_finish)
        self._modelReplace.connect(self._model_replace)
        self._modelReplaceIfChanged.connect(self._model_replace_if_changed)
        self._clearClipboardIfMatches.connect(self._clear_clipboard_if_matches)
        self._entries_model.countChanged.connect(self.entriesCountChanged.emit)
        self._entries_model.selectionChanged.connect(self.selectionChanged.emit)
        self.itemsRemoved.connect(
            lambda paths: self._entries_model.remove_paths(list(paths or [])))
        self._clipboardReady.connect(self._apply_clipboard)
        QGuiApplication.clipboard().dataChanged.connect(self._clipboard_changed)
        self._clipboard_changed()
        self._jobEnded.connect(self._job_end)
        self._drivesRefreshFinished.connect(self._apply_drives_refresh)
        self._mountCompleted.connect(self._mount_end)
        threading.Thread(target=self._count_places, daemon=True, name="DevCenterX-place-count").start()

    # ------------------------------------------------------------------ tema
    def _load_theme(self):
        try:
            c = json.loads(_read_text_limited(STATE / "colors.json", 256 * 1024))
            if not isinstance(c, dict):
                c = {}
        except (OSError, ValueError, TypeError):
            c = {}
        try:
            settings = json.loads(_read_text_limited(CONFIG / "devcenterx-files" / "settings.json", 256 * 1024))
            ui = settings.get("ui", {}) if isinstance(settings, dict) else {}
            serp = isinstance(ui, dict) and ui.get("shell") == "serpantium"
        except (OSError, ValueError, TypeError, AttributeError):
            serp = False
        shell_override = os.environ.get("DEVCENTERX_FILES_SHELL")
        if shell_override:
            serp = shell_override == "serpantium"
        if c != self._colors or serp != self._serp:
            self._colors, self._serp = c, serp
            self.colorsChanged.emit()

    @pyqtProperty("QVariant", notify=colorsChanged)
    def colors(self):
        return self._colors

    @pyqtProperty(bool, notify=colorsChanged)
    def serp(self):
        return self._serp

    # ------------------------------------------------------------------ preferencias
    @pyqtProperty("QVariant", notify=prefsChanged)
    def prefs(self):
        return self._prefs

    @pyqtProperty(QObject, constant=True)
    def entriesModel(self):
        return self._entries_model

    def _model_append(self, entries):
        self._entries_model._show_hidden = bool(self._prefs.get("showHidden"))
        self._entries_model.append(list(entries or []))

    def _model_finish(self):
        self._entries_model.finish_loading(self._prefs.get("sortKey") or "name",
                                           self._prefs.get("sortAsc") is not False,
                                           bool(self._prefs.get("showHidden")))

    def _model_replace(self, entries):
        self._entries_model.set_entries(list(entries or []),
                                        self._prefs.get("sortKey") or "name",
                                        self._prefs.get("sortAsc") is not False,
                                        bool(self._prefs.get("showHidden")))

    def _model_replace_if_changed(self, entries):
        entries = list(entries or [])
        current = self._entries_model.signature()
        new = {e.path: (e.size, e.mtime) for e in (Entry.from_dict(x) for x in entries)}
        if current != new:
            self._model_replace(entries)

    @pyqtSlot()
    def clearEntriesModel(self):
        self._entries_model.clear()

    @pyqtSlot()
    def refreshEntriesModel(self):
        self._entries_model.refresh(self._prefs.get("sortKey") or "name",
                                    self._prefs.get("sortAsc") is not False,
                                    bool(self._prefs.get("showHidden")))

    @pyqtSlot(str)
    def loadSpecial(self, kind):
        """Papelera/recientes/favoritos sin pasar listas por JS; la
        Papelera puede tener decenas de miles: se lee en un hilo."""
        if kind == "recent":
            self._model_replace(self._recent_entries())
            return
        if kind == "favorites":
            entries = [self._entry_obj(p) for p in (self._prefs.get("favorites") or [])
                       if not self._is_vault_path(p)]
            self._model_replace([e for e in entries if e.mtime > 0])
            return
        if kind == "trash":
            self._entries_model.clear()
            self._list_seq += 1
            token = self._list_seq
            def work():
                entries = self._trash_entries()
                # Si el usuario ya navegó a otra carpeta, no pisar su vista.
                if token == self._list_seq:
                    self._modelReplace.emit(entries)
            threading.Thread(target=work, daemon=True, name="DevCenterX-trash-list").start()

    # -- selección (en Python; QML solo pide resúmenes) --
    @pyqtProperty(int, notify=entriesCountChanged)
    def entriesCount(self):
        return self._entries_model.rowCount()

    @pyqtProperty(int, notify=selectionChanged)
    def selCount(self):
        return self._entries_model.sel_count

    @pyqtProperty(float, notify=selectionChanged)
    def selSize(self):
        return float(self._entries_model.sel_size)

    @pyqtProperty(int, notify=selectionChanged)
    def selVersion(self):
        return self._entries_model.sel_version

    @pyqtProperty(int, notify=clipboardChanged)
    def clipboardVersion(self):
        return self._clipboard_version

    @pyqtSlot(str, result=bool)
    def isSelected(self, path):
        return self._entries_model.is_selected(path)

    @pyqtSlot(str, result=bool)
    def isCut(self, path):
        return path in self._cut_set

    @pyqtSlot()
    def selectAllEntries(self):
        self._entries_model.select_all()

    @pyqtSlot()
    def clearSelection(self):
        self._entries_model.clear_selection()

    @pyqtSlot(str, result=int)
    def selectOnlyPath(self, path):
        return self._entries_model.select_only(path)

    @pyqtSlot(int, int, int, result=int)
    def clickSelectEntry(self, index, mods, anchor):
        return self._entries_model.click_select(index, mods, anchor)

    @pyqtSlot("QVariant", bool, "QVariant")
    def setBandSelection(self, indices, additive, base_paths):
        indices = indices.toVariant() if hasattr(indices, "toVariant") else indices
        base_paths = base_paths.toVariant() if hasattr(base_paths, "toVariant") else base_paths
        self._entries_model.set_band_selection(
            [int(i) for i in (indices or [])], bool(additive),
            [str(p) for p in (base_paths or [])])

    @pyqtSlot(result="QVariant")
    def selectedPathsList(self):
        return self._entries_model.selected_paths()

    @pyqtSlot(result="QVariant")
    def selectionSummary(self):
        return self._entries_model.selection_summary()

    @pyqtSlot(int, result="QVariant")
    def entryAt(self, index):
        e = self._entries_model.entry_at(index)
        return e.to_dict() if e else None

    @pyqtSlot(str, result=int)
    def indexOfPath(self, path):
        return self._entries_model.index_of_path(path)

    @pyqtSlot(str, result="QVariant")
    def entryForPath(self, path):
        i = self._entries_model.index_of_path(path)
        e = self._entries_model.entry_at(i) if i >= 0 else None
        return e.to_dict() if e else None

    # Acciones sobre la selección sin convertir 100.000 rutas a JS y vuelta.
    @pyqtSlot(bool)
    def copySelection(self, cut):
        paths = self._entries_model.selected_paths()
        if paths:
            self.setClipboard(paths, bool(cut))

    @pyqtSlot()
    def trashSelection(self):
        paths = self._entries_model.selected_paths()
        if paths:
            self.trash(paths)

    @pyqtSlot()
    def restoreSelection(self):
        paths = self._entries_model.selected_paths()
        if paths:
            self.restore(paths)

    @pyqtSlot()
    def deleteSelectionForever(self):
        paths = self._entries_model.selected_paths()
        if paths:
            self.deleteForever(paths)

    @pyqtSlot(str)
    def compressSelection(self, dest):
        paths = self._entries_model.selected_paths()
        if paths:
            self.compress(paths, dest)

    @pyqtSlot()
    def openSelectionFiles(self):
        paths = [e.path for e in self._entries_model.selected_entries() if not e.dir]
        if paths:
            self.open(paths)

    @pyqtSlot(str, bool)
    def openSelectionWith(self, app_id, always):
        paths = self._entries_model.selected_paths()
        if paths:
            self.openWith(app_id, paths, bool(always))

    @pyqtSlot()
    def copySelectionPaths(self):
        paths = self._entries_model.selected_paths()
        if not paths:
            return
        text = "\n".join('"' + p.replace('"', '\\"') + '"' for p in paths)
        self.copyText(text)
        self.toast.emit("Ruta copiada" if len(paths) == 1 else f"{len(paths)} rutas copiadas")

    @pyqtProperty(str, notify=prefViewChanged)
    def prefView(self):
        return str(self._prefs.get("view") or "grid")

    @pyqtProperty(float, notify=prefIconSizeChanged)
    def prefIconSize(self):
        return float(self._prefs.get("iconSize") or 1.0)

    @pyqtProperty(bool, notify=prefShowHiddenChanged)
    def prefShowHidden(self):
        return bool(self._prefs.get("showHidden"))

    @pyqtProperty(str, notify=prefSortChanged)
    def prefSortKey(self):
        return str(self._prefs.get("sortKey") or "name")

    @pyqtProperty(bool, notify=prefSortChanged)
    def prefSortAsc(self):
        return self._prefs.get("sortAsc") is not False

    @pyqtProperty(bool, notify=prefDetailsChanged)
    def prefDetails(self):
        return self._prefs.get("details") is not False

    @pyqtProperty(int, notify=folderIconsVersionChanged)
    def folderIconsVersion(self):
        return self._folder_icons_version

    @pyqtProperty(bool, notify=privilegedChanged)
    def privilegedReady(self):
        return bool(self._privileged_ready)

    @pyqtProperty(bool, notify=privilegedChanged)
    def privilegedBusy(self):
        return bool(self._privileged_busy)

    @pyqtSlot(bool)
    def setShowHidden(self, enabled):
        """La visibilidad de ocultos es una preferencia visual, nunca una elevación."""
        self.setPref("showHidden", bool(enabled))

    @pyqtSlot()
    def requestPrivilegedAccess(self):
        """Solicita autorización explícita para operaciones sobre rutas protegidas."""
        if self._privileged_ready:
            self.toast.emit("El acceso protegido ya está activo")
            return
        if self._privileged_busy:
            return
        self._privileged_busy = True
        self.privilegedChanged.emit()
        threading.Thread(target=self._start_privileged_session, daemon=True,
                         name="DevCenterX-privileged-auth").start()

    @pyqtSlot()
    def closePrivilegedAccess(self):
        """Cierra el canal root y elimina las copias temporales que abrió."""
        if self._privileged_busy:
            self.toast.emit("Espera a que termine la autorización")
            return
        if not self._privileged_ready:
            self.toast.emit("No hay una sesión de acceso protegido activa")
            return
        cleanup_ok = self._shutdown_privileged()
        self.privilegedChanged.emit()
        if cleanup_ok:
            self.toast.emit("Acceso protegido cerrado; limpieza temporal confirmada")
        else:
            self.toast.emit("Acceso protegido cerrado, pero no pude confirmar la limpieza de todas las copias temporales")

    def _start_privileged_session(self):
        """Pide autorización gráfica una vez y conserva el canal solo mientras vive la app."""
        process = None
        error = ""
        try:
            helper = "/usr/local/libexec/devcenterx-files-privileged-helper"
            if not os.path.isfile(helper) or not os.access(helper, os.X_OK):
                raise RuntimeError("No está instalado el auxiliar seguro de permisos")
            process = subprocess.Popen(
                ["pkexec", "/usr/bin/python3", "-u", helper],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", bufsize=1, start_new_session=True
            )
            process.stdin.write(json.dumps({"op": "ping"}) + "\n")
            process.stdin.flush()
            line = process.stdout.readline()
            if not line:
                try:
                    details = process.stderr.read(2048).strip()
                except OSError:
                    details = ""
                raise RuntimeError(details or "Se canceló la autorización o no se pudo iniciar el auxiliar")
            response = json.loads(line)
            if not response.get("ok") or int(response.get("uid", -1)) != 0:
                raise RuntimeError(response.get("error", "El auxiliar no obtuvo permisos de administrador"))
            with self._privileged_lock:
                self._privileged_process = process
            self._privilegedAuthFinished.emit(True, "")
            return
        except Exception as exc:
            error = str(exc) or type(exc).__name__
        if process is not None:
            try:
                process.terminate()
                process.wait(timeout=1)
            except Exception:
                try:
                    process.kill()
                except OSError:
                    pass
        self._privilegedAuthFinished.emit(False, error)

    def _privileged_auth_end(self, ok, error):
        self._privileged_busy = False
        if ok:
            self._privileged_ready = True
            self.toast.emit("Acceso protegido activado para esta sesión")
        else:
            self.toast.emit("No se activó el acceso protegido: " + (error or "autorización cancelada"))
        self.privilegedChanged.emit()

    def _privileged_request(self, payload):
        """Canal JSON serializado hacia el auxiliar root; solo se invoca desde workers."""
        with self._privileged_lock:
            process = self._privileged_process
            if not self._privileged_ready or process is None or process.poll() is not None:
                self._privileged_ready = False
                raise PermissionError("La autorización de archivos protegidos ya no está activa")
            process.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            process.stdin.flush()
            while True:
                line = process.stdout.readline()
                if not line:
                    self._privileged_ready = False
                    raise PermissionError("Se perdió la sesión de acceso protegido")
                response = json.loads(line)
                if response.get("event") == "progress":
                    if payload.get("op") == "deb_install":
                        self.debInstallProgress.emit(str(response.get("text", ""))[:4000])
                    continue
                break
            if not response.get("ok"):
                kind = response.get("type", "OSError")
                message = response.get("error", "No se pudo completar la operación protegida")
                if kind == "PermissionError":
                    raise PermissionError(message)
                if kind == "FileNotFoundError":
                    raise FileNotFoundError(message)
                if kind == "FileExistsError":
                    raise FileExistsError(message)
                if kind == "NotADirectoryError":
                    raise NotADirectoryError(message)
                if kind == "ValueError":
                    raise ValueError(message)
                if kind == "RuntimeError":
                    raise RuntimeError(message)
                raise OSError(message)
            if payload.get("op") == "open_copy":
                copied_path = response.get("path")
                if isinstance(copied_path, str) and os.path.isabs(copied_path):
                    self._privileged_open_copies.add(copied_path)
            return response

    def _shutdown_privileged(self):
        """Limpia las copias elevadas y revoca el canal antes de cerrar la app."""
        cleanup_ok = True
        with self._privileged_lock:
            process = self._privileged_process
            self._privileged_process = None
            self._privileged_ready = False
            copies = tuple(self._privileged_open_copies)
            if process is None:
                self._privileged_open_copies.clear()
                return not copies
            if process.poll() is None:
                for copied_path in copies:
                    try:
                        process.stdin.write(json.dumps({"op": "cleanup_open_copy", "path": copied_path}) + chr(10))
                        process.stdin.flush()
                        line = process.stdout.readline()
                        if not line:
                            cleanup_ok = False
                            break
                        response = json.loads(line)
                        if not response.get("ok"):
                            cleanup_ok = False
                    except Exception:
                        cleanup_ok = False
                        break
            elif copies:
                cleanup_ok = False
            self._privileged_open_copies.clear()
            try:
                if process.poll() is None:
                    process.stdin.write(json.dumps({"op": "shutdown"}) + chr(10))
                    process.stdin.flush()
            except Exception:
                pass
        try:
            process.wait(timeout=1)
        except Exception:
            try:
                process.terminate()
                process.wait(timeout=1)
            except Exception:
                try:
                    process.kill()
                except OSError:
                    pass
        return cleanup_ok

    @pyqtSlot(str, "QVariant")
    def setPref(self, key, value):
        if key not in DEFAULT_PREFS:
            self.toast.emit("No se reconoció esa preferencia")
            return
        if hasattr(value, "toVariant"):
            value = value.toVariant()
        if key == "view" and value not in ("grid", "list"):
            return
        if key == "sortKey" and value not in ("name", "mtime", "size", "type"):
            return
        if key == "iconSize":
            try:
                value = max(0.6, min(1.6, float(value)))
            except (TypeError, ValueError):
                return
        if key in ("showHidden", "sortAsc", "details", "quickMode", "autoMountDrives", "productiveMode") and not isinstance(value, bool):
            return
        if key in ("favorites", "hiddenPlaces", "quickAccess", "quickAccessOrder"):
            if not isinstance(value, (list, tuple)) or not all(isinstance(p, str) for p in value):
                return
            value = list(dict.fromkeys(value))
        if key == "folderIcons" and not isinstance(value, dict):
            return
        if key == "folderUsage":
            if not isinstance(value, dict):
                return
            usage = {}
            for folder, count in value.items():
                if not isinstance(folder, str) or not os.path.isabs(folder) or type(count) is not int or count < 1:
                    continue
                usage[os.path.normpath(folder)] = min(count, 100000)
            value = dict(sorted(usage.items(), key=lambda item: item[1], reverse=True)[:24])

        # Otra ventana puede haber guardado preferencias: parte de disco para
        # no pisar sus cambios con una copia antigua en memoria.
        candidate = _load_prefs_file()
        candidate.update({k: self._prefs[k] for k in ("showHidden",) if k in self._prefs})
        candidate[key] = value
        temp_path = None
        try:
            PREFS.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_path = tempfile.mkstemp(prefix=".files-", suffix=".tmp", dir=str(PREFS.parent))
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(candidate, stream, indent=2, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_path, PREFS)
            temp_path = None
        except (OSError, TypeError, ValueError) as exc:
            self.toast.emit(f"No se pudo guardar la configuración: {getattr(exc, 'strerror', None) or exc}")
            return
        finally:
            if temp_path:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass

        self._prefs = candidate
        self.prefsChanged.emit()
        if key == "view":
            self.prefViewChanged.emit()
        elif key == "iconSize":
            self.prefIconSizeChanged.emit()
        elif key == "showHidden":
            self.prefShowHiddenChanged.emit()
        elif key in ("sortKey", "sortAsc"):
            self.prefSortChanged.emit()
        elif key == "details":
            self.prefDetailsChanged.emit()
        elif key == "folderIcons":
            self._folder_icons_version += 1
            self.folderIconsVersionChanged.emit()
        if key in ("hiddenPlaces", "quickAccess", "quickAccessOrder"):
            self.placesChanged.emit()
        if key in ("hiddenPlaces", "quickAccess", "quickAccessOrder", "favorites") and self._prefs.get("quickMode", False):
            self._quick_refresh_timer.start()
        if key == "quickMode":
            if value:
                self._load_storage_hash_cache()
                self._refresh_quick_cache()
            else:
                self._clear_quick_cache()
                self._clear_storage_hash_cache()
        elif key == "autoMountDrives":
            if value:
                self._queue_auto_mount_drives()
            else:
                self._auto_mount_queue.clear()

    def _is_vault_path(self, path):
        """Detecta rutas dentro de cualquier cofre registrado, incluso cuando está bloqueado."""
        try:
            candidate = os.path.abspath(os.path.expanduser(os.fspath(path)))
        except (TypeError, ValueError, OSError):
            return False
        manager = getattr(self, "_vault_manager", None)
        for record in getattr(manager, "_records", ()):
            mount = record.get("mount", "")
            if not isinstance(mount, str) or not mount:
                continue
            try:
                mount = os.path.abspath(os.path.expanduser(mount))
                if os.path.commonpath((mount, candidate)) == mount:
                    return True
            except (ValueError, OSError):
                continue
        return False

    @pyqtSlot(str, result=bool)
    def isVaultPath(self, path):
        """Indica si una ruta pertenece a un cofre registrado, aunque esté bloqueado."""
        return self._is_vault_path(path)

    @pyqtSlot(str)
    def recordFolderVisit(self, path):
        """Registra carpetas normales; no persiste rutas internas del cofre."""
        if (not path or path.startswith(("devcenterx:", "quantum:"))
                or self._is_vault_path(path) or not os.path.isdir(path)):
            return
        key = _folder_path_key(path)
        usage = dict(self._prefs.get("folderUsage", {}))
        try:
            usage[key] = min(int(usage.get(key, 0)) + 1, 100000)
        except (TypeError, ValueError):
            usage[key] = 1
        # Actualiza en memoria en cada visita, pero agrupa las escrituras SSD
        # para no fsync() el JSON cada vez que se abre una carpeta.
        self._prefs["folderUsage"] = usage
        self._quick_usage_timer.start()
        if self._prefs.get("quickMode", False):
            self._quick_refresh_timer.start()

    def _persist_folder_usage(self):
        usage = self._prefs.get("folderUsage", {})
        if isinstance(usage, dict):
            self.setPref("folderUsage", dict(usage))

    @pyqtSlot(str, result=bool)
    def isQuickAccess(self, path):
        key = _folder_path_key(path)
        hidden = {_folder_path_key(p) for p in self._prefs.get("hiddenPlaces", [])}
        if key == _folder_path_key(HOME):
            return key not in hidden
        for place in self._places:
            if _folder_path_key(place.get("path", "")) == key:
                return key not in hidden
        return any(_folder_path_key(p) == key for p in self._prefs.get("quickAccess", []))

    @pyqtSlot(str, int)
    def moveQuickAccess(self, path, direction):
        """Mueve un acceso rápido un puesto, sin separar las ubicaciones integradas y personalizadas."""
        if direction not in (-1, 1):
            return
        current = list(self.quickAccessPlaces)
        keys = [_folder_path_key(item.get("path", "")) for item in current]
        wanted = _folder_path_key(path)
        try:
            index = keys.index(wanted)
        except ValueError:
            self.toast.emit("Ese acceso ya no está disponible")
            return
        target = index + direction
        if target < 0 or target >= len(keys):
            self.toast.emit("El acceso ya está en ese extremo")
            return
        keys[index], keys[target] = keys[target], keys[index]
        self.setPref("quickAccessOrder", keys)
        if self._prefs.get("quickAccessOrder") == keys:
            self.toast.emit("Accesos rápidos ordenados")

    @pyqtSlot(str)
    def removeQuickAccess(self, path):
        """Quita un acceso aunque la carpeta se haya movido o no esté montada."""
        key = _folder_path_key(path)
        hidden = list(self._prefs.get("hiddenPlaces", []))
        custom = list(self._prefs.get("quickAccess", []))
        builtin = next((p for p in self._places if _folder_path_key(p.get("path", "")) == key), None)
        if key == _folder_path_key(HOME):
            builtin = {"path": str(HOME)}
        if builtin:
            if not any(_folder_path_key(p) == key for p in hidden):
                hidden.append(builtin["path"])
                self.setPref("hiddenPlaces", hidden)
        else:
            remaining = [p for p in custom if _folder_path_key(p) != key]
            if len(remaining) == len(custom):
                self.toast.emit("Ese acceso ya no está guardado")
                return
            self.setPref("quickAccess", remaining)
        self.toast.emit("Quitado de Accesos rápidos")

    @pyqtSlot(str)
    def toggleQuickAccess(self, path):
        key = _folder_path_key(path)
        hidden = list(self._prefs.get("hiddenPlaces", []))
        custom = list(self._prefs.get("quickAccess", []))
        if self._is_vault_path(path) and not any(_folder_path_key(p) == key for p in custom):
            self.toast.emit("Las rutas internas del cofre no se guardan en Accesos rápidos.")
            return
        builtin = next((p for p in self._places if _folder_path_key(p.get("path", "")) == key), None)
        if key == _folder_path_key(HOME):
            builtin = {"path": str(HOME)}
        if builtin:
            hidden_match = next((p for p in hidden if _folder_path_key(p) == key), None)
            if hidden_match is not None:
                hidden = [p for p in hidden if _folder_path_key(p) != key]
                self.setPref("hiddenPlaces", hidden)
                self.toast.emit("Agregado a Accesos rápidos")
            else:
                hidden.append(builtin["path"])
                self.setPref("hiddenPlaces", hidden)
                self.toast.emit("Quitado de Accesos rápidos")
            return
        match = next((p for p in custom if _folder_path_key(p) == key), None)
        if match is not None:
            self.setPref("quickAccess", [p for p in custom if _folder_path_key(p) != key])
            self.toast.emit("Quitado de Accesos rápidos")
            return
        if not os.path.isdir(key):
            self.toast.emit("La carpeta no está disponible; revisa su ubicación")
            return
        custom.append(key)
        self.setPref("quickAccess", custom)
        self.toast.emit("Agregado a Accesos rápidos")

    def _can_customize_folder_icon(self, path):
        # Los iconos se guardan en la configuración de DevCenterX, no en la carpeta.
        # Por eso cualquier directorio accesible puede personalizarse sin tocar su contenido.
        try:
            return os.path.isdir(os.path.expanduser(path))
        except (OSError, TypeError, ValueError):
            return False

    @pyqtSlot(str, result=bool)
    def canCustomizeFolderIcon(self, path):
        return self._can_customize_folder_icon(path)

    def _get_folder_icon_records(self):
        """Catálogo compacto de iconos originales, sin duplicados ni variantes en la cuadrícula."""
        with self._folder_icon_records_lock:
            if self._folder_icon_records is None:
                records = []
                seen_names = set()
                seen_assets = set()
                for category, name, label in FOLDER_ICON_CATALOG:
                    if name in seen_names or name not in FOLDER_ICON_ASSET_PATHS:
                        continue
                    path = FOLDER_ICON_ASSET_PATHS[name]
                    try:
                        fingerprint = hashlib.sha256(Path(path).read_bytes()).digest()
                    except OSError:
                        continue
                    # Evita incluso dos nombres distintos que apunten al mismo archivo visual.
                    if fingerprint in seen_assets:
                        continue
                    seen_names.add(name)
                    seen_assets.add(fingerprint)

                    variants = [{
                        "name": name,
                        "color": "original",
                        "label": "Original",
                        "hex": "#4389D5",
                    }]
                    is_folder = name == "user-home" or name == "folder" or name.startswith("folder-")
                    if is_folder:
                        for color in FOLDER_ICON_COLOR_ORDER:
                            color_label, swatch = FOLDER_ICON_COLORS[color]
                            variants.append({
                                "name": f"devcenterx-tint|{color}|{name}",
                                "color": color,
                                "label": color_label,
                                "hex": swatch,
                                "synthetic": True,
                            })

                    records.append({
                        "id": "catalog:" + name,
                        "name": name,
                        "defaultName": name,
                        "label": label,
                        "category": category,
                        "familyKey": _folder_icon_family_key(name) if is_folder else name,
                        "variants": variants,
                        "variantCount": len(variants),
                    })

                # La disponibilidad de iconos depende del tema instalado en cada Linux.
                # El selector muestra los recursos reales disponibles y omite los ausentes,
                # sin impedir que la ventana principal se inicie.

                self._folder_icon_records = tuple(records)
            return self._folder_icon_records

    @pyqtSlot(str, result="QVariant")
    def folderIconFamily(self, icon_name):
        records = self._get_folder_icon_records()
        if not isinstance(icon_name, str) or not icon_name:
            return next((item for item in records if item["defaultName"] == "folder"), records[0] if records else {})

        original_name = icon_name
        base_name = icon_name
        tint_color = None
        if icon_name.startswith("devcenterx-tint|"):
            parts = icon_name.split("|", 2)
            if len(parts) == 3 and parts[1] in FOLDER_ICON_COLORS:
                tint_color, base_name = parts[1], parts[2]

        for record in records:
            if record["defaultName"] == base_name or any(v["name"] == original_name for v in record["variants"]):
                if tint_color:
                    result = dict(record)
                    result["variants"] = list(record["variants"])
                    result["variants"].append({
                        "name": original_name,
                        "color": tint_color,
                        "label": FOLDER_ICON_COLORS[tint_color][0],
                        "hex": FOLDER_ICON_COLORS[tint_color][1],
                    })
                    result["variantCount"] = len(result["variants"])
                    return result
                return record

            # Alias de un icono de carpeta que se retiró de la galería: conserva su familia.
            if (base_name == "user-home" or base_name == "folder" or base_name.startswith("folder-")):
                if record.get("familyKey") == _folder_icon_family_key(base_name):
                    result = dict(record)
                    result["variants"] = list(record["variants"])
                    if original_name not in [v["name"] for v in result["variants"]]:
                        color = tint_color or "original"
                        remainder = base_name[7:] if base_name.startswith("folder-") else ""
                        if color == "original":
                            for candidate in FOLDER_ICON_COLOR_PREFIXES:
                                if remainder == candidate or remainder.startswith(candidate + "-") or remainder.startswith(candidate + "_"):
                                    color = candidate
                                    break
                        color_label, swatch = ("Original", "#4389D5") if color == "original" else FOLDER_ICON_COLORS[color]
                        preserved_variant = {
                            "name": original_name,
                            "color": color,
                            "label": color_label,
                            "hex": swatch,
                        }
                        # Si ya existe un tono sintético equivalente, se sustituye por
                        # el icono original guardado para no enseñar el mismo color dos veces.
                        color_index = next(
                            (i for i, variant in enumerate(result["variants"])
                             if variant.get("color") == color),
                            None,
                        )
                        if color_index is None:
                            result["variants"].append(preserved_variant)
                        else:
                            result["variants"][color_index] = preserved_variant
                    result["variantCount"] = len(result["variants"])
                    return result

        # Icono antiguo que no está en las 60 opciones: conservarlo sin reintroducirlo en la galería.
        if _valid_folder_icon_name(base_name):
            is_folder = base_name == "user-home" or base_name == "folder" or base_name.startswith("folder-")
            category = "Carpetas" if is_folder else "Apps"
            selected_color = tint_color or "original"
            remainder = base_name[7:] if base_name.startswith("folder-") else ""
            if is_folder and selected_color == "original":
                for candidate in FOLDER_ICON_COLOR_PREFIXES:
                    if remainder == candidate or remainder.startswith(candidate + "-") or remainder.startswith(candidate + "_"):
                        selected_color = candidate
                        break
            selected_label, selected_hex = (
                ("Original", "#4389D5") if selected_color == "original"
                else FOLDER_ICON_COLORS[selected_color]
            )
            if is_folder:
                variants = [{
                    "name": base_name,
                    "color": "original",
                    "label": "Original",
                    "hex": "#4389D5",
                }]
                for color in FOLDER_ICON_COLOR_ORDER:
                    variant_name = f"devcenterx-tint|{color}|{base_name}"
                    # Conserva el recurso histórico si esa carpeta ya usa ese tono.
                    if color == selected_color and original_name != variant_name and original_name != base_name:
                        variant_name = original_name
                    color_label, swatch = FOLDER_ICON_COLORS[color]
                    variants.append({
                        "name": variant_name,
                        "color": color,
                        "label": color_label,
                        "hex": swatch,
                        "synthetic": variant_name.startswith("devcenterx-tint|"),
                    })
            else:
                variants = [{
                    "name": original_name,
                    "color": "original",
                    "label": "Original",
                    "hex": "#4389D5",
                }]
            return {
                "id": "legacy:" + base_name,
                "name": base_name,
                "defaultName": base_name,
                "label": _folder_icon_label(base_name),
                "category": category,
                "familyKey": _folder_icon_family_key(base_name) if is_folder else base_name,
                "variants": variants,
                "variantCount": len(variants),
            }

        return next((item for item in records if item["defaultName"] == "folder"), records[0] if records else {})

    @pyqtSlot(str, result=str)
    def folderIconLabel(self, name):
        if isinstance(name, str) and name.startswith("devcenterx-tint|"):
            parts = name.split("|", 2)
            if len(parts) == 3 and parts[1] in FOLDER_ICON_COLORS:
                color_label = FOLDER_ICON_COLORS[parts[1]][0]
                base = next(
                    (record["label"] for record in self._get_folder_icon_records()
                     if record["defaultName"] == parts[2]),
                    _folder_icon_label(parts[2])
                )
                return base + " · " + color_label
        if isinstance(name, str) and (name == "folder" or name.startswith("folder-")):
            remainder = name[7:] if name.startswith("folder-") else ""
            for color in FOLDER_ICON_COLOR_PREFIXES:
                if remainder == color or remainder.startswith(color + "-") or remainder.startswith(color + "_"):
                    family_key = _folder_icon_family_key(name)
                    base_label = next(
                        (record["label"] for record in self._get_folder_icon_records()
                         if record.get("familyKey") == family_key),
                        _folder_icon_label("folder-" + family_key) if family_key else "Carpeta",
                    )
                    return base_label + " · " + FOLDER_ICON_COLORS[color][0]

        for record in self._get_folder_icon_records():
            for variant in record["variants"]:
                if variant["name"] == name:
                    return record["label"] + " · " + variant["label"]
        return _folder_icon_label(name)

    @pyqtProperty("QVariant", constant=True)
    def folderIconCategories(self):
        records = self._get_folder_icon_records()
        result = []
        for category in FOLDER_ICON_CATEGORIES:
            entries = [dict(record) for record in records if record["category"] == category["name"]]
            result.append({**category, "count": len(entries), "records": entries})
        return result

    @pyqtSlot(int, str, str, int, int)
    def requestFolderIconBatch(self, request_id, category, query, offset, limit):
        """Devuelve familias de iconos por bloques; cada familia contiene sus colores válidos."""
        with self._folder_icon_request_lock:
            self._folder_icon_request_generation += 1
            generation = self._folder_icon_request_generation

        valid_categories = {item["name"] for item in FOLDER_ICON_CATEGORIES}
        category = category if category in valid_categories else FOLDER_ICON_CATEGORIES[0]["name"]
        query_key = (query or "").strip().casefold()
        offset = max(0, int(offset))
        limit = max(12, min(48, int(limit)))

        def run():
            try:
                records = self._get_folder_icon_records()
                batch = []
                total = 0
                page_end = offset + limit
                for index, record in enumerate(records):
                    if index % 24 == 0:
                        with self._folder_icon_request_lock:
                            if generation != self._folder_icon_request_generation:
                                return
                    if record["category"] != category:
                        continue
                    searchable = record["label"].casefold() + " " + record["id"].casefold()
                    searchable += " " + " ".join(
                        variant["label"].casefold() + " " + variant["name"].casefold()
                        for variant in record["variants"]
                    )
                    if query_key and query_key not in searchable:
                        continue
                    if offset <= total < page_end:
                        batch.append(record)
                    total += 1
                with self._folder_icon_request_lock:
                    if generation != self._folder_icon_request_generation:
                        return
                self.folderIconBatch.emit(request_id, offset, batch, total)
            except Exception as exc:
                self.toast.emit(f"No se pudieron cargar los iconos: {exc}")
                with self._folder_icon_request_lock:
                    if generation != self._folder_icon_request_generation:
                        return
                self.folderIconBatch.emit(request_id, offset, [], 0)

        try:
            threading.Thread(target=run, daemon=True, name=f"DevCenterX-icon-page-{request_id}-{offset}").start()
        except RuntimeError as exc:
            self.toast.emit(f"No se pudo iniciar el selector de iconos: {exc}")

    @pyqtSlot()
    def cancelFolderIconRequests(self):
        with self._folder_icon_request_lock:
            self._folder_icon_request_generation += 1

    @pyqtSlot(str, result=str)
    def folderIcon(self, path):
        path = os.path.realpath(os.path.abspath(os.path.expanduser(path)))
        chosen = self._prefs.get("folderIcons", {}).get(path, "")
        if _valid_folder_icon_name(chosen) and chosen != "folder":
            return chosen
        suggested = _devcenterx_auto_folder_icon(path)
        if suggested:
            return suggested
        p = Path(path)
        try:
            if p == HOME:
                return "user-home"
            for key, target in xdg_dirs().items():
                if p == target:
                    return {"desktop":"user-home", "download":"folder-download", "documents":"folder-documents",
                            "pictures":"folder-pictures", "music":"folder-music", "videos":"folder-video"}.get(key, "")
            parts = [part.casefold() for part in p.parts]
            for i, part in enumerate(parts[:-1]):
                if part == "users" and i + 1 < len(parts) and parts[i + 1] not in WINDOWS_PROFILE_RESERVED:
                    # Solo personaliza automáticamente carpetas conocidas en la raíz del perfil de Windows.
                    if i + 2 == len(parts):
                        return "user-home"
                    if i + 3 == len(parts):
                        return WINDOWS_PERSONAL_FOLDER_ICONS.get(parts[-1], "")
        except (OSError, RuntimeError):
            pass
        return ""

    @pyqtSlot(str, str)
    def setFolderIcon(self, path, icon_name):
        path = os.path.realpath(os.path.abspath(os.path.expanduser(path)))
        if self._is_vault_path(path):
            self.toast.emit("Los iconos de las carpetas del cofre no se guardan fuera del volumen cifrado.")
            return
        if not self._can_customize_folder_icon(path):
            self.toast.emit("Selecciona una carpeta disponible para personalizar su icono")
            return
        if not _valid_folder_icon_name(icon_name):
            self.toast.emit("Ese icono no está disponible")
            return
        icons = dict(self._prefs.get("folderIcons", {}))
        if icon_name == "folder":
            icons.pop(path, None)
        else:
            icons[path] = icon_name
        self.setPref("folderIcons", icons)
        self.toast.emit("Icono de carpeta actualizado")

    @pyqtProperty("QVariant", notify=placesChanged)
    def quickAccessPlaces(self):
        hidden = {_folder_path_key(p) for p in self._prefs.get("hiddenPlaces", [])}
        result = [{**place, "custom": False, "available": True}
                  for place in self._places if _folder_path_key(place["path"]) not in hidden]
        existing = {_folder_path_key(item["path"]) for item in result}
        for stored_path in self._prefs.get("quickAccess", []):
            key = _folder_path_key(stored_path)
            if self._is_vault_path(key) or key in existing:
                continue
            available = os.path.isdir(key)
            name = os.path.basename(key.rstrip(os.sep)) or key
            count = -1 if available else -2
            result.append({"key": "", "name": name, "path": key, "count": count,
                           "custom": True, "available": available})
            existing.add(key)
        home_key = _folder_path_key(HOME)
        if home_key not in hidden and home_key not in existing and os.path.isdir(home_key):
            result.append({"key": "home", "name": self.userName, "path": home_key,
                           "count": -1, "custom": False, "available": True})
        order = [_folder_path_key(p) for p in self._prefs.get("quickAccessOrder", [])]
        if order:
            positions = {key: index for index, key in enumerate(order)}
            result = [item for _, item in sorted(
                enumerate(result),
                key=lambda pair: (positions.get(_folder_path_key(pair[1]["path"]), len(order)), pair[0])
            )]
        return result

    @pyqtSlot(str)
    def toggleFavorite(self, path):
        fav = list(self._prefs.get("favorites", []))
        if path not in fav and self._is_vault_path(path):
            self.toast.emit("Los archivos del cofre no se guardan en Favoritos para proteger sus nombres.")
            return
        if path in fav:
            fav.remove(path)
            self.toast.emit("Quitado de Favoritos")
        else:
            fav.append(path)
            self.toast.emit("Agregado a Favoritos")
        self.setPref("favorites", fav)

    # ------------------------------------------------------------------ lugares
    @pyqtProperty(str, constant=True)
    def home(self):
        return str(HOME)

    @pyqtProperty(str, constant=True)
    def userName(self):
        """Nombre para el saludo: el nombre completo de la cuenta (si lo tiene) o el usuario."""
        user_name = os.environ.get("DEVCENTERX_FILES_NAME")
        if user_name:
            return user_name
        try:
            import pwd
            full = pwd.getpwuid(os.getuid()).pw_gecos.split(",")[0].strip()
            if full and os.environ.get("HOME", "") == pwd.getpwuid(os.getuid()).pw_dir:
                return full.split()[0]
        except (KeyError, ImportError):
            pass
        return os.environ.get("USER") or HOME.name

    def _build_places(self):
        d = xdg_dirs()
        names = [("desktop", "Escritorio"), ("download", "Descargas"), ("documents", "Documentos"),
                 ("pictures", "Imágenes"), ("music", "Música"), ("videos", "Videos")]
        return [{"key": key, "name": name, "path": str(d[key]), "count": -1}
                for key, name in names if d[key].is_dir()]

    def _count_places(self):
        # Los contadores se calculan fuera del hilo gráfico y nunca bloquean Inicio.
        updated = []
        for place in self._places:
            try:
                with os.scandir(place["path"]) as entries:
                    count = sum(1 for entry in entries if not entry.name.startswith("."))
            except OSError:
                count = 0
            updated.append({**place, "count": count})
        self._places = updated
        self.placesChanged.emit()

    @pyqtProperty("QVariant", notify=placesChanged)
    def places(self):
        return self._places

    @pyqtSlot(result="QVariant")
    def recent(self):
        return [e.to_dict() for e in self._recent_entries()]

    def _recent_entries(self):
        """Archivos recientes (los anotan las apps en recently-used.xbel)."""
        out = []
        try:
            root = ET.parse(DATA / "recently-used.xbel").getroot()
        except (OSError, ET.ParseError):
            return out
        items = []
        for b in root.iter("bookmark"):
            href = b.get("href", "")
            if not href.startswith("file://"):
                continue
            path = urllib.parse.unquote(href[7:])
            items.append((b.get("modified") or b.get("visited") or "", path))
        items.sort(reverse=True)
        seen = set()
        for _, path in items:
            # No mostrar en Recientes nombres de archivos procedentes de cofres cifrados.
            if path in seen or self._is_vault_path(path) or not os.path.isfile(path):
                continue
            seen.add(path)
            out.append(self._entry_obj(path))
            if len(out) >= 12:
                break
        return out

    # ------------------------------------------------------------------ caché de análisis de almacenamiento
    @staticmethod
    def _storage_file_signature(st):
        """Identidad del archivo: permite reutilizar un hash solo si sigue siendo el mismo contenido."""
        return (
            int(st.st_dev), int(st.st_ino), int(st.st_size),
            int(getattr(st, "st_mtime_ns", st.st_mtime * 1_000_000_000)),
            int(getattr(st, "st_ctime_ns", st.st_ctime * 1_000_000_000)),
        )

    @staticmethod
    def _storage_hash_key(path):
        normalized = os.path.normcase(os.path.abspath(path))
        return hashlib.sha256(os.fsencode(normalized)).hexdigest()

    def _load_storage_hash_cache(self):
        if not self._prefs.get("quickMode", False):
            return
        try:
            payload = json.loads(_read_text_limited(STORAGE_HASH_CACHE, 8 * 1024 * 1024))
            if payload.get("version") != 1 or not isinstance(payload.get("items"), list):
                return
            loaded = OrderedDict()
            for record in payload["items"][-self._storage_hash_cache_limit:]:
                if not isinstance(record, list) or len(record) != 3:
                    continue
                key, signature, digest = record
                if (not isinstance(key, str) or len(key) != 64
                        or not isinstance(signature, list) or len(signature) != 5
                        or not isinstance(digest, str) or len(digest) != 64):
                    continue
                try:
                    signature = tuple(int(value) for value in signature)
                    int(digest, 16)
                except (TypeError, ValueError):
                    continue
                loaded[key] = {"signature": signature, "digest": digest}
            with self._storage_hash_lock:
                self._storage_hash_cache = loaded
        except (OSError, ValueError, TypeError, AttributeError):
            return

    def _cached_storage_hash(self, path, signature):
        if not self._prefs.get("quickMode", False) or not signature:
            return ""
        key = self._storage_hash_key(path)
        with self._storage_hash_lock:
            item = self._storage_hash_cache.get(key)
            if not item:
                return ""
            if tuple(item.get("signature", ())) != tuple(signature):
                self._storage_hash_cache.pop(key, None)
                return ""
            self._storage_hash_cache.move_to_end(key)
            return item.get("digest", "")

    def _remember_storage_hash(self, path, signature, digest):
        if not self._prefs.get("quickMode", False) or not signature or not digest:
            return
        key = self._storage_hash_key(path)
        with self._storage_hash_lock:
            self._storage_hash_cache[key] = {
                "signature": tuple(signature), "digest": str(digest)
            }
            self._storage_hash_cache.move_to_end(key)
            while len(self._storage_hash_cache) > self._storage_hash_cache_limit:
                self._storage_hash_cache.popitem(last=False)

    def _persist_storage_hash_cache(self):
        if not self._prefs.get("quickMode", False):
            return
        with self._storage_hash_lock:
            records = [
                [key, list(value["signature"]), value["digest"]]
                for key, value in self._storage_hash_cache.items()
            ]
        temporary = None
        try:
            STORAGE_HASH_CACHE.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=".storage-hashes-", suffix=".tmp",
                                             dir=str(STORAGE_HASH_CACHE.parent))
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump({"version": 1, "items": records}, stream, separators=(",", ":"))
                stream.flush(); os.fsync(stream.fileno())
            os.replace(temporary, STORAGE_HASH_CACHE)
            temporary = None
        except OSError:
            if temporary:
                try: os.unlink(temporary)
                except OSError: pass

    def _clear_storage_hash_cache(self):
        with self._storage_hash_lock:
            self._storage_hash_cache.clear()
        try:
            STORAGE_HASH_CACHE.unlink(missing_ok=True)
            STORAGE_HASH_CACHE.with_suffix(".tmp").unlink(missing_ok=True)
        except OSError:
            pass

    # ------------------------------------------------------------------ modo rápido
    def _clear_quick_cache(self):
        with self._quick_cache_lock:
            self._quick_prefetch_generation += 1
            self._quick_cache.clear()
            self._quick_refreshing.clear()

    def _quick_cached_directory(self, path):
        if not self._prefs.get("quickMode", False):
            return None
        key = _folder_path_key(path)
        with self._quick_cache_lock:
            cached = self._quick_cache.get(key)
            if not cached:
                return None
            expires, items = cached
            if expires <= time.monotonic():
                self._quick_cache.pop(key, None)
                return None
            return list(items)

    def _cache_quick_directory(self, path, items):
        if not self._prefs.get("quickMode", False):
            return
        key = _folder_path_key(path)
        if len(items) > 20000:
            return  # carpetas enormes: no retenerlas enteras en RAM
        with self._quick_cache_lock:
            # La caché permanece caliente durante 10 minutos. Cada apertura servida
            # desde caché lanza una revalidación en segundo plano. Acotada a 64
            # carpetas para que navegar mucho no haga crecer la memoria sin fin.
            self._quick_cache.pop(key, None)
            self._quick_cache[key] = (time.monotonic() + 600.0, list(items))
            while len(self._quick_cache) > 64:
                self._quick_cache.pop(next(iter(self._quick_cache)))

    def _refresh_cached_directory(self, path, token):
        """Actualización silenciosa de una carpeta ya servida desde la caché."""
        with self._jobs_lock:
            if self._jobs:
                return
        key = _folder_path_key(path)
        with self._quick_cache_lock:
            if key in self._quick_refreshing:
                return
            self._quick_refreshing.add(key)

        def run():
            items, error = [], ""
            try:
                with os.scandir(path) as entries:
                    for index, entry in enumerate(entries):
                        if index % 64 == 0:
                            with self._jobs_lock:
                                if self._jobs:
                                    return
                        try:
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        items.append(self._entry_obj(entry.path, st, entry.name))
            except OSError as exc:
                error = str(exc)
            except Exception as exc:
                error = str(exc) or type(exc).__name__
            finally:
                with self._quick_cache_lock:
                    self._quick_refreshing.discard(key)

            if error:
                with self._quick_cache_lock:
                    self._quick_cache.pop(key, None)
                return
            if not self._prefs.get("quickMode", False):
                return
            self._cache_quick_directory(path, items)
            # Si el usuario sigue en esa carpeta, sustituye el snapshot inicial
            # por los datos recién leídos, sin bloquear ni mostrar estados vacíos.
            if token == self._list_seq:
                self._modelReplaceIfChanged.emit(items)
                self.directoryLoaded.emit(token, path, "")

        threading.Thread(target=run, daemon=True,
                         name="DevCenterX-quick-revalidate").start()

    def _refresh_quick_cache(self):
        """Prepara accesos cuando el disco está libre; cede recursos a transferencias."""
        if not self._prefs.get("quickMode", False):
            return
        with self._jobs_lock:
            if self._jobs:
                return

        # El orden importa: primero todos los accesos anclados, respetando su
        # orden visual; después favoritos; luego carpetas frecuentes y recientes.
        targets = {}

        def add_target(folder, expand_children=False):
            if not isinstance(folder, str) or not folder:
                return
            key = _folder_path_key(folder)
            if not os.path.isdir(key):
                return
            if key in targets:
                targets[key] = targets[key] or expand_children
            else:
                targets[key] = bool(expand_children)

        pinned = []
        for place in self.quickAccessPlaces:
            folder = place.get("path", "")
            key = _folder_path_key(folder) if folder else ""
            if key and key not in pinned:
                pinned.append(key)
                add_target(key, True)

        # Favoritos también se adelantan, sin desplazar los anclados.
        for folder in self._prefs.get("favorites", []):
            add_target(folder, False)

        usage = self._prefs.get("folderUsage", {})
        frequent = []
        if isinstance(usage, dict):
            for folder, count in sorted(
                usage.items(),
                key=lambda item: (-(int(item[1]) if str(item[1]).isdigit() else 0), item[0])
            ):
                key = _folder_path_key(folder)
                if key not in frequent:
                    frequent.append(key)
                if len(frequent) >= 32:
                    break
        for folder in frequent:
            add_target(folder, False)

        # Los padres de archivos recientes completan la preparación inicial.
        for item in self.recent():
            add_target(os.path.dirname(item.get("path", "")), False)

        if not targets:
            return

        with self._quick_cache_lock:
            self._quick_prefetch_generation += 1
            generation = self._quick_prefetch_generation

        primary = list(targets.items())

        def warm():
            work = queue.Queue()
            discovered_children = set()
            discovered_lock = threading.Lock()

            def worker():
                while True:
                    task = work.get()
                    if task is None:
                        work.task_done()
                        return
                    folder, expand_children = task
                    try:
                        with self._quick_cache_lock:
                            current = generation == self._quick_prefetch_generation
                        if not current or not self._prefs.get("quickMode", False):
                            continue

                        items = []
                        children = []
                        try:
                            with os.scandir(folder) as entries:
                                for index, entry in enumerate(entries):
                                    if index % 64 == 0:
                                        with self._quick_cache_lock:
                                            current = generation == self._quick_prefetch_generation
                                        with self._jobs_lock:
                                            busy = bool(self._jobs)
                                        if not current or busy:
                                            break
                                    try:
                                        st = entry.stat(follow_symlinks=False)
                                    except OSError:
                                        continue
                                    items.append(self._entry_obj(entry.path, st, entry.name))
                                    if expand_children and stat.S_ISDIR(st.st_mode):
                                        child = _folder_path_key(entry.path)
                                        if child != folder:
                                            children.append(child)
                        except OSError:
                            continue

                        with self._quick_cache_lock:
                            current = generation == self._quick_prefetch_generation
                        if current and self._prefs.get("quickMode", False):
                            self._cache_quick_directory(folder, items)
                            if children:
                                with discovered_lock:
                                    discovered_children.update(children)
                    except Exception:
                        # Un proveedor externo con errores no debe terminar el
                        # trabajador ni dejar work.join() esperando para siempre.
                        pass
                    finally:
                        work.task_done()

            # Ocho lectores constantes también aceleran la fase de subcarpetas
            # aunque solo exista un acceso anclado principal.
            worker_count = 8
            workers = [
                threading.Thread(target=worker, daemon=True,
                                 name=f"DevCenterX-quick-worker-{index + 1}")
                for index in range(worker_count)
            ]
            for thread in workers:
                thread.start()

            # Fase 1: cada acceso anclado/favorito/frecuente se lee completo.
            for folder, expand_children in primary:
                work.put((folder, expand_children))
            work.join()

            with self._quick_cache_lock:
                current = generation == self._quick_prefetch_generation
            if current and self._prefs.get("quickMode", False):
                # Fase 2: todas las subcarpetas directas de los anclados.
                # No se recorre recursivamente el disco entero.
                already_loaded = {folder for folder, _ in primary}
                children = sorted(discovered_children - already_loaded)
                for folder in children:
                    work.put((folder, False))
                work.join()

            for _ in workers:
                work.put(None)
            work.join()

        threading.Thread(target=warm, daemon=True,
                         name="DevCenterX-quick-preload").start()

    # ------------------------------------------------------------------ GVfs / MTP monitor
    def _on_mtp_volume_event(self, *_args):
        """Reenvía eventos GVfs a Qt, incluso si GLib los emite desde otro hilo."""
        try:
            self._mtpVolumeChanged.emit()
        except RuntimeError:
            pass

    @pyqtSlot()
    def _schedule_mtp_refresh(self):
        """Debounce de los eventos de GVfs dentro del hilo propietario del QTimer."""
        try:
            self._mtp_refresh_timer.start()
        except RuntimeError:
            pass

    @pyqtSlot()
    def _request_drives_refresh(self):
        """Pide una actualización; Qt la entrega al hilo propietario de Files."""
        try:
            self._drivesRefreshRequested.emit()
        except RuntimeError:
            pass

    def _snapshot_mtp_devices(self):
        """Lee GVolumeMonitor exclusivamente desde el hilo principal de Qt."""
        devices = []
        try:
            volumes = list(self._volume_monitor.get_volumes())
            mounts = list(self._volume_monitor.get_mounts())
        except (AttributeError, GLib.Error, RuntimeError):
            return devices

        for volume in volumes:
            try:
                activation = volume.get_activation_root()
                uri = activation.get_uri() if activation else ""
                if not uri.startswith("mtp://"):
                    continue
                # La URI MTP identifica de forma estable el teléfono; /dev/bus/usb
                # puede cambiar de número después de una reconexión o reenumeración.
                usb_device = volume.get_identifier("unix-device") or ""
                dev = uri
                mount_obj = volume.get_mount()
                if mount_obj is None:
                    for candidate in mounts:
                        try:
                            root = candidate.get_root()
                            if root.get_uri().rstrip("/") == uri.rstrip("/"):
                                mount_obj = candidate
                                break
                        except (GLib.Error, RuntimeError):
                            continue
                mount_path = ""
                if mount_obj is not None:
                    try:
                        mount_path = mount_obj.get_root().get_path() or ""
                    except (GLib.Error, RuntimeError):
                        mount_path = ""
                if not mount_path:
                    host = urllib.parse.urlsplit(uri).netloc
                    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
                    candidate_path = os.path.join(runtime, "gvfs", "mtp:host=" + host)
                    if os.path.isdir(candidate_path):
                        mount_path = candidate_path
                title = volume.get_name() or "Dispositivo Android"
                devices.append({
                    "dev": dev, "device": dev, "name": title,
                    "icon": "phone-android", "kind": "android",
                    "mount": mount_path, "size": 0, "free": 0, "used": 0,
                    "text": "MTP · " + ("Conectado" if mount_path else "Pulsa para conectar"),
                    "removable": False, "available": True, "model": title,
                    "vendor": "Android / MTP", "filesystem": "MTP",
                    "uuid": "", "sizeText": "Gestionado por Android",
                    "status": "Conectado" if mount_path else "Detectado · sin montar",
                    "uri": uri, "usbDevice": usb_device,
                })
            except (GLib.Error, OSError, RuntimeError, TypeError, ValueError):
                continue
        return devices

    @staticmethod
    def _mtp_mount_path(uri):
        try:
            parsed = urllib.parse.urlsplit(str(uri or ""))
            if parsed.scheme != "mtp" or not parsed.netloc:
                return ""
            runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
            return os.path.join(runtime, "gvfs", "mtp:host=" + parsed.netloc)
        except (TypeError, ValueError):
            return ""

    @staticmethod
    def _is_mtp_path(path):
        try:
            normalized = os.path.abspath(os.path.expanduser(str(path or "")))
            return "/gvfs/mtp:host=" in normalized
        except (OSError, TypeError, ValueError):
            return False

    # ------------------------------------------------------------------ discos
    def _refresh_drives(self):
        """Consulta los discos fuera del hilo gráfico para que lsblk nunca congele la ventana."""
        mtp_devices = self._snapshot_mtp_devices()
        self._mtp_devices = mtp_devices
        with self._drives_refresh_lock:
            if self._drives_refreshing:
                self._drives_refresh_pending = True
                return
            self._drives_refreshing = True
            self._drives_refresh_pending = False

        def run():
            try:
                result = subprocess.run(
                    ["lsblk", "-J", "-b", "-o",
                     "NAME,PATH,LABEL,SIZE,FSTYPE,MOUNTPOINTS,RM,HOTPLUG,TYPE,FSAVAIL,FSSIZE,PARTTYPENAME,MODEL,VENDOR,UUID,SERIAL,TRAN"],
                    capture_output=True, text=True, timeout=5
                )
                if result.returncode != 0:
                    self._drivesRefreshFinished.emit(None)
                    return
                devs = json.loads(result.stdout or "{}").get("blockdevices", [])
                out = []

                def walk(d, removable, parent_info=None):
                    removable = removable or bool(d.get("rm")) or bool(d.get("hotplug"))
                    inherited = parent_info or {}
                    device_info = {
                        "model": (d.get("model") or inherited.get("model") or "").strip(),
                        "vendor": (d.get("vendor") or inherited.get("vendor") or "").strip(),
                        "serial": (d.get("serial") or inherited.get("serial") or "").strip(),
                        "transport": (d.get("tran") or inherited.get("transport") or "").strip(),
                        "disk_path": d.get("path") if d.get("type") == "disk" else inherited.get("disk_path", ""),
                    }
                    children = d.get("children") or []
                    for child in children:
                        walk(child, removable, device_info)
                    fs, typ = d.get("fstype"), d.get("type")
                    mps = [m for m in (d.get("mountpoints") or []) if m]

                    # También mostrar memorias USB detectadas sin medio o sin sistema
                    # de archivos. Antes se descartaban por no tener FSTYPE.
                    # No se montan ni se modifican automáticamente.
                    if typ == "disk" and removable and not fs and not children:
                        try:
                            raw_size = int(d.get("size") or 0)
                        except (TypeError, ValueError):
                            raw_size = 0
                        model = device_info["model"]
                        vendor = device_info["vendor"]
                        base_name = (d.get("label") or " ".join(part for part in (vendor, model) if part) or ("USB " + str(d.get("name") or ""))).strip()
                        no_medium = raw_size <= 0
                        status = "Sin medio conectado · 0 B" if no_medium else "Sin sistema de archivos · " + human_size(raw_size)
                        out.append({
                            "dev": d.get("path"),
                            "name": base_name + (" · Sin medio" if no_medium else " · Sin formato"),
                            "icon": "drive-removable-media-usb-pendrive",
                            "kind": "usb",
                            "mount": "",
                            "size": raw_size,
                            "free": 0,
                            "used": 0,
                            "text": status,
                            "removable": True,
                            "available": False,
                            "model": model, "vendor": vendor, "filesystem": "",
                            "uuid": "", "device": d.get("path") or "",
                            "disk": device_info["disk_path"] or d.get("path") or "",
                            "serial": device_info["serial"], "transport": device_info["transport"],
                            "sizeText": human_size(raw_size), "status": status
                        })
                        return

                    if typ == "part" and removable and not fs:
                        try:
                            raw_size = int(d.get("size") or 0)
                        except (TypeError, ValueError):
                            raw_size = 0
                        label = (d.get("label") or "").strip()
                        name = label or ("USB " + human_size(raw_size))
                        out.append({
                            "dev": d.get("path"), "name": name + " · Sin formato",
                            "icon": "drive-removable-media-usb-pendrive", "kind": "usb",
                            "mount": "", "size": raw_size, "free": 0, "used": 0,
                            "text": "Sin sistema de archivos · " + human_size(raw_size),
                            "removable": True, "available": False,
                            "model": device_info["model"], "vendor": device_info["vendor"],
                            "filesystem": "", "uuid": d.get("uuid") or "",
                            "device": d.get("path") or "",
                            "disk": device_info["disk_path"] or d.get("path") or "",
                            "serial": device_info["serial"], "transport": device_info["transport"],
                            "sizeText": human_size(raw_size),
                            "status": "Sin sistema de archivos"
                        })
                        return

                    mp = "/" if "/" in mps else (mps[0] if mps else None)
                    if typ not in ("part", "disk", "crypt", "lvm") or not fs or fs in ("swap", "crypto_LUKS", "LVM2_member"):
                        return
                    if mp in ("/boot", "/boot/efi", "/efi") or ((mp or "").startswith(("/run/archiso", "/var", "/home/")) and mp != str(HOME)):
                        return
                    if fs == "vfat" and not removable and not d.get("label"):
                        return
                    size_raw = d.get("size") or 0
                    try:
                        device_size = int(size_raw)
                    except (TypeError, ValueError):
                        device_size = 0
                    if not removable and not mp and device_size < 2 * 1024 ** 3:
                        return
                    if mp and (mp.startswith("/.") or mp in ("/home", "/srv", "/root", "/opt", "/tmp")):
                        return
                    label = d.get("label") or ""
                    part = (d.get("parttypename") or "").lower()
                    if mp == "/":
                        name, icon, kind = "DevCenterX", "drive-harddisk-system", "system"
                    elif fs == "ntfs" and not removable:
                        if "recovery" in part or "recuper" in label.lower():
                            return
                        name, icon, kind = label or "Windows", "drive-harddisk", "windows"
                    elif removable:
                        name, icon, kind = label or "USB " + human_size(device_size), "drive-removable-media-usb-pendrive", "usb"
                    else:
                        name, icon, kind = label or "Disco " + human_size(device_size), "drive-harddisk", "disk"
                    try:
                        size = int(d.get("fssize") or device_size)
                        avail = int(d.get("fsavail") or 0)
                    except (TypeError, ValueError):
                        size, avail = device_size, 0
                    out.append({
                        "dev": d.get("path"), "name": name, "icon": icon, "kind": kind, "mount": mp or "",
                        "size": size, "free": avail, "used": (1 - avail / size) if size and mp else 0,
                        "text": f"{human_size(avail)} libres de {human_size(size)}" if mp and size else "Sin abrir · " + human_size(device_size),
                        "removable": bool(removable),
                        "available": True,
                        "model": device_info["model"], "vendor": device_info["vendor"],
                        "filesystem": fs or "", "uuid": d.get("uuid") or "",
                        "device": d.get("path") or "",
                        "disk": device_info["disk_path"] or d.get("path") or "",
                        "serial": device_info["serial"], "transport": device_info["transport"],
                        "sizeText": human_size(size),
                        "status": "Montada" if mp else "Lista para abrir"
                    })

                for device in devs:
                    walk(device, False)

                # Snapshot inmutable de GVfs recopilado en el hilo principal.
                for device in mtp_devices:
                    out.append(dict(device))

                order = {"system": 0, "windows": 1, "disk": 2, "usb": 3, "android": 4}
                out.sort(key=lambda item: (order.get(item["kind"], 9), item["name"].lower()))
                seen, unique = set(), []
                for device in out:
                    identity = device.get("dev")
                    if not identity or identity in seen:
                        continue
                    seen.add(identity)
                    unique.append(device)
                self._drivesRefreshFinished.emit(unique)
            except (OSError, ValueError, TypeError, subprocess.SubprocessError):
                self._drivesRefreshFinished.emit(None)

        try:
            threading.Thread(target=run, daemon=True, name="DevCenterX-drive-refresh").start()
        except RuntimeError:
            with self._drives_refresh_lock:
                self._drives_refreshing = False

    @pyqtSlot(object)
    def _apply_drives_refresh(self, drives):
        with self._drives_refresh_lock:
            self._drives_refreshing = False
            refresh_pending = self._drives_refresh_pending
            self._drives_refresh_pending = False
        if drives is not None:
            present = {item.get("dev") for item in drives if item.get("dev")}
            self._auto_mount_attempted.intersection_update(present)
            if drives != self._drives:
                self._drives = drives
                self.drivesChanged.emit()
            if self._prefs.get("autoMountDrives", False):
                self._queue_auto_mount_drives()
        if refresh_pending:
            QTimer.singleShot(180, self._request_drives_refresh)

    @pyqtProperty("QVariant", notify=drivesChanged)
    def drives(self):
        return self._drives

    @pyqtSlot(str, result=int)
    def scanStorage(self, root):
        """Analiza una sola unidad en segundo plano sin modificar sus archivos."""
        try:
            root = os.path.realpath(os.path.abspath(os.path.expanduser(root)))
            if not os.path.isdir(root):
                self.toast.emit("La unidad no está disponible o no está montada")
                return -1
            root_stat = os.stat(root)
        except (OSError, TypeError, ValueError):
            self.toast.emit("No se puede acceder a esta unidad")
            return -1

        with self._storage_scan_lock:
            self._storage_scan_cancel.set()
            cancel = threading.Event()
            self._storage_scan_cancel = cancel
            self._storage_scan_generation += 1
            token = self._storage_scan_generation

        def run():
            started = time.monotonic()
            files_seen = 0
            dirs_seen = 0
            bytes_seen = 0
            errors = 0
            folder_sizes = {}
            visited_dirs = []
            largest_files = []
            file_types = {}
            same_size = {}
            candidate_count = 0
            candidate_limit = 6000
            cache_paths = []
            cache_names = {".cache", "cache", "caches", "cache2", "thumbnails", "shadercache", "shader-cache"}
            pseudo_roots = {"/proc", "/sys", "/dev", "/run"}
            report = {"path": root, "error": "", "cancelled": False}
            duplicate_groups = []
            duplicate_scan_limited = False
            duplicate_candidates = 0
            duplicate_target = 0
            hashed_files = 0
            hashed_bytes = 0
            volume_total = volume_free = volume_used = 0
            last_live_update = 0.0
            quick_mode = bool(self._prefs.get("quickMode", False))
            quick_cache_directories = 0
            quick_cache_entries = 0
            hash_cache_hits = 0
            file_signatures = {}

            def publish_live(phase, force=False):
                """Actualiza solo el estado compacto; los resultados completos se publican al finalizar."""
                nonlocal last_live_update
                if cancel.is_set():
                    return
                now = time.monotonic()
                if not force and now - last_live_update < 0.9:
                    return
                compact_phase = (
                    "Comparando duplicados"
                    if phase.startswith("Verificando duplicados") or phase.startswith("Duplicados")
                    else "Recorriendo desde la raíz"
                )
                self.storageProgress.emit(token, files_seen, dirs_seen, compact_phase)
                last_live_update = now

            def walk_error(_error):
                nonlocal errors
                errors += 1

            try:
                vfs = os.statvfs(root)
                block_size = vfs.f_frsize or vfs.f_bsize or 1
                volume_total = int(vfs.f_blocks * block_size)
                volume_free = int(vfs.f_bavail * block_size)
                volume_used = max(0, volume_total - volume_free)
                root_device = root_stat.st_dev

                if os.path.basename(root).lower() in cache_names:
                    cache_paths.append(root)

                publish_live("Escaneando desde la raíz", force=True)

                for current, dirs, names in os.walk(root, topdown=True, followlinks=False, onerror=walk_error):
                    dirs.sort(key=str.casefold)
                    names.sort(key=str.casefold)
                    if cancel.is_set():
                        report["cancelled"] = True
                        break
                    try:
                        current_stat = os.stat(current, follow_symlinks=False)
                    except OSError:
                        errors += 1
                        dirs[:] = []
                        continue
                    if current_stat.st_dev != root_device:
                        dirs[:] = []
                        continue

                    dirs_seen += 1
                    visited_dirs.append(current)
                    allowed_dirs = []
                    for dirname in dirs:
                        child = os.path.join(current, dirname)
                        if root == "/" and child in pseudo_roots:
                            continue
                        if dirname.lower() in {"lost+found", "system volume information", "$recycle.bin"}:
                            continue
                        try:
                            child_stat = os.stat(child, follow_symlinks=False)
                            if stat.S_ISLNK(child_stat.st_mode) or child_stat.st_dev != root_device:
                                continue
                        except OSError:
                            errors += 1
                            continue
                        allowed_dirs.append(dirname)
                        folder_sizes.setdefault(child, 0)
                        if dirname.lower() in cache_names:
                            cache_paths.append(child)
                    dirs[:] = allowed_dirs
                    folder_sizes.setdefault(current, 0)

                    for filename in names:
                        if cancel.is_set():
                            report["cancelled"] = True
                            break
                        full_path = os.path.join(current, filename)
                        try:
                            st = os.stat(full_path, follow_symlinks=False)
                        except OSError:
                            errors += 1
                            continue
                        if not stat.S_ISREG(st.st_mode):
                            continue
                        size = max(0, int(st.st_size))
                        files_seen += 1
                        bytes_seen += size

                        folder_sizes[current] = folder_sizes.get(current, 0) + size

                        if files_seen % 192 == 0:
                            if cancel.is_set():
                                report["cancelled"] = True
                                break
                            time.sleep(0.001)

                        suffix = Path(filename).suffix.lower()
                        type_label = suffix[1:].upper() if suffix else "SIN EXTENSIÓN"
                        current_type = file_types.setdefault(type_label, {"type": type_label, "count": 0, "size": 0})
                        current_type["count"] += 1
                        current_type["size"] += size

                        largest_files.append({"name": filename, "path": full_path, "size": size,
                                              "sizeText": human_size(size)})
                        if len(largest_files) > 30:
                            largest_files.sort(key=lambda item: item["size"], reverse=True)
                            del largest_files[15:]

                        if size > 0 and size <= 1024 ** 3 and candidate_count < candidate_limit:
                            group = same_size.setdefault(size, [])
                            group.append(full_path)
                            file_signatures[full_path] = self._storage_file_signature(st)
                            candidate_count += 1

                        if files_seen == 1 or time.monotonic() - last_live_update >= 0.9:
                            publish_live("Escaneando desde la raíz", force=files_seen == 1)
                    publish_live("Explorando " + (os.path.basename(current) or current), force=False)

                # Suma los tamaños de cada subcarpeta una sola vez, de las hojas a la raíz.
                for directory in reversed(visited_dirs):
                    if directory == root:
                        continue
                    parent = os.path.dirname(directory)
                    if parent in folder_sizes:
                        folder_sizes[parent] = folder_sizes.get(parent, 0) + folder_sizes.get(directory, 0)

                if not report["cancelled"]:
                    duplicate_candidates = sum(len(paths) for paths in same_size.values() if len(paths) > 1)
                    duplicate_target = 0
                    planned_bytes = 0
                    duplicate_scan_limited = candidate_count >= candidate_limit
                    for planned_size, planned_paths in sorted(same_size.items(), key=lambda item: item[0]):
                        if len(planned_paths) < 2:
                            continue
                        for _ in planned_paths:
                            if duplicate_target >= 4000 or planned_bytes + planned_size > 4 * 1024 ** 3:
                                duplicate_scan_limited = True
                                break
                            duplicate_target += 1
                            planned_bytes += planned_size
                        if duplicate_target >= 4000 or planned_bytes >= 4 * 1024 ** 3:
                            break
                    publish_live("Verificando duplicados · 0 / " + str(duplicate_target), force=True)
                    hashed_bytes = 0
                    processed_bytes = 0
                    hashed_files = 0
                    for size, paths in sorted(same_size.items(), key=lambda item: item[0]):
                        if cancel.is_set():
                            report["cancelled"] = True
                            break
                        if len(paths) < 2:
                            continue
                        signatures = {}
                        for full_path in paths:
                            if cancel.is_set():
                                report["cancelled"] = True
                                break
                            if hashed_files >= 4000 or processed_bytes + size > 4 * 1024 ** 3:
                                duplicate_scan_limited = True
                                break
                            processed_bytes += size
                            signature = file_signatures.get(full_path)
                            cached_digest = self._cached_storage_hash(full_path, signature) if quick_mode else ""
                            if cached_digest:
                                signatures.setdefault(cached_digest, []).append(full_path)
                                hash_cache_hits += 1
                                hashed_files += 1
                                if hashed_files == 1 or time.monotonic() - last_live_update >= 0.45:
                                    publish_live("Verificando duplicados · " + str(hashed_files) + " / " + str(duplicate_target) + " · caché reutilizada",
                                                 force=hashed_files == 1)
                                continue
                            digest = hashlib.sha256()
                            try:
                                hash_fd = os.open(full_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
                                if not stat.S_ISREG(os.fstat(hash_fd).st_mode):
                                    os.close(hash_fd); raise OSError(errno.EOPNOTSUPP, "archivo especial", full_path)
                                with os.fdopen(hash_fd, "rb") as stream:
                                    bytes_since_yield = 0
                                    while True:
                                        if cancel.is_set():
                                            report["cancelled"] = True
                                            break
                                        chunk = stream.read(1024 * 1024)
                                        if not chunk:
                                            break
                                        digest.update(chunk)
                                        bytes_since_yield += len(chunk)
                                        if bytes_since_yield >= 8 * 1024 * 1024:
                                            time.sleep(0.001)
                                            bytes_since_yield = 0
                                    if report["cancelled"]:
                                        break
                                digest_value = digest.hexdigest()
                                signatures.setdefault(digest_value, []).append(full_path)
                                hashed_bytes += size
                                hashed_files += 1
                                if quick_mode and signature:
                                    self._remember_storage_hash(full_path, signature, digest_value)
                                if hashed_files == 1 or time.monotonic() - last_live_update >= 0.45:
                                    publish_live("Verificando duplicados · " + str(hashed_files) + " / " + str(duplicate_target),
                                                 force=hashed_files == 1)
                            except OSError:
                                errors += 1
                        for copies in signatures.values():
                            if len(copies) > 1:
                                duplicate_groups.append({
                                    "name": os.path.basename(copies[0]),
                                    "paths": copies[:12],
                                    "copies": len(copies),
                                    "size": size,
                                    "sizeText": human_size(size),
                                    "recoverableText": human_size(size * (len(copies) - 1)),
                                })
                        if duplicate_groups and time.monotonic() - last_live_update >= 0.4:
                            publish_live("Duplicados verificados")
                        if duplicate_scan_limited:
                            break

                    largest_files.sort(key=lambda item: item["size"], reverse=True)
                    top_types = sorted(file_types.values(), key=lambda item: item["size"], reverse=True)[:10]
                    for item in top_types:
                        item["sizeText"] = human_size(item["size"])
                        item["share"] = round(item["size"] * 100 / max(bytes_seen, 1), 2)

                    largest_folders = [
                        {"name": os.path.basename(folder) or folder, "path": folder, "size": size,
                         "sizeText": human_size(size)}
                        for folder, size in folder_sizes.items() if folder != root and size > 0
                    ]
                    largest_folders.sort(key=lambda item: item["size"], reverse=True)

                    children_by_parent = {}
                    for directory in visited_dirs:
                        if directory == root:
                            continue
                        children_by_parent.setdefault(os.path.dirname(directory), []).append(directory)

                    def ordered_children(parent):
                        return sorted(
                            children_by_parent.get(parent, []),
                            key=lambda path: (-folder_sizes.get(path, 0), os.path.basename(path).casefold())
                        )

                    root_children = ordered_children(root)
                    root_size = folder_sizes.get(root, 0)
                    folder_tree = [{
                        "name": os.path.basename(root.rstrip(os.sep)) or root,
                        "path": root, "size": root_size, "sizeText": human_size(root_size),
                        "depth": 0, "children": len(root_children), "isRoot": True,
                    }]
                    for child in root_children[:10]:
                        child_size = folder_sizes.get(child, 0)
                        child_dirs = ordered_children(child)
                        folder_tree.append({
                            "name": os.path.basename(child) or child,
                            "path": child, "size": child_size, "sizeText": human_size(child_size),
                            "depth": 1, "children": len(child_dirs), "isRoot": False,
                        })
                        for grandchild in child_dirs[:2]:
                            grandchild_size = folder_sizes.get(grandchild, 0)
                            folder_tree.append({
                                "name": os.path.basename(grandchild) or grandchild,
                                "path": grandchild, "size": grandchild_size,
                                "sizeText": human_size(grandchild_size), "depth": 2,
                                "children": len(children_by_parent.get(grandchild, [])), "isRoot": False,
                            })

                    cache_paths.sort(key=lambda value: (value.count(os.sep), len(value)))
                    selected_cache = []
                    for cache_path in cache_paths:
                        if any(cache_path == parent or cache_path.startswith(parent.rstrip(os.sep) + os.sep)
                               for parent in selected_cache):
                            continue
                        selected_cache.append(cache_path)
                    cache_directories = [
                        {"name": os.path.basename(folder) or folder, "path": folder,
                         "size": folder_sizes.get(folder, 0), "sizeText": human_size(folder_sizes.get(folder, 0))}
                        for folder in selected_cache
                    ]
                    cache_directories.sort(key=lambda item: item["size"], reverse=True)
                    duplicate_groups.sort(key=lambda item: item["size"] * (item["copies"] - 1), reverse=True)
                    duplicate_bytes = sum(item["size"] * (item["copies"] - 1) for item in duplicate_groups)
                    report.update({
                        "volumeTotal": volume_total, "volumeFree": volume_free, "volumeUsed": volume_used,
                        "volumePercent": round(volume_used * 100 / volume_total, 1) if volume_total else 0,
                        "volumeTotalText": human_size(volume_total), "volumeFreeText": human_size(volume_free),
                        "volumeUsedText": human_size(volume_used), "files": files_seen, "folders": dirs_seen,
                        "scannedSize": bytes_seen, "scannedSizeText": human_size(bytes_seen),
                        "largestFiles": largest_files[:8], "largestFolders": largest_folders[:10],
                        "folderTree": folder_tree, "folderTreeOmitted": max(0, len(root_children) - 10),
                        "fileTypes": top_types, "fileTypeTotalSize": bytes_seen,
                        "fileTypeOtherSize": max(0, bytes_seen - sum(item["size"] for item in top_types)),
                        "cacheDirectories": cache_directories[:12],
                        "cacheBytes": sum(item["size"] for item in cache_directories),
                        "cacheBytesText": human_size(sum(item["size"] for item in cache_directories)),
                        "duplicateGroups": duplicate_groups[:12], "duplicateCount": sum(item["copies"] for item in duplicate_groups),
                        "duplicateBytes": duplicate_bytes, "duplicateBytesText": human_size(duplicate_bytes),
                        "duplicateScanLimited": duplicate_scan_limited, "duplicateChecked": hashed_files,
                        "duplicateTotal": duplicate_target, "duplicateCandidates": duplicate_candidates,
                        "quickModeEnabled": quick_mode, "quickCacheDirectories": quick_cache_directories,
                        "quickCacheEntries": quick_cache_entries, "hashCacheHits": hash_cache_hits,
                        "duplicatePercent": (round(hashed_files * 100 / duplicate_target, 1)
                                              if duplicate_target else 100.0), "errors": errors,
                        "duration": round(time.monotonic() - started, 1),
                    })
                else:
                    report.update({"files": files_seen, "folders": dirs_seen, "errors": errors,
                                   "duplicateChecked": hashed_files, "duplicateTotal": duplicate_target,
                                   "duplicateCandidates": duplicate_candidates,
                                   "duplicatePercent": (round(hashed_files * 100 / duplicate_target, 1)
                                                        if duplicate_target else 0),
                                   "quickModeEnabled": quick_mode,
                                   "quickCacheDirectories": quick_cache_directories,
                                   "quickCacheEntries": quick_cache_entries,
                                   "hashCacheHits": hash_cache_hits,
                                   "duration": round(time.monotonic() - started, 1)})
            except (OSError, ValueError, TypeError) as exc:
                report["error"] = f"No se pudo analizar la unidad: {getattr(exc, 'strerror', None) or exc}"
                report["errors"] = errors + 1
            finally:
                if quick_mode:
                    self._persist_storage_hash_cache()
                self.storageFinished.emit(token, report)

        try:
            threading.Thread(target=run, daemon=True, name="DevCenterX-storage-scan").start()
        except RuntimeError:
            cancel.set()
            self.toast.emit("No se pudo iniciar el análisis de almacenamiento")
            return -1
        return token

    @pyqtSlot()
    def cancelStorageScan(self):
        with self._storage_scan_lock:
            self._storage_scan_cancel.set()

    def _queue_auto_mount_drives(self):
        """Encola unidades compatibles y las monta de una en una."""
        if not self._prefs.get("autoMountDrives", False):
            self._auto_mount_queue.clear()
            return
        queued = set(self._auto_mount_queue)
        for drive in self._drives:
            dev = drive.get("dev", "")
            # El montaje automático es solo para memorias USB extraíbles con medio
            # detectado. No intenta abrir lectores vacíos, teléfonos MTP ni discos internos.
            if (drive.get("kind") != "usb" or not drive.get("removable")
                    or drive.get("available") is False or not dev or drive.get("mount")
                    or dev in self._mounting or dev in self._auto_mount_attempted or dev in queued):
                continue
            self._auto_mount_attempted.add(dev)
            self._auto_mount_queue.append(dev)
            queued.add(dev)
        self._start_next_auto_mount()

    def _start_next_auto_mount(self):
        if not self._prefs.get("autoMountDrives", False) or self._auto_mount_current:
            return
        while self._auto_mount_queue:
            dev = self._auto_mount_queue.pop(0)
            drive = next((item for item in self._drives if item.get("dev") == dev), None)
            if not drive or drive.get("mount") or dev in self._mounting:
                continue
            self._auto_mount_current = dev
            self.mountAsync(dev)
            if dev not in self._mounting:
                self._auto_mount_current = ""
                continue
            return

    @pyqtSlot(str)
    def mountAsync(self, dev):
        """Monta un volumen sin bloquear la interfaz."""
        dev = str(dev or "")
        if not dev or dev in self._mounting:
            return
        if not (_valid_block_device(dev) or dev.startswith(("mtp://", "/dev/bus/usb/"))):
            self.mountFinished.emit(dev, "", "Dispositivo no válido.")
            return
        self._mounting.add(dev)

        def run():
            mountpoint, error = "", ""
            try:
                mtp_record = next(
                    (item for item in self._mtp_devices
                     if item.get("dev") == dev or item.get("uri") == dev
                     or item.get("usbDevice") == dev),
                    None,
                )
                if dev.startswith("/dev/bus/usb/") or str(dev).startswith("mtp://") or mtp_record:
                    # Android/MTP se monta siempre por URI estable. Nunca se vuelve a
                    # usar un /dev/bus/usb/N/N guardado en una vista anterior.
                    if dev.startswith("/dev/bus/usb/") and not mtp_record:
                        self._request_drives_refresh()
                        error = "El teléfono cambió de identificador USB. Ya estoy actualizando los dispositivos; vuelve a abrirlo."
                        self._mountCompleted.emit(dev, "", error)
                        return
                    uri = (mtp_record or {}).get("uri") or (dev if str(dev).startswith("mtp://") else "")
                    if not uri.startswith("mtp://"):
                        error = "No se pudo resolver la identidad MTP estable del teléfono. Actualiza los dispositivos y vuelve a intentarlo."
                        self._mountCompleted.emit(dev, "", error)
                        return
                    expected_path = (mtp_record or {}).get("mount") or self._mtp_mount_path(uri)
                    mount_command = ["gio", "mount", uri]
                    r = subprocess.run(mount_command, capture_output=True, text=True, timeout=45)
                    mount_detail = (r.stderr or r.stdout or "").strip() if r.returncode != 0 else ""
                    # gio devuelve error si el URI ya estaba montado. El estado real
                    # se decide comprobando que la ruta FUSE siga respondiendo.
                    deadline = time.monotonic() + (20 if r.returncode == 0 else 5)
                    while time.monotonic() < deadline and not mountpoint:
                        if expected_path and os.path.isdir(expected_path):
                            try:
                                with os.scandir(expected_path):
                                    pass
                                mountpoint = expected_path
                            except OSError:
                                pass
                        if not mountpoint:
                            time.sleep(0.25)
                    if not mountpoint:
                        if mount_detail:
                            error = mount_detail[-600:]
                        elif r.returncode != 0:
                            error = "No se pudo conectar el dispositivo Android."
                        else:
                            error = ("GVfs aceptó el dispositivo, pero no publicó su carpeta MTP. "
                                     "Desbloquea el teléfono, selecciona «Transferir archivos» y vuelve a intentar.")
                else:
                    cmd = ["udisksctl", "mount", "-b", dev, "--no-user-interaction"]
                    r = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
                    if r.returncode != 0 and "NotAuthorized" in (r.stderr or ""):
                        # Polkit puede abrir la solicitud de autorización, pero fuera del hilo gráfico.
                        r = subprocess.run(["udisksctl", "mount", "-b", dev],
                                           capture_output=True, text=True, timeout=45)
                    if r.returncode == 0:
                        m = re.search(r" at (.+?)[.]?$", (r.stdout or "").strip())
                        mountpoint = m.group(1) if m else ""
                        if not mountpoint:
                            probe = subprocess.run(
                                ["findmnt", "-rn", "-S", dev, "-o", "TARGET"],
                                capture_output=True, text=True, timeout=5
                            )
                            mountpoint = (probe.stdout or "").strip().splitlines()[0] if probe.stdout.strip() else ""
                        if not mountpoint:
                            error = "La unidad se montó, pero no pude localizar su carpeta."
                    else:
                        details = (r.stderr or r.stdout or "").strip().lower()
                        if "hibernat" in details or "unclean" in details or "unsafe" in details:
                            error = "La unidad NTFS quedó hibernada o no se apagó completamente. Apágala desde Windows y vuelve a intentarlo."
                        elif "bitlocker" in details:
                            error = "La unidad está protegida con BitLocker y necesita desbloquearse primero."
                        else:
                            error = "No se pudo abrir la unidad. Comprueba su estado e inténtalo de nuevo."
            except subprocess.TimeoutExpired:
                error = "La unidad tardó demasiado en responder. Comprueba que el teléfono siga desbloqueado y con MTP activo."
            except OSError as exc:
                error = f"No se pudo iniciar el montaje: {exc.strerror or str(exc)}"
            self._mountCompleted.emit(dev, mountpoint, error)

        threading.Thread(target=run, daemon=True, name="DevCenterX-mount").start()

    def _mount_end(self, dev, mountpoint, error):
        auto_finished = dev == self._auto_mount_current
        if auto_finished:
            self._auto_mount_current = ""
        self._mounting.discard(dev)
        self._request_drives_refresh()
        self.mountFinished.emit(dev, mountpoint, error)
        if mountpoint and self._prefs.get("quickMode", False):
            QTimer.singleShot(1500, self._refresh_quick_cache)
        if auto_finished and self._prefs.get("autoMountDrives", False):
            QTimer.singleShot(900, self._start_next_auto_mount)

    @pyqtSlot(str, result=str)
    def mount(self, dev):
        """Abre (monta) un disco o USB y devuelve dónde quedó."""
        if not _valid_block_device(dev):
            self.toast.emit("Dispositivo no válido")
            return ""
        r = subprocess.run(["udisksctl", "mount", "-b", dev, "--no-user-interaction"], capture_output=True, text=True)
        self._request_drives_refresh()
        m = re.search(r" at (.+?)\.?$", r.stdout.strip())
        if r.returncode != 0:
            err = r.stderr.strip()
            if "NotAuthorized" in err:
                r = subprocess.run(["udisksctl", "mount", "-b", dev], capture_output=True, text=True)
                m = re.search(r" at (.+?)\.?$", r.stdout.strip())
                self._request_drives_refresh()
            if r.returncode != 0:
                self.toast.emit("No se pudo abrir el disco" + (" (¿Windows está en hibernación? Apágalo del todo)" if "hibernat" in err.lower() or "unclean" in err.lower() else ""))
                return ""
        return m.group(1) if m else ""

    @pyqtSlot(str)
    def eject(self, dev):
        if not _valid_block_device(dev):
            self.toast.emit("Dispositivo no válido")
            return
        def run():
            try:
                result = subprocess.run(["udisksctl", "unmount", "-b", dev],
                                        capture_output=True, text=True, timeout=30)
                if result.returncode == 0:
                    power = subprocess.run(
                        ["udisksctl", "power-off", "-b", re.sub(r"p?\d+$", "", dev)],
                        capture_output=True, text=True, timeout=30
                    )
                    if power.returncode == 0:
                        self.toast.emit("Ya puedes sacar el dispositivo")
                    else:
                        self.toast.emit("La unidad se desmontó, pero no se pudo apagar")
                else:
                    self.toast.emit("No se pudo expulsar: hay archivos abiertos o copiándose")
            except (OSError, subprocess.SubprocessError) as exc:
                self.toast.emit(f"No se pudo expulsar la unidad: {exc}")
        threading.Thread(target=run, daemon=True, name="DevCenterX-eject").start()


    @pyqtSlot()
    def refreshDrives(self):
        self._request_drives_refresh()

    def _known_usb_disk(self, disk, serial):
        if not re.fullmatch(r"/dev/sd[a-z]+", str(disk or "")) or not serial:
            return False
        if serial == "2N382LQK9DYC" or disk == "/dev/sda":
            return False
        return any(
            item.get("kind") == "usb" and item.get("removable")
            and item.get("disk") == disk and item.get("serial") == serial
            for item in self._drives
        )

    @pyqtSlot(str)
    def unmountDrive(self, dev):
        dev = str(dev or "")
        if not re.fullmatch(r"/dev/(?:sd[a-z]+[0-9]+|nvme[0-9]+n[0-9]+p[0-9]+)", dev):
            self.toast.emit("Partición no válida")
            return
        def run():
            try:
                result = subprocess.run(["udisksctl", "unmount", "--block-device", dev],
                                        capture_output=True, text=True, timeout=30)
                if result.returncode == 0:
                    self.toast.emit("Unidad desmontada correctamente.")
                    self._request_drives_refresh()
                else:
                    self.toast.emit((result.stderr or result.stdout or "No se pudo desmontar la unidad.").strip()[-400:])
            except (OSError, subprocess.SubprocessError) as exc:
                self.toast.emit("No se pudo desmontar la unidad: " + str(exc))
        threading.Thread(target=run, daemon=True, name="DevCenterX-unmount").start()

    @pyqtSlot(str, str)
    def checkUsb(self, disk, expected_serial):
        disk, expected_serial = str(disk or ""), str(expected_serial or "")
        if not self._known_usb_disk(disk, expected_serial):
            self.driveCheckFinished.emit(disk, "Dispositivo USB no reconocido o no permitido.")
            return
        if disk in self._drive_checking or disk in self._drive_resetting:
            self.driveCheckFinished.emit(disk, "Ya hay una operación en curso para esta unidad.")
            return
        self._drive_checking.add(disk)

        def run():
            report = ""
            try:
                info = subprocess.run(
                    ["lsblk", "-bdnro", "TRAN,RM,HOTPLUG,SIZE,SERIAL", disk],
                    capture_output=True, text=True, timeout=5, check=True
                ).stdout.split()
                if len(info) < 5:
                    raise RuntimeError("No se pudieron leer los datos físicos de la unidad.")
                transport, removable, hotplug, raw_size, serial = info[:5]
                if serial != expected_serial or transport != "usb" or (removable != "1" and hotplug != "1"):
                    raise RuntimeError("La identidad de la unidad cambió; comprobación cancelada.")
                tree = subprocess.run(
                    ["lsblk", "-nrpo", "NAME,TYPE,FSTYPE", disk],
                    capture_output=True, text=True, timeout=5, check=True
                ).stdout.splitlines()
                parts = []
                for line in tree:
                    bits = line.split()
                    if len(bits) >= 3 and bits[1] == "part" and bits[2]:
                        parts.append((bits[0], bits[2].lower()))
                if len(parts) != 1:
                    raise RuntimeError("Se requiere una sola partición con sistema de archivos.")
                part, fs = parts[0]
                mounted = subprocess.run(
                    ["findmnt", "-rn", "-S", part, "-o", "TARGET"],
                    capture_output=True, text=True, timeout=5
                ).stdout.strip()
                if mounted:
                    raise RuntimeError("Desmonta la unidad antes de comprobarla para evitar interferir con archivos abiertos.")
                if fs == "exfat":
                    command = ["fsck.exfat", "-n", part]
                elif fs == "vfat":
                    command = ["fsck.vfat", "-n", part]
                elif fs == "ntfs":
                    command = ["ntfsfix", "--no-action", part]
                else:
                    raise RuntimeError("No hay comprobación de solo lectura disponible para " + fs + ".")
                checked = subprocess.run(command, capture_output=True, text=True, timeout=60)
                details = (checked.stdout + "\n" + checked.stderr).strip()
                report = "Comprobación terminada sin errores detectados." if checked.returncode == 0 else "La comprobación detectó avisos o errores (código " + str(checked.returncode) + ")."
                if details:
                    report += " " + details[-700:]
            except (OSError, subprocess.SubprocessError, RuntimeError, ValueError) as exc:
                report = str(exc)
            finally:
                self._drive_checking.discard(disk)
                self.driveCheckFinished.emit(disk, report)

        threading.Thread(target=run, daemon=True, name="DevCenterX-usb-check").start()

    @pyqtSlot(str, str, str, str, str)
    def renameUsbLabel(self, disk, part, expected_serial, expected_fs, new_label):
        disk, part = str(disk or ""), str(part or "")
        expected_serial, expected_fs = str(expected_serial or ""), str(expected_fs or "").lower()
        label = str(new_label or "").strip()
        if not self._known_usb_disk(disk, expected_serial):
            self.driveRenameFinished.emit(disk, "Unidad no reconocida o protegida.")
            return
        if disk in self._drive_resetting or disk in self._drive_checking:
            self.driveRenameFinished.emit(disk, "Ya hay otra operación en curso para esta unidad.")
            return
        if not re.fullmatch(r"/dev/sd[a-z]+", disk) or not re.fullmatch(r"/dev/sd[a-z]+[0-9]+", part):
            self.driveRenameFinished.emit(disk, "Ruta de unidad o partición no válida.")
            return
        if expected_fs not in ("vfat", "exfat", "ntfs"):
            self.driveRenameFinished.emit(disk, "Renombrar admite unidades FAT32, exFAT y NTFS.")
            return
        if (not label or label in (".", "..") or re.search(r'[\\/:*?"<>|\x00-\x1f]', label)
                or label.endswith(".") or label.startswith(" ")):
            self.driveRenameFinished.emit(disk, "Usa un nombre válido, sin / \\ : * ? \" < > | ni puntos al final.")
            return
        limit = {"vfat": 11, "exfat": 15, "ntfs": 128}[expected_fs]
        if len(label.encode("utf-16-le")) // 2 > limit:
            self.driveRenameFinished.emit(disk, "Este formato admite hasta " + str(limit) + " caracteres.")
            return
        self._drive_checking.add(disk)

        def run():
            error = ""
            try:
                code = [
                    "import os,re,subprocess,sys",
                    "disk,part,expected,fs,label=sys.argv[1:6]",
                    "def run(args):",
                    " p=subprocess.run(args,capture_output=True,text=True)",
                    " if p.returncode: raise SystemExit((p.stderr or p.stdout or 'Falló la operación').strip())",
                    " return p.stdout.strip()",
                    "if not re.fullmatch(r'/dev/sd[a-z]+',disk) or not re.fullmatch(r'/dev/sd[a-z]+[0-9]+',part): raise SystemExit('Ruta no permitida')",
                    "root=os.path.join('/sys/block',os.path.basename(disk))",
                    "if not os.path.isdir(root): raise SystemExit('USB desconectada')",
                    "with open(os.path.join(root,'removable')) as f:",
                    " if f.read().strip()!='1': raise SystemExit('No es una unidad extraíble')",
                    "info=run(['lsblk','-bdnro','TRAN,RM,HOTPLUG,SERIAL',disk]).split()",
                    "if len(info)<4: raise SystemExit('No se pudo verificar la identidad de la unidad')",
                    "transport,rm,hot,serial=info[:4]",
                    "if serial!=expected or transport!='usb' or (rm!='1' and hot!='1'): raise SystemExit('La identidad de la USB cambió')",
                    "tree=run(['lsblk','-nrpo','NAME,TYPE,FSTYPE',disk]).splitlines()",
                    "matches=[x.split() for x in tree if len(x.split())>=3 and x.split()[0]==part and x.split()[1]=='part']",
                    "if len(matches)!=1 or matches[0][2].lower()!=fs: raise SystemExit('La partición o el formato cambió; no se modificó')",
                    "if fs not in ('vfat','exfat','ntfs'): raise SystemExit('Formato no compatible')",
                    "if not label or label in ('.','..') or re.search(r'[\\\\/:*?\"<>|\\x00-\\x1f]',label) or label.startswith(' ') or label.endswith('.'): raise SystemExit('Nombre no válido')",
                    "limit={'vfat':11,'exfat':15,'ntfs':128}[fs]",
                    "if len(label.encode('utf-16-le'))//2>limit: raise SystemExit('El nombre supera el límite del formato')",
                    "mounted=run(['findmnt','-rn','-S',part,'-o','TARGET'])",
                    "if mounted: run(['umount','--',part])",
                    "cmd={'vfat':['/usr/sbin/fatlabel',part,label],'exfat':['/usr/sbin/exfatlabel',part,label],'ntfs':['/usr/sbin/ntfslabel',part,label]}[fs]",
                    "run(cmd)",
                    "actual=run(['blkid','-s','LABEL','-o','value',part])",
                    "if actual.casefold()!=label.casefold(): raise SystemExit('La etiqueta no pasó la verificación')",
                    "print(part)"
                ]
                result = subprocess.run(
                    ["pkexec", "/usr/bin/python3", "-c", "\n".join(code), disk, part, expected_serial, expected_fs, label],
                    capture_output=True, text=True, timeout=90
                )
                if result.returncode != 0:
                    detail = (result.stderr or result.stdout or "No se pudo cambiar el nombre.").strip()
                    error = "Autorización cancelada." if "dismissed" in detail.lower() else detail[-600:]
                else:
                    mounted = subprocess.run(["udisksctl", "mount", "--block-device", part],
                                             capture_output=True, text=True, timeout=30)
                    if mounted.returncode != 0:
                        detail = (mounted.stderr or mounted.stdout or "").strip()
                        error = "ETIQUETA_OK:MOUNT_ERROR:" + (detail[-400:] or "No se pudo montar automáticamente.")
            except (OSError, subprocess.SubprocessError, RuntimeError, ValueError) as exc:
                error = str(exc)
            finally:
                self._drive_checking.discard(disk)
                self.driveRenameFinished.emit(disk, error)
                self._request_drives_refresh()

        threading.Thread(target=run, daemon=True, name="DevCenterX-usb-rename").start()

    @pyqtSlot(str, str)
    def resetUsb(self, disk, expected_serial):
        disk, expected_serial = str(disk or ""), str(expected_serial or "")
        if not self._known_usb_disk(disk, expected_serial):
            self.driveResetFinished.emit(disk, "Unidad no reconocida. No se realizó ningún cambio.")
            return
        if disk in self._drive_resetting or disk in self._drive_checking:
            self.driveResetFinished.emit(disk, "Ya hay una operación en curso para esta unidad.")
            return
        self._drive_resetting.add(disk)

        def run():
            error = ""
            try:
                info = subprocess.run(
                    ["lsblk", "-bdnro", "TRAN,RM,HOTPLUG,SIZE,SERIAL", disk],
                    capture_output=True, text=True, timeout=5, check=True
                ).stdout.split()
                if len(info) < 5:
                    raise RuntimeError("No se pudieron leer los datos físicos de la unidad.")
                transport, removable, hotplug, raw_size, serial = info[:5]
                size = int(raw_size)
                if serial != expected_serial or transport != "usb" or (removable != "1" and hotplug != "1"):
                    raise RuntimeError("La identidad del USB cambió; se canceló el restablecimiento.")
                if serial == "2N382LQK9DYC" or disk == "/dev/sda" or size <= 0 or size > 256 * 1024**3:
                    raise RuntimeError("Unidad protegida por identidad o capacidad; no se permite restablecerla.")
                # El desmontaje se realiza dentro del único paso pkexec, para
                # evitar una segunda autorización de UDisks antes de formatear.
                label = "DCX" + str(max(1, round(size / (1024**3)))) + "G"
                code = [
                    "import os,re,subprocess,sys,time",
                    "disk,expected,label=sys.argv[1:4]",
                    "env=os.environ.copy(); env['PATH']='/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'",
                    "def run(args):",
                    " p=subprocess.run(args,capture_output=True,text=True,env=env)",
                    " if p.returncode: raise SystemExit((p.stderr or p.stdout or 'Falló la operación').strip())",
                    " return p.stdout.strip()",
                    "if not re.fullmatch(r'/dev/sd[a-z]+',disk): raise SystemExit('Ruta no permitida')",
                    "name=os.path.basename(disk); root=os.path.join('/sys/block',name)",
                    "if not os.path.isdir(root): raise SystemExit('USB desconectado')",
                    "with open(os.path.join(root,'removable')) as f:",
                    " if f.read().strip()!='1': raise SystemExit('No es un disco extraíble')",
                    "info=run(['lsblk','-bdnro','TRAN,RM,HOTPLUG,SIZE,SERIAL',disk]).split()",
                    "if len(info)<5: raise SystemExit('No se pudo verificar identidad')",
                    "transport,rm,hot,size,serial=info[:5]",
                    "if serial!=expected or transport!='usb' or (rm!='1' and hot!='1'): raise SystemExit('La identidad del USB no coincide')",
                    "if serial=='2N382LQK9DYC' or disk=='/dev/sda' or int(size)<=0 or int(size)>256*1024**3: raise SystemExit('Unidad protegida')",
                    "tree=run(['lsblk','-nrpo','NAME,TYPE',disk]).splitlines()",
                    "parts=[x.split()[0] for x in tree if len(x.split())>=2 and x.split()[1]=='part']",
                    "for part in parts:",
                    " if run(['findmnt','-rn','-S',part,'-o','TARGET']): run(['umount','--',part])",
                    "run(['wipefs','--all','--force',disk])",
                    "run(['parted','--script',disk,'mklabel','gpt'])",
                    "run(['parted','--script',disk,'mkpart','primary','1MiB','100%'])",
                    "for attempt in range(3):",
                    " subprocess.run(['partprobe',disk],capture_output=True,text=True,env=env)",
                    " subprocess.run(['blockdev','--rereadpt',disk],capture_output=True,text=True,env=env)",
                    " subprocess.run(['udevadm','trigger','--subsystem-match=block','--sysname-match='+name],capture_output=True,text=True,env=env)",
                    " subprocess.run(['udevadm','settle','--timeout=10'],capture_output=True,text=True,env=env)",
                    " parts=[]",
                    " for probe in range(20):",
                    "  tree=run(['lsblk','-nrpo','NAME,TYPE',disk]).splitlines()",
                    "  parts=[x.split()[0] for x in tree if len(x.split())>=2 and x.split()[1]=='part']",
                    "  if len(parts)==1: break",
                    "  time.sleep(0.4)",
                    " if len(parts)==1: break",
                    "if len(parts)!=1: raise SystemExit('No apareció la partición nueva después de actualizar el dispositivo')",
                    "part=parts[0]; run(['mkfs.exfat','-L',label,part])",
                    "run(['udevadm','settle','--timeout=10'])",
                    "if run(['blkid','-p','-s','TYPE','-o','value',part])!='exfat': raise SystemExit('Falló la verificación exFAT')",
                    "if run(['blkid','-p','-s','LABEL','-o','value',part])!=label: raise SystemExit('La etiqueta no coincide')",
                    "print(part)"
                ]
                result = subprocess.run(
                    ["pkexec", "/usr/bin/python3", "-c", "\n".join(code), disk, expected_serial, label],
                    capture_output=True, text=True, timeout=180
                )
                if result.returncode != 0:
                    detail = (result.stderr or result.stdout or "No se pudo completar el restablecimiento.").strip()
                    low_detail = detail.lower()
                    if "dismissed" in low_detail:
                        error = "Autorización cancelada. No se restableció."
                    elif "target is busy" in low_detail or "device or resource busy" in low_detail:
                        error = "USB_EN_USO"
                    else:
                        error = detail[-700:]
                else:
                    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
                    part = lines[-1] if lines else ""
                    if not part:
                        raise RuntimeError("El formato terminó, pero no se identificó la partición.")
                    self._request_drives_refresh()
                    mounted = subprocess.run(["udisksctl", "mount", "--block-device", part],
                                             capture_output=True, text=True, timeout=30)
                    if mounted.returncode != 0:
                        detail = (mounted.stderr or mounted.stdout or "").strip()
                        error = "FORMATO_OK:MOUNT_ERROR:" + (detail[-500:] or "No se pudo montar automáticamente.")
            except (OSError, subprocess.SubprocessError, RuntimeError, ValueError) as exc:
                error = str(exc)
            finally:
                self._drive_resetting.discard(disk)
                self.driveResetFinished.emit(disk, error)
                self._request_drives_refresh()

        threading.Thread(target=run, daemon=True, name="DevCenterX-usb-reset").start()

    # ------------------------------------------------------------------ cofres cifrados
    @pyqtProperty("QVariant", notify=vaultsChanged)
    def vaults(self):
        return self._vault_manager.list()

    @pyqtProperty(bool, notify=vaultsChanged)
    def vaultAvailable(self):
        return self._vault_manager.available()

    @pyqtProperty(bool, notify=vaultBusyChanged)
    def vaultBusy(self):
        return self._vault_busy

    @pyqtProperty(str, notify=vaultMessageChanged)
    def vaultMessage(self):
        return self._vault_message

    def _lock_vaults_on_exit(self):
        """Bloquea los cofres montados al cerrar la aplicación sin desmontaje forzado."""
        failures = self._vault_manager.lock_owned_vaults()
        for message in failures:
            print("[DevCenterX Files] No se pudo bloquear un cofre propio al salir: "
                  + message, file=sys.stderr)

    def _vault_progress_changed(self, message):
        self._vault_message = str(message or "")
        self.vaultMessageChanged.emit()

    def _vault_operation_done(self, success, message):
        self._vault_busy = False
        self.vaultBusyChanged.emit()
        self._vault_message = str(message or "")
        if not success and self._vault_manager.recovery_message:
            self._vault_message += " " + self._vault_manager.recovery_message
        self.vaultMessageChanged.emit()
        self.vaultsChanged.emit()
        if success:
            self.toast.emit(self._vault_message or "Operación del cofre completada.")
        else:
            self.toast.emit(self._vault_message or "No se pudo completar la operación del cofre.")

    @staticmethod
    def _wipe_secret(secret):
        if isinstance(secret, bytearray):
            for index in range(len(secret)):
                secret[index] = 0

    def _start_vault_operation(self, title, operation, secret=None):
        if self._vault_busy:
            self._wipe_secret(secret)
            self.toast.emit("Ya hay una operación del cofre en curso.")
            return
        self._vault_busy = True
        self.vaultBusyChanged.emit()
        self._vault_message = title
        self.vaultMessageChanged.emit()

        def worker():
            success = False
            message = ""
            try:
                operation()
                success = True
                message = title
            except VaultError as exc:
                message = str(exc)
            except (OSError, subprocess.SubprocessError, RuntimeError, ValueError) as exc:
                message = "Error del cofre: " + str(exc)
            except Exception as exc:
                message = "Error inesperado del cofre: " + str(exc)
            finally:
                self._wipe_secret(secret)
            self._vaultOperationFinished.emit(success, message)

        threading.Thread(target=worker, daemon=True, name="DevCenterX-vault").start()

    @pyqtSlot(str, str, str)
    def createVault(self, name, password, confirmation):
        password = str(password or "")
        confirmation = str(confirmation or "")
        if password != confirmation:
            self.toast.emit("Las contraseñas no coinciden.")
            return
        if len(password.encode("utf-8")) < 12:
            self.toast.emit("Usa una contraseña de al menos 12 caracteres; recomendamos 16 o más.")
            return
        secret = bytearray(password.encode("utf-8"))
        password = confirmation = ""
        self._start_vault_operation(
            "Creando y desbloqueando el cofre…",
            lambda: self._vault_manager.create(str(name or "Cofre principal"), secret),
            secret,
        )

    @pyqtSlot(str, str)
    def unlockVault(self, vault_id, password):
        password = str(password or "")
        if not password:
            self.toast.emit("Escribe la contraseña del cofre.")
            return
        secret = bytearray(password.encode("utf-8"))
        password = ""
        self._start_vault_operation(
            "Desbloqueando cofre…",
            lambda: self._vault_manager.unlock(str(vault_id), secret),
            secret,
        )

    @pyqtSlot(str)
    def lockVault(self, vault_id):
        self._start_vault_operation(
            "Bloqueando cofre…",
            lambda: self._vault_manager.lock(str(vault_id)),
        )

    @pyqtSlot(str, str, str)
    def protectFolder(self, folder, password, confirmation):
        folder = str(folder or "")
        password = str(password or "")
        confirmation = str(confirmation or "")
        if password != confirmation:
            self.toast.emit("Las contraseñas no coinciden.")
            return
        if len(password.encode("utf-8")) < 12:
            self.toast.emit("Usa una contraseña de al menos 12 caracteres; recomendamos 16 o más.")
            return
        secret = bytearray(password.encode("utf-8"))
        password = confirmation = ""
        self._start_vault_operation(
            "Preparando la ruta protegida…",
            lambda: self._vault_manager.protect_folder(
                folder, secret, progress=self._vaultProgress.emit
            ),
            secret,
        )

    # ------------------------------------------------------------------ carpetas
    _ext_cache = {}

    def _entry_obj(self, path, st=None, name=None, origin=""):
        try:
            st = st if st is not None else os.lstat(path)
        except OSError:
            st = None
        is_symlink = bool(st and stat.S_ISLNK(st.st_mode))
        target_st = None
        if is_symlink:
            try:
                target_st = os.stat(path)
            except OSError:
                target_st = None
        is_dir = bool(target_st and stat.S_ISDIR(target_st.st_mode)) if is_symlink else bool(st and stat.S_ISDIR(st.st_mode))
        name = name if name is not None else (os.path.basename(path) or path)
        if is_dir:
            ctype, icon, desc = "inode/directory", "folder,text-x-generic", "Carpeta"
            thumb = ""
        else:
            ext = os.path.splitext(name)[1].lower()
            # Sin extensión el tipo se adivina por nombre/contenido: no
            # cachear bajo "" o todos heredarían el tipo del primero.
            cached = self._ext_cache.get(ext) if ext else None
            if cached is None:
                ctype = content_type(path, False)
                if ext == ".sh":
                    icon = "devcenterx-shell-script,text-x-script,text-x-generic"
                    desc = "Script de shell"
                else:
                    icon = ",".join((*icon_names(ctype), "text-x-generic"))
                    desc = content_description(ctype)
                cached = (ctype, icon, desc, ctype in THUMB_TYPES,
                          ctype == "application/pdf" or ctype.startswith("video/"))
                if ext and len(self._ext_cache) < 1024:
                    self._ext_cache[ext] = cached
            ctype, icon, desc, is_thumb, is_cached_thumb = cached
            # Iconos MT5 solo dentro de su raíz (prefijo, sin commonpath por archivo).
            if ext in METATRADER_FILE_ICONS and path.startswith(str(METATRADER_ICON_ROOT) + os.sep):
                mt5_icon = METATRADER_FILE_ICONS.get(ext, "")
                if mt5_icon:
                    icon = mt5_icon + ",text-x-generic"
            thumb = ""
            if is_thumb:
                thumb = "image://thumb/" + urllib.parse.quote(path)
            elif is_cached_thumb:
                cached_thumb = thumb_cache(path)
                thumb = "file://" + cached_thumb if cached_thumb else ""
        if is_symlink:
            desc = ("Enlace simbólico a carpeta" if is_dir
                    else "Enlace simbólico roto" if target_st is None
                    else "Enlace simbólico")
        return Entry(name=name, path=path, dir=is_dir,
                     size=st.st_size if st and not is_dir else 0,
                     mtime=st.st_mtime if st else 0,
                     hidden=name.startswith("."), icon=icon, thumb=thumb,
                     desc=desc, type=ctype, symlink=is_symlink,
                     broken=bool(is_symlink and target_st is None), origin=origin)

    def _entry(self, path, st=None, name=None):
        return self._entry_obj(path, st, name).to_dict()

    @pyqtSlot()
    def cancelList(self):
        """Invalida recorridos antiguos al cambiar de vista o carpeta."""
        self._list_seq += 1
        self._dir_timer.stop()
        self._pending_dir = ""
        old = self.watcher.directories()
        if old:
            self.watcher.removePaths(old)

    @pyqtSlot()
    def cancelSearch(self):
        """Detiene búsquedas anteriores cuando ya no son la vista activa."""
        self._search_token += 1

    @pyqtSlot(str, result=int)
    @pyqtSlot(str, bool, result=int)
    def list(self, path, soft=False):
        """Lee una carpeta en segundo plano; la ventana nunca espera al disco."""
        self._list_seq += 1
        token = self._list_seq

        old = self.watcher.directories()
        if old:
            self.watcher.removePaths(old)
        if os.path.isdir(path):
            self.watcher.addPath(path)
        if not soft:
            self._entries_model.clear()
        cached_items = self._quick_cached_directory(path)
        if cached_items is not None:
            self._model_replace(cached_items)
            QTimer.singleShot(0, lambda t=token, p=path:
                              self.directoryLoaded.emit(t, p, ""))
            self._refresh_cached_directory(path, token)
            return token

        def scan():
            items, error = [], ""
            emitted = 0
            # Lotes grandes o por tiempo: cada lote resetea el modelo en QML,
            # así que 100 lotes pequeños costaban más que leer el disco.
            batch_size = 4096
            last_emit = time.monotonic()
            try:
                with os.scandir(path) as entries:
                    for index, entry in enumerate(entries):
                        # Cancela recorridos antiguos al cambiar rápido de carpeta.
                        if index % 64 == 0 and token != self._list_seq:
                            return
                        if index % 2048 == 2047:
                            time.sleep(0)  # cede el GIL a la ventana
                        try:
                            st = entry.stat(follow_symlinks=False)
                        except OSError as exc:
                            if exc.errno in (errno.EIO, errno.ENODEV, getattr(errno, "ESTALE", -1), errno.ETIMEDOUT):
                                raise
                            if exc.errno in (errno.EACCES, errno.EPERM):
                                raise PermissionError(exc.errno, exc.strerror, entry.path)
                            continue
                        items.append(self._entry_obj(entry.path, st, entry.name))
                        # Alimenta GridView/ListView por tandas sin esperar a recorrer
                        # decenas o cientos de miles de entradas.
                        pending = len(items) - emitted
                        if token == self._list_seq and (pending >= batch_size
                                or (pending >= 512 and time.monotonic() - last_emit >= 0.3)):
                            batch = items[emitted:]
                            self.directoryBatch.emit(token, path, len(items), False)
                            if not soft:
                                self._modelBatch.emit(batch)
                            emitted = len(items)
                            last_emit = time.monotonic()
            except PermissionError:
                # Si se necesita el auxiliar privilegiado, sustituimos cualquier lectura
                # parcial y pedimos al cliente QML que descarte las tandas anteriores.
                if emitted and token == self._list_seq:
                    self.directoryBatch.emit(token, path, 0, True)
                    if not soft:
                        self._modelReplace.emit([])
                items.clear()
                emitted = 0
                if self._privileged_ready:
                    try:
                        result = self._privileged_request({"op": "list", "path": path})
                        for info in result.get("entries", []):
                            st = SimpleNamespace(
                                st_mode=int(info["mode"]),
                                st_size=int(info["size"]),
                                st_mtime=float(info["mtime"]),
                            )
                            items.append(self._entry_obj(info["path"], st, info["name"]))
                            if len(items) - emitted >= batch_size and token == self._list_seq:
                                batch = items[emitted:emitted + batch_size]
                                self.directoryBatch.emit(token, path, emitted + len(batch), False)
                                if not soft:
                                    self._modelBatch.emit(batch)
                                emitted += batch_size
                    except Exception as exc:
                        error = f"No se pudo abrir con acceso protegido: {getattr(exc, 'strerror', None) or exc}"
                else:
                    error = "Usa «Autorizar acceso protegido» desde el menú para solicitar permisos para esta carpeta."
            except FileNotFoundError:
                error = "La carpeta o unidad ya no está disponible."
            except NotADirectoryError:
                error = "La ruta ya no es una carpeta."
            except OSError as exc:
                if exc.errno in (errno.EIO, errno.ENODEV, getattr(errno, "ESTALE", -1), errno.ETIMEDOUT):
                    error = "La unidad dejó de responder o se desconectó. Comprueba que siga montada."
                else:
                    error = f"No se pudo abrir: {exc.strerror or str(exc)}"

            if token == self._list_seq and not error and emitted < len(items):
                batch = items[emitted:]
                self.directoryBatch.emit(token, path, len(items), False)
                if not soft:
                    self._modelBatch.emit(batch)
                emitted = len(items)
            if token == self._list_seq:
                if not error:
                    self._cache_quick_directory(path, items)
                if error:
                    if not soft:
                        self._modelReplace.emit([])
                elif soft:
                    self._modelReplaceIfChanged.emit(items)
                else:
                    self._modelFinish.emit()
                self.directoryLoaded.emit(token, path, error)

        threading.Thread(target=scan, daemon=True, name=f"DevCenterX-list-{token}").start()
        return token

    def _watch_dir_is_suppressed(self, path):
        normalized = os.path.normpath(os.path.abspath(str(path)))
        with self._watch_suppression_lock:
            suppressed = normalized in self._suppressed_watch_dirs
        if suppressed:
            with self._quick_cache_lock:
                self._quick_cache.pop(_folder_path_key(normalized), None)
        return suppressed

    def _release_watch_suppression(self, directories):
        with self._watch_suppression_lock:
            self._suppressed_watch_dirs.difference_update(directories)

    def _debounce_dir(self, p):
        if self._watch_dir_is_suppressed(p):
            normalized = os.path.normpath(os.path.abspath(str(p)))
            if self._pending_dir and os.path.normpath(os.path.abspath(self._pending_dir)) == normalized:
                self._dir_timer.stop()
                self._pending_dir = ""
            return
        self._pending_dir = p
        self._dir_timer.start()

    def _emit_dir(self):
        pending = self._pending_dir
        self._pending_dir = ""
        if not pending or self._watch_dir_is_suppressed(pending):
            return
        with self._quick_cache_lock:
            self._quick_cache.pop(_folder_path_key(pending), None)
        self.dirChanged.emit(pending)

    @pyqtSlot(str, result=bool)
    def isDir(self, path):
        path = os.path.expanduser(path)
        if os.path.isdir(path):
            return True
        if self._privileged_ready:
            try:
                return bool(self._privileged_request({"op": "is_dir", "path": path}).get("is_dir"))
            except OSError:
                return False
        return False

    @pyqtSlot(str, result=str)
    def expand(self, path):
        p = os.path.expanduser(path.strip())
        return os.path.normpath(p) if p else ""

    @pyqtSlot(str, result="QVariant")
    def crumbs(self, path):
        """Partes de la ruta para la barra: dentro de tu carpeta personal parte de tu nombre."""
        p = Path(path)
        try:
            rel = p.relative_to(HOME)
            parts = [{"name": (os.environ.get("DEVCENTERX_FILES_NAME") or HOME.name), "path": str(HOME)}]
            cur = HOME
        except ValueError:
            rel = p.relative_to("/") if p.is_absolute() else Path(*[x for x in p.parts if x not in ("", ".", "..")])
            parts = [{"name": "DevCenterX", "path": "/"}]
            cur = Path("/")
        for part in rel.parts:
            cur = cur / part
            parts.append({"name": part, "path": str(cur)})
        return parts

    @pyqtSlot(str, result=str)
    def parentOf(self, path):
        return str(Path(path).parent)

    @pyqtSlot(str, result="QVariant")
    def info(self, path):
        e = self._entry(path)
        e["sizeText"] = human_size(e["size"]) if not e["dir"] else ""
        e["date"] = self.dateText(e["mtime"])
        try:
            st = os.lstat(path)
            e["permissions"] = stat.filemode(st.st_mode) + f" ({stat.S_IMODE(st.st_mode):o})"
            try:
                e["owner"] = pwd.getpwuid(st.st_uid).pw_name
            except (KeyError, OverflowError):
                e["owner"] = str(st.st_uid)
        except OSError:
            e["permissions"] = ""; e["owner"] = ""
        e["freeText"] = ""
        if e["dir"] and not self._is_mtp_path(str(path)):
            try:
                usage = shutil.disk_usage(path)
                e["freeText"] = f"{human_size(usage.free)} libres de {human_size(usage.total)}"
            except OSError:
                pass
        return e

    @pyqtSlot(str)
    def requestChecksum(self, path):
        """SHA-256 bajo demanda en segundo plano, sin seguir enlaces."""
        path = os.path.abspath(os.path.expanduser(str(path or "")))
        def work():
            try:
                fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0))
                try:
                    st = os.fstat(fd)
                    if not stat.S_ISREG(st.st_mode):
                        raise ValueError("Solo se puede calcular el SHA-256 de un archivo normal.")
                    digest = _sha256_fd(fd, st.st_size)
                    after = os.fstat(fd)
                    if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (st.st_size, st.st_mtime_ns, st.st_ctime_ns):
                        raise OSError(errno.EBUSY, "El archivo cambió mientras se calculaba el SHA-256")
                finally:
                    os.close(fd)
                self.checksumReady.emit(path, digest, "")
            except (OSError, ValueError) as exc:
                self.checksumReady.emit(path, "", getattr(exc, "strerror", None) or str(exc))
        threading.Thread(target=work, daemon=True, name="DevCenterX-checksum").start()

    @pyqtSlot(str)
    def requestFolderSize(self, path):
        """Calcula el tamaño recursivo sin bloquear la interfaz y descarta solicitudes antiguas."""
        path = os.path.abspath(os.path.expanduser(str(path or ""))) if path else ""
        with self._folder_size_lock:
            self._folder_size_generation += 1
            generation = self._folder_size_generation
        if not path or not os.path.isdir(path):
            return

        def work():
            total = 0
            errors = 0
            pending = [path]
            while pending:
                with self._folder_size_lock:
                    if generation != self._folder_size_generation:
                        return
                current = pending.pop()
                try:
                    with os.scandir(current) as entries:
                        for entry in entries:
                            try:
                                info = entry.stat(follow_symlinks=False)
                            except OSError:
                                errors += 1
                                continue
                            if stat.S_ISDIR(info.st_mode):
                                pending.append(entry.path)
                            elif stat.S_ISREG(info.st_mode):
                                total += info.st_size
                except OSError:
                    errors += 1
            result = human_size(total)
            if errors:
                result = ("≥ " if total else "") + result if total else "No disponible"
            self._folderSizeFinished.emit(generation, path, result)

        threading.Thread(target=work, daemon=True,
                         name=f"DevCenterX-folder-size-{generation}").start()

    @pyqtSlot(int, str, str)
    def _folder_size_finished(self, generation, path, result):
        with self._folder_size_lock:
            if generation != self._folder_size_generation:
                return
        self.folderSizeReady.emit(path, result)

    @pyqtSlot(float, result=str)
    def dateText(self, mtime):
        if not mtime:
            return ""
        t = time.localtime(mtime)
        now = time.localtime()
        hm = time.strftime("%H:%M", t)
        days = (time.mktime(now[:3] + (0, 0, 0, 0, 0, -1)) - time.mktime(t[:3] + (0, 0, 0, 0, 0, -1))) / 86400
        if days < 1:
            return "Hoy, " + hm
        if days < 2:
            return "Ayer, " + hm
        months = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sept", "oct", "nov", "dic"]
        if t.tm_year == now.tm_year:
            return f"{t.tm_mday} {months[t.tm_mon - 1]}, {hm}"
        return f"{t.tm_mday} {months[t.tm_mon - 1]} {t.tm_year}"

    @pyqtSlot(float, result=str)
    def sizeText(self, n):
        return human_size(int(n))

    @pyqtSlot("QVariant", result=str)
    def totalSize(self, paths):
        paths = paths.toVariant() if hasattr(paths, "toVariant") else paths
        total = 0
        for p in paths or []:
            try:
                if os.path.isfile(p):
                    total += os.path.getsize(p)
            except OSError:
                pass
        return human_size(total)

    # ------------------------------------------------------------------ abrir
    @pyqtSlot("QVariant")
    def open(self, paths):
        paths = paths.toVariant() if hasattr(paths, "toVariant") else paths
        for original_path in paths or []:
            try:
                path = os.path.abspath(os.path.expanduser(str(original_path)))
                if path.lower().endswith(".desktop") and not os.access(path, os.X_OK):
                    self.toast.emit("Ese lanzador .desktop no está marcado como ejecutable de confianza; no se ejecutó. Puedes revisarlo con «Abrir con» un editor de texto.")
                    continue
                exists = os.path.lexists(path)
                privileged_file = False
                if self._privileged_ready and (not exists or not os.access(path, os.R_OK)):
                    info = self._privileged_request({"op": "is_dir", "path": path})
                    exists = True
                    privileged_file = not bool(info.get("is_dir"))
                if not exists:
                    self.toast.emit(f"Ya no existe: {os.path.basename(path)}")
                    continue
                if privileged_file and not os.access(path, os.R_OK):
                    path = self._privileged_request({"op": "open_copy", "path": path})["path"]
                try:
                    Gio.AppInfo.launch_default_for_uri(Gio.File.new_for_path(path).get_uri(), None)
                except GLib.Error:
                    subprocess.Popen(["xdg-open", path], start_new_session=True,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (OSError, GLib.Error, ValueError) as exc:
                self.toast.emit(f"No se pudo abrir: {getattr(exc, 'strerror', None) or exc}")

    @staticmethod
    def _parse_deb_control(text):
        fields = {}
        current = ""
        for line in str(text or "").splitlines():
            if line[:1].isspace() and current:
                fields[current] = fields.get(current, "") + "\n" + line[1:]
            elif ":" in line:
                key, value = line.split(":", 1)
                current = key.strip()
                fields[current] = value.strip()
        return fields

    @staticmethod
    def _deb_compare(candidate, installed, relation):
        if not installed:
            return False
        result = subprocess.run(
            ["/usr/bin/dpkg", "--compare-versions", candidate, relation, installed],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8,
        )
        return result.returncode == 0

    def _inspect_deb_worker(self, path):
        try:
            result = subprocess.run(
                ["/usr/bin/dpkg-deb", "--field", path], capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=45,
            )
            if result.returncode != 0:
                raise RuntimeError((result.stderr or result.stdout or "El archivo no es un paquete Debian válido").strip()[-1600:])
            fields = self._parse_deb_control(result.stdout)
            package = fields.get("Package", "").strip()
            version = fields.get("Version", "").strip()
            architecture = fields.get("Architecture", "").strip()
            if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*(?::[a-z0-9-]+)?", package):
                raise ValueError("El paquete no contiene un nombre Debian válido")
            if not version or not architecture:
                raise ValueError("El paquete no declara versión o arquitectura")

            native = subprocess.run(
                ["/usr/bin/dpkg", "--print-architecture"], capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=8,
            ).stdout.strip()
            foreign = subprocess.run(
                ["/usr/bin/dpkg", "--print-foreign-architectures"], capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=8,
            ).stdout.splitlines()
            architecture_ok = architecture in ("all", native, *[x.strip() for x in foreign if x.strip()])

            installed_result = subprocess.run(
                ["/usr/bin/dpkg-query", "-W", "-f=${db:Status-Abbrev}\\t${Version}", package],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=12,
            )
            installed_status = installed_result.stdout.strip().split("\t", 1)
            installed = installed_status[1].strip() if len(installed_status) == 2 and installed_status[0].startswith("ii") else ""
            if not installed:
                action = "new"
                action_label = "Instalar paquete nuevo"
            elif self._deb_compare(version, installed, "gt"):
                action = "upgrade"
                action_label = "Actualizar aplicación"
            elif self._deb_compare(version, installed, "lt"):
                action = "downgrade"
                action_label = "Versión anterior"
            else:
                action = "same"
                action_label = "Ya está instalada esta versión"

            env = os.environ.copy()
            env["LC_ALL"] = "C"
            simulation = subprocess.run(
                ["/usr/bin/apt-get", "-s", "--no-remove", "install", path],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=150, env=env,
            )
            plan_text = (simulation.stdout or "") + ("\n" + simulation.stderr if simulation.stderr else "")
            plan_text = plan_text.strip()
            if len(plan_text) > 16000:
                plan_text = plan_text[:16000] + "\n… salida recortada …"
            counts = None
            for line in reversed(plan_text.splitlines()):
                match = re.search(r"(\d+) upgraded, (\d+) newly installed, (\d+) to remove and (\d+) not upgraded", line)
                if match:
                    counts = tuple(int(x) for x in match.groups())
                    break
            if counts is None:
                counts = (0, 0, 0, 0)
            upgraded, newly_installed, removed, not_upgraded = counts
            changes = upgraded + newly_installed
            summary = f"{upgraded} actualización(es), {newly_installed} instalación(es) nueva(s), {removed} eliminación(es)"
            can_install = bool(simulation.returncode == 0 and architecture_ok and action != "downgrade" and changes > 0 and removed == 0)
            if not architecture_ok:
                warning = f"Arquitectura incompatible: este sistema usa {native} y el paquete es {architecture}."
            elif action == "downgrade":
                warning = "El archivo contiene una versión anterior a la instalada. La instalación se bloquea para evitar una degradación accidental."
            elif simulation.returncode != 0:
                warning = "APT no pudo resolver la operación. Revisa el plan y las dependencias antes de continuar."
            elif removed:
                warning = "APT propone eliminar paquetes; DevCenterX Files bloquea operaciones que retiren software."
            elif not changes:
                warning = "El sistema no necesita cambios para este paquete."
            else:
                warning = ""
            info = {
                "package": package, "version": version, "architecture": architecture,
                "maintainer": fields.get("Maintainer", ""),
                "section": fields.get("Section", ""),
                "description": fields.get("Description", "").strip(),
                "depends": fields.get("Depends", ""),
                "recommends": fields.get("Recommends", ""),
                "installedVersion": installed,
                "action": action, "actionLabel": action_label,
                "planOk": simulation.returncode == 0,
                "canInstall": can_install,
                "planSummary": summary,
                "planText": plan_text,
                "warning": warning,
                "nativeArchitecture": native,
            }
            self.debInfoReady.emit(path, info, "")
        except Exception as exc:
            self.debInfoReady.emit(path, {}, str(exc) or type(exc).__name__)

    @pyqtSlot(str)
    def inspectDeb(self, path):
        """Inspecciona un .deb y simula dependencias sin instalar ni modificar el sistema."""
        try:
            canonical = os.path.realpath(os.path.abspath(os.path.expanduser(path)))
            if not canonical.lower().endswith(".deb") or not os.path.isfile(canonical) or not os.access(canonical, os.R_OK):
                raise ValueError("Selecciona un archivo .deb legible y válido")
        except (OSError, ValueError) as exc:
            self.debInfoReady.emit(str(path), {}, str(exc))
            return
        threading.Thread(target=self._inspect_deb_worker, args=(canonical,), daemon=True,
                         name="DevCenterX-deb-inspect").start()

    def _install_deb_worker(self, path, package, version, architecture):
        result = {}
        error = ""
        try:
            if not self._privileged_ready:
                raise PermissionError("Autoriza la operación desde la ventana de instalación")
            result = self._privileged_request({
                "op": "deb_install", "path": path, "package": package,
                "version": version, "architecture": architecture,
            })
            if int(result.get("exit_code", 1)) != 0:
                output = str(result.get("output", ""))
                error = "APT no pudo completar la instalación. " + (output.strip().splitlines()[-1] if output.strip() else "Revisa el registro de la operación.")
        except Exception as exc:
            error = str(exc) or type(exc).__name__
        finally:
            with self._deb_install_state_lock:
                self._deb_install_busy = False
            self.debInstallFinished.emit(path, result, error)

    @pyqtSlot(str, str, str, str)
    def installDeb(self, path, package, version, architecture):
        """Instala el paquete local tras la autorización explícita del usuario."""
        if not self._privileged_ready:
            self.toast.emit("Autoriza la instalación antes de continuar")
            return
        with self._deb_install_state_lock:
            if self._deb_install_busy:
                return
            self._deb_install_busy = True
        canonical = os.path.realpath(os.path.abspath(os.path.expanduser(path)))
        threading.Thread(
            target=self._install_deb_worker,
            args=(canonical, str(package), str(version), str(architecture)),
            daemon=True, name="DevCenterX-deb-install",
        ).start()

    @pyqtSlot(str, result="QVariant")
    def appsFor(self, path):
        try:
            return self._apps_for(path)
        except Exception:
            return []

    def _apps_for(self, path):
        ctype = content_type(path, os.path.isdir(path))
        out, seen = [], set()
        default = Gio.AppInfo.get_default_for_type(ctype, False)
        apps = ([default] if default else []) + list(Gio.AppInfo.get_all_for_type(ctype))
        for a in apps:
            if not a or a.get_id() in seen or not a.should_show():
                continue
            seen.add(a.get_id())
            icon = a.get_icon()
            names = icon.get_names() if icon and hasattr(icon, "get_names") else ["application-x-executable"]
            out.append({"id": a.get_id(), "name": a.get_name(), "icon": ",".join(names + ["application-x-executable"]),
                        "default": default is not None and a.get_id() == default.get_id()})
        return out[:12]

    @pyqtSlot(str, "QVariant", bool)
    def openWith(self, app_id, paths, make_default):
        paths = paths.toVariant() if hasattr(paths, "toVariant") else paths
        try:
            safe_paths = []
            for original in paths or []:
                path = original
                if self._privileged_ready and (not os.path.lexists(path) or not os.access(path, os.R_OK)):
                    info = self._privileged_request({"op": "is_dir", "path": path})
                    if not info.get("is_dir"):
                        path = self._privileged_request({"op": "open_copy", "path": path})["path"]
                safe_paths.append(path)
            if not re.fullmatch(r"[A-Za-z0-9_.-]+\.desktop", str(app_id or "")):
                raise ValueError("Aplicación no válida")
            app = Gio.DesktopAppInfo.new(app_id)
            if app is None:
                raise ValueError("Esa aplicación ya no está instalada")
            app.launch([Gio.File.new_for_path(p) for p in safe_paths], None)
            if make_default and paths:
                app.set_as_default_for_type(content_type(paths[0], os.path.isdir(paths[0])))
        except (GLib.Error, TypeError, OSError, ValueError, AttributeError) as e:
            self.toast.emit(f"No se pudo abrir: {getattr(e, 'strerror', None) or e}")

    @pyqtSlot(str)
    def terminal(self, folder):
        folder = os.path.abspath(os.path.expanduser(str(folder or "")))
        if not os.path.isdir(folder):
            self.toast.emit("Esa carpeta ya no está disponible")
            return
        # Evita que una configuración global rota de Kitty impida abrir la terminal.
        try:
            subprocess.Popen(["kitty", "--config", "NONE", "--directory", folder],
                             start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            self.toast.emit(f"No se pudo abrir la terminal: {exc.strerror or exc}")

    @pyqtSlot(str)
    def executeShellScript(self, path):
        """Ejecuta un .sh en Kitty, mostrando la salida y manteniendo la ventana abierta."""
        try:
            if not path.lower().endswith(".sh") or not os.path.isfile(path):
                self.toast.emit("Selecciona un archivo .sh válido")
                return
            script = os.path.realpath(path)
            if not os.access(script, os.R_OK):
                self.toast.emit("No se puede leer este script")
                return

            kitty = shutil.which("kitty")
            if not kitty:
                self.toast.emit("No se encontró Kitty para ejecutar el script")
                return

            command = (
                'bash -- "$1"; status=$?; '
                'printf "\\n[Finalizado con código %s]\\n" "$status"; '
                'read -r -n 1 -s -p "Presiona una tecla para cerrar..."'
            )
            subprocess.Popen(
                [kitty, "--config", "NONE", "--directory", os.path.dirname(script),
                 "--title", f"Ejecutar: {os.path.basename(script)}",
                 "bash", "-lc", command, "devcenterx-files", script],
                start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            self.toast.emit("Script abierto en la terminal")
        except OSError as exc:
            self.toast.emit(f"No se pudo ejecutar el script: {exc.strerror or exc}")

    @pyqtSlot(str)
    def executeProductiveFile(self, path):
        """Ejecuta archivos de desarrollo con su runtime en Kitty; .exe va directo con Wine."""
        try:
            script = os.path.realpath(path)
            ext = os.path.splitext(script)[1].lower()
            supported = {
                ".sh", ".zsh", ".fish", ".bat", ".exe", ".py",
                ".js", ".mjs", ".ts", ".lua", ".rb", ".pl", ".php", ".go"
            }
            if ext not in supported or not os.path.isfile(script):
                self.toast.emit("Archivo no compatible con Modo productivo")
                return
            if not os.access(script, os.R_OK):
                self.toast.emit("No se puede leer este archivo")
                return

            if ext == ".exe":
                wine = shutil.which("wine")
                if not wine:
                    self.toast.emit("Para ejecutar .exe necesitas Wine instalado")
                    return
                subprocess.Popen([wine, script], cwd=os.path.dirname(script), start_new_session=True)
                self.toast.emit("Programa iniciado con Wine")
                return

            if ext == ".bat":
                wine, winepath = shutil.which("wine"), shutil.which("winepath")
                if not wine or not winepath:
                    self.toast.emit("Para ejecutar .bat necesitas Wine y winepath")
                    return
                runner = ["bash", "-lc", 'winpath=$(winepath -w -- "$1") && wine cmd /c "$winpath"',
                          "DevCenterX Files", script]
            else:
                runtimes = {
                    ".sh": ("bash",), ".zsh": ("zsh",), ".fish": ("fish",),
                    ".py": (sys.executable,), ".js": ("node",), ".mjs": ("node",),
                    ".lua": ("lua",), ".rb": ("ruby",), ".pl": ("perl",),
                    ".php": ("php",), ".go": ("go", "run"),
                }
                if ext == ".ts":
                    tsx = shutil.which("tsx")
                    ts_node = shutil.which("ts-node")
                    bun = shutil.which("bun")
                    if tsx:
                        runner = [tsx, script]
                    elif ts_node:
                        runner = [ts_node, script]
                    elif bun:
                        runner = [bun, "run", script]
                    else:
                        self.toast.emit("Para ejecutar .ts instala tsx, ts-node o Bun")
                        return
                else:
                    command = runtimes[ext]
                    executable = shutil.which(command[0])
                    if not executable:
                        labels = {".py": "Python 3", ".js": "Node.js", ".mjs": "Node.js",
                                  ".lua": "Lua", ".rb": "Ruby", ".pl": "Perl", ".php": "PHP",
                                  ".go": "Go", ".zsh": "Zsh", ".fish": "Fish"}
                        self.toast.emit(f"No se encontró {labels.get(ext, command[0])} para ejecutar este archivo")
                        return
                    runner = [executable, *command[1:], script]
                runner = ["bash", "-lc",
                          '"$@"; status=$?; printf "\\n[Finalizado con código %s]\\n" "$status"; '
                          'read -r -n 1 -s -p "Presiona una tecla para cerrar..."',
                          "DevCenterX Files", *runner]

            kitty = shutil.which("kitty")
            if not kitty:
                self.toast.emit("No se encontró Kitty para abrir la terminal")
                return
            subprocess.Popen(
                [kitty, "--config", "NONE", "--directory", os.path.dirname(script),
                 "--title", f"Ejecutar: {os.path.basename(script)}", *runner],
                start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            self.toast.emit("Archivo iniciado en Kitty")
        except OSError as exc:
            self.toast.emit(f"No se pudo ejecutar: {exc.strerror or exc}")

    @pyqtSlot(str)
    def setWallpaper(self, path):
        path = os.path.abspath(os.path.expanduser(str(path or "")))
        if not os.path.isfile(path) or any(c in path for c in (",", "\n", "\r", "\x00")):
            self.toast.emit("Esa imagen no se puede usar como fondo (ruta no compatible con Hyprpaper)")
            return
        # En Kali usamos Hyprpaper, no el motor de temas anterior.
        try:
            check = subprocess.run(["hyprctl", "hyprpaper", "wallpaper", f",{path}"],
                                   capture_output=True, text=True, timeout=5)
            if check.returncode != 0 and "socket" in (check.stderr + check.stdout).lower():
                subprocess.Popen(["hyprpaper"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
                time.sleep(0.5)
                check = subprocess.run(["hyprctl", "hyprpaper", "wallpaper", f",{path}"],
                                       capture_output=True, text=True, timeout=5)
            if check.returncode == 0:
                self.toast.emit("Fondo de pantalla cambiado")
            else:
                self.toast.emit("Hyprpaper no pudo cambiar el fondo")
        except (OSError, subprocess.SubprocessError):
            self.toast.emit("No se pudo iniciar Hyprpaper")

    # ------------------------------------------------------------------ editar
    # ------------------------------------------------------------------ deshacer
    def _record_undo(self, kind, label, pairs):
        pairs = [(str(a), str(b)) for a, b in pairs if a and b]
        if not pairs:
            return
        with self._undo_lock:
            self._undo_stack.append({"kind": kind, "label": label, "pairs": pairs})
            del self._undo_stack[:-20]

    @pyqtSlot(result=bool)
    def canUndo(self):
        with self._undo_lock:
            return bool(self._undo_stack)

    @pyqtSlot()
    def undoLast(self):
        """Ctrl+Z: deshace renombrar/mover/copiar/enviar a la Papelera."""
        with self._undo_lock:
            entry = self._undo_stack[-1] if self._undo_stack else None
        if not entry:
            self.toast.emit("No hay nada que deshacer")
            return
        kind, pairs = entry["kind"], list(entry["pairs"])
        if kind == "trash":
            with self._undo_lock:
                if self._undo_stack and self._undo_stack[-1] is entry:
                    self._undo_stack.pop()
            self.restore([trash_path for trash_path, _ in pairs])
            return
        if kind == "copy":
            with self._undo_lock:
                if self._undo_stack and self._undo_stack[-1] is entry:
                    self._undo_stack.pop()
            self.trash([target for target, _ in pairs], _record=False)
            return
        # rename / move: pares (actual, original), sin sobrescribir jamás.
        # Entre discos deshacer es copiar+borrar: va en segundo plano para
        # no trabar la ventana; en el mismo disco el rename es instantáneo.
        cross_device = False
        for current, original in pairs:
            try:
                if os.lstat(current).st_dev != os.stat(os.path.dirname(original) or ".").st_dev:
                    cross_device = True
                    break
            except OSError:
                continue
        if cross_device:
            def undo_work(job):
                done = 0
                remaining = []
                for current, original in reversed(pairs):
                    try:
                        if not os.path.lexists(current):
                            continue
                        if os.path.lexists(original) or _is_protected_path(current):
                            remaining.append((current, original))
                            continue
                        self._copy_path_atomic(current, original, job, progress=True)
                        _syncfs_directory(os.path.dirname(original) or ".")
                        self._job_update(job, cancellable=False, paused=False,
                                         phase="Finalizando", label="Retirando el elemento movido…")
                        if os.path.isdir(current) and not os.path.islink(current):
                            self._remove_path_tree(current, job, progress=True, honor_cancel=False)
                        else:
                            os.unlink(current)
                        done += 1
                    except InterruptedError:
                        raise
                    except Exception:
                        remaining.append((current, original))
                with self._undo_lock:
                    if self._undo_stack and self._undo_stack[-1] is entry:
                        if remaining:
                            entry["pairs"] = list(reversed(remaining))
                        else:
                            self._undo_stack.pop()
                if done:
                    self.toast.emit("Deshecho: " + entry["label"])
                if remaining:
                    self.toast.emit("No se pudo deshacer todo: el destino original ya existe o no hay permiso.")
            refresh = sorted({os.path.dirname(c) for c, _ in pairs}
                             | {os.path.dirname(o) for _, o in pairs})
            self._start_job("Deshaciendo " + entry["label"], 0, undo_work,
                            cancellable=True, suppress_dirs=refresh, refresh_dirs=refresh)
            return
        remaining, done = [], 0
        for current, original in reversed(pairs):
            try:
                if not os.path.lexists(current):
                    continue
                if os.path.lexists(original):
                    remaining.append((current, original)); continue
                if _is_protected_path(current):
                    remaining.append((current, original)); continue
                self._publish_no_replace(current, original)
                done += 1
                for folder in {os.path.dirname(current), os.path.dirname(original)}:
                    QTimer.singleShot(0, lambda f=folder: self.dirChanged.emit(f))
            except OSError:
                remaining.append((current, original))
        with self._undo_lock:
            if self._undo_stack and self._undo_stack[-1] is entry:
                if remaining:
                    entry["pairs"] = list(reversed(remaining))
                else:
                    self._undo_stack.pop()
        if done:
            self.toast.emit("Deshecho: " + entry["label"])
        if remaining:
            self.toast.emit("No se pudo deshacer todo: el destino original ya existe o no hay permiso.")

    @pyqtSlot(str, str, result=str)
    def rename(self, path, new_name):
        new_name, error = _valid_entry_name(new_name)
        if error:
            return error
        path = os.path.abspath(os.path.expanduser(str(path or "")))
        if _is_protected_path(path):
            return "Ese elemento está protegido y no se puede renombrar."
        dest = os.path.join(os.path.dirname(path), new_name)
        if not os.path.lexists(path):
            return "El elemento original ya no existe."
        if os.path.abspath(dest) == os.path.abspath(path):
            return ""
        if os.path.lexists(dest):
            # Solo cambia mayúsculas/minúsculas en un sistema que no las
            # distingue (FAT/exFAT de una USB): el destino es el mismo
            # elemento. Se pasa por un nombre temporal para no chocar.
            try:
                same = os.path.samefile(path, dest)
            except OSError:
                same = False
            if not same:
                return "Ya hay algo con ese nombre."
            parent = os.path.dirname(path)
            temp = self._free_name(parent, ".devcenterx-renombrando")
            try:
                os.rename(path, temp)
                try:
                    os.rename(temp, dest)
                except OSError:
                    os.rename(temp, path)
                    raise
            except PermissionError:
                return "No tienes permiso para renombrar este elemento."
            except OSError as e:
                return f"No se pudo renombrar: {e.strerror or e}"
            self._record_undo("rename", f"renombrar «{os.path.basename(path)}»", [(dest, path)])
            QTimer.singleShot(0, lambda p=parent: self.dirChanged.emit(p))
            return ""
        try:
            self._publish_no_replace(path, dest)
        except FileExistsError:
            return "Ya hay algo con ese nombre."
        except PermissionError:
            if self._privileged_ready:
                try:
                    self._privileged_request({"op": "rename", "path": path, "name": new_name})
                    self._record_undo("rename", f"renombrar «{os.path.basename(path)}»", [(dest, path)])
                    QTimer.singleShot(0, lambda p=os.path.dirname(os.path.abspath(path)): self.dirChanged.emit(p))
                    return ""
                except OSError as e:
                    if isinstance(e, FileExistsError):
                        return "Ya hay algo con ese nombre."
                    return f"No se pudo renombrar: {e.strerror or e}"
            return "No tienes permiso para renombrar este elemento. Usa «Autorizar acceso protegido» desde el menú para solicitar permisos."
        except OSError as e:
            return f"No se pudo renombrar: {e.strerror or e}"
        self._record_undo("rename", f"renombrar «{os.path.basename(path)}»", [(dest, path)])
        QTimer.singleShot(0, lambda p=os.path.dirname(os.path.abspath(path)): self.dirChanged.emit(p))
        return ""

    def _free_name(self, folder, name):
        base, ext = os.path.splitext(name)
        if name.startswith(".") and base == "":
            base, ext = name, ""
        cand, n = os.path.join(folder, name), 2
        while os.path.lexists(cand):
            cand = os.path.join(folder, f"{base} ({n}){ext}")
            n += 1
        return cand

    def _reserve_free_name(self, folder, name):
        base, ext = os.path.splitext(name)
        if name.startswith(".") and base == "":
            base, ext = name, ""
        with self._name_reservations_lock:
            candidate = os.path.join(folder, name)
            index = 2
            while os.path.lexists(candidate) or candidate in self._name_reservations:
                candidate = os.path.join(folder, f"{base} ({index}){ext}")
                index += 1
            self._name_reservations.add(candidate)
            return candidate

    def _release_name(self, path):
        with self._name_reservations_lock:
            self._name_reservations.discard(path)

    @pyqtSlot(str, str, result=str)
    def newFolder(self, folder, name):
        name, error = _valid_entry_name(name or "Nueva carpeta")
        if error:
            self.toast.emit(error)
            return ""
        if not os.path.isdir(folder):
            self.toast.emit("Esa carpeta ya no está disponible.")
            return ""
        p = self._free_name(folder, name)
        try:
            for _attempt in range(20):
                try:
                    os.mkdir(p); break
                except FileExistsError:
                    if _attempt >= 19: raise
                    p = self._free_name(folder, name)
        except PermissionError:
            if self._privileged_ready:
                try:
                    return self._privileged_request({"op": "mkdir", "folder": folder, "name": os.path.basename(p)})["path"]
                except OSError as e:
                    self.toast.emit(f"No se pudo crear la carpeta: {e.strerror or e}")
                    return ""
            self.toast.emit("Usa «Autorizar acceso protegido» desde el menú para crear elementos en esta ubicación.")
            return ""
        except OSError as e:
            self.toast.emit(f"No se pudo crear la carpeta: {e.strerror}")
            return ""
        return p

    @pyqtSlot(str, str, result=str)
    def newFile(self, folder, name):
        name, error = _valid_entry_name(name or "Documento nuevo.txt")
        if error:
            self.toast.emit(error)
            return ""
        if not os.path.isdir(folder):
            self.toast.emit("Esa carpeta ya no está disponible.")
            return ""
        p = self._free_name(folder, name)
        try:
            for _attempt in range(20):
                try:
                    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
                    os.close(fd); break
                except FileExistsError:
                    if _attempt >= 19: raise
                    p = self._free_name(folder, name)
        except PermissionError:
            if self._privileged_ready:
                try:
                    return self._privileged_request({"op": "touch", "folder": folder, "name": os.path.basename(p)})["path"]
                except OSError as e:
                    self.toast.emit(f"No se pudo crear el archivo: {e.strerror or e}")
                    return ""
            self.toast.emit("Usa «Autorizar acceso protegido» desde el menú para crear elementos en esta ubicación.")
            return ""
        except OSError as e:
            self.toast.emit(f"No se pudo crear el archivo: {e.strerror}")
            return ""
        return p

    def _job_checkpoint(self, job):
        """Punto seguro para pausar/cancelar operaciones de E/S por bloques."""
        if job is None:
            return
        while self._job_value(job, "paused", False):
            if self._job_value(job, "cancel", False):
                raise InterruptedError("Cancelado por el usuario")
            time.sleep(0.12)
        if self._job_value(job, "cancel", False):
            raise InterruptedError("Cancelado por el usuario")

    def _publish_no_replace(self, source, destination):
        """Publica sin sobrescribir; usa GIO para GVfs/MTP, donde renameat2 no existe."""
        source = os.fspath(source)
        destination = os.fspath(destination)
        if self._is_mtp_path(destination):
            try:
                Gio.File.new_for_path(source).move(
                    Gio.File.new_for_path(destination), Gio.FileCopyFlags.NONE, None, None
                )
            except GLib.Error as exc:
                if exc.matches(Gio.io_error_quark(), Gio.IOErrorEnum.EXISTS):
                    raise FileExistsError(errno.EEXIST, "El destino ya existe", destination) from exc
                if exc.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NO_SPACE):
                    raise OSError(errno.ENOSPC, "No hay espacio suficiente en el dispositivo", destination) from exc
                raise
            return
        _rename_no_replace(source, destination)

    def _sync_directory_if_local(self, path):
        """Fsync en sistemas locales; GVfs/MTP no ofrece garantías POSIX de fsync."""
        if not self._is_mtp_path(path):
            _fsync_directory(path)

    def _copystat_for_destination(self, source, destination):
        """Copia metadatos cuando el destino los admite; MTP suele limitar chmod/mtime."""
        try:
            shutil.copystat(source, destination, follow_symlinks=False)
        except OSError as exc:
            unsupported = {
                errno.EACCES, errno.EPERM, errno.ENOSYS, errno.EINVAL,
                getattr(errno, "EOPNOTSUPP", errno.ENOTSUP), errno.ENOTSUP,
                errno.EROFS,
            }
            # Metadatos a mejor esfuerzo: FAT/exFAT/NTFS vía FUSE pueden
            # rechazar chmod/utime con ENOSYS/EINVAL; eso no debe tumbar
            # una copia cuyo contenido ya llegó completo.
            if exc.errno not in unsupported:
                raise

    def _copy_sparse_extents(self, in_fd, out_fd, source_info, job, progress, destination):
        """Copia solo los bloques asignados de un archivo disperso, conservando sus huecos."""
        size = source_info.st_size
        if self._is_mtp_path(destination):
            return False
        allocated = getattr(source_info, "st_blocks", 0) * 512
        if size <= 0 or allocated >= max(0, size - 128 * 1024):
            return False
        seek_data = getattr(os, "SEEK_DATA", None)
        seek_hole = getattr(os, "SEEK_HOLE", None)
        if seek_data is None or seek_hole is None:
            raise OSError(errno.EOPNOTSUPP, "El sistema no permite conservar los huecos de este archivo disperso", destination)

        def unsupported(exc):
            return exc.errno in (errno.EINVAL, errno.ENOSYS, errno.ENOTSUP,
                                 getattr(errno, "EOPNOTSUPP", errno.ENOTSUP))

        # Valida SEEK_DATA/SEEK_HOLE antes de comenzar, para no duplicar progreso ni
        # convertir silenciosamente un archivo disperso enorme en una copia densa.
        try:
            first_data = os.lseek(in_fd, 0, seek_data)
            if first_data < size:
                os.lseek(in_fd, first_data, seek_hole)
        except OSError as exc:
            if exc.errno == errno.ENXIO:
                os.ftruncate(out_fd, size)
                if progress and job is not None:
                    self._job_increment(job, "done", size)
                return True
            if unsupported(exc):
                raise OSError(errno.EOPNOTSUPP,
                              "El sistema de archivos de origen no permite copiar archivos dispersos sin expandirlos",
                              destination) from exc
            raise

        os.ftruncate(out_fd, size)
        position = 0
        block_size = 4 * 1024 * 1024
        while position < size:
            self._job_checkpoint(job)
            try:
                data_start = os.lseek(in_fd, position, seek_data)
            except OSError as exc:
                if exc.errno == errno.ENXIO:
                    if progress and job is not None and size > position:
                        self._job_increment(job, "done", size - position)
                    break
                raise
            if data_start > size:
                if progress and job is not None:
                    self._job_increment(job, "done", size - position)
                break
            if progress and job is not None and data_start > position:
                self._job_increment(job, "done", data_start - position)
            hole_start = min(size, os.lseek(in_fd, data_start, seek_hole))
            if hole_start <= data_start:
                raise OSError(errno.EIO, "El sistema devolvió un mapa de bloques dispersos inválido", destination)

            current = data_start
            while current < hole_start:
                self._job_checkpoint(job)
                count = min(block_size, hole_start - current)
                copied = 0
                try:
                    copied = os.copy_file_range(in_fd, out_fd, count, current, current)
                except OSError as exc:
                    if not unsupported(exc) and exc.errno != errno.EXDEV:
                        raise
                if copied > 0:
                    current += copied
                    if progress and job is not None:
                        self._job_increment(job, "done", copied)
                    continue

                # Fallback acotado en memoria para archivos entre sistemas de archivos.
                chunk = os.pread(in_fd, min(block_size, hole_start - current), current)
                if not chunk:
                    raise OSError(errno.EIO, "La lectura terminó antes de completar un bloque asignado", destination)
                written_total = 0
                while written_total < len(chunk):
                    self._job_checkpoint(job)
                    written = os.pwrite(out_fd, chunk[written_total:], current + written_total)
                    if written <= 0:
                        raise OSError(errno.EIO, "La escritura se detuvo antes de terminar", destination)
                    written_total += written
                current += len(chunk)
                if progress and job is not None:
                    self._job_increment(job, "done", len(chunk))
            position = hole_start

        os.ftruncate(out_fd, size)
        return True

    def _copy_file_stream(self, source, destination, job=None, progress=True, visible=False):
        """Copia con memoria acotada, conserva archivos dispersos y publica sin sobrescribir."""
        temporary = None
        created_direct = False
        if visible:
            fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
            created_direct = True
        else:
            parent = os.path.dirname(destination) or "."
            fd, temporary = tempfile.mkstemp(prefix=".devcenterx-copy-", dir=parent)
        if job is not None:
            self._job_update(job, label=os.path.basename(source))
        try:
            source_fd = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0))
            with os.fdopen(fd, "wb", buffering=0) as output, os.fdopen(source_fd, "rb", buffering=0) as input_file:
                in_fd, out_fd = input_file.fileno(), output.fileno()
                source_info = os.fstat(in_fd)
                if not stat.S_ISREG(source_info.st_mode):
                    raise OSError(errno.EOPNOTSUPP, "No se puede copiar este tipo especial de archivo", source)
                sparse = self._copy_sparse_extents(
                    in_fd, out_fd, source_info, job, progress, destination
                )
                # Verificación en una sola lectura del origen: el hash se calcula
                # mientras se copia (antes se releía el origen entero y luego el
                # destino, duplicando el trabajo en archivos grandes).
                verify = (source_info.st_size >= self._VERIFY_COPY_BYTES
                          and not self._is_mtp_path(destination) and not sparse)
                digest = hashlib.sha256() if verify else None
                if not sparse:
                    block_size = 4 * 1024 * 1024 if verify else 8 * 1024 * 1024
                    use_buffered = verify or not hasattr(os, "copy_file_range")
                    if not use_buffered:
                        while True:
                            self._job_checkpoint(job)
                            try:
                                copied = os.copy_file_range(in_fd, out_fd, block_size)
                            except OSError as exc:
                                if exc.errno in (errno.EXDEV, errno.EINVAL, errno.ENOSYS,
                                                 getattr(errno, "EOPNOTSUPP", errno.ENOTSUP),
                                                 errno.ENOTSUP):
                                    use_buffered = True
                                    break
                                raise
                            if copied == 0:
                                break
                            if progress and job is not None:
                                self._job_increment(job, "done", copied)
                    if use_buffered:
                        while True:
                            self._job_checkpoint(job)
                            chunk = os.read(in_fd, block_size)
                            if not chunk:
                                break
                            if digest is not None:
                                digest.update(chunk)
                            view = memoryview(chunk)
                            while view:
                                written = os.write(out_fd, view)
                                if written <= 0:
                                    raise OSError(errno.EIO, "La escritura se detuvo antes de terminar", destination)
                                view = view[written:]
                            if progress and job is not None:
                                self._job_increment(job, "done", len(chunk))

                copied_info = os.fstat(out_fd)
                if copied_info.st_size != source_info.st_size:
                    raise OSError(errno.EIO, "La copia quedó incompleta: el tamaño no coincide", destination)
                current_source = os.fstat(in_fd)
                if (current_source.st_size != source_info.st_size
                        or current_source.st_mtime_ns != source_info.st_mtime_ns
                        or current_source.st_ctime_ns != source_info.st_ctime_ns):
                    raise OSError(errno.EBUSY, "El archivo de origen cambió durante la copia; se conservó el original", source)
                self._job_checkpoint(job)
                if verify:
                    if job is not None:
                        self._job_update(job, phase="Verificando", label="Comprobando integridad SHA-256…")
                    if digest.hexdigest() != _sha256_fd(
                            out_fd, source_info.st_size,
                            checkpoint=lambda: self._job_checkpoint(job)):
                        raise OSError(errno.EIO, "La verificación SHA-256 de la copia no coincide; se conservó el original", destination)
                    current_source = os.fstat(in_fd)
                    if (current_source.st_size != source_info.st_size
                            or current_source.st_mtime_ns != source_info.st_mtime_ns
                            or current_source.st_ctime_ns != source_info.st_ctime_ns):
                        raise OSError(errno.EBUSY, "El archivo de origen cambió durante la copia; se conservó el original", source)

            metadata_target = destination if visible else temporary
            self._copystat_for_destination(source, metadata_target)
            # fsync por archivo solo en archivos grandes. En miles de archivos
            # pequeños, un fsync por archivo (y otro por carpeta) congela la
            # transferencia en USB/HDD; la durabilidad del lote se garantiza
            # con un syncfs antes de retirar cualquier origen (mover/papelera).
            if source_info.st_size >= self._VERIFY_COPY_BYTES and not self._is_mtp_path(destination):
                sync_fd = os.open(metadata_target, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
                try:
                    os.fsync(sync_fd)
                finally:
                    os.close(sync_fd)
            if not visible:
                self._job_checkpoint(job)
                self._publish_no_replace(temporary, destination)
                temporary = None
                if source_info.st_size >= self._VERIFY_COPY_BYTES:
                    self._sync_directory_if_local(os.path.dirname(destination) or ".")
            created_direct = False
            if progress and job is not None:
                self._job_increment(job, "filesDone", 1)
        finally:
            if temporary:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
            if created_direct:
                try:
                    os.unlink(destination)
                except OSError:
                    pass

    def _copy_path_atomic(self, source, destination, job=None, progress=True):
        """Construye un elemento fuera de la vista y lo publica completo con un solo rename."""
        parent = os.path.dirname(destination) or "."
        source_info = os.lstat(source)
        staging_root = tempfile.mkdtemp(prefix=".devcenterx-transfer-", dir=parent)
        staged = os.path.join(staging_root, "payload")
        committed = False
        try:
            try:
                self._copy_path_stream(source, staged, job, progress=progress, visible=False)
            except _PartialCopyError as partial:
                # Publica lo que sí se copió y avisa: perder todo el árbol por
                # un archivo ilegible era peor. El llamador decide si el origen
                # se puede retirar (en mover, no).
                self._publish_no_replace(staged, destination)
                committed = True
                self._sync_directory_if_local(parent)
                raise
            self._job_checkpoint(job)
            source_after = os.lstat(source)
            staged_info = os.lstat(staged)
            if stat.S_IFMT(staged_info.st_mode) != stat.S_IFMT(source_info.st_mode):
                raise OSError(errno.EIO, "La copia no coincide con el tipo del original", source)
            if stat.S_ISDIR(source_info.st_mode):
                if (source_after.st_mtime_ns != source_info.st_mtime_ns
                        or source_after.st_ctime_ns != source_info.st_ctime_ns):
                    raise OSError(errno.EBUSY, "La carpeta cambió durante la copia; se conservó el original", source)
            elif stat.S_ISLNK(source_info.st_mode):
                if os.readlink(source) != os.readlink(staged):
                    raise OSError(errno.EBUSY, "El enlace cambió durante la copia; se conservó el original", source)
            elif stat.S_ISREG(source_info.st_mode) and staged_info.st_size != source_info.st_size:
                raise OSError(errno.EIO, "La copia quedó incompleta; se conservó el original", source)
            self._job_checkpoint(job)
            self._publish_no_replace(staged, destination)
            committed = True
            self._sync_directory_if_local(parent)
        finally:
            if not committed and os.path.lexists(staged):
                try:
                    self._remove_path_tree(staged, job=None, progress=False)
                except OSError:
                    pass
            try:
                os.rmdir(staging_root)
            except OSError:
                pass

    def _copy_path_parallel(self, source, destination, job, progress, workers, visible=False):
        """Copia un árbol usando varios lectores/escritores en paralelo con memoria acotada."""
        if not os.path.isdir(source) or os.path.islink(source):
            return self._copy_file_stream(source, destination, job, progress, visible=visible)
        os.mkdir(destination)
        directories = [(source, destination, os.lstat(source))]
        directory_metadata = []
        pending = set()
        errors = []
        limit = max(2, workers * 2)
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="DCX-copy") as pool:
            while directories:
                self._job_checkpoint(job)
                src_dir, dst_dir, source_dir_info = directories.pop()
                directory_metadata.append((src_dir, dst_dir, source_dir_info))
                with os.scandir(src_dir) as entries:
                    for entry in entries:
                        self._job_checkpoint(job)
                        target = os.path.join(dst_dir, entry.name)
                        info = entry.stat(follow_symlinks=False)
                        if stat.S_ISDIR(info.st_mode):
                            os.mkdir(target)
                            directories.append((entry.path, target, info))
                        elif stat.S_ISREG(info.st_mode):
                            pending.add(pool.submit(self._copy_file_stream, entry.path, target, job, progress, visible))
                            if len(pending) >= limit:
                                completed, pending = wait(pending, return_when=FIRST_COMPLETED)
                                for future in completed:
                                    try:
                                        future.result()
                                    except InterruptedError:
                                        raise
                                    except Exception as exc:
                                        errors.append(str(getattr(exc, "filename", "") or exc))
                        elif stat.S_ISLNK(info.st_mode):
                            os.symlink(os.readlink(entry.path), target)
                            if progress and job is not None:
                                self._job_increment(job, "done", max(1, info.st_size))
                                self._job_increment(job, "filesDone", 1)
                        else:
                            errors.append(entry.path)
            for future in pending:
                try:
                    future.result()
                except InterruptedError:
                    raise
                except Exception as exc:
                    errors.append(str(getattr(exc, "filename", "") or exc))
        for src_dir, dst_dir, source_dir_info in reversed(directory_metadata):
            current_dir_info = os.stat(src_dir, follow_symlinks=False)
            if (current_dir_info.st_mtime_ns != source_dir_info.st_mtime_ns
                    or current_dir_info.st_ctime_ns != source_dir_info.st_ctime_ns):
                raise OSError(errno.EBUSY, "Una carpeta cambió durante la copia; se conservó el original", src_dir)
            self._copystat_for_destination(src_dir, dst_dir)
        if errors:
            raise _PartialCopyError(errors)

    def _copy_path_stream(self, source, destination, job=None, progress=True, visible=False):
        """Copia sin recursión Python, sin seguir enlaces ni cargar archivos enteros."""
        source, destination = os.fspath(source), os.fspath(destination)
        info = os.lstat(source)
        if stat.S_ISLNK(info.st_mode):
            self._job_checkpoint(job)
            os.symlink(os.readlink(source), destination)
            if progress and job is not None:
                self._job_increment(job, "done", max(1, info.st_size))
                self._job_increment(job, "filesDone", 1)
            return
        if stat.S_ISREG(info.st_mode):
            self._copy_file_stream(source, destination, job, progress, visible=visible)
            return
        if not stat.S_ISDIR(info.st_mode):
            raise OSError(errno.EOPNOTSUPP, "No se puede copiar este tipo especial de archivo", source)
        workers = int(self._job_value(job, "parallelWorkers", 1) or 1) if job is not None else 1
        if workers > 1:
            return self._copy_path_parallel(source, destination, job, progress, workers, visible=visible)

        os.mkdir(destination)
        errors = []
        # Un iterador por nivel mantiene el uso de memoria bajo incluso si una
        # carpeta contiene cientos de miles de entradas.
        stack = [(source, destination, os.scandir(source), info)]
        try:
            while stack:
                self._job_checkpoint(job)
                src_dir, dst_dir, entries, source_dir_info = stack[-1]
                try:
                    entry = next(entries)
                except StopIteration:
                    entries.close()
                    current_dir_info = os.stat(src_dir, follow_symlinks=False)
                    if (current_dir_info.st_mtime_ns != source_dir_info.st_mtime_ns
                            or current_dir_info.st_ctime_ns != source_dir_info.st_ctime_ns):
                        raise OSError(errno.EBUSY, "Una carpeta cambió durante la copia; se conservó el original", src_dir)
                    self._copystat_for_destination(src_dir, dst_dir)
                    stack.pop()
                    continue
                child_dst = os.path.join(dst_dir, entry.name)
                try:
                    child_info = entry.stat(follow_symlinks=False)
                    if stat.S_ISLNK(child_info.st_mode):
                        os.symlink(os.readlink(entry.path), child_dst)
                        if progress and job is not None:
                            self._job_increment(job, "done", max(1, child_info.st_size))
                            self._job_increment(job, "filesDone", 1)
                    elif stat.S_ISDIR(child_info.st_mode):
                        os.mkdir(child_dst)
                        stack.append((entry.path, child_dst, os.scandir(entry.path), child_info))
                    elif stat.S_ISREG(child_info.st_mode):
                        self._copy_file_stream(entry.path, child_dst, job, progress, visible=visible)
                    else:
                        errors.append(entry.path)
                except InterruptedError:
                    raise
                except _PartialCopyError as partial:
                    errors.extend(partial.errors)
                except OSError:
                    # Un archivo ilegible no tumba todo el árbol: se anota y
                    # se sigue con el resto; el resumen final lo reporta.
                    errors.append(entry.path)
        finally:
            for _, _, entries, _source_dir_info in stack:
                try:
                    entries.close()
                except OSError:
                    pass
        if errors:
            raise _PartialCopyError(errors)

    def _count_path_nodes(self, path, job=None):
        """Cuenta elementos de una carpeta sin seguir enlaces simbólicos."""
        if os.path.islink(path) or not os.path.isdir(path):
            return 1
        count = 1
        def onerror(exc):
            raise exc
        for root, dirs, files in os.walk(path, topdown=True, onerror=onerror, followlinks=False):
            self._job_checkpoint(job)
            count += len(dirs) + len(files)
            if job is not None:
                self._job_update(job, label=f"Analizando… {count:,} elementos")
        return count

    def _measure_path_bytes(self, paths, job=None):
        """Prepara el total de bytes sin bloquear Qt y publica actividad durante el recorrido."""
        total = 0
        seen = 0
        if job is not None:
            self._job_update(job, phase="Preparando", label="Analizando archivos…", total=0, done=0)
        for path in paths:
            self._job_checkpoint(job)
            if os.path.islink(path) or not os.path.isdir(path):
                try:
                    total += os.lstat(path).st_size
                except OSError:
                    pass
                seen += 1
                continue
            def onerror(exc):
                raise exc
            for root, dirs, files in os.walk(path, topdown=True, onerror=onerror, followlinks=False):
                self._job_checkpoint(job)
                safe_dirs = []
                for dirname in dirs:
                    candidate = os.path.join(root, dirname)
                    try:
                        info = os.lstat(candidate)
                        if stat.S_ISLNK(info.st_mode):
                            total += info.st_size
                            seen += 1
                        else:
                            safe_dirs.append(dirname)
                    except OSError:
                        continue
                dirs[:] = safe_dirs
                for filename in files:
                    candidate = os.path.join(root, filename)
                    try:
                        total += os.lstat(candidate).st_size
                        seen += 1
                    except OSError:
                        continue
                if job is not None and seen and seen % 128 < len(files) + len(dirs) + 1:
                    self._job_update(job, label=f"Analizando… {seen:,} elementos")
        return max(1, total)

    def _remove_path_tree(self, path, job=None, progress=True, honor_cancel=True):
        """Elimina en orden inverso; permite finalizar un movimiento ya confirmado."""
        pending = [0]
        def checkpoint():
            if honor_cancel:
                self._job_checkpoint(job)
        def bump():
            if not progress or job is None:
                return
            pending[0] += 1
            if pending[0] >= 64:
                self._job_increment(job, "done", pending[0])
                pending[0] = 0
        def flush():
            if progress and job is not None and pending[0]:
                self._job_increment(job, "done", pending[0])
                pending[0] = 0
        if os.path.islink(path) or not os.path.isdir(path):
            checkpoint()
            os.unlink(path)
            bump(); flush()
            return
        def onerror(exc):
            raise exc
        for root, dirs, files in os.walk(path, topdown=False, onerror=onerror, followlinks=False):
            checkpoint()
            for name in files:
                checkpoint()
                target = os.path.join(root, name)
                try:
                    os.unlink(target)
                except FileNotFoundError:
                    continue
                bump()
            for name in dirs:
                checkpoint()
                target = os.path.join(root, name)
                try:
                    if os.path.islink(target): os.unlink(target)
                    else: os.rmdir(target)
                except FileNotFoundError:
                    continue
                bump()
            checkpoint()
            os.rmdir(root)
            bump()
        flush()


    _trash_dirs_ready = False

    @classmethod
    def _ensure_trash_dirs(cls):
        """Papelera local 0700 y nunca a través de un enlace simbólico."""
        if cls._trash_dirs_ready:
            return TRASH / "files", TRASH / "info"
        for folder in (TRASH, TRASH / "files", TRASH / "info"):
            if folder.is_symlink():
                raise OSError(errno.ELOOP, "La carpeta de la Papelera es un enlace simbólico; no se usará", str(folder))
            folder.mkdir(parents=True, exist_ok=True)
            if folder.is_symlink() or not folder.is_dir():
                raise OSError(errno.ENOTDIR, "La carpeta de la Papelera no es segura", str(folder))
            try:
                os.chmod(folder, 0o700)
            except OSError:
                pass
        cls._trash_dirs_ready = True
        return TRASH / "files", TRASH / "info"

    @staticmethod
    def _find_trash_item(original):
        """Localiza en la papelera el elemento recién enviado desde `original`."""
        info_dir, files_dir = TRASH / "info", TRASH / "files"
        best, best_mtime = "", -1.0
        try:
            entries = list(os.scandir(info_dir))
        except OSError:
            return ""
        for entry in entries:
            if not entry.name.endswith(".trashinfo"):
                continue
            try:
                txt = _read_text_limited(entry.path, 64 * 1024)
                m = re.search(r"^Path=(.*)$", txt, re.M)
                if not m or urllib.parse.unquote(m.group(1)) != original:
                    continue
                candidate = files_dir / entry.name[:-len(".trashinfo")]
                if os.path.lexists(candidate) and entry.stat().st_mtime >= best_mtime:
                    best, best_mtime = str(candidate), entry.stat().st_mtime
            except (OSError, ValueError):
                continue
        return best

    def _trash_to_local_device(self, source, job=None, defer_origin=False):
        """
        Envía elementos de otros sistemas de archivos a la papelera del equipo.
        Nunca crea .Trash ni otra carpeta de papelera en el volumen de origen.
        """
        source = os.path.abspath(os.path.expanduser(source))
        if os.path.ismount(source):
            raise OSError(errno.EBUSY, "No se puede enviar la raíz de una unidad a la Papelera", source)
        source_info = os.lstat(source)
        files_dir, info_dir = self._ensure_trash_dirs()

        # Mismo sistema de archivos: renombrar directo a la Papelera con su
        # .trashinfo. Antes se usaba GIO y luego _find_trash_item leía TODOS
        # los .trashinfo por cada archivo: enviar 20.000 a la Papelera era
        # O(n^2) y no terminaba en 5 minutos (ventana sin trabar, pero la
        # operación se eternizaba y saturaba la CPU).
        if source_info.st_dev == os.stat(files_dir).st_dev:
            name = os.path.basename(source.rstrip(os.sep)) or "Elemento"
            for _attempt in range(100):
                candidate = Path(self._free_name(str(files_dir), name))
                info_path = info_dir / (candidate.name + ".trashinfo")
                try:
                    fd = os.open(info_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                except FileExistsError:
                    name = candidate.name + " copia"
                    continue
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as stream:
                        stream.write("[Trash Info]\nPath="
                                     + urllib.parse.quote(source)
                                     + "\nDeletionDate="
                                     + time.strftime("%Y-%m-%dT%H:%M:%S") + "\n")
                    self._publish_no_replace(source, str(candidate))
                except BaseException:
                    try:
                        os.unlink(info_path)
                    except OSError:
                        pass
                    raise
                return "", str(candidate)
            raise OSError(errno.EEXIST, "No se pudo reservar un nombre en la Papelera", source)

        name = os.path.basename(source.rstrip(os.sep)) or "Elemento"
        destination = info_path = None
        for _attempt in range(50):
            candidate = Path(self._free_name(str(files_dir), name))
            candidate_info = info_dir / (candidate.name + ".trashinfo")
            if os.path.lexists(candidate_info):
                # Nombre ocupado en metadatos: fuerza el siguiente sufijo.
                name = candidate.name + " copia"
                continue
            try:
                fd = os.open(candidate_info, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                os.close(fd)
            except FileExistsError:
                continue
            destination, info_path = candidate, candidate_info
            break
        if destination is None:
            raise OSError(errno.EEXIST, "No se pudo reservar un nombre en la Papelera", source)
        staging_root = Path(tempfile.mkdtemp(prefix=".devcenterx-files-trash-", dir=str(files_dir)))
        staged = staging_root / "payload"
        info_temp = info_dir / f".{destination.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        committed = False
        try:
            mode = source_info.st_mode
            if stat.S_ISLNK(mode) or stat.S_ISDIR(mode) or stat.S_ISREG(mode):
                self._copy_path_stream(source, staged, job, progress=True)
            else:
                raise OSError(errno.EOPNOTSUPP, "Este tipo de elemento no se puede enviar a la Papelera", source)

            # Verificación mínima antes de tocar el original.
            copied_info = os.lstat(staged)
            if stat.S_IFMT(copied_info.st_mode) != stat.S_IFMT(source_info.st_mode):
                raise OSError(errno.EIO, "La copia de seguridad no coincide con el original", source)
            if stat.S_ISREG(mode) and copied_info.st_size != source_info.st_size:
                raise OSError(errno.EIO, "La copia quedó incompleta; el original se conservó", source)
            if stat.S_ISLNK(mode) and os.readlink(staged) != os.readlink(source):
                raise OSError(errno.EIO, "La copia del enlace no coincide con el original", source)

            encoded_path = urllib.parse.quote(source, safe="/")
            deleted_at = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
            info_fd = os.open(info_temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(info_fd, "w", encoding="utf-8") as stream:
                stream.write("[Trash Info]\n")
                stream.write(f"Path={encoded_path}\n")
                stream.write(f"DeletionDate={deleted_at}\n")
                stream.flush()
                if not defer_origin:
                    os.fsync(stream.fileno())

            # La copia y sus metadatos llegan primero a la papelera local.
            self._job_checkpoint(job)
            _rename_no_replace(staged, destination)
            try:
                os.replace(info_temp, info_path)  # sustituye solo nuestro marcador
            except OSError:
                _rename_no_replace(destination, staged)
                raise
            committed = True
            if defer_origin:
                # Lote masivo entre discos: un solo syncfs al final del lote
                # antes de retirar orígenes. syncfs por archivo hacía que
                # enviar 10.000 desde USB avanzara ~1 archivo/segundo.
                return "", str(destination)
            _fsync_directory(str(files_dir))
            _fsync_directory(str(info_dir))

            _syncfs_directory(str(files_dir))
            # Solo después de confirmar la copia local quitamos el original USB.
            if job is not None:
                self._job_update(job, cancellable=False, paused=False,
                                 phase="Finalizando", label="Confirmando y retirando el origen…")
            try:
                # La copia local ya está comprometida: una vez iniciada la retirada
                # no se cancela a mitad para evitar dejar un origen parcialmente borrado.
                if job is not None:
                    self._job_update(job, cancellable=False, paused=False,
                                     phase="Finalizando", label="Retirando el original…")
                if stat.S_ISDIR(mode):
                    self._remove_path_tree(source, job, progress=True, honor_cancel=False)
                else:
                    os.unlink(source)
                if job is not None:
                    self._job_update(job, cancellable=True, phase="Enviando", label="")
            except InterruptedError:
                raise
            except OSError as exc:
                # Conservamos la copia de la papelera aunque el origen no se haya
                # podido quitar del todo: es preferible un duplicado a perder datos.
                return (f"{name}: quedó guardado en la Papelera local, pero no se pudo retirar completamente el original ({exc.strerror or exc}).",
                        str(destination))
            return "", str(destination)
        finally:
            try:
                info_temp.unlink(missing_ok=True)
            except OSError:
                pass
            if not committed:
                try:
                    info_path.unlink(missing_ok=True)
                except OSError:
                    pass
            shutil.rmtree(staging_root, ignore_errors=True)

    def _measure_sources(self, paths, job, phase):
        """Total real de bytes/archivos en el hilo de trabajo (progreso útil)."""
        total = 0
        files_total = 0
        sizes = {}
        self._job_update(job, phase="Preparando", label="Analizando archivos…",
                         total=0, done=0, filesDone=0, filesTotal=0)
        for path in paths:
            self._job_checkpoint(job)
            size = 0
            count = 0
            try:
                info = os.lstat(path)
            except OSError:
                sizes[path] = 1
                continue
            if not stat.S_ISDIR(info.st_mode):
                size, count = info.st_size, 1
            else:
                stack = [path]
                while stack:
                    self._job_checkpoint(job)
                    current = stack.pop()
                    try:
                        entries = os.scandir(current)
                    except OSError:
                        continue
                    with entries:
                        for entry in entries:
                            try:
                                child = entry.stat(follow_symlinks=False)
                            except OSError:
                                continue
                            if stat.S_ISDIR(child.st_mode):
                                stack.append(entry.path)
                            else:
                                size += child.st_size
                                count += 1
            sizes[path] = max(1, size)
            total += size
            files_total += count
        self._job_update(job, total=total, done=0, filesDone=0,
                         filesTotal=files_total, phase=phase, label="")
        return total, sizes

    @pyqtSlot("QVariant")
    def trash(self, paths, _record=True, _deferred=False):
        paths = paths.toVariant() if hasattr(paths, "toVariant") else paths
        if not _deferred and self._defer_if_many(paths, lambda snap: self.trash(snap, _record, _deferred=True)):
            return
        paths = [os.path.abspath(os.path.expanduser(str(p))) for p in (paths or []) if p]
        paths = list(dict.fromkeys(paths))
        protected = [p for p in paths if _is_protected_path(p)]
        if protected:
            self.toast.emit("Ese elemento está protegido y no se puede enviar a la Papelera.")
            paths = [p for p in paths if p not in protected]
        if not paths:
            return

        def work(job):
            moved, removed, failed, warnings, cancelled = 0, [], [], [], False
            undo_pairs = []
            total, sizes = self._measure_sources(paths, job, "Enviando")
            self._job_update(job, phase="Enviando", label=f"{len(paths)} elementos")
            results_lock = threading.Lock()
            defer = len(paths) > 1000
            pending_origins = []

            def process_one(path):
                nonlocal cancelled
                try:
                    self._job_checkpoint(job)
                    before = self._job_value(job, "done", 0)
                    warning, trash_path = self._trash_to_local_device(path, job, defer_origin=defer)
                    with results_lock:
                        if warning:
                            warnings.append(warning)
                        elif defer and trash_path and os.path.lexists(path):
                            pending_origins.append((path, trash_path))
                        else:
                            removed.append(path)
                            if trash_path:
                                undo_pairs.append((trash_path, path))
                    # Ceder CPU/GIL a la ventana: sin esto, miles de
                    # renombres seguidos dejaban huecos UI de ~250 ms.
                    time.sleep(0.0002 if defer else 0)
                    if self._job_value(job, "done", 0) == before:
                        self._job_increment(job, "done", max(1, sizes.get(path, 1)))
                except InterruptedError:
                    cancelled = True
                except (OSError, GLib.Error, ValueError) as exc:
                    with results_lock:
                        failed.append(f"{os.path.basename(path)}: {getattr(exc, 'strerror', None) or exc}")

            if len(paths) > 1000:
                # Miles de renombres independientes: en serie tardaban
                # decenas de segundos saturando un núcleo.
                try:
                    same_device = os.stat(paths[0]).st_dev == os.stat(TRASH).st_dev if TRASH.exists() else False
                except OSError:
                    same_device = False
                with ThreadPoolExecutor(max_workers=1 if same_device else 4, thread_name_prefix="DCX-trash") as pool:
                    list(pool.map(process_one, paths))
            else:
                for path in paths:
                    process_one(path)
                    if cancelled:
                        break
            if pending_origins:
                # Copias ya en la Papelera local: una sola confirmación
                # durable y después se retiran los orígenes.
                self._job_update(job, cancellable=False, paused=False,
                                 phase="Finalizando", label="Confirmando y retirando orígenes…")
                files_dir, info_dir = self._ensure_trash_dirs()
                _fsync_directory(str(files_dir))
                _fsync_directory(str(info_dir))
                _syncfs_directory(str(files_dir))

                def remove_origin(pair):
                    path, trash_path = pair
                    try:
                        if os.path.isdir(path) and not os.path.islink(path):
                            self._remove_path_tree(path, job, progress=True, honor_cancel=False)
                        else:
                            os.unlink(path)
                    except OSError as exc:
                        with results_lock:
                            warnings.append(f"{os.path.basename(path)}: quedó guardado en la Papelera local, pero no se pudo retirar completamente el original ({exc.strerror or exc}).")
                        return
                    with results_lock:
                        removed.append(path)
                        undo_pairs.append((trash_path, path))
                    time.sleep(0)

                with ThreadPoolExecutor(max_workers=4, thread_name_prefix="DCX-trash-rm") as pool:
                    list(pool.map(remove_origin, pending_origins))
            moved = len(removed)

            if removed:
                self.itemsRemoved.emit(removed)
            if moved and _record and undo_pairs:
                self._record_undo("trash", "enviar a la Papelera", undo_pairs)
            if moved:
                self.toast.emit("Enviado a la Papelera local" if moved == 1 else f"{moved} elementos enviados a la Papelera local")
            if cancelled:
                self.toast.emit("Operación detenida; los elementos ya enviados a la Papelera se conservaron allí.")
            if warnings:
                self.toast.emit(warnings[0])
            if failed:
                detail = failed[0]
                self.toast.emit(f"No se pudieron enviar {len(failed)} elementos a la Papelera: {detail}")

        refresh = [os.path.dirname(p) for p in paths] + [str(TRASH / "files")]
        self._start_job("Enviando a la Papelera", 0, work, cancellable=True, unit="bytes",
                        suppress_dirs=refresh, refresh_dirs=refresh)

    @pyqtSlot("QVariant")
    def deleteForever(self, paths, _deferred=False):
        paths = paths.toVariant() if hasattr(paths, "toVariant") else paths
        if not _deferred and self._defer_if_many(paths, lambda snap: self.deleteForever(snap, _deferred=True)):
            return
        paths = [os.path.abspath(os.path.expanduser(str(p))) for p in (paths or []) if p]
        paths = list(dict.fromkeys(paths))
        protected = [p for p in paths if _is_protected_path(p)]
        if protected:
            self.toast.emit("Ese elemento está protegido y no se puede eliminar.")
            paths = [p for p in paths if p not in protected]
        if not paths:
            return

        def work(job):
            removed, failed, cancelled = [], [], False
            self._job_update(job, total=0, done=0, phase="Eliminando", label="Preparando…")
            for p in paths:
                try:
                    self._job_checkpoint(job)
                    if not os.path.lexists(p):
                        raise FileNotFoundError(p)
                    self._job_update(job, label=f"Eliminando {os.path.basename(p) or p}…")
                    try:
                        self._remove_path_tree(p, job)
                    except PermissionError:
                        if not self._privileged_ready:
                            raise
                        self._privileged_request({"op": "delete", "path": p})
                        self._job_increment(job, "done", 1)
                    removed.append(p)
                except InterruptedError:
                    cancelled = True
                    break
                except (OSError, RuntimeError) as exc:
                    failed.append(f"{os.path.basename(p)}: {getattr(exc, 'strerror', None) or exc}")
            if removed:
                self.itemsRemoved.emit(removed)
            if cancelled:
                self.toast.emit("Eliminación detenida. Los elementos ya eliminados no se pueden recuperar.")
            if failed:
                self.toast.emit(f"No se pudieron eliminar {len(failed)} elementos: {failed[0]}")

        refresh = [os.path.dirname(p) for p in paths]
        self._start_job("Eliminando", 0, work, cancellable=True, unit="items",
                        suppress_dirs=refresh, refresh_dirs=refresh)

    # ------------------------------------------------------------------ papelera
    @pyqtSlot(result="QVariant")
    def _trash_entries(self):
        out = []
        files = TRASH / "files"
        if files.is_symlink() or (TRASH / "info").is_symlink():
            return out
        try:
            for e in os.scandir(files):
                if e.name.startswith((".devcenterx-files-trash-", ".quantum-trash-")):
                    continue
                try:
                    txt = _read_text_limited(TRASH / "info" / (e.name + ".trashinfo"), 64 * 1024)
                    m = re.search(r"^Path=(.*)$", txt, re.M)
                    origin = urllib.parse.unquote(m.group(1)) if m else ""
                except (OSError, ValueError):
                    origin = ""
                out.append(self._entry_obj(e.path, name=e.name, origin=origin))
        except OSError:
            pass
        return out

    @pyqtSlot(result="QVariant")
    def trashList(self):
        return [e.to_dict() for e in self._trash_entries()]

    @pyqtSlot("QVariant")
    def restore(self, paths, _deferred=False):
        paths = paths.toVariant() if hasattr(paths, "toVariant") else paths
        if not _deferred and self._defer_if_many(paths, lambda snap: self.restore(snap, _deferred=True)):
            return
        paths = [os.path.abspath(str(p)) for p in (paths or []) if p]
        if not paths:
            return

        def work(job):
            restored, restored_paths, failed, cancelled = 0, [], [], False
            total, sizes = self._measure_sources(paths, job, "Restaurando")
            for index, path in enumerate(paths):
                name = os.path.basename(path)
                info = TRASH / "info" / (name + ".trashinfo")
                self._job_update(job, phase="Restaurando", label=name)
                try:
                    if os.path.dirname(path) != str(TRASH / "files") or (TRASH / "files").is_symlink() or (TRASH / "info").is_symlink():
                        raise ValueError("Ese elemento no pertenece a la Papelera local")
                    contents = _read_text_limited(info, 64 * 1024)
                    match = re.search(r"^Path=(.*)$", contents, re.M)
                    if not match:
                        raise ValueError("Faltan los datos de la ubicación original")
                    original = urllib.parse.unquote(match.group(1))
                    if (not os.path.isabs(original) or "\x00" in original
                            or os.path.basename(original) in ("", ".", "..")):
                        raise ValueError("La ubicación original guardada no es válida")
                    parent = os.path.dirname(original)
                    # No crear rutas inexistentes: si la USB está desconectada, hacerlo
                    # podría crear accidentalmente una carpeta vacía en el disco del PC.
                    if not parent or not os.path.isdir(parent):
                        raise FileNotFoundError("Conecta la unidad original para restaurar este elemento")
                    self._job_checkpoint(job)
                    for _attempt in range(20):
                        destination = self._free_name(parent, os.path.basename(original))
                        try:
                            self._publish_no_replace(path, destination)
                            self._sync_directory_if_local(parent)
                        except OSError as exc:
                            if exc.errno == errno.EEXIST and _attempt < 19:
                                continue
                            if exc.errno != errno.EXDEV:
                                raise
                            if os.path.isdir(path) and not os.path.islink(path):
                                staged = tempfile.mkdtemp(prefix=".devcenterx-restore-", dir=parent)
                                os.rmdir(staged)
                                try:
                                    self._copy_path_stream(path, staged, job, progress=True)
                                    self._job_checkpoint(job)
                                    self._publish_no_replace(staged, destination)
                                    self._sync_directory_if_local(parent)
                                except Exception:
                                    if os.path.isdir(staged) and not os.path.islink(staged):
                                        shutil.rmtree(staged, ignore_errors=True)
                                    raise
                                self._job_update(job, phase="Finalizando", label="Retirando elemento de la Papelera…",
                                                 cancellable=False, paused=False)
                                if not self._is_mtp_path(parent):
                                    _syncfs_directory(parent)
                                self._remove_path_tree(path, job, progress=True, honor_cancel=False)
                                self._job_update(job, cancellable=True)
                            elif os.path.islink(path):
                                self._copy_path_stream(path, destination, job, progress=True)
                                self._job_checkpoint(job)
                                self._job_update(job, phase="Finalizando", label="Retirando elemento de la Papelera…")
                                os.unlink(path)
                            else:
                                self._copy_file_stream(path, destination, job, progress=True)
                                self._job_checkpoint(job)
                                self._job_update(job, phase="Finalizando", label="Retirando elemento de la Papelera…")
                                os.unlink(path)
                        break
                    restored += 1
                    restored_paths.append(path)
                    if self._job_value(job, "done", 0) < total:
                        # Completa los bytes de elementos movidos por rename en el mismo volumen.
                        self._job_increment(job, "done", max(0, min(total - self._job_value(job, "done", 0), sizes.get(path, 1))))
                    try:
                        info.unlink(missing_ok=True)
                    except OSError:
                        failed.append(f"{name}: se restauró el elemento, pero no se pudieron limpiar sus metadatos de la Papelera")
                except InterruptedError:
                    cancelled = True
                    break
                except (OSError, ValueError, AttributeError) as exc:
                    failed.append(f"{name}: {getattr(exc, 'strerror', None) or exc}")
                # En la siguiente iteración vuelve a mostrarse el progreso de transferencia.

            self._job_update(job, phase="Finalizando", label="Actualizando Papelera…")
            if cancelled:
                self.toast.emit("Restauración detenida; el elemento de origen que no se alcanzó a restaurar permanece en la Papelera.")
            if restored_paths:
                self.itemsRemoved.emit(restored_paths)
            if restored:
                self.toast.emit("Elemento restaurado en su ubicación original" if restored == 1
                                else f"{restored} elementos restaurados en sus ubicaciones originales")
            if failed:
                self.toast.emit("No se pudieron restaurar algunos elementos: " + failed[0])

        self._start_job("Restaurando desde la Papelera", 0, work, cancellable=True, unit="bytes",
                        suppress_dirs=[str(TRASH / "files")],
                        refresh_dirs=[str(TRASH / "files")])

    @pyqtSlot()
    def emptyTrash(self):
        if (TRASH / "files").is_symlink() or (TRASH / "info").is_symlink():
            self.toast.emit("La carpeta de la Papelera es un enlace simbólico; no se vaciará por seguridad.")
            return
        def work(job):
            items = ([p for p in (TRASH / "files").iterdir()
                      if not p.name.startswith((".devcenterx-files-trash-", ".quantum-trash-"))]
                     if (TRASH / "files").exists() else [])
            removed, failed, cancelled = [], [], False
            self._job_update(job, total=0, done=0, phase="Eliminando", label="Preparando Papelera…")
            for p in items:
                if not os.path.lexists(p):
                    continue
                try:
                    self._job_checkpoint(job)
                    self._job_update(job, phase="Eliminando", label=f"Vaciando {p.name}")
                    self._remove_path_tree(str(p), job)
                    removed.append(str(p))
                    try:
                        (TRASH / "info" / (p.name + ".trashinfo")).unlink(missing_ok=True)
                    except OSError:
                        pass
                except InterruptedError:
                    cancelled = True
                    break
                except OSError as exc:
                    failed.append(f"{p.name}: {exc.strerror or exc}")
            if removed:
                self.itemsRemoved.emit(removed)
            if cancelled:
                self.toast.emit("Vaciado detenido. Los elementos ya eliminados no se pueden recuperar.")
            if failed:
                self.toast.emit(f"No se pudieron eliminar {len(failed)} elementos de la Papelera: {failed[0]}")
        self._start_job("Vaciando la Papelera", 0, work, cancellable=True, unit="items")

    # ------------------------------------------------------------------ portapapeles
    @pyqtSlot(str, str)
    def copyTextLabel(self, value, label):
        text = str(value or "")
        if not text:
            return
        QGuiApplication.clipboard().setText(text)
        self.toast.emit(str(label or "Copiado"))

    @pyqtSlot(str)
    def copyText(self, value):
        """Copia texto simple al portapapeles sin convertirlo en una operación de archivos."""
        text = str(value or "")
        if not text:
            return
        QGuiApplication.clipboard().setText(text)
        self.toast.emit("Ubicación copiada")

    @pyqtSlot("QVariant", bool)
    def setClipboard(self, paths, cut):
        paths = paths.toVariant() if hasattr(paths, "toVariant") else paths
        paths = [str(p) for p in (paths or [])]
        if not paths:
            return
        self._cut = bool(cut)
        self._cut_paths_cache = list(paths) if cut else []
        self._cut_set = set(self._cut_paths_cache)
        self._own_clipboard_paths = list(paths)
        self._clipboard_generation += 1
        generation = self._clipboard_generation
        self._clipboard_version += 1
        self.clipboardChanged.emit()
        self.toast.emit(("Cortado: " if cut else "Copiado: ") + (os.path.basename(paths[0]) if len(paths) == 1 else f"{len(paths)} elementos"))

        def build():
            # Construir 100.000 QUrl + textos en el hilo de la ventana
            # bloqueaba; se prepara en un hilo y se publica de una vez.
            md = QMimeData()
            urls = [QUrl.fromLocalFile(p) for p in paths]
            md.setUrls(urls)
            gnome = ("cut" if cut else "copy") + "\n" + "\n".join(u.toString() for u in urls)
            md.setData("x-special/gnome-copied-files", gnome.encode())
            md.setText("\n".join(paths))
            self._clipboardReady.emit((generation, md))

        if len(paths) > 5000:
            threading.Thread(target=build, daemon=True, name="DevCenterX-clipboard").start()
        else:
            build()

    def _apply_clipboard(self, payload):
        generation, md = payload
        if generation != self._clipboard_generation:
            return
        # Nuestro propio cambio no debe re-analizar 100.000 URLs al volver
        # la señal dataChanged: ya sabemos qué pusimos.
        self._own_clipboard = True
        QGuiApplication.clipboard().setMimeData(md)

    def _cut_paths_from_clipboard(self):
        md = QGuiApplication.clipboard().mimeData()
        mime = "x-special/gnome-copied-files"
        if not md or not md.hasFormat(mime):
            return []
        lines = bytes(md.data(mime)).decode("utf-8", errors="replace").splitlines()
        if not lines or lines[0].strip().lower() != "cut":
            return []

        urls = [url for url in md.urls() if url.isLocalFile()] if md.hasUrls() else []
        if not urls:
            urls = [
                QUrl.fromEncoded(line.strip().encode("utf-8"))
                for line in lines[1:] if line.strip()
            ]

        paths = []
        seen = set()
        for url in urls:
            if not url.isLocalFile():
                continue
            path = os.path.abspath(os.path.expanduser(url.toLocalFile()))
            if path not in seen:
                seen.add(path)
                paths.append(path)
        return paths

    def _clear_clipboard_if_matches(self, uris):
        # Solo se limpia si el portapapeles sigue siendo el nuestro (un
        # cambio externo limpia _own_clipboard_paths en _clipboard_changed);
        # así no hay que convertir 100.000 URLs en el hilo de la ventana.
        if self._own_clipboard_paths is not None and len(uris or []) == len(self._own_clipboard_paths):
            self._own_clipboard = True
            self._own_clipboard_paths = None
            self._cut_paths_cache = []
            self._cut_set = set()
            self._cut = False
            QGuiApplication.clipboard().clear()
            self._clipboard_version += 1
            self.clipboardChanged.emit()

    def _clipboard_changed(self):
        if self._own_clipboard:
            self._own_clipboard = False
            return
        self._own_clipboard_paths = None
        # Se analiza una sola vez por cambio externo.
        self._cut_paths_cache = self._cut_paths_from_clipboard()
        self._cut_set = set(self._cut_paths_cache)
        self._cut = bool(self._cut_paths_cache)
        self._clipboard_version += 1
        self.clipboardChanged.emit()

    @pyqtProperty("QVariant", notify=clipboardChanged)
    def cutPaths(self):
        return list(self._cut_paths_cache)

    @pyqtProperty("QVariant", notify=clipboardChanged)
    def cutSet(self):
        # Compatibilidad; la vista usa fm.isCut(path) sin convertir el set a JS.
        return {path: True for path in self._cut_paths_cache}

    @pyqtProperty(bool, notify=clipboardChanged)
    def canPaste(self):
        if self._own_clipboard_paths:
            return True
        md = QGuiApplication.clipboard().mimeData()
        return bool(md and md.hasUrls())

    @pyqtSlot(str)
    def paste(self, dest):
        if self._own_clipboard_paths:
            paths = list(self._own_clipboard_paths)
            self._transfer(paths, dest, self._cut, paths if self._cut else None)
            return
        md = QGuiApplication.clipboard().mimeData()
        if not md or not md.hasUrls():
            return
        urls = [u for u in md.urls() if u.isLocalFile()]
        paths = [u.toLocalFile() for u in urls]
        cut = self._cut
        if md.hasFormat("x-special/gnome-copied-files"):
            cut = bytes(md.data("x-special/gnome-copied-files")).decode(errors="ignore").startswith("cut")
        clipboard_uris = [u.toString() for u in urls] if cut else []
        self._transfer(paths, dest, cut, clipboard_uris if cut else None)

    # ------------------------------------------------------------------ copiar / mover
    @pyqtSlot("QVariant", str, bool)
    def transfer(self, paths, dest, move):
        return self._transfer(paths, dest, move, None)

    @pyqtProperty(int, notify=failedTransferChanged)
    def failedTransferCount(self):
        failed = self._last_failed_transfer
        return len(failed["paths"]) if failed else 0

    @pyqtSlot()
    def retryFailedTransfer(self):
        failed = self._last_failed_transfer
        if not failed:
            return
        self._last_failed_transfer = None
        self.failedTransferChanged.emit()
        self._transfer(list(failed["paths"]), failed["dest"], failed["move"], None)

    @staticmethod
    def _transfer_sources(process_source, valid, top_workers):
        """Procesa todas las fuentes; un fallo no cancela las demás.

        Devuelve la lista de (fuente, mensaje) fallidas. La cancelación del
        usuario sí detiene todo.
        """
        failures = []
        if top_workers > 1:
            with ThreadPoolExecutor(max_workers=top_workers, thread_name_prefix="DCX-transfer") as pool:
                futures = {pool.submit(process_source, source): source for source in valid}
                for future, source in futures.items():
                    try:
                        future.result()
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        failures.append((source, _error_es(exc)))
        else:
            for source in valid:
                try:
                    process_source(source)
                except InterruptedError:
                    raise
                except Exception as exc:
                    failures.append((source, _error_es(exc)))
        return failures

    def _defer_if_many(self, paths, fn):
        """Preparar decenas de miles de rutas no debe congelar la ventana."""
        if paths is not None and len(paths) > 3000:
            snapshot = list(paths)
            threading.Thread(target=lambda: fn(snapshot), daemon=True,
                             name="DevCenterX-prepare").start()
            self.toast.emit(f"Preparando {len(snapshot)} elementos…")
            return True
        return False

    def _transfer(self, paths, dest, move, clear_clipboard_uris=None, _deferred=False):
        paths = paths.toVariant() if hasattr(paths, "toVariant") else paths
        # Validar decenas de miles de rutas (realpath+lexists por elemento,
        # carísimo en USB NTFS/FUSE) no debe congelar la ventana: se hace en
        # un hilo y la tarea aparece al terminar de validar.
        if not _deferred and paths is not None and len(paths) > 3000:
            snapshot = list(paths)
            threading.Thread(
                target=lambda: self._transfer(snapshot, dest, move, clear_clipboard_uris, _deferred=True),
                daemon=True, name="DevCenterX-transfer-validate").start()
            self.toast.emit(f"Preparando {len(snapshot)} elementos…")
            return None
        dest = os.path.abspath(os.path.expanduser(dest or ""))
        destination_exists = bool(dest and os.path.isdir(dest))
        if not destination_exists and self._privileged_ready and dest:
            try:
                destination_exists = bool(self._privileged_request({"op": "is_dir", "path": dest}).get("is_dir"))
            except OSError:
                destination_exists = False
        if not destination_exists:
            self.toast.emit("El destino ya no está disponible")
            return None

        destination_real = os.path.realpath(dest)
        valid, rejected, same_folder = [], 0, 0
        seen = set()
        for path in paths or []:
            if not path:
                continue
            source = os.path.abspath(os.path.expanduser(str(path)))
            identity = os.path.normcase(os.path.realpath(source))
            exists = os.path.lexists(source)
            if not exists and self._privileged_ready:
                try:
                    self._privileged_request({"op": "is_dir", "path": source})
                    exists = True
                except OSError:
                    exists = False
            if identity in seen or not exists:
                rejected += 1
                continue
            seen.add(identity)
            try:
                common = os.path.commonpath([identity, os.path.normcase(destination_real)])
            except ValueError:
                common = ""
            if common == identity and identity != os.path.normcase(destination_real):
                rejected += 1
                continue
            if identity == os.path.normcase(destination_real):
                rejected += 1
                continue
            if move and _is_protected_path(source):
                rejected += 1
                continue
            if move and os.path.dirname(source) == dest:
                same_folder += 1
                continue
            valid.append(source)

        if not valid:
            if same_folder and not rejected:
                self.toast.emit("Ya está en esta carpeta" if same_folder == 1
                                else "Ya están en esta carpeta")
                if clear_clipboard_uris:
                    self._clearClipboardIfMatches.emit(list(clear_clipboard_uris))
            else:
                self.toast.emit("No hay elementos válidos para transferir")
            return None
        if rejected:
            self.toast.emit(f"Se omitieron {rejected} elementos inválidos o que crearían un ciclo")

        where = os.path.basename(dest) or dest
        title = ("Moviendo " if move else "Copiando ") + (
            f"«{os.path.basename(valid[0])}»" if len(valid) == 1 else f"{len(valid)} elementos"
        ) + f" a {where}"

        def remove_partial(path):
            try:
                if os.path.islink(path) or not os.path.isdir(path):
                    os.unlink(path)
                else:
                    shutil.rmtree(path)
            except FileNotFoundError:
                pass

        def check_cancel(job):
            self._job_checkpoint(job)

        measured = {}

        def measure_size(job):
            # Total real (bytes y archivos) recorriendo en el hilo de trabajo:
            # progreso, velocidad y tiempo estimado dejan de ser indeterminados.
            # La ventana sigue respondiendo y se puede cancelar mientras analiza.
            total = 0
            files_total = 0
            mtp = any(self._is_mtp_path(candidate) for candidate in [dest] + valid)
            self._job_update(job, phase="Preparando", label="Analizando archivos…",
                             total=0, done=0, filesDone=0, filesTotal=0)
            for source in valid:
                check_cancel(job)
                size = 0
                count = 0
                try:
                    info = os.lstat(source)
                except OSError:
                    measured[source] = (0, 0)
                    continue
                if mtp or not stat.S_ISDIR(info.st_mode):
                    size, count = info.st_size, 1
                else:
                    stack = [source]
                    while stack:
                        check_cancel(job)
                        current = stack.pop()
                        try:
                            entries = os.scandir(current)
                        except OSError:
                            continue
                        with entries:
                            for entry in entries:
                                try:
                                    child = entry.stat(follow_symlinks=False)
                                except OSError:
                                    continue
                                if stat.S_ISDIR(child.st_mode):
                                    stack.append(entry.path)
                                else:
                                    size += child.st_size
                                    count += 1
                                    if count % 2000 == 0:
                                        self._job_update(
                                            job, label=f"Analizando… {files_total + count:,} archivos")
                measured[source] = (size, count)
                total += size
                files_total += count
            if mtp:
                total = 0  # MTP no ofrece tamaños fiables de carpeta
            self._job_update(job, total=total, done=0, filesDone=0,
                             filesTotal=files_total,
                             phase=("Moviendo" if move else "Copiando"), label="")
            return total

        def copy_any(src, dst, job):
            # No exponer archivos parciales: el elemento completo aparece de golpe
            # después de verificarlo y confirmar el rename atómico.
            self._copy_path_atomic(src, dst, job, progress=True)

        def work(job):
            try:
                measure_size(job)
            except PermissionError:
                if not self._privileged_ready:
                    raise
                self._privileged_request({"op": "transfer", "sources": valid, "destination": dest, "move": bool(move)})
                self._job_update(job, done=self._job_value(job, "total", 0), label="")
                return

            quick = bool(self._prefs.get("quickMode", False))
            # Secuencial por defecto: dos escritores sobre el mismo disco (sobre
            # todo USB/HDD) se pelean, bajan la velocidad y traban la ventana.
            capacity = 4 if quick else 1
            usb_target = False
            mtp_transfer = any(self._is_mtp_path(candidate) for candidate in [dest] + valid)
            # Los teléfonos MTP gestionan una cola por sesión. Un solo flujo evita
            # consultas y escrituras concurrentes que bloquean libmtp/GVfs.
            if mtp_transfer:
                capacity = 1
            # Detecta tanto la USB de destino como una USB de origen en los cortes.
            for candidate in [dest] + valid:
                try:
                    mounted_source = subprocess.run(
                        ["findmnt", "-rn", "-T", candidate, "-o", "SOURCE"],
                        capture_output=True, text=True, timeout=3
                    ).stdout.strip()
                    if not mounted_source.startswith("/dev/"):
                        continue
                    parent = subprocess.run(
                        ["lsblk", "-dnro", "PKNAME", mounted_source],
                        capture_output=True, text=True, timeout=3
                    ).stdout.strip().splitlines()
                    target_disk = ("/dev/" + parent[0]) if parent and parent[0] else mounted_source
                    attrs = subprocess.run(
                        ["lsblk", "-dnro", "TRAN,RM,HOTPLUG", target_disk],
                        capture_output=True, text=True, timeout=3
                    ).stdout.split()
                    if attrs and attrs[0] == "usb":
                        # Las memorias USB pequeñas responden mejor a una sola
                        # escritura secuencial que a varios escritores compitiendo.
                        capacity = 1
                        usb_target = True
                        break
                except (OSError, subprocess.SubprocessError):
                    continue
            top_workers = min(len(valid), 2 if quick else 1)
            folder_workers = max(1, capacity // top_workers) if quick else 1
            if mtp_transfer or usb_target:
                top_workers = folder_workers = 1
            parallel = top_workers > 1 or folder_workers > 1
            label = ("MTP · transferencia secuencial estable" if mtp_transfer else
                     ("USB · escritura secuencial estable" if usb_target else
                      ("Transferencia paralela" if parallel else "")))
            self._job_update(job, parallel=parallel, label=label,
                             parallelWorkers=folder_workers, refreshPath=dest,
                             mtpTransfer=mtp_transfer)

            completed_pairs = []
            partial_failures = []
            completed_lock = threading.Lock()

            def process_source(source):
                check_cancel(job)
                target = self._reserve_free_name(dest, os.path.basename(source))
                try:
                    copied = False
                    if move:
                        try:
                            self._publish_no_replace(source, target)
                            self._sync_directory_if_local(os.path.dirname(source) or ".")
                            if os.path.dirname(source) != os.path.dirname(target):
                                self._sync_directory_if_local(os.path.dirname(target) or ".")
                            size, count = measured.get(source, (0, 1))
                            if size:
                                self._job_increment(job, "done", size)
                            self._job_increment(job, "filesDone", max(1, count))
                            with completed_lock:
                                completed_pairs.append((target, source))
                            return ""
                        except OSError as exc:
                            if exc.errno != errno.EXDEV:
                                raise
                    try:
                        copy_any(source, target, job)
                        copied = True
                    except _PartialCopyError as partial:
                        # Lo copiado ya está publicado. En mover NO se retira el
                        # origen: quedaría incompleto en destino y perdido aquí.
                        with completed_lock:
                            if not move:
                                completed_pairs.append((target, source))
                            partial_failures.append((source, str(partial)))
                        return ""
                    except Exception:
                        remove_partial(target)
                        raise
                    if move and copied:
                        # El original solo se retira después del commit del destino
                        # y de un syncfs que hace durable toda la copia.
                        check_cancel(job)
                        if not self._is_mtp_path(dest):
                            _syncfs_directory(dest)
                        self._job_update(job, cancellable=False, paused=False,
                                         phase="Finalizando",
                                         label=f"Retirando {os.path.basename(source)}…")
                        try:
                            if os.path.isdir(source) and not os.path.islink(source):
                                self._remove_path_tree(source, job, progress=True, honor_cancel=False)
                            else:
                                os.unlink(source)
                        except PermissionError:
                            if not self._privileged_ready:
                                raise
                            self._privileged_request({"op": "delete", "path": source})
                        self._job_update(job, cancellable=True, phase="Copiando", label="")
                    with completed_lock:
                        completed_pairs.append((target, source))
                    return ""
                except PermissionError:
                    if not self._privileged_ready:
                        raise
                    self._privileged_request({"op": "transfer", "sources": [source], "destination": dest, "move": bool(move)})
                    return ""
                finally:
                    self._release_name(target)

            failures = []
            try:
                failures = self._transfer_sources(process_source, valid, top_workers)
            finally:
                if completed_pairs:
                    self._record_undo("move" if move else "copy",
                                      ("mover" if move else "copiar") + f" {len(completed_pairs)} elemento(s)",
                                      completed_pairs)
                    completed_pairs.clear()
            failures = failures + partial_failures
            total = self._job_value(job, "total", 0)
            if total and not failures:
                self._job_update(job, done=total, phase="Finalizando", label="Comprobando destinos…")
            if failures:
                self._last_failed_transfer = {
                    "paths": [source for source, _ in failures],
                    "dest": dest, "move": bool(move),
                }
                self.failedTransferChanged.emit()
                first = failures[0][1]
                raise RuntimeError(
                    f"No se pudieron transferir {len(failures)} elemento(s); "
                    f"el resto sí se completó. Primero: {first}")
            if self._last_failed_transfer:
                self._last_failed_transfer = None
                self.failedTransferChanged.emit()

        initial_values = ({"clearClipboardUris": list(clear_clipboard_uris)}
                          if clear_clipboard_uris else None)
        refresh_dirs = [dest] + [os.path.dirname(source) for source in valid]
        return self._start_job(title, 0, work, cancellable=True,
                               initial_values=initial_values,
                               suppress_dirs=refresh_dirs, refresh_dirs=refresh_dirs)

    def _run_cancellable_process(self, command, job, phase, label, watch_folder=None):
        """Ejecuta utilidades pesadas con pausa, cancelación y salida de error acotada."""
        with tempfile.TemporaryFile(mode="w+b") as error_output:
            process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=error_output, start_new_session=True
            )
            paused = False

            def stop_process():
                nonlocal paused
                if process.poll() is not None:
                    return
                if paused:
                    try:
                        os.killpg(process.pid, signal.SIGCONT)
                    except ProcessLookupError:
                        pass
                    paused = False
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait()

            try:
                while process.poll() is None:
                    if watch_folder:
                        try:
                            if shutil.disk_usage(watch_folder).free < 128 * 1024 * 1024:
                                stop_process()
                                raise OSError(errno.ENOSPC, "Se detuvo la operación para no llenar el disco (quedan menos de 128 MB libres)", watch_folder)
                        except OSError as exc:
                            if exc.errno == errno.ENOSPC:
                                raise
                    if self._job_value(job, "cancel", False):
                        stop_process()
                        raise InterruptedError("Cancelado por el usuario")
                    wants_pause = bool(self._job_value(job, "paused", False))
                    if wants_pause != paused:
                        try:
                            os.killpg(process.pid, signal.SIGSTOP if wants_pause else signal.SIGCONT)
                            paused = wants_pause
                        except ProcessLookupError:
                            pass
                    self._job_update(
                        job, phase=phase,
                        label=("Pausado · " + label) if paused else label
                    )
                    time.sleep(0.15)
                return_code = process.returncode
                if return_code != 0:
                    error_output.flush()
                    error_output.seek(0, os.SEEK_END)
                    error_end = error_output.tell()
                    error_output.seek(max(0, error_end - 8192))
                    detail = error_output.read().decode("utf-8", errors="replace").strip()
                    detail = detail.splitlines()[-1] if detail else "La operación terminó con error."
                    raise RuntimeError(detail)
            except BaseException:
                stop_process()
                raise

    @pyqtSlot("QVariant", str)
    def compress(self, paths, folder, _deferred=False):
        paths = paths.toVariant() if hasattr(paths, "toVariant") else paths
        if not _deferred and self._defer_if_many(paths, lambda snap: self.compress(snap, folder, _deferred=True)):
            return None
        paths = [os.path.abspath(os.path.expanduser(str(p))) for p in (paths or []) if p]
        folder = os.path.abspath(os.path.expanduser(folder or ""))
        if not paths or not os.path.isdir(folder):
            self.toast.emit("Selecciona archivos válidos para comprimir.")
            return None
        relatives = []
        seen_relatives = set()
        for path in paths:
            try:
                relative = os.path.relpath(path, folder)
                if relative in (os.curdir, os.pardir) or relative.startswith(os.pardir + os.sep):
                    raise ValueError
                if not os.path.lexists(path):
                    raise FileNotFoundError(path)
                if relative not in seen_relatives:
                    seen_relatives.add(relative)
                    relatives.append(relative)
            except (OSError, ValueError):
                self.toast.emit("Todos los elementos que comprimas deben pertenecer a la carpeta actual.")
                return None

        name = (os.path.splitext(os.path.basename(paths[0]))[0] if len(paths) == 1 else "Archivos") + ".zip"
        out = self._free_name(folder, name)

        def work(job):
            nonlocal out
            fd, temporary = tempfile.mkstemp(prefix=".devcenterx-archive-", suffix=".zip", dir=folder)
            os.close(fd)
            try:
                self._run_cancellable_process(
                    ["bsdtar", "-a", "-cf", temporary, "-C", folder, "--"] + relatives,
                    job, "Comprimiendo", "Creando archivo comprimido…", watch_folder=folder
                )
                self._job_checkpoint(job)
                if not self._is_mtp_path(folder):
                    sync_fd = os.open(temporary, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
                    try:
                        os.fsync(sync_fd)
                    finally:
                        os.close(sync_fd)
                self._job_update(job, total=1, done=1, phase="Finalizando", label="Publicando archivo…")
                for _attempt in range(20):
                    try:
                        self._publish_no_replace(temporary, out)
                        break
                    except FileExistsError:
                        if _attempt >= 19:
                            raise
                        out = self._free_name(folder, name)
                self._sync_directory_if_local(folder)
            finally:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass

        return self._start_job(
            f"Comprimiendo en «{os.path.basename(out)}»", 0, work,
            cancellable=True, unit="items", suppress_dirs=[folder], refresh_dirs=[folder]
        )

    @pyqtSlot(str)
    def extract(self, path):
        path = os.path.abspath(os.path.expanduser(str(path or "")))
        folder = os.path.dirname(path)
        if not os.path.isfile(path) or not os.path.isdir(folder) or not self.isArchive(path):
            self.toast.emit("Selecciona un archivo comprimido válido.")
            return None
        try:
            if os.path.getsize(path) > shutil.disk_usage(folder).free:
                self.toast.emit("No hay espacio libre suficiente para descomprimir aquí.")
                return None
        except OSError:
            pass
        base = os.path.basename(path)
        for ext in (".tar.gz", ".tar.xz", ".tar.zst", ".tar.bz2", ".tgz", ".zip", ".7z", ".rar", ".tar", ".iso"):
            if base.lower().endswith(ext):
                base = base[: -len(ext)]
                break
        out = self._free_name(folder, base or "Extraído")

        def work(job):
            nonlocal out
            staging = tempfile.mkdtemp(prefix=".devcenterx-extract-", dir=folder)
            committed = False
            try:
                # bsdtar sin -P rechaza «..», quita «/» inicial y no extrae a
                # través de enlaces (verificado con un archivo malicioso).
                self._run_cancellable_process(
                    ["bsdtar", "-xf", path, "-C", staging],
                    job, "Extrayendo", "Extrayendo en una ubicación temporal segura…",
                    watch_folder=folder
                )
                self._job_checkpoint(job)
                self._job_update(job, total=1, done=1, phase="Finalizando", label="Publicando carpeta extraída…")
                for _attempt in range(20):
                    try:
                        self._publish_no_replace(staging, out)
                        break
                    except FileExistsError:
                        if _attempt >= 19:
                            raise
                        out = self._free_name(folder, base or "Extraído")
                committed = True
                self._sync_directory_if_local(folder)
            finally:
                if not committed:
                    try:
                        self._remove_path_tree(staging, job=None, progress=False)
                    except OSError:
                        shutil.rmtree(staging, ignore_errors=True)

        return self._start_job(
            f"Descomprimiendo «{os.path.basename(path)}»", 0, work,
            cancellable=True, unit="items", suppress_dirs=[folder], refresh_dirs=[folder]
        )

    @pyqtSlot(str, result=bool)
    def isArchive(self, path):
        return bool(re.search(r"\.(zip|7z|rar|tar|tgz|tar\.(gz|xz|zst|bz2))$", path, re.I))

    # ------------------------------------------------------------------ tareas en segundo plano
    def _job_update(self, job, **values):
        with self._jobs_lock:
            job.update(values)
            if values.get("cancellable") is True and job.get("cancelWhenCancellable"):
                job["cancel"] = True
                job["paused"] = False
                job["cancelWhenCancellable"] = False

    def _job_value(self, job, key, default=None):
        with self._jobs_lock:
            return job.get(key, default)

    def _job_increment(self, job, key, amount):
        with self._jobs_lock:
            job[key] = job.get(key, 0) + amount

    def _start_job(self, title, total, work, cancellable=False, unit="bytes", suppress_dirs=None,
                   initial_values=None, refresh_dirs=None):
        # Durante la tarea el watcher de origen/destino queda suprimido: sin
        # tormentas de refresco. Al terminar se refresca una sola vez.
        normalized_dirs = tuple(sorted({
            os.path.normpath(os.path.abspath(str(path)))
            for path in list(suppress_dirs or []) + list(refresh_dirs or []) if path
        }))
        normalized_refresh = tuple(sorted({
            os.path.normpath(os.path.abspath(str(path)))
            for path in (refresh_dirs or []) if path
        }))
        with self._jobs_lock:
            self._job_seq += 1
            jid = str(self._job_seq)
            job = {"id": jid, "title": title, "total": total, "label": "", "phase": "En cola", "cancel": False, "paused": False,
                   "cancellable": cancellable, "unit": unit, "start": time.time(),
                   "suppressDirs": normalized_dirs, "refreshDirs": normalized_refresh,
                   "done": 0, "filesDone": 0, "filesTotal": 0, "speed": 0.0,
                   "_speedDone": 0, "_speedTime": time.time()}
            if initial_values:
                job.update(initial_values)
            self._jobs[jid] = job
        if normalized_dirs:
            with self._watch_suppression_lock:
                self._suppressed_watch_dirs.update(normalized_dirs)
        if self._prefs.get("quickMode", False):
            self._quick_refresh_timer.stop()
            with self._quick_cache_lock:
                self._quick_prefetch_generation += 1

        def run():
            # Prioridad baja de CPU/IO para el hilo de trabajo: la ventana
            # manda aunque el disco y el procesador estén saturados.
            try:
                os.nice(5)
            except OSError:
                pass
            try:
                libc = ctypes.CDLL(None, use_errno=True)
                libc.syscall(251, 1, 0, (2 << 13) | 7)  # ioprio_set BE nivel 7
            except Exception:
                pass
            err = ""
            acquired = False
            try:
                quick = bool(self._prefs.get("quickMode", False))
                self._job_update(job, phase=("" if quick else "En cola"),
                                 parallel=quick, label=("Modo rápido · sin cola" if quick else "Esperando turno…"))
                while not acquired and not quick:
                    if self._job_value(job, "cancel", False):
                        raise InterruptedError("Cancelado en cola")
                    if self._job_value(job, "paused", False):
                        self._job_checkpoint(job)
                    acquired = self._io_job_slots.acquire(timeout=0.15)
                    # Si se activa Modo rápido mientras la tarea espera, pasa de inmediato.
                    quick = bool(self._prefs.get("quickMode", False))
                self._job_update(job, phase="", parallel=quick,
                                 label=("Ejecutando en paralelo" if quick else ""))
                self._job_checkpoint(job)
                work(job)
            except InterruptedError:
                err = "Cancelado"
            except PermissionError:
                err = "No tienes permiso para escribir ahí."
            except OSError as e:
                no_space = {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC), getattr(errno, "EFBIG", errno.ENOSPC)}
                err = "No hay espacio suficiente o se alcanzó la cuota del destino." if e.errno in no_space else f"Error: {e.strerror or e}"
            except Exception as e:
                err = str(e)
            finally:
                if acquired:
                    self._io_job_slots.release()
            self._jobEnded.emit(jid, title, err)

        try:
            threading.Thread(target=run, daemon=True, name=f"DevCenterX-job-{jid}").start()
        except RuntimeError as exc:
            with self._jobs_lock:
                self._jobs.pop(jid, None)
            if normalized_dirs:
                self._release_watch_suppression(normalized_dirs)
            self.toast.emit(f"No se pudo iniciar la tarea: {exc}")
            return
        self._job_timer.start()
        self.jobsChanged.emit()
        return jid

    def _job_end(self, jid, title, err):
        with self._jobs_lock:
            finished = self._jobs.pop(jid, None)
            empty = not self._jobs
        if finished and not err and finished.get("clearClipboardUris"):
            self._clear_clipboard_if_matches(finished["clearClipboardUris"])
        if finished and finished.get("suppressDirs"):
            directories = finished["suppressDirs"]
            QTimer.singleShot(1800, lambda dirs=directories: self._release_watch_suppression(dirs))
        if finished and finished.get("refreshDirs"):
            for directory in finished["refreshDirs"]:
                with self._quick_cache_lock:
                    self._quick_cache.pop(_folder_path_key(directory), None)
                self.dirChanged.emit(directory)
        if empty:
            self._job_timer.stop()
            if self._prefs.get("quickMode", False):
                self._quick_refresh_timer.start(1800)
        self.jobsChanged.emit()
        self.jobFinished.emit(title, err)

    def _tick_jobs(self):
        """Velocidad suavizada (EMA) y aviso a QML, 2 veces por segundo."""
        now = time.time()
        with self._jobs_lock:
            for job in self._jobs.values():
                elapsed = now - job.get("_speedTime", now)
                if elapsed >= 0.4:
                    instant = max(0, job.get("done", 0) - job.get("_speedDone", 0)) / elapsed
                    previous = job.get("speed", 0.0)
                    job["speed"] = instant if not previous else previous * 0.6 + instant * 0.4
                    job["_speedDone"] = job.get("done", 0)
                    job["_speedTime"] = now
        self.jobsChanged.emit()

    @pyqtProperty("QVariant", notify=jobsChanged)
    def jobs(self):
        with self._jobs_lock:
            snapshot = [dict(job) for job in self._jobs.values()]
        out = []
        for j in snapshot:
            frac = min(1.0, j["done"] / j["total"]) if j["total"] else 0
            speed = j.get("speed", 0.0)
            left = ""
            if j["unit"] == "bytes" and j["total"] and speed > 1024 and frac < 1:
                secs = (j["total"] - j["done"]) / speed
                left = ("quedan unos %d segundos" % max(1, secs) if secs < 90
                        else "quedan unos %d minutos" % (secs / 60 + 0.5))
            out.append({"id": j["id"], "title": j["title"], "frac": frac, "label": j["label"], "left": left,
                        "phase": j.get("phase", ""), "parallel": bool(j.get("parallel", False)),
                        "parallelWorkers": int(j.get("parallelWorkers", 1)),
                        "indeterminate": j.get("phase", "") in ("En cola", "Preparando", "Finalizando") or not j["total"],
                        "detail": ((f"{human_size(j['done'])} de {human_size(j['total'])}" if j["total"] else (f"{human_size(j['done'])} transferidos" if j["unit"] == "bytes" else f"{j['done']:,} elementos procesados"))
                                   + (f" · {j.get('filesDone', 0):,} de {j['filesTotal']:,} archivos" if j.get("filesTotal") else "")
                                   + (f" · {human_size(speed)}/s" if speed > 1024 and j["unit"] == "bytes" else "")),
                        "paused": j["paused"], "cancellable": j["cancellable"],
                        "refreshPath": j.get("refreshPath", ""),
                        "mtpTransfer": bool(j.get("mtpTransfer", False))})
        return out

    @pyqtSlot()
    def cancelAllJobs(self):
        """Solicita una salida segura: cancela ahora o al terminar la fase no interrumpible."""
        with self._jobs_lock:
            for job in self._jobs.values():
                job["paused"] = False
                if job.get("cancellable", False):
                    job["cancel"] = True
                else:
                    job["cancelWhenCancellable"] = True
        self.jobsChanged.emit()

    @pyqtSlot(str)
    def cancelJob(self, jid):
        with self._jobs_lock:
            job = self._jobs.get(jid)
            if job and job.get("cancellable", False):
                job["cancel"] = True

    @pyqtSlot(str)
    def pauseJob(self, jid):
        with self._jobs_lock:
            job = self._jobs.get(jid)
            if job and job.get("cancellable", False):
                job["paused"] = not job["paused"]
        if job:
            self.jobsChanged.emit()

    # ------------------------------------------------------------------ búsqueda
    @pyqtSlot(str, str, result=int)
    def search(self, folder, query):
        self._search_token += 1
        token = self._search_token
        q = query.strip().lower()
        hidden = bool(self._prefs.get("showHidden"))

        def run():
            batch, count, errors = [], 0, []
            last = time.time()

            def on_error(exc):
                errors.append(exc)

            try:
                if not os.path.isdir(folder):
                    raise FileNotFoundError(folder)
                for root, dirs, files in os.walk(folder, onerror=on_error, followlinks=False):
                    if token != self._search_token:
                        return
                    if not hidden:
                        dirs[:] = [d for d in dirs if not d.startswith(".")]
                    for name in dirs + files:
                        if token != self._search_token:
                            return
                        if q in name.lower() and (hidden or not name.startswith(".")):
                            batch.append(self._entry_obj(os.path.join(root, name)))
                            count += 1
                            if count >= 1000:
                                break
                    if batch and time.time() - last > 0.3:
                        current_batch, batch, last = batch, [], time.time()
                        if token == self._search_token:
                            self._modelBatch.emit(current_batch)
                            self.searchResults.emit(token, count, False)
                    if count >= 1000:
                        break
            except (OSError, RuntimeError) as exc:
                errors.append(exc)

            if token != self._search_token:
                return
            if errors:
                self.toast.emit("No se pudieron revisar todas las carpetas; algunos resultados podrían faltar.")
            if batch:
                self._modelBatch.emit(batch)
            self._modelFinish.emit()
            self.searchResults.emit(token, count, True)

        threading.Thread(target=run, daemon=True, name=f"DevCenterX-search-{token}").start()
        return token

    # ------------------------------------------------------------------ arrastrar fuera
    @pyqtSlot("QVariant", result=int)
    def startExternalDrag(self, paths):
        """Entrega archivos y carpetas a cualquier destino mediante un arrastre nativo de Qt."""
        paths = paths.toVariant() if hasattr(paths, "toVariant") else paths
        valid = []
        seen = set()
        for value in paths or []:
            path = os.path.abspath(os.path.expanduser(str(value)))
            identity = os.path.normcase(path)
            if identity in seen or not os.path.lexists(path):
                continue
            seen.add(identity)
            valid.append(path)
        if not valid:
            return int(Qt.DropAction.IgnoreAction.value)

        window = QGuiApplication.focusWindow()
        if window is None:
            window = next((item for item in QGuiApplication.topLevelWindows() if item.isVisible()), None)
        if window is None:
            self.toast.emit("No se pudo iniciar el arrastre")
            return int(Qt.DropAction.IgnoreAction.value)

        try:
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(path) for path in valid])

            drag = QDrag(window)
            drag.setMimeData(mime)

            # La vista previa utiliza el icono MIME real del primer elemento.
            database = QMimeDatabase()
            mime_type = database.mimeTypeForFile(valid[0])
            icon = QIcon.fromTheme(mime_type.iconName())
            if icon.isNull():
                icon = QIcon.fromTheme("folder" if os.path.isdir(valid[0]) else "text-x-generic")
            pixmap = icon.pixmap(QSize(64, 64))
            if not pixmap.isNull():
                drag.setPixmap(pixmap)
                drag.setHotSpot(QPoint(24, 24))

            # Al salir a otra app solo se ofrece copiar, como al subir/adjuntar archivos.
            # Los movimientos dentro del explorador siguen siendo gestionados por handleDrop.
            action = drag.exec(Qt.DropAction.CopyAction, Qt.DropAction.CopyAction)
            return int(action.value)
        except Exception as exc:
            self.toast.emit(f"No se pudo arrastrar el elemento: {exc}")
            return int(Qt.DropAction.IgnoreAction.value)

    @pyqtSlot("QVariant", result="QVariant")
    def localPaths(self, urls):
        urls = urls.toVariant() if hasattr(urls, "toVariant") else urls
        out = []
        for u in urls or []:
            if hasattr(u, "isLocalFile"):
                if u.isLocalFile():
                    out.append(u.toLocalFile())
                continue
            u = str(u)
            if u.startswith("file://"):
                parsed = urllib.parse.urlparse(u)
                if parsed.netloc in ("", "localhost"):
                    out.append(urllib.parse.unquote(parsed.path))
        return out


def main():
    os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "Basic")
    app = QGuiApplication(sys.argv)
    # La interfaz usa Material Symbols mediante ligaduras (por ejemplo, "folder_open").
    # Cargar la fuente incluida antes de construir QML evita que esos nombres se dibujen
    # como texto cuando el sistema no tiene instalada la fuente de Google.
    symbols_font = HERE / "assets" / "fonts" / "MaterialSymbolsRounded.ttf"
    if symbols_font.is_file():
        font_id = QFontDatabase.addApplicationFont(str(symbols_font))
        families = QFontDatabase.applicationFontFamilies(font_id) if font_id >= 0 else []
        if "Material Symbols Rounded" not in families:
            print(
                "[DevCenterX Files] No se pudo registrar Material Symbols Rounded: "
                + (", ".join(families) if families else "fuente no disponible"),
                file=sys.stderr,
            )
        else:
            print("[DevCenterX Files] Material Symbols Rounded cargada.", file=sys.stderr)
    app.setApplicationName("DevCenterX Files")
    app.setApplicationVersion(__version__)

    def _log_uncaught(exc_type, exc, tb):
        # Un fallo inesperado queda registrado para poder diagnosticarlo,
        # en vez de perderse en una terminal que nadie está mirando.
        try:
            import traceback
            STATE.mkdir(parents=True, exist_ok=True)
            try: os.chmod(STATE, 0o700)
            except OSError: pass
            log_path = STATE / "errores.log"
            try:
                if log_path.is_file() and not log_path.is_symlink() and log_path.stat().st_size > 1024 * 1024:
                    os.replace(log_path, STATE / "errores.log.1")
            except OSError:
                pass
            fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as stream:
                stream.write(time.strftime("[%Y-%m-%d %H:%M:%S] "))
                traceback.print_exception(exc_type, exc, tb, file=stream)
        except OSError:
            pass
        sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = _log_uncaught
    app.setDesktopFileName("devcenterx-files")
    # Qt no siempre descubre los temas del usuario cuando se ejecuta desde Hyprland.
    # Declaramos las rutas explícitamente para que Papirus y los iconos de fallback carguen.
    QIcon.setThemeSearchPaths([
        str(HOME / ".local" / "share" / "icons"),
        "/usr/local/share/icons",
        "/usr/share/icons",
    ])
    QIcon.setThemeName("Papirus-Dark")
    # Si Papirus no está instalado, utiliza el tema visual activo del escritorio como fallback.
    if not any((Path(p) / "Papirus-Dark" / "index.theme").is_file() for p in QIcon.themeSearchPaths()):
        try:
            active_theme = subprocess.run(["gsettings", "get", "org.gnome.desktop.interface", "icon-theme"],
                                          capture_output=True, text=True, timeout=2).stdout.strip().strip("'")
            if active_theme and any((Path(p) / active_theme / "index.theme").is_file() for p in QIcon.themeSearchPaths()):
                QIcon.setFallbackThemeName(active_theme)
        except (OSError, subprocess.SubprocessError):
            pass
    app.setWindowIcon(QIcon(str(HERE / "assets" / "devcenterx-files.svg")))
    if not QIcon.themeName() or QIcon.themeName() == "hicolor":
        QIcon.setThemeName("Papirus-Dark")
    fm = Files()
    engine = QQmlApplicationEngine()
    engine.addImageProvider("icon", IconProvider())
    engine.addImageProvider("thumb", ThumbProvider())
    # carpetas (o file://… como las pasan otras apps); si es un archivo, se abre su carpeta
    start = []
    for a in sys.argv[1:]:
        if a.startswith("-"):
            continue
        if a.startswith(("devcenterx:", "quantum:")):  # rutas especiales de DevCenterX Files
            if a.startswith("quantum:"):
                a = "devcenterx:" + a[len("quantum:"):]
            start.append(a)
            continue
        if a.startswith("file://"):
            a = urllib.parse.unquote(urllib.parse.urlparse(a).path)
        a = os.path.abspath(os.path.expanduser(a))
        if os.path.isfile(a):
            a = os.path.dirname(a)
        if os.path.isdir(a):
            start.append(a)
    ctx = engine.rootContext()
    ctx.setContextProperty("fm", fm)
    ctx.setContextProperty("startPaths", start)
    ctx.setContextProperty("shotPath", os.environ.get("DEVCENTERX_FILES_SCREENSHOT", ""))
    ctx.setContextProperty("demoAction", os.environ.get("DEVCENTERX_FILES_DEMO", ""))
    engine.load(QUrl.fromLocalFile(str(HERE / "qml" / "Main.qml")))
    if not engine.rootObjects():
        sys.exit(1)
    sys.exit(app.exec())
