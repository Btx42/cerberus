#!/usr/bin/env python3
import argparse
import asyncio
import logging
import os
import re
import subprocess
import sys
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


# ---------- helpers ----------

def _remove_job(name: str, context: "ContextTypes.DEFAULT_TYPE") -> bool:
    jobs = context.job_queue.get_jobs_by_name(name) if context.job_queue else []
    for job in jobs:
        job.schedule_removal()
    return bool(jobs)


def _format_temps(readings: list[tuple[str, float]]) -> str:
    if not readings:
        return "No sensor data available."
    lines = [f"{sid}: {temp:.3f} °C" for sid, temp in readings]
    return "\n".join(lines)


# ---------- periodic job ----------

async def _send_temps(context: "ContextTypes.DEFAULT_TYPE"):
    readings = context.bot_data["watcher"].get_temperatures()
    text = f"[{datetime.now().strftime('%H:%M:%S')}]\n{_format_temps(readings)}"
    await context.bot.send_message(chat_id=context.job.chat_id, text=text)


# ---------- commands ----------

async def cmd_start(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    commands = await context.bot.get_my_commands()
    lines = [f"/{c.command:10} {c.description}" for c in commands]
    await update.message.reply_text("\n".join(lines) or "No commands configured.")


async def cmd_temp(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    readings = context.bot_data["watcher"].read_now()
    await update.message.reply_text(_format_temps(readings))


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


async def cmd_unset(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    removed = _remove_job(str(update.message.chat_id), context)
    context.bot_data["db"].deleteJob(str(update.message.chat_id))
    await update.message.reply_text(
        "Timer cancelled." if removed else "No active timer."
    )


_TREND_UNITS = {"m": 60, "h": 3600, "d": 86400}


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


async def cmd_unknown(update: "Update", context: "ContextTypes.DEFAULT_TYPE"):
    await update.message.reply_text("Unknown command. Use /start to list commands.")


async def error_handler(update: object, context: "ContextTypes.DEFAULT_TYPE"):
    logging.error("Exception while handling update:", exc_info=context.error)


async def post_init(application: "Application"):
    await application.bot.set_my_commands([
        ("start",  "List all commands"),
        ("temp",   "Read current temperatures"),
        ("set",    "Start periodic updates: /set <seconds>"),
        ("unset",  "Stop periodic updates"),
        ("trend",  "Temperature trend chart: /trend 3h  /trend 2d  /trend 30m"),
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


def do_configure():
    install_dir = Path(__file__).parent.resolve()
    venv_python = install_dir / "venv" / "bin" / "python"
    req_file = install_dir / "requirement"

    # Create venv if it does not exist yet.
    if not venv_python.exists():
        print("Creating virtual environment...", flush=True)
        subprocess.run([sys.executable, "-m", "venv", str(install_dir / "venv")], check=True)

    # If we are not already running inside the venv, re-exec with the venv
    # python so the rest of this function has all packages available.
    # Check by directory membership — venv/bin/python is a symlink to the
    # system python, so resolve() makes both paths equal even when we are NOT
    # running from the venv. The sentinel env var prevents a re-exec loop.
    venv_dir = install_dir / "venv"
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

    token = input("Enter your Telegram Bot Token: ").strip()
    if not _valid_token_format(token):
        print("Error: token format is invalid (expected <digits>:<35+ chars>).", file=sys.stderr)
        sys.exit(1)

    print("Validating token with Telegram API...", end=" ", flush=True)
    if not asyncio.run(_validate_token_api(token)):
        sys.exit(1)

    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(f"TELEGRAM_BOT_TOKEN={token}\n")
    CONFIG_FILE.chmod(0o600)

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

    app.add_handler(CommandHandler(["start", "help"], cmd_start))
    app.add_handler(CommandHandler("temp", cmd_temp))
    app.add_handler(CommandHandler("set", cmd_set))
    app.add_handler(CommandHandler("unset", cmd_unset))
    app.add_handler(CommandHandler("trend", cmd_trend))
    app.add_handler(MessageHandler(filters.COMMAND, cmd_unknown))
    app.add_error_handler(error_handler)

    try:
        app.run_polling()
    finally:
        watcher.terminate()
