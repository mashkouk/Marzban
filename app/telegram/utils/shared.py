import re
from datetime import datetime as dt

from dateutil.relativedelta import relativedelta

from app.models.user import User, UserResponse, UserStatus
from app.models.user_template import UserTemplate
from app.utils.system import readable_size

statuses = {
    UserStatus.active: "✅",
    UserStatus.expired: "🕰",
    UserStatus.limited: "🪫",
    UserStatus.disabled: "❌",
    UserStatus.on_hold: "🔌",
}

status_names = {
    UserStatus.active: "فعال",
    UserStatus.expired: "منقضی",
    UserStatus.limited: "محدود",
    UserStatus.disabled: "غیرفعال",
    UserStatus.on_hold: "در انتظار",
}


def time_to_string(time: dt):
    now = dt.now()
    if time < now:
        delta = now - time
        days = delta.days
        hours, remainder = divmod(delta.seconds, 3600)
        minutes, _ = divmod(remainder, 60)
        if days > 0:
            return f"حدود <code>{days}</code> روز پیش"
        elif hours > 0:
            return f"حدود <code>{hours}</code> ساعت پیش"
        elif minutes > 0:
            return f"حدود <code>{minutes}</code> دقیقه پیش"
        else:
            return "همین حالا"
    else:
        delta = time - now
        days = delta.days
        hours, remainder = divmod(delta.seconds, 3600)
        minutes, _ = divmod(remainder, 60)
        if days > 0:
            return f"حدود <code>{days}</code> روز دیگر"
        elif hours > 0:
            return f"حدود <code>{hours}</code> ساعت دیگر"
        elif minutes > 0:
            return f"حدود <code>{minutes}</code> دقیقه دیگر"
        else:
            return "خیلی زود"


def get_user_info_text(db_user: User) -> str:
    user: UserResponse = UserResponse.model_validate(db_user)
    data_limit = readable_size(user.data_limit) if user.data_limit else "نامحدود"
    used_traffic = readable_size(user.used_traffic) if user.used_traffic else "-"
    data_left = readable_size(user.data_limit - user.used_traffic) if user.data_limit else "-"
    on_hold_timeout = user.on_hold_timeout.strftime("%Y-%m-%d") if user.on_hold_timeout else "-"
    on_hold_duration = user.on_hold_expire_duration // (24*60*60) if user.on_hold_expire_duration else None
    expiry_date = dt.fromtimestamp(user.expire).date() if user.expire else "هرگز"
    time_left = time_to_string(dt.fromtimestamp(user.expire)) if user.expire else "-"
    online_at = time_to_string(user.online_at) if user.online_at else "-"
    sub_updated_at = time_to_string(user.sub_updated_at) if user.sub_updated_at else "-"
    if user.status == UserStatus.on_hold:
        expiry_text = f"⏰ <b>مدت حالت در انتظار:</b> <code>{on_hold_duration} روز</code> (شروع خودکار در <code>{
            on_hold_timeout}</code>)"
    else:
        expiry_text = f"📅 <b>تاریخ انقضا:</b> <code>{expiry_date}</code> ({time_left})"
    return f"""\
{statuses[user.status]} <b>وضعیت:</b> <code>{status_names[user.status]}</code>

🔤 <b>نام کاربری:</b> <code>{user.username}</code>

🔋 <b>سقف حجم:</b> <code>{data_limit}</code>
📶 <b>حجم مصرف‌شده:</b> <code>{used_traffic}</code> (<code>{data_left}</code> باقی‌مانده)
{expiry_text}

🔌 <b>آخرین اتصال:</b> {online_at}
🔄 <b>آخرین به‌روزرسانی اشتراک:</b> {sub_updated_at}
📱 <b>آخرین کلاینت اشتراک:</b> <blockquote>{user.sub_last_user_agent or "-"}</blockquote>

📝 <b>یادداشت:</b> <blockquote expandable>{user.note or "خالی"}</blockquote>
👨‍💻 <b>ادمین:</b> <code>{db_user.admin.username if db_user.admin else "-"}</code>
🚀 <b><a href="{user.subscription_url}">اشتراک</a>:</b> <code>{user.subscription_url}</code>"""


def get_template_info_text(template: UserTemplate):
    protocols = ""
    for p, inbounds in template.inbounds.items():
        protocols += f"\n├─ <b>{p.upper()}</b>\n"
        protocols += "├───" + ", ".join([f"<code>{i}</code>" for i in inbounds])
    data_limit = readable_size(template.data_limit) if template.data_limit else "نامحدود"
    expire = ((dt.now() + relativedelta(seconds=template.expire_duration))
              .strftime("%Y-%m-%d")) if template.expire_duration else "هرگز"
    text = f"""
📊 اطلاعات قالب:
شناسه: <b>{template.id}</b>
سقف حجم: <b>{data_limit}</b>
تاریخ انقضا: <b>{expire}</b>
پیشوند نام کاربری: <b>{template.username_prefix if template.username_prefix else "-"}</b>
پسوند نام کاربری: <b>{template.username_suffix if template.username_suffix else "-"}</b>
پروتکل‌ها: {protocols}"""
    return text


def get_number_at_end(username: str):
    n = re.search(r'(\d+)$', username)
    if n:
        return n.group(1)
