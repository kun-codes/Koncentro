from enum import Enum

SCAN_INTERVAL_MS = 5000
STOP_POLL_MS = 100


class PlatformType(Enum):
    LINUX = "linux"
    WINDOWS = "windows"
    MACOS = "macos"
