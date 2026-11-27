"""Hardware detection and LLM model selection."""
from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass, asdict
from typing import Optional

HF = "https://huggingface.co"


@dataclass
class ModelSpec:
    name: str
    url: str
    sha256: Optional[str]
    size_mb: int
    n_gpu_layers: int
    filename: str = ""

    def __post_init__(self):
        if not self.filename:
            self.filename = self.url.rsplit("/", 1)[-1] if self.url else ""

    def to_dict(self) -> dict:
        return asdict(self)


def parse_nvidia_smi(output: str) -> Optional[dict]:
    """Parse `nvidia-smi --query-gpu=name,memory.total --format=csv,noheader[,nounits]`.

    Picks the GPU with the most VRAM. Returns None if nothing parsed.
    """
    best = None
    for line in (output or "").splitlines():
        line = line.strip()
        if not line or "," not in line:
            continue
        name, _, mem = line.rpartition(",")
        m = re.search(r"(\d+(?:\.\d+)?)\s*(GiB|MiB|MB|GB)?", mem.strip(), re.I)
        if not m:
            continue
        val = float(m.group(1))
        unit = (m.group(2) or "MiB").lower()
        if unit in ("gib", "gb"):
            val *= 1024
        vram = int(val)
        if best is None or vram > best["vram_mb"]:
            best = {"gpu_name": name.strip(), "vram_mb": vram, "backend": "cuda"}
    return best


def parse_vulkaninfo(output: str) -> Optional[dict]:
    """Parse `vulkaninfo --summary` for a discrete/integrated GPU name."""
    names = re.findall(r"deviceName\s*=\s*(.+)", output or "")
    types = re.findall(r"deviceType\s*=\s*(\S+)", output or "")
    if not names:
        return None
    pick = 0
    for i, t in enumerate(types):
        if "DISCRETE" in t.upper():
            pick = i
            break
    name = names[min(pick, len(names) - 1)].strip()
    if "llvmpipe" in name.lower():
        return None
    return {"gpu_name": name, "vram_mb": 0, "backend": "vulkan"}


def _run(cmd: list[str], timeout: float = 8) -> Optional[str]:
    exe = shutil.which(cmd[0])
    if not exe:
        return None
    try:
        r = subprocess.run([exe, *cmd[1:]], capture_output=True, text=True, timeout=timeout)
        return r.stdout if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _detect_nvml() -> Optional[dict]:
    try:
        import pynvml  # type: ignore
        pynvml.nvmlInit()
        try:
            best = None
            for i in range(pynvml.nvmlDeviceGetCount()):
                h = pynvml.nvmlDeviceGetHandleByIndex(i)
                name = pynvml.nvmlDeviceGetName(h)
                if isinstance(name, bytes):
                    name = name.decode()
                mb = int(pynvml.nvmlDeviceGetMemoryInfo(h).total // (1024 * 1024))
                if best is None or mb > best["vram_mb"]:
                    best = {"gpu_name": name, "vram_mb": mb, "backend": "cuda"}
            return best
        finally:
            pynvml.nvmlShutdown()
    except Exception:
        return None


def detect() -> dict:
    hw = _detect_nvml()
    if hw:
        return hw
    out = _run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"])
    hw = parse_nvidia_smi(out) if out else None
    if hw:
        return hw
    out = _run(["vulkaninfo", "--summary"])
    hw = parse_vulkaninfo(out) if out else None
    if hw:
        return hw
    return {"gpu_name": None, "vram_mb": 0, "backend": "cpu"}


def pick_model(hw: dict) -> ModelSpec:
    vram = int(hw.get("vram_mb") or 0)
    backend = hw.get("backend", "cpu")
    if backend == "vulkan" and vram == 0:
        # unknown VRAM on Vulkan: be conservative
        vram = 4500
    if backend == "cpu":
        vram = 0
    if vram >= 7000:
        return ModelSpec(
            "Qwen2.5-7B-Instruct Q4_K_M",
            f"{HF}/Qwen/Qwen2.5-7B-Instruct-GGUF/resolve/main/qwen25-7b-instruct-q4_k_m.gguf",
            None, 4680, 99)
    if vram >= 4000:
        return ModelSpec(
            "Qwen2.5-3B-Instruct Q4_K_M",
            f"{HF}/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/qwen2.5-3b-instruct-q4_k_m.gguf",
            None, 2100, 99)
    return ModelSpec(
        "Qwen2.5-1.5B-Instruct Q4_K_M",
        f"{HF}/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_k_m.gguf",
        None, 1100, 0)
