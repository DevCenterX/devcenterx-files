#!/usr/bin/env python3
"""Genera un reporte diario de mantenimiento de DevCenterX Files.

Reporte transparente y automático: resume el estado real del repositorio
(estructura, pruebas, documentación y pendientes marcados en el código).
Conserva solo los últimos 30 reportes diarios.
"""
from __future__ import annotations

import datetime as dt
import os
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPORT_DIR = ROOT / "docs" / "mantenimiento"
SKIP_DIRS = {".git", "__pycache__", ".venv", "node_modules"}
TEXT_EXTS = {".py", ".qml", ".md", ".sh", ".yml", ".yaml", ".toml", ".json", ".txt", ".svg"}
FOCUS = [
    ("Estructura", "Revisar que la estructura del proyecto siga clara y sin archivos huérfanos."),
    ("Pruebas", "Revisar cobertura de pruebas de regresión y añadir casos donde falten."),
    ("Documentación", "Revisar que README y guías reflejen el estado actual del programa."),
    ("Rendimiento", "Vigilar archivos grandes y rutas calientes que puedan trabar la ventana."),
    ("Pendientes", "Revisar TODO/FIXME marcados en el código y priorizar los importantes."),
    ("Seguridad", "Revisar que no haya secretos ni datos personales en el repositorio."),
    ("Interfaz", "Revisar consistencia visual QML: espaciados, textos cortos e iconos."),
]


def iter_files() -> list[Path]:
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            files.append(Path(dirpath) / name)
    return sorted(files)


def main() -> None:
    today = dt.datetime.now(dt.timezone.utc).date()
    files = iter_files()
    by_ext = Counter((f.suffix.lower() or "(sin extensión)") for f in files)
    total_bytes = sum(f.stat().st_size for f in files if f.exists())
    largest = sorted(files, key=lambda f: f.stat().st_size if f.exists() else 0, reverse=True)[:5]
    tests = [f for f in files if "tests" in f.parts and f.suffix == ".py"]
    docs = [f for f in files if f.suffix == ".md"]
    todo_hits: list[str] = []
    for f in files:
        if REPORT_DIR in f.parents or f == Path(__file__).resolve():
            continue
        if f.suffix.lower() in TEXT_EXTS and f.stat().st_size < 1_000_000:
            try:
                for i, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                    if "TODO" in line or "FIXME" in line:
                        todo_hits.append(f"- `{f.relative_to(ROOT)}:{i}`")
            except OSError:
                continue
    focus_name, focus_text = FOCUS[today.timetuple().tm_yday % len(FOCUS)]
    ext_lines = "\n".join(f"- `{ext}`: {count}" for ext, count in by_ext.most_common(10))
    large_lines = "\n".join(
        f"- `{f.relative_to(ROOT)}` — {f.stat().st_size / 1024:.1f} KiB" for f in largest
    )
    todo_lines = "\n".join(todo_hits[:20]) if todo_hits else "- Sin TODO/FIXME marcados en el código."
    report = f"""# Mantenimiento diario — {today.isoformat()}

Reporte automático de mantenimiento de DevCenterX Files, generado por
GitHub Actions. Resume el estado real del repositorio ese día.

## Enfoque del día: {focus_name}

{focus_text}

## Estado del repositorio

- Archivos totales: {len(files)}
- Tamaño total: {total_bytes / 1024 / 1024:.2f} MiB
- Archivos de pruebas: {len(tests)}
- Documentos Markdown: {len(docs)}
- Pendientes marcados (TODO/FIXME): {len(todo_hits)}

## Archivos por extensión

{ext_lines}

## Archivos más grandes

{large_lines}

## Pendientes marcados

{todo_lines}
"""
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    out = REPORT_DIR / f"{today.isoformat()}.md"
    out.write_text(report, encoding="utf-8")
    # Conservar solo los últimos 30 reportes diarios.
    reports = sorted(REPORT_DIR.glob("*.md"))
    for old in reports[:-30]:
        old.unlink()
    print(f"Reporte generado: {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
