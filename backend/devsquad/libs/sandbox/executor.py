"""
Sandboxed code execution.

Primary path: Docker (isolated, no network, non-root, read-only FS, resource-limited).
Fallback path: subprocess with a wall-clock timeout, used automatically if the
Docker daemon isn't reachable (e.g. local dev without Docker installed).

The Docker path runs with --network none for security, which means pytest
CANNOT be installed at container run time. Build the pre-baked image once —
see Dockerfile.sandbox — before running anything that includes test_code:
    docker build -t devsquad-sandbox -f Dockerfile.sandbox .

IMPORTANT: the subprocess fallback is NOT a real security sandbox — it only
protects against runaway/infinite-loop code via a timeout. Do not rely on it
to contain malicious code. Use the Docker path for anything beyond local
experimentation.
"""
import subprocess
import tempfile
import textwrap
import os
import shutil
import logging
from dataclasses import dataclass

from devsquad.config import settings

logger = logging.getLogger("devsquad.sandbox")


@dataclass
class SandboxResult:
    success: bool
    stdout: str
    stderr: str
    exit_code: int | None
    timed_out: bool
    mode: str  # "docker" | "subprocess"


def _docker_available() -> bool:
    # SANDBOX_USE_DOCKER=false forces the subprocess path even when Docker is
    # installed (previously this setting existed but was never read).
    return settings.SANDBOX_USE_DOCKER and shutil.which("docker") is not None


def run_in_sandbox(code: str, test_code: str | None = None, timeout_seconds: int = 15) -> SandboxResult:
    if _docker_available():
        try:
            return _run_docker(code, test_code, timeout_seconds)
        except Exception as exc:  # noqa: BLE001 - fall back deliberately on any docker failure
            logger.warning("Docker sandbox failed (%s); falling back to subprocess sandbox", exc)
    return _run_subprocess(code, test_code, timeout_seconds)


