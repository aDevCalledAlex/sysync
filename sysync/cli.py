from __future__ import annotations

import enum
import json
from pathlib import Path
import sys
import time
from typing import Annotated, Callable, Optional, Protocol
import webbrowser

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import typer
from rich.console import Console

from sysync.action_rules import allowed_extension_actions, allowed_package_actions, allowed_update_actions
from sysync.config_root import load_config_root
from sysync.configure_reconciler import ConfigureReconciler, FileConfigureManifestLoader, ShellCommandExecutor
from sysync.decisions import ApprovedDecisionStore, DecisionStore, default_decisions_path
from sysync.manifest_editing import MachineManifestEditor
from sysync.orchestrator import orchestrate_sync, orchestrate_update
from sysync.package_reconciler import PackageReconciler, PackageStateDetector, ShellPackageManager
from sysync.package_state import default_paths
from sysync.profiles import SetupProfile, detect_default_profile_name, get_profile
from sysync.review import run_apply, run_apply_updates, run_decide, run_review
from sysync.journal import (
    JournalWriter,
    default_journal_path,
    last_run,
    project_runs,
    project_summary,
)
from sysync.status_cache import StatusCacheReader, StatusCacheWriter, default_status_cache_path
from sysync.update_log import UpdateLogWriter, default_update_log_path, now_iso
from sysync.view_snapshot import (
    ViewSnapshotReader,
    default_extension_updates_view_path,
    default_extensions_view_path,
    default_packages_view_path,
    default_updates_view_path,
    patch_packages_view_action,
    patch_updates_view_action,
    patch_updates_view_actions,
    write_packages_view,
    write_raw_view,
    write_updates_view,
)
from sysync.web_undeclared_resolver import (
    UI_ORIGIN,
    WebExtensionUndeclaredResolver,
    WebUndeclaredResolver,
    ensure_ui_server,
    open_review_tab,
    shutdown_ui_server,
)


class Domain(str, enum.Enum):
    packages = 'packages'
    extensions = 'extensions'


class DecideDomain(str, enum.Enum):
    packages = 'packages'
    extensions = 'extensions'
    updates = 'updates'
    extension_updates = 'extension_updates'


class UpdatesTarget(str, enum.Enum):
    packages = 'packages'
    extensions = 'extensions'


class InstallerProtocol(Protocol):
    def install_all(self, *, manifest_path: Path, root: Path) -> list[dict[str, object]]: ...


class EngineProtocol(Protocol):
    def make_reporter(self): ...
    def make_package_reconciler(self, reporter): ...
    def make_config_reconciler(self, reporter): ...
    def make_extension_reconciler(self, reporter): ...


class SyncEngine:
    def __init__(
        self,
        root: Path,
        config_root: Path,
        profile: SetupProfile | None,
        *,
        json_output: bool = False,
        events_output: bool = False,
    ) -> None:
        self._root = root
        self._config_root = config_root
        self._profile = profile
        self._json_output = json_output
        self._events_output = events_output

    def make_package_reconciler(self, reporter):
        paths = default_paths(self._config_root, profile_name=self._profile.name)
        def read_manual_updates():
            import httpx
            from sysync.manual_updates import manual_update_inventory
            with httpx.Client() as client:
                return manual_update_inventory(self._config_root, client)
        return PackageReconciler(
            detector=PackageStateDetector(
                machine_manifest_path=paths.machine_manifest,
                metadata_path=paths.metadata,
                platform=self._profile.platform,
            ),
            manager=ShellPackageManager(platform=self._profile.platform, repo_root=self._root),
            progress=reporter,
            undeclared_resolver=WebUndeclaredResolver(repo_root=self._root),
            manifest_editor=MachineManifestEditor(
                machine_manifest_path=paths.machine_manifest,
                metadata_path=paths.metadata,
            ),
            platform=self._profile.platform,
            manual_update_reader=read_manual_updates if self._profile.platform == 'windows' else None,
        )

    def make_config_reconciler(self, reporter):
        shell = 'pwsh' if self._profile.platform == 'windows' else 'bash'
        return ConfigureReconciler(
            loader=FileConfigureManifestLoader(config_root=self._config_root, profile=self._profile),
            executor=ShellCommandExecutor(repo_root=self._root, shell=shell),
            progress=reporter,
        )

    def make_extension_reconciler(self, reporter):
        from sysync.extension_manifest import ExtensionManifestEditor
        from sysync.extension_reconciler import ExtensionReconciler
        from sysync.extension_state import (
            FallbackVersionResolver,
            FallbackVsixDownloader,
            MarketplaceVersionResolver,
            MarketplaceVsixDownloader,
            OpenVsxVersionResolver,
            OpenVsxVsixDownloader,
            ShellExtensionDetector,
            ShellExtensionInstaller,
        )
        manifest_path = self._config_root / 'extensions.yaml'
        return ExtensionReconciler(
            manifest_path=manifest_path,
            local_state_path=self._config_root / '.local/extensions-state.yaml',
            detector=ShellExtensionDetector(),
            resolver=FallbackVersionResolver([MarketplaceVersionResolver(), OpenVsxVersionResolver()]),
            downloader=FallbackVsixDownloader([MarketplaceVsixDownloader(), OpenVsxVsixDownloader()]),
            installer=ShellExtensionInstaller(),
            undeclared_resolver=WebExtensionUndeclaredResolver(repo_root=self._root),
            manifest_editor=ExtensionManifestEditor(manifest_path),
            progress=reporter,
        )

    def make_reporter(self):
        if self._events_output:
            return _NdjsonReporter()
        if self._json_output:
            return _JsonReporter()
        return _CliReporter()


def repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def sysync_config_root() -> Path:
    return load_config_root(project_root=PROJECT_ROOT)


def install_manifest_path(root: Path) -> Path:
    return root / 'config/bin/commands.yaml'


def ensure_repo_root_on_sys_path(root: Path) -> None:
    root_str = str(root)
    if root_str not in sys.path:
        sys.path.insert(0, root_str)


def ensure_path_install(installer: InstallerProtocol, root: Path) -> list[dict[str, object]]:
    return installer.install_all(manifest_path=install_manifest_path(root), root=root)


class _InstallerAdapter:
    def __init__(self, install_all_fn):
        self._install_all_fn = install_all_fn

    def install_all(self, *, manifest_path: Path, root: Path) -> list[dict[str, object]]:
        return self._install_all_fn(manifest_path=manifest_path, root=root)


def _real_installer() -> InstallerProtocol:
    from config.bin.install import install_all
    return _InstallerAdapter(install_all)


def _resolve_profile(root: Path, profile_name: str | None, *, required: bool) -> SetupProfile | None:
    try:
        name = profile_name or detect_default_profile_name()
        return get_profile(root, name)
    except ValueError as exc:
        if required:
            raise
        Console().print(f'[#94a3b8]No setup profile detected ({exc}); proceeding without a package/configure profile.[/]')
        return None


def _build_reconcilers(engine: EngineProtocol, reporter, *, only: Domain | None) -> dict[str, object]:
    reconcilers: dict[str, object] = {}
    if only != Domain.extensions:
        reconcilers['packages'] = engine.make_package_reconciler(reporter)
        reconcilers['configure'] = engine.make_config_reconciler(reporter)
    if only != Domain.packages:
        reconcilers['extensions'] = engine.make_extension_reconciler(reporter)
    return reconcilers


# --- testable command implementations (typer commands below are thin wrappers) ---


