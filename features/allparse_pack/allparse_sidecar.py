from __future__ import annotations

import asyncio
import atexit
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from loguru import logger

from app.config.paths import APP_DATA_DIR, EXECUTABLE_DIR
from app.signal import Signal

from .allparse_client import AllParseClient, AllParseError

HEALTH_POLL_INTERVAL = 0.25
HEALTH_TIMEOUT_SECONDS = 10.0
STOP_TIMEOUT_SECONDS = 2.0


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        return int(sock.getsockname()[1])


def _load_dotenv(env_file: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_file.is_file():
        return values
    try:
        for raw_line in env_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip().strip("\"'")
            if key:
                values[key] = val
    except OSError as e:
        logger.warning("读取 ALLParse .env 失败 {}: {}", env_file, e)
    return values


def _find_bun() -> str:
    found = shutil.which("bun")
    if found:
        return found
    exe = "bun.exe" if sys.platform == "win32" else "bun"
    candidate = Path.home() / ".bun" / "bin" / exe
    return str(candidate) if candidate.is_file() else ""


class AllParseSidecarManager:
    """线程安全的 ALLParse 本地伴随进程与远程服务管理器。"""

    statusChanged = Signal()

    def __init__(self, config_dir: Path | None = None) -> None:
        self._lock = threading.RLock()
        self._async_lock: asyncio.Lock | None = None
        self._config_dir = config_dir or (APP_DATA_DIR / "allparse")
        self._proc: subprocess.Popen | None = None
        self._port: int = 0
        self._proxy_secret: str = secrets.token_hex(32)
        self._mode: str = "sidecar"  # "sidecar" | "remote" | "disabled"
        self._remote_url: str = ""
        self._api_key: str = ""
        self._state: str = "stopped"  # "stopped" | "starting" | "running" | "error" | "disabled"
        self._last_error: str = ""
        self._platforms: list[dict[str, Any]] = []
        self._atexit_registered = False

    @property
    def config_dir(self) -> Path:
        self._config_dir.mkdir(parents=True, exist_ok=True)
        return self._config_dir

    @property
    def mode(self) -> str:
        with self._lock:
            return self._mode

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    @property
    def last_error(self) -> str:
        with self._lock:
            return self._last_error

    @property
    def base_url(self) -> str:
        with self._lock:
            if self._mode == "remote":
                return self._remote_url.rstrip("/")
            if self._mode == "sidecar" and self._port > 0:
                return f"http://127.0.0.1:{self._port}"
            return ""

    @property
    def proxy_secret(self) -> str:
        with self._lock:
            return self._proxy_secret if self._mode == "sidecar" else ""

    @property
    def platforms(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._platforms)

    @property
    def platform_names(self) -> list[str]:
        return [str(p.get("platform")) for p in self.platforms if p.get("platform")]

    @property
    def platform_hosts(self) -> set[str]:
        hosts: set[str] = set()
        for item in self.platforms:
            for h in item.get("hosts") or ():
                if isinstance(h, str) and h.strip():
                    hosts.add(h.strip().lower())
        return hosts

    def is_running(self) -> bool:
        with self._lock:
            if self._mode == "disabled":
                return False
            if self._mode == "remote":
                return self._state == "running" and bool(self._remote_url)
            return self._state == "running" and self._proc is not None and self._proc.poll() is None

    def build_client(self, timeout: int = 25) -> AllParseClient:
        with self._lock:
            return AllParseClient(
                base_url=self.base_url,
                api_key=self._api_key if self._mode == "remote" else "",
                proxy_secret=self._proxy_secret if self._mode == "sidecar" else "",
                timeout=timeout,
            )

    def _get_async_lock(self) -> asyncio.Lock:
        if self._async_lock is None:
            self._async_lock = asyncio.Lock()
        return self._async_lock

    def _set_state(self, state: str, error: str = "") -> None:
        with self._lock:
            self._state = state
            self._last_error = error
        self.statusChanged.emit()

    def _resolve_launch_command(self) -> tuple[list[str], Path] | None:
        exe_name = "allparse-server.exe" if sys.platform == "win32" else "allparse-server"
        candidates = [
            EXECUTABLE_DIR / "bin" / exe_name,
            Path.cwd() / "bin" / exe_name,
            Path(__file__).resolve().parents[2] / "bin" / exe_name,
        ]
        for binary in candidates:
            if binary.is_file():
                return [str(binary.resolve())], self.config_dir

        # 开发模式回退：直接用 bun run 启动源码
        bun = _find_bun()
        if not bun:
            return None
        source_candidates = []
        env_src = os.environ.get("ALLPARSE_SOURCE_DIR", "").strip()
        if env_src:
            source_candidates.append(Path(env_src))
        repo_root = Path(__file__).resolve().parents[2]
        source_candidates.extend([
            repo_root.parent / "ALLParse",
            repo_root / "ALLParse",
            Path("g:/antigravitywork/ALLParse"),
        ])
        for src in source_candidates:
            if (src / "src" / "index.ts").is_file():
                return [bun, "run", "src/index.ts"], src.resolve()
        return None

    async def configure(self, mode: str, remote_url: str = "", api_key: str = "") -> bool:
        async with self._get_async_lock():
            with self._lock:
                self._mode = mode
                self._remote_url = remote_url.strip().rstrip("/")
                self._api_key = api_key.strip()

            self.stop()
            if mode == "disabled":
                with self._lock:
                    self._platforms = []
                self._set_state("disabled")
                return True
            if mode == "remote":
                return await self._probe_remote_locked()
            return await self._start_sidecar_locked()

    async def ensure_ready(self) -> AllParseClient:
        if self.mode == "disabled":
            raise AllParseError("SERVICE_UNAVAILABLE", "ALLParse 解析引擎已禁用，可在设置中启用")
        if self.is_running():
            return self.build_client()
        async with self._get_async_lock():
            if self.is_running():
                return self.build_client()
            if self._mode == "remote":
                ok = await self._probe_remote_locked()
            else:
                ok = await self._start_sidecar_locked()
            if not ok:
                raise AllParseError(
                    "SERVICE_UNAVAILABLE",
                    self._last_error or "ALLParse 服务未就绪，请检查设置或重启服务",
                )
            return self.build_client()

    async def restart(self) -> bool:
        async with self._get_async_lock():
            self.stop()
            if self._mode == "disabled":
                self._set_state("disabled")
                return False
            if self._mode == "remote":
                return await self._probe_remote_locked()
            return await self._start_sidecar_locked()

    async def _probe_remote_locked(self) -> bool:
        if not self._remote_url:
            with self._lock:
                self._platforms = []
            self._set_state("error", "未配置远程 ALLParse 服务地址")
            return False

        self._set_state("starting")
        client = self.build_client(timeout=5)
        if not await client.health_check(timeout=5):
            with self._lock:
                self._platforms = []
            self._set_state("error", f"无法连接到远程服务 {self._remote_url}")
            return False

        platforms = await client.get_platforms(timeout=5)
        with self._lock:
            self._platforms = platforms
        self._set_state("running")
        logger.info("ALLParse 远程服务已就绪: {} ({} 个平台)", self._remote_url, len(platforms))
        return True

    async def _start_sidecar_locked(self) -> bool:
        resolved = self._resolve_launch_command()
        if resolved is None:
            self._set_state("error", "未找到 bin/allparse-server 可执行文件，也未检测到开发源码")
            return False

        cmd, cwd = resolved
        port = _find_free_port()
        config_dir = self.config_dir
        dotenv_values = _load_dotenv(config_dir / ".env")
        proxy_secret = dotenv_values.get("PROXY_SECRET") or secrets.token_hex(32)

        env = os.environ.copy()
        env.update(dotenv_values)
        env["HOST"] = "127.0.0.1"
        env["PORT"] = str(port)
        env["REQUIRE_API_KEY"] = "false"
        env["PROXY_SECRET"] = proxy_secret
        env.setdefault("SETTINGS_FILE", str(config_dir / "settings.json"))
        env.setdefault("LOG_LEVEL", "warn")

        popen_kwargs: dict[str, Any] = {
            "cwd": str(cwd),
            "env": env,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.PIPE,
        }
        if sys.platform == "win32":
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = subprocess.SW_HIDE
            popen_kwargs["startupinfo"] = si
            popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

        self._set_state("starting")
        try:
            proc = subprocess.Popen(cmd, **popen_kwargs)
        except OSError as e:
            self._set_state("error", f"启动 ALLParse 进程失败：{e}")
            return False

        with self._lock:
            self._proc = proc
            self._port = port
            self._proxy_secret = proxy_secret
            if not self._atexit_registered:
                atexit.register(self.stop)
                self._atexit_registered = True

        client = self.build_client(timeout=3)
        deadline = asyncio.get_running_loop().time() + HEALTH_TIMEOUT_SECONDS
        while asyncio.get_running_loop().time() < deadline:
            if proc.poll() is not None:
                stderr_text = ""
                if proc.stderr:
                    try:
                        stderr_text = proc.stderr.read().decode("utf-8", errors="ignore").strip()[-240:]
                    except OSError:
                        pass
                self.stop()
                self._set_state("error", f"ALLParse 进程提前退出 (code={proc.returncode}): {stderr_text or '无错误输出'}")
                return False
            if await client.health_check(timeout=2):
                platforms = await client.get_platforms(timeout=5)
                with self._lock:
                    self._platforms = platforms
                self._set_state("running")
                logger.info("ALLParse Sidecar 已就绪: http://127.0.0.1:{} ({} 个平台)", port, len(platforms))
                return True
            await asyncio.sleep(HEALTH_POLL_INTERVAL)

        self.stop()
        self._set_state("error", "ALLParse Sidecar 启动超时（10 秒内 /health 未就绪）")
        return False

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            self._port = 0

        if proc is None:
            return

        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=STOP_TIMEOUT_SECONDS)
                except subprocess.TimeoutExpired:
                    logger.warning("ALLParse Sidecar 终止超时，强制 kill (pid={})", proc.pid)
                    proc.kill()
                    try:
                        proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        pass
        except OSError as e:
            logger.debug("停止 ALLParse 进程时忽略异常: {}", e)
        finally:
            if proc.stderr:
                try:
                    proc.stderr.close()
                except OSError:
                    pass
            with self._lock:
                if self._state != "disabled":
                    self._state = "stopped"
            self.statusChanged.emit()
