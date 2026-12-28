# SDD ledger — plan: docs/superpowers/plans/2026-12-20-archivos-cortar-renombrar.md

Ruling: The project path is not inside a Git repository, so no isolated branch/worktree can be created — use exact timestamped backups before production edits and keep changes limited to the planned files — cost if wrong: recovery relies on backups rather than VCS history.
Pre-flight: Task 1 tests exercise Files clipboard signals, asynchronous jobs, and directory refresh consumed by Tasks 2–3; implementation will preserve installed/source API compatibility.


Task 1: complete — RED observed for the missing cutPaths state and missing rename refresh; the six regression tests now pass against source and installed packages (6/6 each).
Task 2: complete — both app.py variants expose cutPaths from local file URLs marked with the GNOME cut MIME, reset cut state when the clipboard changes, and schedule parent dirChanged after successful normal or privileged rename. Source rename also rejects dangling-symlink destinations using lexists.
Task 3: complete — both Browser.qml variants bind grid and list cut state to fm.cutPaths, fade cut elements, and show a content_cut marker; source and installed QML are byte-identical.
Task 4: complete — exact backups exist for source and installed app.py/Browser.qml; full unittest runs passed 6/6 on both; compileall passed; offscreen source and installed launches remained alive until the timeout and logged no QML load/binding errors.
Final review: self-review (no subagent tool). No Critical or Important findings remain.
Final: minor (deferred): both offscreen launches emitted two qt.svg warnings, "link #a is undefined"; no QML load or cutPaths binding error was detected, and the SVG warning was not investigated as it is outside this fix.
Ruling: Main.qml was left unchanged — its existing onDirChanged handler already reloads the active folder after the deferred dirChanged signal, and finishRename clears renaming/preserves pendingSelect before that queued signal runs — cost if wrong: the view might not refresh on a configuration where the existing handler differs.