def status_impl(
    *,
    root: Path,
    only: Domain | None,
    installer: InstallerProtocol,
    engine: EngineProtocol,
    status_cache_writer: StatusCacheWriter | None = None,
) -> int:
    install_results = ensure_path_install(installer, root)
    reporter = engine.make_reporter()
    reconcilers = _build_reconcilers(engine, reporter, only=only)
    on_status = None
    if status_cache_writer is not None:
        def on_status(domain_statuses: dict[str, dict[str, object]]) -> None:
            status_cache_writer.write({'generated_at': now_iso(), 'domain_statuses': domain_statuses})
    return orchestrate_sync(
        dry_run=True,
        path_install_results=install_results,
        reconcilers=reconcilers,
        reporter=reporter,
        on_status=on_status,
    )


def update_impl(
    *, dry_run: bool, installer: InstallerProtocol, engine: EngineProtocol, root: Path
) -> int:
    install_results = ensure_path_install(installer, root)
    reporter = engine.make_reporter()
    package_reconciler = engine.make_package_reconciler(reporter)
    return orchestrate_update(
        dry_run=dry_run,
        path_install_results=install_results,
        package_reconciler=package_reconciler,
        reporter=reporter,
    )


def review_impl(*, root: Path, only: Domain | None, engine: EngineProtocol, store: DecisionStore) -> None:
    reporter = engine.make_reporter()
    package_reconciler = engine.make_package_reconciler(reporter) if only != Domain.extensions else None
    extension_reconciler = engine.make_extension_reconciler(reporter) if only != Domain.packages else None
    only_value = only.value if only is not None else None
    run_review(
        package_reconciler=package_reconciler,
        extension_reconciler=extension_reconciler,
        package_resolver=WebUndeclaredResolver(repo_root=root),
        extension_resolver=WebExtensionUndeclaredResolver(repo_root=root),
        store=store,
        ensure_ui_server=lambda: ensure_ui_server(root),
        open_review_tab=open_review_tab,
        shutdown_ui_server=shutdown_ui_server,
        only=only_value,
    )


def apply_impl(
    *,
    root: Path,
    only: Domain | None,
    installer: InstallerProtocol,
    engine: EngineProtocol,
    store: DecisionStore,
    include_configure_tasks: frozenset[str] = frozenset(),
    skip_sudo: bool = False,
    journal: JournalWriter | None = None,
) -> int:
    if not isinstance(store, ApprovedDecisionStore):
        ensure_path_install(installer, root)
    reporter = engine.make_reporter()
    package_reconciler = engine.make_package_reconciler(reporter) if only != Domain.extensions else None
    config_reconciler = engine.make_config_reconciler(reporter) if only != Domain.extensions else None
    extension_reconciler = engine.make_extension_reconciler(reporter) if only != Domain.packages else None
    only_value = only.value if only is not None else None

    if isinstance(reporter, _NdjsonReporter):
        # `--events` is only ever invoked by sysync-ui's own /api/apply/stream, which is
        # itself the browser UI -- there is no live CLI process for an old-style browser
        # review handshake to unblock, so falling into review_impl's blocking wait here
        # would hang forever with zero feedback. Report it and stop instead.
        def review_if_empty() -> None:
            reporter.on_phase('no staged decisions -- nothing to apply')
    else:
        def review_if_empty() -> None:
            review_impl(root=root, only=only, engine=engine, store=store)

    return run_apply(
        package_reconciler=package_reconciler,
        extension_reconciler=extension_reconciler,
        configure_reconciler=config_reconciler,
        store=store,
        review_if_empty=review_if_empty,
        only=only_value,
        include_configure_tasks=include_configure_tasks,
        skip_sudo=skip_sudo,
        on_phase=reporter.on_phase,
        journal=journal,
    )


def _refresh_drift_view_snapshots(
    *,
    engine: EngineProtocol,
    reporter: object,
    store: DecisionStore,
    config_root: Path,
    profile_name: str | None,
    only: Domain | None,
    journal: JournalWriter | None = None,
) -> None:
    """Replace post-apply UI caches with freshly detected inventory.

    Apply mutates machine/manifest state, so the pre-apply snapshot is no longer a valid
    fallback. Recompute before reporting the apply run as done; a later page load can then
    paint the actual post-apply state immediately instead of briefly resurrecting drift.
    """
    from sysync.undeclared_resolver import descriptor_label

    if only != Domain.extensions:
        if profile_name is None:
            raise ValueError('profile_name is required when refreshing the package view')
        reconciler = engine.make_package_reconciler(reporter)
        candidates, known_ids = reconciler.inventory_candidates_with_known_ids()
        items = [
            {
                **candidate.to_dict(),
                'manifest_label': descriptor_label(candidate.manifest),
                'detected_label': descriptor_label(candidate.detected),
            }
            for candidate in candidates
        ]
        write_packages_view(
            path=default_packages_view_path(config_root),
            candidates=items,
            package_decisions=store.load().get('packages', []),
            profile=profile_name,
            known_ids=known_ids,
            source='apply-refresh',
            journal=journal,
        )

    if only != Domain.packages:
        reconciler = engine.make_extension_reconciler(reporter)
        items = [
            {
                'id': item.id,
                'name': item.name,
                'state': item.state,
                'manifest_present': item.manifest_present,
                'installed_version': item.installed_version,
                'cache_present': item.cache_present,
                'description': item.description,
                'reason': item.reason,
                'doc_url': item.doc_url,
                'changelog_url': item.changelog_url,
            }
            for item in reconciler.inventory_items()
        ]
        write_raw_view(
            path=default_extensions_view_path(config_root),
            domain='extensions',
            candidates=items,
            source='apply-refresh',
            journal=journal,
        )


def _refresh_update_view_snapshot(
    *,
    engine: EngineProtocol,
    reporter: object,
    store: DecisionStore,
    config_root: Path,
    profile_name: str | None,
    domain: str,
    journal: JournalWriter | None = None,
) -> None:
    """Replace the affected version snapshot with post-update inventory."""
    if domain == 'extensions':
        candidates = engine.make_extension_reconciler(reporter).inventory_updates()
        write_raw_view(
            path=default_extension_updates_view_path(config_root),
            domain='extension_updates',
            candidates=[candidate.to_dict() for candidate in candidates],
            source='apply-updates-refresh',
            journal=journal,
        )
        return

    if profile_name is None:
        raise ValueError('profile_name is required when refreshing the package updates view')
    candidates = engine.make_package_reconciler(reporter).inventory_updates()
    write_updates_view(
        path=default_updates_view_path(config_root),
        candidates=[candidate.to_dict() for candidate in candidates],
        update_decisions=store.load().get('updates', []),
        source='apply-updates-refresh',
        profile=profile_name,
        journal=journal,
    )


def apply_updates_impl(
    *,
    root: Path,
    installer: InstallerProtocol,
    engine: EngineProtocol,
    store: DecisionStore,
    log_writer: UpdateLogWriter | None = None,
    include_manual_ids: frozenset[str] = frozenset(),
    journal: JournalWriter | None = None,
    domain: str = 'packages',
) -> int:
    ensure_path_install(installer, root)
    reporter = engine.make_reporter()
    if domain == 'extensions':
        return run_apply_updates(
            extension_reconciler=engine.make_extension_reconciler(reporter),
            store=store,
            domain='extensions',
            on_phase=reporter.on_phase,
            log_writer=log_writer,
            include_manual_ids=include_manual_ids,
            journal=journal,
        )
    return run_apply_updates(
        package_reconciler=engine.make_package_reconciler(reporter),
        store=store,
        domain='packages',
        on_phase=reporter.on_phase,
        log_writer=log_writer,
        include_manual_ids=include_manual_ids,
        journal=journal,
    )


