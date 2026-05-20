import re
import time
import telebot
from telebot import types
import sqlite3
import json

TOKEN = '8671990790:AAFJ9HAc4SWswxBNKYgIJdqiO6xlI1YRqzw'
bot = telebot.TeleBot(TOKEN)
# Добавь эту строку:
user_menus = {}
# --- БАЗА ДАННЫХ ---
def get_db():
    conn = sqlite3.connect('users.db', check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    cur = conn.cursor()

    # 1. Создаем основную таблицу настроек пользователей (сразу со всеми полями)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS user_settings (
            telegram_id INTEGER PRIMARY KEY,
            categories TEXT DEFAULT '[]',
            min_price INTEGER DEFAULT 0,
            max_price INTEGER DEFAULT 9999999,
            max_ad_age INTEGER DEFAULT 10,
            olx_token TEXT DEFAULT '[]',
            max_seller_ads INTEGER DEFAULT 100,
            max_views INTEGER DEFAULT 500,
            min_reg_date TEXT DEFAULT '2020-01-01',
            min_rating INTEGER DEFAULT 0,
            desc_filter TEXT DEFAULT '',
            is_parsing INTEGER DEFAULT 0,
            common_blacklist INTEGER DEFAULT 0,
            phone_filter INTEGER DEFAULT 0,
            date_type_filter INTEGER DEFAULT 0
        )
    """)

    # 2. Таблица для истории объявлений (логгирование и кэш)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS saved_ads (
            id TEXT PRIMARY KEY,
            title TEXT,
            price TEXT,
            views INTEGER,
            contact_name TEXT,
            phone TEXT,
            url TEXT,
            photo_url TEXT,
            ad_created_time TEXT,
            user_created_time TEXT,
            seller_ads_count INTEGER,
            rating INTEGER,
            emoji TEXT,
            description TEXT
        )
    """)

    conn.commit()
    conn.close()
    print("✨ База данных создана с нуля: все таблицы и колонки актуальны.")
# --- КЛАВИАТУРЫ ---
def main_menu(uid=None):
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)

    # По умолчанию ставим "Начать", если uid не передан
    is_parsing = 0

    if uid:
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT is_parsing FROM user_settings WHERE telegram_id = ?", (uid,))
        row = cur.fetchone()
        if row:
            is_parsing = row['is_parsing']
        conn.close()

    # Динамически меняем кнопку в зависимости от статуса в БД
    if is_parsing == 1:
        markup.add(types.KeyboardButton("🛑 Остановить парсинг"))
    else:
        markup.add(types.KeyboardButton("🚀 Начать парсинг"))

    markup.add(types.KeyboardButton("⚙️ Настройки фильтров"))
    return markup


import subprocess
import sys
import os
import psutil
from telebot import types


# Предполагается, что get_db() и main_menu() у тебя уже объявлены выше

@bot.message_handler(func=lambda m: m.text == "🚀 Начать парсинг")
def start_parsing_handler(message):
    uid = message.from_user.id

    # 1. Логика с БД
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT categories FROM user_settings WHERE telegram_id = ?", (uid,))
    row = cur.fetchone()

    if not row or row['categories'] == '[]':
        bot.send_message(uid, "❌ Сначала выбери категории!")
        conn.close()
        return

    cur.execute("UPDATE user_settings SET is_parsing = 1 WHERE telegram_id = ?", (uid,))
    conn.commit()
    conn.close()

    # 2. ПРОВЕРКА: запущен ли уже olxtest.py?
    script_name = "olxtest.py"
    is_running = False

    for proc in psutil.process_iter(['cmdline']):
        try:
            if proc.info['cmdline'] and any(script_name in s for s in proc.info['cmdline']):
                is_running = True
                break
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    # 3. ЗАПУСК (только если еще не работает)
    if not is_running:
        script_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), script_name)
        try:
            subprocess.Popen([sys.executable, script_path])
            print(f"🚀 Парсинг инициирован с нуля: {script_path}")
        except Exception as e:
            print(f"❌ Ошибка запуска: {e}")
    else:
        print(f"✅ {script_name} уже в памяти, подхватит настройки из БД.")

    # 4. Интерфейс
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    markup.add(types.KeyboardButton("🛑 Остановить парсинг"))
    markup.add(types.KeyboardButton("⚙️ Настройки фильтров"))

    bot.send_message(uid, "✅ **Парсинг запущен!**", reply_markup=markup, parse_mode="Markdown")


