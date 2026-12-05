from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.data_hub import actual_series_for_day, init_data_hub, update_config
from backend.device_io import _crc16, device_status, simulate_measurement


def main() -> int:
    print('HydrogenGridPlatform V25.6 hardware pipeline preflight')
    crc = _crc16(bytes.fromhex('010300000001'))
    if crc != 0x0A84:
        print('FAIL Modbus CRC16')
        return 1
    print('PASS Modbus CRC16')

    with TemporaryDirectory() as td:
        root = Path(td)
        db = root / 'data.sqlite3'
        cfg = root / 'device_config.json'
        init_data_hub(db)
        update_config({'timezone': 'UTC'}, db)
        status = device_status(cfg)
        print('INFO pyserial:', 'ready' if status['serial_available'] else 'not installed in this interpreter')
        print('INFO serial ports:', ', '.join(x['device'] for x in status['ports']) or 'none')

        now = datetime.now(timezone.utc)
        simulate_measurement({'wind_speed_ms': 4.0, 'irradiance_wm2': 500}, db)
        simulate_measurement({'wind_speed_ms': 7.0, 'irradiance_wm2': 850}, db)

        forecast = {name: {'forecast': [100.0] * 24} for name in ('wind', 'pv', 'load')}
        scenario = {
            'time': {'periods': 24},
            'renewables': [
                {'kind': 'wind', 'rated_kw': 1000.0},
                {'kind': 'pv', 'rated_kw': 800.0},
            ],
            'buses': [],
        }
        actual, provenance = actual_series_for_day(
            forecast, local_day=now.date(), scenario=scenario, path=db
        )
        idx = now.hour * 4 + now.minute // 15
        if provenance['measurement_slots'] < 1:
            print('FAIL simulated measurement did not enter 15-minute aggregation')
            return 1
        if actual['wind_kw'][idx] == 100.0 and actual['pv_kw'][idx] == 100.0:
            print('FAIL environmental samples did not modify renewable actuals')
            return 1
        print('PASS simulator -> Data Hub -> 15-minute aggregation')
        print('PASS environmental measurement -> derived wind/PV power')
        print('INFO current slot samples:', provenance['samples_per_slot'][idx])

    print('PASS hardware pipeline preflight')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
