from __future__ import annotations

from pathlib import Path
import sys
import textwrap

SCRIPT_ROOT = Path(__file__).resolve().parents[1] / 'sysync'
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from sysync.extension_manifest import ExtensionEntry, ExtensionManifest
from sysync.extension_reconciler import DRIFT_STATES, ExtensionReconciler, compute_extension_drift
from sysync.extension_state import InstalledExtension, load_local_state
from sysync.journal import JournalWriter


class FakeDetector:
    def __init__(self, installed: list[InstalledExtension]) -> None:
        self._installed = installed

    def list_installed(self) -> list[InstalledExtension]:
        return self._installed


class FakeResolver:
    def __init__(self, versions: dict[str, str | None]) -> None:
        self._versions = versions
        self.calls: list[str] = []

    def resolve_latest(self, extension_id: str) -> str | None:
        self.calls.append(extension_id)
        return self._versions.get(extension_id.lower())


class FakeDownloader:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[tuple[str, str]] = []
        self._fail = fail

    def download(self, extension_id: str, version: str, cache_dir: Path) -> Path | None:
        self.calls.append((extension_id, version))
        if self._fail:
            return None
        vsix = cache_dir / f'{extension_id}-{version}.vsix'
        vsix.parent.mkdir(parents=True, exist_ok=True)
        vsix.touch()
        return vsix


class FakeInstaller:
    def __init__(self, *, exit_code: int = 0) -> None:
        self.calls: list[tuple[str, str]] = []
        self.uninstall_calls: list[str] = []
        self._exit_code = exit_code

    def install(self, vsix_path: Path, extension_id: str) -> int:
        self.calls.append((str(vsix_path), extension_id))
        return self._exit_code

    def uninstall(self, extension_id: str) -> int:
        self.uninstall_calls.append(extension_id)
        return self._exit_code


class FakeUndeclaredResolver:
    def __init__(self, decisions: list[dict[str, object]] | None = None) -> None:
        self.calls: list[object] = []
        self._decisions = decisions or []

    def resolve(self, items: object) -> list[dict[str, object]]:
        self.calls.append(items)
        return self._decisions


class FakeManifestEditor:
    def __init__(self) -> None:
        self.add_calls: list[dict[str, object]] = []
        self.remove_calls: list[str] = []

    def add_extension(self, extension_id: str, *, name: str | None = None) -> None:
        self.add_calls.append({'extension_id': extension_id, 'name': name})

    def remove_extension(self, extension_id: str) -> None:
        self.remove_calls.append(extension_id)


class FakeExtensionProgress:
    def __init__(self) -> None:
        self.actions: list[dict[str, object]] = []

    def on_extension_action(self, action: dict[str, object]) -> None:
        self.actions.append(action)


def _make_reconciler(
    manifest_path: Path,
    local_state_path: Path,
    detector: FakeDetector,
    resolver: FakeResolver,
    downloader: FakeDownloader | None = None,
    installer: FakeInstaller | None = None,
    undeclared_resolver: FakeUndeclaredResolver | None = None,
    manifest_editor: FakeManifestEditor | None = None,
    progress: FakeExtensionProgress | None = None,
) -> ExtensionReconciler:
    if not local_state_path.exists() and local_state_path.parent.exists():
        cache_dir = local_state_path.parent / 'vsix-cache'
        try:
            cache_dir.mkdir(exist_ok=True)
            local_state_path.write_text(f'vsix_cache_dir: {cache_dir}\n', encoding='utf-8')
        except OSError:
            pass
    return ExtensionReconciler(
        manifest_path=manifest_path,
        local_state_path=local_state_path,
        detector=detector,
        resolver=resolver,
        downloader=downloader or FakeDownloader(),
        installer=installer or FakeInstaller(),
        undeclared_resolver=undeclared_resolver or FakeUndeclaredResolver(),
        manifest_editor=manifest_editor or FakeManifestEditor(),
        progress=progress,
    )


def _manifest(*ids: str) -> ExtensionManifest:
    return ExtensionManifest(extensions=tuple(ExtensionEntry(id=ext_id) for ext_id in ids))


def _named_manifest(extension_id: str, name: str) -> ExtensionManifest:
    return ExtensionManifest(extensions=(ExtensionEntry(id=extension_id, name=name),))


def _pinned_manifest(extension_id: str, version: str) -> ExtensionManifest:
    return ExtensionManifest(extensions=(ExtensionEntry(id=extension_id, version=version),))


def _installed(*pairs: tuple[str, str]) -> dict[str, str]:
    return {ext_id: version for ext_id, version in pairs}


def _latest(*pairs: tuple[str, str | None]) -> dict[str, str | None]:
    return {ext_id: version for ext_id, version in pairs}


# --- compute_extension_drift unit tests ---