def decide_impl(
    *,
    domain: DecideDomain,
    item_id: str,
    action: str,
    owner_id: str | None,
    manifest_source: str | None,
    engine: EngineProtocol,
    store: DecisionStore,
    state: str | None = None,
    journal: JournalWriter | None = None,
) -> None:
    reporter = engine.make_reporter()
    try:
        if domain == DecideDomain.packages:
            reconciler = engine.make_package_reconciler(reporter)
            decision = run_decide(
                domain='packages',
                item_id=item_id,
                action=action,
                owner_id=owner_id,
                manifest_source=manifest_source,
                candidates=reconciler.inventory_candidates_with_known_ids()[0],
                id_getter=lambda c: c.package_id,
                state_getter=lambda c: c.state,
                allowed_actions=allowed_package_actions,
                store=store,
                state=state,
            )
        elif domain == DecideDomain.updates:
            reconciler = engine.make_package_reconciler(reporter)
            decision = run_decide(
                domain='updates',
                item_id=item_id,
                action=action,
                owner_id=owner_id,
                manifest_source=manifest_source,
                candidates=reconciler.inventory_updates(),
                id_getter=lambda c: c.package_id,
                state_getter=lambda c: None,
                allowed_actions=allowed_update_actions,
                store=store,
                state=state,
            )
        elif domain == DecideDomain.extension_updates:
            reconciler = engine.make_extension_reconciler(reporter)
            decision = run_decide(
                domain='extension_updates',
                item_id=item_id,
                action=action,
                owner_id=owner_id,
                manifest_source=manifest_source,
                candidates=reconciler.inventory_updates(),
                id_getter=lambda c: c.package_id,
                state_getter=lambda c: None,
                allowed_actions=allowed_update_actions,
                store=store,
                state=state,
            )
        else:
            reconciler = engine.make_extension_reconciler(reporter)
            decision = run_decide(
                domain='extensions',
                item_id=item_id,
                action=action,
                owner_id=owner_id,
                manifest_source=manifest_source,
                candidates=reconciler.inventory_items(),
                id_getter=lambda c: c.id,
                state_getter=lambda c: c.state,
                allowed_actions=allowed_extension_actions,
                store=store,
                state=state,
            )
        if journal is not None:
            journal.append(
                {
                    'event': 'decision',
                    'kind': 'decide',
                    'domain': domain.value,
                    'item_id': item_id,
                    'action': action,
                    **{key: value for key, value in decision.items() if key not in {'action'}},
                }
            )
    except Exception as exc:
        if journal is not None:
            journal.append_exception(
                exc,
                kind='decide',
                source='decide',
                extra={'domain': domain.value, 'item_id': item_id, 'action': action},
            )
        raise


# --- typer app ---

app = typer.Typer(
    name='sysync',
    help='Converge repo-managed machine packages and configuration for a setup profile.',
)

ProfileOption = Annotated[
    Optional[str],
    typer.Option('--profile', help='Profile name. Defaults from the current OS when one can be inferred.'),
]
OnlyOption = Annotated[Optional[Domain], typer.Option('--only', help='Limit to one domain.')]


@app.callback(invoke_without_command=True)
def guided(ctx: typer.Context) -> None:
    """With no subcommand: start (or reuse) the sysync-ui web server and hand off to it
    entirely -- print the link once ready, then nothing else. Use a subcommand
    (status/review/apply/decide/update) for scripted/headless usage."""
    if ctx.invoked_subcommand is not None:
        return
    root = repo_root()
    ensure_repo_root_on_sys_path(root)
    console = Console()
    console.print('[bold #7dd3fc]sysync[/] starting web ui...')
    ensure_ui_server(root)
    console.print(f'[bold #22c55e]ready[/] -- open [bold]{UI_ORIGIN}[/] to continue. Waiting here until you stop it (ctrl+c).')
    webbrowser.open(UI_ORIGIN)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass


@app.command()
def status(
    profile: ProfileOption = None,
    json_output: Annotated[bool, typer.Option('--json')] = False,
    only: OnlyOption = None,
    cached: Annotated[
        bool, typer.Option('--cached', help='Print the last cached status instead of running a fresh scan.')
    ] = False,
) -> None:
    """Show current drift without applying anything."""
    root = repo_root()
    ensure_repo_root_on_sys_path(root)
    config_root = sysync_config_root()
    if cached:
        raise typer.Exit(_print_cached_status(config_root, only=only, json_output=json_output))
    sync_profile = _resolve_profile(config_root, profile, required=only != Domain.extensions)
    engine = SyncEngine(root, config_root, sync_profile, json_output=json_output)
    status_cache_writer = StatusCacheWriter(path=default_status_cache_path(config_root))
    exit_code = status_impl(
        root=root, only=only, installer=_real_installer(), engine=engine, status_cache_writer=status_cache_writer
    )
    raise typer.Exit(exit_code)


def _select_cached_domains(domain_statuses: dict[str, object], only: Domain | None) -> dict[str, object]:
    if only == Domain.extensions:
        keys = {'extensions'}
    elif only == Domain.packages:
        keys = {'packages', 'configure'}
    else:
        keys = set(domain_statuses.keys())
    return {key: value for key, value in domain_statuses.items() if key in keys}


def _print_cached_status(config_root: Path, *, only: Domain | None, json_output: bool) -> int:
    cache = StatusCacheReader(path=default_status_cache_path(config_root)).read()
    if cache is None:
        Console().print('[#ef4444]No cached status yet[/] -- run `sysync status` once first.')
        return 1
    domain_statuses = _select_cached_domains(cache.get('domain_statuses', {}), only)
    generated_at = cache.get('generated_at')
    if json_output:
        print(
            json.dumps(
                {'dry_run': True, 'mode': 'sync', 'cached': True, 'cached_at': generated_at, 'initial': domain_statuses},
                default=str,
            )
        )
    else:
        Console().print(f'[#94a3b8]cached status from {generated_at}[/]')
        _CliReporter().initial_status(domain_statuses=domain_statuses)
    return 1 if any(bool(status.get('has_drift')) for status in domain_statuses.values()) else 0


@app.command()
def update(profile: ProfileOption = None, dry_run: Annotated[bool, typer.Option('--dry-run')] = False) -> None:
    """Update already-installed managed packages without running config tasks or reviewing drift."""
    root = repo_root()
    ensure_repo_root_on_sys_path(root)
    config_root = sysync_config_root()
    sync_profile = _resolve_profile(config_root, profile, required=True)
    engine = SyncEngine(root, config_root, sync_profile)
    exit_code = update_impl(dry_run=dry_run, installer=_real_installer(), engine=engine, root=root)
    raise typer.Exit(exit_code)


@app.command()
def review(profile: ProfileOption = None, only: OnlyOption = None) -> None:
    """Open the sysync-ui browser review session and persist decisions without applying them."""
    root = repo_root()
    ensure_repo_root_on_sys_path(root)
    config_root = sysync_config_root()
    sync_profile = _resolve_profile(config_root, profile, required=only != Domain.extensions)
    engine = SyncEngine(root, config_root, sync_profile)
    store = DecisionStore(path=default_decisions_path(config_root))
    review_impl(root=root, only=only, engine=engine, store=store)


