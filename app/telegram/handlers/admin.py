import copy
import io
import math
import os
import random
import re
import shutil
import signal
import string
import subprocess
import threading
from datetime import datetime

import qrcode
import sqlalchemy
from dateutil.relativedelta import relativedelta
from telebot import types
from telebot.apihelper import ApiTelegramException
from telebot.formatting import escape_html
from telebot.util import extract_arguments, user_link

from app import xray
from app.db import GetDB, crud
from app.models.proxy import ProxyTypes
from app.models.user import (
    UserCreate,
    UserModify,
    UserResponse,
    UserStatus,
    UserStatusModify
)
from app.models.user_template import UserTemplateResponse
from app.telegram import bot
from app.telegram.utils.custom_filters import cb_query_equals, cb_query_startswith
from app.telegram.utils.keyboard import BotKeyboard
from app.telegram.utils.shared import (
    get_number_at_end,
    status_names,
    get_template_info_text,
    get_user_info_text,
    get_user_status_details,
    statuses,
    time_to_string
)
from app.utils.store import MemoryStorage
from app.utils.system import cpu_usage, memory_usage, readable_size, realtime_bandwidth
from config import TELEGRAM_DEFAULT_VLESS_FLOW, TELEGRAM_LOGGER_CHANNEL_ID
from app.telegram.utils.i18n import T

mem_store = MemoryStorage()


def get_system_info():
    mem = memory_usage()
    cpu = cpu_usage()
    with GetDB() as db:
        bandwidth = crud.get_system_usage(db)
        total_users = crud.get_users_count(db)
        active_users = crud.get_users_count(db, UserStatus.active)
        onhold_users = crud.get_users_count(db, UserStatus.on_hold)
        online_users = crud.count_online_users(db, 1 / 60)
    return T("""\
🎛 <b>هسته‌های CPU</b>: <code>{cpu_cores}</code>
🖥 <b>مصرف CPU</b>: <code>{cpu_percent}%</code>
➖➖➖➖➖➖➖
📊 <b>کل حافظه</b>: <code>{total_memory}</code>
📈 <b>حافظه مصرف‌شده</b>: <code>{used_memory}</code>
📉 <b>حافظه آزاد</b>: <code>{free_memory}</code>
➖➖➖➖➖➖➖
⬇️ <b>ترافیک دانلود</b>: <code>{down_bandwidth}</code>
⬆️ <b>ترافیک آپلود</b>: <code>{up_bandwidth}</code>
↕️ <b>کل ترافیک</b>: <code>{total_bandwidth}</code>
➖➖➖➖➖➖➖
👥 <b>کل کاربران</b>: <code>{total_users}</code>
🟢 <b>کاربران فعال</b>: <code>{active_users}</code>
🟡 <b>کاربران آنلاین (۱ دقیقه)</b>: <code>{online_users}</code>
🟣 <b>در انتظار</b>: <code>{onhold_users}</code>
🔴 <b>غیرفعال/منقضی</b>: <code>{deactivate_users}</code>
➖➖➖➖➖➖➖
⏫ <b>سرعت آپلود</b>: <code>{up_speed}/s</code>
⏬ <b>سرعت دانلود</b>: <code>{down_speed}/s</code>
""").format(
        cpu_cores=cpu.cores,
        cpu_percent=cpu.percent,
        total_memory=readable_size(mem.total),
        used_memory=readable_size(mem.used),
        free_memory=readable_size(mem.free),
        total_bandwidth=readable_size(bandwidth.uplink + bandwidth.downlink),
        up_bandwidth=readable_size(bandwidth.uplink),
        down_bandwidth=readable_size(bandwidth.downlink),
        total_users=total_users,
        active_users=active_users,
        online_users=online_users,
        onhold_users=onhold_users,
        deactivate_users=total_users - (active_users + onhold_users),
        up_speed=readable_size(realtime_bandwidth().outgoing_bytes),
        down_speed=readable_size(realtime_bandwidth().incoming_bytes)
    )


def schedule_delete_message(chat_id, *message_ids: int) -> None:
    messages: list[int] = mem_store.get(f"{chat_id}:messages_to_delete", [])
    for mid in message_ids:
        messages.append(mid)
    mem_store.set(f"{chat_id}:messages_to_delete", messages)


def cleanup_messages(chat_id: int) -> None:
    messages: list[int] = mem_store.get(f"{chat_id}:messages_to_delete", [])
    for message_id in messages:
        try:
            bot.delete_message(chat_id, message_id)
        except ApiTelegramException:
            pass
    mem_store.set(f"{chat_id}:messages_to_delete", [])


@bot.message_handler(commands=['start', 'help'], is_admin=True)
def help_command(message: types.Message):
    cleanup_messages(message.chat.id)
    bot.clear_step_handler_by_chat_id(message.chat.id)
    return bot.reply_to(message, T("""
{user_link} به پنل مدیریت ربات تلگرام مرزبان خوش آمدید.
از اینجا می‌توانید کاربران و پروکسی‌ها را مدیریت کنید.
برای شروع از دکمه‌های زیر استفاده کنید.
همچنین با دستورهای /user و /search می‌توانید کاربران را ببینید و جستجو کنید.
""").format(
        user_link=user_link(message.from_user)
    ), parse_mode="html", reply_markup=BotKeyboard.main_menu())


@bot.callback_query_handler(cb_query_equals('system'), is_admin=True)
def system_command(call: types.CallbackQuery):
    return bot.edit_message_text(
        get_system_info(),
        call.message.chat.id,
        call.message.message_id,
        parse_mode="HTML",
        reply_markup=BotKeyboard.main_menu()
    )


@bot.callback_query_handler(cb_query_equals('restart'), is_admin=True)
def restart_command(call: types.CallbackQuery):
    bot.edit_message_text(
        T('⚠️ مطمئن هستید؟ این کار هسته Xray را ری‌استارت می‌کند.'),
        call.message.chat.id,
        call.message.message_id,
        reply_markup=BotKeyboard.confirm_action(action='restart')
    )


@bot.callback_query_handler(cb_query_equals('restart_panel'), is_admin=True)
def restart_panel_command(call: types.CallbackQuery):
    bot.edit_message_text(
        T('⚠️ مطمئن هستید؟ این کار پنل مرزبان را ری‌استارت می‌کند.'),
        call.message.chat.id,
        call.message.message_id,
        reply_markup=BotKeyboard.confirm_action(action='restart_panel')
    )


@bot.callback_query_handler(cb_query_startswith('delete:'), is_admin=True)
def delete_user_command(call: types.CallbackQuery):
    username = call.data.split(':')[1]
    bot.edit_message_text(
        T('⚠️ مطمئن هستید؟ کاربر `{}` حذف می\u200cشود.').format(username),
        call.message.chat.id,
        call.message.message_id,
        parse_mode="markdown",
        reply_markup=BotKeyboard.confirm_action(
            action='delete', username=username)
    )


@bot.callback_query_handler(cb_query_startswith("suspend:"), is_admin=True)
def suspend_user_command(call: types.CallbackQuery):
    username = call.data.split(":")[1]
    bot.edit_message_text(
        T('⚠️ مطمئن هستید؟ کاربر `{}` غیرفعال می\u200cشود.').format(username),
        call.message.chat.id,
        call.message.message_id,
        parse_mode="markdown",
        reply_markup=BotKeyboard.confirm_action(
            action="suspend", username=username),
    )


@bot.callback_query_handler(cb_query_startswith("activate:"), is_admin=True)
def activate_user_command(call: types.CallbackQuery):
    username = call.data.split(":")[1]
    bot.edit_message_text(
        T('⚠️ مطمئن هستید؟ کاربر `{}` فعال می\u200cشود.').format(username),
        call.message.chat.id,
        call.message.message_id,
        parse_mode="markdown",
        reply_markup=BotKeyboard.confirm_action(
            action="activate", username=username),
    )


@bot.callback_query_handler(cb_query_startswith("reset_usage:"), is_admin=True)
def reset_usage_user_command(call: types.CallbackQuery):
    username = call.data.split(":")[1]
    bot.edit_message_text(
        T('⚠️ مطمئن هستید؟ مصرف کاربر `{}` صفر می\u200cشود.').format(username),
        call.message.chat.id,
        call.message.message_id,
        parse_mode="markdown",
        reply_markup=BotKeyboard.confirm_action(
            action="reset_usage", username=username),
    )


@bot.callback_query_handler(cb_query_equals('edit_all'), is_admin=True)
def edit_all_command(call: types.CallbackQuery):
    with GetDB() as db:
        total_users = crud.get_users_count(db)
        active_users = crud.get_users_count(db, UserStatus.active)
        disabled_users = crud.get_users_count(db, UserStatus.disabled)
        expired_users = crud.get_users_count(db, UserStatus.expired)
        limited_users = crud.get_users_count(db, UserStatus.limited)
        onhold_users = crud.get_users_count(db, UserStatus.on_hold)
        text = T('\n👥 *کل کاربران*: `{}`\n✅ *کاربران فعال*: `{}`\n❌ *کاربران غیرفعال*: `{}`\n🕰 *کاربران منقضی*: `{}`\n🪫 *کاربران محدود*: `{}`\n🔌 *کاربران در انتظار*: `{}`').format(total_users, active_users, disabled_users, expired_users, limited_users, onhold_users)
    return bot.edit_message_text(
        text,
        call.message.chat.id,
        call.message.message_id,
        parse_mode="markdown",
        reply_markup=BotKeyboard.edit_all_menu()
    )


@bot.callback_query_handler(cb_query_equals('delete_expired'), is_admin=True)
def delete_expired_command(call: types.CallbackQuery):
    bot.edit_message_text(
        T('⚠️ مطمئن هستید؟ این کار *همه کاربران منقضی* را حذف می\u200cکند‼️'),
        call.message.chat.id,
        call.message.message_id,
        parse_mode="markdown",
        reply_markup=BotKeyboard.confirm_action(action="delete_expired"))


@bot.callback_query_handler(cb_query_equals('delete_limited'), is_admin=True)
def delete_limited_command(call: types.CallbackQuery):
    bot.edit_message_text(
        T('⚠️ مطمئن هستید؟ این کار *همه کاربران محدود* را حذف می\u200cکند‼️'),
        call.message.chat.id,
        call.message.message_id,
        parse_mode="markdown",
        reply_markup=BotKeyboard.confirm_action(action="delete_limited"))


@bot.callback_query_handler(cb_query_equals('add_data'), is_admin=True)
def add_data_command(call: types.CallbackQuery):
    msg = bot.edit_message_text(
        T('🔋 تغییر سقف حجم را وارد کنید (گیگابایت؛ مثبت یا منفی):'),
        call.message.chat.id,
        call.message.message_id,
        reply_markup=BotKeyboard.inline_cancel_action())
    schedule_delete_message(call.message.chat.id, call.message.id)
    schedule_delete_message(call.message.chat.id, msg.id)
    return bot.register_next_step_handler(call.message, add_data_step)


def add_data_step(message):
    try:
        data_limit = float(message.text)
        if not data_limit:
            raise ValueError
    except ValueError:
        wait_msg = bot.send_message(message.chat.id, T('❌ مقدار حجم باید عدد باشد و صفر نباشد.'))
        schedule_delete_message(message.chat.id, wait_msg.message_id)
        return bot.register_next_step_handler(wait_msg, add_data_step)
    schedule_delete_message(message.chat.id, message.message_id)
    msg = bot.send_message(
        message.chat.id,
        T('⚠️ مطمئن هستید؟ سقف حجم همه کاربران به اندازه <b>{}{}</b> تغییر می\u200cکند').format('+' if data_limit > 0 else '-', readable_size(abs(data_limit * 1024 * 1024 * 1024))),
        parse_mode="html",
        reply_markup=BotKeyboard.confirm_action('add_data', data_limit))
    cleanup_messages(message.chat.id)
    schedule_delete_message(message.chat.id, msg.id)


@bot.callback_query_handler(cb_query_equals('add_time'), is_admin=True)
def add_time_command(call: types.CallbackQuery):
    msg = bot.edit_message_text(
        T('📅 تغییر تاریخ انقضا را به روز وارد کنید (مثبت یا منفی):'),
        call.message.chat.id,
        call.message.message_id,
        reply_markup=BotKeyboard.inline_cancel_action())
    schedule_delete_message(call.message.chat.id, call.message.id)
    schedule_delete_message(call.message.chat.id, msg.id)
    return bot.register_next_step_handler(call.message, add_time_step)


def add_time_step(message):
    try:
        days = int(message.text)
        if not days:
            raise ValueError
    except ValueError:
        wait_msg = bot.send_message(message.chat.id, T('❌ تعداد روز باید عدد باشد و صفر نباشد.'))
        schedule_delete_message(message.chat.id, wait_msg.message_id)
        return bot.register_next_step_handler(wait_msg, add_time_step)
    schedule_delete_message(message.chat.id, message.message_id)
    msg = bot.send_message(
        message.chat.id,
        T('⚠️ مطمئن هستید؟ تاریخ انقضای همه کاربران <b>{} روز</b> تغییر می\u200cکند').format(days),
        parse_mode="html",
        reply_markup=BotKeyboard.confirm_action('add_time', days))
    cleanup_messages(message.chat.id)
    schedule_delete_message(message.chat.id, msg.id)


@bot.callback_query_handler(cb_query_startswith("inbound"), is_admin=True)
def inbound_command(call: types.CallbackQuery):
    bot.edit_message_text(
        T('اینباند موردنظر برای *{}* روی همه کاربران را انتخاب کنید:').format(T('افزودن') if call.data[8:] == 'add' else T('حذف')),
        call.message.chat.id,
        call.message.message_id,
        parse_mode="markdown",
        reply_markup=BotKeyboard.inbounds_menu(call.data, xray.config.inbounds_by_tag))