def run_in_workspace(
    workspace_dir: str,
    command: str,
    extra_files: dict[str, str] | None = None,
    stdin: str | None = None,
    timeout_seconds: int = 15,
) -> SandboxResult:
    """
    Runs `command` against a throwaway COPY of the task workspace (minus .git),
    optionally overlaying extra files (e.g. a generated pytest file). This is
    what lets validation exercise real multi-file projects — imports between
    workspace files just work — instead of the old single hardcoded
    solution.py. `stdin`, when given, is piped to the process so interactive
    programs (input()-based) can be tested with sample input.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        workdir = os.path.join(tmpdir, "ws")
        if workspace_dir and os.path.isdir(workspace_dir):
            shutil.copytree(workspace_dir, workdir, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        else:
            os.makedirs(workdir, exist_ok=True)
        for rel_path, content in (extra_files or {}).items():
            target = os.path.join(workdir, rel_path)
            os.makedirs(os.path.dirname(target) or workdir, exist_ok=True)
            with open(target, "w", encoding="utf-8") as f:
                f.write(content)

        if _docker_available():
            try:
                return _exec_docker(workdir, command, stdin, timeout_seconds)
            except Exception as exc:  # noqa: BLE001 - fall back deliberately on any docker failure
                logger.warning("Docker sandbox failed (%s); falling back to subprocess sandbox", exc)
        return _exec_subprocess(workdir, command, stdin, timeout_seconds)


def _exec_docker(workdir: str, command: str, stdin: str | None, timeout_seconds: int) -> SandboxResult:
    docker_cmd = [
        "docker", "run", "--rm", "-i",
        "--network", "none",
        "--memory", "256m",
        "--cpus", "1",
        "--read-only",
        "--tmpfs", "/tmp:rw,size=32m",
        "--user", "1000:1000",
        "--cap-drop", "ALL",
        "-v", f"{workdir}:/work:ro",
        "-w", "/work",
        "devsquad-sandbox",
        "sh", "-c", command,
    ]
    try:
        proc = subprocess.run(
            docker_cmd, capture_output=True, text=True, timeout=timeout_seconds,
            encoding="utf-8", errors="replace", input=stdin,
        )
        return SandboxResult(
            success=(proc.returncode == 0), stdout=proc.stdout, stderr=proc.stderr,
            exit_code=proc.returncode, timed_out=False, mode="docker",
        )
    except subprocess.TimeoutExpired as exc:
        return SandboxResult(
            success=False, stdout=_decode(exc.stdout), stderr=_decode(exc.stderr) + "\n[TIMED OUT]",
            exit_code=None, timed_out=True, mode="docker",
        )


def _exec_subprocess(workdir: str, command: str, stdin: str | None, timeout_seconds: int) -> SandboxResult:
    try:
        proc = subprocess.run(
            command, shell=True, cwd=workdir, capture_output=True, text=True,
            timeout=timeout_seconds, encoding="utf-8", errors="replace", input=stdin,
        )
        return SandboxResult(
            success=(proc.returncode == 0), stdout=proc.stdout, stderr=proc.stderr,
            exit_code=proc.returncode, timed_out=False, mode="subprocess",
        )
    except subprocess.TimeoutExpired as exc:
        return SandboxResult(
            success=False, stdout=_decode(exc.stdout), stderr=_decode(exc.stderr) + "\n[TIMED OUT]",
            exit_code=None, timed_out=True, mode="subprocess",
        )


def _decode(value) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value or ""


def _run_docker(code: str, test_code: str | None, timeout_seconds: int) -> SandboxResult:
    with tempfile.TemporaryDirectory() as tmpdir:
        _write_files(tmpdir, code, test_code)
        cmd = _build_run_command(test_code)

        docker_cmd = [
            "docker", "run", "--rm",
            "--network", "none",
            "--memory", "256m",
            "--cpus", "1",
            "--read-only",
            "--tmpfs", "/tmp:rw,size=32m",
            "--user", "1000:1000",
            "--cap-drop", "ALL",
            "-v", f"{tmpdir}:/work:ro",
            "-w", "/work",
            "devsquad-sandbox",  # pre-built via Dockerfile.sandbox — has pytest baked in, no network needed at runtime
            "sh", "-c", cmd,
        ]
        try:
            proc = subprocess.run(
                docker_cmd, capture_output=True, text=True, timeout=timeout_seconds,
                encoding="utf-8", errors="replace"
            )
            return SandboxResult(
                success=(proc.returncode == 0), stdout=proc.stdout, stderr=proc.stderr,
                exit_code=proc.returncode, timed_out=False, mode="docker",
            )
        except subprocess.TimeoutExpired as exc:
            stdout = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            stderr = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            return SandboxResult(
                success=False, stdout=stdout, stderr=stderr + "\n[TIMED OUT]",
                exit_code=None, timed_out=True, mode="docker",
            )


def _run_subprocess(code: str, test_code: str | None, timeout_seconds: int) -> SandboxResult:
    with tempfile.TemporaryDirectory() as tmpdir:
        _write_files(tmpdir, code, test_code)
        cmd = _build_run_command(test_code)
        try:
            proc = subprocess.run(
                cmd, shell=True, cwd=tmpdir, capture_output=True, text=True,
                timeout=timeout_seconds, encoding="utf-8", errors="replace"
            )
            return SandboxResult(
                success=(proc.returncode == 0), stdout=proc.stdout, stderr=proc.stderr,
                exit_code=proc.returncode, timed_out=False, mode="subprocess",
            )
        except subprocess.TimeoutExpired as exc:
            stdout = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            stderr = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            return SandboxResult(
                success=False, stdout=stdout, stderr=stderr + "\n[TIMED OUT]",
                exit_code=None, timed_out=True, mode="subprocess",
            )


def _write_files(tmpdir: str, code: str, test_code: str | None) -> None:
    with open(os.path.join(tmpdir, "solution.py"), "w", encoding="utf-8") as f:
        f.write(textwrap.dedent(code))
    if test_code:
        with open(os.path.join(tmpdir, "test_solution.py"), "w", encoding="utf-8") as f:
            f.write(textwrap.dedent(test_code))


def _build_run_command(test_code: str | None) -> str:
    if test_code:
        # -p no:cacheprovider: skip writing .pytest_cache, since /work is mounted
        # read-only in the Docker path — without this, pytest still runs the
        # tests fine but emits a confusing "could not create cache path" warning.
        return "python -m pytest test_solution.py -v -p no:cacheprovider"
    return "python solution.py"
