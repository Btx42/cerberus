# tkj_bot

Telegram bot that reads temperatures from DS18B20 1-wire sensors and reports them on demand or on a schedule.

Access is invite-only: only users with a valid code can interact with the bot.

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

First of all install development file for `libcap` which are required to install the picamera2 python module with pip.
```bash
sudo apt install libcap-dev
```

Then run the following command once (no root needed) to create the venv, install packages, set the token, and install the user-level systemd service:

```bash
python3 bottest.py --configure
```

This will:
- Create `venv/` in the project directory and install all dependencies
- Prompt for your bot token and validate it against the Telegram API
- Save the token to `~/.config/tkj_bot/tkj_bot.conf` (mode 600)
- Generate a one-time **bootstrap code** and print it to the terminal
- Create `~/.config/systemd/user/tkj_bot.service`
- Enable and start the service automatically
- Call `loginctl enable-linger` so the service survives reboot without a login session

The bot token is never stored in the source code.

You can follow the execution by running
```bash
journalctl -f --user-unit tkj_bot
```

---

## 4. First login — become the owner

After `--configure`, the terminal prints a bootstrap code:

```
  ┌─ First-time setup ─────────────────────────────────────┐
  │  Bootstrap code:  abc123xyz456def7                     │
  │  Send to the bot: /join abc123xyz456def7               │
  │  The first user to send this becomes the owner.        │
  └────────────────────────────────────────────────────────┘
```

Open Telegram, send that `/join <code>` message to your bot, and you become the owner. The code is deleted from the config file immediately and cannot be reused.

---

## 5. Managing users

Only the owner can add and remove users.

### Adding a user

Generate a single-use invite code:

```
/invite
```

The bot replies with a code valid for **24 hours**. Share it with the person you want to add — they send:

```
/join <code>
```

### Listing users

```
/listusers
```

Returns each user's display name, Telegram ID, and role. The Telegram ID is what you use for `/removeuser` and `/unban`.

### Removing a user

```
/removeuser <user_id>
```

Cancels any active periodic update job for that user and removes them from the database.

### Security — failed join attempts

To prevent brute-forcing of invite codes:

- After **3 failed** `/join` attempts the owner receives a warning with the user's name and Telegram ID.
- After **5 failed** attempts the user is locked out for **1 hour**. The owner receives a notification with a ready-to-use unban command.
- The owner can lift a ban early:

```
/unban <user_id>
```

---

## 6. Camera support (optional)

The bot supports the OV5647 (Raspberry Pi Camera Module v1) via `picamera2`.

### System dependencies

`libcamera` is not available on PyPI — it must be installed via apt **before** running `--configure`:

```bash
sudo apt install python3-libcamera python3-picamera2 ffmpeg
```

`--configure` creates the venv with `--system-site-packages` so it can find `libcamera`, then installs `picamera2` from PyPI on top. If the apt packages are missing, `--configure` will print the above command and skip camera setup without failing.

### Enabling the camera on Raspberry Pi

Enable the camera interface in `raspi-config` → Interface Options → Camera, then reboot.

### Behaviour when camera is absent

If `picamera2` is not installed or no camera is detected at startup, `/photo` and
`/video` reply with "Camera not available." All other bot functions are unaffected.

---

## 7. Manage the service

```bash
systemctl --user status towa_bot
systemctl --user restart towa_bot
journalctl --user -u towa_bot -f
```

---

## 8. Running manually (without systemd)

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

## 9. Uninstall

```bash
venv/bin/python bottest.py --purge
```

This stops and disables the service, removes the service file and config, and optionally removes the database.

---

## 10. Bot Commands

### Available to all registered users

| Command | Description |
|---|---|
| `/start` or `/help` | List all available commands |
| `/temp` | Read current temperatures immediately |
| `/set <seconds>` | Start periodic temperature updates (e.g. `/set 60`) |
| `/unset` | Stop periodic updates |
| `/trend <period>` | Temperature trend chart (e.g. `/trend 3h`, `/trend 2d`, `/trend 30m`) |
| `/photo` | Capture a still photo |
| `/video [seconds]` | Record a short video (default 5s, max 30s) |
| `/join <code>` | Join the bot using an invite or bootstrap code |

If a sensor is disconnected or fails to read, the bot reports `read error` for that sensor rather than showing stale data. If no sensors are detected at all, the bot reports `No sensors detected.`

If the camera is not available, `/photo` and `/video` reply with "Camera not available."

### Owner only

| Command | Description |
|---|---|
| `/invite` | Generate a one-time invite code (valid 24 hours) |
| `/listusers` | List all registered users with their IDs and roles |
| `/removeuser <user_id>` | Remove a user and cancel their periodic jobs |
| `/unban <user_id>` | Lift a failed-attempt lockout early |

---

## 11. File Overview

| File | Purpose |
|---|---|
| `bottest.py` | Bot entry point, command handlers, and install/purge logic |
| `labwatcher.py` | Reads 1-wire sensors, stores to DB, generates trend plots |
| `camhandler.py` | OV5647 camera capture (photo and video), graceful degradation |
| `dbhandler.py` | SQLite persistence via SQLAlchemy |
| `requirement` | Core pip dependencies |
| `requirement-camera` | Optional camera pip dependencies (`picamera2`) |
| `labtemperatures.db` | Auto-created SQLite database (gitignored) |