@bot.callback_query_handler(cb_query_startswith("confirm_inbound"), is_admin=True)
def delete_expired_confirm_command(call: types.CallbackQuery):
    bot.edit_message_text(
        T('⚠️ مطمئن هستید؟ این کار *{}* را برای همه کاربران انجام می\u200cدهد‼️').format(T('افزودن') if call.data[16:].startswith('add') else T('حذف')),
        call.message.chat.id,
        call.message.message_id,
        parse_mode="markdown",
        reply_markup=BotKeyboard.confirm_action(action=call.data[8:]))


@bot.callback_query_handler(cb_query_startswith("edit:"), is_admin=True)
def edit_command(call: types.CallbackQuery):
    bot.clear_step_handler_by_chat_id(call.message.chat.id)
    username = call.data.split(":")[1]
    with GetDB() as db:
        db_user = crud.get_user(db, username)
        if not db_user:
            return bot.answer_callback_query(
                call.id,
                T('❌ کاربر پیدا نشد.'),
                show_alert=True
            )
        user = UserResponse.model_validate(db_user)
    mem_store.set(f'{call.message.chat.id}:username', username)
    mem_store.set(f'{call.message.chat.id}:data_limit', db_user.data_limit)

    # if status is on_hold set expire_date to an integer that is duration else set a datetime
    if db_user.status == UserStatus.on_hold:
        mem_store.set(f'{call.message.chat.id}:expire_date', db_user.on_hold_expire_duration)
        mem_store.set(f'{call.message.chat.id}:expire_on_hold_timeout', db_user.on_hold_timeout)
        expire_date = db_user.on_hold_expire_duration
    else:
        mem_store.set(f'{call.message.chat.id}:expire_date',
                      datetime.fromtimestamp(db_user.expire) if db_user.expire else None)
        expire_date = datetime.fromtimestamp(db_user.expire) if db_user.expire else None
    mem_store.set(
        f'{call.message.chat.id}:protocols',
        {protocol.value: inbounds for protocol, inbounds in db_user.inbounds.items()})
    bot.edit_message_text(
        T('📝 در حال ویرایش کاربر `{}`').format(username),
        call.message.chat.id,
        call.message.message_id,
        parse_mode="markdown",
        reply_markup=BotKeyboard.select_protocols(
            user.inbounds,
            "edit",
            username=username,
            data_limit=db_user.data_limit,
            expire_date=expire_date,
            expire_on_hold_duration=expire_date if isinstance(expire_date, int) else None,
            expire_on_hold_timeout=mem_store.get(f'{call.message.chat.id}:expire_on_hold_timeout'),
        )
    )


@bot.callback_query_handler(cb_query_equals('help_edit'), is_admin=True)
def help_edit_command(call: types.CallbackQuery):
    bot.answer_callback_query(
        call.id,
        text=T("برای ویرایش دکمه (✏️ ویرایش) را بزنید"),
        show_alert=True
    )


@bot.callback_query_handler(cb_query_equals('cancel'), is_admin=True)
def cancel_command(call: types.CallbackQuery):
    bot.clear_step_handler_by_chat_id(call.message.chat.id)
    return bot.edit_message_text(
        get_system_info(),
        call.message.chat.id,
        call.message.message_id,
        parse_mode="HTML",
        reply_markup=BotKeyboard.main_menu()
    )


@bot.callback_query_handler(cb_query_startswith('edit_user:'), is_admin=True)
def edit_user_command(call: types.CallbackQuery):
    _, username, action = call.data.split(":")
    schedule_delete_message(call.message.chat.id, call.message.id)
    cleanup_messages(call.message.chat.id)
    expire_date = mem_store.get(f"{call.message.chat.id}:expire_date")
    if action == "data":
        msg = bot.send_message(
            call.message.chat.id,
            T('📶 سقف حجم (گیگابایت):\n⚠️ برای نامحدود عدد 0 را بفرستید.'),
            reply_markup=BotKeyboard.inline_cancel_action(f'user:{username}')
        )
        mem_store.set(f"{call.message.chat.id}:edit_msg_text", call.message.text)
        bot.clear_step_handler_by_chat_id(call.message.chat.id)
        bot.register_next_step_handler(
            call.message, edit_user_data_limit_step, username)
        schedule_delete_message(call.message.chat.id, msg.message_id)
    elif action == "expire":
        text = T("""\
📅 تاریخ انقضا را به یکی از شکل‌های زیر وارد کنید:
`3d` برای ۳ روز
`2m` برای ۲ ماه
یا تاریخ به شکل (YYYY-MM-DD)
⚠️ برای بدون انقضا عدد 0 را بفرستید.""")
        if isinstance(expire_date, int):
            text = T("""\
📅 مدت انقضای حالت در انتظار را به یکی از شکل‌های زیر وارد کنید:
`3d` برای ۳ روز
`2m` برای ۲ ماه""")
        msg = bot.send_message(
            call.message.chat.id,
            text,
            parse_mode="markdown",
            reply_markup=BotKeyboard.inline_cancel_action(f'user:{username}'))
        mem_store.set(f"{call.message.chat.id}:edit_msg_text", call.message.text)
        bot.clear_step_handler_by_chat_id(call.message.chat.id)
        bot.register_next_step_handler(
            call.message, edit_user_expire_step, username=username)
        schedule_delete_message(call.message.chat.id, msg.message_id)
    elif action == 'expire_on_hold_timeout':
        text = T("""\
📅 تایم‌اوت حالت در انتظار را وارد کنید
`3d` برای ۳ روز
`2m` برای ۲ ماه
یا تاریخ به شکل (YYYY-MM-DD)
⚠️ برای بدون انقضا عدد 0 را بفرستید.""")
        msg = bot.send_message(
            call.message.chat.id,
            text,
            parse_mode="markdown",
            reply_markup=BotKeyboard.inline_cancel_action(f'user:{username}'))
        bot.clear_step_handler_by_chat_id(call.message.chat.id)
        bot.register_next_step_handler(call.message, edit_user_expire_on_hold_timeout_step, username=username)
        schedule_delete_message(call.message.chat.id, msg.message_id)


def edit_user_expire_on_hold_timeout_step(message: types.Message, username: str):
    try:
        now = datetime.now()
        today = datetime(year=now.year, month=now.month, day=now.day, hour=23, minute=59, second=59)
        if re.match(r'^[0-9]{1,3}([MmDd])$', message.text):
            expire_on_hold_timeout = today
            number = int(re.findall(r'^[0-9]{1,3}', message.text)[0])
            symbol = re.findall('[MmDd]$', message.text)[0].upper()
            if symbol == 'M':
                expire_on_hold_timeout = today + relativedelta(months=number)
            elif symbol == 'D':
                expire_on_hold_timeout = today + relativedelta(days=number)
        elif not message.text.isnumeric():
            expire_on_hold_timeout = datetime.strptime(message.text, "%Y-%m-%d")
        elif int(message.text) == 0:
            expire_on_hold_timeout = None
        else:
            raise ValueError
        if expire_on_hold_timeout and expire_on_hold_timeout < today:
            wait_msg = bot.send_message(message.chat.id, T('❌ تاریخ انقضا باید بعد از امروز باشد.'))
            schedule_delete_message(message.chat.id, wait_msg.message_id)
            return bot.register_next_step_handler(wait_msg, edit_user_expire_on_hold_timeout_step, username=username)
    except ValueError:
        wait_msg = bot.send_message(message.chat.id, T('❌ تاریخ در هیچ‌کدام از قالب‌های مجاز نیست.'))
        schedule_delete_message(message.chat.id, wait_msg.message_id)
        return bot.register_next_step_handler(wait_msg, edit_user_expire_on_hold_timeout_step, username=username)

    mem_store.set(f'{message.chat.id}:expire_on_hold_timeout', expire_on_hold_timeout)
    expire_date = mem_store.get(f"{message.chat.id}:expire_date")
    schedule_delete_message(message.chat.id, message.message_id)
    bot.send_message(
        message.chat.id,
        T('📝 در حال ویرایش کاربر: <code>{}</code>').format(username),
        parse_mode="html",
        reply_markup=BotKeyboard.select_protocols(
            mem_store.get(f'{message.chat.id}:protocols'), "edit",
            username=username, data_limit=mem_store.get(f'{message.chat.id}:data_limit'),
            expire_on_hold_duration=expire_date if isinstance(expire_date, int) else None,
            expire_on_hold_timeout=mem_store.get(f'{message.chat.id}:expire_on_hold_timeout')
        )
    )
    cleanup_messages(message.chat.id)


def edit_user_data_limit_step(message: types.Message, username: str):
    try:
        if float(message.text) < 0:
            wait_msg = bot.send_message(message.chat.id, T('❌ سقف حجم باید بزرگ‌تر یا مساوی 0 باشد.'))
            schedule_delete_message(message.chat.id, wait_msg.message_id)
            return bot.register_next_step_handler(wait_msg, edit_user_data_limit_step, username=username)
        data_limit = float(message.text) * 1024 * 1024 * 1024
    except ValueError:
        wait_msg = bot.send_message(message.chat.id, T('❌ سقف حجم باید عدد باشد.'))
        schedule_delete_message(message.chat.id, wait_msg.message_id)
        return bot.register_next_step_handler(wait_msg, edit_user_data_limit_step, username=username)
    mem_store.set(f'{message.chat.id}:data_limit', data_limit)
    schedule_delete_message(message.chat.id, message.message_id)
    text = mem_store.get(f"{message.chat.id}:edit_msg_text")
    mem_store.delete(f"{message.chat.id}:edit_msg_text")
    bot.send_message(
        message.chat.id,
        text or T('📝 در حال ویرایش کاربر <code>{}</code>').format(username),
        parse_mode="html",
        reply_markup=BotKeyboard.select_protocols(
            mem_store.get(f'{message.chat.id}:protocols'), "edit",
            username=username, data_limit=data_limit, expire_date=mem_store.get(f'{message.chat.id}:expire_date')))
    cleanup_messages(message.chat.id)


def edit_user_expire_step(message: types.Message, username: str):
    last_expiry = mem_store.get(f'{message.chat.id}:expire_date')
    try:
        now = datetime.now()
        today = datetime(year=now.year, month=now.month, day=now.day, hour=23, minute=59, second=59)
        if re.match(r'^[0-9]{1,3}([MmDd])$', message.text):
            expire_date = today
            number_pattern = r'^[0-9]{1,3}'
            number = int(re.findall(number_pattern, message.text)[0])
            symbol_pattern = r'[MmDd]$'
            symbol = re.findall(symbol_pattern, message.text)[0].upper()
            if symbol == 'M':
                expire_date = today + relativedelta(months=number)
                if isinstance(last_expiry, int):
                    expire_date = number * 24 * 60 * 60 * 30
            elif symbol == 'D':
                expire_date = today + relativedelta(days=number)
                if isinstance(last_expiry, int):
                    expire_date = number * 24 * 60 * 60
        elif not message.text.isnumeric() and not isinstance(last_expiry, int):
            expire_date = datetime.strptime(message.text, "%Y-%m-%d")
        elif int(message.text) == 0:
            expire_date = None
        else:
            raise ValueError
        if expire_date and isinstance(expire_date, datetime) and expire_date < today:
            wait_msg = bot.send_message(message.chat.id, T('❌ تاریخ انقضا باید بعد از امروز باشد.'))
            schedule_delete_message(message.chat.id, wait_msg.message_id)
            return bot.register_next_step_handler(wait_msg, edit_user_expire_step, username=username)
    except ValueError:
        wait_msg = bot.send_message(message.chat.id, T('❌ تاریخ در هیچ‌کدام از قالب‌های مجاز نیست.'))
        schedule_delete_message(message.chat.id, wait_msg.message_id)
        return bot.register_next_step_handler(wait_msg, edit_user_expire_step, username=username)

    mem_store.set(f'{message.chat.id}:expire_date', expire_date)
    schedule_delete_message(message.chat.id, message.message_id)
    text = mem_store.get(f"{message.chat.id}:edit_msg_text")
    mem_store.delete(f"{message.chat.id}:edit_msg_text")
    bot.send_message(
        message.chat.id,
        text or T('📝 در حال ویرایش کاربر: <code>{}</code>').format(username),
        parse_mode="html",
        reply_markup=BotKeyboard.select_protocols(
            mem_store.get(f'{message.chat.id}:protocols'), "edit",
            username=username, data_limit=mem_store.get(f'{message.chat.id}:data_limit'),
            expire_date=expire_date,
            expire_on_hold_duration=expire_date if isinstance(expire_date, int) else None,
            expire_on_hold_timeout=mem_store.get(f'{message.chat.id}:expire_on_hold_timeout')))
    cleanup_messages(message.chat.id)


@bot.callback_query_handler(cb_query_startswith('users:'), is_admin=True)
def users_command(call: types.CallbackQuery):
    page = int(call.data.split(':')[1]) if len(call.data.split(':')) > 1 else 1
    with GetDB() as db:
        total_pages = math.ceil(crud.get_users_count(db) / 10)
        users = crud.get_users(db, offset=(page - 1) * 10, limit=10, sort=[crud.UsersSortingOptions["-created_at"]])
        text = T("""👥 کاربران: (صفحه {page}/{total_pages})
✅ فعال
❌ غیرفعال
🕰 منقضی
🪫 محدود
🔌 در انتظار""").format(page=page, total_pages=total_pages)

    bot.edit_message_text(
        text,
        call.message.chat.id,
        call.message.message_id,
        parse_mode="HTML",
        reply_markup=BotKeyboard.user_list(
            users, page, total_pages=total_pages)
    )


