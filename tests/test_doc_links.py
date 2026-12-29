from __future__ import annotations

from pathlib import Path
import sys

SCRIPT_ROOT = Path(__file__).resolve().parents[1] / 'sysync'
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from sysync.doc_links import derive_doc_url, derive_extension_doc_url


def test_derive_doc_url_brew_formula() -> None:
    assert derive_doc_url('brew', 'ripgrep', channel='formula') == 'https://formulae.brew.sh/formula/ripgrep'


def test_derive_doc_url_brew_cask() -> None:
    assert derive_doc_url('brew', 'firefox', channel='cask') == 'https://formulae.brew.sh/cask/firefox'


def test_derive_doc_url_npm() -> None:
    assert derive_doc_url('npm', 'ticktick-cli') == 'https://www.npmjs.com/package/ticktick-cli'


def test_derive_doc_url_pipx() -> None:
    assert derive_doc_url('pipx', 'beets') == 'https://pypi.org/project/beets/'


def test_derive_doc_url_mas_requires_app_id() -> None:
    assert derive_doc_url('mas', 'copilot', app_id=1234) == 'https://apps.apple.com/app/id1234'
    assert derive_doc_url('mas', 'copilot') is None


def test_derive_doc_url_manual_and_script_and_url_have_no_derivable_link() -> None:
    assert derive_doc_url('manual', 'audible') is None
    assert derive_doc_url('script', 'claude') is None
    assert derive_doc_url('url', 'minidsp-device-console') is None


def test_derive_extension_doc_url() -> None:
    assert derive_extension_doc_url('esbenp.prettier-vscode') == (
        'https://marketplace.visualstudio.com/items?itemName=esbenp.prettier-vscode'
    )
