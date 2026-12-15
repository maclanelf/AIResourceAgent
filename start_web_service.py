from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent


def main() -> int:
    if sys.version_info < (3, 10):
        print(f"[AIResourceAgent] Python 3.10 or later is required; found {sys.version.split()[0]}.")
        return 1

    env_file = ROOT / ".env"
    example_file = ROOT / ".env.example"
    if not env_file.exists() and example_file.exists():
        shutil.copyfile(example_file, env_file)

    try:
        import fastapi  # noqa: F401
        import uvicorn  # noqa: F401
        import aira.web  # noqa: F401
    except Exception:
        print("[AIResourceAgent] Web dependencies are missing; installing requirements.txt...")
        result = subprocess.run(
            [sys.executable, "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")],
            cwd=ROOT,
            check=False,
        )
        if result.returncode:
            print("[AIResourceAgent] Dependency installation failed.")
            return result.returncode
        try:
            import fastapi  # noqa: F401
            import uvicorn  # noqa: F401
            import aira.web  # noqa: F401
        except Exception as exc:
            print(f"[AIResourceAgent] Web dependencies still cannot be loaded: {type(exc).__name__}: {exc}")
            return 1

    try:
        from aira.config import Settings

        Settings()
    except Exception as exc:
        print(f"[AIResourceAgent] Configuration check failed: {type(exc).__name__}: {exc}")
        return 1

    try:
        from aira.web import ensure_running

        started = ensure_running()
    except Exception as exc:
        print(f"[AIResourceAgent] Web service startup failed: {type(exc).__name__}: {exc}")
        return 1

    print("[AIResourceAgent] Web service started." if started else "[AIResourceAgent] Web service is already running.")
    print("[AIResourceAgent] URL: http://127.0.0.1:8765")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
