#!/usr/bin/env python3
"""Install a private immutable copy of the account worker for native Plain."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("destination", type=Path, help="new directory under an operator-owned private location")
parser.add_argument("--python", default=sys.executable, type=Path)
parser.add_argument("--dependency-dir", type=Path,
                    help="explicit trusted dependency directory if not installed in this interpreter")
args = parser.parse_args()
destination = args.destination.resolve()
source = Path(__file__).resolve().parent.parent / "plainc"
if destination.exists() or destination.is_symlink():
    parser.error("destination must be new")
dependencies = [str(args.dependency_dir.resolve(strict=True))] if args.dependency_dir else []
interpreter = args.python.resolve(strict=True)
subprocess.run([str(interpreter), "-I", "-B", "-c",
                f"import sys; sys.path[:0]={dependencies!r}; import fido2.server, pyotp; from importlib.metadata import version; "
                "assert version('fido2') == '1.2.0' and version('pyotp') == '2.9.0'"],
               env={"LANG": "C.UTF-8"}, check=True)
os.umask(0o077)
destination.mkdir(mode=0o700)
package = destination / "plainc"
package.mkdir(mode=0o700)
(package / "__init__.py").write_text("", encoding="utf-8")
for filename in ("account_worker.py", "account_factors.py", "mfa_lifecycle.py", "mfa.py"):
    shutil.copyfile(source / filename, package / filename)
bootstrap = destination / "account-provider.py"
bootstrap.write_text(
    f"import sys\nsys.path[:0]={([str(destination)] + dependencies)!r}\n"
    "from plainc.account_worker import main\nraise SystemExit(main())\n",
    encoding="utf-8",
)
print(f"PLAIN_MFA_PYTHON={interpreter}\nPLAIN_MFA_PROVIDER={bootstrap}")
