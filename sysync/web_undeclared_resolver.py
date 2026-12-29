from __future__ import annotations

import json
import urllib.error
import urllib.request
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from sysync.manifest_editing import ResolutionCandidate
from sysync.undeclared_resolver import descriptor_label

if TYPE_CHECKING:
    from sysync.extension_reconciler import ExtensionDriftItem

UI_ORIGIN = "http://sysync.localhost:4170"
API_ORIGIN = "http://127.0.0.1:4170"
API_HOST = "sysync.localhost:4170"


def _get(url: str, *, timeout: float = 1.0) -> int:
    request = urllib.request.Request(url, headers={"Host": API_HOST})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status


def _post_json(
    url: str, payload: dict[str, object], *, timeout: float | None = None
) -> dict[str, object]:
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json", "Host": API_HOST}, method="POST"
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def ensure_ui_server(repo_root: Path) -> None:
    del repo_root
    try:
        _get(f"{API_ORIGIN}/api/health")
        return
    except (urllib.error.URLError, OSError):
        raise RuntimeError(
            f"Warpgate at {API_ORIGIN} is unavailable; run `task warpgate`"
        ) from None


def open_review_tab() -> None:
    webbrowser.open(f"{UI_ORIGIN}/review")


def shutdown_ui_server() -> None:
    # The shared gateway outlives individual sysync review sessions.
    return


@dataclass
class WebUndeclaredResolver:
    repo_root: Path

    def resolve(self, candidates: list[ResolutionCandidate]) -> list[dict[str, object]]:
        if not candidates:
            return []

        ensure_ui_server(self.repo_root)

        payload = {
            "candidates": [
                {
                    **candidate.to_dict(),
                    "manifest_label": descriptor_label(candidate.manifest),
                    "detected_label": descriptor_label(candidate.detected),
                }
                for candidate in candidates
            ],
        }
        result = _post_json(f"{API_ORIGIN}/api/resolve/packages", payload)
        return result.get("decisions", [])


@dataclass
class WebExtensionUndeclaredResolver:
    repo_root: Path

    def resolve(self, items: list["ExtensionDriftItem"]) -> list[dict[str, object]]:
        if not items:
            return []

        ensure_ui_server(self.repo_root)

        payload = {
            "items": [
                {
                    "id": item.id,
                    "name": item.name,
                    "state": item.state,
                    "manifest_present": item.manifest_present,
                    "installed_version": item.installed_version,
                    "cache_present": item.cache_present,
                }
                for item in items
            ],
        }
        result = _post_json(f"{API_ORIGIN}/api/resolve/extensions", payload)
        return result.get("decisions", [])
