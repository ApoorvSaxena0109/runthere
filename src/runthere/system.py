"""What this machine has to offer."""

from __future__ import annotations

import contextlib
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import tempfile
from pathlib import Path

TOOLS_SCRIPT = Path(__file__).with_name("tools.sh")
TOOL_NAMES = ("python3", "venv", "torch", "tensorflow", "jax", "numpy", "node", "gcc", "g++",
              "clang", "make", "cmake", "cargo", "go", "java", "docker", "nvcc")
TOOLS_SECONDS = 20
POWER_SUPPLIES = Path("/sys/class/power_supply")


def _output(*command: str) -> str:
    """What a command of the system prints, or nothing if it cannot be run."""
    if not shutil.which(command[0]):
        return ""
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=5,
                              check=True).stdout
    except (subprocess.SubprocessError, OSError, UnicodeError):
        return ""


def gpus() -> list[dict]:
    query = "name,memory.total,memory.free,utilization.gpu"
    output = _output("nvidia-smi", f"--query-gpu={query}", "--format=csv,noheader,nounits")
    found = []
    for line in output.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) == 4:
            found.append(dict(zip(("name", "memory_total_mb", "memory_free_mb", "busy_percent"), parts)))
    return found


def parse_vm_stat(text: str) -> int | None:
    """Bytes of memory that can be had without swapping, from macOS's `vm_stat`."""
    size = re.search(r"page size of (\d+) bytes", text)
    pages = [re.search(rf"^Pages {kind}:\s+(\d+)", text, re.MULTILINE)
             for kind in ("free", "inactive", "speculative")]
    if not size or not all(pages):
        return None
    return sum(int(found[1]) for found in pages) * int(size[1])


def memory_gb() -> dict:
    try:
        with open("/proc/meminfo") as handle:
            values = {line.split(":")[0]: int(line.split()[1]) for line in handle}
        return {
            "total": round(values["MemTotal"] / 1024**2, 1),
            "available": round(values["MemAvailable"] / 1024**2, 1),
        }
    except (OSError, KeyError):
        pass
    total = _output("sysctl", "-n", "hw.memsize").strip()
    total = int(total) if total.isdigit() else os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    available = parse_vm_stat(_output("vm_stat"))
    return {"total": round(total / 1024**3, 1),
            "available": None if available is None else round(available / 1024**3, 1)}


def parse_pmset(text: str) -> dict:
    """`pmset -g batt` on macOS."""
    drawing = re.search(r"drawing from '([^']*)'", text)
    source = drawing and {"AC Power": "mains", "Battery Power": "battery"}.get(drawing[1])
    percent = re.search(r"InternalBattery.*?(\d+)%", text)
    return {"source": source, "battery_percent": int(percent[1]) if percent else None}


def power(supplies: Path = POWER_SUPPLIES) -> dict:
    """Whether this machine runs on mains or battery; None where it does not say."""
    if supplies == POWER_SUPPLIES and platform.system() == "Darwin":
        return parse_pmset(_output("pmset", "-g", "batt"))

    def read(supply: Path, name: str) -> str:
        try:
            return (supply / name).read_text().strip()
        except (OSError, UnicodeError):
            return ""

    online, discharging, percent = False, False, None
    for supply in sorted(supplies.glob("*")):
        if read(supply, "scope") == "Device":  # the battery of a mouse or headset
            continue
        if read(supply, "type") == "Battery":
            discharging = discharging or read(supply, "status") == "Discharging"
            if percent is None and read(supply, "capacity").isdigit():
                percent = int(read(supply, "capacity"))
        else:
            online = online or read(supply, "online") == "1"
    if online:
        source = "mains"
    elif discharging:
        source = "battery"
    else:
        source = "mains" if percent is not None else None
    return {"source": source, "battery_percent": percent}


def describe(folder: Path) -> dict:
    """This machine now. `folder` is where files would be written."""
    return {
        "hostname": socket.gethostname(),
        "os": f"{platform.system()} {platform.machine()}",
        "cpus": os.cpu_count(),
        "load": round(os.getloadavg()[0], 2),
        "memory_gb": memory_gb(),
        "disk_free_gb": round(shutil.disk_usage(folder).free / 1024**3, 1),
        "gpus": gpus(),
        "power": power(),
    }


def parse_tools(data: bytes) -> dict:
    """The `name=version` lines of the tool script. A line cut short is dropped."""
    found = {}
    for line in data.decode("utf-8", "replace").split("\n")[:-1]:
        name, separator, value = line.partition("=")
        value = "".join(ch for ch in value.strip()[:40] if ch.isprintable())
        if separator and name in TOOL_NAMES and value:
            found[name] = value
    return found


def run_tools(command: list[str], env: dict, folder: str, timeout: float) -> tuple[dict, bool]:
    """Run the tool script; what it found, and whether it got to the end."""
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(
            command, cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=output,
            stderr=subprocess.DEVNULL, start_new_session=True,
        )
        try:
            process.wait(timeout)
            complete = True
        except subprocess.TimeoutExpired:
            complete = False
        finally:
            with contextlib.suppress(OSError):  # whatever it started goes too
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        output.seek(0)
        return parse_tools(output.read(64 << 10)), complete


def tools(env: dict | None = None, timeout: float = TOOLS_SECONDS) -> tuple[dict, bool]:
    """The versions of common tools, as a command started from an empty folder finds them."""
    with tempfile.TemporaryDirectory(prefix="runthere-check-") as empty:
        return run_tools(["/bin/sh", "-c", TOOLS_SCRIPT.read_text()],
                         dict(os.environ if env is None else env), empty, timeout)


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
