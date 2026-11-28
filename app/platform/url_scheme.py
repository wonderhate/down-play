from __future__ import annotations

URL_SCHEME = "downplay"
LAUNCH_SCHEMES = (URL_SCHEME, "ghostdownloader")


def isLaunchUri(uri: str) -> bool:
    return uri.startswith(tuple(f"{scheme}://" for scheme in LAUNCH_SCHEMES))


def isWakeUri(uri: str) -> bool:
    return uri.rstrip("/") in {f"{scheme}://wake" for scheme in LAUNCH_SCHEMES}
