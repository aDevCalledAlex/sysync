from __future__ import annotations

import gzip
import subprocess
from pathlib import Path
import sys
import textwrap

import httpx

SCRIPT_ROOT = Path(__file__).resolve().parents[1] / 'sysync'
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from sysync.extension_state import (
    FallbackVersionResolver,
    FallbackVsixDownloader,
    InstalledExtension,
    MarketplaceVsixDownloader,
    OpenVsxVersionResolver,
    OpenVsxVsixDownloader,
    list_cached_vsix,
    load_local_state,
    parse_extension_list,
    parse_vsix_filename,
    prune_old_vsix,
    prune_to_single_vsix,
    save_local_state,
    ShellExtensionDetector,
    ShellExtensionInstaller,
)


def test_editor_commands_resolve_windows_launchers(monkeypatch, tmp_path: Path) -> None:
    launcher = r'C:\Program Files\Cursor\bin\cursor.cmd'
    monkeypatch.setattr('sysync.package_state.shutil.which', lambda name, path=None: launcher)
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout='publisher.extension@1.2.3\n')

    monkeypatch.setattr('sysync.extension_state.subprocess.run', run)
    assert ShellExtensionDetector().list_installed() == [InstalledExtension('publisher.extension', '1.2.3')]
    vsix = tmp_path / 'extension.vsix'
    installer = ShellExtensionInstaller()
    assert installer.install(vsix, 'publisher.extension') == 0
    assert installer.uninstall('publisher.extension') == 0
    assert calls == [
        [launcher, '--list-extensions', '--show-versions'],
        [launcher, '--install-extension', str(vsix), '--force'],
        [launcher, '--uninstall-extension', 'publisher.extension'],
    ]


def test_downloader_decompresses_a_gzip_encoded_marketplace_response(tmp_path: Path) -> None:
    vsix_bytes = b'PK\x03\x04-fake-vsix-zip-contents'

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=gzip.compress(vsix_bytes), headers={'Content-Encoding': 'gzip'})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    downloader = MarketplaceVsixDownloader(client=client)

    dest = downloader.download('foo.bar', '1.0.0', tmp_path)

    assert dest is not None
    assert dest.read_bytes() == vsix_bytes


