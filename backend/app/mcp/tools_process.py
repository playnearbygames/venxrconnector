"""Starts the tool services (Meta, Google Ads, and one process for every other platform's connector) as private
child processes on 127.0.0.1 and restarts them if they crash."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from app.core.config import get_settings
from app.mcp import connectors_client
from app.mcp.tools_client import reachable

log = logging.getLogger("venxr.tools")


@dataclass
class _Spec:
    platform: str  # meta | google | connectors (every other platform, one process)
    directory: Path
    env: dict[str, str]
    script: str = "server.py"


_procs: dict[str, asyncio.subprocess.Process] = {}
_tasks: list[asyncio.Task] = []
_stopping = False


def _specs() -> list[_Spec]:
    s = get_settings()
    specs = [
        _Spec(
            "meta",
            s.tools_dir / "meta_tools",
            {"META_TOOLS_HOST": "127.0.0.1", "META_TOOLS_PORT": str(s.meta_tools_port)},
        )
    ]
    if s.enable_google:
        specs.append(
            _Spec(
                "google",
                s.tools_dir / "google_tools",
                {"GOOGLE_TOOLS_HOST": "127.0.0.1", "GOOGLE_TOOLS_PORT": str(s.google_tools_port)},
            )
        )
    specs.append(
        _Spec(
            "connectors",
            s.tools_dir / "connectors",
            {
                "CONNECTORS_HOST": "127.0.0.1",
                "CONNECTORS_PORT": str(s.connectors_port),
                "MCP_INTERNAL_KEY": s.connectors_key,
            },
            "host.py",
        )
    )
    return [x for x in specs if (x.directory / x.script).exists()]


async def _pipe(platform: str, stream: asyncio.StreamReader) -> None:
    while line := await stream.readline():
        text = line.decode(errors="replace").rstrip()
        if text and " INFO " not in text:  # keep warnings and errors, drop per-request access noise
            log.info("[%s-tools] %s", platform, text)


async def _supervise(spec: _Spec) -> None:
    """Runs one tool service, restarting it with exponential backoff (1s … 60s) if it exits."""
    failures = 0
    image_dir = Path(tempfile.gettempdir()) / f"venxr_{spec.platform}_images"
    image_dir.mkdir(exist_ok=True)
    while not _stopping:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-B",
            spec.script,
            cwd=spec.directory,
            env={
                **os.environ,
                **spec.env,
                "ALLOWED_IMAGE_DIR": str(image_dir),
                "PYTHONUNBUFFERED": "1",
                "PYTHONIOENCODING": "utf-8",
            },
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        _procs[spec.platform] = proc
        log.info("[%s-tools] started (pid %s)", spec.platform, proc.pid)
        started = asyncio.get_running_loop().time()
        assert proc.stdout is not None
        await _pipe(spec.platform, proc.stdout)
        code = await proc.wait()
        if _stopping:
            return
        failures = 0 if asyncio.get_running_loop().time() - started > 300 else failures + 1
        delay = min(60, 2 ** min(failures, 6))
        log.error("[%s-tools] exited (code %s); restarting in %ss", spec.platform, code, delay)
        await asyncio.sleep(delay)


async def start_tool_services() -> None:
    global _stopping
    _stopping = False
    for spec in _specs():
        if await (connectors_client.reachable() if spec.platform == "connectors" else reachable(spec.platform)):
            log.info("[%s-tools] already running, using it", spec.platform)
            continue
        _tasks.append(asyncio.create_task(_supervise(spec), name=f"{spec.platform}-tools"))


async def stop_tool_services() -> None:
    global _stopping
    _stopping = True
    for proc in _procs.values():
        if proc.returncode is None:
            proc.terminate()
    for proc in _procs.values():
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except TimeoutError:
            proc.kill()
    for t in _tasks:
        t.cancel()
    _procs.clear()
    _tasks.clear()
