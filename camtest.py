#!/usr/bin/env python3
"""Standalone camera test — use without the bot.

Usage:
  python3 camtest.py img [output.jpg]
  python3 camtest.py video <seconds> [output.mp4]
  python3 camtest.py preview
"""
import argparse
import sys
import time
from pathlib import Path

try:
    from picamera2 import Picamera2
    from picamera2.encoders import H264Encoder
    from picamera2.outputs import FfmpegOutput
except ImportError:
    print("Error: picamera2 is not installed.", file=sys.stderr)
    print("Install with:  sudo apt install python3-picamera2", file=sys.stderr)
    sys.exit(1)


def cmd_img(output: str) -> None:
    path = Path(output)
    print(f"Capturing photo → {path}")
    cam = Picamera2()
    try:
        cam.configure(cam.create_still_configuration())
        cam.start()
        cam.capture_file(str(path))
        print(f"Saved {path} ({path.stat().st_size} bytes)")
    finally:
        cam.stop()
        cam.close()


def cmd_video(duration: float, output: str) -> None:
    path = Path(output)
    print(f"Recording {duration:.1f}s → {path}")
    cam = Picamera2()
    try:
        cam.configure(cam.create_video_configuration())
        encoder = H264Encoder(bitrate=4_000_000)
        cam.start_recording(encoder, FfmpegOutput(str(path)))
        for remaining in range(int(duration), 0, -1):
            print(f"  {remaining}s remaining…", end="\r", flush=True)
            time.sleep(1)
        time.sleep(duration - int(duration))
        print()
    finally:
        cam.stop_recording()
        cam.close()
    print(f"Saved {path} ({path.stat().st_size} bytes)")


def cmd_preview() -> None:
    try:
        from picamera2.previews.qt import QGlPicamera2
        from PyQt5.QtWidgets import QApplication
        qt_available = True
    except ImportError:
        qt_available = False

    cam = Picamera2()
    try:
        if qt_available:
            app = QApplication(sys.argv)
            cam.configure(cam.create_preview_configuration())
            preview = QGlPicamera2(cam, width=800, height=600)
            preview.setWindowTitle("Camera Preview — close to exit")
            cam.start()
            preview.show()
            app.exec()
        else:
            # Fallback: DRM/null preview; press Ctrl-C to stop
            cam.configure(cam.create_preview_configuration())
            cam.start_preview(True)
            cam.start()
            print("Preview running (no Qt found — using built-in DRM preview).")
            print("Press Ctrl-C to stop.")
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                print()
    finally:
        cam.stop()
        cam.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Test the Raspberry Pi camera without the bot.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  %(prog)s img\n"
            "  %(prog)s img shot.jpg\n"
            "  %(prog)s video 10\n"
            "  %(prog)s video 10 clip.mp4\n"
            "  %(prog)s preview\n"
        ),
    )
    sub = parser.add_subparsers(dest="mode", required=True)

    p_img = sub.add_parser("img", help="Capture a still photo")
    p_img.add_argument(
        "output", nargs="?", default="/tmp/camtest.jpg",
        help="Output file path (default: /tmp/camtest.jpg)",
    )

    p_vid = sub.add_parser("video", help="Record a video")
    p_vid.add_argument("seconds", type=float, help="Duration in seconds")
    p_vid.add_argument(
        "output", nargs="?", default="/tmp/camtest.mp4",
        help="Output file path (default: /tmp/camtest.mp4)",
    )

    sub.add_parser("preview", help="Show a live preview in a GUI window")

    args = parser.parse_args()

    cameras = Picamera2.global_camera_info()
    if not cameras:
        print("Error: no camera detected.", file=sys.stderr)
        sys.exit(1)
    print(f"Camera detected: {cameras[0].get('Model', 'unknown')}")

    if args.mode == "img":
        cmd_img(args.output)
    elif args.mode == "video":
        if args.seconds <= 0:
            parser.error("seconds must be positive")
        cmd_video(args.seconds, args.output)
    elif args.mode == "preview":
        cmd_preview()


if __name__ == "__main__":
    main()