def test_downloader_returns_none_and_cleans_up_on_http_error(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    downloader = MarketplaceVsixDownloader(client=client)

    dest = downloader.download('foo.bar', '1.0.0', tmp_path)

    assert dest is None
    assert not (tmp_path / 'foo.bar-1.0.0.vsix').exists()


def test_open_vsx_resolver_reads_version_from_extension_metadata() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == '/api/anysphere/pyright'
        return httpx.Response(200, json={'version': '1.1.327'})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    resolver = OpenVsxVersionResolver(client=client)

    assert resolver.resolve_latest('anysphere.pyright') == '1.1.327'


def test_open_vsx_resolver_returns_none_when_not_found() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    resolver = OpenVsxVersionResolver(client=client)

    assert resolver.resolve_latest('anysphere.cursorpyright') is None


def test_open_vsx_downloader_follows_the_files_download_url(tmp_path: Path) -> None:
    vsix_bytes = b'PK\x03\x04-fake-open-vsx-zip'

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == '/api/anysphere/pyright/1.1.327':
            return httpx.Response(
                200,
                json={'files': {'download': 'https://open-vsx.org/api/anysphere/pyright/1.1.327/file/x.vsix'}},
            )
        return httpx.Response(200, content=vsix_bytes)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    downloader = OpenVsxVsixDownloader(client=client)

    dest = downloader.download('anysphere.pyright', '1.1.327', tmp_path)

    assert dest is not None
    assert dest.read_bytes() == vsix_bytes


def test_fallback_version_resolver_tries_each_resolver_in_order() -> None:
    class NoneResolver:
        def resolve_latest(self, extension_id: str) -> str | None:
            return None

    class FoundResolver:
        def resolve_latest(self, extension_id: str) -> str | None:
            return '9.9.9'

    resolver = FallbackVersionResolver([NoneResolver(), FoundResolver()])

    assert resolver.resolve_latest('foo.bar') == '9.9.9'


def test_fallback_version_resolver_returns_none_when_nothing_resolves() -> None:
    class NoneResolver:
        def resolve_latest(self, extension_id: str) -> str | None:
            return None

    resolver = FallbackVersionResolver([NoneResolver(), NoneResolver()])

    assert resolver.resolve_latest('foo.bar') is None


def test_fallback_downloader_tries_each_downloader_in_order(tmp_path: Path) -> None:
    class NoneDownloader:
        def download(self, extension_id: str, version: str, cache_dir: Path) -> Path | None:
            return None

    class FoundDownloader:
        def download(self, extension_id: str, version: str, cache_dir: Path) -> Path | None:
            dest = cache_dir / f'{extension_id}-{version}.vsix'
            dest.write_bytes(b'ok')
            return dest

    downloader = FallbackVsixDownloader([NoneDownloader(), FoundDownloader()])

    dest = downloader.download('foo.bar', '1.0.0', tmp_path)

    assert dest is not None
    assert dest.read_bytes() == b'ok'


def test_parse_extension_list_with_versions() -> None:
    output = 'esbenp.prettier-vscode@11.0.0\ndbaeumer.vscode-eslint@3.0.5\n'

    result = parse_extension_list(output)

    assert result == [
        InstalledExtension(id='esbenp.prettier-vscode', version='11.0.0'),
        InstalledExtension(id='dbaeumer.vscode-eslint', version='3.0.5'),
    ]


def test_parse_extension_list_normalises_ids_to_lowercase() -> None:
    result = parse_extension_list('Esbenp.Prettier-VSCode@11.0.0\n')

    assert result[0].id == 'esbenp.prettier-vscode'


def test_parse_extension_list_without_version_uses_unknown() -> None:
    result = parse_extension_list('esbenp.prettier-vscode\n')

    assert result == [InstalledExtension(id='esbenp.prettier-vscode', version='unknown')]


def test_parse_extension_list_empty_output() -> None:
    assert parse_extension_list('') == []
    assert parse_extension_list('   \n\n  ') == []


def test_load_local_state_returns_defaults_when_file_missing(tmp_path: Path) -> None:
    state = load_local_state(tmp_path / 'nonexistent.yaml')

    assert state.last_sync_ts is None
    assert 'sysync' in str(state.vsix_cache_dir)


def test_load_local_state_reads_cache_dir(tmp_path: Path) -> None:
    path = tmp_path / 'extensions-state.yaml'
    path.write_text(
        textwrap.dedent("""\
        vsix_cache_dir: /tmp/my-vsix-cache
        last_sync_ts: '2026-04-28T12:00:00Z'
        """),
        encoding='utf-8',
    )

    state = load_local_state(path)

    assert state.vsix_cache_dir == Path('/tmp/my-vsix-cache')
    assert state.last_sync_ts == '2026-04-28T12:00:00Z'


def test_load_local_state_normalises_unquoted_yaml_timestamp(tmp_path: Path) -> None:
    path = tmp_path / 'state.yaml'
    path.write_text('last_sync_ts: 2026-04-28T12:00:00Z\n', encoding='utf-8')

    state = load_local_state(path)

    assert state.last_sync_ts == '2026-04-28T12:00:00Z'


def test_save_local_state_creates_parent_dirs(tmp_path: Path) -> None:
    path = tmp_path / 'nested' / 'dir' / 'state.yaml'
    cache_dir = tmp_path / 'cache'

    save_local_state(path, vsix_cache_dir=cache_dir, last_sync_ts='2026-04-28T12:00:00Z')

    assert path.exists()


def test_save_and_load_local_state_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / 'state.yaml'
    cache_dir = tmp_path / 'cache'

    save_local_state(path, vsix_cache_dir=cache_dir, last_sync_ts='2026-04-28T12:00:00Z')
    state = load_local_state(path)

    assert state.vsix_cache_dir == cache_dir
    assert state.last_sync_ts == '2026-04-28T12:00:00Z'


def test_prune_old_vsix_removes_older_versions(tmp_path: Path) -> None:
    (tmp_path / 'esbenp.prettier-vscode-10.0.0.vsix').touch()
    (tmp_path / 'esbenp.prettier-vscode-9.0.0.vsix').touch()
    (tmp_path / 'esbenp.prettier-vscode-11.0.0.vsix').touch()

    prune_old_vsix(tmp_path, 'esbenp.prettier-vscode', '11.0.0')

    remaining = list(tmp_path.glob('*.vsix'))
    assert len(remaining) == 1
    assert remaining[0].name == 'esbenp.prettier-vscode-11.0.0.vsix'


def test_prune_old_vsix_leaves_other_extensions_untouched(tmp_path: Path) -> None:
    (tmp_path / 'esbenp.prettier-vscode-10.0.0.vsix').touch()
    (tmp_path / 'dbaeumer.vscode-eslint-3.0.0.vsix').touch()

    prune_old_vsix(tmp_path, 'esbenp.prettier-vscode', '11.0.0')

    assert (tmp_path / 'dbaeumer.vscode-eslint-3.0.0.vsix').exists()


def test_prune_old_vsix_does_nothing_when_no_old_versions(tmp_path: Path) -> None:
    (tmp_path / 'esbenp.prettier-vscode-11.0.0.vsix').touch()

    prune_old_vsix(tmp_path, 'esbenp.prettier-vscode', '11.0.0')

    assert (tmp_path / 'esbenp.prettier-vscode-11.0.0.vsix').exists()


def test_parse_vsix_filename_splits_publisher_id_from_semver() -> None:
    assert parse_vsix_filename('esbenp.prettier-vscode-11.0.0.vsix') == (
        'esbenp.prettier-vscode',
        '11.0.0',
    )


def test_list_cached_vsix_groups_versions_by_extension_id(tmp_path: Path) -> None:
    (tmp_path / 'esbenp.prettier-vscode-10.0.0.vsix').touch()
    (tmp_path / 'esbenp.prettier-vscode-11.0.0.vsix').touch()
    (tmp_path / 'dbaeumer.vscode-eslint-3.0.0.vsix').touch()

    assert list_cached_vsix(tmp_path) == {
        'esbenp.prettier-vscode': ['10.0.0', '11.0.0'],
        'dbaeumer.vscode-eslint': ['3.0.0'],
    }


def test_prune_to_single_vsix_keeps_preferred_when_cached(tmp_path: Path) -> None:
    (tmp_path / 'esbenp.prettier-vscode-10.0.0.vsix').touch()
    (tmp_path / 'esbenp.prettier-vscode-11.0.0.vsix').touch()

    prune_to_single_vsix(tmp_path, 'esbenp.prettier-vscode', '11.0.0')

    remaining = sorted(path.name for path in tmp_path.glob('*.vsix'))
    assert remaining == ['esbenp.prettier-vscode-11.0.0.vsix']


def test_prune_to_single_vsix_keeps_highest_cached_when_preferred_missing(tmp_path: Path) -> None:
    (tmp_path / 'esbenp.prettier-vscode-9.0.0.vsix').touch()
    (tmp_path / 'esbenp.prettier-vscode-10.0.0.vsix').touch()

    prune_to_single_vsix(tmp_path, 'esbenp.prettier-vscode', '11.0.0')

    remaining = sorted(path.name for path in tmp_path.glob('*.vsix'))
    assert remaining == ['esbenp.prettier-vscode-10.0.0.vsix']
