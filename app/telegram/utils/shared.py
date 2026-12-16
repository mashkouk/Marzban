import re
from datetime import datetime as dt

from dateutil.relativedelta import relativedelta
from telebot.formatting import escape_html

from app.models.user import User, UserResponse, UserStatus
from app.models.user_template import UserTemplate
from app.utils.system import readable_size
from app.telegram.utils.i18n import T

statuses = {
    UserStatus.active: "✅",
    UserStatus.expired: "🕰",
    UserStatus.limited: "🪫",
    UserStatus.disabled: "❌",
    UserStatus.on_hold: "🔌",
}

class _TranslatedDict(dict):
    """Translate values on access so the language can change at runtime."""

    def __getitem__(self, key):
        return T(super().__getitem__(key))


status_names = _TranslatedDict({
    UserStatus.active: "فعال",
    UserStatus.expired: "منقضی",
    UserStatus.limited: "محدود",
    UserStatus.disabled: "غیرفعال",
    UserStatus.on_hold: "در انتظار",
})


def time_to_string(time: dt):
    now = dt.now()
    if time < now:
        delta = now - time
        days = delta.days
        hours, remainder = divmod(delta.seconds, 3600)
        minutes, _ = divmod(remainder, 60)
        if days > 0:
            return T('حدود <code>{}</code> روز پیش').format(days)
        elif hours > 0:
            return T('حدود <code>{}</code> ساعت پیش').format(hours)
        elif minutes > 0:
            return T('حدود <code>{}</code> دقیقه پیش').format(minutes)
        else:
            return T("همین حالا")
    else:
        delta = time - now
        days = delta.days
        hours, remainder = divmod(delta.seconds, 3600)
        minutes, _ = divmod(remainder, 60)
        if days > 0:
            return T('حدود <code>{}</code> روز دیگر').format(days)
        elif hours > 0:
            return T('حدود <code>{}</code> ساعت دیگر').format(hours)
        elif minutes > 0:
            return T('حدود <code>{}</code> دقیقه دیگر').format(minutes)
        else:
            return T("خیلی زود")


def get_user_status_details(user, include_activation: bool = False) -> str:
    """Extra details shown in account status notifications and log messages."""
    if user is None:
        return ""
    data_limit = readable_size(user.data_limit) if user.data_limit else T("نامحدود")
    used_traffic = readable_size(user.used_traffic) if getattr(user, "used_traffic", None) else readable_size(0)
    if getattr(user, "expire", None):
        expire = user.expire
        expire_ts = expire.timestamp() if isinstance(expire, dt) else expire
        expire_date = dt.fromtimestamp(expire_ts).strftime("%Y-%m-%d %H:%M")
    else:
        expire_date = T("هرگز")
    proxies = getattr(user, "proxies", None) or {}
    if isinstance(proxies, dict):
        protocol_names = list(proxies.keys())
    else:
        protocol_names = [getattr(proxy, "type", proxy) for proxy in proxies]
    protocols = ", ".join(
        escape_html(str(getattr(name, "value", name))) for name in protocol_names
    ) or "-"
    user_agent = getattr(user, "sub_last_user_agent", None)
    app = escape_html(user_agent) if user_agent else "-"
    lines = []
    if include_activation:
        lines.append(
            T("🕒 <b>زمان فعال‌سازی :</b> <code>{}</code>").format(
                dt.now().strftime("%Y-%m-%d %H:%M")
            )
        )
    lines.extend([
        T("📶 <b>سقف حجم :</b> <code>{}</code>").format(data_limit),
        T("📊 <b>حجم مصرف‌شده :</b> <code>{}</code>").format(used_traffic),
        T("📅 <b>تاریخ انقضا :</b> <code>{}</code>").format(expire_date),
        T("🔌 <b>پروتکل‌ها :</b> <code>{}</code>").format(protocols),
        T("📱 <b>برنامه (کلاینت) :</b> <code>{}</code>").format(app),
    ])
    return "\n".join(lines)


def get_user_info_text(db_user: User) -> str:
    user: UserResponse = UserResponse.model_validate(db_user)
    data_limit = readable_size(user.data_limit) if user.data_limit else T("نامحدود")
    used_traffic = readable_size(user.used_traffic) if user.used_traffic else "-"
    data_left = readable_size(user.data_limit - user.used_traffic) if user.data_limit else "-"
    on_hold_timeout = user.on_hold_timeout.strftime("%Y-%m-%d") if user.on_hold_timeout else "-"
    on_hold_duration = user.on_hold_expire_duration // (24*60*60) if user.on_hold_expire_duration else None
    expiry_date = dt.fromtimestamp(user.expire).date() if user.expire else T("هرگز")
    time_left = time_to_string(dt.fromtimestamp(user.expire)) if user.expire else "-"
    online_at = time_to_string(user.online_at) if user.online_at else "-"
    sub_updated_at = time_to_string(user.sub_updated_at) if user.sub_updated_at else "-"
    if user.status == UserStatus.on_hold:
        expiry_text = T('⏰ <b>مدت حالت در انتظار:</b> <code>{} روز</code> (شروع خودکار در <code>{}</code>)').format(on_hold_duration, on_hold_timeout)
    else:
        expiry_text = T('📅 <b>تاریخ انقضا:</b> <code>{}</code> ({})').format(expiry_date, time_left)
    return T('{} <b>وضعیت:</b> <code>{}</code>\n\n🔤 <b>نام کاربری:</b> <code>{}</code>\n\n🔋 <b>سقف حجم:</b> <code>{}</code>\n📶 <b>حجم مصرف\u200cشده:</b> <code>{}</code> (<code>{}</code> باقی\u200cمانده)\n{}\n\n🔌 <b>آخرین اتصال:</b> {}\n🔄 <b>آخرین به\u200cروزرسانی اشتراک:</b> {}\n📱 <b>آخرین کلاینت اشتراک:</b> <blockquote>{}</blockquote>\n\n📝 <b>یادداشت:</b> <blockquote expandable>{}</blockquote>\n👨\u200d💻 <b>ادمین:</b> <code>{}</code>\n🚀 <b><a href="{}">اشتراک</a>:</b> <code>{}</code>').format(statuses[user.status], status_names[user.status], user.username, data_limit, used_traffic, data_left, expiry_text, online_at, sub_updated_at, user.sub_last_user_agent or '-', user.note or T('خالی'), db_user.admin.username if db_user.admin else '-', user.subscription_url, user.subscription_url)


def get_template_info_text(template: UserTemplate):
    protocols = ""
    for p, inbounds in template.inbounds.items():
        protocols += f"\n├─ <b>{p.upper()}</b>\n"
        protocols += "├───" + ", ".join([f"<code>{i}</code>" for i in inbounds])
    data_limit = readable_size(template.data_limit) if template.data_limit else T("نامحدود")
    expire = ((dt.now() + relativedelta(seconds=template.expire_duration))
              .strftime("%Y-%m-%d")) if template.expire_duration else T("هرگز")
    text = T('\n📊 اطلاعات قالب:\nشناسه: <b>{}</b>\nسقف حجم: <b>{}</b>\nتاریخ انقضا: <b>{}</b>\nپیشوند نام کاربری: <b>{}</b>\nپسوند نام کاربری: <b>{}</b>\nپروتکل\u200cها: {}').format(template.id, data_limit, expire, template.username_prefix if template.username_prefix else '-', template.username_suffix if template.username_suffix else '-', protocols)
    return text


def get_number_at_end(username: str):
    n = re.search(r'(\d+)$', username)
    if n:
        return n.group(1)