@bot.callback_query_handler(cb_query_startswith('edit_note:'), is_admin=True)
def edit_note_command(call: types.CallbackQuery):
    username = call.data.split(':')[1]
    with GetDB() as db:
        db_user = crud.get_user(db, username)
        if not db_user:
            return bot.answer_callback_query(call.id, T('❌ کاربر پیدا نشد.'), show_alert=True)
    schedule_delete_message(call.message.chat.id, call.message.id)
    cleanup_messages(call.message.chat.id)
    msg = bot.send_message(
        call.message.chat.id,
        T('<b>📝 یادداشت فعلی:</b> <code>{}</code>\n\nیادداشت جدید را برای <code>{}</code> بفرستید').format(db_user.note, username),
        parse_mode="HTML",
        reply_markup=BotKeyboard.inline_cancel_action(f'user:{username}'))
    mem_store.set(f'{call.message.chat.id}:username', username)
    schedule_delete_message(call.message.chat.id, msg.id)
    bot.register_next_step_handler(msg, edit_note_step)


def edit_note_step(message: types.Message):
    note = message.text or ''
    if len(note) > 500:
        wait_msg = bot.send_message(message.chat.id, T('❌ یادداشت نمی‌تواند بیشتر از ۵۰۰ کاراکتر باشد.'))
        schedule_delete_message(message.chat.id, wait_msg.id)
        schedule_delete_message(message.chat.id, message.id)
        return bot.register_next_step_handler(wait_msg, edit_note_step)
    with GetDB() as db:
        username = mem_store.get(f'{message.chat.id}:username')
        if not username:
            cleanup_messages(message.chat.id)
            bot.reply_to(message, T('❌ خطایی رخ داد!\nربات را با /start دوباره راه‌اندازی کنید.'))
        db_user = crud.get_user(db, username)
        last_note = db_user.note
        modify = UserModify(note=note)
        db_user = crud.update_user(db, db_user, modify)
        user = UserResponse.model_validate(db_user)
        bot.reply_to(
            message, get_user_info_text(db_user), parse_mode="html",
            reply_markup=BotKeyboard.user_menu(user_info={'status': user.status, 'username': user.username}))
        if TELEGRAM_LOGGER_CHANNEL_ID:
            text = T('📝 <b>#Edit_Note #From_Bot</b>\n➖➖➖➖➖➖➖➖➖\n<b>نام کاربری :</b> <code>{}</code>\n<b>یادداشت قبلی :</b> <code>{}</code>\n<b>یادداشت جدید :</b> <code>{}</code>\n➖➖➖➖➖➖➖➖➖\n<b>توسط :</b> <a href="tg://user?id={}">{}</a>').format(user.username, last_note, user.note, message.chat.id, message.from_user.full_name)
            try:
                bot.send_message(TELEGRAM_LOGGER_CHANNEL_ID, text, 'HTML')
            except ApiTelegramException:
                pass


@bot.callback_query_handler(cb_query_startswith('user:'), is_admin=True)
def user_command(call: types.CallbackQuery):
    bot.clear_step_handler_by_chat_id(call.message.chat.id)
    username = call.data.split(':')[1]
    page = int(call.data.split(':')[2]) if len(call.data.split(':')) > 2 else 1
    with GetDB() as db:
        db_user = crud.get_user(db, username)
        if not db_user:
            return bot.answer_callback_query(call.id, T('❌ کاربر پیدا نشد.'), show_alert=True)
        user = UserResponse.model_validate(db_user)
        bot.edit_message_text(
            get_user_info_text(db_user),
            call.message.chat.id, call.message.message_id, parse_mode="HTML",
            reply_markup=BotKeyboard.user_menu({'username': user.username, 'status': user.status}, page=page))


@bot.callback_query_handler(cb_query_startswith("revoke_sub:"), is_admin=True)
def revoke_sub_command(call: types.CallbackQuery):
    username = call.data.split(":")[1]
    bot.edit_message_text(
        T('⚠️ مطمئن هستید؟ لینک *اشتراک* کاربر `{}` باطل می\u200cشود‼️').format(username),
        call.message.chat.id,
        call.message.message_id,
        parse_mode="markdown",
        reply_markup=BotKeyboard.confirm_action(action=call.data))


@bot.callback_query_handler(cb_query_startswith("links:"), is_admin=True)
def links_command(call: types.CallbackQuery):
    username = call.data.split(":")[1]

    with GetDB() as db:
        db_user = crud.get_user(db, username)
        if not db_user:
            return bot.answer_callback_query(call.id, T("❌ کاربر پیدا نشد."), show_alert=True)

        user = UserResponse.model_validate(db_user)

    text = f"<code>{user.subscription_url}</code>\n\n\n"
    for link in user.links:
        if len(text) > 4056:
            text += '\n\n<b>...</b>'
            break
        text += f'\n<code>{link}</code>'

    bot.edit_message_text(
        text,
        call.message.chat.id,
        call.message.message_id,
        parse_mode="HTML",
        reply_markup=BotKeyboard.show_links(username)
    )


@bot.callback_query_handler(cb_query_startswith("genqr:"), is_admin=True)
def genqr_command(call: types.CallbackQuery):
    qr_select = call.data.split(":")[1]
    username = call.data.split(":")[2]

    with GetDB() as db:
        db_user = crud.get_user(db, username)
        if not db_user:
            return bot.answer_callback_query(call.id, T("❌ کاربر پیدا نشد."), show_alert=True)

        user = UserResponse.model_validate(db_user)

        bot.answer_callback_query(call.id, T("⏳ در حال ساخت QR code..."))

        if qr_select == 'configs':
            for link in user.links:
                f = io.BytesIO()
                qr = qrcode.QRCode(border=6)
                qr.add_data(link)
                qr.make_image().save(f)
                f.seek(0)
                bot.send_photo(
                    call.message.chat.id,
                    photo=f,
                    caption=f"<code>{link}</code>",
                    parse_mode="HTML"
                )
        else:
            data_limit = readable_size(user.data_limit) if user.data_limit else T("نامحدود")
            used_traffic = readable_size(user.used_traffic) if user.used_traffic else "-"
            data_left = readable_size(user.data_limit - user.used_traffic) if user.data_limit else "-"
            on_hold_timeout = user.on_hold_timeout.strftime("%Y-%m-%d") if user.on_hold_timeout else "-"
            on_hold_duration = user.on_hold_expire_duration // (24 * 60 * 60) if user.on_hold_expire_duration else None
            expiry_date = datetime.fromtimestamp(user.expire).date() if user.expire else T("هرگز")
            time_left = time_to_string(datetime.fromtimestamp(user.expire)) if user.expire else "-"
            if user.status == UserStatus.on_hold:
                expiry_text = T('⏰ <b>مدت حالت در انتظار:</b> <code>{} روز</code> (شروع خودکار در <code>{}</code>)').format(on_hold_duration, on_hold_timeout)
            else:
                expiry_text = T('📅 <b>تاریخ انقضا:</b> <code>{}</code> ({})').format(expiry_date, time_left)
            text = T('{} <b>وضعیت:</b> <code>{}</code>\n\n🔤 <b>نام کاربری:</b> <code>{}</code>\n\n🔋 <b>سقف حجم:</b> <code>{}</code>\n📶 <b>حجم مصرف\u200cشده:</b> <code>{}</code> (<code>{}</code> باقی\u200cمانده)\n{}\n🚀 <b><a href="{}">اشتراک</a>:</b> <code>{}</code>').format(statuses[user.status], status_names[user.status], user.username, data_limit, used_traffic, data_left, expiry_text, user.subscription_url, user.subscription_url)

            with io.BytesIO() as f:
                qr = qrcode.QRCode(border=6)
                qr.add_data(user.subscription_url)
                qr.make_image().save(f)
                f.seek(0)
                return bot.send_photo(
                    call.message.chat.id,
                    photo=f,
                    caption=text,
                    parse_mode="HTML",
                    reply_markup=BotKeyboard.subscription_page(user.subscription_url)
                )
    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except ApiTelegramException:
        pass

    text = f"<code>{user.subscription_url}</code>\n\n\n"
    for link in user.links:
        if len(text) > 4056:
            text += '\n\n<b>...</b>'
            break
        text += f"<code>{link}</code>\n\n"

    bot.send_message(
        call.message.chat.id,
        text,
        "HTML",
        reply_markup=BotKeyboard.show_links(username)
    )


@bot.callback_query_handler(cb_query_startswith('template_charge:'), is_admin=True)
def template_charge_command(call: types.CallbackQuery):
    _, template_id, username = call.data.split(":")
    now = datetime.now()
    today = datetime(year=now.year, month=now.month, day=now.day, hour=23, minute=59, second=59)
    with GetDB() as db:
        template = crud.get_user_template(db, template_id)
        if not template:
            return bot.answer_callback_query(call.id, T("❌ قالب پیدا نشد."), show_alert=True)
        template = UserTemplateResponse.model_validate(template)

        db_user = crud.get_user(db, username)
        if not db_user:
            return bot.answer_callback_query(call.id, T("❌ کاربر پیدا نشد."), show_alert=True)
        user = UserResponse.model_validate(db_user)
        if (user.data_limit and not user.expire) or (not user.data_limit and user.expire):
            expire = (datetime.fromtimestamp(db_user.expire) if db_user.expire else today)
            expire += relativedelta(seconds=template.expire_duration)
            db_user.expire = expire.timestamp()
            db_user.data_limit = (user.data_limit - user.used_traffic + template.data_limit
                                  ) if user.data_limit else template.data_limit
            db_user.status = UserStatus.active
            bot.edit_message_text(
                T('‼️ <b>اگر قالب <u>سقف حجم</u> و <u>زمان</u> به کاربر اضافه شود، وضعیت به این شکل می\u200cشود:</b>\n\n{}\n\n<b>افزودن قالب <u>سقف حجم</u> و <u>زمان</u> به مقدار فعلی، یا بازنشانی به <u>پیش\u200cفرض قالب</u>؟</b>⁉️').format(get_user_info_text(db_user)),
                call.message.chat.id, call.message.message_id, parse_mode='html',
                reply_markup=BotKeyboard.charge_add_or_reset(
                    username=username, template_id=template_id))
        elif (not user.data_limit and not user.expire) or (user.used_traffic > user.data_limit) or (now > datetime.fromtimestamp(user.expire)):
            crud.reset_user_data_usage(db, db_user)
            expire_date = None
            if template.expire_duration:
                expire_date = today + relativedelta(seconds=template.expire_duration)
            modify = UserModify(
                status=UserStatusModify.active,
                expire=int(expire_date.timestamp()) if expire_date else 0,
                data_limit=template.data_limit,
            )
            db_user = crud.update_user(db, db_user, modify)
            xray.operations.add_user(db_user)
            bot.answer_callback_query(call.id, T("🔋 کاربر با موفقیت شارژ شد!"))
            bot.edit_message_text(
                get_user_info_text(db_user),
                call.message.chat.id,
                call.message.message_id,
                parse_mode='html',
                reply_markup=BotKeyboard.user_menu(user_info={'status': 'active', 'username': user.username}))
            if TELEGRAM_LOGGER_CHANNEL_ID:
                text = T('🔋 <b>#Charged #Reset #From_Bot</b>\n➖➖➖➖➖➖➖➖➖\n<b>قالب :</b> <code>{}</code>\n<b>نام کاربری :</b> <code>{}</code>\n➖➖➖➖➖➖➖➖➖\n<u><b>وضعیت قبلی</b></u>\n<b>├سقف حجم :</b> <code>{}</code>\n<b>├تاریخ انقضا :</b> <code>{}</code>\n➖➖➖➖➖➖➖➖➖\n<u><b>وضعیت جدید</b></u>\n<b>├سقف حجم :</b> <code>{}</code>\n<b>├تاریخ انقضا :</b> <code>{}</code>\n➖➖➖➖➖➖➖➖➖\n<b>توسط :</b> <a href="tg://user?id={}">{}</a>').format(template.name, user.username, readable_size(user.data_limit) if user.data_limit else T('نامحدود'), datetime.fromtimestamp(user.expire).strftime('%H:%M:%S %Y-%m-%d') if user.expire else T('هرگز'), readable_size(db_user.data_limit) if db_user.data_limit else T('نامحدود'), datetime.fromtimestamp(db_user.expire).strftime('%H:%M:%S %Y-%m-%d') if db_user.expire else T('هرگز'), call.from_user.id, call.from_user.full_name)
                try:
                    bot.send_message(TELEGRAM_LOGGER_CHANNEL_ID, text, 'HTML')
                except ApiTelegramException:
                    pass
        else:
            expire = (datetime.fromtimestamp(db_user.expire) if db_user.expire else today)
            expire += relativedelta(seconds=template.expire_duration)
            db_user.expire = expire.timestamp()
            db_user.data_limit = (user.data_limit - user.used_traffic + template.data_limit
                                  ) if user.data_limit else template.data_limit
            db_user.status = UserStatus.active
            bot.edit_message_text(
                T('‼️ <b>اگر قالب <u>سقف حجم</u> و <u>زمان</u> به کاربر اضافه شود، وضعیت به این شکل می\u200cشود:</b>\n\n{}\n\n<b>افزودن قالب <u>سقف حجم</u> و <u>زمان</u> به مقدار فعلی، یا بازنشانی به <u>پیش\u200cفرض قالب</u>؟</b>⁉️').format(get_user_info_text(db_user)),
                call.message.chat.id, call.message.message_id, parse_mode='html',
                reply_markup=BotKeyboard.charge_add_or_reset(
                    username=username, template_id=template_id))


