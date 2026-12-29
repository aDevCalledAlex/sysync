from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from sysync.extension_reconciler import ExtensionDriftItem


class UndeclaredExtensionResolverProtocol(Protocol):
    def resolve(self, items: list[ExtensionDriftItem]) -> list[dict[str, object]]: ...
