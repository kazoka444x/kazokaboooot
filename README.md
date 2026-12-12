# KAZOKA Discord Bot

Discord bot for the KAZOKA Xe server.

## Features
- Stays connected to a voice channel 24/7.
- Welcome embed + auto-role when a member joins.
- `/ban` — ban a member (bot owner only).
- `/clear` — delete messages in a channel (bot owner only).
- Basic anti-spam: flood, mention spam and duplicate messages (auto delete + timeout).
- Keeps running automatically on Windows through Task Scheduler.

## Files
| File | Purpose |
| --- | --- |
| `bot.py` | The bot itself |
| `requirements.txt` | Python dependencies |
| `.env.example` | Copy it to `.env` and fill your values |
| `Run-Bot.bat` | Windows: setup + run + install autostart |
| `Stop-Bot.bat` | Windows: stop the bot |

## Setup (Windows)
1. Install Python 3.11+.
2. Copy `.env.example` to `.env` and fill in `DISCORD_TOKEN`.
3. Run `Run-Bot.bat`.

## Setup (Linux / VPS)
```bash
sudo apt update && sudo apt install -y python3 python3-venv python3-pip ffmpeg
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # then edit .env and add your token
python bot.py
```

## Required Discord permissions
- Manage Roles (auto-role), Manage Messages + Read Message History (`/clear`),
  Moderate Members (anti-spam timeout), Ban Members (`/ban`), Connect + Speak (voice).
- The bot role must be **above** the roles it has to manage.

## Security
- Never commit `.env` — it holds the bot token.
- If the token was ever shared, reset it in the Discord Developer Portal.
