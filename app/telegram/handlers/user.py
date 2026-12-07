from datetime import datetime
from app.db import GetDB, crud
from app.models.user import UserResponse
from app.telegram import bot
from app.telegram.utils.shared import status_names, statuses
from telebot.custom_filters import ChatFilter
from telebot.util import extract_arguments

from app.utils.system import readable_size

bot.add_custom_filter(ChatFilter())


@bot.message_handler(commands=['usage'])
def usage_command(message):
    username = extract_arguments(message.text)
    if not username:
        return bot.reply_to(message, 'نحوه استفاده: `/usage <username>`', parse_mode='MarkdownV2')

    with GetDB() as db:
        dbuser = crud.get_user(db, username)

        if not dbuser:
            return bot.reply_to(message, "❌ کاربری با این نام پیدا نشد.")
        user = UserResponse.model_validate(dbuser)

        text = f'''\
┌─{statuses[user.status]} <b>وضعیت:</b> <code>{status_names[user.status]}</code>
│          └─<b>نام کاربری:</b> <code>{user.username}</code>
│
├─🔋 <b>سقف حجم:</b> <code>{readable_size(user.data_limit) if user.data_limit else 'نامحدود'}</code>
│          └─<b>حجم مصرف‌شده:</b> <code>{readable_size(user.used_traffic) if user.used_traffic else "-"}</code>
│
└─📅 <b>تاریخ انقضا:</b> <code>{datetime.fromtimestamp(user.expire).date() if user.expire else 'هرگز'}</code>
            └─<b>روزهای باقی‌مانده:</b> <code>{(datetime.fromtimestamp(user.expire or 0) - datetime.now()).days if user.expire else '-'}</code>'''

    return bot.reply_to(message, text, parse_mode='HTML')
