"""What this machine has to offer."""

from __future__ import annotations

import os
import platform
import shutil
import socket
import subprocess


def gpus() -> list[dict]:
    if not shutil.which("nvidia-smi"):
        return []
    query = "name,memory.total,memory.free,utilization.gpu"
    try:
        output = subprocess.run(
            ["nvidia-smi", f"--query-gpu={query}", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, check=True,
        ).stdout
    except (subprocess.SubprocessError, OSError):
        return []
    found = []
    for line in output.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) == 4:
            found.append(dict(zip(("name", "memory_total_mb", "memory_free_mb", "busy_percent"), parts)))
    return found


def memory_gb() -> dict:
    try:
        with open("/proc/meminfo") as handle:
            values = {line.split(":")[0]: int(line.split()[1]) for line in handle}
        return {
            "total": round(values["MemTotal"] / 1024**2, 1),
            "available": round(values["MemAvailable"] / 1024**2, 1),
        }
    except (OSError, KeyError):
        total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
        return {"total": round(total / 1024**3, 1), "available": None}


def describe() -> dict:
    return {
        "hostname": socket.gethostname(),
        "os": f"{platform.system()} {platform.machine()}",
        "cpus": os.cpu_count(),
        "load": round(os.getloadavg()[0], 2),
        "memory_gb": memory_gb(),
        "gpus": gpus(),
    }


def local_addresses() -> list[str]:
    """Addresses another machine might use to reach this one."""
    found = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            # Connecting a UDP socket sends nothing; it only selects an interface.
            probe.connect(("10.255.255.255", 1))
            found.append(probe.getsockname()[0])
        except OSError:
            pass
    if shutil.which("tailscale"):
        try:
            result = subprocess.run(
                ["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=3
            )
            if result.returncode == 0:
                found += result.stdout.split()
        except (subprocess.SubprocessError, OSError):
            pass
    return list(dict.fromkeys(found)) or ["127.0.0.1"]
