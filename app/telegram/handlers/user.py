from datetime import datetime
from app.db import GetDB, crud
from app.models.user import UserResponse
from app.telegram import bot
from app.telegram.utils.shared import status_names, statuses
from telebot.custom_filters import ChatFilter
from telebot.util import extract_arguments

from app.utils.system import readable_size
from app.telegram.utils.i18n import T

bot.add_custom_filter(ChatFilter())


@bot.message_handler(commands=['usage'])
def usage_command(message):
    username = extract_arguments(message.text)
    if not username:
        return bot.reply_to(message, T('نحوه استفاده: `/usage <username>`'), parse_mode='MarkdownV2')

    with GetDB() as db:
        dbuser = crud.get_user(db, username)

        if not dbuser:
            return bot.reply_to(message, T("❌ کاربری با این نام پیدا نشد."))
        user = UserResponse.model_validate(dbuser)

        text = T('┌─{} <b>وضعیت:</b> <code>{}</code>\n│          └─<b>نام کاربری:</b> <code>{}</code>\n│\n├─🔋 <b>سقف حجم:</b> <code>{}</code>\n│          └─<b>حجم مصرف\u200cشده:</b> <code>{}</code>\n│\n└─📅 <b>تاریخ انقضا:</b> <code>{}</code>\n            └─<b>روزهای باقی\u200cمانده:</b> <code>{}</code>').format(statuses[user.status], status_names[user.status], user.username, readable_size(user.data_limit) if user.data_limit else T('نامحدود'), readable_size(user.used_traffic) if user.used_traffic else '-', datetime.fromtimestamp(user.expire).date() if user.expire else T('هرگز'), (datetime.fromtimestamp(user.expire or 0) - datetime.now()).days if user.expire else '-')

    return bot.reply_to(message, text, parse_mode='HTML')
