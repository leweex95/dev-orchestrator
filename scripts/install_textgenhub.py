"""Install the released TextGenHub package's locked Node dependencies."""

import importlib.util
import os
import shutil
import subprocess


def main():
    spec = importlib.util.find_spec("textgenhub")
    if not spec or not spec.submodule_search_locations:
        raise SystemExit("Run uv sync --locked --extra textgenhub first")
    root = next(iter(spec.submodule_search_locations))
    npm = shutil.which("npm")
    if not npm:
        raise SystemExit("npm is required")
    env = {**os.environ, "PUPPETEER_SKIP_DOWNLOAD": "true"}
    subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=root, env=env, check=True)
    from dev_orchestrator.providers.textgenhub import check_textgenhub_compatibility

    check_textgenhub_compatibility()


if __name__ == "__main__":
    main()
