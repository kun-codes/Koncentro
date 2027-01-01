import ctypes
import os
import winreg
from pathlib import Path
from re import DOTALL, IGNORECASE, Pattern, compile
from typing import Callable, Iterator, Optional
from xml.etree import ElementTree as ET

import psutil
import pylnk3
from loguru import logger
from PySide6.QtCore import QFileInfo
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QFileIconProvider

from app_blocker.appBlockerBackend import AppBlockerBackend, AppKind, InstalledApp
from app_blocker.utils.containsCustomProtocol import contains_custom_protocol

# \WindowsApps package folders are named after the package full name: `Name_<version>_<arch>__<publisherHash>`
# https://learn.microsoft.com/en-us/windows/apps/desktop/modernize/package-identity-overview#package-full-name
_VERSIONED_PACKAGE_PATTERN: Pattern[str] = compile(
    r"^(?P<name>.+)_(?P<version>\d+\.\d+\.\d+\.\d+)_(?P<arch>\w+)__(?P<hash>[a-z0-9]+)$", IGNORECASE
)
# SystemApps package folders are named after the package family: Name_<13-char Crockford base32 publisher id>
# https://originhq.com/research/msft-odr-mcp
_FAMILY_NAME_PATTERN: Pattern[str] = compile(r"^[^_].*_[a-z0-9]{13}$", IGNORECASE)

_MANIFEST_NS = "http://schemas.microsoft.com/appx/manifest/foundation/windows10"

# registers every package installed for the current user: `PackageID` + `PackageRootFolder` values
_REPOSITORY_PACKAGES_KEY = (
    "Software\\Classes\\Local Settings\\Software\\Microsoft\\Windows\\CurrentVersion\\AppModel\\Repository\\Packages"
)

# executables for uninstalling or updating an app doesnt make sense to include in a blocklist
_SKIP_NAME_TOKENS = ("update", "uninstall")

_UTF16_PATH_PATTERN: Pattern[bytes] = compile(rb"(?:[\x20-\x7e]\x00){2,}:\x00\\\x00(?:[\x20-\x7e]\x00){2,}", DOTALL)

_SHLWAPI = ctypes.WinDLL("shlwapi")
_SHLWAPI.SHLoadIndirectString.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p]
_SHLWAPI.SHLoadIndirectString.restype = ctypes.c_long


class WindowsInstalledApp(InstalledApp):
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
        # store icons are package logo pngs since their shell icon locations are `ms-resource`
        # indirect strings and exe icon extraction is unreliable for packages
        # https://stackoverflow.com/questions/37417757/extract-icon-from-uwp-application
        if self._icon_source.casefold().endswith((".png", ".ico", ".jpg", ".jpeg", ".bmp", ".svg")):
            return QIcon(self._icon_source)
        icon = QFileIconProvider().icon(QFileInfo(self._icon_source))
        return None if icon.isNull() else icon


