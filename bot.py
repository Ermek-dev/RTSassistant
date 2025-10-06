# bot.py
import os
import logging
import time
from io import BytesIO

from telegram import ChatAction, Update
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

from supabase_client import supabase_admin, BUCKET_NAME, SIGNED_URL_EXPIRES_SECONDS

# Logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Привет! Отправь фото — я загружу его в Supabase и верну ссылку.")

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Отправь фото (или несколько). Бот сохранит их для видеографов.")

async def photo_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if msg is None or not msg.photo:
        await update.message.reply_text("Не вижу фото в сообщении.")
        return

    user = msg.from_user
    tg_user_id = user.id
    logger.info("Received photo from %s (%s)", user.username or user.full_name, tg_user_id)

    file_obj = msg.photo[-1]  # biggest
    file_id = file_obj.file_id

    await context.bot.send_chat_action(chat_id=msg.chat_id, action=ChatAction.UPLOAD_PHOTO)

    try:
        tg_file = await context.bot.get_file(file_id)
        file_bytes = await tg_file.download_as_bytearray()
    except Exception as e:
        logger.exception("Failed to download file from Telegram: %s", e)
        await msg.reply_text("Не удалось скачать фото из Telegram. Попробуйте снова.")
        return

    ts = int(time.time())
    filename = f"{ts}_{file_id}.jpg"
    path = f"videographer/{tg_user_id}/{filename}"

    # prepare file-like object
    file_like = BytesIO(bytes(file_bytes))
    file_like.name = filename
    file_like.seek(0)

    metadata = {
        "uploader": str(tg_user_id),
        "source": "telegram_bot"
    }

    try:
        # upload (server-side, service role)
        upload_resp = supabase_admin.storage.from_(BUCKET_NAME).upload(path, file_like, {"content_type": "image/jpeg", "upsert": False, "metadata": metadata})
        # normalize response
        if isinstance(upload_resp, dict) and upload_resp.get("error"):
            raise RuntimeError(upload_resp["error"])
        uploaded_data = (upload_resp.get("data") if isinstance(upload_resp, dict) else upload_resp) or {}
        uploaded_path = uploaded_data.get("path") or uploaded_data.get("Key") or path

        # create signed url (private bucket)
        signed_resp = supabase_admin.storage.from_(BUCKET_NAME).create_signed_url(uploaded_path, SIGNED_URL_EXPIRES_SECONDS)
        signed_url = None
        if isinstance(signed_resp, dict):
            # different versions: signed_url under various keys
            signed_url = (signed_resp.get("data") or {}).get("signedUrl") or signed_resp.get("signedURL") or signed_resp.get("signed_url")
        else:
            signed_url = getattr(signed_resp, "signedUrl", None)

        # insert into uploads table
        record = {
            "uploader_id": str(tg_user_id),   # storing Telegram ID as text — adapt if you map to users.uuid
            "filename": filename,
            "path": uploaded_path,
            "link": signed_url,
            "file_type": "image/jpeg",
            "file_size": len(file_bytes),
            "metadata": {"telegram_user": tg_user_id, "source": "telegram_bot"}
        }
        ins = supabase_admin.table("uploads").insert(record).execute()
        if isinstance(ins, dict) and ins.get("error"):
            logger.warning("Failed to insert uploads row: %s", ins["error"])
        else:
            logger.info("Inserted uploads record")

    except Exception as e:
        logger.exception("Upload failed: %s", e)
        await msg.reply_text("Ошибка при загрузке на хранилище. Сообщите администратору.")
        return

    if signed_url:
        await msg.reply_text(f"Фото загружено ✅\nСсылка (истекает через {SIGNED_URL_EXPIRES_SECONDS} сек):\n{signed_url}")
    else:
        await msg.reply_text("Фото загружено, но ссылка не получена. Проверьте панель администратора.")

async def echo_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Отправь фото, и я сохраню его для видеографов.")

def run():
    TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
    if not TELEGRAM_TOKEN:
        logger.critical("TELEGRAM_TOKEN not set")
        raise SystemExit("TELEGRAM_TOKEN required")

    app = ApplicationBuilder().token(TELEGRAM_TOKEN).concurrent_updates(True).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(MessageHandler(filters.PHOTO, photo_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, echo_handler))

    logger.info("Bot started")
    app.run_polling(allowed_updates=["message", "edited_message"])

if __name__ == "__main__":
    run()
