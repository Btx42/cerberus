# tkj_bot

Telegram bot that reads temperatures from DS18B20 1-wire sensors and reports them on demand or on a schedule.

---

## 1. Get a Telegram Bot Token from BotFather

1. Open Telegram and search for **@BotFather**
2. Send `/newbot`
3. Choose a display name (e.g. `Lab Temperature Bot`)
4. Choose a username ending in `bot` (e.g. `labtemp_bot`)
5. BotFather replies with your token, which looks like:

   ```
   1234567890:AAxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
   ```

6. Copy it — you will need it during `--configure`.

---

## 2. Prerequisites

### Enable 1-wire on Raspberry Pi

Run in a terminal on the Raspberrry Pi `raspi-config`

![Enable the one wire interface 1](./img/raspi-config-interface.png)
![Enable the one wire interface 2](./img/raspi-config-interface-1wire.png )

Now you have to reboot the device.

Verify sensors are detected after reboot:

```bash
ls /sys/bus/w1/devices/
# should list entries like 28-012032e97628
```

### Python dependencies

Python 3.11 or newer is required. No manual installation needed — `--configure` handles it.

---

## 3. Install and configure

Run once (no root needed) to create the venv, install packages, set the token, and install the user-level systemd service:

```bash
python3 bottest.py --configure
```

This will:
- Create `venv/` in the project directory and install all dependencies
- Prompt for your bot token and validate it against the Telegram API
- Save the token to `~/.config/tkj_bot/tkj_bot.conf` (mode 600)
- Create `~/.config/systemd/user/tkj_bot.service`
- Enable and start the service automatically
- Call `loginctl enable-linger` so the service survives reboot without a login session

The bot token is never stored in the source code.

You can follow the execution by running
```bash
journalctl -f --user-unit tkj_bot
```

---

## 4. Manage the service

```bash
systemctl --user status towa_bot
systemctl --user restart towa_bot
journalctl --user -u towa_bot -f
```

---

## 5. Running manually (without systemd)

```bash
systemctl --user stop towa_bot
export TELEGRAM_BOT_TOKEN="<your-token>"
venv/bin/python bottest.py
```

The bot exits immediately with an error if the token is missing or the Telegram API cannot be reached.

Don't forget to restart the service once all test are done
```bash
systemctl --user restart towa_bot
```

---

## 6. Uninstall

```bash
venv/bin/python bottest.py --purge
```

This stops and disables the service, removes the service file and config, and optionally removes the database.

---

## 7. Bot Commands

| Command | Description |
|---|---|
| `/start` or `/help` | List all available commands |
| `/temp` | Read current temperatures immediately |
| `/set <seconds>` | Start periodic temperature updates (e.g. `/set 60`) |
| `/unset` | Stop periodic updates |
| `/trend <period>` | Temperature trend chart (e.g. `/trend 3h`, `/trend 2d`, `/trend 30m`) |

---

## 8. File Overview

| File | Purpose |
|---|---|
| `bottest.py` | Bot entry point, command handlers, and install/purge logic |
| `labwatcher.py` | Reads 1-wire sensors, stores to DB, generates trend plots |
| `dbhandler.py` | SQLite persistence via SQLAlchemy |
| `labtemperatures.db` | Auto-created SQLite database (gitignored) |