class WindowsAppBlockerBackend(AppBlockerBackend):
    UWP_PREFIX = "uwp:"

    def _enumeration_sources(self) -> list[Callable[[], list[InstalledApp]]]:
        return [self._installed_desktop_apps, self._installed_store_apps]

    def find_blocked_pids(self, targets: set[str]) -> list[tuple[str, int]]:
        path_targets, family_targets = self._group_targets(targets)

        hits: list[tuple[str, int]] = []
        seen_pids: set[int] = set()
        for proc in psutil.process_iter(["pid", "exe"]):
            pid, exe = proc.info["pid"], proc.info["exe"]
            if not exe or pid in seen_pids:
                continue
            target = self._match_process(exe, path_targets, family_targets)
            if target is not None:
                hits.append((target, pid))
                seen_pids.add(pid)
        # a browsed path target can name the interpreter koncentro itself runs on, so never signal our own pid
        return [(target, pid) for target, pid in hits if pid != os.getpid()]

    def terminate_pid(self, pid: int) -> None:
        # `TerminateProcess` is the only elevation-free kill. No graceful first signal without a window handle
        try:
            psutil.Process(pid).terminate()
        except psutil.NoSuchProcess:
            pass
        except psutil.Error as e:
            logger.warning(f"could not terminate pid {pid}: {e}")

    def _group_targets(self, targets: set[str]) -> tuple[dict[str, str], dict[str, str]]:
        path_targets: dict[str, str] = {}
        family_targets: dict[str, str] = {}
        for target in targets:
            if target.casefold().startswith(self.UWP_PREFIX):
                family = target.casefold().removeprefix(self.UWP_PREFIX).strip()
                if family:
                    family_targets[family] = target
            else:
                path_targets[self._normalize_path(target)] = target
        return path_targets, family_targets

    def _normalize_path(self, path: str) -> str:
        return Path(path).resolve().as_posix().casefold()

    def _match_process(self, exe: str, path_targets: dict[str, str], family_targets: dict[str, str]) -> Optional[str]:
        hit = path_targets.get(Path(exe).as_posix().casefold())
        if hit is not None:
            return hit
        return family_targets.get(self._package_family_from_exe(exe))

    def _package_family_from_exe(self, exe: str) -> Optional[str]:
        parts = Path(exe).parts
        for index, part in enumerate(parts[:-1]):
            if part.casefold() in ("windowsapps", "systemapps"):
                return self._package_family(parts[index + 1])
        return None

    def _package_family(self, package: str) -> Optional[str]:
        # the id that survives version bumps and matches the `\WindowsApps\` folder of a running app's exe
        versioned = _VERSIONED_PACKAGE_PATTERN.match(package)
        if versioned:
            return f"{versioned.group('name')}_{versioned.group('hash')}".casefold()
        if "__" not in package and _FAMILY_NAME_PATTERN.match(package):
            return package.casefold()
        return None

    def _installed_desktop_apps(self) -> list[InstalledApp]:
        apps: dict[str, InstalledApp] = {}
        for shortcut in self._iter_shortcuts():
            target = self._parse_shortcut_target(shortcut)
            if not target or not target.casefold().endswith(".exe") or not Path(target).is_file():
                continue
            name = shortcut.stem
            if any(token in name.lower() or token in Path(target).stem.lower() for token in _SKIP_NAME_TOKENS):
                continue
            key = target.casefold()
            if key in apps:
                continue
            apps[key] = WindowsInstalledApp(
                app_id=target, app_name=name, target=target, kind=AppKind.WINDOWS_WIN32, icon_source=target
            )
        return list(apps.values())

    def _iter_shortcuts(self) -> list[Path]:
        roots = [
            Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            Path(os.environ.get("ProgramData", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            Path(os.environ.get("USERPROFILE", "")) / "Desktop",
        ]
        shortcuts: list[Path] = []
        for root in roots:
            if not root.is_dir():
                continue
            for dirpath, _dirnames, filenames in os.walk(root):
                # internet .url shortcuts are protocol launchers and not native exe targets so are not included
                shortcuts += [Path(dirpath) / f for f in filenames if f.casefold().endswith(".lnk")]
        return shortcuts

    def _parse_shortcut_target(self, shortcut: Path) -> Optional[str]:
        # resolution layers mirroring the shell: `Lnk.path` from `LocalBasePath` or the `LinkTargetIDList` shell
        # items where windows' own system-tool shortcuts keep their targets. Then `relative_path` joined onto
        # `work_dir`. Then the icon location since MSI-advertised shortcuts reference the target exe through the icon
        try:
            lnk = pylnk3.parse(str(shortcut))
        except Exception:  # noqa: BLE001 pylnk3 raises assorted errors on malformed files
            return self._scan_utf16_for_target(shortcut)

        # A protocol URL in the target or arguments identifies a launcher, not an enumerable exe app.
        if contains_custom_protocol(f"{lnk.path or ''} {getattr(lnk, 'arguments', '') or ''}"):
            return None

        candidates = [lnk.path or "", self._shortcut_icon(lnk)]
        if lnk.relative_path:
            candidates.append(os.path.join(lnk.work_dir or str(shortcut.parent), lnk.relative_path))

        for candidate in candidates:
            if not candidate:
                continue
            expanded = os.path.expandvars(candidate)
            if expanded.casefold().endswith(".exe") and os.path.isabs(expanded):
                return os.path.normpath(expanded)
        return self._scan_utf16_for_target(shortcut)

    def _shortcut_icon(self, lnk) -> str:  # noqa: ANN001 pylnk3 has no type stubs
        icon = lnk.icon
        if isinstance(icon, tuple):
            return icon[0] if icon else ""
        return icon or ""

    def _scan_utf16_for_target(self, shortcut: Path) -> Optional[str]:
        # the target exe path appears as a utf16 string in the raw bytes even on malformed files
        try:
            data = shortcut.read_bytes()
        except OSError:
            return None
        best: Optional[str] = None
        for match in _UTF16_PATH_PATTERN.finditer(data):
            try:
                text = match.group(0).decode("utf-16-le")
            except UnicodeDecodeError:
                continue
            if text.casefold().endswith(".exe"):
                best = text
        return best

    # references for the registry-based store enumeration technique below:
    # https://slimenull.com/posts/20240117143332/
    # https://github.com/3z9w/3z9wopt/blob/7d2767e127e0e1b10acbca32ef8be952c8092258/appclean_uwp.go
    def _installed_store_apps(self) -> list[InstalledApp]:
        windows_apps_root = Path(os.environ.get("ProgramFiles", "C:\\Program Files")) / "WindowsApps"
        apps: dict[str, WindowsInstalledApp] = {}
        for full_name, root_hint in self._registered_packages().items():
            family = self._package_family(full_name)
            if not family or family in apps:
                continue
            report = self._package_report(full_name, root_hint, windows_apps_root)
            if report is None:
                continue
            display_name, logo = report
            apps[family] = WindowsInstalledApp(
                app_id=family,
                app_name=display_name,
                target=f"{self.UWP_PREFIX}{family}",
                kind=AppKind.WINDOWS_MICROSOFT_STORE,
                icon_source=self._resolve_logo_asset(logo),
            )
        return list(apps.values())

    def _package_report(
        self, full_name: str, root_hint: Optional[str], windows_apps_root: Path
    ) -> Optional[tuple[str, Optional[str]]]:
        # the registered root is a hint: when its manifest is gone the canonical
        # `%ProgramFiles%\WindowsApps` location is tried because a full name is unique per content
        versioned = _VERSIONED_PACKAGE_PATTERN.match(full_name)
        package_name = versioned.group("name") if versioned else full_name.split("_", 1)[0]
        system_apps_prefix = Path(os.environ.get("SystemRoot", "C:\\Windows")).as_posix().casefold() + "/"

        for location in (root_hint, windows_apps_root / full_name):
            if not location or not Path(location).is_dir():
                continue
            if Path(location).as_posix().casefold().startswith(system_apps_prefix):
                break  # broker plugins / pickers / agents are never launchable apps
            parsed, report = self._read_package_manifest(Path(location), package_name, full_name)
            if parsed:
                return report
        return None

    def _registered_packages(self) -> dict[str, Optional[str]]:
        # full names fall back to the registry subkey name because unreadable values exist. The
        # registry is fast but occasionally stale so roots are hints rather than truth
        packages: dict[str, Optional[str]] = {}
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, _REPOSITORY_PACKAGES_KEY)
        except OSError:
            return packages
        with key:
            for subkey_name in self._iter_registry_key_names(key):
                full_name, root = subkey_name, None
                try:
                    with winreg.OpenKey(key, subkey_name) as subkey:
                        full_name = winreg.QueryValueEx(subkey, "PackageID")[0] or subkey_name
                        root = winreg.QueryValueEx(subkey, "PackageRootFolder")[0]
                except OSError:
                    pass
                packages[full_name] = root
        return packages

    def _iter_registry_key_names(self, key: winreg.HKEYType) -> Iterator[str]:
        index = 0
        while True:
            try:
                yield winreg.EnumKey(key, index)
            except OSError:
                return
            index += 1

    def _read_package_manifest(
        self, location: Path, package_name: str, package_full_name: str
    ) -> tuple[bool, Optional[tuple[str, Optional[str]]]]:
        # the start-menu visibility rule: keep the package if any `Application`'s `VisualElements`
        # does not declare `AppListEntry="none"` and treat a missing `Applications` section as a
        # framework/library. `parsed=False` marks a stale/corrupt read that warrants another location
        try:
            root = ET.parse(location / "AppxManifest.xml").getroot()
        except (OSError, ET.ParseError):
            return False, None

        applications = root.findall(f"{{{_MANIFEST_NS}}}Applications/{{{_MANIFEST_NS}}}Application")
        if not applications:
            return True, None

        display_name = None
        for application in applications:
            visual_elements = next(
                (child for child in application if child.tag.split("}")[-1] == "VisualElements"), None
            )
            if visual_elements is None or (visual_elements.get("AppListEntry") or "").strip().lower() == "none":
                continue
            display_name = self._resolve_store_display_name(
                visual_elements.get("DisplayName"), package_name, package_full_name
            )
            if display_name != package_name:
                break
        if display_name is None:
            return True, None

        logo = root.find(f"{{{_MANIFEST_NS}}}Properties/{{{_MANIFEST_NS}}}Logo")
        logo = str(location / logo.text.strip()) if logo is not None and logo.text else None

        return True, (display_name, logo)

    def _resolve_store_display_name(self, display: Optional[str], package_name: str, package_full_name: str) -> str:
        # `SHLoadIndirectString` needs a complete `@{<packageFullName>?ms-resource://...}` reference.
        # Manifests embed one directly or use the full uri form or a bare shorthand
        for raw in (display, package_name):
            candidate = (raw or "").strip()
            if not candidate:
                continue
            if "ms-resource" not in candidate:
                return candidate
            resolved = self._resolve_ms_resource(candidate, package_name, package_full_name)
            if resolved:
                return resolved
        return package_name

    def _resolve_ms_resource(self, candidate: str, package_name: str, package_full_name: str) -> Optional[str]:
        references: list[str] = []
        if candidate.startswith("@{"):
            references.append(candidate)
        elif "ms-resource://" in candidate:
            uri = candidate[candidate.index("ms-resource://") :]
            references.append(f"@{{{package_full_name}?{uri}}}")
        elif "ms-resource:" in candidate:
            short = candidate.split("ms-resource:", 1)[1]
            # shorthand may carry the full resource path already or resolve under the pri's `/Resources/`
            references.append(f"@{{{package_full_name}?ms-resource:///{short}}}")
            references.append(f"@{{{package_full_name}?ms-resource:///Resources/{short}}}")
            references.append(f"@{{{package_full_name}?ms-resource://{package_name}/Resources/{short}}}")
        for reference in references:
            resolved = self._sh_load_indirect_string(reference)
            if resolved:
                return resolved
        return None

    def _sh_load_indirect_string(self, resource_reference: str) -> Optional[str]:
        buffer = ctypes.create_unicode_buffer(2048)
        if _SHLWAPI.SHLoadIndirectString(resource_reference, buffer, 2048, None) == 0 and buffer.value:
            return buffer.value
        return None

    def _resolve_logo_asset(self, logo_path: Optional[str]) -> Optional[str]:
        # the manifest names a nominally sized asset like `StoreLogo.png` while the shipped files are
        # scale-variants like `StoreLogo.scale-200.png` or ...`targetsize-48_altform-unplated.png`
        if not logo_path:
            return None

        logo = Path(logo_path)

        def variant_rank(stem: str) -> int:
            if "scale-" in stem:
                return 1_000_000 + int(stem.split("scale-", 1)[1].split("_", 1)[0])
            if "targetsize-" in stem:
                return int(stem.split("targetsize-", 1)[1].split("_", 1)[0])
            return -1  # the bare nominally sized file, used only when no variants exist

        prefix = logo.stem.casefold()
        ranked: list[tuple[int, str]] = []
        try:
            filenames = os.listdir(str(logo.parent))
        except OSError:
            filenames = []
        for filename in filenames:
            if not filename.casefold().endswith(".png"):
                continue
            stem = filename[:-4].casefold()
            if stem.startswith(prefix):
                ranked.append((variant_rank(stem), filename))

        if not ranked:
            return str(logo) if logo.is_file() else None
        rank, filename = max(ranked)
        if rank > 0:
            return str(logo.parent / filename)
        return str(logo if logo.is_file() else logo.parent / filename)