@bot.callback_query_handler(cb_query_startswith('charge:'), is_admin=True)
def charge_command(call: types.CallbackQuery):
    username = call.data.split(":")[1]
    with GetDB() as db:
        templates = crud.get_user_templates(db)
        if not templates:
            return bot.answer_callback_query(call.id, T("❌ هیچ قالب کاربری ندارید."))

        db_user = crud.get_user(db, username)
        if not db_user:
            return bot.answer_callback_query(call.id, T("❌ کاربر پیدا نشد."), show_alert=True)

    bot.edit_message_text(
        T('{}\n\n🔢 قالب کاربری موردنظر برای شارژ را انتخاب کنید:').format(call.message.html_text),
        call.message.chat.id,
        call.message.message_id,
        parse_mode='html',
        reply_markup=BotKeyboard.templates_menu(
            {template.name: template.id for template in templates},
            username=username,
        )
    )


@bot.callback_query_handler(cb_query_equals('template_add_user'), is_admin=True)
@bot.callback_query_handler(cb_query_equals('template_add_bulk_user'), is_admin=True)
def add_user_from_template_command(call: types.CallbackQuery):
    with GetDB() as db:
        templates = crud.get_user_templates(db)
        if not templates:
            return bot.answer_callback_query(call.id, T("❌ هیچ قالب کاربری ندارید."))

    if call.data == "template_add_bulk_user":
        mem_store.set(f"{call.message.chat.id}:is_bulk", True)
        mem_store.set(f"{call.message.chat.id}:is_bulk_from_template", True)
    else:
        mem_store.set(f"{call.message.chat.id}:is_bulk", False)
        mem_store.set(f"{call.message.chat.id}:is_bulk_from_template", False)

    bot.edit_message_text(
        T("<b>یک قالب برای ساخت کاربر انتخاب کنید:</b>:"),
        call.message.chat.id,
        call.message.message_id,
        parse_mode='html',
        reply_markup=BotKeyboard.templates_menu({template.name: template.id for template in templates})
    )


@bot.callback_query_handler(cb_query_startswith('template_add_user:'), is_admin=True)
def add_user_from_template(call: types.CallbackQuery):
    template_id = int(call.data.split(":")[1])
    with GetDB() as db:
        template = crud.get_user_template(db, template_id)
        if not template:
            return bot.answer_callback_query(call.id, T("❌ قالب پیدا نشد."), show_alert=True)
        template = UserTemplateResponse.model_validate(template)

    text = get_template_info_text(template)
    if template.username_prefix:
        text += T('\n⚠️ یک پیشوند به نام کاربری اضافه می\u200cشود: <code>{}</code>').format(template.username_prefix)
    if template.username_suffix:
        text += T('\n⚠️ یک پسوند به نام کاربری اضافه می\u200cشود: <code>{}</code>').format(template.username_suffix)

    mem_store.set(f"{call.message.chat.id}:template_id", template.id)
    template_msg = bot.edit_message_text(
        text,
        call.message.chat.id,
        call.message.message_id,
        parse_mode="HTML"
    )
    text = T('👤 نام کاربری را وارد کنید:\n⚠️ نام کاربری باید ۳ تا ۳۲ کاراکتر و شامل a-z، A-Z، 0-9 و آندرلاین باشد.')
    msg = bot.send_message(
        call.message.chat.id,
        text,
        parse_mode="HTML",
        reply_markup=BotKeyboard.random_username(template_id=template.id)
    )
    schedule_delete_message(call.message.chat.id, template_msg.message_id, msg.id)
    bot.register_next_step_handler(template_msg, add_user_from_template_username_step)


@bot.callback_query_handler(cb_query_startswith('random'), is_admin=True)
def random_username(call: types.CallbackQuery):
    bot.clear_step_handler_by_chat_id(call.message.chat.id)
    template_id = int(call.data.split(":")[1] or 0)
    mem_store.delete(f'{call.message.chat.id}:template_id')

    username = ''.join([random.choice(string.ascii_letters)] +
                       random.choices(string.ascii_letters + string.digits, k=7))

    schedule_delete_message(call.message.chat.id, call.message.id)
    cleanup_messages(call.message.chat.id)
    if mem_store.get(f"{call.message.chat.id}:is_bulk", False) and not mem_store.get(f"{call.message.chat.id}:is_bulk_from_template", False):
        msg = bot.send_message(call.message.chat.id,
                               T('چند کاربر بسازید؟'),
                               reply_markup=BotKeyboard.inline_cancel_action())
        schedule_delete_message(call.message.chat.id, msg.id)
        return bot.register_next_step_handler(msg, add_user_bulk_number_step, username=username)

    if not template_id:
        msg = bot.send_message(call.message.chat.id,
                               T('⬆️ سقف حجم (گیگابایت):\n⚠️ برای نامحدود عدد 0 را بفرستید.'),
                               reply_markup=BotKeyboard.inline_cancel_action())
        schedule_delete_message(call.message.chat.id, msg.id)
        return bot.register_next_step_handler(call.message, add_user_data_limit_step, username=username)

    with GetDB() as db:
        template = crud.get_user_template(db, template_id)
        if template.username_prefix:
            username = template.username_prefix + username
        if template.username_suffix:
            username += template.username_suffix

        template = UserTemplateResponse.model_validate(template)
    mem_store.set(f"{call.message.chat.id}:username", username)
    mem_store.set(f"{call.message.chat.id}:data_limit", template.data_limit)
    mem_store.set(f"{call.message.chat.id}:protocols", template.inbounds)
    now = datetime.now()
    today = datetime(year=now.year, month=now.month, day=now.day, hour=23, minute=59, second=59)
    expire_date = None
    if template.expire_duration:
        expire_date = today + relativedelta(seconds=template.expire_duration)
    mem_store.set(f"{call.message.chat.id}:expire_date", expire_date)

    text = T('📝 در حال ساخت کاربر <code>{}</code>\n').format(username) + get_template_info_text(template)

    mem_store.set(f"{call.message.chat.id}:template_info_text", text)

    if mem_store.get(f"{call.message.chat.id}:is_bulk", False):
        msg = bot.send_message(call.message.chat.id,
                               T('چند کاربر بسازید؟'),
                               reply_markup=BotKeyboard.inline_cancel_action())
        schedule_delete_message(call.message.chat.id, msg.id)
        return bot.register_next_step_handler(msg, add_user_bulk_number_step, username=username)
    else:
        if expire_date:
            msg = bot.send_message(
                call.message.chat.id,
                T('⚡ وضعیت کاربر را انتخاب کنید:\nدر انتظار: انقضا پس از اولین اتصال شروع می‌شود\nفعال: انقضا از همین حالا شروع می‌شود'),
                reply_markup=BotKeyboard.user_status_select())
            schedule_delete_message(call.message.chat.id, msg.id)
        else:
            mem_store.set(f"{call.message.chat.id}:template_info_text", None)
            mem_store.set(f"{call.message.chat.id}:user_status", UserStatus.active)
            bot.send_message(
                call.message.chat.id,
                text,
                parse_mode="HTML",
                reply_markup=BotKeyboard.select_protocols(
                    template.inbounds,
                    "create_from_template",
                    username=username,
                    data_limit=template.data_limit,
                    expire_date=expire_date,))


def add_user_from_template_username_step(message: types.Message):
    template_id = mem_store.get(f"{message.chat.id}:template_id")
    if template_id is None:
        return bot.send_message(message.chat.id, T("❌ خطایی در فرایند رخ داد! دوباره تلاش کنید."))

    if not message.text:
        wait_msg = bot.send_message(message.chat.id, T('❌ نام کاربری نمی‌تواند خالی باشد.'))
        schedule_delete_message(message.chat.id, wait_msg.message_id, message.message_id)
        return bot.register_next_step_handler(wait_msg, add_user_from_template_username_step)

    with GetDB() as db:
        username = message.text

        template = crud.get_user_template(db, template_id)
        if template.username_prefix:
            username = template.username_prefix + username
        if template.username_suffix:
            username += template.username_suffix

        match = re.match(r"^(?=\w{3,32}\b)[a-zA-Z0-9-_@.]+(?:_[a-zA-Z0-9-_@.]+)*$", username)
        if not match:
            wait_msg = bot.send_message(
                message.chat.id,
                T('❌ نام کاربری باید ۳ تا ۳۲ کاراکتر و شامل a-z، A-Z، 0-9 و آندرلاین باشد.'))
            schedule_delete_message(message.chat.id, wait_msg.message_id, message.message_id)
            return bot.register_next_step_handler(wait_msg, add_user_from_template_username_step)

        if len(username) < 3:
            wait_msg = bot.send_message(
                message.chat.id,
                T('❌ نام کاربری کوتاه\u200cتر از ۳ کاراکتر است! نام کاربری: <code>{}</code>').format(username),
                parse_mode="HTML")
            schedule_delete_message(message.chat.id, wait_msg.message_id, message.message_id)
            return bot.register_next_step_handler(wait_msg, add_user_from_template_username_step)
        elif len(username) > 32:
            wait_msg = bot.send_message(
                message.chat.id,
                T('❌ نام کاربری بلندتر از ۳۲ کاراکتر است! نام کاربری: <code>{}</code>').format(username),
                parse_mode="HTML")
            schedule_delete_message(message.chat.id, wait_msg.message_id, message.message_id)
            return bot.register_next_step_handler(wait_msg, add_user_from_template_username_step)

        if crud.get_user(db, username):
            wait_msg = bot.send_message(message.chat.id, T('❌ این نام کاربری قبلاً وجود دارد.'))
            schedule_delete_message(message.chat.id, wait_msg.message_id, message.message_id)
            return bot.register_next_step_handler(wait_msg, add_user_from_template_username_step)
        template = UserTemplateResponse.model_validate(template)
    mem_store.set(f"{message.chat.id}:username", username)
    mem_store.set(f"{message.chat.id}:data_limit", template.data_limit)
    mem_store.set(f"{message.chat.id}:protocols", template.inbounds)
    now = datetime.now()
    today = datetime(year=now.year, month=now.month, day=now.day, hour=23, minute=59, second=59)
    expire_date = None
    if template.expire_duration:
        expire_date = today + relativedelta(seconds=template.expire_duration)
    mem_store.set(f"{message.chat.id}:expire_date", expire_date)

    text = T('📝 در حال ساخت کاربر <code>{}</code>\n').format(username) + get_template_info_text(template)

    mem_store.set(f"{message.chat.id}:template_info_text", text)

    if mem_store.get(f"{message.chat.id}:is_bulk", False):
        msg = bot.send_message(message.chat.id,
                               T('چند کاربر بسازید؟'),
                               reply_markup=BotKeyboard.inline_cancel_action())
        schedule_delete_message(message.chat.id, msg.id)
        return bot.register_next_step_handler(msg, add_user_bulk_number_step, username=username)
    else:
        if expire_date:
            msg = bot.send_message(
                message.chat.id,
                T('⚡ وضعیت کاربر را انتخاب کنید:\nدر انتظار: انقضا پس از اولین اتصال شروع می‌شود\nفعال: انقضا از همین حالا شروع می‌شود'),
                reply_markup=BotKeyboard.user_status_select())
            schedule_delete_message(message.chat.id, msg.id)
        else:
            mem_store.set(f"{message.chat.id}:template_info_text", None)
            mem_store.set(f"{message.chat.id}:user_status", UserStatus.active)
            bot.send_message(
                message.chat.id,
                text,
                parse_mode="HTML",
                reply_markup=BotKeyboard.select_protocols(
                    template.inbounds,
                    "create_from_template",
                    username=username,
                    data_limit=template.data_limit,
                    expire_date=expire_date,))


@bot.callback_query_handler(cb_query_equals('add_bulk_user'), is_admin=True)
@bot.callback_query_handler(cb_query_equals('add_user'), is_admin=True)
def add_user_command(call: types.CallbackQuery):
    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except ApiTelegramException:  # noqa
        pass

    if call.data == "add_bulk_user":
        mem_store.set(f"{call.message.chat.id}:is_bulk", True)
    else:
        mem_store.set(f"{call.message.chat.id}:is_bulk", False)

    mem_store.set(f"{call.message.chat.id}:is_bulk_from_template", False)

    username_msg = bot.send_message(
        call.message.chat.id,
        T('👤 نام کاربری را وارد کنید:\n⚠️ نام کاربری باید ۳ تا ۳۲ کاراکتر و شامل a-z، A-Z، 0-9 و آندرلاین باشد.'),
        reply_markup=BotKeyboard.random_username())
    schedule_delete_message(call.message.chat.id, username_msg.id)
    bot.register_next_step_handler(username_msg, add_user_username_step)


def add_user_username_step(message: types.Message):
    username = message.text
    if not username:
        wait_msg = bot.send_message(message.chat.id, T('❌ نام کاربری نمی‌تواند خالی باشد.'))
        schedule_delete_message(message.chat.id, wait_msg.id)
        schedule_delete_message(message.chat.id, message.id)
        return bot.register_next_step_handler(wait_msg, add_user_username_step)
    if not re.match(r"^(?=\w{3,32}\b)[a-zA-Z0-9-_@.]+(?:_[a-zA-Z0-9-_@.]+)*$", username):
        wait_msg = bot.send_message(
            message.chat.id,
            T('❌ نام کاربری باید ۳ تا ۳۲ کاراکتر و شامل a-z، A-Z، 0-9 و آندرلاین باشد.'))
        schedule_delete_message(message.chat.id, wait_msg.id)
        schedule_delete_message(message.chat.id, message.id)
        return bot.register_next_step_handler(wait_msg, add_user_username_step)
    with GetDB() as db:
        if crud.get_user(db, username):
            wait_msg = bot.send_message(message.chat.id, T('❌ این نام کاربری قبلاً وجود دارد.'))
            schedule_delete_message(message.chat.id, wait_msg.id)
            schedule_delete_message(message.chat.id, message.id)
            return bot.register_next_step_handler(wait_msg, add_user_username_step)
    schedule_delete_message(message.chat.id, message.id)
    cleanup_messages(message.chat.id)
    if mem_store.get(f"{message.chat.id}:is_bulk", False):
        msg = bot.send_message(message.chat.id,
                               T('چند کاربر بسازید؟'),
                               reply_markup=BotKeyboard.inline_cancel_action())
        schedule_delete_message(message.chat.id, msg.id)
        return bot.register_next_step_handler(msg, add_user_bulk_number_step, username=username)
    msg = bot.send_message(message.chat.id,
                           T('⬆️ سقف حجم (گیگابایت):\n⚠️ برای نامحدود عدد 0 را بفرستید.'),
                           reply_markup=BotKeyboard.inline_cancel_action())
    schedule_delete_message(message.chat.id, msg.id)
    bot.register_next_step_handler(msg, add_user_data_limit_step, username=username)


