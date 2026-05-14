#!/usr/bin/env python3
import argparse
import asyncio
import functools
import logging
import os
import re
import secrets
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path


# Telegram and labwatcher are only available after the venv is set up.
# Wrap the imports so the file can still load on a bare system python
# (needed to run --configure from scratch).
try:
    from telegram import Update
    from telegram.ext import (
        Application, ApplicationBuilder, CommandHandler,
        ContextTypes, MessageHandler, filters,
    )
    from labwatcher import LabWatcher
    from dbhandler import DbHandler
    from camhandler import CamHandler
    _DEPS_OK = True
except ImportError:
    _DEPS_OK = False

# ---------- constants ----------

SERVICE_NAME = "tkj_bot"
_HOME = Path.home()
SERVICE_DIR = _HOME / ".config" / "systemd" / "user"
SERVICE_FILE = SERVICE_DIR / f"{SERVICE_NAME}.service"
CONFIG_DIR = _HOME / ".config" / "tkj_bot"
CONFIG_FILE = CONFIG_DIR / "tkj_bot.conf"
POLL_INTERVAL_SECONDS = 30
VIDEO_DEFAULT_SECONDS = 5
VIDEO_MAX_SECONDS = 30
CAMERA_TIMEOUT_PHOTO = 30
CAMERA_TIMEOUT_VIDEO_OVERHEAD = 20
JOIN_WARN_ATTEMPTS = 3
JOIN_MAX_ATTEMPTS = 5
JOIN_LOCKOUT_SECONDS = 3600
INVITE_CODE_TTL_SECONDS = 86400

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)


# ---------- token helpers ----------

def _load_token() -> str:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if token:
        return token
    if CONFIG_FILE.exists():
        for line in CONFIG_FILE.read_text().splitlines():
            line = line.strip()
            if line.startswith("TELEGRAM_BOT_TOKEN=") and not line.startswith("#"):
                return line[len("TELEGRAM_BOT_TOKEN="):]
    return ""


def _valid_token_format(token: str) -> bool:
    return bool(re.match(r'^\d+:[A-Za-z0-9_-]{35,}$', token))


async def _validate_token_api(token: str) -> bool:
    from telegram import Bot
    from telegram.error import TelegramError
    try:
        async with Bot(token=token) as bot:
            me = await bot.get_me()
        logging.info("Authenticated as @%s (%s)", me.username, me.full_name)
        return True
    except TelegramError as e:
        print(f"Telegram API error: {e}", file=sys.stderr)
        return False


# ---------- bootstrap code helpers ----------

def _load_bootstrap_code() -> str:
    if CONFIG_FILE.exists():
        for line in CONFIG_FILE.read_text().splitlines():
            line = line.strip()
            if line.startswith("BOOTSTRAP_CODE=") and not line.startswith("#"):
                return line[len("BOOTSTRAP_CODE="):]
    return ""


def _clear_bootstrap_code():
    if not CONFIG_FILE.exists():
        return
    lines = CONFIG_FILE.read_text().splitlines()
    new_lines = [l for l in lines if not l.strip().startswith("BOOTSTRAP_CODE=")]
    CONFIG_FILE.write_text("\n".join(new_lines) + "\n")


# ---------- auth decorators ----------