@app.command()
def apply(
    profile: ProfileOption = None,
    only: OnlyOption = None,
    include: Annotated[
        Optional[list[str]],
        typer.Option(
            '--include',
            help='Configure task name(s) marked auto_apply: false to run anyway (e.g. --include dockutil).',
        ),
    ] = None,
    skip_sudo: Annotated[
        bool,
        typer.Option(
            '--skip-sudo',
            help='Skip any configure task whose commands require sudo, reporting each one instead of prompting/hanging.',
        ),
    ] = False,
    events: Annotated[
        bool,
        typer.Option(
            '--events',
            help='Print one JSON event per line as actions start/succeed/fail, for a live-progress caller to stream.',
        ),
    ] = False,
    approved_plan: Annotated[Optional[Path], typer.Option('--approved-plan', help='Frozen browser-approved drift decisions.')] = None,
) -> None:
    """Apply previously-reviewed decisions (running review first if none are pending)."""
    root = repo_root()
    ensure_repo_root_on_sys_path(root)
    config_root = sysync_config_root()
    sync_profile = _resolve_profile(config_root, profile, required=only != Domain.extensions)
    if approved_plan and only is None:
        raise typer.BadParameter('An approved drift plan must select one domain')
    engine = SyncEngine(root, config_root, sync_profile, events_output=events)
    store = (ApprovedDecisionStore(default_decisions_path(config_root), approved_plan)
             if approved_plan else DecisionStore(path=default_decisions_path(config_root)))
    journal = JournalWriter(path=default_journal_path(config_root))
    exit_code = apply_impl(
        root=root,
        only=only,
        installer=_real_installer(),
        engine=engine,
        store=store,
        include_configure_tasks=frozenset(include or ()),
        skip_sudo=skip_sudo,
        journal=journal,
    )
    if exit_code == 0:
        reporter = engine.make_reporter()
        reporter.on_phase('refreshing cached inventory')
        try:
            _refresh_drift_view_snapshots(
                engine=engine,
                reporter=reporter,
                store=store,
                config_root=config_root,
                profile_name=sync_profile.name if sync_profile is not None else None,
                only=only,
                journal=journal,
            )
        except Exception as exc:
            if only != Domain.extensions:
                default_packages_view_path(config_root).unlink(missing_ok=True)
            if only != Domain.packages:
                default_extensions_view_path(config_root).unlink(missing_ok=True)
            journal.append_exception(exc, kind='apply', source='refresh_drift_view_snapshots')
            message = f'Applied successfully, but refreshing the inventory cache failed: {exc}'
            if events:
                print(json.dumps({'event': 'error', 'message': message}))
            else:
                Console().print(f'[#f59e0b]{message}[/]')
    raise typer.Exit(exit_code)


@app.command(name='apply-updates')
def apply_updates(
    profile: ProfileOption = None,
    domain: Annotated[
        UpdatesTarget,
        typer.Option('--domain', help='packages (machine) or extensions (IDE marketplace).'),
    ] = UpdatesTarget.packages,
    include: Annotated[
        Optional[list[str]],
        typer.Option(
            '--include',
            help='Package id(s) flagged requires_manual_update to include anyway this run '
            '(e.g. --include displaylink). Opens a real GUI installer and waits for you to '
            'finish it; only meaningful for a human at the machine, not headless/agent use.',
        ),
    ] = None,
    events: Annotated[
        bool,
        typer.Option(
            '--events',
            help='Print one JSON event per line as actions start/succeed/fail, for a live-progress caller to stream.',
        ),
    ] = False,
) -> None:
    """Apply staged updates (default: every currently-outdated item, minus any
    explicitly skipped via `sysync decide`). For packages, rows flagged
    requires_manual_update are always skipped unless explicitly included."""
    root = repo_root()
    ensure_repo_root_on_sys_path(root)
    config_root = sysync_config_root()
    sync_profile = _resolve_profile(config_root, profile, required=domain != UpdatesTarget.extensions)
    engine = SyncEngine(root, config_root, sync_profile, events_output=events)
    store = DecisionStore(path=default_decisions_path(config_root))
    log_writer = UpdateLogWriter(path=default_update_log_path(config_root))
    journal = JournalWriter(path=default_journal_path(config_root))
    exit_code = apply_updates_impl(
        root=root,
        installer=_real_installer(),
        engine=engine,
        store=store,
        log_writer=log_writer,
        include_manual_ids=frozenset(include or ()),
        journal=journal,
        domain=domain.value,
    )
    if exit_code == 0:
        reporter = engine.make_reporter()
        reporter.on_phase('refreshing cached versions')
        try:
            _refresh_update_view_snapshot(
                engine=engine,
                reporter=reporter,
                store=store,
                config_root=config_root,
                profile_name=sync_profile.name if sync_profile is not None else None,
                domain=domain.value,
                journal=journal,
            )
        except Exception as exc:
            stale_path = (
                default_extension_updates_view_path(config_root)
                if domain == UpdatesTarget.extensions
                else default_updates_view_path(config_root)
            )
            stale_path.unlink(missing_ok=True)
            journal.append_exception(exc, kind='apply-updates', source='refresh_update_view_snapshot')
            message = f'Updates applied successfully, but refreshing the version cache failed: {exc}'
            if events:
                print(json.dumps({'event': 'error', 'message': message}))
            else:
                Console().print(f'[#f59e0b]{message}[/]')
    raise typer.Exit(exit_code)


@app.command(name='updates-log')
def updates_log(
    json_output: Annotated[bool, typer.Option('--json')] = False,
    limit: Annotated[
        Optional[int], typer.Option('--limit', help='Only show the most recent N entries.')
    ] = None,
) -> None:
    """Durable, append-only record of every package update sysync has ever attempted --
    one entry per package per `apply-updates` run, with its from/to version and outcome.
    Not a rollback tool itself, but the record a rollback or bisect would read from."""
    config_root = sysync_config_root()
    entries = UpdateLogWriter(path=default_update_log_path(config_root)).read_all()
    if limit is not None:
        entries = entries[-limit:]
    if json_output:
        print(json.dumps(entries))
    else:
        Console().print(entries)


@app.command()
def journal(
    json_output: Annotated[bool, typer.Option('--json')] = False,
    limit: Annotated[Optional[int], typer.Option('--limit', help='Only show the most recent N events.')] = None,
    kind: Annotated[Optional[str], typer.Option('--kind', help='Filter to apply, apply-updates, or decide.')] = None,
) -> None:
    """Raw append-only journal: every decide/apply/apply-updates/error event, including failures and stderr."""
    config_root = sysync_config_root()
    events = JournalWriter(path=default_journal_path(config_root)).read_all()
    if kind is not None:
        events = [event for event in events if event.get('kind') == kind]
    if limit is not None:
        events = events[-limit:]
    if json_output:
        print(json.dumps(events))
    else:
        Console().print(events)


@app.command()
def runs(
    json_output: Annotated[bool, typer.Option('--json')] = False,
    last: Annotated[bool, typer.Option('--last', help='Only the most recent run.')] = False,
    kind: Annotated[Optional[str], typer.Option('--kind', help='Filter to apply or apply-updates.')] = None,
    limit: Annotated[Optional[int], typer.Option('--limit', help='Only show the most recent N runs.')] = None,
) -> None:
    """Projected journal runs: start/finish, exit code, and each action outcome (with error text)."""
    config_root = sysync_config_root()
    events = JournalWriter(path=default_journal_path(config_root)).read_all()
    if last:
        payload: object = last_run(events, kind=kind)
    else:
        projected = project_runs(events, kind=kind)
        payload = projected[-limit:] if limit is not None else projected
    if json_output:
        print(json.dumps(payload))
    else:
        Console().print(payload)


