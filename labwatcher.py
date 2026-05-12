import threading
import time
import logging
from datetime import datetime
from pathlib import Path


import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from dbhandler import DbHandler

W1_BASE = Path("/sys/bus/w1/devices")

logger = logging.getLogger(__name__)


def discover_sensors() -> list[str]:
    """Return sorted list of DS18B20 sensor IDs found under W1_BASE."""
    try:
        return sorted(p.name for p in W1_BASE.iterdir() if p.name.startswith("28-"))
    except OSError as e:
        logger.error("Cannot scan %s: %s", W1_BASE, e)
        return []


class LabWatcher:
    def __init__(self):
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._running = False
        self._interval = 30
        self._db = DbHandler()
        self._last_temps: list[tuple[str, float | None]] = []

    def _read_sensor(self, sensor_id: str) -> float | None:
        path = W1_BASE / sensor_id / "temperature"
        try:
            return int(path.read_text().strip()) / 1000
        except (OSError, ValueError) as e:
            logger.error("Failed to read %s: %s", sensor_id, e)
            return None

    def _update(self):
        sensors = discover_sensors()
        if not sensors:
            self._last_temps = []
            return
        readings = [(sid, self._read_sensor(sid)) for sid in sensors]
        valid = [(sid, val) for sid, val in readings if val is not None]
        if valid:
            self._db.addTemperatureValues([v for _, v in valid])
        self._last_temps = readings

    def _loop(self):
        while self._running:
            self._update()
            time.sleep(self._interval)

    def start(self, interval: int = 30):
        self._interval = max(interval, 1)
        if not self._running:
            self._running = True
            self._thread.start()

    def terminate(self):
        self._running = False

    def get_temperatures(self) -> list[tuple[str, float | None]]:
        """Returns cached (sensor_id, temperature_celsius) pairs from last poll. None means read error."""
        return list(self._last_temps)

    def read_now(self) -> list[tuple[str, float | None]]:
        """Discover sensors and read them immediately. None means read error."""
        sensors = discover_sensors()
        if not sensors:
            return []
        return [(sid, self._read_sensor(sid)) for sid in sensors]

    def generate_trend(self, image_path: str, start: datetime, end: datetime):
        data = self._db.getAllTemperatureValues(int(start.timestamp()), int(end.timestamp()))
        sensors = discover_sensors()
        fig, ax = plt.subplots(figsize=(10, 4))
        ax.set_title("Temperature trend")
        ax.set_xlabel("Time (unix timestamp)")
        ax.set_ylabel("°C")
        for sensor_idx, (timestamps, values) in data.items():
            label = sensors[sensor_idx] if sensor_idx < len(sensors) else f"Sensor {sensor_idx}"
            ax.plot(timestamps, values, label=label, marker=".")
        ax.legend()
        fig.tight_layout()
        plt.savefig(image_path)
        plt.close(fig)
