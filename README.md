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
- `OWNER_EMAIL` - application owner email (defaults to `abdomahmoud3856@gmail.com`)
- `GITHUB_OAUTH_CLIENT_ID` / `GITHUB_OAUTH_CLIENT_SECRET` - GitHub OAuth sign-in credentials
- `SESSION_SECRET` - persistent random key for secure owner sessions
- `TELEGRAM_CHANNEL_ID` - default channel for scheduled Telegram publishing
- `DISCORD_WEBHOOK_URL` / `SLACK_WEBHOOK_URL` - optional channel publishing integrations
- `X_USER_ACCESS_TOKEN` - X API user access token with post-writing permission
- `FACEBOOK_PAGE_ID` / `FACEBOOK_PAGE_ACCESS_TOKEN` - Meta Page publishing credentials
- `INSTAGRAM_BUSINESS_USER_ID` / `INSTAGRAM_ACCESS_TOKEN` - Instagram professional account credentials
- `META_GRAPH_API_VERSION` - Meta Graph API version (default `v24.0`)
- `PUBLISH_DB_PATH` - SQLite file for queued social posts

## Run

- Build: `pip install -r requirements.txt`
- Start: `gunicorn --workers 1 --threads 8 --timeout 180 --bind 0.0.0.0:$PORT app:app`

## النشر على Render

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/abdo-runner/ai-bot)

بعد النشر، ضع عنوان الخدمة المخصص في متغير `PUBLIC_URL`، ثم أعد نشر الخدمة.

## Web interface

Open `/` or `/studio` to use the complete AI studio:

- الدردشة الذكية واختيار المزود
- إنشاء المشاريع وتوليد مواقع كاملة بالذكاء
- محرر ملفات ومعاينة مباشرة داخل المتصفح
- توليد صور ومعاينات فيديو قابلة للتسجيل
- تسجيل دخول المالك عبر GitHub OAuth بعد التحقق من البريد الموثق
- تحرير ملفات التطبيق من لوحة المالك وحفظها ودفعها إلى GitHub
- إنشاء مسودات منشورات عربية، والنشر أو الجدولة إلى Telegram وDiscord وSlack وX وFacebook وInstagram
- متابعة حالة مستودع GitHub المحلي

### إعداد دخول المالك والنشر

أنشئ GitHub OAuth App واجعل عنوان callback هو
`<PUBLIC_URL>/api/auth/github/callback`، ثم أضف معرّف العميل وسر العميل إلى
إعدادات بيئة الاستضافة. يجب أن يطابق البريد الموثق في حساب GitHub قيمة
`OWNER_EMAIL`. عيّن `SESSION_SECRET` ثابتًا وآمنًا. لدفع تعديلات الملفات من لوحة
المالك، وفّر `GITHUB_TOKEN` بصلاحية محتوى المستودع. النشر الاجتماعي يحتاج بيانات
اعتماد رسمية لكل منصة، وبوت تيليجرام يجب أن يكون مشرفًا في القناة. جدولة المنشورات
تعمل ما دامت الخدمة مستمرة التشغيل. الوسائط للنشر تحتاج رابط HTTPS عامًا؛ يدعم
الربط الرسمي النصوص والصور والفيديو حسب إمكانات كل منصة. ليظهر تعديل الشفرة لكل
المستخدمين، اربط فرع `main` بمنصة الاستضافة وفَعّل النشر التلقائي بعد كل دفع.

```bash
curl -X POST "$PUBLIC_URL/api/chat" \
  -H "Content-Type: application/json" \
  -H "X-API-Key: $WEB_API_KEY" \
  -d '{"prompt":"Build a simple Flask TODO app"}'
```
