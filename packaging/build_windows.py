"""Build a portable Windows release from explicitly selected dependencies."""
from __future__ import annotations
import argparse
import hashlib
import importlib.metadata as metadata
import json
import os
from pathlib import Path
import subprocess
import sys
from datetime import datetime, timezone

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from backend.attribution import project_attribution
def make_manifest(path):
    files=[ROOT/"app.py",*sorted((ROOT/"backend").glob("*.py")),
        *sorted((ROOT/"scripts").glob("*.py")),
        *sorted(p for p in (ROOT/"static").rglob("*") if p.is_file()),
        ROOT/"cpp_engine/bin/hydrogen_grid_engine.exe"]
    hashes={p.relative_to(ROOT).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    head=subprocess.run(["git","rev-parse","HEAD"],cwd=ROOT,capture_output=True,text=True)
    payload={**project_attribution(),
        "created_at":datetime.now(timezone.utc).isoformat(),
        "source_base_commit":head.stdout.strip() if head.returncode==0 else None,
        "dependencies":{k:metadata.version(k) for k in ("Flask","numpy","torch","Pyomo","highspy","PyInstaller")},
        "file_sha256":hashes,"private_state_included":False}
    path.write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding="utf-8")

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--work-dir",required=True)
    parser.add_argument("--output-dir",required=True)
    parser.add_argument("--onefile",action="store_true")
    args=parser.parse_args()
    work=Path(args.work_dir).resolve(); output=Path(args.output_dir).resolve()
    work.mkdir(parents=True,exist_ok=True); output.mkdir(parents=True,exist_ok=True)
    manifest=work/"release_manifest.json"
    make_manifest(manifest)
    env=os.environ.copy()
    env["GHOS_BUILD_MANIFEST"]=str(manifest)
    env["GHOS_ONEFILE"]="1" if args.onefile else "0"
    env["HGP_DATA_DIR"]=str(work/"build-state")
    # A build must never initialize or read the source installation's var/.
    code=subprocess.call([sys.executable,"-m","PyInstaller","--noconfirm",
        "--workpath",str(work/"cache"),"--distpath",str(output),
        str(ROOT/"packaging/ghos.spec")],cwd=ROOT,env=env)
    return code
if __name__=="__main__":raise SystemExit(main())
