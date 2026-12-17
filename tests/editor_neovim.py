"""Real clean-profile smoke: python3 tests/editor_neovim.py /path/to/nvim /path/to/plain."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def smoke(nvim, compiler):
    nvim = Path(nvim).absolute()
    compiler = Path(compiler).absolute()
    with TemporaryDirectory(prefix="plain-neovim-") as td:
        root = Path(td)
        home = root / "home"
        home.mkdir()
        env = dict(os.environ, HOME=str(home), PLAIN_NO_UPDATE_CHECK="1", NVIM_APPNAME="nvim")
        for key in ("CONFIG", "DATA", "CACHE", "STATE"):
            path = root / key.lower()
            path.mkdir()
            env["XDG_" + key + "_HOME"] = str(path)
        for key in ("VIMINIT", "EXINIT", "NVIM", "NVIM_LISTEN_ADDRESS", "VIM"):
            env.pop(key, None)
        package = Path(env["XDG_DATA_HOME"]) / "nvim/site/pack/plain/start/plain"
        shutil.copytree(ROOT / "editors/neovim", package)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
        (bin_dir / "plain").symlink_to(compiler)
        project = root / "project"
        project.mkdir()
        (project / ".git").mkdir()  # An explicit fixture root, independent of ancestor repositories.
        fixture = project / "dispatch.eng"
        shutil.copyfile(ROOT / "tests/fixtures/editor_preview/dispatch.eng", fixture)
        sample = fixture.read_bytes()
        (project / "control.txt").write_bytes(sample)
        env["PLAIN_NVIM_PROBE"] = str(ROOT / "tests/editor_neovim_lsp.lua")
        init = root / "init.lua"
        init.write_text("-- intentionally empty\n", encoding="ascii")
        p = subprocess.run(
            [str(nvim), "--headless", "-u", str(init), str(fixture), "-c",
             "lua dofile(vim.env.PLAIN_NVIM_PROBE)"],
            cwd=project, env=env, timeout=25, capture_output=True, text=True,
        )
        assert p.returncode == 0, (p.stdout, p.stderr)
        # Headless Neovim writes editor messages to stderr.
        report = json.loads((p.stdout + p.stderr).strip())
        assert report["filetype"] == "plain" and report["completion"] == "contact name" and report["cleared"]
        assert fixture.read_bytes() == sample and not (project / "plain.lock").exists()
        print(json.dumps(report, sort_keys=True, ensure_ascii=False))


if __name__ == "__main__":
    smoke(*sys.argv[1:])