@app.command()
def summary(json_output: Annotated[bool, typer.Option('--json')] = False) -> None:
    """Agent exception report: drifted items, staged decisions, latest screen views,
    recent journaled errors, and the last journaled run. Uses cached/persisted state only (no live rescan)."""
    config_root = sysync_config_root()
    cache = StatusCacheReader(path=default_status_cache_path(config_root)).read()
    decisions = DecisionStore(path=default_decisions_path(config_root)).load()
    events = JournalWriter(path=default_journal_path(config_root)).read_all()
    updates_view = ViewSnapshotReader(path=default_updates_view_path(config_root)).read()
    packages_view = ViewSnapshotReader(path=default_packages_view_path(config_root)).read()
    payload = project_summary(
        cache=cache,
        decisions=decisions,
        events=events,
        updates_view=updates_view,
        packages_view=packages_view,
    )
    if json_output:
        print(json.dumps(payload))
    else:
        Console().print(payload)


@app.command()
def view(
    domain: Annotated[
        str,
        typer.Option(
            '--domain',
            help='Which screen snapshot to read: updates | packages | extensions | extension_updates.',
        ),
    ] = 'updates',
    json_output: Annotated[bool, typer.Option('--json')] = False,
    profile: ProfileOption = None,
) -> None:
    """Read the latest UI-shaped snapshot for a screen without recomputing. Written when
    that screen's compute finishes and patched on each decide."""
    config_root = sysync_config_root()
    if domain == 'updates':
        path = default_updates_view_path(config_root)
        label = 'updates'
    elif domain == 'packages':
        path = default_packages_view_path(config_root)
        label = 'packages'
    elif domain == 'extensions':
        path = default_extensions_view_path(config_root)
        label = 'extensions'
    elif domain == 'extension_updates':
        path = default_extension_updates_view_path(config_root)
        label = 'extension updates'
    else:
        raise typer.BadParameter(
            f'Unsupported view domain "{domain}"; use "updates", "packages", "extensions", or "extension_updates"'
        )
    payload = ViewSnapshotReader(path=path).read()
    if payload is not None and domain in {'updates', 'packages'}:
        sync_profile = _resolve_profile(config_root, profile, required=True)
        if payload.get('profile') != sync_profile.name:
            payload = None
    if payload is None:
        Console().print(
            f'[#ef4444]No {label} view yet[/] -- open the matching UI screen '
            f'(or run `sysync {"updates" if domain == "updates" else "candidates --domain packages"}`) once first.'
        )
        raise typer.Exit(1)
    if json_output:
        print(json.dumps(payload))
    else:
        Console().print(payload)


