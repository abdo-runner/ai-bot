# APK pipeline (GitHub Actions + Capacitor)

## مرة واحدة (وكيل البوت)
1. انسخ فولدر `apk/` كامل لريبو `abdo-runner/ai-bot` (فيه `android/` جاهز، و`.github/workflows/apk.yml`).
2. Commit + push على `main`.
3. تأكد إن Actions مفعّل وإن `build-apk` ظاهر في تبويب Actions.

## لكل تطبيق (من البوت)
```python
from apk_build import build_apk
path = await asyncio.to_thread(build_apk, slug, html_text, title)   # بيرجّع /tmp/zk_apk/<slug>.apk
await bot.send_document(chat_id, InputFile(open(path, "rb"), filename), visible_file_name=title + ".apk")
```
- الوقت المتوقع: ٣–٦ دقايق أول مرة (تحميل Gradle + SDK)، وبعدها ٢–٤ دقايق.
- لو الـworkflow فشل، `build_apk` بيرفع `RuntimeError` فيه رابط التشغيل بالأخطاء.
- الـAPK debug موقّع بمفتاح debug — بيتثبّت على أي جهاز لما المستخدم يفعّل «تثبيت من مصدر غير معروف».

## الفحص قبل الإرسال
```python
from apk_check import check
assert check(path)["ok"]
```
بيتأكد من: AndroidManifest موجود، APK موقّع، فيه dex، و`assets/public/index.html` جواه هو التطبيق نفسه وRTL.

## لو عايز APK release موقّع بمفتاحك
زوّد في الريبو سيكرتس: `KEYSTORE_B64`, `KEY_ALIAS`, `KEY_PASSWORD`, `STORE_PASSWORD`، وأضف step يفكّ الـkeystore ويعمل `assembleRelease` بـsigningConfig.
