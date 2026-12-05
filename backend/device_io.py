"""Local RS485/Modbus acquisition for laboratory sensors.

This module intentionally keeps the hardware layer small and generic:
- pyserial is the only third-party dependency;
- register maps are user-configurable because vendors use different addresses;
- raw field measurements are stored in DataHub and remain traceable;
- a simulator lets the complete data path be tested before hardware arrives.
"""
from __future__ import annotations

import json
import math
import os
import re
import struct
import threading
import time
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.data_hub import ingest_gateway_measurement, ingest_measurement

ROOT = Path(__file__).resolve().parent.parent
from .runtime_paths import runtime_data_dir
DEFAULT_CONFIG_PATH = runtime_data_dir() / "device_config.json"


class DeviceIOError(RuntimeError):
    pass


DEFAULT_DEVICE_CONFIG: dict[str, Any] = {
    "port": "",
    "baudrate": 9600,
    "timeout_seconds": 0.8,
    "poll_interval_seconds": 5.0,
    "station_id": "lab_station_01",
    "wind_height_m": 10.0,
    "radiation_interval": "instantaneous",
    "devices": {
        "wind": {
            "enabled": False,
            "name": "风速传感器",
            "slave_id": 2,
            "function": 3,
            "register": 0,
            "count": 1,
            "data_type": "uint16",
            "word_order": "big",
            "scale": 0.1,
            "offset": 0.0,
            "field": "wind_speed_ms",
            "unit": "m/s",
        },
        "irradiance": {
            "enabled": False,
            "name": "太阳总辐射传感器",
            "slave_id": 1,
            "function": 3,
            "register": 0,
            "count": 1,
            "data_type": "uint16",
            "word_order": "big",
            "scale": 1.0,
            "offset": 0.0,
            "field": "irradiance_wm2",
            "unit": "W/m²",
        },
    },
    "mqtt": {
        "enabled": False,
        "host": "",
        "port": 1883,
        "topic": "hydrogen-grid/measurements",
        "qos": 1,
        "client_id": "hydrogen-grid-platform",
        "username": "",
        "password_env": "HGP_MQTT_PASSWORD",
        "tls": False,
        "keepalive_seconds": 60,
    },
}
# Normalize two labels that were corrupted in an older Windows-encoded release.
DEFAULT_DEVICE_CONFIG["devices"]["wind"]["name"] = "风速传感器"
DEFAULT_DEVICE_CONFIG["devices"]["irradiance"]["name"] = "太阳辐照度传感器"

_ALLOWED_FIELDS = {
    "wind_speed_ms", "irradiance_wm2", "temperature_c", "wind_kw", "pv_kw",
    "load_kw", "battery_soc", "electrolyzer_power_kw", "hydrogen_storage_kg",
}
_ALLOWED_TYPES = {"uint16", "int16", "uint32", "int32", "float32"}
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_STATION_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def _serial_module():
    try:
        import serial  # type: ignore
        import serial.tools.list_ports  # type: ignore
        return serial
    except Exception as exc:
        raise DeviceIOError("pyserial 未安装。请重新运行 START_PLATFORM.bat，运行环境会自动补齐。") from exc


def _mqtt_module():
    try:
        import paho.mqtt.client as mqtt  # type: ignore
        return mqtt
    except Exception as exc:
        raise DeviceIOError(
            "paho-mqtt is not installed; install the server requirements before enabling MQTT ingress"
        ) from exc


def list_serial_ports() -> list[dict[str, str]]:
    try:
        serial = _serial_module()
        ports = serial.tools.list_ports.comports()
    except DeviceIOError:
        return []
    result = []
    for item in ports:
        result.append({
            "device": str(item.device),
            "description": str(item.description or ""),
            "hwid": str(item.hwid or ""),
        })
    return result


