"""Real headless Neovim LSP acceptance: pass nvim, then a server argv."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parent
with tempfile.TemporaryDirectory(prefix="plain-field-action-") as work:
    folder = Path(work)
    fixture = folder / "dispatch.eng"
    fixture.write_text('a parcel has a weight (number).\nset box to a new parcel with weight 7.\n'
                       'say "\U0001f600". say the wieght of box.\n', encoding="utf-8")
    before = fixture.read_bytes()
    env = dict(os.environ, HOME=work, PLAIN_TEST_LSP=json.dumps(sys.argv[2:]),
               PLAIN_QUICKFIX_TEST=str(root / "field_quickfix_neovim.lua"))
    env.update({f"XDG_{key}_HOME": str(folder / key.lower()) for key in ("CONFIG", "DATA", "STATE", "CACHE")})
    result = subprocess.run([sys.argv[1], "--headless", "--clean", str(fixture),
                             "-c", "lua dofile(vim.env.PLAIN_QUICKFIX_TEST)"],
                            env=env, cwd=work, timeout=25)
    assert fixture.read_bytes() == before
    raise SystemExit(result.returncode)