def add_user_bulk_number_step(message: types.Message, username: str):
    try:
        if int(message.text) < 1:
            wait_msg = bot.send_message(message.chat.id, T('❌ تعداد باید بزرگ‌تر یا مساوی ۱ باشد.'))
            schedule_delete_message(message.chat.id, wait_msg.id)
            schedule_delete_message(message.chat.id, message.id)
            return bot.register_next_step_handler(wait_msg, add_user_bulk_number_step, username=username)
        mem_store.set(f'{message.chat.id}:number', int(message.text))
    except ValueError:
        wait_msg = bot.send_message(message.chat.id, T('❌ تعداد باید عدد باشد.'))
        schedule_delete_message(message.chat.id, wait_msg.id)
        schedule_delete_message(message.chat.id, message.id)
        return bot.register_next_step_handler(wait_msg, add_user_bulk_number_step, username=username)

    schedule_delete_message(message.chat.id, message.id)
    cleanup_messages(message.chat.id)
    if mem_store.get(f"{message.chat.id}:is_bulk_from_template", False):
        expire_date = mem_store.get(f'{message.chat.id}:expire_date')
        if expire_date:
            msg = bot.send_message(
                message.chat.id,
                T('⚡ وضعیت کاربر را انتخاب کنید:\nدر انتظار: انقضا پس از اولین اتصال شروع می‌شود\nفعال: انقضا از همین حالا شروع می‌شود'),
                reply_markup=BotKeyboard.user_status_select())
            schedule_delete_message(message.chat.id, msg.id)
            return
        else:
            text = mem_store.get(f"{message.chat.id}:template_info_text")
            mem_store.set(f"{message.chat.id}:template_info_text", None)
            inbounds = mem_store.get(f"{message.chat.id}:protocols")
            mem_store.set(f'{message.chat.id}:user_status', UserStatus.active)
            data_limit = mem_store.get(f'{message.chat.id}:data_limit')
            return bot.send_message(
                message.chat.id,
                text,
                parse_mode="HTML",
                reply_markup=BotKeyboard.select_protocols(
                    inbounds,
                    "create_from_template",
                    username=username,
                    data_limit=data_limit,
                    expire_date=expire_date,))

    msg = bot.send_message(message.chat.id,
                           T('⬆️ سقف حجم (گیگابایت):\n⚠️ برای نامحدود عدد 0 را بفرستید.'),
                           reply_markup=BotKeyboard.inline_cancel_action())
    schedule_delete_message(message.chat.id, msg.id)
    bot.register_next_step_handler(msg, add_user_data_limit_step, username=username)


def add_user_data_limit_step(message: types.Message, username: str):
    try:
        if float(message.text) < 0:
            wait_msg = bot.send_message(message.chat.id, T('❌ سقف حجم باید بزرگ‌تر یا مساوی 0 باشد.'))
            schedule_delete_message(message.chat.id, wait_msg.id)
            schedule_delete_message(message.chat.id, message.id)
            return bot.register_next_step_handler(wait_msg, add_user_data_limit_step, username=username)
        data_limit = float(message.text) * 1024 * 1024 * 1024
    except ValueError:
        wait_msg = bot.send_message(message.chat.id, T('❌ سقف حجم باید عدد باشد.'))
        schedule_delete_message(message.chat.id, wait_msg.id)
        schedule_delete_message(message.chat.id, message.id)
        return bot.register_next_step_handler(wait_msg, add_user_data_limit_step, username=username)

    schedule_delete_message(message.chat.id, message.id)
    cleanup_messages(message.chat.id)
    msg = bot.send_message(
        message.chat.id,
        T('⚡ وضعیت کاربر را انتخاب کنید:\nدر انتظار: انقضا پس از اولین اتصال شروع می‌شود\nفعال: انقضا از همین حالا شروع می‌شود'),
        reply_markup=BotKeyboard.user_status_select())
    schedule_delete_message(message.chat.id, msg.id)

    mem_store.set(f'{message.chat.id}:data_limit', data_limit)
    mem_store.set(f'{message.chat.id}:username', username)


@bot.callback_query_handler(cb_query_startswith('status:'), is_admin=True)
def add_user_status_step(call: types.CallbackQuery):
    user_status = call.data.split(':')[1]
    username = mem_store.get(f'{call.message.chat.id}:username')
    data_limit = mem_store.get(f'{call.message.chat.id}:data_limit')

    if user_status not in ['active', 'onhold']:
        return bot.answer_callback_query(call.id, T('❌ وضعیت نامعتبر است. لطفاً «فعال» یا «در انتظار» را انتخاب کنید.'))

    bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
    bot.delete_message(call.message.chat.id, call.message.message_id)

    if text := mem_store.get(f"{call.message.chat.id}:template_info_text"):
        mem_store.set(f"{call.message.chat.id}:template_info_text", None)
        inbounds = mem_store.get(f"{call.message.chat.id}:protocols")
        expire_date = mem_store.get(f'{call.message.chat.id}:expire_date')
        mem_store.set(f'{call.message.chat.id}:user_status', user_status)
        if user_status == "onhold":
            mem_store.set(f'{call.message.chat.id}:onhold_timeout', None)
        return bot.send_message(
            call.message.chat.id,
            text,
            parse_mode="HTML",
            reply_markup=BotKeyboard.select_protocols(
                inbounds,
                "create_from_template",
                username=username,
                data_limit=data_limit,
                expire_date=expire_date,))

    if user_status == 'onhold':
        expiry_message = T('⬆️ تعداد روز انقضا را وارد کنید\nمی‌توانید از الگو هم استفاده کنید: ^[0-9]{1,3}(M|D) :')
    else:
        expiry_message = T('⬆️ تاریخ انقضا (YYYY-MM-DD) را وارد کنید\nیا از الگو استفاده کنید: ^[0-9]{1,3}(M|D) :\n⚠️ برای بدون انقضا عدد 0 را بفرستید.')

    msg = bot.send_message(
        call.message.chat.id,
        expiry_message,
        reply_markup=BotKeyboard.inline_cancel_action())
    schedule_delete_message(call.message.chat.id, msg.id)
    bot.register_next_step_handler(msg, add_user_expire_step, username=username,
                                   data_limit=data_limit, user_status=user_status)


def add_user_expire_step(message: types.Message, username: str, data_limit: int, user_status: str):
    try:
        now = datetime.now()
        today = datetime(year=now.year, month=now.month, day=now.day, hour=23, minute=59, second=59)

        if re.match(r'^[0-9]{1,3}([MmDd])$', message.text):
            number_pattern = r'^[0-9]{1,3}'
            number = int(re.findall(number_pattern, message.text)[0])
            symbol_pattern = r'([MmDd])$'
            symbol = re.findall(symbol_pattern, message.text)[0].upper()

            if user_status == 'onhold':
                if symbol == 'M':
                    expire_date = number * 30
                else:
                    expire_date = number
            else:  # active
                if symbol == 'M':
                    expire_date = today + relativedelta(months=number)
                else:
                    expire_date = today + relativedelta(days=number)
        elif message.text == '0':
            if user_status == 'onhold':
                raise ValueError(T("برای کاربر در انتظار، تعداد روز انقضا لازم است."))
            expire_date = None
        elif user_status == 'active':
            expire_date = datetime.strptime(message.text, "%Y-%m-%d")
            if expire_date < today:
                raise ValueError(T("تاریخ انقضا باید بعد از امروز باشد."))
        else:
            raise ValueError(T("ورودی نامعتبر برای حالت در انتظار."))
    except ValueError as e:
        error_message = str(e) if str(e) != "ورودی نامعتبر برای حالت در انتظار." else T("ورودی نامعتبر است. دوباره تلاش کنید.")
        wait_msg = bot.send_message(message.chat.id, f'❌ {error_message}')
        schedule_delete_message(message.chat.id, wait_msg.id)
        schedule_delete_message(message.chat.id, message.id)
        return bot.register_next_step_handler(
            wait_msg, add_user_expire_step, username=username, data_limit=data_limit, user_status=user_status)

    mem_store.set(f'{message.chat.id}:username', username)
    mem_store.set(f'{message.chat.id}:data_limit', data_limit)
    mem_store.set(f'{message.chat.id}:user_status', user_status)
    mem_store.set(f'{message.chat.id}:expire_date', expire_date)

    schedule_delete_message(message.chat.id, message.id)
    cleanup_messages(message.chat.id)
    if user_status == "onhold":
        timeout_message = T('⬆️ تایم‌اوت را وارد کنید (YYYY-MM-DD)\nیا از الگو استفاده کنید: ^[0-9]{1,3}(M|D) :\n⚠️ برای بدون تایم‌اوت عدد 0 را بفرستید.')
        msg = bot.send_message(
            message.chat.id,
            timeout_message,
            reply_markup=BotKeyboard.inline_cancel_action()
        )
        schedule_delete_message(message.chat.id, msg.id)
        return bot.register_next_step_handler(msg, add_on_hold_timeout)

    bot.send_message(
        message.chat.id, T('انتخاب پروتکل‌ها:\nنام کاربری: {}\nسقف حجم: {}\nوضعیت: {}\nتاریخ انقضا: {}').format(
            mem_store.get(f'{message.chat.id}:username'),
            readable_size(mem_store.get(f'{message.chat.id}:data_limit'))
            if mem_store.get(f'{message.chat.id}:data_limit') else T("نامحدود"), {'active': T('فعال'), 'onhold': T('در انتظار')}.get(
                mem_store.get(f'{message.chat.id}:user_status'), mem_store.get(f'{message.chat.id}:user_status')),
            mem_store.get(f'{message.chat.id}:expire_date').strftime("%Y-%m-%d")
            if isinstance(mem_store.get(f'{message.chat.id}:expire_date'),
                          datetime) else mem_store.get(f'{message.chat.id}:expire_date')
            if mem_store.get(f'{message.chat.id}:expire_date') else T('هرگز')),
        reply_markup=BotKeyboard.select_protocols(
            mem_store.get(f'{message.chat.id}:protocols', {}), action="create"))


def add_on_hold_timeout(message: types.Message):
    try:
        now = datetime.now()
        today = datetime(year=now.year, month=now.month, day=now.day, hour=23, minute=59, second=59)

        if re.match(r'^[0-9]{1,3}([MmDd])$', message.text):
            number_pattern = r'^[0-9]{1,3}'
            number = int(re.findall(number_pattern, message.text)[0])
            symbol_pattern = r'([MmDd])$'
            symbol = re.findall(symbol_pattern, message.text)[0].upper()
            if symbol == 'M':
                onhold_timeout = today + relativedelta(months=number)
            else:
                onhold_timeout = today + relativedelta(days=number)
        elif message.text == '0':
            onhold_timeout = None
        else:
            onhold_timeout = datetime.strptime(message.text, "%Y-%m-%d")
            if onhold_timeout < today:
                raise ValueError(T("تاریخ انقضا باید بعد از امروز باشد."))
    except ValueError as e:
        error_message = str(e)
        wait_msg = bot.send_message(message.chat.id, f'❌ {error_message}')
        schedule_delete_message(message.chat.id, wait_msg.id)
        schedule_delete_message(message.chat.id, message.id)
        return bot.register_next_step_handler(wait_msg, add_on_hold_timeout)

    mem_store.set(f'{message.chat.id}:onhold_timeout', onhold_timeout)

    schedule_delete_message(message.chat.id, message.id)
    cleanup_messages(message.chat.id)

    bot.send_message(
        message.chat.id, T('انتخاب پروتکل‌ها:\nنام کاربری: {}\nسقف حجم: {}\nوضعیت: {}\nتاریخ انقضا: {}').format(
            mem_store.get(f'{message.chat.id}:username'),
            readable_size(mem_store.get(f'{message.chat.id}:data_limit'))
            if mem_store.get(f'{message.chat.id}:data_limit') else T("نامحدود"), {'active': T('فعال'), 'onhold': T('در انتظار')}.get(
                mem_store.get(f'{message.chat.id}:user_status'), mem_store.get(f'{message.chat.id}:user_status')),
            mem_store.get(f'{message.chat.id}:expire_date').strftime("%Y-%m-%d")
            if isinstance(mem_store.get(f'{message.chat.id}:expire_date'),
                          datetime) else mem_store.get(f'{message.chat.id}:expire_date')
            if mem_store.get(f'{message.chat.id}:expire_date') else T('هرگز')),
        reply_markup=BotKeyboard.select_protocols(
            mem_store.get(f'{message.chat.id}:protocols', {}), action="create"))