def load_device_config(path: str | Path = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    p = Path(path)
    if not p.is_file():
        save_device_config(DEFAULT_DEVICE_CONFIG, p)
        return deepcopy(DEFAULT_DEVICE_CONFIG)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:
        raise DeviceIOError("设备配置文件损坏，无法读取") from exc
    return validate_device_config(raw)


def validate_device_config(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise DeviceIOError("设备配置必须是对象")
    cfg = deepcopy(DEFAULT_DEVICE_CONFIG)
    for key in (
        "port", "baudrate", "timeout_seconds", "poll_interval_seconds",
        "station_id", "wind_height_m", "radiation_interval",
    ):
        if key in raw:
            cfg[key] = raw[key]
    if not isinstance(cfg["port"], str):
        raise DeviceIOError("port 必须是串口名称，例如 COM3")
    cfg["port"] = cfg["port"].strip()
    cfg["baudrate"] = int(cfg["baudrate"])
    if cfg["baudrate"] not in {1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200}:
        raise DeviceIOError("baudrate 使用常见串口波特率，例如 9600")
    cfg["timeout_seconds"] = float(cfg["timeout_seconds"])
    cfg["poll_interval_seconds"] = float(cfg["poll_interval_seconds"])
    cfg["station_id"] = str(cfg.get("station_id") or "").strip()
    cfg["wind_height_m"] = float(cfg.get("wind_height_m", 10.0))
    cfg["radiation_interval"] = str(cfg.get("radiation_interval") or "instantaneous").strip().lower()
    if not 0.1 <= cfg["timeout_seconds"] <= 10:
        raise DeviceIOError("timeout_seconds 必须在 0.1~10 s")
    if not 1.0 <= cfg["poll_interval_seconds"] <= 3600:
        raise DeviceIOError("poll_interval_seconds 必须在 1~3600 s")

    if not _STATION_ID.fullmatch(cfg["station_id"]):
        raise DeviceIOError("station_id must use 1-64 letters, digits, dot, underscore or hyphen")
    if not 0.5 <= cfg["wind_height_m"] <= 300.0:
        raise DeviceIOError("wind_height_m must be in [0.5, 300] m")
    if cfg["radiation_interval"] not in {"instantaneous", "interval_mean"}:
        raise DeviceIOError("radiation_interval must be instantaneous or interval_mean")

    incoming_devices = raw.get("devices") if isinstance(raw.get("devices"), dict) else {}
    for key, default in DEFAULT_DEVICE_CONFIG["devices"].items():
        src = incoming_devices.get(key) if isinstance(incoming_devices.get(key), dict) else {}
        dev = {**default, **src}
        dev["enabled"] = bool(dev["enabled"])
        dev["name"] = str(dev.get("name") or default["name"])
        if "\ufffd" in dev["name"]:
            dev["name"] = str(default["name"])
        dev["slave_id"] = int(dev["slave_id"])
        dev["function"] = int(dev["function"])
        dev["register"] = int(dev["register"])
        dev["count"] = int(dev["count"])
        dev["data_type"] = str(dev["data_type"]).lower()
        dev["word_order"] = str(dev.get("word_order") or "big").lower()
        dev["scale"] = float(dev["scale"])
        dev["offset"] = float(dev["offset"])
        dev["field"] = str(dev["field"])
        dev["unit"] = str(dev.get("unit") or "")
        if not 1 <= dev["slave_id"] <= 247:
            raise DeviceIOError(f"{key} slave_id 必须在 1~247")
        if dev["function"] not in {3, 4}:
            raise DeviceIOError(f"{key} function 只支持 3 或 4")
        if not 0 <= dev["register"] <= 65535:
            raise DeviceIOError(f"{key} register 必须在 0~65535")
        if not 1 <= dev["count"] <= 16:
            raise DeviceIOError(f"{key} count 必须在 1~16")
        if dev["data_type"] not in _ALLOWED_TYPES:
            raise DeviceIOError(f"{key} data_type 不支持")
        minimum = 2 if dev["data_type"] in {"uint32", "int32", "float32"} else 1
        if dev["count"] < minimum:
            dev["count"] = minimum
        if dev["word_order"] not in {"big", "little"}:
            raise DeviceIOError(f"{key} word_order 必须为 big 或 little")
        if dev["field"] not in _ALLOWED_FIELDS:
            raise DeviceIOError(f"{key} field 不支持")
        if not math.isfinite(dev["scale"]) or not math.isfinite(dev["offset"]):
            raise DeviceIOError(f"{key} scale/offset 必须为有限数值")
        cfg["devices"][key] = dev
    incoming_mqtt = raw.get("mqtt") if isinstance(raw.get("mqtt"), dict) else {}
    mqtt = {**DEFAULT_DEVICE_CONFIG["mqtt"], **incoming_mqtt}
    mqtt["enabled"] = bool(mqtt.get("enabled"))
    mqtt["host"] = str(mqtt.get("host") or "").strip()
    mqtt["port"] = int(mqtt.get("port", 1883))
    mqtt["topic"] = str(mqtt.get("topic") or "").strip()
    mqtt["qos"] = int(mqtt.get("qos", 1))
    mqtt["client_id"] = str(mqtt.get("client_id") or "hydrogen-grid-platform").strip()
    mqtt["username"] = str(mqtt.get("username") or "").strip()
    mqtt["password_env"] = str(mqtt.get("password_env") or "HGP_MQTT_PASSWORD").strip()
    mqtt["tls"] = bool(mqtt.get("tls"))
    mqtt["keepalive_seconds"] = int(mqtt.get("keepalive_seconds", 60))
    if mqtt["enabled"] and not mqtt["host"]:
        raise DeviceIOError("MQTT host is required when MQTT ingress is enabled")
    if len(mqtt["host"]) > 255 or any(char.isspace() for char in mqtt["host"]):
        raise DeviceIOError("MQTT host must be a valid hostname or IP address")
    if not 1 <= mqtt["port"] <= 65535:
        raise DeviceIOError("MQTT port must be in [1, 65535]")
    if not mqtt["topic"] or len(mqtt["topic"]) > 512:
        raise DeviceIOError("MQTT topic is required and must not exceed 512 characters")
    if mqtt["qos"] not in {0, 1, 2}:
        raise DeviceIOError("MQTT qos must be 0, 1 or 2")
    if not mqtt["client_id"] or len(mqtt["client_id"]) > 128:
        raise DeviceIOError("MQTT client_id is required and must not exceed 128 characters")
    if not _ENV_NAME.fullmatch(mqtt["password_env"]):
        raise DeviceIOError("MQTT password_env must be a valid environment-variable name")
    if not 10 <= mqtt["keepalive_seconds"] <= 3600:
        raise DeviceIOError("MQTT keepalive_seconds must be in [10, 3600]")
    cfg["mqtt"] = mqtt
    return cfg


def save_device_config(raw: Any, path: str | Path = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    cfg = validate_device_config(raw)
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    temp = p.with_suffix(".tmp")
    temp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(p)
    return cfg


def _crc16(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc & 0xFFFF


def _read_registers(ser: Any, slave_id: int, function: int, register: int, count: int) -> list[int]:
    body = bytes([
        slave_id, function,
        (register >> 8) & 0xFF, register & 0xFF,
        (count >> 8) & 0xFF, count & 0xFF,
    ])
    crc = _crc16(body)
    request_frame = body + bytes([crc & 0xFF, (crc >> 8) & 0xFF])
    ser.reset_input_buffer()
    ser.write(request_frame)
    ser.flush()
    expected = 5 + count * 2
    response = ser.read(expected)
    if len(response) < 5:
        raise DeviceIOError(f"设备 {slave_id} 无响应或响应过短")
    got_crc = response[-2] | (response[-1] << 8)
    if _crc16(response[:-2]) != got_crc:
        raise DeviceIOError(f"设备 {slave_id} CRC 校验失败")
    if response[0] != slave_id:
        raise DeviceIOError(f"设备地址不匹配：期望 {slave_id}，收到 {response[0]}")
    if response[1] & 0x80:
        code = response[2] if len(response) > 2 else -1
        raise DeviceIOError(f"设备 {slave_id} 返回 Modbus 异常码 {code}")
    if response[1] != function:
        raise DeviceIOError(f"设备 {slave_id} 功能码不匹配")
    byte_count = response[2]
    if byte_count != count * 2 or len(response) != byte_count + 5:
        raise DeviceIOError(f"设备 {slave_id} 返回字节数异常")
    payload = response[3:3 + byte_count]
    return [(payload[i] << 8) | payload[i + 1] for i in range(0, len(payload), 2)]


def _decode_registers(registers: list[int], data_type: str, word_order: str) -> float:
    if data_type == "uint16":
        return float(registers[0])
    if data_type == "int16":
        value = registers[0]
        return float(value - 0x10000 if value & 0x8000 else value)
    words = registers[:2]
    if word_order == "little":
        words = [words[1], words[0]]
    raw = struct.pack(">HH", words[0], words[1])
    if data_type == "uint32":
        return float(struct.unpack(">I", raw)[0])
    if data_type == "int32":
        return float(struct.unpack(">i", raw)[0])
    if data_type == "float32":
        return float(struct.unpack(">f", raw)[0])
    raise DeviceIOError(f"不支持的数据类型 {data_type}")


def read_once(config: dict[str, Any]) -> dict[str, Any]:
    cfg = validate_device_config(config)
    if not cfg["port"]:
        raise DeviceIOError("尚未选择串口。请先在设备调试中选择 COM 端口。")
    enabled = [(key, dev) for key, dev in cfg["devices"].items() if dev.get("enabled")]
    if not enabled:
        raise DeviceIOError("尚未启用任何 RS485 设备")
    serial = _serial_module()
    values: dict[str, float] = {}
    diagnostics: list[dict[str, Any]] = []
    try:
        with serial.Serial(
            port=cfg["port"], baudrate=cfg["baudrate"], bytesize=8,
            parity=serial.PARITY_NONE, stopbits=1, timeout=cfg["timeout_seconds"],
            write_timeout=cfg["timeout_seconds"],
        ) as ser:
            for key, dev in enabled:
                started = time.perf_counter()
                try:
                    regs = _read_registers(
                        ser, dev["slave_id"], dev["function"], dev["register"], dev["count"]
                    )
                    raw_value = _decode_registers(regs, dev["data_type"], dev["word_order"])
                    value = raw_value * dev["scale"] + dev["offset"]
                    if not math.isfinite(value):
                        raise DeviceIOError("解码结果不是有限数值")
                    values[dev["field"]] = value
                    diagnostics.append({
                        "key": key, "name": dev["name"], "ok": True, "value": value,
                        "unit": dev["unit"], "registers": regs,
                        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                    })
                except Exception as exc:
                    diagnostics.append({
                        "key": key, "name": dev["name"], "ok": False, "error": str(exc),
                        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                    })
    except DeviceIOError:
        raise
    except Exception as exc:
        raise DeviceIOError(f"无法打开串口 {cfg['port']}：{exc}") from exc
    if not values:
        summary = "; ".join(str(item.get("error")) for item in diagnostics if not item.get("ok"))
        raise DeviceIOError(summary or "设备读取失败")
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "values": values,
        "diagnostics": diagnostics,
        "port": cfg["port"],
        "baudrate": cfg["baudrate"],
    }


class AcquisitionManager:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._config_path: Path = DEFAULT_CONFIG_PATH
        self._data_path: Path | None = None
        self._last_read: dict[str, Any] | None = None
        self._last_error: str | None = None
        self._samples = 0
        self._started_at: str | None = None

    def status(self) -> dict[str, Any]:
        with self._lock:
            running = bool(self._thread and self._thread.is_alive() and not self._stop.is_set())
            return {
                "running": running,
                "started_at": self._started_at,
                "samples": self._samples,
                "last_read": self._last_read,
                "last_error": self._last_error,
            }

    def read_and_store(self, config_path: str | Path, data_path: str | Path) -> dict[str, Any]:
        cfg = load_device_config(config_path)
        result = read_once(cfg)
        measurement = {
            "timestamp": result["timestamp"],
            **result["values"],
            "source": f"field_rs485:{cfg['station_id']}",
            "quality": "measured_environment",
            "meta": {
                "transport": "RS485/Modbus RTU",
                "station_id": cfg["station_id"],
                "wind_height_m": cfg["wind_height_m"],
                "radiation_interval": cfg["radiation_interval"],
                "port": result["port"],
                "baudrate": result["baudrate"],
                "diagnostics": result["diagnostics"],
            },
        }
        stored = ingest_measurement(measurement, data_path)
        with self._lock:
            self._last_read = {"measurement": stored, "diagnostics": result["diagnostics"]}
            self._last_error = None
            self._samples += 1
        return self._last_read

    def start(self, config_path: str | Path, data_path: str | Path) -> dict[str, Any]:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return self.status()
            cfg = load_device_config(config_path)
            if not cfg["port"]:
                raise DeviceIOError("尚未选择串口")
            if not any(dev.get("enabled") for dev in cfg["devices"].values()):
                raise DeviceIOError("尚未启用任何 RS485 设备")
            self._config_path = Path(config_path)
            self._data_path = Path(data_path)
            self._stop.clear()
            self._last_error = None
            self._samples = 0
            self._started_at = datetime.now(timezone.utc).isoformat()
            self._thread = threading.Thread(target=self._loop, name="hgp-rs485-acquisition", daemon=True)
            self._thread.start()
            return self.status()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                cfg = load_device_config(self._config_path)
                interval = float(cfg.get("poll_interval_seconds", 5.0))
                assert self._data_path is not None
                self.read_and_store(self._config_path, self._data_path)
            except Exception as exc:
                with self._lock:
                    self._last_error = str(exc)
                try:
                    interval = float(load_device_config(self._config_path).get("poll_interval_seconds", 5.0))
                except Exception:
                    interval = 5.0
            self._stop.wait(max(1.0, interval))

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._stop.set()
            thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=2.0)
        return self.status()


acquisition_manager = AcquisitionManager()


class MQTTIngestionManager:
    """Optional MQTT subscriber that feeds the same validated measurement path."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._client: Any | None = None
        self._connected = False
        self._running = False
        self._started_at: str | None = None
        self._last_message_at: str | None = None
        self._last_measurement: dict[str, Any] | None = None
        self._last_error: str | None = None
        self._messages = 0
        self._topic: str | None = None
        self._qos = 1
        self._data_path: Path | None = None

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self._running,
                "connected": self._connected,
                "started_at": self._started_at,
                "topic": self._topic,
                "messages": self._messages,
                "last_message_at": self._last_message_at,
                "last_measurement": self._last_measurement,
                "last_error": self._last_error,
            }

    @staticmethod
    def _reason_code_value(reason_code: Any) -> int:
        try:
            return int(getattr(reason_code, "value", reason_code))
        except Exception:
            return -1

    def _on_connect(self, client: Any, userdata: Any, flags: Any, reason_code: Any, properties: Any = None) -> None:
        code = self._reason_code_value(reason_code)
        with self._lock:
            self._connected = code == 0
            self._last_error = None if code == 0 else f"MQTT broker rejected connection (reason={code})"
            topic, qos = self._topic, self._qos
        if code == 0 and topic:
            client.subscribe(topic, qos=qos)

    def _on_disconnect(self, client: Any, userdata: Any, *args: Any) -> None:
        with self._lock:
            self._connected = False
            if self._running and args:
                code = self._reason_code_value(args[-2] if len(args) >= 2 else args[-1])
                if code not in {0, -1}:
                    self._last_error = f"MQTT disconnected unexpectedly (reason={code})"

    def _on_message(self, client: Any, userdata: Any, message: Any) -> None:
        received_at = datetime.now(timezone.utc).isoformat()
        try:
            raw = bytes(message.payload)
            if len(raw) > 256 * 1024:
                raise DeviceIOError("MQTT measurement payload exceeds 256 KiB")
            payload = json.loads(raw.decode("utf-8"))
            if not isinstance(payload, dict):
                raise DeviceIOError("MQTT measurement payload must be a JSON object")
            client_meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
            payload["meta"] = {
                **client_meta,
                "mqtt_topic": str(message.topic),
                "mqtt_qos": int(message.qos),
                "mqtt_retain": bool(message.retain),
            }
            if self._data_path is None:
                raise DeviceIOError("MQTT data store is not configured")
            stored = ingest_gateway_measurement(
                payload,
                self._data_path,
                transport="mqtt_json",
                source_prefix="field_mqtt",
            )
            with self._lock:
                self._messages += 1
                self._last_message_at = received_at
                self._last_measurement = stored
                self._last_error = None
        except Exception as exc:
            with self._lock:
                self._last_message_at = received_at
                self._last_error = str(exc)

    def start(self, config_path: str | Path, data_path: str | Path) -> dict[str, Any]:
        with self._lock:
            if self._running:
                return self.status()
        cfg = load_device_config(config_path)
        mqtt_cfg = cfg["mqtt"]
        if not mqtt_cfg.get("enabled"):
            raise DeviceIOError("MQTT ingress is disabled in the device configuration")
        mqtt = _mqtt_module()
        try:
            callback_version = getattr(getattr(mqtt, "CallbackAPIVersion", None), "VERSION2", None)
            if callback_version is None:
                client = mqtt.Client(client_id=mqtt_cfg["client_id"])
            else:
                client = mqtt.Client(callback_version, client_id=mqtt_cfg["client_id"])
            username = mqtt_cfg.get("username") or ""
            if username:
                password = os.environ.get(mqtt_cfg["password_env"])
                if password is None:
                    raise DeviceIOError(
                        f"MQTT password environment variable {mqtt_cfg['password_env']} is not set"
                    )
                client.username_pw_set(username, password)
            if mqtt_cfg.get("tls"):
                client.tls_set()
            client.on_connect = self._on_connect
            client.on_disconnect = self._on_disconnect
            client.on_message = self._on_message
            with self._lock:
                self._client = client
                self._data_path = Path(data_path)
                self._topic = mqtt_cfg["topic"]
                self._qos = mqtt_cfg["qos"]
                self._running = True
                self._connected = False
                self._started_at = datetime.now(timezone.utc).isoformat()
                self._last_error = None
                self._messages = 0
            client.connect_async(
                mqtt_cfg["host"], mqtt_cfg["port"], keepalive=mqtt_cfg["keepalive_seconds"]
            )
            client.loop_start()
        except Exception as exc:
            with self._lock:
                self._running = False
                self._client = None
            if isinstance(exc, DeviceIOError):
                raise
            raise DeviceIOError(f"failed to start MQTT ingress: {exc}") from exc
        return self.status()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            client = self._client
            self._running = False
            self._connected = False
            self._client = None
        if client is not None:
            try:
                client.disconnect()
            finally:
                client.loop_stop()
        return self.status()


mqtt_ingestion_manager = MQTTIngestionManager()


def device_status(config_path: str | Path = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    try:
        cfg = load_device_config(config_path)
        config_error = None
    except Exception as exc:
        cfg = deepcopy(DEFAULT_DEVICE_CONFIG)
        config_error = str(exc)
    try:
        _serial_module()
        serial_available = True
        serial_error = None
    except DeviceIOError as exc:
        serial_available = False
        serial_error = str(exc)
    try:
        _mqtt_module()
        mqtt_available = True
        mqtt_error = None
    except DeviceIOError as exc:
        mqtt_available = False
        mqtt_error = str(exc)
    return {
        "serial_available": serial_available,
        "serial_error": serial_error,
        "ports": list_serial_ports() if serial_available else [],
        "config": cfg,
        "config_error": config_error,
        "acquisition": acquisition_manager.status(),
        "mqtt_available": mqtt_available,
        "mqtt_error": mqtt_error,
        "mqtt": mqtt_ingestion_manager.status(),
    }


def simulate_measurement(payload: dict[str, Any], data_path: str | Path) -> dict[str, Any]:
    wind = float(payload.get("wind_speed_ms", 4.8))
    irradiance = float(payload.get("irradiance_wm2", 650.0))
    temperature = payload.get("temperature_c", 25.0)
    temperature = None if temperature in (None, "") else float(temperature)
    if not 0 <= wind <= 80:
        raise DeviceIOError("模拟风速必须在 0~80 m/s")
    if not 0 <= irradiance <= 1600:
        raise DeviceIOError("模拟辐照度必须在 0~1600 W/m²")
    record = {
        "wind_speed_ms": wind,
        "irradiance_wm2": irradiance,
        "temperature_c": temperature,
        "source": "field_device_simulator",
        "quality": "simulated_for_io_test",
        "meta": {"purpose": "hardware-pipeline preflight", "not_measured": True},
    }
    return ingest_measurement(record, data_path)
