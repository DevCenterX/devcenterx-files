"""Auxiliar de archivos protegidos para Archivos DevCenterX.

Se ejecuta bajo pkexec y recibe únicamente operaciones estructuradas por stdin.
No ejecuta comandos de shell ni guarda credenciales.
"""
import errno
import ctypes
import json
import re
import os
import pwd
import shutil
import subprocess
import stat
import sys
import uuid
from pathlib import Path


def _rename_no_replace(source, destination):
    """Renombra de forma atómica y falla si el destino ya existe."""
    source = os.fspath(source)
    destination = os.fspath(destination)
    if os.path.abspath(source) == os.path.abspath(destination):
        return
    libc = ctypes.CDLL(None, use_errno=True)
    renameat2 = getattr(libc, "renameat2", None)
    if renameat2 is None:
        raise OSError(errno.ENOSYS, "El sistema no ofrece renombrado atómico sin reemplazo", destination)
    renameat2.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    renameat2.restype = ctypes.c_int
    ctypes.set_errno(0)
    result = renameat2(-100, os.fsencode(source), -100, os.fsencode(destination), 1)
    if result != 0:
        code = ctypes.get_errno() or errno.EIO
        error_type = FileExistsError if code == errno.EEXIST else (FileNotFoundError if code == errno.ENOENT else OSError)
        raise error_type(code, os.strerror(code), destination)


def _path(value):
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("Ruta no válida")
    return os.path.abspath(os.path.expanduser(value))


_PROTECTED_EXACT = {
    "/", "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/lib32", "/lib64",
    "/opt", "/proc", "/root", "/run", "/sbin", "/srv", "/sys", "/usr", "/var",
    "/media", "/mnt", "/run/media", "/run/user",
}

def _is_protected(path):
    candidate = os.path.normpath(os.path.abspath(str(path or "")))
    if candidate in _PROTECTED_EXACT or os.path.dirname(candidate) == "/home":
        return True
    try:
        uid, _gid, home = _user()
        if candidate == str(home):
            return True
    except Exception:
        pass
    try:
        return os.path.ismount(candidate)
    except OSError:
        return False

def _free_name(folder, name):
    name = str(name or "").strip()
    if not name or name in (".", "..") or "/" in name or "\x00" in name or len(os.fsencode(name)) > 255:
        raise ValueError("Nombre no válido")
    stem, suffix = os.path.splitext(name)
    candidate = os.path.join(folder, name)
    number = 2
    while os.path.lexists(candidate):
        candidate = os.path.join(folder, f"{stem} ({number}){suffix}")
        number += 1
    return candidate


def _remove(path):
    if os.path.islink(path) or not os.path.isdir(path):
        os.unlink(path)
    else:
        shutil.rmtree(path)


def _copy_file_exclusive(source, target):
    """Copia un archivo creando el destino con O_EXCL para impedir sobrescrituras."""
    source_fd = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        if not stat.S_ISREG(os.fstat(source_fd).st_mode):
            raise ValueError("Solo se pueden copiar archivos normales")
    except BaseException:
        os.close(source_fd)
        raise
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    try:
        with os.fdopen(fd, "wb") as output:
            with os.fdopen(source_fd, "rb") as original:
                shutil.copyfileobj(original, output, 1024 * 1024)
        shutil.copystat(source, target, follow_symlinks=False)
    except BaseException:
        try:
            os.unlink(target)
        except OSError:
            pass
        raise
    return target


def _copy_node(source, target):
    if os.path.islink(source):
        os.symlink(os.readlink(source), target)
    elif os.path.isdir(source):
        shutil.copytree(source, target, symlinks=True, copy_function=_copy_file_exclusive)
    else:
        _copy_file_exclusive(source, target)


def _chown_tree(path, uid, gid):
    try:
        os.chown(path, uid, gid, follow_symlinks=False)
    except (OSError, NotImplementedError):
        pass
    if os.path.isdir(path) and not os.path.islink(path):
        try:
            with os.scandir(path) as entries:
                for entry in entries:
                    _chown_tree(entry.path, uid, gid)
        except OSError:
            pass


def _user():
    uid = int(os.environ.get("PKEXEC_UID", "-1"))
    if uid < 0:
        raise PermissionError("No se pudo identificar la sesión que autorizó el acceso")
    account = pwd.getpwuid(uid)
    return uid, account.pw_gid, Path(account.pw_dir)


def _list(path):
    if not os.path.isdir(path):
        raise NotADirectoryError(path)
    result = []
    with os.scandir(path) as entries:
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=True)
            except OSError:
                info = entry.stat(follow_symlinks=False)
            result.append({
                "name": entry.name,
                "path": entry.path,
                "mode": int(info.st_mode),
                "size": int(info.st_size),
                "mtime": float(info.st_mtime),
            })
    return result