@bot.message_handler(func=lambda m: m.text == "🛑 Остановить парсинг")
def stop_parsing_handler(message):
    uid = message.from_user.id
    script_name = "olxtest.py"

    # 1. Выключаем парсинг текущему пользователю в БД
    conn = get_db()
    cur = conn.cursor()
    cur.execute("UPDATE user_settings SET is_parsing = 0 WHERE telegram_id = ?", (uid,))
    conn.commit()

    # 2. ПРОВЕРКА: остался ли КТО-ТО ЕЩЕ, у кого включен парсинг?
    cur.execute("SELECT COUNT(*) FROM user_settings WHERE is_parsing = 1")
    active_users_count = cur.fetchone()[0]  # или cur.fetchone()['COUNT(*)'] в зависимости от row_factory
    conn.close()

    # 3. Если активных юзеров больше нет — полностью тушим скрипт olxtest.py
    if active_users_count == 0:
        print(f"💤 Нет активных пользователей. Завершаем процесс {script_name}...")

        # Ищем процесс в системе и убиваем его
        killed = False
        for proc in psutil.process_iter(['cmdline']):
            try:
                if proc.info['cmdline'] and any(script_name in s for s in proc.info['cmdline']):
                    proc.kill()  # Жестко гасим процесс скрипта
                    killed = True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        if killed:
            print(f"💀 Процесс {script_name} успешно убит.")
        else:
            print(f"⚠️ Процесс {script_name} не был найден в памяти для остановки.")
    else:
        # Если кто-то еще пользуется — скрипт продолжает работать на сервере
        print(
            f"ℹ️ Парсинг для юзера {uid} отключен. Но скрипт {script_name} остается в памяти, так как его используют еще {active_users_count} чел.")

    # 4. Ответ пользователю
    bot.send_message(uid, "🛑 **Мониторинг остановлен.**", reply_markup=main_menu(uid), parse_mode="Markdown")


