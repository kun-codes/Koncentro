import os
import signal
import subprocess
from os.path import realpath
from pathlib import Path
from typing import Callable, Optional

import psutil
from loguru import logger
from PySide6.QtGui import QIcon
from xdg import xdg_data_dirs, xdg_data_home

from app_blocker.appBlockerBackend import AppBlockerBackend, AppKind, InstalledApp
from app_blocker.backends.appRummage import AppRummage
from app_blocker.utils.containsCustomProtocol import contains_custom_protocol
from constants import FLATPAK_APP_ID
from utils.checkFlatpakSandbox import is_flatpak_sandbox


class LinuxAppBlockerBackend(AppBlockerBackend):
    FLATPAK_PREFIX = "flatpak:"
    SNAP_PREFIX = "snap:"

    def __init__(self) -> None:
        self._app_rummage = AppRummage()

    def setup_icon_theme(self) -> None:
        search_paths = list(
            dict.fromkeys(
                [
                    *QIcon.themeSearchPaths(),
                    "/usr/share/icons",
                    str(xdg_data_home() / "icons"),
                    *[str(base / "icons") for base in xdg_data_dirs()],
                    str(xdg_data_home() / "flatpak" / "exports" / "share" / "icons"),
                    "/var/lib/flatpak/exports/share/icons",
                ]
            )
        )
        QIcon.setThemeSearchPaths(search_paths)
        QIcon.setFallbackThemeName("hicolor")

    def _enumeration_sources(self) -> list[Callable[[], list[InstalledApp]]]:
        # the desktop file index is built once here and shared read-only by the native and flatpak
        # sources; one listing per applications dir beats per-id exists() probing
        desktop_files = self._desktop_files_by_id()
        native_names = {
            desktop_id: name
            for desktop_id, name in self._app_rummage.installed().items()
            if not self._is_custom_protocol_desktop_file(desktop_files.get(f"{desktop_id}.desktop"))
        }
        # the appimage Exec paths are parsed once. The natives source skips these ids and the
        # appimage source lists them
        appimage_execs = self._appimage_execs_by_id(native_names, desktop_files)
        return [
            lambda: self._installed_natives(native_names, desktop_files, appimage_execs),
            lambda: self._installed_appimages(native_names, desktop_files, appimage_execs),
            lambda: self._installed_flatpaks(desktop_files),
            self._installed_snaps,
        ]

    def _is_custom_protocol_desktop_file(self, desktop_file: Optional[Path]) -> bool:
        if desktop_file is None:
            return False

        in_main_section = True
        try:
            with open(desktop_file, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    stripped = line.strip()
                    if stripped.startswith("["):
                        in_main_section = stripped == "[Desktop Entry]"
                        continue
                    if not in_main_section or "=" not in stripped:
                        continue
                    key, value = stripped.split("=", 1)
                    if key.strip() == "Exec" and contains_custom_protocol(value):
                        return True
        except OSError:
            return False
        return False

    def find_blocked_pids(self, targets: set[str]) -> list[tuple[str, int]]:
        if is_flatpak_sandbox():
            response = self._app_rummage.request(
                {
                    "request": "blocked-pids",
                    "targets": sorted(targets),
                    "own_app_id": FLATPAK_APP_ID,
                }
            )
            if response.get("response") != "blocked-pids":
                return []
            return [(target, pid) for target, pid in response.get("hits", [])]

        native_ids, paths, flatpak_ids, snap_names, appimage_paths, exe_paths = self._group_targets(targets)

        hits: list[tuple[str, int]] = []
        if native_ids:
            hits += [(app_id, pid) for app_id, pids in self._app_rummage.running(native_ids).items() for pid in pids]
        if paths:
            hits += self._running_by_path(paths)
        if appimage_paths:
            hits += self._running_appimages(appimage_paths)
        if exe_paths:
            hits += self._running_wine(exe_paths)
        if flatpak_ids:
            for app_id, pids in self._running_flatpaks().items():
                if app_id in flatpak_ids:
                    hits += [(f"{self.FLATPAK_PREFIX}{app_id}", pid) for pid in pids]
        if snap_names:
            for snap_name, pids in self._running_snaps().items():
                if snap_name in snap_names:
                    hits += [(f"{self.SNAP_PREFIX}{snap_name}", pid) for pid in pids]
        # a browsed path target can name the interpreter koncentro itself runs on, so never signal our own pid
        return [(target, pid) for target, pid in hits if pid != os.getpid()]

    def terminate_pid(self, pid: int) -> None:
        if is_flatpak_sandbox():
            response = self._app_rummage.request({"request": "terminate", "pid": pid})
            if response.get("error") == "no_permission":
                logger.warning(f"app blocking: no permission to signal pid {pid}")
            return

        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except PermissionError:
            logger.warning(f"app blocking: no permission to signal pid {pid}")

    def _group_targets(self, targets: set[str]) -> tuple[set[str], set[str], set[str], set[str], set[str], set[str]]:
        native_ids: set[str] = set()
        paths: set[str] = set()
        flatpak_ids: set[str] = set()
        snap_names: set[str] = set()
        appimage_paths: set[str] = set()
        exe_paths: set[str] = set()

        for target in targets:
            if target.startswith(self.FLATPAK_PREFIX):
                app_id = target[len(self.FLATPAK_PREFIX) :]
                if app_id:
                    flatpak_ids.add(app_id)
            elif target.startswith(self.SNAP_PREFIX):
                snap_name = target[len(self.SNAP_PREFIX) :]
                if snap_name:
                    snap_names.add(snap_name)
            elif os.path.isabs(target) and self._is_appimage_path(target, realpath(target)):
                # the only process whose exe equals an appimage path is its FUSE daemon so appimage targets are matched
                # through their runtime's APPIMAGE environment
                appimage_paths.add(target)
            elif os.path.isabs(target) and self._is_exe_path(target, realpath(target)):
                # the .exe is not the process executable under wine so exe targets are matched by their wine prefix
                # and the exe path in the process command line
                exe_paths.add(target)
            elif os.path.isabs(target):
                paths.add(target)
            else:
                native_ids.add(target)

        return native_ids, paths, flatpak_ids, snap_names, appimage_paths, exe_paths

    def _running_by_path(self, paths: set[str]) -> list[tuple[str, int]]:
        # /pro/<pid>/exe reports the path after resolving all the symlinks but our blocklist may have the path with
        # an unresolved symlink so we need to match processes with paths with symlinks resolved and not resolved
        exe_to_target: dict[str, str] = {}
        for path in paths:
            exe_to_target[path] = path
            exe_to_target.setdefault(realpath(path), path)

        hits: list[tuple[str, int]] = []
        for proc in psutil.process_iter(["pid", "exe"]):
            exe = proc.info["exe"]
            if exe is None:
                continue
            # an upgraded package unlinks the old binary by the process still runs the old version which report their
            # /proc/<pid>/exe with a " (deleted)" suffix which needs to be removed. Without stripping it, path matching
            # would be wrong
            if exe.endswith(" (deleted)"):
                exe = exe[: -len(" (deleted)")]
            if exe in exe_to_target:
                hits.append((exe_to_target[exe], proc.info["pid"]))
        return hits

    def _running_appimages(self, targets: set[str]) -> list[tuple[str, int]]:
        # the appimage runtime exports APPIMAGE=<file path> in every payload process but not in the
        # FUSE daemon it forks earlier, so env matching finds the app and never the daemon
        target_by_resolved_path = {realpath(target): target for target in targets}
        matched: dict[int, tuple[str, int]] = {}  # pid -> (target, ppid)
        for proc in psutil.process_iter(["pid", "ppid", "environ"]):
            target = target_by_resolved_path.get((proc.info["environ"] or {}).get("APPIMAGE", ""))
            if target is not None:
                matched[proc.info["pid"]] = (target, proc.info["ppid"])
        # only the root processes are signaled and helpers that survive their root are picked
        # up on the next cycle
        return [(target, pid) for pid, (target, ppid) in matched.items() if ppid not in matched]

    def _is_appimage_path(self, path: str, resolved_path: str = "") -> bool:
        return path.casefold().endswith(".appimage") or resolved_path.casefold().endswith(".appimage")

    def _running_wine(self, targets: set[str]) -> list[tuple[str, int]]:
        # we identify using the WINEPREFIX and cmdline[0] because the .exe is not the process executable
        # and run under the shared wine preloader
        target_by_resolved_path = {realpath(target).casefold(): target for target in targets}
        hits: list[tuple[str, int]] = []
        for proc in psutil.process_iter(["pid", "cmdline", "environ"]):
            prefix = (proc.info["environ"] or {}).get("WINEPREFIX")
            cmd = proc.info["cmdline"] or []
            if not prefix or not cmd:
                continue
            unix_path = self._windows_to_unix(prefix, cmd[0])
            if unix_path is None:
                continue
            target = target_by_resolved_path.get(realpath(unix_path).casefold())
            if target is not None:
                hits.append((target, proc.info["pid"]))
        return hits

    def _windows_to_unix(self, prefix: str, windows_path: str) -> Optional[str]:
        # a windows drive letter maps through the prefix's own dosdevices symlinks (c: -> ../drive_c)
        if len(windows_path) < 4 or windows_path[1] != ":" or windows_path[2] not in "\\/":
            return None
        drive = os.path.join(prefix, "dosdevices", windows_path[:2].lower())
        rest = windows_path[3:].replace("\\", "/")
        return os.path.join(realpath(drive), rest)

    def _is_exe_path(self, path: str, resolved_path: str = "") -> bool:
        return path.casefold().endswith(".exe") or resolved_path.casefold().endswith(".exe")

    def _flatpak_command(self, *args: str) -> list[str]:
        if is_flatpak_sandbox():
            return ["flatpak-spawn", "--host", "flatpak", *args]
        return ["flatpak", *args]

    def _running_flatpaks(self) -> dict[str, list[int]]:
        try:
            out = subprocess.run(
                self._flatpak_command("ps", "--columns=application,pid"),
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return {}

        running: dict[str, list[int]] = {}
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[-1].isdigit():
                running.setdefault(parts[0], []).append(int(parts[-1]))
        if not running:
            return {}

        # `flatpak ps`'s PID column can report pids that don't exist in the host pid namespace, so the real pids are
        # resolved from /proc/<pid>/root/.flatpak-info that is the same file flatpak tracks instances with
        # https://github.com/flatpak/flatpak/blob/73519c296405/common/flatpak-instance.c#L1202
        host_pids = self._host_pids_by_flatpak_app(set(running))
        return {app_id: host_pids.get(app_id) or reported for app_id, reported in running.items()}

    def _host_pids_by_flatpak_app(self, app_ids: set[str]) -> dict[str, list[int]]:
        found: dict[str, list[int]] = {}
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            try:
                with open(f"/proc/{entry}/root/.flatpak-info", encoding="utf-8", errors="replace") as fh:
                    info = fh.read(4096)
            except OSError:
                continue  # not a flatpak process or it belongs to another user
            app_id = self._app_id_from_flatpak_info(info)
            if app_id not in app_ids:
                continue
            # skip the sandbox supervisors: signaling bwrap tears the sandbox down uncleanly because sandboxed
            # children carry a parent-death signal; flatpak kill also targets the app pid, never bwrap
            # https://github.com/flatpak/flatpak/blob/73519c296405/app/flatpak-builtins-kill.c#L74-L77
            if self._process_comm(int(entry)) == "bwrap":
                continue
            found.setdefault(app_id, []).append(int(entry))
        return found

    def _app_id_from_flatpak_info(self, content: str) -> Optional[str]:
        in_application_section = False
        for line in content.splitlines():
            line = line.strip()
            if line.startswith("["):
                in_application_section = line == "[Application]"
                continue
            if in_application_section and line.startswith("name="):
                return line[len("name=") :]
        return None

    def _process_comm(self, pid: int) -> str:
        try:
            with open(f"/proc/{pid}/comm", encoding="utf-8", errors="replace") as fh:
                return fh.read().strip()
        except OSError:
            return ""

    def _running_snaps(self) -> dict[str, list[int]]:
        apps: dict[str, list[int]] = {}
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            try:
                exe = os.readlink(f"/proc/{entry}/exe")
            except OSError:
                continue
            if not exe.startswith("/snap/"):
                continue
            snap_name = exe[len("/snap/") :].split("/", 1)[0]
            if snap_name in ("bin", "snapd"):
                continue
            apps.setdefault(snap_name, []).append(int(entry))
        return apps

    def _installed_natives(
        self, native_names: dict[str, str], desktop_files: dict[str, Path], appimage_execs: dict[str, str]
    ) -> list[InstalledApp]:
        return [
            InstalledApp(
                app_id=desktop_id,
                app_name=name,
                target=desktop_id,
                kind=AppKind.LINUX_NATIVE,
                app_icon_name=self._icon_value_from_map(desktop_files, desktop_id),
            )
            for desktop_id, name in native_names.items()
            if desktop_id not in appimage_execs
        ]

    def _installed_appimages(
        self, native_names: dict[str, str], desktop_files: dict[str, Path], appimage_execs: dict[str, str]
    ) -> list[InstalledApp]:
        return [
            InstalledApp(
                app_id=desktop_id,
                app_name=native_names[desktop_id],
                target=appimage_execs[desktop_id],
                kind=AppKind.LINUX_APPIMAGE,
                app_icon_name=self._icon_value_from_map(desktop_files, desktop_id),
            )
            for desktop_id in appimage_execs
        ]

    def _appimage_execs_by_id(self, native_names: dict[str, str], desktop_files: dict[str, Path]) -> dict[str, str]:
        execs: dict[str, str] = {}
        for desktop_id in native_names:
            desktop_file = desktop_files.get(f"{desktop_id}.desktop")
            if desktop_file is None:
                continue
            exec_value = self._exec_value_from_desktop_file(desktop_file)
            if exec_value is None:
                continue
            resolved = realpath(str(Path(exec_value).expanduser()))
            if self._is_appimage_path(exec_value, resolved):
                execs[desktop_id] = resolved
        return execs

    def _exec_value_from_desktop_file(self, desktop_file: Path) -> Optional[str]:
        # Exec is the executable followed by arguments and field codes (%u %f ...)
        try:
            with open(desktop_file, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if line.startswith("[") or "=" not in line:
                        continue
                    key, val = line.split("=", 1)
                    if key.strip() != "Exec":
                        continue

                    if val.startswith('"'):  # the executable itself may be a quoted path
                        end = val.find('"', 1)
                        if end > 0:
                            return val[1:end]
                    tokens = val.split()
                    return tokens[0] if tokens else None
        except OSError:
            return None
        return None

    def _installed_flatpaks(self, desktop_files: dict[str, Path]) -> list[InstalledApp]:
        try:
            out = subprocess.run(
                self._flatpak_command("list", "--app", "--columns=application,name"),
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return []

        apps: list[InstalledApp] = []
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) < 2:
                parts = line.split(None, 1)
            if len(parts) < 2 or "." not in parts[0]:
                continue  # header row or malformed line
            app_id = parts[0].strip()
            apps.append(
                InstalledApp(
                    app_id=app_id,
                    app_name=parts[1].strip(),
                    target=f"{self.FLATPAK_PREFIX}{app_id}",
                    kind=AppKind.LINUX_FLATPAK,
                    app_icon_name=self._icon_value_from_map(desktop_files, app_id),
                )
            )
        return apps

    def _installed_snaps(self) -> list[InstalledApp]:
        command = ["snap", "list"]
        if is_flatpak_sandbox():
            command = ["flatpak-spawn", "--host", *command]
        try:
            out = subprocess.run(
                command,
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return []

        apps: list[InstalledApp] = []
        for line in out.splitlines()[1:]:  # skip the header row
            parts = line.split()
            if not parts:
                continue
            snap_name = parts[0]
            apps.append(
                InstalledApp(
                    app_id=snap_name,
                    app_name=snap_name,
                    target=f"{self.SNAP_PREFIX}{snap_name}",
                    kind=AppKind.LINUX_SNAP,
                    app_icon_name=self._icon_value_for_snap(snap_name),
                )
            )
        return apps

    def _desktop_file_dirs(self) -> list[Path]:
        dirs = [xdg_data_home() / "applications"]
        dirs += [base / "applications" for base in xdg_data_dirs()]
        # not every distro exports the flatpak and snapd dirs through XDG_DATA_DIRS
        dirs.append(xdg_data_home() / "flatpak/exports/share/applications")
        dirs.append(Path("/var/lib/flatpak/exports/share/applications"))
        dirs.append(Path("/var/lib/snapd/desktop/applications"))
        return list(dict.fromkeys(dirs))  # dedupe, keeping insertion order

    def _desktop_files_by_id(self) -> dict[str, Path]:
        """Index of desktop file name -> path; setdefault keeps the first hit in directories order,
        matching the search precedence of the per-id probing this replaces"""
        files: dict[str, Path] = {}
        for applications_dir in self._desktop_file_dirs():
            if not applications_dir.is_dir():
                continue
            for desktop_file in applications_dir.glob("*.desktop"):
                if desktop_file.is_file():
                    files.setdefault(desktop_file.name, desktop_file)
        return files

    def _icon_value_from_map(self, desktop_files: dict[str, Path], desktop_id: str) -> Optional[str]:
        desktop_file = desktop_files.get(f"{desktop_id}.desktop")
        if desktop_file is None:
            return None
        return self._parse_icon_key(desktop_file)

    def _icon_value_for_snap(self, snap_name: str) -> Optional[str]:
        snapd_dir = Path("/var/lib/snapd/desktop/applications")
        if not snapd_dir.is_dir():
            return None
        # snap exported desktop files are named <snap>_<desktopfile>.desktop
        # snapd exports them as DesktopPrefix() (the snap name) + "_" + sanitized basename
        # https://github.com/canonical/snapd/blob/90c6da1b63bb/snap/info.go#L1069
        for desktop_file in sorted(snapd_dir.glob(f"{snap_name}_*.desktop")):
            icon_value = self._parse_icon_key(desktop_file)
            if icon_value is not None:
                return icon_value
        return None

    def _parse_icon_key(self, desktop_file: Path) -> Optional[str]:
        try:
            with open(desktop_file, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if line.startswith("[") or "=" not in line:
                        continue
                    key, val = line.split("=", 1)
                    if key.strip() == "Icon":
                        return val.strip()
        except OSError:
            return None
        return None
