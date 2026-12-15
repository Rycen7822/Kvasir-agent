"""Isolated Docling venv startup hook for WSL2 NVIDIA driver library consistency.

On WSL2 hosts where an older native Linux NVIDIA package exists in
/lib/x86_64-linux-gnu/ alongside the newer Windows-bridged WSL2 driver in
/usr/lib/wsl/drivers/*/, libcuda.so.1.1's dynamic lookup of
libnvidia-ptxjitcompiler.so.1 can resolve the mismatched Linux .so and SIGSEGV.
Preloading the matching WSL2 driver companions with RTLD_GLOBAL ensures both the
`docling` CLI and Python SDK use newer GPUs (e.g. Blackwell sm_120) cleanly
without manual LD_LIBRARY_PATH overrides. Safe no-op on non-WSL2 hosts.
"""

from __future__ import annotations

import ctypes
import glob
import os


def _preload_wsl_nvidia_companions() -> None:
    if not os.path.isdir("/usr/lib/wsl/drivers"):
        return
    for libname in (
        "libnvidia-ptxjitcompiler.so.1",
        "libnvidia-nvvm.so.4",
        "libnvidia-nvvm70.so.4",
    ):
        candidates = glob.glob(f"/usr/lib/wsl/drivers/*/{libname}")
        if not candidates:
            continue
        newest = max(candidates, key=os.path.getmtime)
        try:
            ctypes.CDLL(newest, mode=os.RTLD_GLOBAL)
        except OSError:
            pass


_preload_wsl_nvidia_companions()