def settings_keyboard(uid):
    conn = get_db()
    # Если ты используешь sqlite3 и row_factory для обращения по именам колонок:
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("SELECT * FROM user_settings WHERE telegram_id = ?", (uid,))
    row = cur.fetchone()
    conn.close()

    if not row:
        return None

    # Безопасно загружаем JSON списки
    try:
        cats = json.loads(row['categories']) if row['categories'] else []
    except:
        cats = []

    try:
        tokens = json.loads(row['olx_token']) if row['olx_token'] else []
    except:
        tokens = []

    # Маппинг для красивого отображения статусов
    rating_map = {0: "Все подряд", 1: "Рейт/Дост ✅", 2: "Рейт/Дост ❌"}
    phone_filter_map = {0: "📞 Без номера", 1: "📞 С номером"}
    date_type_map = {0: "🔄 По обновлению", 1: "🆕 Только новые"}

    blacklist_status = "ВКЛ ✅" if row['common_blacklist'] else "ВЫКЛ ❌"

    # Проверка стоп-слов (иконка меняется если список не пуст)
    desc_status = "✅" if row['desc_filter'] and row['desc_filter'].strip() else "❌"

    markup = types.InlineKeyboardMarkup(row_width=2)

    btns = [
        # Категории: показываем количество
        types.InlineKeyboardButton(f"📁 Категории: {len(cats)} шт.", callback_data="set_cat"),

        # Цена: сразу видим диапазон в кнопке
        types.InlineKeyboardButton(f"💰 {row['min_price']}-{row['max_price']} грн", callback_data="set_price"),

        # Время: актуальное значение
        types.InlineKeyboardButton(f"⏱ Время до {row['max_ad_age']} мин", callback_data="set_time"),

        # Кнопка типа даты (сортировки)
        types.InlineKeyboardButton(f"📅 Тип: {date_type_map.get(row['date_type_filter'], '🔄')}", callback_data="set_date_type"),

        # Твоя кнопка регистрации
        types.InlineKeyboardButton(f"📅 Рега: {row['min_reg_date']}", callback_data="set_reg_date"),

        # Токены: количество активных
        types.InlineKeyboardButton(f"🎫 Токенов: {len(tokens)}", callback_data="set_token"),

        # Лимиты по автору и просмотрам
        types.InlineKeyboardButton(f"📦 Кол-во объяв: {row['max_seller_ads']}", callback_data="set_ads_count"),
        types.InlineKeyboardButton(f"👀 Просмотры: {row['max_views']}", callback_data="set_views"),

        # Рейтинг и стоп-слова
        types.InlineKeyboardButton(f"⭐ {rating_map.get(row['min_rating'], 'Все')}", callback_data="set_rating"),
        types.InlineKeyboardButton(f"📝 Стоп-слова: {desc_status}", callback_data="set_desc"),

        # Фильтр номера телефона
        types.InlineKeyboardButton(f"{phone_filter_map.get(row['phone_filter'], '📞 Без номера')}", callback_data="set_phone_filter")
    ]

    markup.add(*btns)

    # Кнопка черного списка на отдельную строку
    markup.add(types.InlineKeyboardButton(f"🚫 Общий ЧС: {blacklist_status}", callback_data="toggle_blacklist"))

    return markup

def tokens_management_keyboard(uid):
    markup = types.InlineKeyboardMarkup(row_width=1)
    markup.add(
        types.InlineKeyboardButton("➕ Добавить токены (можно пачкой)", callback_data="add_tokens_mass"),
        types.InlineKeyboardButton("🗑 Удалить все токены", callback_data="clear_tokens"),
        types.InlineKeyboardButton("⬅️ Назад в настройки", callback_data="back_to_settings")
    )
    return markup

def date_type_keyboard(uid):
    conn = get_db()
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("SELECT date_type_filter FROM user_settings WHERE telegram_id = ?", (uid,))
    row = cur.fetchone()
    current_val = row['date_type_filter'] if row else 0
    conn.close()

    markup = types.InlineKeyboardMarkup(row_width=1)
    opts = [
        (0, "🔄 По обновлению (поднятые)"),
        (1, "🆕 Только новые (впервые созданные)")
    ]

    for code, label in opts:
        prefix = "✅ " if current_val == code else ""
        markup.add(types.InlineKeyboardButton(f"{prefix}{label}", callback_data=f"save_date_type_{code}"))

    markup.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="back_to_settings"))
    return markup

def desc_filter_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=1)
    markup.add(
        types.InlineKeyboardButton("➕ Добавить стоп-слова", callback_data="add_desc_words"),
        types.InlineKeyboardButton("🗑 Очистить всё", callback_data="clear_desc_words"),
        types.InlineKeyboardButton("⬅️ Назад в настройки", callback_data="back_to_settings")
    )
    return markup

def process_mass_token_step(message, original_menu_id):
    uid = message.from_user.id
    text = message.text

    # Регулярка для поиска токенов JWT
    found_tokens = re.findall(r'eyJ[a-zA-Z0-9\-_]+\.[a-zA-Z0-9\-_]+\.[a-zA-Z0-9\-_]+', text)

    if not found_tokens:
        bot.send_message(uid, "❌ Токены не найдены. Убедитесь, что они начинаются с 'eyJ'.")
        return

    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT olx_token FROM user_settings WHERE telegram_id = ?", (uid,))
    res = cur.fetchone()

    try:
        current_tokens = json.loads(res['olx_token']) if res and res['olx_token'] else []
    except:
        current_tokens = []

    added_count = 0
    for t in found_tokens:
        if t not in current_tokens:
            current_tokens.append(t)
            added_count += 1

    cur.execute("UPDATE user_settings SET olx_token = ? WHERE telegram_id = ?", (json.dumps(current_tokens), uid))
    conn.commit()
    conn.close()

    # --- ЧИСТКА ЧАТА ---
    try:
        bot.delete_message(message.chat.id, message.message_id)  # Удаляем токены юзера
        bot.delete_message(message.chat.id, message.message_id - 1)  # Удаляем вопрос бота
    except:
        pass

    # Обновляем клавиатуру в главном сообщении
    bot.edit_message_reply_markup(message.chat.id, original_menu_id, reply_markup=settings_keyboard(uid))

