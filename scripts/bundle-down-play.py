from pathlib import Path

from PyInstaller.__main__ import run
from qfluentwidgets._rc import RCC_PATH

from deploy import REPO, copyPacks, findIncludes


def main() -> None:
    work = REPO / "build" / "windows"
    work.mkdir(parents=True, exist_ok=True)
    assets = REPO / "app" / "assets"
    packages, modules = findIncludes()
    run([
        "--name=DownPlay", "--onedir", "--contents-directory=.",
        "--windowed", "--noconfirm", "--noupx",
        f"--distpath={work}", f"--workpath={work / 'work'}", f"--specpath={work}",
        f"--icon={assets / 'logo.ico'}",
        f"--add-data={assets / 'resources.rcc'}:app/assets",
        f"--add-data={assets / 'file_icons'}:app/assets/file_icons",
        f"--add-data={Path(RCC_PATH)}:qfluentwidgets/_rc",
        "--collect-all=desktop_notifier",
        "--copy-metadata=aioftp",
        *(f"--collect-submodules={name}" for name in packages),
        *(f"--hidden-import={name}" for name in modules),
        str(REPO / "Ghost-Downloader-3.py"),
    ])
    copyPacks(work / "DownPlay" / "features")
    sidecar = REPO / "bin" / "allparse-server.exe"
    if sidecar.is_file():
        targetBin = work / "DownPlay" / "bin"
        targetBin.mkdir(parents=True, exist_ok=True)
        import shutil
        shutil.copy2(sidecar, targetBin / sidecar.name)


if __name__ == "__main__":
    main()
