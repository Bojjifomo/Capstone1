"""Bridge to the Node executor (ethers), which holds the key and signs.

The key (RH_PRIVATE_KEY) is handed to the Node process in its environment; Python and the
browser only ever see the address that comes back.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

EXECUTOR = Path(__file__).resolve().parent / "executor"
USAGE_LOG = Path(__file__).resolve().parent / "data" / "rpc_usage.jsonl"


def ready() -> str | None:
    """None when the executor can run, else what is missing."""
    if not shutil.which("node"):
        return "Node.js belum ada (brew install node)"
    if not (EXECUTOR / "node_modules" / "ethers").exists():
        import shlex
        return f"jalanin sekali: cd {shlex.quote(str(EXECUTOR))} && npm install"
    return None


def last_json(stdout: str) -> dict | None:
    line = next((l for l in reversed(stdout.strip().splitlines()) if l.startswith("{")), None)
    try:
        return json.loads(line) if line else None
    except json.JSONDecodeError:
        return None


def _meter_executor(bot: str, by_host: dict, urls: list[str]) -> None:
    """Hand the executor's request counts ({label: n}) to the RPC Monitor (../rpc_monitor/meter.py).
    A label is "helius" / "alchemy" / "public" or a hostname; it is matched back to the link it came from."""
    try:
        import importlib.util
        import sys
        from urllib.parse import urlsplit
        mod = sys.modules.get("rpc_meter")
        if mod is None:
            path = Path(__file__).resolve().parents[1] / "rpc_monitor" / "meter.py"
            spec = importlib.util.spec_from_file_location("rpc_meter", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            sys.modules["rpc_meter"] = mod
        for label, n in (by_host or {}).items():
            url = next((u for u in urls if u and (label in (urlsplit(u).hostname or "") or
                        (label == "public" and u == urls[-1]))), None)
            if url:
                mod.hit(bot, url, "ok", int(n))
    except Exception:
        pass


def _log(script: str, args: list[str], res: dict) -> None:
    st = (res or {}).get("rpc")
    if not st:
        return
    try:
        from . import chain
        _meter_executor("rh_terminal", st.get("byHost"), list(reversed(chain.rpc_urls())))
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


# ---------- live activity (from dlmm-flip-terminal): jobs whose steps the executor reports while it runs ----------
# The executor writes "@@{json}" lines on stderr (executor/progress.mjs). run() reads them as they come and adds
# them to the job of the calling thread (job_context); the web shows them in its 📡 activity panel.
JOBS: dict = {}
_jobs_lock = threading.Lock()
_tls = threading.local()


def job_start(title: str, kind: str = "manual") -> dict:
    job = {"id": uuid.uuid4().hex[:10], "title": title, "kind": kind, "t0": time.time(), "steps": [], "done": False,
           "ok": None, "result": None}
    with _jobs_lock:
        JOBS[job["id"]] = job
        for jid in sorted(JOBS, key=lambda k: JOBS[k]["t0"])[:-40]:      # keep the last 40
            JOBS.pop(jid, None)
    return job


def job_step(msg: str, ok: bool | None = None, job: dict | None = None) -> None:
    job = job or getattr(_tls, "job", None)
    if job is None:
        return
    with _jobs_lock:
        job["steps"].append({"t": time.time(), "msg": str(msg)[:300], "ok": ok})
        del job["steps"][:-120]


def job_finish(job: dict, res: dict) -> None:
    with _jobs_lock:
        job["done"], job["ok"], job["result"], job["t1"] = True, bool(res.get("ok")), res, time.time()


@contextmanager
def job_context(job: dict):
    prev = getattr(_tls, "job", None)
    _tls.job = job
    try:
        yield job
    finally:
        _tls.job = prev


def job_get(jid: str) -> dict | None:
    with _jobs_lock:
        j = JOBS.get(jid)
        return json.loads(json.dumps(j, default=str)) if j else None


def jobs_view(limit: int = 12) -> list[dict]:
    with _jobs_lock:
        rows = sorted(JOBS.values(), key=lambda j: -j["t0"])[:limit]
        return [{**{k: v for k, v in j.items() if k != "result"}, "error": (j.get("result") or {}).get("error")} for j in rows]


def run(script: str, args: list[str], timeout: int = 300) -> dict:
    missing = ready()
    if missing:
        return {"ok": False, "error": missing}
    job = getattr(_tls, "job", None)
    proc = subprocess.Popen(["node", str(EXECUTOR / script), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, env=dict(os.environ), bufsize=1)
    err: list[str] = []

    def read_err():
        for line in proc.stderr:
            if line.startswith("@@"):
                try:
                    p = json.loads(line[2:])
                    job_step(p.get("msg", ""), p.get("ok"), job)
                    continue
                except ValueError:
                    pass
            err.append(line)

    reader = threading.Thread(target=read_err, daemon=True)
    reader.start()
    killed = {"v": False}

    def kill():
        killed["v"] = True
        proc.kill()

    timer = threading.Timer(timeout, kill)
    timer.start()
    try:
        out = proc.stdout.read()
        proc.wait()
    finally:
        timer.cancel()
    reader.join(timeout=5)
    if killed["v"] and not out.strip().endswith("}"):
        job_step(f"✗ {script} dihentikan setelah {timeout} detik", False, job)
        return {"ok": False, "error": f"{script} nggak selesai dalam {timeout} detik (cek tx di explorer sebelum coba lagi)"}
    res = last_json(out)
    if res is not None:
        _log(script, args, res)
        return res
    return {"ok": False, "error": ("".join(err).strip() or out.strip())[-600:]}


def key_configured() -> bool:
    return bool((os.environ.get("RH_PRIVATE_KEY") or "").strip())


_wallet_cache: dict = {}


def trade_wallet(force: bool = False) -> dict:
    """{"ok", "address"} for the key, worked out by the executor. Again when the key changes."""
    fp = hashlib.sha256(os.environ.get("RH_PRIVATE_KEY", "").encode()).hexdigest()
    hit = _wallet_cache.get("v")
    stale = not hit or hit["fp"] != fp or (not hit["res"].get("ok") and time.time() - hit["t"] > 20)
    if force or stale:
        res = run("wallet.mjs", [], timeout=60) if key_configured() else {"ok": False, "error": "no key"}
        _wallet_cache["v"] = {"fp": fp, "t": time.time(), "res": res}
    return _wallet_cache["v"]["res"]


def ladder_args(pool: str, usd: float, slices: int, top: float, bottom: float, eth_usd: float | None) -> list[str]:
    a = ["--pool", pool, "--usd", str(usd), "--slices", str(int(slices)), "--top", str(top), "--bottom", str(abs(bottom))]
    if eth_usd:
        a += ["--ethusd", str(eth_usd)]
    return a