# --- ОБРАБОТКА КОМАНД ---
@bot.message_handler(commands=['start'])
def start(message):
    uid = message.from_user.id
    conn = get_db()
    cur = conn.cursor()
    cur.execute("INSERT OR IGNORE INTO user_settings (telegram_id) VALUES (?)", (uid,))
    conn.commit()
    conn.close()

    # Передаем uid для генерации правильной клавиатуры
    bot.send_message(uid, "👋 Бот готов.", reply_markup=main_menu(uid))

@bot.message_handler(func=lambda m: m.text == "⚙️ Настройки фильтров")
def show_settings(message):
    uid = message.from_user.id
    bot.send_message(uid, "⚙️ **Панель настроек**\nНажми на кнопку, чтобы получить подсказку и изменить параметр:",
                     reply_markup=settings_keyboard(uid), parse_mode="Markdown")

# --- CALLBACKS ---
@bot.callback_query_handler(func=lambda call: True)
def callback_query(call):
    uid = call.from_user.id
    mid = call.message.message_id

    # 💰 ЦЕНА
    if call.data == "set_price":
        # Просим ввести цену
        msg = bot.send_message(uid, "✍️ Введите минимальную и максимальную цену: ( Например 500-2000 )")

        # Передаем ID сообщения с кнопками (call.message.message_id) в функцию обработки
        bot.register_next_step_handler(msg, process_price_step, call.message.message_id)

    # ⏱ ВРЕМЯ
    elif call.data == "set_time":
        bot.edit_message_text("Выберите время создания/публикации объявлений:", uid, mid, reply_markup=time_keyboard(uid))

    elif call.data.startswith("save_time_"):
        minutes = int(call.data.replace("save_time_", ""))
        save_user_time(uid, minutes)
        bot.edit_message_reply_markup(uid, mid, reply_markup=time_keyboard(uid))
        bot.answer_callback_query(call.id, f"✅ Сохранено: {minutes} мин.")

    # 🚫 ЧЕРНЫЙ СПИСОК
    elif call.data == "toggle_blacklist":
        conn = get_db(); cur = conn.cursor()
        cur.execute("UPDATE user_settings SET common_blacklist = 1 - common_blacklist WHERE telegram_id = ?", (uid,))
        conn.commit(); conn.close()
        bot.answer_callback_query(call.id, "Статус ЧС изменен")
        bot.edit_message_reply_markup(uid, mid, reply_markup=settings_keyboard(uid))

    # ⭐ РЕЙТИНГ
    elif call.data == "set_rating":
        bot.edit_message_text("Выберите статус продавцов:", uid, mid, reply_markup=rating_keyboard(uid))

    elif call.data.startswith("save_rating_"):
        val = int(call.data.replace("save_rating_", ""))
        conn = get_db(); cur = conn.cursor()
        cur.execute("UPDATE user_settings SET min_rating = ? WHERE telegram_id = ?", (val, uid))
        conn.commit(); conn.close()
        bot.edit_message_reply_markup(uid, mid, reply_markup=rating_keyboard(uid))

        # Открытие меню типа даты
    elif call.data == "set_date_type":
        bot.edit_message_text("Выберите, какие объявления считать свежими:", uid, mid,
                              reply_markup=date_type_keyboard(uid))

    # Сохранение выбора
    elif call.data.startswith("save_date_type_"):
        val = int(call.data.replace("save_date_type_", ""))
        conn = get_db()
        cur = conn.cursor()
        cur.execute("UPDATE user_settings SET date_type_filter = ? WHERE telegram_id = ?", (val, uid))
        conn.commit()
        conn.close()
        bot.edit_message_reply_markup(uid, mid, reply_markup=date_type_keyboard(uid))
        bot.answer_callback_query(call.id, "Тип фильтрации изменен")

    # 📝 СТОП-СЛОВА
    elif call.data == "set_desc":
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT desc_filter FROM user_settings WHERE telegram_id = ?", (uid,))
        row = cur.fetchone()
        conn.close()

        # Проверяем, есть ли слова
        current_words = row['desc_filter'] if row and row['desc_filter'] else ""

        if current_words:
            text = f"Твои стоп-слова:\n\n`{current_words}`\n\nОбъявления с этими словами будут игнорироваться."
        else:
            text = "Стоп-слова еще не добавлены.\n\nДобавь слова (например: дефект, нерабочий, обмен), чтобы бот фильтровал лишнее."

        bot.edit_message_text(text, uid, mid, reply_markup=desc_filter_keyboard(), parse_mode="Markdown")

    # Нажатие кнопки "Добавить стоп-слова"
    elif call.data == "add_desc_words":
        msg = bot.send_message(uid, "Напиши список слов через запятую:")
        # Передаем mid (ID сообщения с меню), чтобы потом его обновить
        bot.register_next_step_handler(msg, process_desc_filter_step, mid)

    # Очистка стоп-слов
    elif call.data == "clear_desc_words":
        conn = get_db();
        cur = conn.cursor()
        cur.execute("UPDATE user_settings SET desc_filter = '' WHERE telegram_id = ?", (uid,))
        conn.commit();
        conn.close()
        # Возвращаемся в это же меню, но уже пустое
        bot.edit_message_text("📝 Стоп-слова еще не добавлены", uid, mid, reply_markup=desc_filter_keyboard(),
                              parse_mode="Markdown")

    # 📁 КАТЕГОРИИ
    elif call.data == "set_cat":
        bot.edit_message_text("Выберите категории для парсинга:\nК каждой категории уже встроены подкатегории", uid, mid, reply_markup=categories_keyboard(uid))

        # 📅 ДАТА РЕГИСТРАЦИИ
    elif call.data == "set_reg_date":
        msg = bot.send_message(uid,
                               "✍️ Введите минимальную дату регистрации продавца в формате ГГГГ-ММ-ДД (Пример: 2023-01-01):",
                               parse_mode="Markdown")
        bot.register_next_step_handler(msg, process_reg_date_step, mid)

    elif call.data.startswith("toggle_cat_"):
        cat_id = call.data.replace("toggle_cat_", "")
        selected = get_user_categories(uid)
        if cat_id in selected: selected.remove(cat_id)
        else: selected.append(cat_id)
        save_user_categories(uid, selected)
        bot.edit_message_reply_markup(uid, mid, reply_markup=categories_keyboard(uid))

    # 🎫 ТОКЕНЫ
    # Открытие меню токенов
    elif call.data == "set_token":
        bot.edit_message_text(
            "Вы можете добавить один или несколько токенов сразу главное чтобы каждый токен был с новой строки.",
            uid, mid, reply_markup=tokens_management_keyboard(uid), parse_mode="Markdown")

    # Нажатие кнопки "Добавить"
    elif call.data == "add_tokens_mass":
        msg = bot.send_message(uid,
                               "Введите токены:")
        bot.register_next_step_handler(msg, process_mass_token_step, mid)

    # Очистка токенов
        # Очистка токенов
    elif call.data == "clear_tokens":
        conn = get_db()
        cur = conn.cursor()
        cur.execute("UPDATE user_settings SET olx_token = '[]' WHERE telegram_id = ?", (uid,))
        conn.commit()
        conn.close()
        # Добавь edit_message_text, чтобы вернуть текст главного меню
        bot.edit_message_text("⚙️ **Панель настроек**", uid, mid,
                              reply_markup=settings_keyboard(uid), parse_mode="Markdown")

    # 👀 ПРОСМОТРЫ
    elif call.data == "set_views":
        msg = bot.send_message(uid, "✍️ Введите максимальное количество просмотров:")

        # Передаем ID сообщения с кнопками в функцию
        bot.register_next_step_handler(msg, process_number_step, "max_views", "Лимит просмотров",
                                       call.message.message_id)
        # Открытие меню фильтра номера
    elif call.data == "set_phone_filter":
        bot.edit_message_text("Выберите тип фильтрации по номеру:", uid, mid, reply_markup=phone_filter_keyboard(uid))

    # Сохранение выбора
    elif call.data.startswith("save_phone_f_"):
        val = int(call.data.replace("save_phone_f_", ""))
        conn = get_db();
        cur = conn.cursor()
        cur.execute("UPDATE user_settings SET phone_filter = ? WHERE telegram_id = ?", (val, uid))
        conn.commit();
        conn.close()
        # Обновляем текущую клавиатуру, чтобы юзер видел галочку
        bot.edit_message_reply_markup(uid, mid, reply_markup=phone_filter_keyboard(uid))
        bot.answer_callback_query(call.id, "Настройка сохранена")

    # 📦 ЛИМИТ ОБЪЯВЛЕНИЙ
    elif call.data == "set_ads_count":
        msg = bot.send_message(uid, "Введите максимальное количество объявлений продавца:")

        # ПЕРЕДАЕМ call.message.message_id в конце
        bot.register_next_step_handler(msg, process_number_step, "max_seller_ads", "Лимит объявлений",
                                       call.message.message_id)

    # НАЗАД
    elif call.data == "back_to_settings":
        bot.edit_message_text("⚙️ **Панель настроек**", uid, mid, reply_markup=settings_keyboard(uid), parse_mode="Markdown")

    bot.answer_callback_query(call.id)

