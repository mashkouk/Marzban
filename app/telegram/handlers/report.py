import datetime

from app import logger
from app.db.models import User
from app.telegram import bot
from telebot.apihelper import ApiTelegramException
from datetime import datetime
from app.telegram.utils.keyboard import BotKeyboard
from app.utils.system import readable_size
from config import TELEGRAM_ADMIN_ID, TELEGRAM_LOGGER_CHANNEL_ID
from telebot.formatting import escape_html
from app.models.admin import Admin
from app.models.user import UserDataLimitResetStrategy, UserResponse
from app.telegram.utils.i18n import T, get_default_lang, get_lang, set_current_lang
from app.telegram.utils.shared import get_user_status_details


def _use_language(admin: Admin = None):
    """Build panel-triggered reports in the language of the acting admin."""
    if admin is not None and getattr(admin, "telegram_id", None):
        set_current_lang(get_lang(admin.telegram_id))
    else:
        set_current_lang(get_default_lang())


def report(text: str, chat_id: int = None, parse_mode="html", keyboard=None):
    if bot and (TELEGRAM_ADMIN_ID or TELEGRAM_LOGGER_CHANNEL_ID):
        try:
            if TELEGRAM_LOGGER_CHANNEL_ID:
                bot.send_message(TELEGRAM_LOGGER_CHANNEL_ID, text, parse_mode=parse_mode)
            else:
                for admin in TELEGRAM_ADMIN_ID:
                    bot.send_message(admin, text, parse_mode=parse_mode, reply_markup=keyboard)
            if chat_id:
                bot.send_message(chat_id, text, parse_mode=parse_mode)
        except ApiTelegramException as e:
            logger.error(e)


def report_new_user(
        user_id: int,
        username: str,
        by: str,
        expire_date: int,
        data_limit: int,
        proxies: list,
        has_next_plan: bool,
        data_limit_reset_strategy: UserDataLimitResetStrategy,
        admin: Admin = None
):
    _use_language(admin)
    text = T('''\
🆕 <b>#Created</b>
➖➖➖➖➖➖➖➖➖
<b>نام کاربری :</b> <code>{username}</code>
<b>سقف حجم :</b> <code>{data_limit}</code>
<b>تاریخ انقضا :</b> <code>{expire_date}</code>
<b>پروکسی‌ها :</b> <code>{proxies}</code>
<b>استراتژی بازنشانی حجم :</b> <code>{data_limit_reset_strategy}</code>
<b>پلن بعدی :</b> <code>{next_plan}</code>
➖➖➖➖➖➖➖➖➖
<b>متعلق به :</b> <code>{belong_to}</code>
<b>توسط :</b> <b>#{by}</b>''').format(
        belong_to=escape_html(admin.username) if admin else None,
        by=escape_html(by),
        username=escape_html(username),
        data_limit=readable_size(data_limit) if data_limit else T("نامحدود"),
        expire_date=datetime.fromtimestamp(expire_date).strftime("%H:%M:%S %Y-%m-%d") if expire_date else T("هرگز"),
        proxies="" if not proxies else ", ".join([escape_html(proxy) for proxy in proxies]),
        data_limit_reset_strategy=escape_html(data_limit_reset_strategy),
        next_plan=T("دارد") if has_next_plan else T("ندارد"),
    )

    return report(
        chat_id=admin.telegram_id if admin and admin.telegram_id else None,
        text=text,
        keyboard=BotKeyboard.user_menu({
            'username': username,
            'id': user_id,
            'status': 'active'
        }, with_back=False)
    )


def report_user_modification(
        username: str,
        expire_date: int,
        data_limit: int,
        proxies: list,
        has_next_plan: bool,
        by: str,
        data_limit_reset_strategy: UserDataLimitResetStrategy,
        admin: Admin = None
):
    _use_language(admin)
    text = T('''\
✏️ <b>#Modified</b>
➖➖➖➖➖➖➖➖➖
<b>نام کاربری :</b> <code>{username}</code>
<b>سقف حجم :</b> <code>{data_limit}</code>
<b>تاریخ انقضا :</b> <code>{expire_date}</code>
<b>پروتکل‌ها :</b> <code>{protocols}</code>
<b>استراتژی بازنشانی حجم :</b> <code>{data_limit_reset_strategy}</code>
<b>پلن بعدی :</b> <code>{next_plan}</code>
➖➖➖➖➖➖➖➖➖
<b>متعلق به :</b> <code>{belong_to}</code>
<b>توسط :</b> <b>#{by}</b>\
    ''').format(
        belong_to=escape_html(admin.username) if admin else None,
        by=escape_html(by),
        username=escape_html(username),
        data_limit=readable_size(data_limit) if data_limit else T("نامحدود"),
        expire_date=datetime.fromtimestamp(expire_date).strftime("%H:%M:%S %Y-%m-%d") if expire_date else T("هرگز"),
        protocols=', '.join([p for p in proxies]),
        data_limit_reset_strategy=escape_html(data_limit_reset_strategy),
        next_plan=T("دارد") if has_next_plan else T("ندارد"),
    )

    return report(
        chat_id=admin.telegram_id if admin and admin.telegram_id else None,
        text=text,
        keyboard=BotKeyboard.user_menu({'username': username, 'status': 'active'}, with_back=False))


