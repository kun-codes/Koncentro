import os
import signal
from os.path import realpath
from pathlib import Path
from plistlib import InvalidFileException
from plistlib import load as load_plist
from typing import Callable, Iterator, Optional

import psutil
from loguru import logger
from PySide6.QtCore import QFileInfo
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QFileIconProvider

from app_blocker.appBlockerBackend import AppBlockerBackend, AppKind, InstalledApp


class MacOSInstalledApp(InstalledApp):
    def __init__(
        self, app_id: str, app_name: str, target: str, kind: AppKind, icon_source: Optional[str] = None
    ) -> None:
        super().__init__(app_id, app_name, target, kind)
        self._icon_source = icon_source
        self._qicon: Optional[QIcon] = None

    @property
    def app_qicon(self) -> Optional[QIcon]:
        if self._icon_source is None:
            return None
        if self._qicon is None:
            self._qicon = self._load_qicon()
        return self._qicon

    def _load_qicon(self) -> Optional[QIcon]:
        # on macos QFileIconProvider resolves through the cocoa theme's file icon engine which wraps
        # NSWorkspace.iconForFile, the same api finder takes bundle icons from
        # https://github.com/qt/qtbase/blob/ad0d5aad3478/src/gui/platform/darwin/qapplefileiconengine.mm
        icon = QFileIconProvider().icon(QFileInfo(self._icon_source))
        return None if icon.isNull() else icon


class MacOSAppBlockerBackend(AppBlockerBackend):
    APP_BUNDLE_SUFFIX = ".app"
    # /System/Applications/Utilities is the only real nesting under these roots; the cap also bounds symlink cycles
    MAX_SCAN_DEPTH = 2
    APPLICATIONS_DIRS = ("/System/Applications", "/Applications", str(Path.home() / "Applications"))

    def _enumeration_sources(self) -> list[Callable[[], list[InstalledApp]]]:
        return [self._installed_apps]

    def find_blocked_pids(self, targets: set[str]) -> list[tuple[str, int]]:
        bundle_targets, path_targets = self._group_targets(targets)

        hits: list[tuple[str, int]] = []
        for proc in psutil.process_iter(["pid", "exe"]):
            pid, exe = proc.info["pid"], proc.info["exe"]
            # a browsed path target can name the interpreter koncentro itself runs on, so never signal our own pid
            if exe is None or pid == os.getpid():
                continue
            bundle = self._bundle_path_from_exe(exe)
            if bundle is not None:
                target = bundle_targets.get(bundle)
            else:
                target = path_targets.get(self._normalize_path(exe))
            if target is not None:
                hits.append((target, pid))
        return hits

    def terminate_pid(self, pid: int) -> None:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except PermissionError:
            logger.warning(f"app blocking: no permission to signal pid {pid}")

    def _group_targets(self, targets: set[str]) -> tuple[dict[str, str], dict[str, str]]:
        bundle_targets: dict[str, str] = {}
        path_targets: dict[str, str] = {}
        for target in targets:
            if target.casefold().endswith(self.APP_BUNDLE_SUFFIX):
                bundle_targets[target.casefold()] = target
            else:
                path_targets[self._normalize_path(target)] = target
                # proc_pidpath reports the symlink-resolved binary while the blocklist can hold the unresolved
                # path picked through browse (homebrew shims), so match both forms
                path_targets.setdefault(self._normalize_path(realpath(target)), target)
        return bundle_targets, path_targets

    def _normalize_path(self, path: str) -> str:
        # macos filesystems are case-insensitive by default, so paths are matched casefolded
        # https://developer.apple.com/documentation/technologyoverviews/files-and-directories
        return Path(path).as_posix().casefold()

    def _bundle_path_from_exe(self, exe: str) -> Optional[str]:
        # a bundled app's exe lives inside its bundle, e.g /Applications/Safari.app/Contents/MacOS/Safari,
        # so the app identity is everything up to and including the first .app path component
        parts = Path(exe).parts
        for index, part in enumerate(parts[:-1]):
            if part.casefold().endswith(self.APP_BUNDLE_SUFFIX):
                return self._normalize_path(Path(*parts[: index + 1]).as_posix())
        return None

    def _installed_apps(self) -> list[InstalledApp]:
        apps: dict[str, MacOSInstalledApp] = {}
        for root in self.APPLICATIONS_DIRS:
            for bundle in self._iter_app_bundles(Path(root)):
                app_id = self._normalize_path(str(bundle))
                if app_id in apps:
                    continue
                apps[app_id] = MacOSInstalledApp(
                    app_id=app_id,
                    app_name=self._bundle_name(bundle) or bundle.stem,
                    target=app_id,
                    kind=AppKind.MACOS_APP,
                    icon_source=str(bundle),
                )
        return list(apps.values())

    def _iter_app_bundles(self, directory: Path, depth: int = 0) -> Iterator[Path]:
        if depth > self.MAX_SCAN_DEPTH:
            return
        try:
            entries = list(os.scandir(directory))
        except OSError:
            return
        for entry in entries:
            if not entry.is_dir():
                continue
            if entry.name.casefold().endswith(self.APP_BUNDLE_SUFFIX):
                yield Path(entry.path)
            else:
                yield from self._iter_app_bundles(Path(entry.path), depth + 1)

    def _bundle_name(self, bundle: Path) -> Optional[str]:
        # CFBundleDisplayName is the name finder shows, CFBundleName is its short form
        # https://developer.apple.com/documentation/bundleresources/information-property-list/cfbundledisplayname
        try:
            with open(bundle / "Contents" / "Info.plist", "rb") as fh:
                info = load_plist(fh)
        except (OSError, InvalidFileException):
            return None
        if not isinstance(info, dict):
            return None
        name = info.get("CFBundleDisplayName") or info.get("CFBundleName")
        return name if isinstance(name, str) and name else None
