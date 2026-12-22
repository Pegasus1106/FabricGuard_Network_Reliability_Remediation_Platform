"""Command transport into lab containers.

All management access goes through `docker exec`, which never touches the lab
data plane. Tests substitute FakeRunner to feed recorded or broken output.
"""
from __future__ import annotations

import shlex
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Iterable


@dataclass
class ExecResult:
    container: str
    cmd: list[str]
    rc: int
    stdout: str
    stderr: str
    duration_s: float
    started_at: float

    @property
    def ok(self) -> bool:
        return self.rc == 0


class Runner:
    def run(self, container: str, cmd: list[str], timeout: float = 15.0,
            input: str | None = None) -> ExecResult:  # pragma: no cover
        raise NotImplementedError

    def sh(self, container: str, script: str, timeout: float = 15.0) -> ExecResult:
        return self.run(container, ["bash", "-c", script], timeout=timeout)

    def vtysh(self, container: str, *commands: str, timeout: float = 15.0) -> ExecResult:
        cmd = ["vtysh"]
        for c in commands:
            cmd += ["-c", c]
        return self.run(container, cmd, timeout=timeout)

    def parallel(self, jobs: Iterable[tuple[str, Callable[[], object]]], workers: int = 8) -> dict[str, object]:
        jobs = list(jobs)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {key: pool.submit(fn) for key, fn in jobs}
            return {key: f.result() for key, f in futures.items()}


class DockerRunner(Runner):
    def __init__(self, docker: str = "docker"):
        self.docker = docker

    def run(self, container: str, cmd: list[str], timeout: float = 15.0,
            input: str | None = None) -> ExecResult:
        start = time.time()
        t0 = time.monotonic()
        args = [self.docker, "exec"] + (["-i"] if input is not None else []) + [container, *cmd]
        try:
            proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout, input=input)
            rc, out, err = proc.returncode, proc.stdout, proc.stderr
        except subprocess.TimeoutExpired as exc:
            rc, out, err = 124, exc.stdout or "", f"timeout after {timeout}s"
            if isinstance(out, bytes):
                out = out.decode(errors="replace")
        except FileNotFoundError as exc:
            rc, out, err = 127, "", str(exc)
        return ExecResult(container, cmd, rc, out, err, time.monotonic() - t0, start)

    def docker_cmd(self, *args: str, timeout: float = 60.0) -> subprocess.CompletedProcess:
        return subprocess.run([self.docker, *args], capture_output=True, text=True, timeout=timeout)


class FakeRunner(Runner):
    """Maps (container, command string) to canned results for unit tests."""

    def __init__(self, responses: dict[tuple[str, str], tuple[int, str] | Callable[[], tuple[int, str]]] | None = None,
                 default: tuple[int, str] = (1, "")):
        self.responses = responses or {}
        self.default = default
        self.calls: list[tuple[str, str]] = []
        self.inputs: list[str | None] = []

    def run(self, container: str, cmd: list[str], timeout: float = 15.0,
            input: str | None = None) -> ExecResult:
        key = shlex.join(cmd)
        self.calls.append((container, key))
        self.inputs.append(input)
        resp = self.responses.get((container, key))
        if resp is None:
            # allow prefix matches for long commands
            for (c, k), v in self.responses.items():
                if c == container and k.endswith("*") and key.startswith(k[:-1]):
                    resp = v
                    break
        if resp is None:
            resp = self.default
        if callable(resp):
            resp = resp()
        rc, out = resp
        return ExecResult(container, cmd, rc, out, "" if rc == 0 else out, 0.0, time.time())
