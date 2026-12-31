"""What this machine has to offer."""

from __future__ import annotations

import contextlib
import ipaddress
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from . import portable, wake

TOOLS_SCRIPT = Path(__file__).with_name("tools.sh")
TOOL_NAMES = ("python3", "venv", "torch", "tensorflow", "jax", "numpy", "node", "gcc", "g++",
              "clang", "make", "cmake", "cargo", "go", "java", "docker", "nvcc",
              "git", "uv", "ffmpeg")
TOOLS_SECONDS = 20
POWER_SUPPLIES = Path("/sys/class/power_supply")


def _output(*command: str) -> str:
    """What a command of the system prints, or nothing if it cannot be run."""
    program = portable.find_program(command[0])
    if not program:
        return ""
    if os.name == "nt":  # by full path: a bare name is looked for in this folder first
        command = (program, *command[1:])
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


def _windows_memory_gb() -> dict:
    import ctypes

    class Status(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
            (name, ctypes.c_ulonglong) for name in
            ("total", "available", "page_total", "page_free", "virtual_total",
             "virtual_free", "extended")]

    status = Status(length=ctypes.sizeof(Status))
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return {"total": None, "available": None}
    return {"total": round(status.total / 1024**3, 1),
            "available": round(status.available / 1024**3, 1)}


def parse_vm_stat(text: str) -> int | None:
    """Bytes of memory that can be had without swapping, from macOS's `vm_stat`."""
    size = re.search(r"page size of (\d+) bytes", text)
    pages = [re.search(rf"^Pages {kind}:\s+(\d+)", text, re.MULTILINE)
             for kind in ("free", "inactive", "speculative")]
    if not size or not all(pages):
        return None
    return sum(int(found[1]) for found in pages) * int(size[1])


def memory_gb() -> dict:
    if os.name == "nt":
        return _windows_memory_gb()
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
    source = drawing and {"AC Power": "mains", "Battery Power": "battery",
                          "UPS Power": "battery"}.get(drawing[1])
    percent = re.search(r"InternalBattery.*?(\d+)%", text)
    return {"source": source, "battery_percent": int(percent[1]) if percent else None}


def _windows_power() -> dict:
    import ctypes

    class Status(ctypes.Structure):  # SYSTEM_POWER_STATUS
        _fields_ = [(name, ctypes.c_ubyte) for name in
                    ("line", "battery", "percent", "saver")] + [
                    ("lifetime", ctypes.c_ulong), ("full_lifetime", ctypes.c_ulong)]

    status = Status()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        return {"source": None, "battery_percent": None}
    present = status.battery != 255 and not status.battery & 128
    return {"source": {0: "battery", 1: "mains"}.get(status.line),
            "battery_percent": status.percent if present and status.percent <= 100 else None}


def power(supplies: Path = POWER_SUPPLIES) -> dict:
    """Whether this machine runs on mains or battery; None where it does not say."""
    if supplies == POWER_SUPPLIES and os.name == "nt":
        return _windows_power()
    if supplies == POWER_SUPPLIES and platform.system() == "Darwin":
        return parse_pmset(_output("pmset", "-g", "batt"))

    def read(supply: Path, name: str) -> str:
        try:
            return (supply / name).read_text().strip()
        except (OSError, UnicodeError):
            return ""

    mains_present, mains_online, usb_online = False, False, False
    battery_present, discharging, percent = False, False, None
    for supply in sorted(supplies.glob("*")):
        if read(supply, "scope") == "Device":  # the battery of a mouse or headset
            continue
        kind = read(supply, "type")
        if kind in ("Battery", "UPS"):
            battery_present = True
            discharging = discharging or read(supply, "status") == "Discharging"
            capacity = read(supply, "capacity")
            if kind == "Battery" and percent is None and capacity.isdigit():
                percent = int(capacity)
        elif kind == "Mains":
            mains_present = True
            mains_online = mains_online or read(supply, "online") == "1"
        elif kind.startswith("USB"):
            usb_online = usb_online or read(supply, "online") == "1"
    if mains_online or (usb_online and not discharging):
        source = "mains"
    elif discharging or (mains_present and battery_present):
        source = "battery"
    elif percent is not None:
        source = "mains"
    else:
        source = None
    return {"source": source, "battery_percent": percent}


