# ai-bot

AI assistant and code studio with a Telegram bot, web chat, multi-provider fallback,
project creation and preview, image and video studio tools, channel sending, and GitHub status.
`ai_bot.py` contains the bot and AI providers. `app.py` provides
the webhook, health endpoints, and web interface.

## Environment variables

- `BOT_TOKEN` - bot token from BotFather (required)
- `ADMIN_ID` - Telegram user id of the admin
- `WEBHOOK_SECRET` - random string used in the webhook path
- `PUBLIC_URL` - public base URL of this service, e.g. https://example.onrender.com
- `DATABASE_PATH` - optional sqlite path (default src/database/bot.db)
- `WEB_API_KEY` - optional key for `/api/chat`, `/api/image`, and `/api/providers`
- `OPENROUTER_API_KEY` - optional OpenRouter provider key
- `DEEPINFRA_API_KEY` - optional DeepInfra provider key
- `WORKSPACE_PATH` - project workspace directory (default `workspace/`)
- `GITHUB_TOKEN` or `GH_TOKEN` - optional token for GitHub status and repository tools

## Run

- Build: `pip install -r requirements.txt`
- Start: `gunicorn --workers 1 --threads 8 --timeout 180 --bind 0.0.0.0:$PORT app:app`

## Web interface

Open `/` or `/studio` to use the complete AI studio:

- الدردشة الذكية واختيار المزود
- إنشاء المشاريع وتوليد مواقع كاملة بالذكاء
- محرر ملفات ومعاينة مباشرة داخل المتصفح
- توليد صور ومعاينات فيديو قابلة للتسجيل
- إرسال رسائل عبر بوت تيليجرام لقناة أو محادثة مصرح بها
- متابعة حالة مستودع GitHub المحلي

```bash
curl -X POST "$PUBLIC_URL/api/chat" \
  -H "Content-Type: application/json" \
  -H "X-API-Key: $WEB_API_KEY" \
  -d '{"prompt":"Build a simple Flask TODO app"}'
```