def _open_copy(path):
    uid, gid, home = _user()
    if not os.path.isfile(path):
        raise ValueError("Solo se pueden abrir como copia archivos normales")
    base = home / ".cache" / "devcenterx-files" / "privileged-open"
    for part in (home / ".cache", home / ".cache" / "devcenterx-files", base):
        if part.is_symlink():
            raise PermissionError("La carpeta temporal no es segura")
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    if base.is_symlink() or base.lstat().st_uid != uid:
        raise PermissionError("La carpeta temporal no es segura")
    if os.path.commonpath((str(home.resolve()), str(base.resolve()))) != str(home.resolve()):
        raise PermissionError("La carpeta temporal no es segura")
    os.chown(base, uid, gid)
    os.chmod(base, 0o700)
    suffix = Path(path).suffix[:24]
    if not re.fullmatch(r"(?:\.[A-Za-z0-9]{1,24})?", suffix):
        suffix = ""
    target = base / (uuid.uuid4().hex + suffix)
    _copy_file_exclusive(path, str(target))
    os.chown(target, uid, gid)
    os.chmod(target, 0o600)
    return str(target)


def _cleanup_open_copy(value):
    """Elimina solo una copia temporal creada por open_copy y propiedad del usuario."""
    uid, _gid, home = _user()
    candidate = Path(_path(value))
    base = home / ".cache" / "devcenterx-files" / "privileged-open"
    if candidate.parent != base or not re.fullmatch(r"[0-9a-f]{32}(?:\.[^\x00/\\]{1,24})?", candidate.name):
        raise PermissionError("La ruta no pertenece al área de copias temporales protegidas")
    try:
        base_info = base.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(base_info.st_mode) or base_info.st_uid != uid or (stat.S_IMODE(base_info.st_mode) & 0o077):
        raise PermissionError("El directorio de copias temporales no es seguro")
    try:
        home_real = str(home.resolve())
        base_real = str(base.resolve())
        if os.path.commonpath((home_real, base_real)) != home_real:
            raise PermissionError("La carpeta temporal queda fuera del directorio personal")
        info = candidate.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_uid != uid:
        raise PermissionError("El archivo temporal no es un archivo normal del usuario")
    candidate.unlink()
    return True


def _transfer(sources, destination, move):
    uid, gid, home = _user()
    destination = _path(destination)
    if not os.path.isdir(destination):
        raise NotADirectoryError(destination)
    completed = []
    for value in sources:
        source = _path(value)
        if not os.path.lexists(source):
            raise FileNotFoundError(source)
        if move and _is_protected(source):
            raise PermissionError("Ese elemento está protegido y no se puede mover")
        source_real = os.path.realpath(source)
        dest_real = os.path.realpath(destination)
        try:
            common = os.path.commonpath((source_real, dest_real))
        except ValueError:
            common = ""
        if common == source_real or source_real == dest_real:
            raise ValueError("La operación crearía un ciclo")
        target = _free_name(destination, os.path.basename(source.rstrip(os.sep)) or "Elemento")
        if move:
            try:
                _rename_no_replace(source, target)
            except OSError as exc:
                if exc.errno != errno.EXDEV:
                    raise
                _copy_node(source, target)
                _remove(source)
        else:
            _copy_node(source, target)
        try:
            dest_real = os.path.realpath(destination)
            home_real = str(home.resolve())
            if os.path.commonpath((home_real, dest_real)) == home_real:
                _chown_tree(target, uid, gid)
        except (ValueError, OSError):
            pass
        completed.append(target)
    return completed