# --- ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ВВОДА (ОСТАВЛЯЕМ ТВОИ) ---
def process_price_step(message, settings_msg_id):
    uid = message.from_user.id
    try:
        # 1. Парсим ввод пользователя
        parts = message.text.split('-')
        min_p = int(parts[0].strip())
        max_p = int(parts[1].strip())

        # 2. Сохраняем в базу данных
        conn = get_db()
        cur = conn.cursor()
        cur.execute("UPDATE user_settings SET min_price = ?, max_price = ? WHERE telegram_id = ?",
                    (min_p, max_p, uid))
        conn.commit()
        conn.close()

        # --- БЛОК УДАЛЕНИЯ УБРАН ---
        # Теперь сообщения юзера и вопрос бота остаются в чате.

        # 3. ОБНОВЛЯЕМ КНОПКИ в главном меню настроек
        # Это изменит текст на кнопке (например, на "💰 500-2000 грн")
        bot.edit_message_reply_markup(chat_id=message.chat.id,
                                      message_id=settings_msg_id,
                                      reply_markup=settings_keyboard(uid))

    except Exception as e:
        bot.send_message(uid, "❌ Ошибка формата! Пример: 500-2000")

def process_number_step(message, column_name, display_name, settings_msg_id):
    uid = message.from_user.id
    try:
        val = int(message.text.strip())

        # Сохраняем в базу
        conn = get_db()
        cur = conn.cursor()
        cur.execute(f"UPDATE user_settings SET {column_name} = ? WHERE telegram_id = ?", (val, uid))
        conn.commit()
        conn.close()

        # ОБНОВЛЯЕМ КНОПКИ В МЕНЮ (чтобы цифра сразу изменилась)
        bot.edit_message_reply_markup(
            chat_id=message.chat.id,
            message_id=settings_msg_id,
            reply_markup=settings_keyboard(uid)
        )

    except ValueError:
        msg = bot.reply_to(message, "❌ Ошибка! Введите целое число:")
        # Важно прокинуть settings_msg_id снова, если юзер ошибся и вводит повторно
        bot.register_next_step_handler(msg, process_number_step, column_name, display_name, settings_msg_id)