def require_auth(fn):
    @functools.wraps(fn)
    async def wrapper(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
        if not context.bot_data["db"].getUser(str(update.effective_user.id)):
            return
        return await fn(update, context)
    return wrapper


def require_owner(fn):
    @functools.wraps(fn)
    async def wrapper(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
        if not context.bot_data["db"].isOwner(str(update.effective_user.id)):
            return
        return await fn(update, context)
    return wrapper


# ---------- helpers ----------

def _remove_job(name: str, context: "ContextTypes.DEFAULT_TYPE") -> bool:
    jobs = context.job_queue.get_jobs_by_name(name) if context.job_queue else []
    for job in jobs:
        job.schedule_removal()
    return bool(jobs)


def _format_temps(readings: list[tuple[str, float | None]]) -> str:
    if not readings:
        return "No sensors detected."
    lines = []
    for sid, temp in readings:
        if temp is None:
            lines.append(f"{sid}: read error")
        else:
            lines.append(f"{sid}: {temp:.3f} °C")
    return "\n".join(lines)


# ---------- periodic job ----------

async def _send_temps(context: "ContextTypes.DEFAULT_TYPE"):
    readings = context.bot_data["watcher"].get_temperatures()
    text = f"[{datetime.now().strftime('%H:%M:%S')}]\n{_format_temps(readings)}"
    await context.bot.send_message(chat_id=context.job.chat_id, text=text)


# ---------- commands ----------

@require_auth
async def cmd_start(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    commands = await context.bot.get_my_commands()
    lines = [f"/{c.command:12} {c.description}" for c in commands]
    await update.message.reply_text("\n".join(lines) or "No commands configured.")


@require_auth
async def cmd_temp(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    readings = context.bot_data["watcher"].read_now()
    await update.message.reply_text(_format_temps(readings))


@require_auth
async def cmd_set(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    if context.job_queue is None:
        await update.effective_message.reply_text(
            'Job queue not available. Install: pip install "python-telegram-bot[job-queue]"'
        )
        return
    chat_id = update.effective_message.chat_id
    try:
        interval = float(context.args[0])
        if interval <= 0:
            raise ValueError
    except (IndexError, ValueError):
        await update.effective_message.reply_text("Usage: /set <seconds>")
        return

    removed = _remove_job(str(chat_id), context)
    context.job_queue.run_repeating(
        _send_temps, interval=interval, chat_id=chat_id, name=str(chat_id)
    )
    context.bot_data["db"].upsertJob(str(chat_id), int(interval))
    msg = f"Updates every {interval:.0f}s started."
    if removed:
        msg += " Previous timer replaced."
    await update.effective_message.reply_text(msg)


@require_auth
async def cmd_unset(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    removed = _remove_job(str(update.message.chat_id), context)
    context.bot_data["db"].deleteJob(str(update.message.chat_id))
    await update.message.reply_text(
        "Timer cancelled." if removed else "No active timer."
    )


_TREND_UNITS = {"m": 60, "h": 3600, "d": 86400}


@require_auth
async def cmd_trend(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    try:
        raw = context.args[0].lower()
        unit = raw[-1]
        amount = float(raw[:-1])
        if unit not in _TREND_UNITS or amount <= 0:
            raise ValueError
    except (IndexError, ValueError, AttributeError):
        await update.message.reply_text(
            "Usage: /trend <period>\nExamples: /trend 3h  /trend 2d  /trend 30m"
        )
        return

    end = datetime.now()
    start = end - timedelta(seconds=amount * _TREND_UNITS[unit])
    plot_path = Path(f"/tmp/tkj_temp_trend_{update.message.chat_id}.png")

    context.bot_data["watcher"].generate_trend(str(plot_path), start, end)

    with plot_path.open("rb") as f:
        await update.message.reply_photo(f, caption=f"Temperature trend: last {raw}")

    plot_path.unlink(missing_ok=True)


# ---------- access management commands ----------

async def cmd_join(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    db = context.bot_data["db"]
    user = update.effective_user
    user_id = str(user.id)

    if db.getUser(user_id):
        await update.message.reply_text("You already have access.")
        return

    failures = context.bot_data.setdefault("join_failures", {})
    record = failures.get(user_id, {"count": 0, "lockout_until": 0.0})
    now = time.time()
    if now < record["lockout_until"]:
        remaining = int(record["lockout_until"] - now)
        await update.message.reply_text(f"Too many failed attempts. Try again in {remaining}s.")
        return

    code = (context.args[0] if context.args else "").strip()
    if not code:
        await update.message.reply_text("Usage: /join <code>")
        return

    def record_failure() -> str:
        record["count"] += 1
        if record["count"] >= JOIN_MAX_ATTEMPTS:
            record["lockout_until"] = now + JOIN_LOCKOUT_SECONDS
            record["count"] = 0
            failures[user_id] = record
            return "banned"
        failures[user_id] = record
        return "warn" if record["count"] >= JOIN_WARN_ATTEMPTS else "ok"

    async def notify_owner(event: str):
        owner = db.getOwner()
        if not owner:
            return
        uname = f" (@{user.username})" if user.username else ""
        if event == "warn":
            msg = (
                f"Warning: {user.full_name}{uname} (ID: {user_id}) "
                f"has made {record['count']} failed join attempts."
            )
        else:
            msg = (
                f"Banned: {user.full_name}{uname} (ID: {user_id}) "
                f"locked out for {JOIN_LOCKOUT_SECONDS // 60} minutes "
                f"after {JOIN_MAX_ATTEMPTS} failed join attempts.\n"
                f"Use /unban {user_id} to lift the ban early."
            )
        await context.bot.send_message(chat_id=owner.chatId, text=msg)

    bootstrap = context.bot_data.get("bootstrap_code")
    if bootstrap and code == bootstrap:
        db.addUser(user_id, user.full_name, role="owner")
        _clear_bootstrap_code()
        context.bot_data["bootstrap_code"] = None
        failures.pop(user_id, None)
        await update.message.reply_text(
            f"Welcome, {user.first_name}! You are now the owner.\n"
            "Use /invite to generate codes for others."
        )
        return

    if db.consumeInviteCode(code):
        db.addUser(user_id, user.full_name, role="user")
        failures.pop(user_id, None)
        await update.message.reply_text(f"Welcome, {user.first_name}! You now have access.")
    else:
        event = record_failure()
        if event in ("warn", "banned"):
            await notify_owner(event)
        await update.message.reply_text("Invalid or already used code.")


@require_owner
async def cmd_invite(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    code = secrets.token_urlsafe(8)
    expires_at = int(time.time()) + INVITE_CODE_TTL_SECONDS
    context.bot_data["db"].addInviteCode(code, str(update.effective_user.id), expires_at)
    await update.message.reply_text(
        f"Invite code: `{code}`\nValid for 24 hours — one use only.",
        parse_mode="Markdown",
    )


@require_owner
async def cmd_listusers(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    users = context.bot_data["db"].getAllUsers()
    if not users:
        await update.message.reply_text("No users registered.")
        return
    lines = [f"{u.name}  |  ID: {u.chatId}  |  [{u.role}]" for u in users]
    await update.message.reply_text("\n".join(lines))


@require_owner
async def cmd_removeuser(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    if not context.args:
        await update.message.reply_text("Usage: /removeuser <user_id>")
        return
    target_id = context.args[0]
    if target_id == str(update.effective_user.id):
        await update.message.reply_text("You cannot remove yourself.")
        return
    _remove_job(target_id, context)
    context.bot_data["db"].deleteJob(target_id)
    context.bot_data["db"].removeUser(target_id)
    await update.message.reply_text(f"User {target_id} removed.")


@require_owner
async def cmd_unban(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    if not context.args:
        await update.message.reply_text("Usage: /unban <user_id>")
        return
    target_id = context.args[0]
    failures = context.bot_data.get("join_failures", {})
    if failures.pop(target_id, None) is not None:
        await update.message.reply_text(f"Ban lifted for user {target_id}.")
    else:
        await update.message.reply_text(f"No active ban for user {target_id}.")


# ---------- camera commands ----------

@require_auth
async def cmd_photo(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    cam = context.bot_data["cam"]
    if not cam.is_available():
        await update.message.reply_text("Camera not available.")
        return
    path = Path(f"/tmp/tkj_photo_{update.message.chat_id}.jpg")
    msg = await update.message.reply_text("Capturing...")
    try:
        async with context.bot_data["cam_lock"]:
            await asyncio.wait_for(
                asyncio.to_thread(cam.capture_photo, str(path)),
                timeout=CAMERA_TIMEOUT_PHOTO,
            )
        with path.open("rb") as f:
            await update.message.reply_photo(f)
    except asyncio.TimeoutError:
        await update.message.reply_text("Photo capture timed out.")
    except Exception:
        await update.message.reply_text("Photo capture failed.")
    finally:
        await msg.delete()
        path.unlink(missing_ok=True)


@require_auth
async def cmd_video(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    cam = context.bot_data["cam"]
    if not cam.is_available():
        await update.message.reply_text("Camera not available.")
        return
    try:
        duration = float(context.args[0]) if context.args else VIDEO_DEFAULT_SECONDS
        if not 1 <= duration <= VIDEO_MAX_SECONDS:
            raise ValueError
    except (ValueError, IndexError):
        await update.message.reply_text(
            f"Usage: /video [seconds]  (1–{VIDEO_MAX_SECONDS}, default {VIDEO_DEFAULT_SECONDS})"
        )
        return
    path = Path(f"/tmp/tkj_video_{update.message.chat_id}.mp4")
    msg = await update.message.reply_text(f"Recording {duration:.0f}s...")
    try:
        async with context.bot_data["cam_lock"]:
            await asyncio.wait_for(
                asyncio.to_thread(cam.capture_video, str(path), duration),
                timeout=duration + CAMERA_TIMEOUT_VIDEO_OVERHEAD,
            )
        with path.open("rb") as f:
            await update.message.reply_video(f, duration=int(duration))
    except asyncio.TimeoutError:
        await update.message.reply_text("Video capture timed out.")
    except Exception:
        await update.message.reply_text("Video capture failed.")
    finally:
        await msg.delete()
        path.unlink(missing_ok=True)


@require_auth
async def cmd_unknown(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    await update.message.reply_text("Unknown command. Use /start to list commands.")


async def error_handler(update: object, context: "ContextTypes.DEFAULT_TYPE"):
    logging.error("Exception while handling update:", exc_info=context.error)


async def post_init(application: "Application"):
    await application.bot.set_my_commands([
        ("start",       "List all commands"),
        ("temp",        "Read current temperatures"),
        ("set",         "Start periodic updates: /set <seconds>"),
        ("unset",       "Stop periodic updates"),
        ("trend",       "Temperature trend chart: /trend 3h  /trend 2d  /trend 30m"),
        ("join",        "Join the bot with an invite code: /join <code>"),
        ("invite",      "[owner] Generate a one-time invite code"),
        ("listusers",   "[owner] List all registered users"),
        ("removeuser",  "[owner] Remove a user: /removeuser <user_id>"),
        ("unban",       "[owner] Lift a join-attempt ban: /unban <user_id>"),
        ("photo",       "Capture a still photo"),
        ("video",       "Record a short video: /video [seconds]"),
    ])
    db = application.bot_data.get("db")
    if db and application.job_queue:
        for chat_id_str, interval in db.getAllJobs():
            application.job_queue.run_repeating(
                _send_temps, interval=interval, chat_id=int(chat_id_str), name=chat_id_str
            )
            logging.info("Restored periodic job for chat_id=%s interval=%ds", chat_id_str, interval)


# ---------- configure / purge ----------

def _systemctl(args: str) -> int:
    return os.system(f"systemctl --user {args}")


def _venv_has_system_site_packages(venv_dir: Path) -> bool:
    cfg = venv_dir / "pyvenv.cfg"
    if not cfg.exists():
        return False
    return "include-system-site-packages = true" in cfg.read_text().lower()


def do_configure():
    import shutil as _shutil

    install_dir = Path(__file__).parent.resolve()
    venv_dir = install_dir / "venv"
    venv_python = venv_dir / "bin" / "python"
    req_file = install_dir / "requirement"

    # libcamera is only available as a system package (not on PyPI), so the
    # venv must expose system site-packages to find it.
    if venv_python.exists() and not _venv_has_system_site_packages(venv_dir):
        print(
            "Recreating virtual environment with --system-site-packages "
            "(required for libcamera)...",
            flush=True,
        )
        _shutil.rmtree(venv_dir)

    if not venv_python.exists():
        print("Creating virtual environment...", flush=True)
        subprocess.run(
            [sys.executable, "-m", "venv", "--system-site-packages", str(venv_dir)],
            check=True,
        )

    # If we are not already running inside the venv, re-exec with the venv
    # python so the rest of this function has all packages available.
    # Check by directory membership — venv/bin/python is a symlink to the
    # system python, so resolve() makes both paths equal even when we are NOT
    # running from the venv. The sentinel env var prevents a re-exec loop.
    if not Path(sys.executable).is_relative_to(venv_dir):
        if os.environ.get("_TKJ_VENV_EXEC") == "1":
            print("Error: failed to restart with venv python.", file=sys.stderr)
            sys.exit(1)
        os.environ["_TKJ_VENV_EXEC"] = "1"
        os.execv(str(venv_python), [str(venv_python)] + sys.argv)
        # os.execv never returns

    # --- from here we are guaranteed to be running with the venv python ---
    # Install / update packages from the requirement file.
    print("Installing dependencies...", flush=True)
    subprocess.run(
        [str(venv_python), "-m", "pip", "install", "-r", str(req_file)],
        check=True,
    )

    # Camera support is optional — picamera2 requires libcamera which is a
    # system-only package (not on PyPI). Check it is importable before
    # attempting to pip-install picamera2.
    cam_req = install_dir / "requirement-camera"
    if cam_req.exists():
        print("Checking camera dependencies (optional)...", flush=True)
        libcam_ok = subprocess.run(
            [str(venv_python), "-c", "import libcamera"],
            capture_output=True,
        ).returncode == 0
        if not libcam_ok:
            print(
                "  libcamera not found — install via apt, then re-run --configure:\n"
                "    sudo apt install python3-libcamera python3-picamera2 ffmpeg\n"
                "  Camera support disabled until then."
            )
        else:
            print("  Camera support enabled.")

    token = input("Enter your Telegram Bot Token: ").strip()
    if not _valid_token_format(token):
        print("Error: token format is invalid (expected <digits>:<35+ chars>).", file=sys.stderr)
        sys.exit(1)

    print("Validating token with Telegram API...", end=" ", flush=True)
    if not asyncio.run(_validate_token_api(token)):
        sys.exit(1)

    bootstrap_code = secrets.token_urlsafe(12)
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(f"TELEGRAM_BOT_TOKEN={token}\nBOOTSTRAP_CODE={bootstrap_code}\n")
    CONFIG_FILE.chmod(0o600)

    print()
    print("  ┌─ First-time setup ─────────────────────────────────────┐")
    print(f"  │  Bootstrap code:  {bootstrap_code:<38}│")
    print(f"  │  Send to the bot: /join {bootstrap_code:<35}│")
    print("  │  The first user to send this becomes the owner.        │")
    print("  └────────────────────────────────────────────────────────┘")
    print()

    python_exec = str(venv_python)
    SERVICE_DIR.mkdir(parents=True, exist_ok=True)
    SERVICE_FILE.write_text(
        "[Unit]\n"
        "Description=TKJ Temperature Bot\n"
        "After=network.target\n\n"
        "[Service]\n"
        f"WorkingDirectory={install_dir}\n"
        f"ExecStart={python_exec} {install_dir / 'bottest.py'}\n"
        "Restart=on-failure\n"
        f"EnvironmentFile={CONFIG_FILE}\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )

    _systemctl("daemon-reload")
    _systemctl(f"enable {SERVICE_NAME}")
    _systemctl(f"start {SERVICE_NAME}")

    # Allow the service to survive reboots without an active login session.
    os.system(f"loginctl enable-linger {os.environ.get('USER', '')}")

    print(f"Service {SERVICE_NAME} installed, enabled, and started (user-level).")


def do_purge():
    _systemctl(f"stop {SERVICE_NAME} ")
    _systemctl(f"disable {SERVICE_NAME}")

    for path in (SERVICE_FILE, CONFIG_FILE):
        if path.exists():
            path.unlink()
            print(f"Removed {path}")

    for d in (SERVICE_DIR, CONFIG_DIR):
        try:
            d.rmdir()
        except OSError:
            pass

    _systemctl("daemon-reload")

    install_dir = Path(__file__).parent

    db_path = install_dir / "labtemperatures.db"
    if db_path.exists():
        answer = input(f"Remove database {db_path}? [y/N] ").strip().lower()
        if answer == "y":
            db_path.unlink()
            print(f"Removed {db_path}")

    venv_dir = install_dir / "venv"
    if venv_dir.exists():
        answer = input(f"Remove virtual environment {venv_dir}? [y/N] ").strip().lower()
        if answer == "y":
            import shutil
            shutil.rmtree(venv_dir)
            print(f"Removed {venv_dir}")

    print("Purge complete.")


# ---------- main ----------

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="TKJ temperature bot")
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--configure", action="store_true",
        help="Create venv, install dependencies, prompt for bot token, and install the systemd service",
    )
    group.add_argument(
        "--purge", action="store_true",
        help="Stop and remove the systemd service and configuration files",
    )
    args = parser.parse_args()

    if args.configure:
        do_configure()
        sys.exit(0)

    if args.purge:
        do_purge()
        sys.exit(0)

    # Normal startup: dependencies must be available.
    if not _DEPS_OK:
        print(
            "Error: dependencies are not installed.\n"
            "Activate the virtual environment or\n"
            f"Run:  python3 {Path(__file__).name} --configure\n",
            file=sys.stderr,
        )
        sys.exit(1)

    token = _load_token()
    if not token:
        print(
            "Error: TELEGRAM_BOT_TOKEN is not configured.\n"
            f"Run:  python3 {Path(__file__).name} --configure\n"
            "or set the TELEGRAM_BOT_TOKEN environment variable.",
            file=sys.stderr,
        )
        sys.exit(1)

    if not _valid_token_format(token):
        print("Error: TELEGRAM_BOT_TOKEN format is invalid.", file=sys.stderr)
        sys.exit(1)

    if not asyncio.run(_validate_token_api(token)):
        sys.exit(1)

    watcher = LabWatcher()
    watcher.start(POLL_INTERVAL_SECONDS)

    db = DbHandler()

    app = (
        ApplicationBuilder()
        .token(token)
        .post_init(post_init)
        .build()
    )
    app.bot_data["watcher"] = watcher
    app.bot_data["db"] = db
    app.bot_data["bootstrap_code"] = _load_bootstrap_code() or None
    app.bot_data["cam"] = CamHandler()
    app.bot_data["cam_lock"] = asyncio.Lock()

    app.add_handler(CommandHandler("join", cmd_join))
    app.add_handler(CommandHandler(["start", "help"], cmd_start))
    app.add_handler(CommandHandler("temp", cmd_temp))
    app.add_handler(CommandHandler("set", cmd_set))
    app.add_handler(CommandHandler("unset", cmd_unset))
    app.add_handler(CommandHandler("trend", cmd_trend))
    app.add_handler(CommandHandler("invite", cmd_invite))
    app.add_handler(CommandHandler("listusers", cmd_listusers))
    app.add_handler(CommandHandler("removeuser", cmd_removeuser))
    app.add_handler(CommandHandler("unban", cmd_unban))
    app.add_handler(CommandHandler("photo", cmd_photo))
    app.add_handler(CommandHandler("video", cmd_video))
    app.add_handler(MessageHandler(filters.COMMAND, cmd_unknown))
    app.add_error_handler(error_handler)

    try:
        app.run_polling()
    finally:
        watcher.terminate()
