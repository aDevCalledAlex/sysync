## Sysync Manual-Update Inventory (Mac)

Goal: make apply-updates fully unattended by classifying every path that today defaults to `requires_manual_update` / skip, and naming the OS-side exception each one needs.

### How Something Becomes Manual Today

- Source rule: every `ios:` package is always manual (no CLI complete path).
- Metadata flag: `requires_manual_update: true` in `package_metadata.yaml` (currently `displaylink`).
- Structural rule: brew cask whose artifacts include `pkg` but not `app` is auto-manual when outdated.
- `mas:` is **not** auto-manual once `config/setup/sudoers` is installed (`sudo <abs-mas> update <id>`).

### Currently Outdated + Manual (from latest `/updates` snapshot)

| Package | Source | Why manual | Exception class | Notes |
|---|---|---|---|---|
| audible | ios | source rule (`ios`) | app-store | No CLI complete path; opt-in only opens App Store. Cannot fully headless-complete. |
| displaylink | brew/cask | metadata + pkg-only structural | installer (+ automation) | `brew upgrade --cask displaylink` runs a `.pkg`; needs admin password. May also need Automation (WezTerm/Cursor → System Events) to quit `DisplayLinkUserAgent`. Reboot caveat. Empirically works with password at machine. |

### Always Manual When Outdated (declared, even if not in latest snapshot)

**mas (CLI — passwordless with sudoers drop-in)**

| Package | Command shape | Exception class |
|---|---|---|
| copilot | `sudo /opt/homebrew/bin/mas update <app_id>` | sudoers (`sysync-sudoers` configure task / `task sysync:sudoers`) |
| microsoft-powerpoint | same | sudoers |
| super-easy-timer | same | sudoers |

**ios (no CLI complete path)**

| Package | Exception class |
|---|---|
| audible | app-store |

**pkg-only declared casks (installer auth when outdated; may also need Automation to quit apps)**

| Package | Exception class | Notes |
|---|---|---|
| displaylink | installer (+ automation) | Also explicit metadata flag |
| karabiner-elements | installer (+ automation) | Has version adapter |
| microsoft-excel | installer | Has version adapter |
| microsoft-word | installer | Has version adapter |
| nordvpn | installer | Has version adapter |
| onedrive | installer | Has version adapter |
| philips-hue-sync | installer (+ automation) | Has version adapter |
| zoom | installer | Has version adapter |

### Exception Classes (What You Create)

- sudoers: configure task `sysync-sudoers` → `/etc/sudoers.d/sysync` via `config/setup/sudoers/ensure.py` (also `task sysync:sudoers`). Covers mas update, Homebrew’s real helper escalations (`xargs…/bin/rm`, installer, pkgutil, launchctl, fs helpers), and configure tasks. See `config/setup/sudoers/README.md` for the security tradeoff (`/bin/rm *` as root for this user).
- installer: passwordless/admin path for `.pkg` cask upgrades (DisplayLink-class). Prove one (`displaylink`) then decide whether to drop metadata manual flags / include by default. `/usr/sbin/installer` is in the drop-in; some packages still show a GUI auth sheet.
- automation: Privacy → Automation for the app that actually runs sysync (WezTerm and/or Cursor) → System Events, so brew can quit stubborn agents during cask upgrades.
- app-store: no true unattended completion; keep manual/skip, or accept "opened App Store" as the logged outcome.

### Suggested Order Of Work

1. Converge `sysync-sudoers` (`task sysync:sudoers` or `sysync apply`) — unblocks mas + brew cask leftover deletes (e.g. `windows-app`).
2. Automation grants for WezTerm/Cursor → System Events (cheap, helps several casks).
3. Prove passwordless/installer path for `displaylink`; if solid, remove `requires_manual_update` (or keep flag but auto-include when exception present).
4. Leave `ios:` as Store-only forever unless Apple exposes a real CLI.

### Sysync Product Tweaks (Once Exceptions Exist)

- Treat "needs sudo password" as distinct from "needs a human in the App Store."
- Keep `requires_manual_update` for app-store-only and structural pkg risk; mas is default-update when sudoers is present.
- Prefer real installed version (adapter/pkgutil) as displayed `from_version` when brew Caskroom is stale.