def process_token_step(message):
    uid = message.from_user.id
    token = message.text.strip()
    if len(token) < 10: return
    add_user_token(uid, token)
    bot.send_message(uid, "✅ Токен добавлен!")

def process_desc_filter_step(message, settings_msg_id):
    uid = message.from_user.id
    new_words = message.text.lower().strip()

    conn = get_db()
    cur = conn.cursor()
    # Сохраняем новые стоп-слова в базу данных
    cur.execute("UPDATE user_settings SET desc_filter = ? WHERE telegram_id = ?", (new_words, uid))
    conn.commit()
    conn.close()

    # Обновляем сообщение: меняем и текст подменю обратно на заголовок настроек, и сами кнопки
    try:
        bot.edit_message_text(
            chat_id=message.chat.id,
            message_id=settings_msg_id,
            text="⚙️ **Панель настроек**\nНажми на кнопку, чтобы получить подсказку и изменить параметр:",
            reply_markup=settings_keyboard(uid),
            parse_mode="Markdown"
        )
    except Exception as e:
        # Это сработает, если текст и кнопки уже такие же (Telegram выдает ошибку, если изменений нет)
        print(f"Меню настроек уже актуально: {e}")

def process_reg_date_step(message, settings_msg_id):
    uid = message.from_user.id
    date_text = message.text.strip()

    # Простая проверка формата через регулярку
    if not re.match(r'\d{4}-\d{2}-\d{2}', date_text):
        msg = bot.reply_to(message, "❌ Неверный формат! Введите дату именно так: **2023-05-20**", parse_mode="Markdown")
        bot.register_next_step_handler(msg, process_reg_date_step, settings_msg_id)
        return

    conn = get_db()
    cur = conn.cursor()
    cur.execute("UPDATE user_settings SET min_reg_date = ? WHERE telegram_id = ?", (date_text, uid))
    conn.commit()
    conn.close()

    # Обновляем главное меню
    try:
        bot.edit_message_text(
            chat_id=message.chat.id,
            message_id=settings_msg_id,
            text="⚙️ **Панель настроек**\nНажми на кнопку, чтобы получить подсказку и изменить параметр:",
            reply_markup=settings_keyboard(uid),
            parse_mode="Markdown"
        )
    except:
        pass

