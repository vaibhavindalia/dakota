"""
Status check utility for Dakota Financial Intelligence Platform.
Checks availability of:
  - Port 8000 (Backend API)
  - Port 3000 (Frontend Web UI)
  - Telegram Shell Builder process (channel_reader.py)
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

try:
    import psutil
except ImportError:
    psutil = None


def is_port_listening(port: int) -> tuple[bool, int | None, str | None]:
    if psutil:
        try:
            conns = psutil.net_connections(kind="tcp")
        except Exception:
            conns = []
        for conn in conns:
            if conn.laddr and conn.laddr.port == port and conn.status == psutil.CONN_LISTEN:
                pid = conn.pid
                name = None
                if pid:
                    try:
                        name = psutil.Process(pid).name()
                    except Exception:
                        pass
                return True, pid, name

    # Fallback for non-elevated Windows terminals where psutil.net_connections may fail
    try:
        out = subprocess.check_output(
            ["netstat", "-ano"],
            shell=False,
            text=True,
            stderr=subprocess.DEVNULL,
        )
        port_token = f":{port} "
        for line in out.strip().splitlines():
            if port_token in line and "LISTENING" in line:
                parts = line.strip().split()
                if parts and parts[-1].isdigit():
                    pid = int(parts[-1])
                    name = None
                    if psutil:
                        try:
                            name = psutil.Process(pid).name()
                        except Exception:
                            pass
                    return True, pid, name
    except Exception:
        pass

    return False, None, None


def is_telegram_running() -> tuple[bool, int | None]:
    if not psutil:
        return False, None
    for proc in psutil.process_iter(["pid", "cmdline"]):
        try:
            pid = proc.info["pid"]
            if pid == os.getpid():
                continue
            cmdline = proc.info.get("cmdline") or []
            if any("channel_reader.py" in arg for arg in cmdline):
                return True, pid
        except Exception:
            continue
    return False, None


def is_http_healthy(url: str, timeout: float = 2.0) -> bool:
    try:
        import urllib.request
        req = urllib.request.Request(url, headers={"User-Agent": "DakotaStatusCheck/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status in (200, 307, 308)
    except Exception:
        return False


def main() -> None:
    arg = sys.argv[1].lower() if len(sys.argv) > 1 else "summary"

    if arg == "backend":
        healthy = is_http_healthy("http://127.0.0.1:8000/health", timeout=1.5)
        sys.exit(0 if healthy else 1)

    if arg == "frontend":
        f_listen, _, _ = is_port_listening(3000)
        if f_listen:
            sys.exit(0)
        healthy = is_http_healthy("http://127.0.0.1:3000", timeout=1.5)
        sys.exit(0 if healthy else 1)

    if arg == "telegram":
        t_running, _ = is_telegram_running()
        sys.exit(0 if t_running else 1)

    b_listen, b_pid, _ = is_port_listening(8000)
    f_listen, f_pid, _ = is_port_listening(3000)
    t_running, t_pid = is_telegram_running()

    tg_enabled = False
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from src.security.config_guard import is_telegram_enabled
        tg_enabled = is_telegram_enabled()
    except Exception:
        pass

    b_healthy = is_http_healthy("http://127.0.0.1:8000/health", timeout=1.5)
    b_str = (
        f"ONLINE (PID {b_pid}, HEALTHY)" if (b_listen and b_healthy)
        else ("ONLINE (HEALTHY)" if b_healthy else (f"LISTENING (PID {b_pid})" if b_listen else "OFFLINE"))
    )
    tg_str = (
        f"ACTIVE (PID {t_pid})" if t_running
        else ("INACTIVE (ENABLED)" if tg_enabled else "DISABLED (TELEGRAM_ENABLED=false)")
    )
    print(f"Backend  (8000): {b_str}")
    print(f"Frontend (3000): {'ONLINE (PID ' + str(f_pid) + ')' if f_listen else 'OFFLINE'}")
    print(f"Telegram Stream: {tg_str}")


if __name__ == "__main__":
    main()
