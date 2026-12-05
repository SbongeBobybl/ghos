from pathlib import Path
import os
import sys
from PyInstaller.utils.hooks import collect_submodules, copy_metadata
import PyInstaller

root = Path(SPECPATH).parent
manifest = Path(os.environ["GHOS_BUILD_MANIFEST"])
onefile = os.environ.get("GHOS_ONEFILE") == "1"
native = root / "cpp_engine/bin/hydrogen_grid_engine.exe"
if not native.is_file():
    raise RuntimeError("Prepare and verify the native engine before packaging")
datas = [(str(root/"static"),"static"), (str(manifest),".")]
datas += [(str(root/"packaging/THIRD_PARTY_NOTICES.txt"),"licenses"),
          (str(root/"packaging/BOOST-LICENSE.txt"),"licenses/Boost")]
pyinstaller_license = Path(PyInstaller.__file__).parent / "LICENSE.txt"
if pyinstaller_license.is_file():
    datas.append((str(pyinstaller_license),"licenses/PyInstaller"))
python_license = Path(sys.base_prefix) / "LICENSE.txt"
if python_license.is_file():
    datas.append((str(python_license),"licenses/Python"))
boost_license = root / "cpp_engine/third_party/boost/LICENSE_1_0.txt"
if boost_license.is_file():
    datas.append((str(boost_license),"licenses/Boost"))
for package in ("flask","numpy","torch","pyomo","highspy","certifi","tzdata","pyserial","paho-mqtt"):
    datas += copy_metadata(package)

hiddenimports = collect_submodules("pyomo", filter=lambda name: ".tests" not in name)
hiddenimports += ["torch","highspy","serial.tools.list_ports_windows","paho.mqtt.client","tzdata"]
a = Analysis([str(root/"scripts/desktop_launcher.py")], pathex=[str(root)],
    binaries=[(str(native),"cpp_engine/bin")], datas=datas, hiddenimports=hiddenimports,
    hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=["pytest","IPython","jupyter","matplotlib","tensorboard"],
    noarchive=False)
pyz = PYZ(a.pure)
common = dict(name="GHOS",debug=False,bootloader_ignore_signals=False,
    strip=False,upx=False,console=False,disable_windowed_traceback=False,
    version=str(root/"packaging/windows_version_info.txt"))
if onefile:
    exe = EXE(pyz,a.scripts,a.binaries,a.datas,[],**common)
else:
    exe = EXE(pyz,a.scripts,[],exclude_binaries=True,**common)
    coll = COLLECT(exe,a.binaries,a.datas,strip=False,upx=False,name="GHOS")
