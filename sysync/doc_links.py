from __future__ import annotations


def derive_doc_url(
    source: str | None,
    package_id: str,
    *,
    channel: str | None = None,
    app_id: int | None = None,
) -> str | None:
    """Best-effort documentation link derived from a package's declared source.

    Only a fallback for when no explicit `doc_url` is set in package_metadata.yaml --
    manual/script/url-sourced packages have no canonical registry page to link to.
    """
    if source == 'brew':
        if channel == 'cask':
            return f'https://formulae.brew.sh/cask/{package_id}'
        return f'https://formulae.brew.sh/formula/{package_id}'
    if source == 'npm':
        return f'https://www.npmjs.com/package/{package_id}'
    if source == 'pipx':
        return f'https://pypi.org/project/{package_id}/'
    if source == 'mas' and app_id is not None:
        return f'https://apps.apple.com/app/id{app_id}'
    if source == 'winget':
        publisher, _, product = package_id.partition('.')
        return f'https://winget.run/pkg/{publisher}/{product}' if product else None
    return None


def derive_extension_doc_url(extension_id: str) -> str:
    return f'https://marketplace.visualstudio.com/items?itemName={extension_id}'