def get_user_categories(uid):
    conn = get_db(); cur = conn.cursor()
    cur.execute("SELECT categories FROM user_settings WHERE telegram_id = ?", (uid,))
    row = cur.fetchone(); conn.close()
    return json.loads(row['categories']) if row and row['categories'] else []

def save_user_categories(uid, categories_list):
    conn = get_db(); cur = conn.cursor()
    cur.execute("UPDATE user_settings SET categories = ? WHERE telegram_id = ?", (json.dumps(categories_list), uid))
    conn.commit(); conn.close()

def save_user_time(uid, minutes):
    conn = get_db(); cur = conn.cursor()
    cur.execute("UPDATE user_settings SET max_ad_age = ? WHERE telegram_id = ?", (minutes, uid))
    conn.commit(); conn.close()

def add_user_token(uid, new_token):
    conn = get_db(); cur = conn.cursor()
    cur.execute("SELECT olx_token FROM user_settings WHERE telegram_id = ?", (uid,))
    res = cur.fetchone()
    tokens = json.loads(res['olx_token']) if res and res['olx_token'] else []
    if new_token not in tokens: tokens.append(new_token)
    cur.execute("UPDATE user_settings SET olx_token = ? WHERE telegram_id = ?", (json.dumps(tokens), uid))
    conn.commit(); conn.close()

