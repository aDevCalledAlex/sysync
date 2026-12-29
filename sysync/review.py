from __future__ import annotations

from typing import Callable, Protocol

from sysync.decisions import ApprovedDecisionStore, DecisionStore
from sysync.journal import JournalWriter, JournalingUpdateLogWriter, new_run_id


class ResolverProtocol(Protocol):
    def resolve(self, candidates: object) -> list[dict[str, object]]: ...


class PackageReconcilerProtocol(Protocol):
    def pending_candidates(self) -> list[object]: ...
    def apply_decisions(
        self,
        decisions: list[dict[str, object]],
        *,
        journal: JournalWriter | None = None,
        run_id: str | None = None,
    ) -> int: ...


class ExtensionReconcilerProtocol(Protocol):
    def pending_candidates(self) -> list[object]: ...
    def apply_decisions(
        self,
        decisions: list[dict[str, object]],
        *,
        journal: JournalWriter | None = None,
        run_id: str | None = None,
    ) -> int: ...
    def sync_declared(self, *, journal: JournalWriter | None = None, run_id: str | None = None) -> int: ...


class ConfigureReconcilerProtocol(Protocol):
    def sync(
        self,
        *,
        include: frozenset[str] = frozenset(),
        skip_sudo: bool = False,
        journal: JournalWriter | None = None,
        run_id: str | None = None,
    ) -> int: ...


class UpdateReconcilerProtocol(Protocol):
    def apply_updates(
        self,
        decisions: list[dict[str, object]],
        *,
        log_writer: object | None = None,
        on_phase: Callable[[str], None] | None = None,
        include_manual_ids: frozenset[str] = frozenset(),
        run_id: str | None = None,
        journal: JournalWriter | None = None,
    ) -> int: ...


class UpdateLogWriterProtocol(Protocol):
    def append(self, entry: dict[str, object]) -> None: ...


def run_review(
    *,
    package_reconciler: PackageReconcilerProtocol,
    extension_reconciler: ExtensionReconcilerProtocol,
    package_resolver: ResolverProtocol,
    extension_resolver: ResolverProtocol,
    store: DecisionStore,
    ensure_ui_server: Callable[[], None],
    open_review_tab: Callable[[], None],
    shutdown_ui_server: Callable[[], None],
    only: str | None = None,
) -> None:
    print('sysync: opening browser for review...')
    ensure_ui_server()
    open_review_tab()

    extension_decisions: list[dict[str, object]] = []
    package_decisions: list[dict[str, object]] = []

    if only != 'packages':
        print('sysync: waiting for the extensions review to be submitted in the browser...')
        extension_decisions = extension_resolver.resolve(extension_reconciler.pending_candidates())
    if only != 'extensions':
        print('sysync: waiting for the packages review to be submitted in the browser...')
        package_decisions = package_resolver.resolve(package_reconciler.pending_candidates())

    store.save({'packages': package_decisions, 'extensions': extension_decisions})
    shutdown_ui_server()
    print('sysync: review complete.')


def run_apply(
    *,
    package_reconciler: PackageReconcilerProtocol,
    extension_reconciler: ExtensionReconcilerProtocol,
    configure_reconciler: ConfigureReconcilerProtocol,
    store: DecisionStore,
    review_if_empty: Callable[[], None],
    only: str | None = None,
    include_configure_tasks: frozenset[str] = frozenset(),
    skip_sudo: bool = False,
    on_phase: Callable[[str], None] | None = None,
    journal: JournalWriter | None = None,
) -> int:
    run_id = new_run_id() if journal is not None else None
    if journal is not None and run_id is not None:
        journal.append({'run_id': run_id, 'event': 'run_started', 'kind': 'apply'})

    def phase(name: str) -> None:
        if journal is not None and run_id is not None:
            journal.append({'run_id': run_id, 'event': 'phase', 'kind': 'apply', 'name': name})
        if on_phase is not None:
            on_phase(name)

    exit_code = 0
    try:
        if store.is_empty(domain=only):
            review_if_empty()

        decisions = store.load()

        if only != 'packages':
            # Extension version resolution (Marketplace/Open VSX, network) can take a real few
            # seconds with nothing else to show for it -- announce the phase immediately so a
            # live-progress caller isn't just staring at silence the whole time.
            phase('checking extensions')
            exit_code = 0 if isinstance(store, ApprovedDecisionStore) else extension_reconciler.sync_declared(journal=journal, run_id=run_id)
            if exit_code != 0:
                return exit_code
            phase('applying extension decisions')
            exit_code = extension_reconciler.apply_decisions(
                decisions.get('extensions', []), journal=journal, run_id=run_id
            )
            if exit_code != 0:
                return exit_code
            store.clear(domain='extensions')

        if only != 'extensions':
            phase('applying package decisions')
            exit_code = package_reconciler.apply_decisions(
                decisions.get('packages', []), journal=journal, run_id=run_id
            )
            if exit_code != 0:
                return exit_code
            store.clear(domain='packages')

        if only is None:
            phase('running configure tasks')
            exit_code = configure_reconciler.sync(
                include=include_configure_tasks, skip_sudo=skip_sudo, journal=journal, run_id=run_id
            )
            if exit_code != 0:
                return exit_code

        return exit_code
    except Exception as exc:
        exit_code = 1
        if journal is not None:
            journal.append_exception(exc, kind='apply', source='run_apply', run_id=run_id)
        raise
    finally:
        if journal is not None and run_id is not None:
            journal.append({'run_id': run_id, 'event': 'run_finished', 'kind': 'apply', 'exit_code': exit_code})


