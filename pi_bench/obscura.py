"""Install and run OpenNest's optional, render-enabled Obscura browser."""

import argparse
import asyncio
import hashlib
import json
import os
import platform
import shutil
import tarfile
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

VERSION = "0.2.9"
INSTALL_DIR = Path.home() / ".local" / "share" / "opennest" / "obscura"
# Standard release archives (with rendering) from the upstream v0.2.9 release.
DIGESTS = {
    "aarch64-macos": "4b3dbc9326c935954c6e7f7f119d5e0919b7e9c8647e713f415b87bd036813ca",
    "aarch64-linux": "ef709abd0ebe8f1c777c8bf6b143420a9469a4982e3426f3eb626adcf029a527",
    "x86_64-macos": "0d5a69b6a6cdecb3632df354962fe539f51640b8e0b8f79476a9134ceab817ef",
    "x86_64-linux": "c96b3997f6a9993b113d3f680d4c0799583dace51bc6329803b34d9ec9c71b25",
}


def find_executable():
    installed = INSTALL_DIR / "obscura"
    if installed.is_file() and os.access(installed, os.X_OK):
        return str(installed)
    return shutil.which("obscura")


def install(archive=None):
    arch = platform.machine().lower().replace("arm64", "aarch64")
    system = platform.system().lower().replace("darwin", "macos")
    target = f"{arch}-{system}"
    if target not in DIGESTS:
        raise ValueError(f"No pinned Obscura build for {target}.")
    INSTALL_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=INSTALL_DIR) as tmp:
        if archive is None:
            archive = Path(tmp) / "obscura.tar.gz"
            url = f"https://github.com/h4ckf0r0day/obscura/releases/download/v{VERSION}/obscura-{target}.tar.gz"
            with urlopen(url, timeout=60) as source, archive.open("wb") as output:
                shutil.copyfileobj(source, output)
        with archive.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != DIGESTS[target]:
                raise ValueError("Obscura archive checksum mismatch. Nothing was installed.")
            source.seek(0)
            with tarfile.open(fileobj=source, mode="r:gz") as release:
                for name in ("obscura-worker", "obscura"):
                    binary = Path(tmp) / name
                    with release.extractfile(name) as data, binary.open("wb") as output:
                        shutil.copyfileobj(data, output)
                    binary.chmod(0o755)
                    binary.replace(INSTALL_DIR / name)
    return INSTALL_DIR / "obscura"


@asynccontextmanager
async def serve(executable, *, startup_timeout=2):
    """Keep the CDP server private, ephemeral and owned by this bench session."""
    with TemporaryDirectory(prefix="opennest-obscura-") as directory:
        ready = Path(directory) / "ready.json"
        env = os.environ.copy()
        env.pop("OBSCURA_ALLOW_PRIVATE_NETWORK", None)
        process = await asyncio.create_subprocess_exec(
            executable, "serve", "--host", "127.0.0.1", "--port", "0",
            "--ready-file", str(ready), "--max-connections", "1", "--quiet",
            env=env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            async with asyncio.timeout(startup_timeout):
                while not ready.is_file():
                    if process.returncode is not None:
                        raise OSError("Obscura exited before it was ready.")
                    await asyncio.sleep(0.01)
            info = json.loads(ready.read_text())
            port = info.get("port")
            if (info.get("pid") != process.pid or info.get("host") != "127.0.0.1"
                    or type(port) is not int or not 0 < port < 65536):
                raise OSError("Invalid Obscura startup response.")
            yield port
        finally:
            if process.returncode is None:
                try:
                    process.terminate()
                    await asyncio.wait_for(process.wait(), timeout=1)
                except TimeoutError:
                    process.kill()
                    await process.wait()
                except ProcessLookupError:
                    pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Install the verified Obscura release for OpenNest.")
    parser.add_argument("--archive", type=Path, help="Use a downloaded release archive")
    args = parser.parse_args()
    try:
        print(f"Installed Obscura {VERSION} at {install(args.archive)}")
    except (OSError, ValueError, tarfile.TarError) as error:
        parser.error(str(error))
