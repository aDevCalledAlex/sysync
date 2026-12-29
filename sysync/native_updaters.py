"""Explicitly approved handoff to installed, signature-verified vendor clients."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess


def native_updater(package_id: str) -> tuple[Path, str] | None:
    clients = {
        'nvidia-graphics-driver': (Path('C:/Program Files/NVIDIA Corporation/NVIDIA app/CEF/NVIDIA App.exe'), 'NVIDIA Corporation'),
        'nvidia-app-11-0-5-420': (Path('C:/Program Files/NVIDIA Corporation/NVIDIA app/CEF/NVIDIA App.exe'), 'NVIDIA Corporation'),
        'razer-synapse': (Path('C:/Program Files/Razer/RazerAppEngine/RazerAppEngine.exe'), 'Razer USA Ltd.'),
        'razer-chroma': (Path('C:/Program Files/Razer/RazerAppEngine/RazerAppEngine.exe'), 'Razer USA Ltd.'),
        'minidsp-device-console': (Path.home() / 'AppData/Local/Programs/minidsp-device-console/MiniDSP Device Console.exe', 'miniDSP Ltd'),
    }
    return clients.get(package_id)


def launch_native_updater(package_id: str, *, approved: bool = False, run=subprocess.run, launch=subprocess.Popen) -> dict[str, object]:
    if not approved:
        raise ValueError('Explicit approval is required: launching a vendor client may trigger its own updates.')
    client = native_updater(package_id)
    if client is None or not client[0].is_file():
        raise ValueError('No verified installed client path for this app.')
    path, publisher = client
    quoted = str(path).replace("'", "''")
    script = f"$s=Get-AuthenticodeSignature -LiteralPath '{quoted}'; @{{status=[string]$s.Status; subject=$s.SignerCertificate.Subject}} | ConvertTo-Json -Compress"
    result = run(['powershell.exe', '-NoProfile', '-Command', script], capture_output=True, text=True, timeout=20)
    signature = json.loads(result.stdout) if result.returncode == 0 else {}
    # Match a complete subject CN, not an arbitrary substring of a certificate.
    if signature.get('status') != 'Valid' or not str(signature.get('subject', '')).startswith(f'CN={publisher},'):
        raise ValueError('Vendor client signature/publisher verification failed.')
    process = launch([str(path)])
    return {'package_id': package_id, 'status': 'client_opened', 'pid': process.pid,
            'reason': 'Vendor client opened; pending-update detection and installation completion are not implied.'}
