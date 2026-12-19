from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def find_bun() -> str:
    found = shutil.which("bun")
    if found:
        return found
    exe = "bun.exe" if sys.platform == "win32" else "bun"
    candidate = Path.home() / ".bun" / "bin" / exe
    if candidate.is_file():
        return str(candidate)
    raise FileNotFoundError("未找到 bun 可执行文件，请先安装 Bun (https://bun.sh)")


def find_source(explicit: str | None) -> Path:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    env_dir = os.environ.get("ALLPARSE_SOURCE_DIR", "").strip()
    if env_dir:
        candidates.append(Path(env_dir))
    candidates.extend([
        REPO.parent / "ALLParse",
        REPO / "ALLParse",
        Path("g:/antigravitywork/ALLParse"),
    ])
    for candidate in candidates:
        if (candidate / "src" / "index.ts").is_file():
            return candidate.resolve()
    raise FileNotFoundError(
        "未找到 ALLParse 源码目录，请通过 --source 或环境变量 ALLPARSE_SOURCE_DIR 指定"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="使用 bun build --compile 打包 ALLParse Sidecar")
    parser.add_argument("--source", help="ALLParse 源码目录路径")
    parser.add_argument(
        "--outfile",
        default=str(REPO / "bin" / ("allparse-server.exe" if sys.platform == "win32" else "allparse-server")),
        help="输出可执行文件路径",
    )
    parser.add_argument("--skip-install", action="store_true", help="跳过 bun install")
    args = parser.parse_args()

    bun = find_bun()
    source = find_source(args.source)
    outfile = Path(args.outfile).resolve()
    outfile.parent.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    env.setdefault("PUPPETEER_SKIP_DOWNLOAD", "true")

    if not args.skip_install and not (source / "node_modules").is_dir():
        print(f"Installing ALLParse dependencies in {source}...")
        subprocess.run([bun, "install", "--frozen-lockfile"], cwd=source, env=env, check=True)

    print(f"Compiling ALLParse from {source} -> {outfile}...")
    subprocess.run(
        [bun, "build", "./src/index.ts", "--compile", "--outfile", str(outfile)],
        cwd=source,
        env=env,
        check=True,
    )
    print(f"Built ALLParse sidecar: {outfile}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
