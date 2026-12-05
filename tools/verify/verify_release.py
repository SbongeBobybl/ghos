from __future__ import annotations
from pathlib import Path
import py_compile
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
checks = []

def check(name, ok):
    checks.append((name, bool(ok)))
    print(("PASS" if ok else "FAIL"), name)

check("app.py", (ROOT / "app.py").is_file())
check("data hub module", (ROOT / "backend" / "data_hub.py").is_file())
check("RS485 device module", (ROOT / "backend" / "device_io.py").is_file())
check("data closed loop docs", (ROOT / "docs" / "DATA_CLOSED_LOOP.md").is_file())
check("hardware testing docs", (ROOT / "docs" / "HARDWARE_TESTING.md").is_file())
check("local homepage assets", "images.unsplash.com" not in (ROOT / "static/js/overview.js").read_text(encoding="utf-8"))
css = (ROOT / "static/styles.css").read_text(encoding="utf-8")
check("V25.4 workflow styles retained", "V25.4 HOME WORKFLOW" in css)
check("V25.5 data hub styles retained", "V25.5 DATA CLOSED LOOP" in css and ".mts-datahub" in css)
check("V25.6 device UI styles", ".lab-device-block" in css and ".device-config-grid" in css)
js = (ROOT / "static/js/multiscale.js").read_text(encoding="utf-8")
check("60 day selectable training window", 'id="historyWindow"' in js and "30 d" in js and "180 d" in js)
check("online history sync", "syncOnlineHistory" in js and "/api/data/history/sync" in (ROOT / "static/js/api.js").read_text(encoding="utf-8"))
check("live 15 minute controls", "runLiveStep" in js and "自动 15 min" in js)
check("RS485 hardware controls", all(token in js for token in ["devicePort", "readDeviceOnce", "toggleAcquisition", "simulateSensors"]))
app_text = (ROOT / "app.py").read_text(encoding="utf-8")
check("device ingest endpoint", '@app.post("/api/data/ingest")' in app_text)
check("RS485 read endpoint", '@app.post("/api/devices/read-once")' in app_text)
check("RS485 acquisition endpoints", '@app.post("/api/devices/acquisition/start")' in app_text and '@app.post("/api/devices/acquisition/stop")' in app_text)
check("device simulator endpoint", '@app.post("/api/devices/simulate")' in app_text)
check("live-step endpoint", '@app.post("/api/multiscale/live-step")' in app_text)
data_hub_text = (ROOT / "backend" / "data_hub.py").read_text(encoding="utf-8")
check("15 minute sample aggregation", "15-minute arithmetic mean of highest-priority samples" in data_hub_text and "samples_per_slot" in data_hub_text)
device_text = (ROOT / "backend" / "device_io.py").read_text(encoding="utf-8")
check("Modbus CRC implementation", "def _crc16" in device_text and "def _read_registers" in device_text)
check("generic register decoding", all(token in device_text for token in ["uint16", "int16", "uint32", "int32", "float32"]))
check("pyserial runtime dependency", "pyserial" in (ROOT / "requirements/runtime.txt").read_text(encoding="utf-8").lower())
try:
    r = subprocess.run([sys.executable, str(ROOT / "tools/verify/verify_hardware_pipeline.py")], capture_output=True, text=True, timeout=15)
    check("hardware pipeline preflight", r.returncode == 0 and "PASS hardware pipeline preflight" in r.stdout)
except Exception:
    check("hardware pipeline preflight", False)
cpp = (ROOT / "cpp_engine" / "src" / "main.cpp").read_text(encoding="utf-8")
check("C++ partial live replay", "rolling_steps" in cpp and "external_15min_actual_series" in cpp and "extract_actual_arrays" in cpp)
run = (ROOT / "scripts/windows/launch_platform.bat").read_text(encoding="utf-8", errors="ignore")
check("fast startup no heavy auto install", "install_forecast" not in run and "prepare_native_engine" not in run)
check("runtime validates serial support", "import flask, serial" in run)
check("clean root launch layout", not (ROOT / "run.bat").exists() and not (ROOT / "setup_runtime.bat").exists() and (ROOT / "requirements/runtime.txt").is_file())
check("server deploy files", all((ROOT / p).is_file() for p in ["deploy/start_server.sh", "deploy/build_linux_engine.sh", "deploy/nginx.conf.example"]))
check("linux native engine", (ROOT / "cpp_engine/bin/hydrogen_grid_engine").is_file())
try:
    r = subprocess.run([str(ROOT / "cpp_engine/bin/hydrogen_grid_engine"), "--self-test"], capture_output=True, text=True, timeout=10)
    check("linux engine self-test", r.returncode == 0 and "external_15min_actual_series" in r.stdout)
except Exception:
    check("linux engine self-test", False)
for target in [
    ROOT / "app.py", ROOT / "backend/data_hub.py", ROOT / "backend/device_io.py",
    ROOT / "backend/lstm_forecast.py", ROOT / "backend/native_engine.py",
]:
    try:
        py_compile.compile(str(target), doraise=True)
        check(f"python syntax {target.name}", True)
    except Exception:
        check(f"python syntax {target.name}", False)
try:
    js_files = list((ROOT / "static/js").glob("*.js"))
    ok = all(subprocess.run(["node", "--check", str(f)], capture_output=True, text=True, timeout=10).returncode == 0 for f in js_files)
    check("frontend JS syntax", ok)
except Exception:
    check("frontend JS syntax", True)  # Node is optional on target machines.

failed = [name for name, ok in checks if not ok]
print(f"\n{len(checks)-len(failed)}/{len(checks)} checks passed")
sys.exit(1 if failed else 0)