def report_user_deletion(username: str, by: str, admin: Admin = None):
    _use_language(admin)
    text = T('''\
🗑 <b>#Deleted</b>
➖➖➖➖➖➖➖➖➖
<b>نام کاربری</b> : <code>{username}</code>
➖➖➖➖➖➖➖➖➖
<b>متعلق به :</b> <code>{belong_to}</code>
<b>توسط</b> : <b>#{by}</b>\
    ''').format(
        belong_to=escape_html(admin.username) if admin else None,
        by=escape_html(by),
        username=escape_html(username)
    )
    return report(chat_id=admin.telegram_id if admin and admin.telegram_id else None, text=text)


def report_status_change(username: str, status: str, admin: Admin = None, user: UserResponse = None):
    _use_language(admin)
    _status = {
        'active': '✅ <b>#Activated</b>',
        'disabled': '❌ <b>#Disabled</b>',
        'limited': '🪫 <b>#Limited</b>',
        'expired': '🕔 <b>#Expired</b>'
    }
    details = get_user_status_details(user, include_activation=(status == 'active'))
    template = '''\
{status}
➖➖➖➖➖➖➖➖➖
<b>نام کاربری</b> : <code>{username}</code>
{details}
<b>متعلق به :</b> <code>{belong_to}</code>\
    ''' if details else '''\
{status}
➖➖➖➖➖➖➖➖➖
<b>نام کاربری</b> : <code>{username}</code>
<b>متعلق به :</b> <code>{belong_to}</code>\
    '''
    text = T(template).format(
        belong_to=escape_html(admin.username) if admin else None,
        username=escape_html(username),
        details=details,
        status=_status[status]
    )
    return report(chat_id=admin.telegram_id if admin and admin.telegram_id else None, text=text)


def report_user_usage_reset(username: str, by: str, admin: Admin = None):
    _use_language(admin)
    text = T("""  
🔁 <b>#Reset</b>
➖➖➖➖➖➖➖➖➖
<b>نام کاربری</b> : <code>{username}</code>
➖➖➖➖➖➖➖➖➖
<b>متعلق به :</b> <code>{belong_to}</code>
<b>توسط</b> : <b>#{by}</b>\
    """).format(
        belong_to=escape_html(admin.username) if admin else None,
        by=escape_html(by),
        username=escape_html(username)
    )
    return report(chat_id=admin.telegram_id if admin and admin.telegram_id else None, text=text)

def report_user_data_reset_by_next(user: User, admin: Admin = None):
    _use_language(admin)
    text = T("""  
🔁 <b>#AutoReset</b>
➖➖➖➖➖➖➖➖➖
<b>نام کاربری :</b> <code>{username}</code>
<b>سقف حجم :</b> <code>{data_limit}</code>
<b>تاریخ انقضا :</b> <code>{expire_date}</code>
➖➖➖➖➖➖➖➖➖
    """).format(
        username=escape_html(user.username),
        data_limit=readable_size(user.data_limit) if user.data_limit else T("نامحدود"),
        expire_date=datetime.fromtimestamp(user.expire).strftime("%H:%M:%S %Y-%m-%d") if user.expire else T("هرگز"),
    )
    return report(chat_id=admin.telegram_id if admin and admin.telegram_id else None, text=text)


def report_user_subscription_revoked(username: str, by: str, admin: Admin = None):
    _use_language(admin)
    text = T("""  
🔁 <b>#Revoked</b>
➖➖➖➖➖➖➖➖➖
<b>نام کاربری</b> : <code>{username}</code>
➖➖➖➖➖➖➖➖➖
<b>متعلق به :</b> <code>{belong_to}</code>
<b>توسط</b> : <b>#{by}</b>\
    """).format(
        belong_to=escape_html(admin.username) if admin else None,
        by=escape_html(by),
        username=escape_html(username)
    )
    return report(chat_id=admin.telegram_id if admin and admin.telegram_id else None, text=text)


def report_login(username: str, password: str, client_ip: str, status: str):
    _use_language()
    text = T("""  
🔐 <b>#Login</b>
➖➖➖➖➖➖➖➖➖
<b>نام کاربری</b> : <code>{username}</code>
<b>رمز عبور</b> : <code>{password}</code>
<b>IP کلاینت </b>: <code>{client_ip}</code>
➖➖➖➖➖➖➖➖➖
<b>وضعیت ورود </b>: <code>{status}</code>  
    """).format(
        username=escape_html(username),
        password=escape_html(password),
        status=escape_html(status),
        client_ip=escape_html(client_ip)
    )
    return report(text=text)
