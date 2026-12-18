"""Build a local, static browser compiler. No compiler API service is used."""
import argparse
import base64
import json
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import tempfile

from playground import EXAMPLES, examples

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "site" / "offline"
# Stack + heap + data for the compiler, enforced by Wasm itself. Emitted programs have no memory.
MAX_MEMORY = 32 * 1024 * 1024
# Keep this explicit: Check/Explain accept more syntax than the small Run target.
RUNNABLE = {"hello_plain", "fizzbuzz", "parallel", "functions", "anyjson", "exact", "money"}


def compiler_env():
    """Remove source/build-machine paths from compiler and dependency diagnostics."""
    env = os.environ.copy()
    target_flags = "CARGO_TARGET_WASM32_UNKNOWN_UNKNOWN_RUSTFLAGS"
    if "CARGO_ENCODED_RUSTFLAGS" in env:
        flags = env["CARGO_ENCODED_RUSTFLAGS"].split("\x1f") if env["CARGO_ENCODED_RUSTFLAGS"] else []
    else:
        flags = shlex.split(env.get("RUSTFLAGS", env.get(target_flags, "")))
    cargo_home = os.path.expanduser(env.get("CARGO_HOME", "~/.cargo"))
    if not os.path.isabs(cargo_home):
        cargo_home = os.path.join(ROOT, cargo_home)
    # Cargo respects the raw absolute CARGO_HOME spelling and may not remove "..".
    # Use one canonical spelling for both invocation and replacement.
    env["CARGO_HOME"] = os.path.realpath(cargo_home)
    flags += [f"--remap-path-prefix={env['CARGO_HOME']}=/cargo",
              f"--remap-path-prefix={ROOT}=/plain"]
    env["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join(flags)
    return env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new or existing static output directory")
    args = parser.parse_args()
    output = args.output.resolve()
    if output == ASSETS or ASSETS in output.parents:
        parser.error("output must be separate from the source assets")
    shipped = examples()
    if [row["name"] for row in shipped] != EXAMPLES:
        parser.error("the shipped playground example files do not match its chooser")
    rows = [{"name": row["name"], "source": row["source"], "run": row["name"] in RUNNABLE}
            for row in shipped]
    with tempfile.TemporaryDirectory(prefix="plain-browser-assets-") as target:
        # Use target-specific flags so a native build retains its ordinary behavior.
        cmd = ["cargo", "rustc", "--offline", "--locked", "--release",
               "--manifest-path", str(ROOT / "compiler-rs" / "Cargo.toml"),
               "--target", "wasm32-unknown-unknown", "--target-dir", target, "--",
               "-C", f"link-arg=--max-memory={MAX_MEMORY}", "-C", "link-arg=--strip-all"]
        subprocess.run(cmd, cwd=ROOT, env=compiler_env(), check=True)
        binary = Path(target) / "wasm32-unknown-unknown" / "release" / "plain.wasm"
        asset = {"wasm": base64.b64encode(binary.read_bytes()).decode("ascii"),
                 "worker": (ASSETS / "worker.js").read_text(encoding="utf-8"), "examples": rows}
        output.mkdir(parents=True, exist_ok=True)
        for name in ("index.html", "page.js", "offline.css"):
            shutil.copyfile(ASSETS / name, output / name)
        (output / "offline-assets.js").write_text(
            "globalThis.plainOfflineAssets = " + json.dumps(asset, separators=(",", ":")) + ";\n",
            encoding="ascii")
    print(f"Built offline compiler assets in {output}")


if __name__ == "__main__":
    main()
