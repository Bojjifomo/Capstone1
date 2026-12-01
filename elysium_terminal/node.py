"""Bridge to the Node executor (ethers), which holds the key and signs.

ELYSIUM_PRIVATE_KEY is handed to Node in its environment. Python and the browser only
ever see the address that comes back. RH_PRIVATE_KEY is never read.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

EXECUTOR = Path(__file__).resolve().parent / "executor"
USAGE_LOG = Path(__file__).resolve().parent / "data" / "rpc_usage.jsonl"


def ready() -> str | None:
    if not shutil.which("node"):
        return "Node.js belum ada (brew install node)"
    if not (EXECUTOR / "node_modules" / "ethers").exists():
        import shlex
        return f"jalanin sekali: cd {shlex.quote(str(EXECUTOR))} && npm install"
    return None


def last_json(stdout: str) -> dict | None:
    line = next((ln for ln in reversed(stdout.strip().splitlines()) if ln.startswith("{")), None)
    try:
        return json.loads(line) if line else None
    except json.JSONDecodeError:
        return None


def _log(script: str, args: list[str], res: dict) -> None:
    st = (res or {}).get("rpc")
    if not st:
        return
    try:
        from . import chain
        from urllib.parse import urlsplit
        import importlib.util
        import sys
        mod = sys.modules.get("rpc_meter")
        if mod is None:
            path = Path(__file__).resolve().parents[1] / "rpc_monitor" / "meter.py"
            spec = importlib.util.spec_from_file_location("rpc_meter", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            sys.modules["rpc_meter"] = mod
        urls = list(reversed(chain.rpc_urls()))
        for label, n in (st.get("byHost") or {}).items():
            url = next((u for u in urls if u and label in (urlsplit(u).hostname or "")), None)
            if url:
                mod.hit("elysium_terminal", url, "ok", int(n))
    except Exception:
        pass
    mode = next((a[2:] for a in args if a in ("--plan", "--dry-run")), "send")
    try:
        USAGE_LOG.parent.mkdir(exist_ok=True)
        with open(USAGE_LOG, "a") as f:
            f.write(json.dumps({"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "script": script,
                                "mode": mode, "ok": res.get("ok"), **st}) + "\n")
    except OSError:
        pass


def run(script: str, args: list[str], timeout: int = 300, on_progress=None) -> dict:
    """Run one executor script. `on_progress(dict)` gets each step it reports on stderr (`@@P {...}`)
    while it runs; the answer is the last JSON line on stdout."""
    missing = ready()
    if missing:
        return {"ok": False, "error": missing}
    env = dict(os.environ)
    env.pop("RH_PRIVATE_KEY", None)     # never let the Robinhood key sign an Elysium tx by accident
    try:
        proc = subprocess.Popen(["node", str(EXECUTOR / script), *args], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=env)
    except OSError as exc:
        return {"ok": False, "error": f"node gagal jalan: {exc}"}
    errs: list[str] = []

    def pump():
        for line in proc.stderr:
            if line.startswith("@@P "):
                if on_progress:
                    try:
                        on_progress(json.loads(line[4:]))
                    except Exception:
                        pass
            else:
                errs.append(line)

    chunks: list[str] = []

    def drain():
        chunks.append(proc.stdout.read())

    # stderr and stdout each get their own reader: communicate() would also read stderr and
    # swallow progress lines before pump() sees them
    reader, writer = threading.Thread(target=pump, daemon=True), threading.Thread(target=drain, daemon=True)
    reader.start()
    writer.start()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        return {"ok": False, "error": f"{script} nggak selesai dalam {timeout} detik (cek tx di explorer sebelum coba lagi)"}
    writer.join(timeout=10)
    reader.join(timeout=5)
    out = "".join(chunks)
    res = last_json(out)
    if res is not None:
        _log(script, args, res)
        return res
    return {"ok": False, "error": ("".join(errs).strip() or out.strip())[-600:]}


def key_configured() -> bool:
    return bool((os.environ.get("ELYSIUM_PRIVATE_KEY") or "").strip())


_wallet_cache: dict = {}


def trade_wallet(force: bool = False) -> dict:
    fp = hashlib.sha256(os.environ.get("ELYSIUM_PRIVATE_KEY", "").encode()).hexdigest()
    hit = _wallet_cache.get("v")
    stale = not hit or hit["fp"] != fp or (not hit["res"].get("ok") and time.time() - hit["t"] > 20)
    if force or stale:
        res = run("wallet.mjs", [], timeout=60) if key_configured() else {"ok": False, "error": "no key"}
        _wallet_cache["v"] = {"fp": fp, "t": time.time(), "res": res}
    return _wallet_cache["v"]["res"]


def ladder_args(pool: str, usd: float, slices: int, top: float, bottom: float, hype_usd: float | None) -> list[str]:
    a = ["--pool", pool, "--usd", str(usd), "--slices", str(int(slices)), "--top", str(top), "--bottom", str(abs(bottom))]
    if hype_usd:
        a += ["--hypeusd", str(hype_usd)]
    return a
