from telebot import types
from telebot.apihelper import ApiTelegramException

from app.telegram import bot
from app.telegram.utils.custom_filters import cb_query_equals, cb_query_startswith
from app.telegram.utils.i18n import LANGUAGES, T, get_lang, set_lang


def language_keyboard(chat_id) -> types.InlineKeyboardMarkup:
    keyboard = types.InlineKeyboardMarkup()
    current = get_lang(chat_id)
    for code, label in LANGUAGES.items():
        mark = "✅ " if code == current else ""
        keyboard.add(types.InlineKeyboardButton(
            text=f"{mark}{label}", callback_data=f"lang:set:{code}"))
    keyboard.add(types.InlineKeyboardButton(
        text=T('🔙 بازگشت'), callback_data='cancel'))
    return keyboard


def show_language_menu(call: types.CallbackQuery):
    try:
        return bot.edit_message_text(
            T('🌐 زبان ربات را انتخاب کنید:'),
            call.message.chat.id,
            call.message.message_id,
            reply_markup=language_keyboard(call.message.chat.id)
        )
    except ApiTelegramException as exception:
        if 'message is not modified' not in str(exception):
            raise


@bot.callback_query_handler(cb_query_equals('lang'), is_admin=True)
def language_menu(call: types.CallbackQuery):
    return show_language_menu(call)


@bot.callback_query_handler(cb_query_startswith('lang:set:'), is_admin=True)
def language_set(call: types.CallbackQuery):
    lang = call.data.split(':')[-1]
    if lang not in LANGUAGES:
        return bot.answer_callback_query(call.id)
    chat_id = call.message.chat.id
    if lang == get_lang(chat_id):
        return bot.answer_callback_query(call.id, text=T('✅ زبان تغییر کرد.'))
    set_lang(lang, chat_id)
    bot.answer_callback_query(call.id, text=T('✅ زبان تغییر کرد.'))
    return show_language_menu(call)
