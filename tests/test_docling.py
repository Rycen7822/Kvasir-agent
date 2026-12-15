"""Behavioral tests for Docling's read_paper.py VRAM-aware device selection."""
from __future__ import annotations

import builtins
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills" / "docling" / "scripts" / "read_paper.py"


def _load_read_paper():
    spec = importlib.util.spec_from_file_location("kvasir_docling_read_paper", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fake_torch(gpu_name: str = "RTX 5090", mem_info: tuple[int, int] | None = None):
    class _FakeTensor:
        def __matmul__(self, _other):
            return self

        def sum(self):
            return self

        def item(self):
            return 64.0

    cuda_attrs = {
        "is_available": lambda: True,
        "get_device_name": lambda _idx: gpu_name,
    }
    if mem_info is not None:
        cuda_attrs["mem_get_info"] = lambda _idx: mem_info
    return SimpleNamespace(
        float32="float32",
        ones=lambda *args, **kwargs: _FakeTensor(),
        cuda=SimpleNamespace(**cuda_attrs),
    )


def test_auto_falls_back_to_cpu_on_high_vram_ratio_without_importing_torch(monkeypatch):
    mod = _load_read_paper()
    monkeypatch.setattr(mod, "_query_gpu_vram_nvidia_smi", lambda: ("RTX 5090", 29.5, 32.0, 2.5))

    real_import = builtins.__import__

    def _forbid_torch(name, *args, **kwargs):
        if name == "torch":
            raise AssertionError("torch must not be imported when nvidia-smi already shows busy VRAM")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _forbid_torch)
    device, gpu_name, warnings = mod.resolve_device("auto")
    assert device == "cpu"
    assert gpu_name == "RTX 5090"
    assert any("VRAM busy" in w and "CPU" in w for w in warnings)


def test_auto_falls_back_to_cpu_on_low_free_vram(monkeypatch):
    mod = _load_read_paper()
    # Only 56% used on a 24 GiB GPU, but 9.5 GiB free (< 10.0 GiB default threshold) must fall back to CPU.
    monkeypatch.setattr(mod, "_query_gpu_vram_nvidia_smi", lambda: ("RTX 4090", 14.5, 24.0, 9.5))
    device, gpu_name, warnings = mod.resolve_device("auto")
    assert device == "cpu"
    assert gpu_name == "RTX 4090"
    assert any("9.5 GiB free" in w and ">=10.0 GiB free" in w for w in warnings)


def test_auto_uses_cuda_when_vram_headroom_is_sufficient(monkeypatch):
    mod = _load_read_paper()
    monkeypatch.setattr(mod, "_query_gpu_vram_nvidia_smi", lambda: ("RTX 5090", 4.0, 32.0, 28.0))
    monkeypatch.setitem(sys.modules, "torch", _fake_torch())
    device, gpu_name, warnings = mod.resolve_device("auto")
    assert device == "cuda"
    assert gpu_name == "RTX 5090"
    assert warnings == []


def test_explicit_cuda_warns_but_honors_override_when_vram_busy(monkeypatch):
    mod = _load_read_paper()
    monkeypatch.setattr(mod, "_query_gpu_vram_nvidia_smi", lambda: ("RTX 5090", 30.0, 32.0, 2.0))
    monkeypatch.setitem(sys.modules, "torch", _fake_torch())
    device, gpu_name, warnings = mod.resolve_device("cuda")
    assert device == "cuda"
    assert gpu_name == "RTX 5090"
    assert any("explicitly requested" in w for w in warnings)


def test_torch_mem_get_info_fallback_when_nvidia_smi_unavailable(monkeypatch):
    mod = _load_read_paper()
    monkeypatch.setattr(mod, "_query_gpu_vram_nvidia_smi", lambda: None)
    gib = 1024**3
    monkeypatch.setitem(sys.modules, "torch", _fake_torch(mem_info=(2 * gib, 32 * gib)))
    device, gpu_name, warnings = mod.resolve_device("auto")
    assert device == "cpu"
    assert gpu_name == "RTX 5090"
    assert any("VRAM busy" in w for w in warnings)


def test_cuda_visible_devices_selector(monkeypatch):
    mod = _load_read_paper()
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    assert mod._selected_gpu_selector() == "0"
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "2,3")
    assert mod._selected_gpu_selector() == "2"
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")
    assert mod._selected_gpu_selector() is None
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "-1")
    assert mod._selected_gpu_selector() is None