def describe(folder: Path) -> dict:
    """This machine now. `folder` is where files would be written."""
    return {
        "hostname": socket.gethostname(),
        "os": f"{platform.system()} {platform.machine()}",
        "cpus": os.cpu_count(),
        "load": round(os.getloadavg()[0], 2) if hasattr(os, "getloadavg") else None,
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


# What tools.sh asks, for Windows, which has no shell to run it.
_VERSION = re.compile(r"[0-9]+\.[0-9]+(?:\.[0-9]+)*")
_WINDOWS_TOOLS = (("node", "--version"), ("gcc", "--version"), ("g++", "--version"),
                  ("clang", "--version"), ("make", "--version"), ("cmake", "--version"),
                  ("cargo", "--version"), ("go", "version"), ("java", "-version"),
                  ("docker", "--version"), ("nvcc", "--version"),
                  ("git", "--version"), ("uv", "--version"), ("ffmpeg", "-version"))
_PACKAGES = """
from importlib.metadata import version

for name in ("torch", "tensorflow", "jax", "numpy"):
    try:
        print(name + "=" + version(name), flush=True)
    except Exception:
        pass
"""


def _windows_tools(env: dict, folder: str, timeout: float) -> tuple[dict, bool]:
    deadline = time.monotonic() + timeout
    found: dict = {}

    def ask(program: str, *arguments: str) -> tuple[int, str]:
        left = deadline - time.monotonic()
        if left <= 0:
            raise subprocess.TimeoutExpired(program, timeout)
        with tempfile.TemporaryFile() as output:  # a pipe would outlive a killed program
            try:
                code = subprocess.run(
                    [program, *arguments], cwd=folder, env=env, stdin=subprocess.DEVNULL,
                    stdout=output, stderr=subprocess.STDOUT, timeout=left,
                ).returncode
            except OSError:
                return 1, ""
            output.seek(0)
            return code, output.read(64 << 10).decode("utf-8", "replace")

    def report(name: str, program: str, *arguments: str) -> bool:
        version = _VERSION.search(ask(program, *arguments)[1])
        if version:
            found[name] = version[0][:40]
        return bool(version)

    try:
        # `python3` may be the stand-in that only points at the Microsoft Store.
        for name, prefix in (("python3", ()), ("python", ()), ("py", ("-3",))):
            python = portable.find_program(name, env.get("PATH"))
            if python and report("python3", python, *prefix, "--version"):
                found["venv"] = "no" if ask(python, *prefix, "-I", "-c", "import ensurepip, venv")[0] else "yes"
                packages = ask(python, *prefix, "-I", "-c", _PACKAGES)[1].splitlines()
                found.update(parse_tools("".join(line.strip() + "\n" for line in packages).encode()))
                break
        for name, argument in _WINDOWS_TOOLS:
            program = portable.find_program(name, env.get("PATH"))
            if program:
                report(name, program, argument)
    except subprocess.TimeoutExpired:
        return found, False
    return found, True


def tools(env: dict | None = None, timeout: float = TOOLS_SECONDS) -> tuple[dict, bool]:
    """The versions of common tools, as a command started from an empty folder finds them."""
    with tempfile.TemporaryDirectory(prefix="runthere-check-") as empty:
        if os.name == "nt":
            return _windows_tools(dict(os.environ if env is None else env), empty, timeout)
        return run_tools(["/bin/sh", "-c", TOOLS_SCRIPT.read_text()],
                         dict(os.environ if env is None else env), empty, timeout)


# Interfaces that lead only to containers and virtual machines on this computer.
INTERNAL_INTERFACES = ("lo", "docker", "br-", "veth", "virbr", "vmnet", "vboxnet", "cni",
                       "flannel", "cali", "podman", "lxdbr", "lxcbr", "incusbr")
# A Mac's bridges for virtual machines and Internet Sharing; `bridge0` is Thunderbolt.
INTERNAL_BRIDGE = re.compile(r"bridge\d{3}")


def parse_interfaces(text: str) -> list[str]:
    """The IPv4 addresses in what `ip -4 -o addr show up` or `ifconfig` prints, without
    those of loopback and of interfaces that stay inside this computer."""
    found, name = [], ""
    for line in text.splitlines():
        one_line = re.match(r"\d+:\s+([^\s:@]+)\S*\s+inet (\d+(?:\.\d+){3})", line)  # ip
        header = re.match(r"([^\s:]+):\s", line)  # ifconfig: the lines below belong to it
        below = re.match(r"\s+inet (?:addr:)?(\d+(?:\.\d+){3})", line)
        if one_line:
            name, address = one_line.groups()
        elif below:
            address = below[1]
        else:
            if header:
                name = header[1]
            continue
        internal = name.startswith(INTERNAL_INTERFACES) or INTERNAL_BRIDGE.match(name)
        if not internal and not address.startswith("127."):
            found.append(address)
    return found


def local_addresses(every_interface: bool = True) -> list[str]:
    """Addresses another machine might use to reach this one. Without `every_interface`,
    only that of the network with the way out, and of Tailscale."""
    found = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            # Connecting a UDP socket sends nothing; it only selects an interface.
            probe.connect(("10.255.255.255", 1))
            found.append(probe.getsockname()[0])
        except OSError:
            pass
    program = portable.find_program("tailscale")
    if program:
        try:
            result = subprocess.run(
                [program if os.name == "nt" else "tailscale", "ip", "-4"],
                capture_output=True, text=True, timeout=3
            )
            if result.returncode == 0:
                found += result.stdout.split()
        except (subprocess.SubprocessError, OSError):
            pass
    # The probe above sees one network, the one with the way out, and none without such a way.
    if every_interface:
        found += parse_interfaces(_output("ip", "-4", "-o", "addr", "show", "up")
                                  or _output("ifconfig"))
    usable = [address for address in found if not address.startswith("169.254.")] or found
    return list(dict.fromkeys(usable)) or ["127.0.0.1"]


NET_CLASS = Path("/sys/class/net")
# What an interface is called when it is a tunnel or a virtual network, and has no card.
VIRTUAL_INTERFACES = INTERNAL_INTERFACES + ("tun", "tap", "tailscale", "wg", "zt", "ppp", "dummy",
                                            "bond", "vlan", "sit", "ip6", "gre", "utun")
# macOS ports of `networksetup` that are not a network card.
_NOT_A_CARD = re.compile(r"bluetooth|thunderbolt( bridge| \d+)?$|iphone|ipad|vlan|bridge", re.I)


def _wired_first(found: list) -> list:
    """`(mac, wireless)` pairs as a list of MACs: Ethernet before Wi-Fi, each once."""
    ordered = sorted(found, key=lambda item: item[1])  # stable: the system's order is kept
    return list(dict.fromkeys(mac for mac, _ in ordered))[:wake.MOST_ADDRESSES]


def parse_hardware_ports(text: str) -> list:
    """The `(mac, wireless)` of each network card in what macOS's `networksetup
    -listallhardwareports` prints; ports that are not a card (Bluetooth, bridges) are left out."""
    found = []
    for block in re.split(r"\n\s*\n", text):
        port = re.search(r"^Hardware Port: (.*)$", block, re.MULTILINE)
        device = re.search(r"^Device: (en\d+)\s*$", block, re.MULTILINE)
        address = re.search(r"^Ethernet Address: (\S+)\s*$", block, re.MULTILINE)
        if port and device and address and not _NOT_A_CARD.search(port[1]) \
                and wake.valid_mac(address[1]):
            found.append((wake.parse_mac(address[1]), bool(re.search(r"wi-?fi|airport", port[1], re.I))))
    return found


def parse_ether(text: str) -> list:
    """The `(mac, wireless)` of each `en*` interface in macOS's `ifconfig` output. It cannot
    tell Wi-Fi from Ethernet, so none is marked wireless."""
    found, name = [], ""
    for line in text.splitlines():
        header = re.match(r"([^\s:]+):\s", line)
        if header:
            name = header[1]
            continue
        ether = re.match(r"\s+ether (\S+)", line)
        if ether and re.fullmatch(r"en\d+", name) and wake.valid_mac(ether[1]):
            found.append((wake.parse_mac(ether[1]), False))
    return found


def mac_addresses(root: Path = NET_CLASS) -> list:
    """The MAC addresses of this computer's physical network cards, Ethernet first and Wi-Fi
    after it, as the worker tells them to a client that pairs. Interfaces that only exist
    in software (loopback, bridges, containers, tunnels, Tailscale) are left out. Never
    raises: where it cannot tell, the list is empty."""
    try:
        if root == NET_CLASS and platform.system() == "Darwin":
            found = parse_hardware_ports(_output("networksetup", "-listallhardwareports"))
            return _wired_first(found or parse_ether(_output("ifconfig")))
        found = []
        for interface in sorted(root.glob("*")):
            if interface.name.startswith(VIRTUAL_INTERFACES) or not (interface / "device").exists():
                continue  # a card has a device behind it
            try:
                kind = (interface / "type").read_text().strip()
                mac = (interface / "address").read_text().strip()
            except (OSError, UnicodeError):
                continue
            if kind == "1" and wake.valid_mac(mac):  # 1: Ethernet, as Wi-Fi also reports
                wireless = (interface / "wireless").exists() or (interface / "phy80211").exists()
                found.append((wake.parse_mac(mac), wireless))
        return _wired_first(found)
    except (OSError, ValueError, UnicodeError):
        return []


def parse_networks(text: str) -> list:
    """The `address/prefix` of each IPv4 network this computer is on, from what
    `ip -4 -o addr show up` or `ifconfig` prints; those of loopback and of interfaces that
    stay inside this computer are left out."""
    found, name = [], ""
    for line in text.splitlines():
        one_line = re.match(r"\d+:\s+([^\s:@]+)\S*\s+inet (\d+(?:\.\d+){3})/(\d+)", line)
        below = re.match(r"\s+inet (?:addr:)?(\d+(?:\.\d+){3})\s+(?:-->\s+\S+\s+)?(?:netmask |Bcast:\S+\s+Mask:)"
                         r"(0x[0-9a-fA-F]{8}|\d+(?:\.\d+){3})", line)
        header = re.match(r"([^\s:]+):?\s", line)
        if one_line:
            name, address, prefix = one_line[1], one_line[2], int(one_line[3])
        elif below:
            address, mask = below[1], below[2]
            try:
                number = int(mask, 16) if mask.startswith("0x") else int(ipaddress.IPv4Address(mask))
            except ValueError:
                continue
            ones = bin(number).count("1")
            if number != (0xFFFFFFFF << (32 - ones)) & 0xFFFFFFFF:  # not a netmask
                continue
            prefix = ones
        else:
            if header:
                name = header[1]
            continue
        internal = name.startswith(INTERNAL_INTERFACES) or INTERNAL_BRIDGE.match(name)
        if not internal and not address.startswith("127.") and 0 < prefix <= 32:
            found.append(f"{address}/{prefix}")
    return list(dict.fromkeys(found))


def local_networks() -> list:
    """The networks this computer is on, as `parse_networks` gives them; empty if it
    cannot tell."""
    return parse_networks(_output("ip", "-4", "-o", "addr", "show", "up") or _output("ifconfig"))
