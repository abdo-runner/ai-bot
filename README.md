# ai-bot

Telegram AI assistant bot. `ai_bot.py` is the original single-file bot (unchanged except
`ADMIN_ID` on line 3 and the leaked token literal on line 57, which is now a placeholder).
`app.py` is a thin webhook launcher so the bot can run on a host that only exposes HTTP.

## Environment variables

- `BOT_TOKEN` - bot token from BotFather (required)
- `ADMIN_ID` - Telegram user id of the admin
- `WEBHOOK_SECRET` - random string used in the webhook path
- `PUBLIC_URL` - public base URL of this service, e.g. https://example.onrender.com
- `DATABASE_PATH` - optional sqlite path (default src/database/bot.db)

## Run

- Build: `pip install -r requirements.txt`
- Start: `gunicorn --workers 1 --threads 8 --timeout 180 --bind 0.0.0.0:$PORT app:app`