def categories_keyboard(uid):
    selected = get_user_categories(uid)
    markup = types.InlineKeyboardMarkup(row_width=2)
    for cat_id, cat_name in OLX_CATEGORIES.items():
        prefix = "✅ " if cat_id in selected else ""
        markup.add(types.InlineKeyboardButton(f"{prefix}{cat_name}", callback_data=f"toggle_cat_{cat_id}"))
    markup.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="back_to_settings"))
    return markup


def phone_filter_keyboard(uid):
    conn = get_db();
    cur = conn.cursor()
    cur.execute("SELECT phone_filter FROM user_settings WHERE telegram_id = ?", (uid,))
    current_val = cur.fetchone()['phone_filter']
    conn.close()

    markup = types.InlineKeyboardMarkup(row_width=1)
    opts = [(0, "🌍 Все (даже скрытые)"), (1, "📞 Только с номером")]

    for code, label in opts:
        prefix = "✅ " if current_val == code else ""
        markup.add(types.InlineKeyboardButton(f"{prefix}{label}", callback_data=f"save_phone_f_{code}"))

    markup.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="back_to_settings"))
    return markup


def time_keyboard(uid):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT max_ad_age FROM user_settings WHERE telegram_id = ?", (uid,))
    res = cur.fetchone()
    # Защита на случай, если записи нет
    current_time = res['max_ad_age'] if res else 0
    conn.close()

    markup = types.InlineKeyboardMarkup(row_width=2)  # 2 колонки выглядят аккуратнее для разных длин текста

    # Список кортежей: (время в минутах, название для кнопки)
    time_options = [
        (1440, "Сутки"),
        (720, "12 ч"),
        (300, "5 ч"),
        (180, "3 ч"),
        (60, "1 ч"),
        (25, "25 мин"),
        (15, "15 мин")
    ]

    buttons = []
    for m, label in time_options:
        # Ставим отметку, если это значение сейчас выбрано в БД
        prefix = "🔘 " if m == current_time else ""
        buttons.append(types.InlineKeyboardButton(
            text=f"{prefix}{label}",
            callback_data=f"save_time_{m}"
        ))

    # Добавляем кнопки в разметку
    markup.add(*buttons)
    markup.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="back_to_settings"))

    return markup
def rating_keyboard(uid):
    conn = get_db(); cur = conn.cursor()
    cur.execute("SELECT min_rating FROM user_settings WHERE telegram_id = ?", (uid,))
    current_val = cur.fetchone()['min_rating']
    conn.close()
    markup = types.InlineKeyboardMarkup(row_width=1)
    opts = [(0, "🌍 Всё подряд"), (1, "📦 Доставка/Рейтинг"), (2, "❌ Без доставки")]
    for code, label in opts:
        prefix = "✅ " if current_val == code else ""
        markup.add(types.InlineKeyboardButton(f"{prefix}{label}", callback_data=f"save_rating_{code}"))
    markup.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="back_to_settings"))
    return markup


OLX_CATEGORIES = {
    "36": "👶 Детский мир",
    "3": "⚙️ Запчасти",
    "35": "🐾 Животные",
    "37": "📱 Электроника",
    "891": "👗 Мода",
    "903": "🎯 Хобби"
}

# А это создай РЯДОМ — этот словарь поможет парсеру видеть все подкатегории
FULL_CAT_MAP = {
    "36": ["36", "68", "539", "542", "538", "69", "543", "545"],
    "3": ["3", "2357", "2154", "2155", "270", "2156", "2017", "2018", "2019", "2571", "316"],
    "35": ["35", "1520", "64", "65", "367", "365", "368", "66"],
    "37": ["37", "44", "38", "429", "420", "402", "1508", "1502", "383", "369", "395", "390", "401", "1431"],
    "891": ["891", "2016", "2015", "2107", "2014", "2011", "2010", "2013", "97", "556", "98", "2012", "52", "897", "3223", "1427"],
    "903": ["903", "53", "45", "573", "3415", "3352", "3421", "49", "485", "54", "1425"]
}

if __name__ == '__main__':
    init_db()
    bot.infinity_polling()