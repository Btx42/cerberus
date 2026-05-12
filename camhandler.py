import logging
from pathlib import Path

logger = logging.getLogger(__name__)

try:
    from picamera2 import Picamera2
    from picamera2.encoders import H264Encoder
    from picamera2.outputs import FfmpegOutput
    _PICAM2_OK = True
except ImportError:
    _PICAM2_OK = False


class CamHandler:
    def __init__(self):
        self._available = False
        if not _PICAM2_OK:
            logger.info("picamera2 not installed — camera support disabled")
            return
        try:
            cameras = Picamera2.global_camera_info()
            self._available = len(cameras) > 0
            if not self._available:
                logger.info("No cameras detected")
        except Exception as e:
            logger.error("Camera initialisation failed: %s", e)

    def is_available(self) -> bool:
        return self._available

    def capture_photo(self, path: str) -> None:
        """Capture a still JPEG. Opens and closes the camera per call."""
        cam = Picamera2()
        try:
            cam.configure(cam.create_still_configuration())
            cam.start()
            cam.capture_file(path)
        except Exception as e:
            logger.error("Photo capture failed: %s", e)
            raise
        finally:
            cam.stop()
            cam.close()

    def capture_video(self, path: str, duration: float) -> None:
        """Record an MP4 of the given duration. Requires ffmpeg on the system."""
        cam = Picamera2()
        try:
            cam.configure(cam.create_video_configuration())
            encoder = H264Encoder(bitrate=4_000_000)
            cam.start_recording(encoder, FfmpegOutput(path))
            import time
            time.sleep(duration)
        except Exception as e:
            logger.error("Video capture failed: %s", e)
            raise
        finally:
            cam.stop_recording()
            cam.close()