@bot.callback_query_handler(cb_query_startswith('select_inbound:'), is_admin=True)
def select_inbounds(call: types.CallbackQuery):
    if not (username := mem_store.get(f'{call.message.chat.id}:username')):
        return bot.answer_callback_query(call.id, T('❌ کاربری انتخاب نشده است.'), show_alert=True)
    protocols: dict[str, list[str]] = mem_store.get(f'{call.message.chat.id}:protocols', {})
    _, inbound, action = call.data.split(':')
    for protocol, inbounds in xray.config.inbounds_by_protocol.items():
        for i in inbounds:
            if i['tag'] != inbound:
                continue
            if not inbound in protocols[protocol]:
                protocols[protocol].append(inbound)
            else:
                protocols[protocol].remove(inbound)
            if len(protocols[protocol]) < 1:
                del protocols[protocol]

    mem_store.set(f'{call.message.chat.id}:protocols', protocols)

    if action in ["edit", "create_from_template"]:
        return bot.edit_message_text(
            call.message.text,
            call.message.chat.id,
            call.message.message_id,
            reply_markup=BotKeyboard.select_protocols(
                protocols,
                "edit",
                username=username,
                data_limit=mem_store.get(f"{call.message.chat.id}:data_limit"),
                expire_date=mem_store.get(f"{call.message.chat.id}:expire_date"))
        )
    bot.edit_message_text(
        call.message.text,
        call.message.chat.id,
        call.message.message_id,
        reply_markup=BotKeyboard.select_protocols(protocols, "create")
    )


@bot.callback_query_handler(cb_query_startswith('select_protocol:'), is_admin=True)
def select_protocols(call: types.CallbackQuery):
    if not (username := mem_store.get(f'{call.message.chat.id}:username')):
        return bot.answer_callback_query(call.id, T('❌ کاربری انتخاب نشده است.'), show_alert=True)
    protocols: dict[str, list[str]] = mem_store.get(f'{call.message.chat.id}:protocols', {})
    _, protocol, action = call.data.split(':')
    if protocol in protocols:
        del protocols[protocol]
    else:
        protocols.update(
            {protocol: [inbound['tag'] for inbound in xray.config.inbounds_by_protocol[protocol]]})
    mem_store.set(f'{call.message.chat.id}:protocols', protocols)

    if action in ["edit", "create_from_template"]:
        return bot.edit_message_text(
            call.message.text,
            call.message.chat.id,
            call.message.message_id,
            reply_markup=BotKeyboard.select_protocols(
                protocols,
                "edit",
                username=username,
                data_limit=mem_store.get(f"{call.message.chat.id}:data_limit"),
                expire_date=mem_store.get(f"{call.message.chat.id}:expire_date"))
        )
    bot.edit_message_text(
        call.message.text,
        call.message.chat.id,
        call.message.message_id,
        reply_markup=BotKeyboard.select_protocols(protocols, action="create")
    )