def run_apply_updates(
    *,
    store: DecisionStore,
    package_reconciler: UpdateReconcilerProtocol | None = None,
    extension_reconciler: UpdateReconcilerProtocol | None = None,
    domain: str = 'packages',
    on_phase: Callable[[str], None] | None = None,
    log_writer: UpdateLogWriterProtocol | None = None,
    include_manual_ids: frozenset[str] = frozenset(),
    journal: JournalWriter | None = None,
) -> int:
    # Unlike run_apply, an empty store here is the *normal*, expected default -- the opt-out
    # model means "nothing staged" means "update everything currently outdated", not "nothing
    # to do". There is no review_if_empty()-style fallback to worry about.
    run_id = new_run_id() if journal is not None else None
    if journal is not None and run_id is not None:
        journal.append({'run_id': run_id, 'event': 'run_started', 'kind': 'apply-updates'})
        log_writer = JournalingUpdateLogWriter(inner=log_writer, journal=journal)
    exit_code = 0
    try:
        if on_phase is not None:
            on_phase('checking for updates')
        if domain == 'extensions':
            if extension_reconciler is None:
                raise ValueError('extension_reconciler is required for domain=extensions')
            decisions = store.load().get('extension_updates', [])
            exit_code = extension_reconciler.apply_updates(
                decisions,
                log_writer=log_writer,
                on_phase=on_phase,
                include_manual_ids=include_manual_ids,
                run_id=run_id,
                journal=journal,
            )
            if exit_code == 0:
                store.clear(domain='extension_updates')
            return exit_code
        if package_reconciler is None:
            raise ValueError('package_reconciler is required for domain=packages')
        decisions = store.load().get('updates', [])
        exit_code = package_reconciler.apply_updates(
            decisions,
            log_writer=log_writer,
            on_phase=on_phase,
            include_manual_ids=include_manual_ids,
            run_id=run_id,
            journal=journal,
        )
        if exit_code == 0:
            store.clear(domain='updates')
        return exit_code
    except Exception as exc:
        exit_code = 1
        if journal is not None:
            journal.append_exception(exc, kind='apply-updates', source='run_apply_updates', run_id=run_id)
        raise
    finally:
        if journal is not None and run_id is not None:
            journal.append(
                {'run_id': run_id, 'event': 'run_finished', 'kind': 'apply-updates', 'exit_code': exit_code}
            )


def run_decide(
    *,
    domain: str,
    item_id: str,
    action: str,
    owner_id: str | None,
    manifest_source: str | None,
    candidates: list[object],
    id_getter: Callable[[object], str],
    state_getter: Callable[[object], str | None],
    allowed_actions: Callable[[object], tuple[str, ...]],
    store: DecisionStore,
    state: str | None = None,
) -> dict[str, object]:
    matches = [candidate for candidate in candidates if id_getter(candidate) == item_id]
    if state is not None:
        matches = [candidate for candidate in matches if state_getter(candidate) == state]
    if not matches:
        suffix = f' with state "{state}"' if state is not None else ''
        raise ValueError(f'No pending {domain} candidate with id "{item_id}"{suffix}')
    if len(matches) > 1:
        states = ', '.join(sorted({str(state_getter(candidate)) for candidate in matches}))
        raise ValueError(
            f'Multiple pending {domain} candidates with id "{item_id}" (states: {states}); pass --state to disambiguate'
        )
    match = matches[0]

    allowed = allowed_actions(match)
    if action not in allowed:
        state = state_getter(match)
        raise ValueError(
            f'Action "{action}" is not allowed for "{item_id}" (state={state}); allowed actions: {", ".join(allowed)}'
        )
    if manifest_source is not None and action not in ('declare', 'redeclare'):
        raise ValueError('--source is only meaningful for the "declare" or "redeclare" actions')

    id_field = 'extension_id' if domain == 'extensions' else 'package_id'
    decision: dict[str, object] = {id_field: item_id, 'action': action}
    if domain == 'packages':
        decision['state'] = state_getter(match)
        if action == 'pick' and owner_id:
            decision['owner_id'] = owner_id
        if manifest_source is not None:
            decision['manifest_source'] = manifest_source

    store.add_decision(domain, decision)
    return decision