def _validated_deb(value, expected_package="", expected_version="", expected_architecture=""):
    path = os.path.realpath(_path(value))
    if not path.lower().endswith(".deb") or not os.path.isfile(path):
        raise ValueError("El archivo .deb ya no existe o no es un archivo regular")
    package = subprocess.run(["/usr/bin/dpkg-deb", "--field", path, "Package"],
                             capture_output=True, text=True, timeout=30)
    version = subprocess.run(["/usr/bin/dpkg-deb", "--field", path, "Version"],
                             capture_output=True, text=True, timeout=30)
    architecture = subprocess.run(["/usr/bin/dpkg-deb", "--field", path, "Architecture"],
                                  capture_output=True, text=True, timeout=30)
    if any(x.returncode != 0 for x in (package, version, architecture)):
        raise ValueError("El archivo no es un paquete Debian válido")
    actual = (package.stdout.strip(), version.stdout.strip(), architecture.stdout.strip())
    expected = (str(expected_package), str(expected_version), str(expected_architecture))
    if any(expected) and actual != expected:
        raise ValueError("El paquete cambió desde que se mostró la revisión. Vuelve a abrirlo para revisar sus datos.")
    native = subprocess.run(["/usr/bin/dpkg", "--print-architecture"],
                            capture_output=True, text=True, timeout=10).stdout.strip()
    foreign = subprocess.run(["/usr/bin/dpkg", "--print-foreign-architectures"],
                             capture_output=True, text=True, timeout=10).stdout.splitlines()
    if actual[2] not in ("all", native, *[x.strip() for x in foreign if x.strip()]):
        raise ValueError(f"Arquitectura incompatible: el sistema usa {native} y el paquete es {actual[2]}.")
    installed = subprocess.run(
        ["/usr/bin/dpkg-query", "-W", "-f=${db:Status-Abbrev}\\t${Version}", actual[0]],
        capture_output=True, text=True, timeout=12,
    )
    values = installed.stdout.strip().split("\t", 1)
    if len(values) == 2 and values[0].startswith("ii"):
        older = subprocess.run(["/usr/bin/dpkg", "--compare-versions", actual[1], "lt", values[1]],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
        if older.returncode == 0:
            raise ValueError("Se bloqueó la degradación: el archivo contiene una versión anterior a la instalada.")
    return path, actual


def _install_deb(request):
    path, actual = _validated_deb(
        request.get("path"), request.get("package", ""),
        request.get("version", ""), request.get("architecture", ""),
    )
    env = os.environ.copy()
    env["LC_ALL"] = "C"
    env["DEBIAN_FRONTEND"] = "noninteractive"
    env["APT_LISTCHANGES_FRONTEND"] = "none"
    command = [
        "/usr/bin/apt-get", "-y", "--no-remove",
        "-o", "Dpkg::Options::=--force-confold",
        "install", path,
    ]
    process = subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, encoding="utf-8",
        errors="replace", bufsize=1, env=env,
    )
    output_lines = []
    for line in process.stdout:
        line = line.rstrip("\r\n")
        if line:
            output_lines.append(line)
            if len(output_lines) > 1200:
                output_lines = output_lines[-1200:]
            print(json.dumps({"event": "progress", "text": line[:4000]}, ensure_ascii=False), flush=True)
    exit_code = process.wait()
    return {
        "ok": True,
        "exit_code": int(exit_code),
        "package": actual[0],
        "version": actual[1],
        "output": "\n".join(output_lines)[-160000:],
    }


def handle(request):
    operation = request.get("op")
    if operation == "ping":
        return {"ok": True, "uid": os.geteuid()}
    if operation == "shutdown":
        return {"ok": True, "shutdown": True}
    if operation == "deb_install":
        return _install_deb(request)
    if operation == "list":
        path = _path(request.get("path"))
        return {"ok": True, "entries": _list(path)}
    if operation == "stat":
        path = _path(request.get("path"))
        info = os.stat(path)
        return {
            "ok": True,
            "is_dir": stat.S_ISDIR(info.st_mode),
            "is_file": stat.S_ISREG(info.st_mode),
            "mode": int(info.st_mode),
            "size": int(info.st_size),
            "mtime": float(info.st_mtime),
        }
    if operation == "is_dir":
        path = _path(request.get("path"))
        return {"ok": True, "is_dir": stat.S_ISDIR(os.stat(path).st_mode)}
    if operation == "open_copy":
        return {"ok": True, "path": _open_copy(_path(request.get("path")))}
    if operation == "cleanup_open_copy":
        return {"ok": True, "removed": _cleanup_open_copy(request.get("path", ""))}
    if operation == "rename":
        source = _path(request.get("path"))
        if _is_protected(source):
            raise PermissionError("Ese elemento está protegido y no se puede renombrar")
        name = str(request.get("name", "")).strip()
        if not name or name in (".", "..") or "/" in name or "\x00" in name or len(os.fsencode(name)) > 255:
            raise ValueError("Ese nombre no sirve")
        target = os.path.join(os.path.dirname(source), name)
        if os.path.abspath(target) == os.path.abspath(source):
            return {"ok": True, "path": target}
        if os.path.lexists(target):
            raise FileExistsError(target)
        _rename_no_replace(source, target)
        return {"ok": True, "path": target}
    if operation in ("mkdir", "touch"):
        folder = _path(request.get("folder"))
        target = _free_name(folder, request.get("name", ""))
        if operation == "mkdir":
            os.mkdir(target, 0o755)
        else:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            os.close(fd)
        return {"ok": True, "path": target}
    if operation == "delete":
        path = _path(request.get("path"))
        if _is_protected(path):
            raise PermissionError("Ese elemento está protegido y no se puede eliminar")
        _remove(path)
        return {"ok": True}
    if operation == "transfer":
        sources = request.get("sources")
        if not isinstance(sources, list) or not sources:
            raise ValueError("No hay elementos para transferir")
        paths = _transfer(sources, request.get("destination"), bool(request.get("move")))
        return {"ok": True, "paths": paths}
    raise ValueError("Operación no permitida")


def main():
    for line in sys.stdin:
        try:
            request = json.loads(line)
            if not isinstance(request, dict):
                raise ValueError("Solicitud no válida")
            result = handle(request)
            print(json.dumps(result, ensure_ascii=False), flush=True)
            if result.get("shutdown"):
                break
        except Exception as exc:
            print(json.dumps({
                "ok": False,
                "error": getattr(exc, "strerror", None) or str(exc) or type(exc).__name__,
                "type": type(exc).__name__,
            }, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