def test_declared_installed_current_version_with_cache_is_correct(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    cache_dir.mkdir()
    (cache_dir / 'esbenp.prettier-vscode-11.0.0.vsix').touch()

    items = compute_extension_drift(
        _manifest('esbenp.prettier-vscode'),
        _installed(('esbenp.prettier-vscode', '11.0.0')),
        _latest(('esbenp.prettier-vscode', '11.0.0')),
        cache_dir,
    )

    assert len(items) == 1
    assert items[0].state == 'correct'
    assert items[0].cache_present is True
    assert items[0].doc_url == 'https://marketplace.visualstudio.com/items?itemName=esbenp.prettier-vscode'


def test_compute_extension_drift_threads_reason_through(tmp_path: Path) -> None:
    manifest = ExtensionManifest(
        extensions=(ExtensionEntry(id='esbenp.prettier-vscode', reason='Opinionated code formatter.'),),
    )

    items = compute_extension_drift(
        manifest,
        _installed(('esbenp.prettier-vscode', '11.0.0')),
        _latest(('esbenp.prettier-vscode', '11.0.0')),
        tmp_path,
    )

    assert items[0].reason == 'Opinionated code formatter.'


def test_compute_extension_drift_prefers_manifest_reference_for_doc_url(tmp_path: Path) -> None:
    manifest = ExtensionManifest(
        extensions=(
            ExtensionEntry(
                id='anysphere.cursorpyright',
                references=('https://cursor.com/help/customization/extensions',),
                source='preinstalled',
            ),
        ),
    )

    items = compute_extension_drift(manifest, {}, {}, tmp_path)

    assert items[0].doc_url == 'https://cursor.com/help/customization/extensions'


def test_declared_not_installed_is_missing(tmp_path: Path) -> None:
    items = compute_extension_drift(
        _named_manifest('esbenp.prettier-vscode', 'Prettier'),
        {},
        _latest(('esbenp.prettier-vscode', '11.0.0')),
        tmp_path,
    )

    assert items[0].state == 'missing'
    assert items[0].name == 'Prettier'
    assert items[0].manifest_present is True
    assert items[0].installed_version is None
    assert items[0].latest_version == '11.0.0'


def test_declared_installed_older_version_is_outdated(tmp_path: Path) -> None:
    items = compute_extension_drift(
        _manifest('esbenp.prettier-vscode'),
        _installed(('esbenp.prettier-vscode', '10.0.0')),
        _latest(('esbenp.prettier-vscode', '11.0.0')),
        tmp_path,
    )

    assert items[0].state == 'outdated'
    assert items[0].installed_version == '10.0.0'
    assert items[0].latest_version == '11.0.0'


def test_declared_version_pin_is_target_version(tmp_path: Path) -> None:
    items = compute_extension_drift(
        _pinned_manifest('ms-vsliveshare.vsliveshare', '1.0.5936'),
        _installed(('ms-vsliveshare.vsliveshare', '1.0.5940')),
        _latest(('ms-vsliveshare.vsliveshare', '1.0.5936')),
        tmp_path,
    )

    assert items[0].state == 'outdated'
    assert items[0].installed_version == '1.0.5940'
    assert items[0].latest_version == '1.0.5936'


def test_declared_installed_current_version_without_cache_is_cache_missing(tmp_path: Path) -> None:
    items = compute_extension_drift(
        _manifest('esbenp.prettier-vscode'),
        _installed(('esbenp.prettier-vscode', '11.0.0')),
        _latest(('esbenp.prettier-vscode', '11.0.0')),
        tmp_path,
    )

    assert items[0].state == 'cache_missing'
    assert items[0].cache_present is False


def test_declared_with_unresolvable_latest_is_unresolvable(tmp_path: Path) -> None:
    items = compute_extension_drift(
        _manifest('esbenp.prettier-vscode'),
        _installed(('esbenp.prettier-vscode', '11.0.0')),
        _latest(('esbenp.prettier-vscode', None)),
        tmp_path,
    )

    assert items[0].state == 'unresolvable'


def test_declared_preinstalled_source_is_never_unresolvable_or_drift(tmp_path: Path) -> None:
    manifest = ExtensionManifest(extensions=(ExtensionEntry(id='anysphere.cursorpyright', source='preinstalled'),))

    items = compute_extension_drift(
        manifest,
        _installed(('anysphere.cursorpyright', '1.0.12')),
        _latest(('anysphere.cursorpyright', None)),
        tmp_path,
    )

    assert items[0].state == 'preinstalled'
    assert items[0].state not in DRIFT_STATES


def test_installed_not_declared_is_undeclared(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    cache_dir.mkdir()
    (cache_dir / 'extra.extension-1.0.0.vsix').touch()

    items = compute_extension_drift(
        _manifest('esbenp.prettier-vscode'),
        _installed(('esbenp.prettier-vscode', '11.0.0'), ('extra.extension', '1.0.0')),
        _latest(('esbenp.prettier-vscode', '11.0.0')),
        cache_dir,
    )

    undeclared = [i for i in items if i.state == 'undeclared']
    assert len(undeclared) == 1
    assert undeclared[0].id == 'extra.extension'
    assert undeclared[0].manifest_present is False
    assert undeclared[0].installed_version == '1.0.0'
    assert undeclared[0].cache_present is True


def test_cached_vsix_without_manifest_or_install_is_cache_orphan(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    cache_dir.mkdir()
    (cache_dir / 'leftover.ext-1.0.0.vsix').touch()
    (cache_dir / 'leftover.ext-0.9.0.vsix').touch()

    items = compute_extension_drift(_manifest(), {}, {}, cache_dir)

    orphans = [i for i in items if i.state == 'cache_orphan']
    assert len(orphans) == 1
    assert orphans[0].id == 'leftover.ext'
    assert orphans[0].manifest_present is False
    assert orphans[0].installed_version is None
    assert orphans[0].cache_present is True
    assert orphans[0].latest_version == '1.0.0'
    assert orphans[0].state in DRIFT_STATES


def test_cache_orphan_is_not_emitted_when_the_id_is_already_installed(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    cache_dir.mkdir()
    (cache_dir / 'extra.extension-1.0.0.vsix').touch()

    items = compute_extension_drift(
        _manifest(),
        _installed(('extra.extension', '1.0.0')),
        {},
        cache_dir,
    )

    assert [i.state for i in items] == ['undeclared']
    assert items[0].cache_present is True


def test_id_case_is_normalised_for_matching(tmp_path: Path) -> None:
    items = compute_extension_drift(
        _manifest('Esbenp.Prettier-VSCode'),
        _installed(('esbenp.prettier-vscode', '11.0.0')),
        _latest(('esbenp.prettier-vscode', '11.0.0')),
        tmp_path,
    )

    assert items[0].state == 'cache_missing'
    undeclared = [i for i in items if i.state == 'undeclared']
    assert undeclared == []


# --- ExtensionReconciler.status() tests ---

def test_reconciler_status_has_drift_false_when_all_correct(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    cache_dir.mkdir()
    (cache_dir / 'esbenp.prettier-vscode-11.0.0.vsix').touch()

    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions:\n  - id: esbenp.prettier-vscode\n', encoding='utf-8')
    state_path = tmp_path / 'extensions-state.yaml'
    state_path.write_text(f'vsix_cache_dir: {cache_dir}\n', encoding='utf-8')

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([InstalledExtension(id='esbenp.prettier-vscode', version='11.0.0')]),
        FakeResolver({'esbenp.prettier-vscode': '11.0.0'}),
    )

    result = reconciler.status()

    assert result['has_drift'] is False
    assert result['summary']['correct'] == 1


def test_reconciler_status_has_drift_false_when_only_outdated(tmp_path: Path) -> None:
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions:\n  - id: esbenp.prettier-vscode\n', encoding='utf-8')
    state_path = tmp_path / 'state.yaml'
    state_path.write_text(f'vsix_cache_dir: {tmp_path / "cache"}\n', encoding='utf-8')

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([InstalledExtension(id='esbenp.prettier-vscode', version='10.0.0')]),
        FakeResolver({'esbenp.prettier-vscode': '11.0.0'}),
    )

    result = reconciler.status()

    assert result['has_drift'] is False
    assert result['summary']['outdated'] == 1


def test_reconciler_status_has_drift_true_when_missing(tmp_path: Path) -> None:
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions:\n  - id: esbenp.prettier-vscode\n', encoding='utf-8')
    state_path = tmp_path / 'state.yaml'
    state_path.write_text(f'vsix_cache_dir: {tmp_path / "cache"}\n', encoding='utf-8')

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([]),
        FakeResolver({'esbenp.prettier-vscode': '11.0.0'}),
    )

    result = reconciler.status()

    assert result['has_drift'] is True
    assert result['summary']['missing'] == 1
    assert result['items'][0]['installed_present'] is False
    assert result['items'][0]['manifest_present'] is True
    assert result['items'][0]['action'] == 'download+install'


def test_reconciler_status_reports_undeclared(tmp_path: Path) -> None:
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions: []\n', encoding='utf-8')

    reconciler = _make_reconciler(
        manifest_path, tmp_path / 'state.yaml',
        FakeDetector([InstalledExtension(id='extra.ext', version='1.0.0')]),
        FakeResolver({}),
    )

    result = reconciler.status()

    assert result['has_drift'] is True
    assert result['summary']['undeclared'] == 1


# --- ExtensionReconciler.sync() tests ---

def test_sync_downloads_and_installs_missing_extension(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions:\n  - id: esbenp.prettier-vscode\n', encoding='utf-8')
    state_path = tmp_path / 'state.yaml'
    state_path.write_text(f'vsix_cache_dir: {cache_dir}\n', encoding='utf-8')
    downloader = FakeDownloader()
    installer = FakeInstaller()

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([]),
        FakeResolver({'esbenp.prettier-vscode': '11.0.0'}),
        downloader, installer,
    )

    exit_code = reconciler.sync()

    assert exit_code == 0
    assert downloader.calls == [('esbenp.prettier-vscode', '11.0.0')]
    assert len(installer.calls) == 1
    assert installer.calls[0][1] == 'esbenp.prettier-vscode'


def test_sync_declared_reports_start_and_success_to_progress_observer(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions:\n  - id: esbenp.prettier-vscode\n', encoding='utf-8')
    state_path = tmp_path / 'state.yaml'
    state_path.write_text(f'vsix_cache_dir: {cache_dir}\n', encoding='utf-8')
    progress = FakeExtensionProgress()

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([]),
        FakeResolver({'esbenp.prettier-vscode': '11.0.0'}),
        progress=progress,
    )

    assert reconciler.sync_declared() == 0
    assert progress.actions == [
        {'kind': 'download+install', 'extension_id': 'esbenp.prettier-vscode', 'phase': 'start'},
        {'kind': 'download+install', 'extension_id': 'esbenp.prettier-vscode', 'phase': 'success'},
    ]


def test_apply_updates_journals_exact_version_change(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions:\n  - id: esbenp.prettier-vscode\n', encoding='utf-8')
    state_path = tmp_path / 'state.yaml'
    state_path.write_text(f'vsix_cache_dir: {cache_dir}\n', encoding='utf-8')
    journal = JournalWriter(path=tmp_path / 'journal.jsonl')

    reconciler = _make_reconciler(
        manifest_path,
        state_path,
        FakeDetector([InstalledExtension(id='esbenp.prettier-vscode', version='10.0.0')]),
        FakeResolver({'esbenp.prettier-vscode': '11.0.0'}),
    )

    assert reconciler.apply_updates([], journal=journal, run_id='ext1') == 0
    finished = [event for event in journal.read_all() if event['event'] == 'action_finished']
    assert finished[0]['from_version'] == '10.0.0'
    assert finished[0]['to_version'] == '11.0.0'
    assert finished[0]['outcome'] == 'success'
    assert finished[0]['kind'] == 'apply-updates'


def test_apply_decisions_journals_uninstall_from_version(tmp_path: Path) -> None:
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions: []\n', encoding='utf-8')
    journal = JournalWriter(path=tmp_path / 'journal.jsonl')

    reconciler = _make_reconciler(
        manifest_path,
        tmp_path / 'state.yaml',
        FakeDetector([InstalledExtension(id='golang.go', version='0.56.0')]),
        FakeResolver({}),
    )

    assert reconciler.apply_decisions(
        [{'extension_id': 'golang.go', 'action': 'remove'}], journal=journal, run_id='ext2'
    ) == 0
    finished = [event for event in journal.read_all() if event['event'] == 'action_finished']
    assert finished[0]['from_version'] == '0.56.0'
    assert finished[0]['action'] == 'remove'


def test_apply_decisions_reports_start_and_success_to_progress_observer(tmp_path: Path) -> None:
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions: []\n', encoding='utf-8')
    state_path = tmp_path / 'state.yaml'
    progress = FakeExtensionProgress()

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([]),
        FakeResolver({}),
        progress=progress,
    )

    exit_code = reconciler.apply_decisions([{'extension_id': 'foo.bar', 'action': 'add'}])

    assert exit_code == 0
    assert progress.actions == [
        {'kind': 'add', 'extension_id': 'foo.bar', 'phase': 'start'},
        {'kind': 'add', 'extension_id': 'foo.bar', 'phase': 'success'},
    ]


def test_sync_uses_manifest_version_without_resolving_latest(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text(
        textwrap.dedent("""\
        extensions:
          - id: ms-vsliveshare.vsliveshare
            version: 1.0.5936
        """),
        encoding='utf-8',
    )
    state_path = tmp_path / 'state.yaml'
    state_path.write_text(f'vsix_cache_dir: {cache_dir}\n', encoding='utf-8')
    resolver = FakeResolver({'ms-vsliveshare.vsliveshare': '1.0.5940'})
    downloader = FakeDownloader()
    installer = FakeInstaller()

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([]),
        resolver,
        downloader, installer,
    )

    exit_code = reconciler.sync()

    assert exit_code == 0
    assert resolver.calls == []
    assert downloader.calls == [('ms-vsliveshare.vsliveshare', '1.0.5936')]
    assert installer.calls[0][1] == 'ms-vsliveshare.vsliveshare'


def test_sync_does_not_install_outdated_extension(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions:\n  - id: esbenp.prettier-vscode\n', encoding='utf-8')
    state_path = tmp_path / 'state.yaml'
    state_path.write_text(f'vsix_cache_dir: {cache_dir}\n', encoding='utf-8')
    downloader = FakeDownloader()
    installer = FakeInstaller()

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([InstalledExtension(id='esbenp.prettier-vscode', version='10.0.0')]),
        FakeResolver({'esbenp.prettier-vscode': '11.0.0'}),
        downloader, installer,
    )

    exit_code = reconciler.sync()

    assert exit_code == 0
    assert downloader.calls == []
    assert installer.calls == []


def test_apply_updates_downloads_and_installs_outdated_extension(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions:\n  - id: esbenp.prettier-vscode\n', encoding='utf-8')
    state_path = tmp_path / 'state.yaml'
    state_path.write_text(f'vsix_cache_dir: {cache_dir}\n', encoding='utf-8')
    downloader = FakeDownloader()
    installer = FakeInstaller()

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([InstalledExtension(id='esbenp.prettier-vscode', version='10.0.0')]),
        FakeResolver({'esbenp.prettier-vscode': '11.0.0'}),
        downloader, installer,
    )

    assert [c.package_id for c in reconciler.pending_updates()] == ['esbenp.prettier-vscode']
    exit_code = reconciler.apply_updates([])

    assert exit_code == 0
    assert downloader.calls == [('esbenp.prettier-vscode', '11.0.0')]
    assert len(installer.calls) == 1


def test_apply_updates_skips_opted_out_extension(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions:\n  - id: esbenp.prettier-vscode\n', encoding='utf-8')
    state_path = tmp_path / 'state.yaml'
    state_path.write_text(f'vsix_cache_dir: {cache_dir}\n', encoding='utf-8')
    downloader = FakeDownloader()
    installer = FakeInstaller()

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([InstalledExtension(id='esbenp.prettier-vscode', version='10.0.0')]),
        FakeResolver({'esbenp.prettier-vscode': '11.0.0'}),
        downloader, installer,
    )

    exit_code = reconciler.apply_updates([{'package_id': 'esbenp.prettier-vscode', 'action': 'skip'}])

    assert exit_code == 0
    assert downloader.calls == []
    assert installer.calls == []


def test_sync_downloads_but_does_not_install_for_cache_missing(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions:\n  - id: esbenp.prettier-vscode\n', encoding='utf-8')
    state_path = tmp_path / 'state.yaml'
    state_path.write_text(f'vsix_cache_dir: {cache_dir}\n', encoding='utf-8')
    downloader = FakeDownloader()
    installer = FakeInstaller()

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([InstalledExtension(id='esbenp.prettier-vscode', version='11.0.0')]),
        FakeResolver({'esbenp.prettier-vscode': '11.0.0'}),
        downloader, installer,
    )

    exit_code = reconciler.sync()

    assert exit_code == 0
    assert downloader.calls == [('esbenp.prettier-vscode', '11.0.0')]
    assert installer.calls == []


def test_sync_skips_unresolvable_extension(tmp_path: Path) -> None:
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions:\n  - id: esbenp.prettier-vscode\n', encoding='utf-8')
    downloader = FakeDownloader()
    installer = FakeInstaller()

    reconciler = _make_reconciler(
        manifest_path, tmp_path / 'state.yaml',
        FakeDetector([]),
        FakeResolver({'esbenp.prettier-vscode': None}),
        downloader, installer,
    )

    exit_code = reconciler.sync()

    assert exit_code == 0
    assert downloader.calls == []
    assert installer.calls == []


def test_status_never_calls_the_resolver_for_a_preinstalled_extension(tmp_path: Path) -> None:
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text(
        'extensions:\n  - id: anysphere.cursorpyright\n    source: preinstalled\n', encoding='utf-8',
    )
    resolver = FakeResolver({})

    reconciler = _make_reconciler(
        manifest_path, tmp_path / 'state.yaml',
        FakeDetector([InstalledExtension(id='anysphere.cursorpyright', version='1.0.12')]),
        resolver,
    )

    result = reconciler.status()

    assert resolver.calls == []
    assert result['items'][0]['state'] == 'preinstalled'
    assert result['has_drift'] is False


def test_sync_skips_undeclared_extension(tmp_path: Path) -> None:
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions: []\n', encoding='utf-8')
    downloader = FakeDownloader()
    installer = FakeInstaller()

    reconciler = _make_reconciler(
        manifest_path, tmp_path / 'state.yaml',
        FakeDetector([InstalledExtension(id='undeclared.ext', version='1.0.0')]),
        FakeResolver({}),
        downloader, installer,
    )

    exit_code = reconciler.sync()

    assert exit_code == 0
    assert downloader.calls == []
    assert installer.calls == []


def test_sync_uses_cached_vsix_without_re_downloading(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    cache_dir.mkdir()
    (cache_dir / 'esbenp.prettier-vscode-11.0.0.vsix').touch()

    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions:\n  - id: esbenp.prettier-vscode\n', encoding='utf-8')
    state_path = tmp_path / 'state.yaml'
    state_path.write_text(f'vsix_cache_dir: {cache_dir}\n', encoding='utf-8')
    downloader = FakeDownloader()
    installer = FakeInstaller()

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([]),
        FakeResolver({'esbenp.prettier-vscode': '11.0.0'}),
        downloader, installer,
    )

    reconciler.sync()

    assert downloader.calls == []
    assert len(installer.calls) == 1


def test_apply_updates_prunes_old_vsix_after_download(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    cache_dir.mkdir()
    old = cache_dir / 'esbenp.prettier-vscode-10.0.0.vsix'
    old.touch()

    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions:\n  - id: esbenp.prettier-vscode\n', encoding='utf-8')
    state_path = tmp_path / 'state.yaml'
    state_path.write_text(f'vsix_cache_dir: {cache_dir}\n', encoding='utf-8')

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([InstalledExtension(id='esbenp.prettier-vscode', version='10.0.0')]),
        FakeResolver({'esbenp.prettier-vscode': '11.0.0'}),
    )

    reconciler.apply_updates([])

    assert not old.exists()
    assert (cache_dir / 'esbenp.prettier-vscode-11.0.0.vsix').exists()


def test_sync_updates_last_sync_ts(tmp_path: Path) -> None:
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions: []\n', encoding='utf-8')
    state_path = tmp_path / 'state.yaml'

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([]),
        FakeResolver({}),
    )

    reconciler.sync()

    state = load_local_state(state_path)
    assert state.last_sync_ts is not None
    assert '2026' in state.last_sync_ts or '2025' in state.last_sync_ts or 'T' in state.last_sync_ts


def test_sync_returns_1_on_download_failure(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions:\n  - id: esbenp.prettier-vscode\n', encoding='utf-8')
    state_path = tmp_path / 'state.yaml'
    state_path.write_text(f'vsix_cache_dir: {cache_dir}\n', encoding='utf-8')

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([]),
        FakeResolver({'esbenp.prettier-vscode': '11.0.0'}),
        FakeDownloader(fail=True),
    )

    assert reconciler.sync() == 1


def test_sync_returns_installer_exit_code_on_failure(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions:\n  - id: esbenp.prettier-vscode\n', encoding='utf-8')
    state_path = tmp_path / 'state.yaml'
    state_path.write_text(f'vsix_cache_dir: {cache_dir}\n', encoding='utf-8')

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([]),
        FakeResolver({'esbenp.prettier-vscode': '11.0.0'}),
        installer=FakeInstaller(exit_code=2),
    )

    assert reconciler.sync() == 2


def test_update_returns_zero() -> None:
    reconciler = _make_reconciler(
        Path('/nonexistent'), Path('/nonexistent'),
        FakeDetector([]),
        FakeResolver({}),
    )

    assert reconciler.update() == 0


# --- Phase 4: undeclared resolution ---

def test_sync_does_not_call_resolver_when_no_undeclared(tmp_path: Path) -> None:
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions: []\n', encoding='utf-8')
    resolver = FakeUndeclaredResolver()

    reconciler = _make_reconciler(
        manifest_path, tmp_path / 'state.yaml',
        FakeDetector([]),
        FakeResolver({}),
        undeclared_resolver=resolver,
    )
    reconciler.sync()

    assert resolver.calls == []


def test_sync_adds_undeclared_to_manifest_on_add_decision(tmp_path: Path) -> None:
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions: []\n', encoding='utf-8')
    editor = FakeManifestEditor()

    reconciler = _make_reconciler(
        manifest_path, tmp_path / 'state.yaml',
        FakeDetector([InstalledExtension(id='extra.ext', version='1.0.0')]),
        FakeResolver({}),
        undeclared_resolver=FakeUndeclaredResolver([{'extension_id': 'extra.ext', 'action': 'add'}]),
        manifest_editor=editor,
    )
    exit_code = reconciler.sync()

    assert exit_code == 0
    assert editor.add_calls == [{'extension_id': 'extra.ext', 'name': None}]


def test_sync_uninstalls_undeclared_on_uninstall_decision(tmp_path: Path) -> None:
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions: []\n', encoding='utf-8')
    installer = FakeInstaller()

    reconciler = _make_reconciler(
        manifest_path, tmp_path / 'state.yaml',
        FakeDetector([InstalledExtension(id='extra.ext', version='1.0.0')]),
        FakeResolver({}),
        undeclared_resolver=FakeUndeclaredResolver([{'extension_id': 'extra.ext', 'action': 'uninstall'}]),
        installer=installer,
    )
    exit_code = reconciler.sync()

    assert exit_code == 0
    assert installer.uninstall_calls == ['extra.ext']
    assert installer.calls == []


def test_sync_removes_undeclared_from_cursor_and_cache_on_remove_decision(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    cache_dir.mkdir()
    cached = cache_dir / 'extra.ext-1.0.0.vsix'
    cached.touch()
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions: []\n', encoding='utf-8')
    state_path = tmp_path / 'state.yaml'
    state_path.write_text(f'vsix_cache_dir: {cache_dir}\n', encoding='utf-8')
    installer = FakeInstaller()
    editor = FakeManifestEditor()

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([InstalledExtension(id='extra.ext', version='1.0.0')]),
        FakeResolver({}),
        undeclared_resolver=FakeUndeclaredResolver([{'extension_id': 'extra.ext', 'action': 'remove'}]),
        installer=installer,
        manifest_editor=editor,
    )
    exit_code = reconciler.sync()

    assert exit_code == 0
    assert installer.uninstall_calls == ['extra.ext']
    assert not cached.exists()
    assert editor.add_calls == []


def test_sync_skips_undeclared_on_skip_decision(tmp_path: Path) -> None:
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions: []\n', encoding='utf-8')
    installer = FakeInstaller()
    editor = FakeManifestEditor()

    reconciler = _make_reconciler(
        manifest_path, tmp_path / 'state.yaml',
        FakeDetector([InstalledExtension(id='extra.ext', version='1.0.0')]),
        FakeResolver({}),
        undeclared_resolver=FakeUndeclaredResolver([{'extension_id': 'extra.ext', 'action': 'skip'}]),
        installer=installer,
        manifest_editor=editor,
    )
    exit_code = reconciler.sync()

    assert exit_code == 0
    assert installer.uninstall_calls == []
    assert editor.add_calls == []


def test_pending_candidates_returns_only_undeclared_items(tmp_path: Path) -> None:
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions: []\n', encoding='utf-8')
    resolver = FakeUndeclaredResolver()

    reconciler = _make_reconciler(
        manifest_path, tmp_path / 'state.yaml',
        FakeDetector([InstalledExtension(id='extra.ext', version='1.0.0')]),
        FakeResolver({}),
        undeclared_resolver=resolver,
    )

    candidates = reconciler.pending_candidates()

    assert [item.id for item in candidates] == ['extra.ext']
    assert resolver.calls == []


def test_apply_decisions_can_be_called_standalone_without_sync_declared(tmp_path: Path) -> None:
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions: []\n', encoding='utf-8')
    editor = FakeManifestEditor()

    reconciler = _make_reconciler(
        manifest_path, tmp_path / 'state.yaml',
        FakeDetector([]),
        FakeResolver({}),
        manifest_editor=editor,
    )

    exit_code = reconciler.apply_decisions([{'extension_id': 'extra.ext', 'action': 'add'}])

    assert exit_code == 0
    assert editor.add_calls == [{'extension_id': 'extra.ext', 'name': None}]


def test_sync_returns_nonzero_on_uninstall_failure(tmp_path: Path) -> None:
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions: []\n', encoding='utf-8')

    reconciler = _make_reconciler(
        manifest_path, tmp_path / 'state.yaml',
        FakeDetector([InstalledExtension(id='extra.ext', version='1.0.0')]),
        FakeResolver({}),
        undeclared_resolver=FakeUndeclaredResolver([{'extension_id': 'extra.ext', 'action': 'uninstall'}]),
        installer=FakeInstaller(exit_code=3),
    )

    assert reconciler.sync() == 3


def test_pending_candidates_includes_cache_orphans(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    cache_dir.mkdir()
    (cache_dir / 'leftover.ext-1.0.0.vsix').touch()
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions: []\n', encoding='utf-8')
    state_path = tmp_path / 'state.yaml'
    state_path.write_text(f'vsix_cache_dir: {cache_dir}\n', encoding='utf-8')

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([]),
        FakeResolver({}),
    )

    candidates = reconciler.pending_candidates()

    assert [(item.id, item.state) for item in candidates] == [('leftover.ext', 'cache_orphan')]


def test_inventory_items_include_correct_and_exclude_outdated(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    cache_dir.mkdir()
    (cache_dir / 'esbenp.prettier-vscode-11.0.0.vsix').touch()
    (cache_dir / 'old.ext-1.0.0.vsix').touch()
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text(
        'extensions:\n  - id: esbenp.prettier-vscode\n  - id: outdated.ext\n',
        encoding='utf-8',
    )
    state_path = tmp_path / 'state.yaml'
    state_path.write_text(f'vsix_cache_dir: {cache_dir}\n', encoding='utf-8')

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([
            InstalledExtension(id='esbenp.prettier-vscode', version='11.0.0'),
            InstalledExtension(id='outdated.ext', version='1.0.0'),
        ]),
        FakeResolver({'esbenp.prettier-vscode': '11.0.0', 'outdated.ext': '2.0.0'}),
    )

    items = reconciler.inventory_items()
    pending = reconciler.pending_candidates()

    assert [(item.id, item.state) for item in items] == [
        ('esbenp.prettier-vscode', 'correct'),
        ('old.ext', 'cache_orphan'),
    ]
    assert [(item.id, item.state) for item in pending] == [('old.ext', 'cache_orphan')]
    assert [(c.package_id, c.current_version, c.latest_version) for c in reconciler.inventory_updates()] == [
        ('esbenp.prettier-vscode', '11.0.0', '11.0.0'),
        ('outdated.ext', '1.0.0', '2.0.0'),
    ]
    assert [c.package_id for c in reconciler.pending_updates()] == ['outdated.ext']


def test_apply_remove_on_cache_orphan_deletes_vsix_without_uninstall(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    cache_dir.mkdir()
    cached = cache_dir / 'leftover.ext-1.0.0.vsix'
    cached.touch()
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions: []\n', encoding='utf-8')
    state_path = tmp_path / 'state.yaml'
    state_path.write_text(f'vsix_cache_dir: {cache_dir}\n', encoding='utf-8')
    installer = FakeInstaller()

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([]),
        FakeResolver({}),
        installer=installer,
    )

    exit_code = reconciler.apply_decisions([{'extension_id': 'leftover.ext', 'action': 'remove'}])

    assert exit_code == 0
    assert installer.uninstall_calls == []
    assert not cached.exists()


def test_sync_declared_prunes_old_vsix_for_declared_extensions(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    cache_dir.mkdir()
    old = cache_dir / 'esbenp.prettier-vscode-10.0.0.vsix'
    keep = cache_dir / 'esbenp.prettier-vscode-11.0.0.vsix'
    old.touch()
    keep.touch()
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions:\n  - id: esbenp.prettier-vscode\n', encoding='utf-8')
    state_path = tmp_path / 'state.yaml'
    state_path.write_text(f'vsix_cache_dir: {cache_dir}\n', encoding='utf-8')

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([InstalledExtension(id='esbenp.prettier-vscode', version='11.0.0')]),
        FakeResolver({'esbenp.prettier-vscode': '11.0.0'}),
    )

    assert reconciler.sync_declared() == 0
    assert not old.exists()
    assert keep.exists()


def test_sync_declared_keeps_older_vsix_when_latest_is_not_cached(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    cache_dir.mkdir()
    old = cache_dir / 'esbenp.prettier-vscode-10.0.0.vsix'
    old.touch()
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions:\n  - id: esbenp.prettier-vscode\n', encoding='utf-8')
    state_path = tmp_path / 'state.yaml'
    state_path.write_text(f'vsix_cache_dir: {cache_dir}\n', encoding='utf-8')

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([InstalledExtension(id='esbenp.prettier-vscode', version='10.0.0')]),
        FakeResolver({'esbenp.prettier-vscode': '11.0.0'}),
    )

    assert reconciler.sync_declared() == 0
    assert old.exists()


def test_apply_remove_on_declared_extension_uninstalls_and_undeclares(tmp_path: Path) -> None:
    cache_dir = tmp_path / 'cache'
    cache_dir.mkdir()
    cached = cache_dir / 'esbenp.prettier-vscode-11.0.0.vsix'
    cached.touch()
    manifest_path = tmp_path / 'extensions.yaml'
    manifest_path.write_text('extensions:\n  - id: esbenp.prettier-vscode\n', encoding='utf-8')
    state_path = tmp_path / 'state.yaml'
    state_path.write_text(f'vsix_cache_dir: {cache_dir}\n', encoding='utf-8')
    installer = FakeInstaller()
    editor = FakeManifestEditor()

    reconciler = _make_reconciler(
        manifest_path, state_path,
        FakeDetector([InstalledExtension(id='esbenp.prettier-vscode', version='11.0.0')]),
        FakeResolver({'esbenp.prettier-vscode': '11.0.0'}),
        installer=installer,
        manifest_editor=editor,
    )

    exit_code = reconciler.apply_decisions(
        [{'extension_id': 'esbenp.prettier-vscode', 'action': 'remove'}]
    )

    assert exit_code == 0
    assert installer.uninstall_calls == ['esbenp.prettier-vscode']
    assert not cached.exists()
    assert editor.remove_calls == ['esbenp.prettier-vscode']