@app.command()
def decide(
    domain: Annotated[DecideDomain, typer.Option('--domain', help='Which domain the id belongs to.')],
    item_id: Annotated[str, typer.Option('--id', help='The package_id or extension_id to decide on.')],
    action: Annotated[str, typer.Option('--action', help='Action to record for this item.')],
    owner_id: Annotated[Optional[str], typer.Option('--owner-id', help='Owner package id, only used with action=pick.')] = None,
    manifest_source: Annotated[
        Optional[str],
        typer.Option(
            '--source',
            help='Override the manifest source for declare/redeclare (e.g. brew, cask, mas, manual), regardless of how the package is currently detected.',
        ),
    ] = None,
    state: Annotated[
        Optional[str],
        typer.Option('--state', help='Disambiguate when the same id has multiple pending rows in different states.'),
    ] = None,
    profile: ProfileOption = None,
) -> None:
    """Headlessly record one decision (no server/browser) for a later `sysync apply`/`sysync apply-updates`."""
    root = repo_root()
    ensure_repo_root_on_sys_path(root)
    config_root = sysync_config_root()
    sync_profile = _resolve_profile(
        config_root, profile, required=domain not in {DecideDomain.extensions, DecideDomain.extension_updates}
    )
    engine = SyncEngine(root, config_root, sync_profile)
    store = DecisionStore(path=default_decisions_path(config_root))
    journal = JournalWriter(path=default_journal_path(config_root))
    try:
        decide_impl(
            domain=domain,
            item_id=item_id,
            action=action,
            state=state,
            owner_id=owner_id,
            manifest_source=manifest_source,
            engine=engine,
            store=store,
            journal=journal,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    if domain == DecideDomain.updates:
        patch_updates_view_action(
            path=default_updates_view_path(config_root),
            package_id=item_id,
            action=action,
            source='decide',
            journal=journal,
        )
    elif domain == DecideDomain.packages:
        patch_packages_view_action(
            path=default_packages_view_path(config_root),
            package_id=item_id,
            action=action,
            state=state,
            owner_id=owner_id,
            source='decide',
            journal=journal,
        )
    Console().print(f'[#22c55e]recorded[/] {domain.value} decision for [bold]{item_id}[/]: {action}')


@app.command()
def decisions(json_output: Annotated[bool, typer.Option('--json')] = False) -> None:
    """Print currently staged (not yet applied) decisions for both domains."""
    config_root = sysync_config_root()
    store = DecisionStore(path=default_decisions_path(config_root))
    payload = store.load()
    if json_output:
        print(json.dumps(payload))
        return
    Console().print(payload)


@app.command()
def candidates(
    domain: Annotated[Domain, typer.Option('--domain', help='Which domain to fetch pending (drift) candidates for.')],
    json_output: Annotated[bool, typer.Option('--json')] = False,
    events: Annotated[
        bool,
        typer.Option('--events', help='Print one JSON line per source checked, then a final candidates line.'),
    ] = False,
    include_all: Annotated[
        bool,
        typer.Option('--all', help='Include correctly managed rows, not only drift.'),
    ] = False,
    profile: ProfileOption = None,
) -> None:
    """Read-only: freshly computed (no caching) list of pending drift candidates for a domain."""
    from sysync.undeclared_resolver import descriptor_label
    from sysync.scan_progress import planned_discovery_scan_steps

    root = repo_root()
    ensure_repo_root_on_sys_path(root)
    config_root = sysync_config_root()
    sync_profile = _resolve_profile(config_root, profile, required=domain == Domain.packages)
    engine = SyncEngine(root, config_root, sync_profile)
    reporter = engine.make_reporter()

    payload: list[dict[str, object]] | dict[str, object]
    if domain == Domain.packages:
        reconciler = engine.make_package_reconciler(reporter)
        on_source_checked = None
        if events:
            print(
                json.dumps(
                    {
                        'event': 'sources',
                        'items': planned_discovery_scan_steps(platform=sync_profile.platform),
                    }
                )
            )

            def on_source_checked(source: str) -> None:
                print(json.dumps({'event': 'source_checked', 'source': source}))

        package_candidates, known_ids = (
            reconciler.inventory_candidates_with_known_ids(on_source_checked=on_source_checked)
            if include_all
            else reconciler.pending_candidates_with_known_ids(on_source_checked=on_source_checked)
        )
        items = [
            {
                **candidate.to_dict(),
                'manifest_label': descriptor_label(candidate.manifest),
                'detected_label': descriptor_label(candidate.detected),
            }
            for candidate in package_candidates
        ]
        # known_ids piggybacks on this same detection pass -- e.g. for an owner-picker
        # autocomplete -- so a caller never needs a second, separate full re-scan (like
        # `sysync status`, which is much slower since it also resolves extension versions).
        payload = {'items': items, 'known_ids': known_ids}
        store = DecisionStore(path=default_decisions_path(config_root))
        journal = JournalWriter(path=default_journal_path(config_root))
        write_packages_view(
            path=default_packages_view_path(config_root),
            candidates=items,
            package_decisions=store.load().get('packages', []),
            profile=sync_profile.name,
            known_ids=known_ids,
            source='candidates',
            journal=journal,
        )
    else:
        if events:
            print(json.dumps({'event': 'sources', 'items': [{'id': 'cursor', 'label': 'cursor · installed'}]}))
            print(json.dumps({'event': 'source_checked', 'source': 'cursor'}))
        extension_reconciler = engine.make_extension_reconciler(reporter)
        extension_candidates = (
            extension_reconciler.inventory_items() if include_all else extension_reconciler.pending_candidates()
        )
        payload = [
            {
                'id': item.id,
                'name': item.name,
                'state': item.state,
                'manifest_present': item.manifest_present,
                'installed_version': item.installed_version,
                'cache_present': item.cache_present,
                'description': item.description,
                'reason': item.reason,
                'doc_url': item.doc_url,
                'changelog_url': item.changelog_url,
            }
            for item in extension_candidates
        ]
        write_raw_view(
            path=default_extensions_view_path(config_root),
            domain='extensions',
            candidates=payload,
            source='candidates',
            journal=JournalWriter(path=default_journal_path(config_root)),
        )

    if events:
        body = payload if isinstance(payload, dict) else {'items': payload}
        print(json.dumps({'event': 'candidates', **body}))
    elif json_output:
        print(json.dumps(payload))
    else:
        Console().print(payload)


@app.command(name='manual-updates')
def manual_updates(json_output: Annotated[bool, typer.Option('--json')] = False) -> None:
    """Read-only Windows manual-app checks, including unknown and owner-managed apps."""
    import httpx
    from sysync.manual_updates import manual_update_inventory

    if sys.platform != 'win32':
        raise typer.BadParameter('manual-updates currently supports Windows only')
    with httpx.Client() as client:
        rows = manual_update_inventory(sysync_config_root(), client)
    if json_output:
        print(json.dumps(rows))
    else:
        Console().print(rows)


@app.command(name='manual-update')
def manual_update(
    package_id: Annotated[str, typer.Option('--id')],
    directory: Annotated[Path, typer.Option('--installer-directory', help='Directory for the verified installer download.')],
    approve: Annotated[bool, typer.Option('--approve', help='Approve this selected interactive update initiation.')] = False,
) -> None:
    """Print a fresh selected update plan; --approve downloads/verifies/starts its installer."""
    import httpx
    from sysync.manual_updates import manual_update_inventory
    from sysync.vendor_releases import VendorReleaseCheck
    from sysync.vendor_initiation import initiate_vendor_update

    if sys.platform != 'win32':
        raise typer.BadParameter('manual-update supports Windows only')
    with httpx.Client() as client:
        rows = manual_update_inventory(sysync_config_root(), client)
        row = next((row for row in rows if row['package_id'] == package_id), None)
        if row is None or not row['initiation_supported']:
            raise typer.BadParameter('No verified update initiation available for this installed manual package')
        if not approve:
            print(json.dumps({**row, 'approval_required': True}))
            return
        check = VendorReleaseCheck(**{key: row[key] for key in VendorReleaseCheck.__dataclass_fields__})
        print(json.dumps(initiate_vendor_update(check, directory, client, approved=True)))


@app.command(name='manual-updater')
def manual_updater(
    package_id: Annotated[str, typer.Option('--id')],
    approve: Annotated[bool, typer.Option('--approve', help='Approve opening the native vendor client, which may self-update.')] = False,
) -> None:
    """Show selected native client handoff; explicit --approve verifies signature and opens it."""
    from sysync.native_updaters import native_updater, launch_native_updater
    from sysync.package_state import load_package_metadata, load_machine_manifest
    if sys.platform != 'win32':
        raise typer.BadParameter('manual-updater supports Windows only')
    metadata = load_package_metadata(sysync_config_root() / 'package_metadata.yaml')
    desired = load_machine_manifest(sysync_config_root() / 'config/windows/programs.yaml', metadata, platform='windows')
    package = desired.get(package_id)
    client = native_updater(package_id)
    if package is None or package.source != 'manual' or 'windows' in metadata[package_id].inventory_only_on or client is None or not client[0].is_file():
        raise typer.BadParameter('No native client handoff available for this declared standalone manual app')
    if not approve:
        print(json.dumps({'package_id': package_id, 'client': str(client[0]), 'approval_required': True, 'status': 'handoff_plan'}))
        return
    print(json.dumps(launch_native_updater(package_id, approved=True)))


@app.command(name='nvidia-updater')
def nvidia_updater(
    approve: Annotated[bool, typer.Option('--approve', help='Open NVIDIA App or the official driver download page.')] = False,
) -> None:
    """Inspect the declared driver; hand off installation/update to NVIDIA."""
    import webbrowser
    from sysync.native_updaters import native_updater, launch_native_updater
    from sysync.sources.nvidia import DRIVER_ID, DRIVER_URL, NvidiaSource
    from sysync.package_state import CommandRunner, load_machine_manifest, load_package_metadata
    if sys.platform != 'win32':
        raise typer.BadParameter('nvidia-updater supports Windows only')
    metadata = load_package_metadata(sysync_config_root() / 'package_metadata.yaml')
    desired = load_machine_manifest(sysync_config_root() / 'config/windows/programs.yaml', metadata, platform='windows')
    package = desired.get(DRIVER_ID)
    if package is None or package.source != 'nvidia' or package.skip_reason:
        raise typer.BadParameter('Declare nvidia: [nvidia-graphics-driver] before using this handoff')
    records = NvidiaSource().discover(CommandRunner(), platform='windows')
    client = native_updater(DRIVER_ID)
    installed_client = client is not None and client[0].is_file()
    instructions = 'Drivers → Check for updates → Download → Express installation; restart if requested, then rescan.'
    payload = {'package_id': DRIVER_ID, 'source': 'nvidia', 'installed': records,
               'latest_version': None, 'update_status': 'unknown', 'instructions': instructions}
    if not approve:
        print(json.dumps({**payload, 'status': 'handoff_plan', 'approval_required': True,
                          'target': str(client[0]) if installed_client else DRIVER_URL}))
        return
    if installed_client:
        result = launch_native_updater(DRIVER_ID, approved=True)
    else:
        if not webbrowser.open(DRIVER_URL):
            raise typer.BadParameter('Could not open the official NVIDIA driver download page')
        result = {'status': 'download_page_opened', 'reason': 'Select the hardware and driver channel; installation is not implied.'}
        payload['instructions'] = 'Select your GPU and Windows version on the official page, install the driver, then rescan.'
    print(json.dumps({**payload, **result}))


@app.command()
def updates(
    json_output: Annotated[bool, typer.Option('--json')] = False,
    events: Annotated[
        bool,
        typer.Option('--events', help='Print one JSON line per source checked, then a final candidates line.'),
    ] = False,
    domain: Annotated[
        UpdatesTarget,
        typer.Option('--domain', help='packages (machine) or extensions (IDE marketplace).'),
    ] = UpdatesTarget.packages,
    include_all: Annotated[
        bool,
        typer.Option('--all', help='Include already-current rows, not only out-of-date.'),
    ] = False,
    profile: ProfileOption = None,
) -> None:
    """Read-only: freshly computed (no caching) list of items with a real update
    available -- same detection `sysync apply-updates` uses."""
    from sysync.scan_progress import planned_extension_update_scan_steps, planned_update_scan_steps

    root = repo_root()
    ensure_repo_root_on_sys_path(root)
    config_root = sysync_config_root()
    sync_profile = _resolve_profile(config_root, profile, required=domain != UpdatesTarget.extensions)
    engine = SyncEngine(root, config_root, sync_profile)
    reporter = engine.make_reporter()

    on_source_checked = None
    if domain == UpdatesTarget.extensions:
        if events:
            print(json.dumps({'event': 'sources', 'items': planned_extension_update_scan_steps()}))
            print(json.dumps({'event': 'source_checked', 'source': 'marketplace'}))
        reconciler = engine.make_extension_reconciler(reporter)
        candidates_list = reconciler.inventory_updates() if include_all else reconciler.pending_updates()
        payload = [candidate.to_dict() for candidate in candidates_list]
        write_raw_view(
            path=default_extension_updates_view_path(config_root),
            domain='extension_updates',
            candidates=payload,
            source='updates',
            journal=JournalWriter(path=default_journal_path(config_root)),
        )
    else:
        reconciler = engine.make_package_reconciler(reporter)
        if events:
            print(
                json.dumps(
                    {
                        'event': 'sources',
                        'items': planned_update_scan_steps(platform=sync_profile.platform),
                    }
                )
            )

            def on_source_checked(source: str) -> None:
                print(json.dumps({'event': 'source_checked', 'source': source}))

        candidates_list = (
            reconciler.inventory_updates(on_source_checked=on_source_checked)
            if include_all
            else reconciler.pending_updates(on_source_checked=on_source_checked)
        )
        payload = [candidate.to_dict() for candidate in candidates_list]
        store = DecisionStore(path=default_decisions_path(config_root))
        journal = JournalWriter(path=default_journal_path(config_root))
        write_updates_view(
            path=default_updates_view_path(config_root),
            candidates=payload,
            update_decisions=store.load().get('updates', []),
            source='updates',
            profile=sync_profile.name,
            journal=journal,
        )

    if events:
        print(json.dumps({'event': 'candidates', 'items': payload}))
    elif json_output:
        print(json.dumps(payload))
    else:
        Console().print(payload)


def updates_seed_impl(
    *,
    ids: list[str],
    store: DecisionStore,
    updates_view_path: Path | None = None,
    journal: JournalWriter | None = None,
    domain: str = 'updates',
) -> int:
    current = store.load()
    existing_ids = {str(row.get('package_id')) for row in current.get(domain, [])}
    added = 0
    seeded: dict[str, str] = {}
    for package_id in ids:
        if package_id in existing_ids:
            continue
        store.add_decision(domain, {'package_id': package_id, 'action': 'update'})
        seeded[package_id] = 'update'
        added += 1
    if domain == 'updates' and updates_view_path is not None and seeded:
        patch_updates_view_actions(
            path=updates_view_path, actions=seeded, source='updates-seed', journal=journal
        )
    return added


@app.command(name='updates-seed')
def updates_seed(
    ids: Annotated[
        str,
        typer.Option('--ids', help='Comma-separated package ids to default to "update" if not already decided.'),
    ],
    domain: Annotated[
        UpdatesTarget,
        typer.Option('--domain', help='packages or extensions.'),
    ] = UpdatesTarget.packages,
) -> None:
    """Bulk-seed an explicit "update" decision for ids that don't already have one, without
    re-validating each one against a fresh live scan."""
    config_root = sysync_config_root()
    store = DecisionStore(path=default_decisions_path(config_root))
    journal = JournalWriter(path=default_journal_path(config_root))
    package_ids = [item.strip() for item in ids.split(',') if item.strip()]
    store_domain = 'extension_updates' if domain == UpdatesTarget.extensions else 'updates'
    added = updates_seed_impl(
        ids=package_ids,
        store=store,
        updates_view_path=None if domain == UpdatesTarget.extensions else default_updates_view_path(config_root),
        journal=journal,
        domain=store_domain,
    )
    Console().print(f'[#22c55e]seeded[/] {added} default update decision(s)')


@app.command(name='log-error')
def log_error(
    source: Annotated[str, typer.Option('--source', help='Where the error came from (window.onerror, run_apply, …).')],
    message: Annotated[str, typer.Option('--message', help='Error message.')],
    kind: Annotated[str, typer.Option('--kind', help='ui | cli | server | apply | decide | …')] = 'cli',
    stack: Annotated[Optional[str], typer.Option('--stack', help='Optional traceback or stack.')] = None,
) -> None:
    """Append one error event to the durable journal so agents can read it via `sysync summary`/`journal`."""
    config_root = sysync_config_root()
    JournalWriter(path=default_journal_path(config_root)).append_error(
        kind=kind, source=source, message=message, stack=stack
    )


def main() -> None:
    try:
        app()
    except SystemExit:
        raise
    except Exception as exc:
        try:
            JournalWriter(path=default_journal_path(sysync_config_root())).append_exception(
                exc, kind='cli', source='uncaught'
            )
        except Exception:
            pass
        raise


class _NdjsonReporter:
    """One JSON event per line, for a caller (e.g. sysync-ui's apply/stream SSE endpoint)
    to forward live as it reads this process's stdout."""

    def start(self, *, dry_run: bool, mode: str) -> None:
        pass

    def path_warning(self) -> None:
        print(json.dumps({'event': 'path_warning'}))

    def on_package_action(self, action: dict[str, object]) -> None:
        print(json.dumps({'event': 'package_action', **action}))

    def on_extension_action(self, action: dict[str, object]) -> None:
        print(json.dumps({'event': 'extension_action', **action}))

    def on_config_task(self, task_name: str, command: str) -> None:
        print(json.dumps({'event': 'config_task', 'task': task_name, 'command': command}))

    def on_config_task_skipped(self, task_name: str, reason: str) -> None:
        print(json.dumps({'event': 'config_task_skipped', 'task': task_name, 'reason': reason}))

    def on_phase(self, name: str) -> None:
        print(json.dumps({'event': 'phase', 'name': name}))

    def initial_status(self, *, domain_statuses: dict[str, dict[str, object]]) -> None:
        pass

    def final_status(self, *, domain_statuses: dict[str, dict[str, object]]) -> None:
        pass


class _JsonReporter:
    def __init__(self) -> None:
        self._payload: dict[str, object] = {}

    def start(self, *, dry_run: bool, mode: str) -> None:
        self._payload['dry_run'] = dry_run
        self._payload['mode'] = mode

    def path_warning(self) -> None:
        pass

    def on_package_action(self, action: dict[str, object]) -> None:
        pass

    def on_extension_action(self, action: dict[str, object]) -> None:
        pass

    def on_config_task(self, task_name: str, command: str) -> None:
        pass

    def on_config_task_skipped(self, task_name: str, reason: str) -> None:
        print(json.dumps({'event': 'config_task_skipped', 'task': task_name, 'reason': reason}))

    def on_phase(self, name: str) -> None:
        pass

    def initial_status(self, *, domain_statuses: dict[str, dict[str, object]]) -> None:
        self._payload['initial'] = domain_statuses
        if self._payload.get('dry_run'):
            print(json.dumps(self._payload, default=str))

    def final_status(self, *, domain_statuses: dict[str, dict[str, object]]) -> None:
        self._payload['final'] = domain_statuses
        print(json.dumps(self._payload, default=str))


class _CliReporter:
    def __init__(self, console: Console | None = None) -> None:
        self._console = console or Console()

    def start(self, *, dry_run: bool, mode: str) -> None:
        mode_label = 'update dry run' if mode == 'update' and dry_run else (
            'update mode' if mode == 'update' else ('dry run' if dry_run else 'apply mode')
        )
        color = '#f59e0b' if dry_run else '#22c55e'
        self._console.print(f'[bold #7dd3fc]sysync[/] [bold {color}]{mode_label}[/]')

    def path_warning(self) -> None:
        self._console.print('[#f59e0b]warning:[/] could not fully ensure repo-managed commands are installed on PATH.')

    def on_package_action(self, action: dict[str, object]) -> None:
        phase = action.get('phase', 'start')
        if phase == 'start':
            return
        kind = action.get('kind')
        source = action.get('source')
        package_id = action.get('package_id')
        channel = action.get('channel')
        details = f'{package_id} via {source}'
        if channel:
            details += f' ({channel})'
        verb = 'failed' if phase == 'failure' else 'applied'
        style = '#ef4444' if phase == 'failure' else ('#f97316' if kind == 'uninstall' else ('#38bdf8' if kind == 'update' else '#22c55e'))
        self._console.print(f'[{style}]{verb} package action:[/] [bold]{kind}[/] {details}')

    def on_extension_action(self, action: dict[str, object]) -> None:
        phase = action.get('phase', 'start')
        if phase == 'start':
            return
        kind = action.get('kind')
        extension_id = action.get('extension_id')
        verb = 'failed' if phase == 'failure' else 'applied'
        style = '#ef4444' if phase == 'failure' else '#22c55e'
        self._console.print(f'[{style}]{verb} extension action:[/] [bold]{kind}[/] {extension_id}')

    def on_config_task(self, task_name: str, command: str) -> None:
        self._console.print(f'[#a78bfa]running config task:[/] [bold]{task_name}[/]')

    def on_config_task_skipped(self, task_name: str, reason: str) -> None:
        self._console.print(f'[#f59e0b]skipped config task:[/] [bold]{task_name}[/] ({reason})')

    def on_phase(self, name: str) -> None:
        self._console.print(f'[#94a3b8]{name}...[/]')

    def initial_status(self, *, domain_statuses: dict[str, dict[str, object]]) -> None:
        self._print_status(domain_statuses, label='current drift')

    def final_status(self, *, domain_statuses: dict[str, dict[str, object]]) -> None:
        self._print_status(domain_statuses, label='post-sync state')

    def _print_status(self, domain_statuses: dict[str, dict[str, object]], *, label: str) -> None:
        package_status = domain_statuses.get('packages', {})
        config_status = domain_statuses.get('configure', {})
        extension_status = domain_statuses.get('extensions', {})

        report = package_status.get('report')
        if isinstance(report, dict):
            self._print_package_report(report, label=label)

        actions = package_status.get('actions')
        if isinstance(actions, list) and actions:
            self._print_package_actions(actions)

        tasks = config_status.get('tasks')
        if isinstance(tasks, list):
            self._print_configure_tasks(tasks)

        if extension_status.get('items') is not None:
            self._print_extension_status(extension_status, label=label)

    def _print_package_report(self, report: dict[str, object], *, label: str) -> None:
        summary = report.get('summary', {})
        drift = sum(int(summary.get(state, 0)) for state in ('missing', 'wrong_source', 'multi_source', 'undeclared'))
        self._console.print(f"packages ({label}): [bold #22c55e]{summary.get('correct', 0)} correct[/], [bold #f59e0b]{drift} drift[/]")
        for item in report.get('items', []):
            if item['state'] == 'correct':
                continue
            self._console.print(
                f"  {item['id']}  {self._styled_state(str(item['state']))}"
                f"  desired={item['desired_source'] or 'undeclared'}"
                f"  matched={', '.join(item['matched_sources']) or 'none'}"
            )

    def _print_package_actions(self, actions: list[dict[str, object]]) -> None:
        uninstall_actions = [action for action in actions if action.get('kind') == 'uninstall']
        install_actions = [action for action in actions if action.get('kind') == 'install']
        update_actions = [action for action in actions if action.get('kind') == 'update']
        summary_bits = []
        if uninstall_actions:
            summary_bits.append(f'{len(uninstall_actions)} uninstall action(s)')
        if update_actions:
            summary_bits.append(f'{len(update_actions)} update action(s)')
        title = 'package plan' + ('  ' + '  '.join(summary_bits) if summary_bits else '')
        self._console.print(title)
        for action in uninstall_actions + install_actions + update_actions:
            note = str(action.get('channel') or '')
            if action.get('app_id') is not None:
                note = f"app id {action['app_id']}"
            line = f"  {self._styled_action(str(action['kind']))}  {action['package_id']} via {action['source']}"
            if note:
                line += f'  {note}'
            self._console.print(line)

    def _print_configure_tasks(self, tasks: list[dict[str, object]]) -> None:
        automation = [str(task['name']) for task in tasks if task.get('needs_run')]
        manual = [str(task['name']) for task in tasks if task.get('has_checklist') and not task.get('needs_run')]
        if automation:
            self._console.print(f"configure automation pending: {', '.join(automation)}")
        if manual:
            self._console.print(f"configure manual follow-up: {', '.join(manual)}")
        if not automation and not manual:
            self._console.print('[#22c55e]configure: clean[/], no configuration work pending')

    def _print_extension_status(self, extension_status: dict[str, object], *, label: str) -> None:
        summary = extension_status.get('summary', {})
        drift = sum(
            int(summary.get(state, 0))
            for state in ('missing', 'outdated', 'cache_missing', 'undeclared', 'cache_orphan', 'unresolvable')
        )
        self._console.print(f"extensions ({label}): [bold #22c55e]{summary.get('correct', 0)} correct[/], [bold #f59e0b]{drift} drift[/]")
        for item in extension_status.get('items', []):
            if item['state'] == 'correct':
                continue
            name = item.get('name') or item['id']
            self._console.print(
                f"  {name}  {self._styled_extension_state(str(item['state']))}"
                f"  action={self._styled_extension_action(str(item.get('action') or 'skip'))}"
            )

    def _styled_extension_action(self, action: str) -> str:
        color = {
            'skip': '#94a3b8',
            'remove': '#ef4444',
            'download': '#38bdf8',
            'install': '#22c55e',
            'download+install': '#22c55e',
        }.get(action, '#e2e8f0')
        return f'[bold {color}]{action}[/]' if action != 'skip' else f'[{color}]{action}[/]'

    def _styled_extension_state(self, state: str) -> str:
        color = {
            'missing': '#f59e0b',
            'undeclared': '#f97316',
            'cache_orphan': '#f97316',
            'outdated': '#38bdf8',
            'cache_missing': '#94a3b8',
            'unresolvable': '#ef4444',
            'preinstalled': '#64748b',
            'correct': '#22c55e',
        }.get(state, '#e2e8f0')
        return f"[bold {color}]{state.replace('_', ' ')}[/]"

    def _styled_state(self, state: str) -> str:
        color = {
            'missing': '#f59e0b',
            'undeclared': '#f97316',
            'wrong_source': '#ef4444',
            'multi_source': '#eab308',
            'skipped': '#64748b',
            'correct': '#22c55e',
        }.get(state, '#e2e8f0')
        return f"[bold {color}]{state.replace('_', ' ')}[/]"

    def _styled_action(self, action: str) -> str:
        color = '#f97316' if action == 'uninstall' else ('#38bdf8' if action == 'update' else '#22c55e')
        return f'[bold {color}]{action}[/]'


if __name__ == '__main__':
    main()