@bot.callback_query_handler(cb_query_startswith('confirm:'), is_admin=True)
def confirm_user_command(call: types.CallbackQuery):
    data = call.data.split(':')[1]
    chat_id = call.from_user.id
    full_name = call.from_user.full_name
    now = datetime.now()
    today = datetime(
        year=now.year,
        month=now.month,
        day=now.day,
        hour=23,
        minute=59,
        second=59)
    if data == 'delete':
        username = call.data.split(':')[2]
        with GetDB() as db:
            db_user = crud.get_user(db, username)
            crud.remove_user(db, db_user)
            xray.operations.remove_user(db_user)

        bot.edit_message_text(
            T('✅ کاربر حذف شد.'),
            call.message.chat.id,
            call.message.message_id,
            reply_markup=BotKeyboard.main_menu()
        )
        if TELEGRAM_LOGGER_CHANNEL_ID:
            text = T('🗑 <b>#Deleted #From_Bot</b>\n➖➖➖➖➖➖➖➖➖\n<b>نام کاربری :</b> <code>{}</code>\n<b>سقف حجم :</b> <code>{}</code>\n<b>تاریخ انقضا :</b> <code>{}</code>\n➖➖➖➖➖➖➖➖➖\n<b>توسط :</b> <a href="tg://user?id={}">{}</a>').format(db_user.username, readable_size(db_user.data_limit) if db_user.data_limit else T('نامحدود'), datetime.fromtimestamp(db_user.expire).strftime('%H:%M:%S %Y-%m-%d') if db_user.expire else T('هرگز'), chat_id, full_name)
            try:
                bot.send_message(TELEGRAM_LOGGER_CHANNEL_ID, text, 'HTML')
            except ApiTelegramException:
                pass
    elif data == "suspend":
        username = call.data.split(":")[2]
        with GetDB() as db:
            db_user = crud.get_user(db, username)
            crud.update_user(db, db_user, UserModify(
                status=UserStatusModify.disabled))
            xray.operations.remove_user(db_user)
            bot.edit_message_text(
                get_user_info_text(db_user),
                call.message.chat.id,
                call.message.message_id,
                parse_mode='HTML',
                reply_markup=BotKeyboard.user_menu(user_info={'status': 'disabled', 'username': db_user.username}))
        if TELEGRAM_LOGGER_CHANNEL_ID:
            text = T('❌ <b>#Disabled  #From_Bot</b>\n➖➖➖➖➖➖➖➖➖\n<b>نام کاربری</b> : <code>{}</code>\n➖➖➖➖➖➖➖➖➖\n<b>توسط :</b> <a href="tg://user?id={}">{}</a>').format(username, chat_id, full_name)
            try:
                bot.send_message(TELEGRAM_LOGGER_CHANNEL_ID, text, 'HTML')
            except ApiTelegramException:
                pass
    elif data == "activate":
        username = call.data.split(":")[2]
        with GetDB() as db:
            db_user = crud.get_user(db, username)
            crud.update_user(db, db_user, UserModify(
                status=UserStatusModify.active))
            xray.operations.add_user(db_user)
            bot.edit_message_text(
                get_user_info_text(db_user),
                call.message.chat.id,
                call.message.message_id,
                parse_mode='HTML',
                reply_markup=BotKeyboard.user_menu(user_info={'status': 'active', 'username': db_user.username}))
        if TELEGRAM_LOGGER_CHANNEL_ID:
            details = get_user_status_details(db_user, include_activation=True)
            text = T('✅ <b>#Activated  #From_Bot</b>\n➖➖➖➖➖➖➖➖➖\n<b>نام کاربری</b> : <code>{}</code>\n{}\n➖➖➖➖➖➖➖➖➖\n<b>توسط :</b> <a href="tg://user?id={}">{}</a>').format(username, details, chat_id, full_name)
            try:
                bot.send_message(TELEGRAM_LOGGER_CHANNEL_ID, text, 'HTML')
            except ApiTelegramException:
                pass
    elif data == 'reset_usage':
        username = call.data.split(":")[2]
        with GetDB() as db:
            db_user = crud.get_user(db, username)
            crud.reset_user_data_usage(db, db_user)
            if db_user.status in [UserStatus.active, UserStatus.on_hold]:
                xray.operations.add_user(db_user)
            user = UserResponse.model_validate(db_user)
            bot.edit_message_text(
                get_user_info_text(db_user),
                call.message.chat.id,
                call.message.message_id,
                parse_mode='HTML',
                reply_markup=BotKeyboard.user_menu(user_info={'status': user.status, 'username': user.username}))
        if TELEGRAM_LOGGER_CHANNEL_ID:
            text = T('🔁 <b>#Reset_usage  #From_Bot</b>\n➖➖➖➖➖➖➖➖➖\n<b>نام کاربری</b> : <code>{}</code>\n➖➖➖➖➖➖➖➖➖\n<b>توسط :</b> <a href="tg://user?id={}">{}</a>').format(username, chat_id, full_name)
            try:
                bot.send_message(TELEGRAM_LOGGER_CHANNEL_ID, text, 'HTML')
            except ApiTelegramException:
                pass
    elif data == 'restart':
        m = bot.edit_message_text(
            T('🔄 در حال ری‌استارت هسته Xray...'), call.message.chat.id, call.message.message_id)
        config = xray.config.include_db_users()
        xray.core.restart(config)
        for node_id, node in list(xray.nodes.items()):
            if node.connected:
                xray.operations.restart_node(node_id, config)
        bot.edit_message_text(
            T('✅ هسته Xray با موفقیت ری‌استارت شد.'),
            m.chat.id, m.message_id,
            reply_markup=BotKeyboard.main_menu()
        )

    elif data == 'restart_panel':
        m = bot.edit_message_text(
            T('🔄 در حال ری‌استارت پنل مرزبان...'),
            call.message.chat.id, call.message.message_id)
        command = shutil.which('marzban') or shutil.which('marzbar')
        if command:
            args = [command, 'restart', '-n']
            if not os.path.basename(command).startswith('marzban'):
                args = [command, 'restart']
            try:
                process = subprocess.Popen(
                    args,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )

                def _finish_restart():
                    success = False
                    try:
                        success = process.wait() == 0
                    except Exception:
                        pass
                    try:
                        bot.edit_message_text(
                            T('✅ پنل مرزبان با موفقیت ری‌استارت شد.') if success
                            else T('❌ ری‌استارت پنل ناموفق بود.'),
                            m.chat.id, m.message_id,
                            reply_markup=BotKeyboard.main_menu())
                    except ApiTelegramException:
                        pass
                    except Exception:
                        pass

                threading.Thread(target=_finish_restart, daemon=True).start()
            except OSError:
                bot.edit_message_text(
                    T('❌ ری‌استارت پنل ناموفق بود.'),
                    m.chat.id, m.message_id,
                    reply_markup=BotKeyboard.main_menu())
        elif os.path.exists('/.dockerenv'):
            # The bot runs inside the Marzban container without Docker CLI;
            # signal uvicorn to exit so Docker's restart policy brings it back.
            threading.Timer(
                1.5, lambda: os.kill(os.getpid(), signal.SIGTERM)
            ).start()
        else:
            bot.edit_message_text(
                T('❌ دستور marzban برای ری‌استارت پیدا نشد.'),
                m.chat.id, m.message_id,
                reply_markup=BotKeyboard.main_menu())

    elif data in ['charge_add', 'charge_reset']:
        _, _, username, template_id = call.data.split(":")
        with GetDB() as db:
            template = crud.get_user_template(db, template_id)
            if not template:
                return bot.answer_callback_query(call.id, T("❌ قالب پیدا نشد."), show_alert=True)
            template = UserTemplateResponse.model_validate(template)

            db_user = crud.get_user(db, username)
            if not db_user:
                return bot.answer_callback_query(call.id, T("❌ کاربر پیدا نشد."), show_alert=True)
            user = UserResponse.model_validate(db_user)

            inbounds = template.inbounds
            proxies = {p.type.value: p.settings for p in db_user.proxies}

            for protocol in xray.config.inbounds_by_protocol:
                if protocol in inbounds and protocol not in db_user.inbounds:
                    proxies.update({protocol: {}})
                elif protocol in db_user.inbounds and protocol not in inbounds:
                    del proxies[protocol]

            crud.reset_user_data_usage(db, db_user)
            if data == 'charge_reset':
                expire_date = None
                if template.expire_duration:
                    expire_date = today + relativedelta(seconds=template.expire_duration)
                modify = UserModify(
                    status=UserStatus.active,
                    expire=int(expire_date.timestamp()) if expire_date else 0,
                    data_limit=template.data_limit,
                )
            else:
                expire_date = None
                if template.expire_duration:
                    expire_date = (datetime.fromtimestamp(user.expire)
                                   if user.expire else today) + relativedelta(seconds=template.expire_duration)
                modify = UserModify(
                    status=UserStatus.active,
                    expire=int(expire_date.timestamp()) if expire_date else 0,
                    data_limit=(user.data_limit or 0) - user.used_traffic + template.data_limit,
                )
            db_user = crud.update_user(db, db_user, modify)
            xray.operations.add_user(db_user)
            bot.answer_callback_query(call.id, T("🔋 کاربر با موفقیت شارژ شد!"))
            bot.edit_message_text(
                get_user_info_text(db_user),
                call.message.chat.id,
                call.message.message_id,
                parse_mode='html',
                reply_markup=BotKeyboard.user_menu(user_info={'status': user.status, 'username': user.username}))
            if TELEGRAM_LOGGER_CHANNEL_ID:
                text = T('🔋 <b>#Charged #{} #From_Bot</b>\n➖➖➖➖➖➖➖➖➖\n<b>قالب :</b> <code>{}</code>\n<b>نام کاربری :</b> <code>{}</code>\n➖➖➖➖➖➖➖➖➖\n<u><b>وضعیت قبلی</b></u>\n<b>├سقف حجم :</b> <code>{}</code>\n<b>├تاریخ انقضا :</b> <code>{}</code>\n➖➖➖➖➖➖➖➖➖\n<u><b>وضعیت جدید</b></u>\n<b>├سقف حجم :</b> <code>{}</code>\n<b>├تاریخ انقضا :</b> <code>{}</code>\n➖➖➖➖➖➖➖➖➖\n<b>توسط :</b> <a href="tg://user?id={}">{}</a>').format(data.split('_')[1].title(), template.name, user.username, readable_size(user.data_limit) if user.data_limit else T('نامحدود'), datetime.fromtimestamp(user.expire).strftime('%H:%M:%S %Y-%m-%d') if user.expire else T('هرگز'), readable_size(db_user.data_limit) if db_user.data_limit else T('نامحدود'), datetime.fromtimestamp(db_user.expire).strftime('%H:%M:%S %Y-%m-%d') if db_user.expire else T('هرگز'), chat_id, full_name)
                try:
                    bot.send_message(TELEGRAM_LOGGER_CHANNEL_ID, text, 'HTML')
                except ApiTelegramException:
                    pass

    elif data == 'edit_user':
        if (username := mem_store.get(f'{call.message.chat.id}:username')) is None:
            try:
                bot.delete_message(call.message.chat.id,
                                   call.message.message_id)
            except Exception:
                pass
            return bot.send_message(
                call.message.chat.id,
                T('❌ ربات دوباره بارگذاری شده است. لطفاً از ابتدا شروع کنید.'),
                reply_markup=BotKeyboard.main_menu()
            )

        if not mem_store.get(f'{call.message.chat.id}:protocols'):
            return bot.answer_callback_query(
                call.id,
                T('❌ هیچ اینباندی انتخاب نشده است.'),
                show_alert=True
            )

        inbounds: dict[str, list[str]] = {
            k: v for k, v in mem_store.get(f'{call.message.chat.id}:protocols').items() if v}

        with GetDB() as db:
            db_user = crud.get_user(db, username)
            if not db_user:
                return bot.answer_callback_query(call.id, text=T('❌ کاربر پیدا نشد.'), show_alert=True)

            proxies = {p.type.value: p.settings for p in db_user.proxies}

            for protocol in xray.config.inbounds_by_protocol:
                if protocol in inbounds and protocol not in db_user.inbounds:
                    proxies.update({protocol: {'flow': TELEGRAM_DEFAULT_VLESS_FLOW} if
                                    TELEGRAM_DEFAULT_VLESS_FLOW and protocol == ProxyTypes.VLESS else {}})
                elif protocol in db_user.inbounds and protocol not in inbounds:
                    del proxies[protocol]

            data_limit = mem_store.get(f"{call.message.chat.id}:data_limit")
            expire_date = mem_store.get(f'{call.message.chat.id}:expire_date')
            if isinstance(expire_date, int):
                modify = UserModify(
                    on_hold_expire_duration=expire_date,
                    on_hold_timeout=mem_store.get(f'{call.message.chat.id}:expire_on_hold_timeout'),
                    data_limit=data_limit,
                    proxies=proxies,
                    inbounds=inbounds
                )
            else:
                modify = UserModify(
                    expire=int(expire_date.timestamp()) if expire_date else 0,
                    data_limit=data_limit,
                    proxies=proxies,
                    inbounds=inbounds
                )
            last_user = UserResponse.model_validate(db_user)
            db_user = crud.update_user(db, db_user, modify)

            user = UserResponse.model_validate(db_user)

            if user.status == UserStatus.active:
                xray.operations.update_user(db_user)

            bot.answer_callback_query(call.id, T("✅ کاربر با موفقیت به‌روزرسانی شد."))
            bot.edit_message_text(
                get_user_info_text(db_user),
                call.message.chat.id,
                call.message.message_id,
                parse_mode="HTML",
                reply_markup=BotKeyboard.user_menu({'username': db_user.username, 'status': db_user.status}))
        if TELEGRAM_LOGGER_CHANNEL_ID:
            tag = T('\n➖➖➖➖➖➖➖➖➖ \n<b>توسط :</b> <a href="tg://user?id={}">{}</a>').format(chat_id, full_name)
            if last_user.data_limit != user.data_limit:
                text = T('📶 <b>#Traffic_Change #From_Bot</b>\n➖➖➖➖➖➖➖➖➖\n<b>نام کاربری :</b> <code>{}</code>\n<b>سقف حجم قبلی :</b> <code>{}</code>\n<b>سقف حجم جدید :</b> <code>{}</code>{}').format(user.username, readable_size(last_user.data_limit) if last_user.data_limit else T('نامحدود'), readable_size(user.data_limit) if user.data_limit else T('نامحدود'), tag)
                try:
                    bot.send_message(TELEGRAM_LOGGER_CHANNEL_ID, text, 'HTML')
                except ApiTelegramException:
                    pass
            if last_user.expire != user.expire:
                text = T('📅 <b>#Expiry_Change #From_Bot</b>\n➖➖➖➖➖➖➖➖➖\n<b>نام کاربری :</b> <code>{}</code>\n<b>تاریخ انقضای قبلی :</b> <code>{}</code>\n<b>تاریخ انقضای جدید :</b> <code>{}</code>{}').format(user.username, datetime.fromtimestamp(last_user.expire).strftime('%H:%M:%S %Y-%m-%d') if last_user.expire else T('هرگز'), datetime.fromtimestamp(user.expire).strftime('%H:%M:%S %Y-%m-%d') if user.expire else T('هرگز'), tag)
                try:
                    bot.send_message(TELEGRAM_LOGGER_CHANNEL_ID, text, 'HTML')
                except ApiTelegramException:
                    pass
            if list(last_user.inbounds.values())[0] != list(user.inbounds.values())[0]:
                text = T('⚙️ <b>#Inbounds_Change #From_Bot</b>\n➖➖➖➖➖➖➖➖➖\n<b>نام کاربری :</b> <code>{}</code>\n<b>پروکسی\u200cهای قبلی :</b> <code>{}</code>\n<b>پروکسی\u200cهای جدید :</b> <code>{}</code>{}').format(user.username, ', '.join(list(last_user.inbounds.values())[0]), ', '.join(list(user.inbounds.values())[0]), tag)
                try:
                    bot.send_message(TELEGRAM_LOGGER_CHANNEL_ID, text, 'HTML')
                except ApiTelegramException:
                    pass

    elif data == 'add_user':
        if mem_store.get(f'{call.message.chat.id}:username') is None:
            try:
                bot.delete_message(call.message.chat.id, call.message.message_id)
            except Exception:
                pass
            return bot.send_message(
                call.message.chat.id,
                T('❌ ربات دوباره بارگذاری شده است. لطفاً از ابتدا شروع کنید.'),
                reply_markup=BotKeyboard.main_menu()
            )

        if not mem_store.get(f'{call.message.chat.id}:protocols'):
            return bot.answer_callback_query(
                call.id,
                T('❌ هیچ اینباندی انتخاب نشده است.'),
                show_alert=True
            )

        inbounds: dict[str, list[str]] = {
            k: v for k, v in mem_store.get(f'{call.message.chat.id}:protocols').items() if v}
        original_proxies = {p: ({'flow': TELEGRAM_DEFAULT_VLESS_FLOW} if
                                TELEGRAM_DEFAULT_VLESS_FLOW and p == ProxyTypes.VLESS else {}) for p in inbounds}

        user_status = mem_store.get(f'{call.message.chat.id}:user_status')
        number = mem_store.get(f'{call.message.chat.id}:number', 1)
        if not mem_store.get(f"{call.message.chat.id}:is_bulk", False):
            number = 1

        for i in range(number):
            proxies = copy.deepcopy(original_proxies)
            username: str = mem_store.get(f'{call.message.chat.id}:username')
            if mem_store.get(f"{call.message.chat.id}:is_bulk", False):
                if n := get_number_at_end(username):
                    username = username.replace(n, str(int(n)+i))
                else:
                    username += str(i+1) if i > 0 else ""
            if user_status == 'onhold':
                expire_days = mem_store.get(f'{call.message.chat.id}:expire_date')
                onhold_timeout = mem_store.get(f'{call.message.chat.id}:onhold_timeout')
                if isinstance(expire_days, datetime):
                    expire_days = (expire_days - datetime.now()).days
                new_user = UserCreate(
                    username=username,
                    status='on_hold',
                    on_hold_expire_duration=int(expire_days) * 24 * 60 * 60,
                    on_hold_timeout=onhold_timeout,
                    data_limit=mem_store.get(f'{call.message.chat.id}:data_limit')
                    if mem_store.get(f'{call.message.chat.id}:data_limit') else None,
                    proxies=proxies,
                    inbounds=inbounds)
            else:
                new_user = UserCreate(
                    username=username,
                    status='active',
                    expire=int(mem_store.get(f'{call.message.chat.id}:expire_date').timestamp())
                    if mem_store.get(f'{call.message.chat.id}:expire_date') else None,
                    data_limit=mem_store.get(f'{call.message.chat.id}:data_limit')
                    if mem_store.get(f'{call.message.chat.id}:data_limit') else None,
                    proxies=proxies,
                    inbounds=inbounds)
            for proxy_type in new_user.proxies:
                if not xray.config.inbounds_by_protocol.get(proxy_type):
                    return bot.answer_callback_query(
                        call.id,
                        T('❌ پروتکل {} روی سرور شما غیرفعال است').format(proxy_type),
                        show_alert=True
                    )
            try:
                with GetDB() as db:
                    db_user = crud.create_user(db, new_user)
                    proxies = db_user.proxies
                    user = UserResponse.model_validate(db_user)
                    xray.operations.add_user(db_user)
                    if mem_store.get(f"{call.message.chat.id}:is_bulk", False):
                        schedule_delete_message(call.message.chat.id, call.message.id)
                        cleanup_messages(call.message.chat.id)
                        bot.send_message(
                            call.message.chat.id,
                            get_user_info_text(db_user),
                            parse_mode="HTML",
                            reply_markup=BotKeyboard.user_menu(
                                user_info={'status': user.status, 'username': user.username})
                        )
                    else:
                        bot.edit_message_text(
                            get_user_info_text(db_user),
                            call.message.chat.id,
                            call.message.message_id,
                            parse_mode="HTML",
                            reply_markup=BotKeyboard.user_menu(user_info={'status': user.status, 'username': user.username}))
            except sqlalchemy.exc.IntegrityError:
                db.rollback()
                return bot.answer_callback_query(
                    call.id,
                    T('❌ این نام کاربری قبلاً وجود دارد.'),
                    show_alert=True
                )
            if TELEGRAM_LOGGER_CHANNEL_ID:
                text = T('🆕 <b>#Created #From_Bot</b>\n➖➖➖➖➖➖➖➖➖\n<b>نام کاربری :</b> <code>{}</code>\n<b>وضعیت :</b> <code>{}</code>\n<b>سقف حجم :</b> <code>{}</code>\n').format(user.username, T('فعال') if user_status == 'active' else T('در انتظار'), readable_size(user.data_limit) if user.data_limit else T('نامحدود'))
                if user_status == 'onhold':
                    text += T('<b>مدت انقضای حالت در انتظار :</b> <code>{} روز</code>\n<b>تایم\u200cاوت حالت در انتظار :</b> <code>{}</code>').format(new_user.on_hold_expire_duration // (24 * 60 * 60), new_user.on_hold_timeout.strftime('%H:%M:%S %Y-%m-%d') if new_user.on_hold_timeout else '-')
                else:
                    text += T('<b>تاریخ انقضا :</b> <code>{}</code>\n').format(datetime.fromtimestamp(user.expire).strftime('%H:%M:%S %Y-%m-%d') if user.expire else T('هرگز'))
                text += T('\n<b>پروکسی\u200cها :</b> <code>{}</code>\n➖➖➖➖➖➖➖➖➖\n<b>توسط :</b> <a href="tg://user?id={}">{}</a>').format('' if not proxies else ', '.join([proxy.type for proxy in proxies]), chat_id, full_name)
                try:
                    bot.send_message(TELEGRAM_LOGGER_CHANNEL_ID, text, 'HTML')
                except ApiTelegramException:
                    pass

    elif data in ['delete_expired', 'delete_limited']:
        bot.edit_message_text(
            T('⏳ <b>در حال انجام...</b>'),
            call.message.chat.id,
            call.message.message_id,
            parse_mode="HTML")
        with GetDB() as db:
            depleted_users = crud.get_users(
                db, status=[UserStatus.limited if data == 'delete_limited' else UserStatus.expired])
            file_name = f'{data[8:]}_users_{int(now.timestamp()*1000)}.txt'
            with open(file_name, 'w') as f:
                f.write(T('نام کاربری\tانقضا\tمصرف/سقف\tوضعیت\n'))
                deleted = 0
                for user in depleted_users:
                    try:
                        crud.remove_user(db, user)
                        xray.operations.remove_user(user)
                        deleted += 1
                        f.write(
                            f'{user.username}\
\t{datetime.fromtimestamp(user.expire) if user.expire else T("هرگز")}\
\t{readable_size(user.used_traffic) if user.used_traffic else 0}\
/{readable_size(user.data_limit) if user.data_limit else T("نامحدود")}\
\t{user.status}\n')
                    except sqlalchemy.exc.IntegrityError:
                        db.rollback()
            bot.edit_message_text(
                T('✅ <code>{}</code>/<code>{}</code> کاربر <b>{}</b> حذف شد').format(deleted, len(depleted_users), T('منقضی') if data == 'delete_expired' else T('محدود')),
                call.message.chat.id,
                call.message.message_id,
                parse_mode="HTML",
                reply_markup=BotKeyboard.main_menu())
            if TELEGRAM_LOGGER_CHANNEL_ID:
                text = T('🗑 <b>#Delete #{} #From_Bot</b>\n➖➖➖➖➖➖➖➖➖\n<b>تعداد:</b> <code>{}</code>\n➖➖➖➖➖➖➖➖➖\n<b>توسط :</b> <a href="tg://user?id={}">{}</a>').format(data[7:].title(), deleted, chat_id, full_name)
                try:
                    bot.send_document(TELEGRAM_LOGGER_CHANNEL_ID, open(
                        file_name, 'rb'), caption=text, parse_mode='HTML')
                    os.remove(file_name)
                except ApiTelegramException:
                    pass
    elif data == 'add_data':
        schedule_delete_message(
            call.message.chat.id,
            bot.send_message(chat_id, T('⏳ <b>در حال انجام...</b>'), 'HTML').id)
        data_limit = float(call.data.split(":")[2]) * 1024 * 1024 * 1024
        with GetDB() as db:
            users = crud.get_users(db)
            counter = 0
            file_name = f'new_data_limit_users_{int(now.timestamp()*1000)}.txt'
            with open(file_name, 'w') as f:
                f.write(T('نام کاربری\tانقضا\tمصرف/سقف\tوضعیت\n'))
                for user in users:
                    try:
                        if user.data_limit and user.status not in [UserStatus.limited, UserStatus.expired]:
                            user = crud.update_user(db, user, UserModify(data_limit=(user.data_limit + data_limit)))
                            counter += 1
                            f.write(
                                f'{user.username}\
\t{datetime.fromtimestamp(user.expire) if user.expire else T("هرگز")}\
\t{readable_size(user.used_traffic) if user.used_traffic else 0}\
/{readable_size(user.data_limit) if user.data_limit else T("نامحدود")}\
\t{user.status}\n')
                    except sqlalchemy.exc.IntegrityError:
                        db.rollback()
            cleanup_messages(chat_id)
            bot.send_message(
                chat_id,
                T('✅ <b>{}/{} کاربر</b> با سقف حجم <code>{}{}</code> تغییر کرد').format(counter, len(users), '+' if data_limit > 0 else '-', readable_size(abs(data_limit))),
                'HTML',
                reply_markup=BotKeyboard.main_menu())
            if TELEGRAM_LOGGER_CHANNEL_ID:
                text = T('📶 <b>#Traffic_Change #From_Bot</b>\n➖➖➖➖➖➖➖➖➖\n<b>به مقدار:</b> <code>{}{}</code>\n<b>تعداد:</b> <code>{}</code>\n➖➖➖➖➖➖➖➖➖\n<b>توسط :</b> <a href="tg://user?id={}">{}</a>').format('+' if data_limit > 0 else '-', readable_size(abs(data_limit)), counter, chat_id, full_name)
                try:
                    bot.send_document(TELEGRAM_LOGGER_CHANNEL_ID, open(
                        file_name, 'rb'), caption=text, parse_mode='HTML')
                    os.remove(file_name)
                except ApiTelegramException:
                    pass

    elif data == 'add_time':
        schedule_delete_message(
            call.message.chat.id,
            bot.send_message(chat_id, T('⏳ <b>در حال انجام...</b>'), 'HTML').id)
        days = int(call.data.split(":")[2])
        with GetDB() as db:
            users = crud.get_users(db)
            counter = 0
            file_name = f'new_expiry_users_{int(now.timestamp()*1000)}.txt'
            with open(file_name, 'w') as f:
                f.write(T('نام کاربری\tانقضا\tمصرف/سقف\tوضعیت\n'))
                for user in users:
                    try:
                        if user.expire and user.status not in [UserStatus.limited, UserStatus.expired]:
                            user = crud.update_user(
                                db, user,
                                UserModify(
                                    expire=int(
                                        (datetime.fromtimestamp(user.expire) + relativedelta(days=days)).timestamp())))
                            counter += 1
                            f.write(
                                f'{user.username}\
\t{datetime.fromtimestamp(user.expire) if user.expire else T("هرگز")}\
\t{readable_size(user.used_traffic) if user.used_traffic else 0}\
/{readable_size(user.data_limit) if user.data_limit else T("نامحدود")}\
\t{user.status}\n')
                    except sqlalchemy.exc.IntegrityError:
                        db.rollback()
            cleanup_messages(chat_id)
            bot.send_message(
                chat_id,
                T('✅ <b>{}/{} کاربر</b> تاریخ انقضا به اندازه {} روز تغییر کرد').format(counter, len(users), days),
                'HTML',
                reply_markup=BotKeyboard.main_menu())
            if TELEGRAM_LOGGER_CHANNEL_ID:
                text = T('📅 <b>#Expiry_Change #From_Bot</b>\n➖➖➖➖➖➖➖➖➖\n<b>به مقدار:</b> <code>{} روز</code>\n<b>تعداد:</b> <code>{}</code>\n➖➖➖➖➖➖➖➖➖\n<b>توسط :</b> <a href="tg://user?id={}">{}</a>').format(days, counter, chat_id, full_name)
                try:
                    bot.send_document(TELEGRAM_LOGGER_CHANNEL_ID, open(
                        file_name, 'rb'), caption=text, parse_mode='HTML')
                    os.remove(file_name)
                except ApiTelegramException:
                    pass
    elif data in ['inbound_add', 'inbound_remove']:
        bot.edit_message_text(
            T('⏳ <b>در حال انجام...</b>'),
            call.message.chat.id,
            call.message.message_id,
            parse_mode="HTML")
        inbound = call.data.split(":")[2]
        with GetDB() as db:
            users = crud.get_users(db)
            unsuccessful = 0
            for user in users:
                inbound_tags = [j for i in user.inbounds for j in user.inbounds[i]]
                protocol = xray.config.inbounds_by_tag[inbound]['protocol']
                new_inbounds = user.inbounds
                if data == 'inbound_add':
                    if inbound not in inbound_tags:
                        if protocol in list(new_inbounds.keys()):
                            new_inbounds[protocol].append(inbound)
                        else:
                            new_inbounds[protocol] = [inbound]
                elif data == 'inbound_remove':
                    if inbound in inbound_tags:
                        if len(new_inbounds[protocol]) == 1:
                            del new_inbounds[protocol]
                        else:
                            new_inbounds[protocol].remove(inbound)
                if (data == 'inbound_remove' and inbound in inbound_tags)\
                        or (data == 'inbound_add' and inbound not in inbound_tags):
                    proxies = {p.type.value: p.settings for p in user.proxies}
                    for protocol in xray.config.inbounds_by_protocol:
                        if protocol in new_inbounds and protocol not in user.inbounds:
                            proxies.update({protocol: {'flow': TELEGRAM_DEFAULT_VLESS_FLOW} if
                                            TELEGRAM_DEFAULT_VLESS_FLOW and protocol == ProxyTypes.VLESS else {}})
                        elif protocol in user.inbounds and protocol not in new_inbounds:
                            del proxies[protocol]
                    try:
                        user = crud.update_user(db, user, UserModify(inbounds=new_inbounds, proxies=proxies))
                        if user.status == UserStatus.active:
                            xray.operations.update_user(user)
                    except:
                        db.rollback()
                        unsuccessful += 1

            bot.edit_message_text(
                T('✅ <b>{}</b> <code>{}</code> <b>برای همه کاربران انجام شد</b>').format(T('افزودن') if data == 'inbound_add' else T('حذف'), inbound) +
                (T('\n ناموفق: <code>{}</code>').format(unsuccessful) if unsuccessful else ''),
                call.message.chat.id,
                call.message.message_id,
                parse_mode="HTML",
                reply_markup=BotKeyboard.main_menu())

            if TELEGRAM_LOGGER_CHANNEL_ID:
                text = T('✏️ <b>#Modified #Inbound_{} #From_Bot</b>\n➖➖➖➖➖➖➖➖➖\n<b>اینباند:</b> <code>{}</code>\n➖➖➖➖➖➖➖➖➖\n<b>توسط :</b> <a href="tg://user?id={}">{}</a>').format(data[8:].title(), inbound, chat_id, full_name)
                try:
                    bot.send_message(TELEGRAM_LOGGER_CHANNEL_ID, text, 'HTML')
                except ApiTelegramException:
                    pass

    elif data == 'revoke_sub':
        username = call.data.split(":")[2]
        with GetDB() as db:
            db_user = crud.get_user(db, username)
            if not db_user:
                return bot.answer_callback_query(call.id, text=T('❌ کاربر پیدا نشد.'), show_alert=True)
            db_user = crud.revoke_user_sub(db, db_user)
            user = UserResponse.model_validate(db_user)
            bot.answer_callback_query(call.id, T("✅ اشتراک با موفقیت باطل شد!"))
            bot.edit_message_text(
                get_user_info_text(db_user),
                call.message.chat.id,
                call.message.message_id,
                parse_mode="HTML",
                reply_markup=BotKeyboard.user_menu(user_info={'status': user.status, 'username': user.username}))

        if TELEGRAM_LOGGER_CHANNEL_ID:
            text = T('🚫 <b>#Revoke_sub #From_Bot</b>\n➖➖➖➖➖➖➖➖➖\n<b>نام کاربری:</b> <code>{}</code>\n➖➖➖➖➖➖➖➖➖\n<b>توسط :</b> <a href="tg://user?id={}">{}</a>').format(username, chat_id, full_name)
            try:
                bot.send_message(TELEGRAM_LOGGER_CHANNEL_ID, text, 'HTML')
            except ApiTelegramException:
                pass


def _search_view(query: str, page: int = 1):
    with GetDB() as db:
        users, total = crud.get_users(
            db, search=query,
            offset=(page - 1) * 10, limit=10,
            sort=[crud.UsersSortingOptions["-created_at"]],
            return_with_count=True)
    total_pages = max(1, math.ceil(total / 10))
    page = min(max(1, page), total_pages)
    text = (T('🔍 نتایج جستجو برای: <code>{}</code>\n👥 <b>{}</b> کاربر پیدا شد — صفحه {}/{}').format(escape_html(query), total, page, total_pages))
    return text, BotKeyboard.search_results(users, page, total_pages), total


@bot.callback_query_handler(cb_query_equals('search_user'), is_admin=True)
def search_user_command(call: types.CallbackQuery):
    bot.clear_step_handler_by_chat_id(call.message.chat.id)
    msg = bot.edit_message_text(
        T('🔍 بخشی از نام کاربری یا یادداشت کاربر را بفرستید:'),
        call.message.chat.id,
        call.message.message_id,
        reply_markup=BotKeyboard.inline_cancel_action())
    schedule_delete_message(call.message.chat.id, msg.id)
    bot.register_next_step_handler(msg, search_user_step)


def search_user_step(message: types.Message):
    query = (message.text or '').strip()
    schedule_delete_message(message.chat.id, message.message_id)
    if not query:
        wait_msg = bot.send_message(
            message.chat.id,
            T('❌ عبارت جستجو خالی است. دوباره بفرستید:'),
            reply_markup=BotKeyboard.inline_cancel_action())
        schedule_delete_message(message.chat.id, wait_msg.message_id)
        return bot.register_next_step_handler(wait_msg, search_user_step)
    mem_store.set(f'{message.chat.id}:search_query', query)
    text, markup, total = _search_view(query, 1)
    if not total:
        cleanup_messages(message.chat.id)
        return bot.send_message(
            message.chat.id,
            T('❌ کاربری با «{}» پیدا نشد.').format(escape_html(query)),
            parse_mode='HTML',
            reply_markup=BotKeyboard.main_menu())
    msg = bot.send_message(message.chat.id, text, parse_mode='HTML', reply_markup=markup)
    schedule_delete_message(message.chat.id, msg.id)


@bot.callback_query_handler(cb_query_startswith('search_page:'), is_admin=True)
def search_page_command(call: types.CallbackQuery):
    query = mem_store.get(f'{call.message.chat.id}:search_query')
    if not query:
        return bot.answer_callback_query(
            call.id,
            T('❌ نتیجه جستجو منقضی شده است. دوباره جستجو کنید.'),
            show_alert=True)
    page = int(call.data.split(':')[1])
    text, markup, _ = _search_view(query, page)
    bot.edit_message_text(
        text,
        call.message.chat.id,
        call.message.message_id,
        parse_mode='HTML',
        reply_markup=markup)


@bot.message_handler(commands=['search'], is_admin=True)
def search_command(message: types.Message):
    args = extract_arguments(message.text)
    if not args:
        return bot.reply_to(
            message,
            T('🔍 نحوه استفاده: <code>/search بخشی-از-نام</code>\n'
            'یا از دکمه «جستجوی کاربر» در منو استفاده کنید.'),
            parse_mode='HTML')
    query = args.strip()
    mem_store.set(f'{message.chat.id}:search_query', query)
    text, markup, total = _search_view(query, 1)
    if not total:
        return bot.reply_to(
            message,
            T('❌ کاربری با «{}» پیدا نشد.').format(escape_html(query)),
            parse_mode='HTML')
    bot.reply_to(message, text, parse_mode='HTML', reply_markup=markup)


@bot.message_handler(commands=['user'], is_admin=True)
def search_user(message: types.Message):
    args = extract_arguments(message.text)
    if not args:
        return bot.reply_to(
            message,
            T("❌ نام کاربری را وارد کنید\n\n"
            "<b>نحوه استفاده:</b> <code>/user username1 username2</code>\n"
            "برای جستجوی بخشی از نام، از <code>/search</code> استفاده کنید."),
            parse_mode="HTML"
        )

    usernames = args.split()

    with GetDB() as db:
        for username in usernames:
            db_user = crud.get_user(db, username)
            if db_user:
                user = UserResponse.model_validate(db_user)
                bot.reply_to(
                    message,
                    get_user_info_text(db_user),
                    parse_mode="html",
                    reply_markup=BotKeyboard.user_menu(
                        user_info={'status': user.status, 'username': user.username}))
                continue
            users, total = crud.get_users(
                db, search=username, limit=10,
                sort=[crud.UsersSortingOptions["-created_at"]],
                return_with_count=True)
            if not total:
                bot.reply_to(message, T('❌ کاربر «{}» پیدا نشد.').format(escape_html(username)), parse_mode='HTML')
                continue
            if total == 1:
                user = UserResponse.model_validate(users[0])
                bot.reply_to(
                    message,
                    get_user_info_text(users[0]),
                    parse_mode="html",
                    reply_markup=BotKeyboard.user_menu(
                        user_info={'status': user.status, 'username': user.username}))
            else:
                mem_store.set(f'{message.chat.id}:search_query', username)
                bot.reply_to(
                    message,
                    T('🔍 <b>{}</b> کاربر با «{}» پیدا شد:').format(total, escape_html(username)),
                    parse_mode='HTML',
                    reply_markup=BotKeyboard.search_results(
                        users, 1, math.ceil(total / 10)))