import json
import subprocess
import sys
from pathlib import Path
from typing import Optional

from app_blocker.constants import BINARY_NAME
from utils.checkFlatpakSandbox import is_flatpak_sandbox
from utils.isNuitka import is_nuitka


class AppRummage:
    def _flatpak_app_path(self) -> Optional[str]:
        try:
            with open("/.flatpak-info", encoding="utf-8", errors="replace") as file:
                in_instance = False
                for line in file:
                    line = line.strip()
                    if line.startswith("["):
                        in_instance = line == "[Instance]"
                    elif in_instance and line.startswith("app-path="):
                        return line.split("=", 1)[1]
        except OSError:
            pass
        return None

    def _command(self) -> list[str]:
        if is_flatpak_sandbox():
            app_path = self._flatpak_app_path()
            if app_path is None:
                return []
            return [
                "flatpak-spawn",
                "--host",
                "--directory=/",
                str(Path(app_path) / "bin" / BINARY_NAME),
            ]

        if is_nuitka():
            return [str(Path(sys.argv[0]).parent / BINARY_NAME)]

        return [str(Path(__file__).resolve().parents[3] / BINARY_NAME)]

    def _request(self, payload: dict) -> dict:
        command = self._command()
        if not command:
            return {}
        try:
            result = subprocess.run(
                command,
                input=json.dumps(payload) + "\n",
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
            )
            response = json.loads(result.stdout)
            return response if isinstance(response, dict) else {}
        except (OSError, subprocess.SubprocessError, ValueError):
            return {}

    def installed(self) -> dict[str, str]:
        return self._request({"request": "installed-natives"}).get("apps", {})

    def running(self, native_ids: set[str]) -> dict[str, list[int]]:
        if not native_ids:
            return {}
        return self._request({"request": "running-natives", "natives": sorted(native_ids)}).get("natives", {})
