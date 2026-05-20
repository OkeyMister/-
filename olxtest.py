import asyncio, json, random, re, sqlite3, aiohttp, aiosqlite
import os
from typing import Optional
from datetime import datetime, timezone
from telebot.async_telebot import AsyncTeleBot
from telebot.apihelper import ApiTelegramException

from bot import FULL_CAT_MAP, OLX_CATEGORIES

active_producers = {}  # {category_id: Task_Object}
bot = AsyncTeleBot("8671990790:AAFJ9HAc4SWswxBNKYgIJdqiO6xlI1YRqzw")
SCRAPPEY_API_KEY = "CNfMoplyCx9lTygo1lkyzJphYJQF29sO4QYB4AnxMgsSe7c1qEBjJe4uL6QM"
MAX_WORKERS = 40
ad_queue = asyncio.Queue(maxsize=5000)
seen_ads = set()

USERAGENTS_POOL = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36 Edg/125.0.0.0"
]

def get_real_headers(is_mobile=False):
    ua = random.choice(USERAGENTS_POOL)
    headers = {
        "User-Agent": ua, "Accept": "application/json, text/plain, */*",
        "Accept-Language": "uk-UA,uk;q=0.9,ru;q=0.8,en-US;q=0.7,en;q=0.6",
        "Cache-Control": "no-cache", "Pragma": "no-cache",
        "Origin": "https://www.olx.ua", "Referer": "https://www.olx.ua/"
    }
    if "Chrome" in ua:
        headers["sec-ch-ua"] = '"Chromium";v="124", "Google Chrome";v="124"'
        headers["sec-ch-ua-mobile"] = "?1" if is_mobile or "Mobile" in ua else "?0"
        headers["sec-ch-ua-platform"] = '"Android"' if "Android" in ua else '"Windows"'
    return headers

def clean_html(raw_html: str) -> str:
    if not raw_html: return ""
    return re.sub(r'<[^<]+?>', '', re.sub(r'<br\s*/?>', '\n', raw_html)).strip()

def is_ad_in_db(ad_id) -> bool:
    return str(ad_id) in seen_ads

def init_db():
    with sqlite3.connect("users.db") as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        # Сразу добавляем is_sent INTEGER DEFAULT 0 в CREATE TABLE, если базы ещё нет
        conn.execute("""
            CREATE TABLE IF NOT EXISTS saved_ads (
                id TEXT PRIMARY KEY, title TEXT, price INTEGER, views INTEGER, 
                contact_name TEXT, phone TEXT, url TEXT, photo_url TEXT, 
                ad_created_time TEXT, user_created_time TEXT, seller_ads_count INTEGER, 
                rating INTEGER, emoji TEXT, description TEXT, is_sent INTEGER DEFAULT 0
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_saved_ads_id ON saved_ads(id);")
    print("✅ База инициализирована (WAL).")

async def save_ad_to_db(data: dict):
    ad_id = str(data.get('ad_id'))
    if not ad_id or ad_id == 'None': return
    try:
        async with aiosqlite.connect("users.db") as db:
            await db.execute("""
                INSERT OR IGNORE INTO saved_ads (
                    id, title, price, views, contact_name, phone, url, photo_url, 
                    ad_created_time, user_created_time, seller_ads_count, rating, emoji, description, is_sent
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                ad_id, data.get('title', 'Без названия'), data.get('price', 0), data.get('views', 0),
                data.get('contact_name', ''), data.get('phone', ''), data.get('url', ''), data.get('photo_url', ''),
                data.get('ad_created_time', ''), data.get('user_created_time', ''), data.get('seller_ads_count', 0),
                data.get('rating', 0), data.get('emoji', ''), str(data.get('description', ''))[:500],
                data.get('is_sent', 0)  # <-- Сохраняем статус отправки (0 или 1)
            ))
            await db.commit()
        seen_ads.add(ad_id)
    except Exception as e:
        print(f"❌ [DB ERROR] ID {ad_id}: {e}")

# --- Класс OLXua ---
class OLXua:
    _sem = asyncio.Semaphore(45)

    @classmethod
    async def parse_ads(cls, session, category_id, page=1) -> list:
        # Оставляем рандомную анти-флуд задержку
        await asyncio.sleep(random.uniform(0.2, 0.7))

        async with cls._sem:
            offset = (page - 1) * 40
            payload = {
                "cmd": "request.get",
                "url": f"https://www.olx.ua/api/v1/offers/?offset={offset}&limit=40&category_id={category_id}&sort_by=created_at:desc",
                "customHeaders": get_real_headers(),
                "proxyCountry": "Ukraine",
                "requestType": "request"
            }

            try:
                async with session.post(
                        "https://publisher.scrappey.com/api/v1",
                        params={"key": SCRAPPEY_API_KEY},
                        json=payload,
                        timeout=40  # Увеличили с 20 до 40 секунд, чтобы не сыпались TimeoutError
                ) as resp:

                    if resp.status != 200:
                        print(f"⚠️ [Scrappey API Error] Статус: {resp.status} для категории ID: {category_id}")
                        return None

                    data = await resp.json()
                    sol = data.get("solution", {})

                    if sol.get("verified"):
                        res_raw = sol.get("response", "{}")

                        # Безопасный парсинг JSON ответа OLX
                        if isinstance(res_raw, str):
                            try:
                                olx_data = json.loads(res_raw)
                            except json.JSONDecodeError:
                                print(f"⚠️ [JSON Error] Scrappey вернул не JSON строку для ID: {category_id}")
                                return None
                        else:
                            olx_data = res_raw

                        return olx_data.get("data", [])
                    else:
                        # Если Scrappey не смог пройти Cloudflare/валидацию
                        error_msg = data.get("error") or sol.get("error") or "Неизвестная ошибка верификации"
                        print(f"⚠️ [Scrappey Block] Не удалось пройти проверку для ID {category_id}: {error_msg}")
                        return None

            except asyncio.TimeoutError:
                print(f"⏰ [Timeout] Превышено время ожидания ответа Scrappey (40s) для ID: {category_id}")
                return None
            except aiohttp.ClientError as ce:
                print(f"🌐 [Network Error] Ошибка запроса aiohttp для ID {category_id}: {ce}")
                return None
            except Exception as e:
                print(f"💥 [Critical Parse Error] Неожиданный сбой для ID {category_id}: {e}")
                return None

    @classmethod
    async def parse_full_detail(cls, session, ad_id) -> dict:
        async with cls._sem:
            ad_id_str = str(ad_id)

            for attempt in range(2):
                try:
                    # На всякий случай убедись, что модуль random импортирован в начале файла
                    await asyncio.sleep(random.uniform(0.5, 1.5))
                    headers = get_real_headers()
                    headers["Referer"] = f"https://www.olx.ua/uk/list/q-{ad_id_str}/"

                    payload = {
                        "cmd": "request.get",
                        "url": f"https://www.olx.ua/api/v1/offers/{ad_id_str}/",
                        "proxyCountry": "Ukraine",
                        "requestType": "request",
                        "customHeaders": headers
                    }

                    async with session.post("https://publisher.scrappey.com/api/v1", params={"key": SCRAPPEY_API_KEY},
                                            json=payload, timeout=45) as resp:
                        if resp.status != 200:
                            if resp.status != 404:
                                print(f"⚠️ [Scrappey HTTP {resp.status}] Ad {ad_id_str} (Попытка {attempt + 1})")
                            return {}

                        res = await resp.json()
                        sol = res.get("solution", {})

                        if not sol.get("verified"):
                            print(f"🛑 [Scrappey Block] {ad_id_str}: {res.get('error', 'Unknown block')}")
                            break

                        res_raw = sol.get("response")
                        if not res_raw: return {}

                        # Безопасный парсинг строки/словаря
                        try:
                            data_json = json.loads(res_raw) if isinstance(res_raw, str) else res_raw
                        except json.JSONDecodeError:
                            print(f"🧩 [JSON Error] Невалидный текст в Ad {ad_id_str}")
                            return {}

                        d = data_json.get("data") if data_json else None
                        if not d: return {}

                        # Быстрый поиск цены через генератор
                        price_val = next(
                            (p.get("value", {}).get("label") for p in d.get("params", []) if p.get("key") == "price"),
                            "Не указана")

                        # Безопасный линк на фото
                        photo = d.get("photos", [{}])[0].get("link", "")
                        photo_url = photo.replace("{width}x{height}", "600x450") if photo else None

                        # --- ДОБАВЛЯЕМ СЮДА ВСЕ НЕОБХОДИМЫЕ ДАТЫ ДЛЯ НАШЕГО КАСКАДА В ВОРКЕРЕ ---
                        return {
                            "description": clean_html(d.get("description", "")),
                            "price": price_val,
                            "contact_name": d.get("contact", {}).get("name", "Неизвестно"),
                            "user_id": d.get("user", {}).get("id"),
                            "user_created": d.get("user", {}).get("created"),
                            "ad_created": d.get("created_time"),
                            "last_refresh_time": d.get("last_refresh_time"),  # Было пропущено!
                            "activated_time": d.get("activated_time"),  # Было пропущено!
                            "valid_to": d.get("valid_to"),  # Было пропущено!
                            "url": d.get("url"),
                            "photo_url": photo_url
                        }

                except (asyncio.TimeoutError, aiohttp.ClientConnectorError):
                    if attempt == 1: print(f"⏳ [Timeout/Conn Error] Ad {ad_id_str} не загружен после 2 попыток")
                except Exception as e:
                    if "decryption failed" in str(e).lower():
                        if attempt == 1: print(f"❌ [SSL Error] Проблема с сетью на Ad {ad_id_str}")
                    else:
                        print(f"❌ [Unknown Error] {ad_id_str}: {e}")
                    if attempt == 1: break
        return {}

    @classmethod
    async def parse_views(cls, session, ad_id, token_state) -> int:
        tokens = token_state.get("tokens", [])
        if not tokens: return 0

        uid = token_state.get("telegram_id")
        await asyncio.sleep(random.uniform(0.3, 1.0))

        async with cls._sem:
            headers = get_real_headers()
            headers.update({
                "content-type": "application/json",
                "authorization": f"Bearer {tokens[0]}",
                "Site": "olxua",
                "Referer": f"https://www.olx.ua/d/uk/obyavlenie/{ad_id}.html"
            })

            payload = {
                "cmd": "request.post",
                "url": "https://production-graphql.eu-sharedservices.olxcdn.com/graphql",
                "postData": json.dumps({
                    "operationName": "PageViews",
                    "variables": {"adId": str(ad_id)},
                    "query": "query PageViews($adId: String!) { myAds { pageViews(adId: $adId) { pageViews } } }"
                }),
                "customHeaders": headers,
                "proxyCountry": "Ukraine",
                "requestType": "request"
            }
            try:
                async with session.post("https://publisher.scrappey.com/api/v1", params={"key": SCRAPPEY_API_KEY},
                                        json=payload, timeout=20) as resp:
                    data = await resp.json()
                    sol = data.get("solution", {})

                    if sol.get("verified"):
                        res_raw = sol.get("response", "{}")
                        olx_data = json.loads(res_raw) if isinstance(res_raw, str) else res_raw

                        # Компактная проверка на инвалидный токен в ошибках GraphQL
                        if any(e.get("extensions", {}).get("code") == "UNAUTHENTICATED" or "authorization" in e.get(
                                "message", "").lower() for e in olx_data.get("errors", [])):
                            await cls.handle_invalid_token(uid)
                            return 0

                        views = olx_data.get("data", {}).get("myAds", {}).get("pageViews", {}).get("pageViews", 0)
                        return int(views) if views else 0
            except Exception as e:
                print(f"❌ Ошибка parse_views: {e}")
        return 0

    @classmethod
    async def parse_count_ads(cls, session, user_id) -> int:
        if not user_id: return 1
        await asyncio.sleep(random.uniform(0.2, 0.6))

        async with cls._sem:
            payload = {
                "cmd": "request.get",
                "url": f"https://www.olx.ua/api/v1/offers/?offset=0&limit=1&user_id={user_id}&facets=%5B%7B%22field%22%3A%22category%22%2C%22limit%22%3A150%7D%5D",
                "proxyCountry": "Ukraine",
                "requestType": "request",
                "customHeaders": get_real_headers()
            }
            try:
                async with session.post("https://publisher.scrappey.com/api/v1", params={"key": SCRAPPEY_API_KEY},
                                        json=payload, timeout=20) as resp:
                    data = await resp.json()
                    sol = data.get("solution", {})

                    if sol.get("verified"):
                        res_raw = sol.get("response", "{}")
                        olx_data = json.loads(res_raw) if isinstance(res_raw, str) else res_raw
                        return int(olx_data.get("metadata", {}).get("visible_total_count", 1))
            except:
                pass
        return 1

    from typing import Optional

    import random
    import json
    import asyncio
    import aiosqlite
    from typing import Optional

    @classmethod
    async def parse_number(cls, session, ad_id, token_state) -> Optional[str]:
        """
        Идеальный парсинг номера телефона с МОЩНЫМ ДЕБАГОМ!
        """
        uid = token_state.get("telegram_id")
        ad_id_str = str(ad_id)

        # 1. Загружаем актуальное состояние токенов из базы
        async with aiosqlite.connect("users.db") as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("SELECT olx_token FROM user_settings WHERE telegram_id = ?", (uid,)) as cursor:
                row = await cursor.fetchone()
                if not row or not row['olx_token']:
                    return "Токен отсутствует"
                try:
                    db_data = json.loads(row['olx_token'])
                except Exception:
                    return "Ошибка данных в БД"

        if not db_data:
            return "Токен отсутствует"

        # Приводим формат к новому
        tokens_dict = {}
        if isinstance(db_data, list):
            for t in db_data:
                tokens_dict[str(t)] = {"success": 0, "errors": 0, "last_error": "Новый токен"}
        elif isinstance(db_data, dict):
            tokens_dict = db_data
        else:
            return "Неизвестный формат данных"

        active_tokens = list(tokens_dict.keys())
        if not active_tokens:
            return "Токен отсутствует"

        # ПЕРЕМЕННАЯ ДЛЯ СБОРА ПОСЛЕДНЕЙ РЕАЛЬНОЙ ОШИБКИ
        last_global_error = "Неизвестная ошибка парсинга"

        async with cls._sem:
            for current_token in active_tokens:
                await asyncio.sleep(random.uniform(0.7, 1.2))

                mask_token = f"ua {current_token[:12]}...{current_token[-3:]}" if len(
                    current_token) > 20 else "short_token..."

                headers = get_real_headers()
                headers.update({
                    "authorization": f"Bearer {current_token}",
                    "Referer": f"https://www.olx.ua/uk/list/q-{ad_id_str}/"
                })

                payload = {
                    "cmd": "request.get",
                    "url": f"https://www.olx.ua/api/v1/offers/{ad_id_str}/phones/",
                    "customHeaders": headers,
                    "proxyCountry": "Ukraine",
                    "requestType": "request"
                }

                try:
                    async with session.post(
                            "https://publisher.scrappey.com/api/v1",
                            params={"key": SCRAPPEY_API_KEY},
                            json=payload,
                            timeout=30
                    ) as resp:

                        scrappey_status = resp.status
                        status_reason = None
                        is_dead = False
                        error_code = f"HTTP {scrappey_status}"

                        # ─── ПРОВЕРКА ОТВЕТА SCRAPPEY ───
                        if scrappey_status != 200:
                            last_global_error = f"Ошибка Scrappey (HTTP {scrappey_status})"
                            tokens_dict[current_token]["errors"] += 1
                            tokens_dict[current_token]["last_error"] = last_global_error
                            print(
                                f"   ⚠️ [HTTP {scrappey_status}] Scrappey недоступен или вернул ошибку. Пробуем следующий токен.")
                            continue

                        # Пытаемся распарсить JSON ответ от самого Scrappey
                        try:
                            data = await resp.json()
                        except Exception as json_err:
                            raw_text = await resp.text()
                            last_global_error = f"Scrappey вернул не JSON: {str(json_err)}"
                            print(f"   ⚠️ [ОШИБКА SCRAPPEY JSON] Сырой текст (первые 200 симв):\n{raw_text[:200]}")
                            continue

                        sol = data.get("solution", {})

                        # Если Scrappey вернул пустой solution
                        if not sol:
                            last_global_error = "Пустой solution от Scrappey"
                            print(f"   ⚠️ [API Error] Ответ без solution: {data}")
                            continue

                        if not sol.get("verified"):
                            last_global_error = "Блок Cloudflare (Scrappey не пробил)"
                            tokens_dict[current_token]["errors"] += 1
                            tokens_dict[current_token]["last_error"] = last_global_error
                            print(f"   ⚠️ [Cloudflare Block] Scrappey не прошел защиту. Пробуем следующий токен.")
                            continue

                        olx_status = sol.get("status")
                        res_raw = sol.get("response", "{}")

                        # ─── БЕЗОПАСНЫЙ ПАРСИНГ ОТВЕТА OLX ───
                        # Если Scrappey пробил, но OLX выдал капчу HTML-кодом, скрипт падал здесь. Мы это чиним.
                        try:
                            olx_data = json.loads(res_raw) if isinstance(res_raw, str) else res_raw
                            if not isinstance(olx_data, dict):
                                olx_data = {}
                        except Exception as e_parse:
                            last_global_error = f"Ответ OLX — не JSON (HTML капча или заглушка)"
                            print(
                                f"   ⚠️ [JSONDecodeError OLX] Ошибка: {e_parse}. Сырой ответ OLX:\n{str(res_raw)[:300]}")
                            continue

                        # --- КАЛИБРОВКА И АНАЛИЗ ОШИБОК OLX ---
                        if olx_status == 401:
                            is_dead = True
                            status_reason = "Токен полностью обесценен (Разлогин/Unauthorized)"
                            error_code = "OLX 401 Unauthorized"

                        elif olx_status == 403:
                            is_dead = True
                            status_reason = "Токен заблокирован системой защиты (Forbidden)"
                            error_code = "OLX 403 Forbidden"

                        elif "error" in olx_data or "errors" in olx_data:
                            err_obj = olx_data.get("error", {})
                            err_msg = err_obj.get("message", "Unknown API Error") if isinstance(err_obj, dict) else str(
                                err_obj)

                            if any(x in err_msg.lower() for x in
                                   ["token", "unauthorized", "invalid", "expired", "not found"]):
                                is_dead = True
                                status_reason = f"Смерть сессии: {err_msg[:40]}"
                                error_code = f"OLX API Error ({olx_status})"
                            else:
                                last_global_error = f"OLX Временная ошибка: {err_msg[:30]}"
                                tokens_dict[current_token]["errors"] += 1
                                tokens_dict[current_token]["last_error"] = last_global_error
                                continue

                        phones = olx_data.get("data", {}).get("phones", [])

                        if not is_dead and olx_status == 200 and not phones:
                            # ВНИМАНИЕ: Иногда OLX отдает пустой массив, если АВТОР скрыл номер.
                            is_dead = True
                            status_reason = "Токен-пустышка (Отвязан на серверах OLX, не имеет доступа к номерам)"
                            error_code = "OLX 200 Empty Response"

                        # --- СЦЕНАРИЙ 1: ТОКЕН СДОХ — УДАЛЕНИЕ И УВЕДОМЛЕНИЕ ---
                        if is_dead:
                            print(
                                f"   ❌ [УДАЛЕНИЕ ТОКЕНА] Юзер {uid} | Токен [{mask_token}] мертв. Причина: {status_reason}")

                            success_cnt = tokens_dict[current_token]["success"]
                            errors_cnt = tokens_dict[current_token]["errors"] + 1

                            tokens_dict.pop(current_token, None)
                            remaining_tokens = len(tokens_dict)

                            async with aiosqlite.connect("users.db") as db_update:
                                await db_update.execute(
                                    "UPDATE user_settings SET olx_token = ? WHERE telegram_id = ?",
                                    (json.dumps(tokens_dict), uid)
                                )
                                await db_update.commit()

                            token_state["tokens"] = list(tokens_dict.keys())

                            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                            tg_report = (
                                f"🗑 **[СИСТЕМА КОНТРОЛЯ ТОКЕНОВ]**\n\n"
                                f"🔑 **Токен:** `{mask_token}`\n"
                                f" ┣ 🚫 **Статус:** `УДАЛЁН ИЗ БАЗЫ`\n"
                                f" ┣ 🛠 **Причина:** {status_reason}\n"
                                f" ┣ 📊 **Код ошибки:** `{error_code}`\n"
                                f" ┣ 🕒 **Время фиксации:** {now_str}\n"
                                f" ┣ ✅ **Успешных обработок:** `{success_cnt}`\n"
                                f" ┗ ❌ **Зафиксировано сбоев:** `{errors_cnt}`\n\n"
                                f"💡 *Осталось живых токенов в вашем профиле:* **{remaining_tokens}**"
                            )

                            try:
                                await bot.send_message(uid, tg_report, parse_mode="Markdown")
                            except Exception as e_msg:
                                print(f"   ⚠️ Не удалось доставить отчет юзеру {uid}: {e_msg}")

                            if remaining_tokens == 0:
                                print(f"   ☢️ У юзера {uid} кончились ВСЕ токены! Глушим поток.")
                                async with aiosqlite.connect("users.db") as db_stop:
                                    await db_stop.execute(
                                        "UPDATE user_settings SET is_parsing = 0 WHERE telegram_id = ?", (uid,))
                                    await db_stop.commit()
                                try:
                                    await bot.send_message(
                                        uid,
                                        "🚨 **КРИТИЧЕСКИЙ СБОЙ: МОНИТОРИНГ ОСТАНОВЛЕН!**\n\nВ вашем аккаунте не осталось ни одного валидного OLX токена. Фильтрация по номерам телефонов невозможна. Загрузите новые токены и перезапустите парсинг.",
                                        parse_mode="Markdown"
                                    )
                                except Exception:
                                    pass
                                return "Токен невалиден"

                            continue

                            # --- СЦЕНАРИЙ 2: ТОКЕН СРАБОТАЛ ИДЕАЛЬНО ---
                        if phones:
                            tokens_dict[current_token]["success"] += 1
                            tokens_dict[current_token]["last_error"] = "Нет ошибок"

                            async with aiosqlite.connect("users.db") as db_save:
                                await db_save.execute(
                                    "UPDATE user_settings SET olx_token = ? WHERE telegram_id = ?",
                                    (json.dumps(tokens_dict), uid)
                                )
                                await db_save.commit()

                            return str(phones[0])

                except Exception as e:
                    last_global_error = f"Системная ошибка запроса: {str(e)[:40]}"
                    if current_token in tokens_dict:
                        tokens_dict[current_token]["errors"] += 1
                        tokens_dict[current_token]["last_error"] = last_global_error
                    print(f"   ❌ [Exception parse_number] Сбой на токене [{mask_token}]: {e}")
                    continue

        # ЕСЛИ ЦИКЛ ЗАВЕРШИЛСЯ И НИЧЕГО НЕ ВЕРНУЛ — ВОЗВРАЩАЕМ РЕАЛЬНУЮ ПРИЧИНУ
        return last_global_error

    @classmethod
    async def parse_rating(cls, session, user_id: int) -> int:
        if not user_id: return 0
        await asyncio.sleep(random.uniform(0.1, 0.5))

        async with cls._sem:
            headers = get_real_headers()
            headers["Accept"] = "application/json"

            payload = {
                "cmd": "request.get",
                "url": f"https://khonor.eu-sharedservices.olxcdn.com/api/olx/ua/user/{user_id}/badge/delivery",
                "customHeaders": headers,
                "proxyCountry": "Ukraine",
                "requestType": "request"
            }
            try:
                async with session.post("https://publisher.scrappey.com/api/v1", params={"key": SCRAPPEY_API_KEY},
                                        json=payload, timeout=20) as resp:
                    data = await resp.json()
                    sol = data.get("solution", {})

                    if sol.get("verified"):
                        res_raw = sol.get("response", "{}")
                        olx_data = json.loads(res_raw) if isinstance(res_raw, str) else res_raw

                        # Забираем data из первого элемента body, если он вообще есть
                        body = olx_data.get("body", [])
                        badge = body[0].get("data", {}) if body else {}

                        # 1. Проверяем прямой ключ amount
                        if (amt := badge.get("amount")) is not None:
                            return int(amt)

                        # 2. Если пусто — ищем цифры в описании
                        if digits := re.findall(r'\d+', badge.get("description", "")):
                            return int(digits[0])
            except:
                pass
        return 0


import os
import re
import json
import asyncio
from datetime import datetime, timezone, timedelta


def parse_olx_datetime(raw_time_str):
    """
    Железобетонный парсер дат OLX.
    Умеет работать со строками, числами (Timestamp) и защищает от 1970 года.
    """
    if not raw_time_str:
        return None

    try:
        # 1. Если пришло число (int или float) — это UNIX Timestamp от OLX
        if isinstance(raw_time_str, (int, float)):
            if len(str(int(raw_time_str))) > 10:
                raw_time_str = raw_time_str / 1000.0
            return datetime.fromtimestamp(raw_time_str, tz=timezone.utc)

        # 2. Если пришла строка, которая полностью состоит из цифр
        t_str = str(raw_time_str).strip()
        if t_str.isdigit():
            ts = float(t_str)
            if len(t_str) > 10:
                ts = ts / 1000.0
            return datetime.fromtimestamp(ts, tz=timezone.utc)

        # 3. Стандартный парсинг ISO строки
        if t_str.endswith('Z'):
            t_str = t_str[:-1] + '+00:00'
        if ' ' in t_str and 'T' not in t_str:
            t_str = t_str.replace(' ', 'T')

        dt = datetime.fromisoformat(t_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)

        return dt.astimezone(timezone.utc)

    except Exception as e:
        print(f"⚠️ [Time Error] Ошибка парсинга времени '{raw_time_str}': {e}")
        return datetime.now(timezone.utc)


import os
import re
import json
import asyncio
from datetime import datetime, timezone, timedelta


async def ad_worker(session, db_conn):
    """
    Супер-воркер: рассчитывает честный возраст на момент обнаружения,
    отсекает мусор БЕЗ запросов к API, экономит баланс и время.
    Использует общее конкурентное соединение к БД.
    """
    while True:
        # Извлекаем задачу с меткой времени обнаружения продюсером
        ad_brief, emoji, cat_name, cat_id, discovery_time = await ad_queue.get()

        try:
            ad_id = ad_brief.get("id")
            title = ad_brief.get("title", "Без названия")

            print(f"\n" + "═" * 65)
            print(f"⚙️ [ВОРКЕР ВЗЯЛ ЗАДАЧУ] ID: {ad_id} | {title[:40]}...")

            # Быстрый расчет цены из превью объявления
            price_val = 0
            for p in ad_brief.get("params", []):
                if p.get("key") == "price":
                    try:
                        price_val = int(re.sub(r'\D', '', p.get("value", {}).get("label", "0")))
                    except:
                        price_val = 0

            # Определяем Главный ID категории
            parent_cat_id = None
            for main_id, sub_ids in FULL_CAT_MAP.items():
                if str(cat_id) in sub_ids:
                    parent_cat_id = main_id
                    break

            search_id = parent_cat_id if parent_cat_id else cat_id

            # ─── ЛОКАЛЬНАЯ ПРОВЕРКА БД ЧЕРЕЗ ОБЩЕЕ СОЕДИНЕНИЕ ───
            db_conn.row_factory = aiosqlite.Row

            async with db_conn.execute("SELECT COUNT(*) FROM user_settings WHERE is_parsing = 1") as c_all:
                row_all = await c_all.fetchone()
                if not row_all or row_all[0] == 0:
                    continue

            async with db_conn.execute("""
                SELECT * FROM user_settings 
                WHERE is_parsing = 1 
                AND categories LIKE ? 
                AND ? >= min_price 
                AND ? <= max_price
            """, (f'%"{search_id}"%', price_val, price_val)) as cursor:
                potential_users = await cursor.fetchall()

            if not potential_users:
                print(
                    f"⏭️ [СКИП - НЕТ КЛИЕНТОВ] ID: {ad_id} | Никому не подходит по цене ({price_val} грн) или категории.")
                await save_ad_to_db({'ad_id': ad_id, 'title': title, 'price': price_val, 'emoji': emoji, 'is_sent': 0})
                continue

            # Проверяем общую историю системы (был ли отправлен ранее)
            is_already_sent_before = False
            async with db_conn.execute("SELECT is_sent FROM saved_ads WHERE id = ?", (str(ad_id),)) as c:
                row = await c.fetchone()
                if row and row[0] == 1:
                    is_already_sent_before = True

            print(f"🔍 [АНАЛИЗ] ID: {ad_id} | Найдено потенциальных юзеров: {len(potential_users)}")

            # ─── ЗАПРОС ТЯЖЕЛЫХ ДАННЫХ ЧЕРЕЗ API ───
            print(f"📡 [API REQUEST] ID: {ad_id} | Запрашиваю полные детали через Scrappey...")
            full_data = await OLXua.parse_full_detail(session, ad_id)
            if not full_data:
                print(f"❌ [API ОШИБКА] ID: {ad_id} | Не удалось получить детальный JSON. Пропуск.")
                continue

            user_id = full_data.get('user_id')
            description = full_data.get('description', '').lower()

            # Парсим все временные метки
            time_created = parse_olx_datetime(full_data.get('ad_created'))
            time_last_refresh = parse_olx_datetime(full_data.get('last_refresh_time'))
            time_activated = parse_olx_datetime(full_data.get('activated_time'))
            time_valid_to = parse_olx_datetime(full_data.get('valid_to'))

            time_calculated_refresh = (time_valid_to - timedelta(days=30)) if time_valid_to else None

            stats = {"views": 0, "rating": 0, "ads_count": 1, "is_basic_loaded": False}
            current_sent_to_users = 0
            user_phone = "Скрыт"

            # Основной цикл фильтрации по пользователям
            for user in potential_users:
                uid = user['telegram_id']
                user_phone = "Скрыт"

                try:
                    user_keys = user.keys() if hasattr(user, 'keys') else []
                    date_filter_mode = user['date_type_filter'] if 'date_type_filter' in user_keys else 0
                    user_min_rating = user['min_rating'] if 'min_rating' in user_keys else 0

                    # --- РАЗДЕЛЕНИЕ РЕЖИМОВ ВРЕМЕНИ ---
                    if date_filter_mode == 1:
                        ad_time = time_created
                        mode_name = "Создание"
                    else:
                        mode_name = "Опубликовано"
                        ad_time = time_last_refresh or time_activated
                        if (not ad_time or ad_time == time_created) and time_calculated_refresh:
                            ad_time = time_calculated_refresh
                        if not time_last_refresh and not time_activated and not time_valid_to:
                            ad_time = discovery_time - timedelta(minutes=2)
                        if not ad_time:
                            ad_time = time_created

                    # Рассчитываем ЧЕСТНЫЙ возраст на момент фиксации продюсером!
                    if ad_time:
                        time_delta = (discovery_time - ad_time).total_seconds() / 60
                        actual_age = max(0, int(time_delta))

                        if actual_age < 1:
                            time_display = "только что"
                        elif actual_age < 60:
                            time_display = f"{actual_age} мин. назад"
                        else:
                            time_display = f"{actual_age // 60} ч. {actual_age % 60} мин. назад"
                    else:
                        actual_age = 999999
                        time_display = "ошибка дат"

                    print(f"   ├─ [ID: {ad_id}] 👤 Юзер: {uid} | Режим: [{mode_name}] | Возраст: {time_display}")

                    # 1. Проверка главного фильтра возраста объявления
                    if user['max_ad_age'] and actual_age > user['max_ad_age']:
                        print(
                            f"   └── [ID: {ad_id}] 🚫 Пропуск: Слишком старое для юзера ({actual_age} > {user['max_ad_age']} мин)")
                        continue

                    # 2. Проверка уникальности в рамках ЧС
                    if user['common_blacklist'] == 1 and (is_already_sent_before or current_sent_to_users > 0):
                        print(f"   └── [ID: {ad_id}] 🚫 Пропуск: Включен общий ЧС системы (Уже отправлялось)")
                        continue

                    # 3. Фильтр стоп-слов
                    if user['desc_filter']:
                        stop_words = [w.strip().lower() for w in user['desc_filter'].split(',') if w.strip()]
                        if any(w in description for w in stop_words):
                            print(f"   └── [ID: {ad_id}] 🚫 Пропуск: Найдено стоп-слово в описании")
                            continue

                    # 4. Проверка даты регистрации продавца
                    if full_data.get('user_created', '2000-01-01') < user['min_reg_date']:
                        print(f"   └── [ID: {ad_id}] 🚫 Пропуск: Свежий аккаунт продавца")
                        continue

                    # 5. ПОДГРУЗКА БАЗОВОЙ СТАТИСТИКИ (Ленивая загрузка автора)
                    if not stats["is_basic_loaded"]:
                        print(f"   📡 [API REQUEST] [ID: {ad_id}] Запрашиваю статистику автора {user_id}...")
                        res_basic = await asyncio.gather(
                            OLXua.parse_count_ads(session, user_id),
                            OLXua.parse_rating(session, user_id),
                            return_exceptions=True
                        )
                        stats["ads_count"] = res_basic[0] if not isinstance(res_basic[0], Exception) else 1
                        raw_rating = res_basic[1] if not isinstance(res_basic[1], Exception) else 0
                        try:
                            stats["rating"] = int(raw_rating) if raw_rating is not None else 0
                        except:
                            stats["rating"] = 0
                        stats["is_basic_loaded"] = True

                    # 6. Фильтр по количеству объявлений автора
                    if stats["ads_count"] > user['max_seller_ads']:
                        print(
                            f"   └── [ID: {ad_id}] 🚫 Пропуск: Много объявлений у автора ({stats['ads_count']} > {user['max_seller_ads']})")
                        continue

                    # 7. Фильтр по рейтингу / успешным доставкам
                    if user_min_rating == 1 and stats["rating"] == 0:
                        print(f"   └── [ID: {ad_id}] 🚫 Пропуск: У автора 0 успешных доставок")
                        continue
                    elif user_min_rating == 2 and stats["rating"] > 0:
                        print(f"   └── [ID: {ad_id}] 🚫 Пропуск: Требуется аккаунт БЕЗ доставок")
                        continue

                    # ─── СТРОГО ПОСЛЕДНЯЯ ОЧЕРЕДЬ: ИНДИВИДУАЛЬНАЯ ПОДГРУЗКА НОМЕРА ТЕЛЕФОНА И ПРОСМОТРОВ ───
                    if user['phone_filter'] == 1:
                        try:
                            raw_token_data = user['olx_token']
                            u_tokens = []

                            if raw_token_data:
                                try:
                                    parsed_tokens = json.loads(raw_token_data)
                                    u_tokens = list(parsed_tokens.keys()) if isinstance(parsed_tokens, dict) else list(
                                        parsed_tokens)
                                except Exception:
                                    u_tokens = []

                            if u_tokens:
                                print(
                                    f"   📡 [Token Request] [ID: {ad_id}] Запрашиваю ТЕЛЕФОН и ПРОСМОТРЫ для юзера {uid}...")
                                u_state = {"tokens": u_tokens, "telegram_id": uid}

                                res_heavy = await asyncio.gather(
                                    OLXua.parse_number(session, ad_id, u_state),
                                    OLXua.parse_views(session, ad_id, u_state),
                                    return_exceptions=True
                                )

                                # Забираем ответ безопасным методом
                                if isinstance(res_heavy[0], Exception):
                                    user_phone = f"Системный краш функции: {str(res_heavy[0])}"
                                else:
                                    user_phone = str(res_heavy[0]) if res_heavy[0] else "Не удалось получить номер"

                                stats["views"] = res_heavy[1] if not isinstance(res_heavy[1], Exception) else stats[
                                    "views"]
                            else:
                                print(f"   ⚠️ [Token Request] [ID: {ad_id}] Пустой список токенов у {uid}!")
                                user_phone = "Токен отсутствует"
                        except Exception as e_heavy:
                            print(f"   ⚠️ [ID: {ad_id}] Ошибка подгрузки тяжелых данных: {e_heavy}")
                            user_phone = f"Ошибка запроса: {str(e_heavy)}"

                    # 8. Фильтр просмотров объявления
                    if 'max_views' in user_keys and user['max_views'] is not None:
                        try:
                            current_views = int(stats["views"])
                            limit_views = int(user['max_views'])
                            if limit_views > 0 and current_views > limit_views:
                                print(
                                    f"   └── [ID: {ad_id}] 🚫 Пропуск: Слишком много просмотров ({current_views} > {limit_views})")
                                continue
                        except (ValueError, TypeError):
                            pass

                    # ─── ЖЕСТКИЙ ФИЛЬТР НАЛИЧИЯ НОМЕРА (ИНФОРМАТИВНЫЙ ДЕБАГ) ───
                    if user['phone_filter'] == 1:
                        user_phone_clean = str(user_phone).strip()

                        # 1. Если токенов реально больше нет в базе
                        if user_phone_clean in ["Токен невалиден", "Токен отсутствует"]:
                            print(
                                f"   🚨 [КОНЦЕНТРАТ ОШИБКИ][ID: {ad_id}] Юзер {uid} остановлен/не имеет токенов. Скип.")
                            continue

                        # 2. ЛЮБОЙ ТЕКСТ С БУКВАМИ — ЭТО ОШИБКА, А НЕ НОМЕР ТЕЛЕФОНА
                        if re.search(r'[a-zA-Zа-яА-Я]', user_phone_clean):
                            print(f"   ⚠️  [ОШИБКА ТОКЕНА ДЛЯ АНАЛИЗА] ══════════════════════════════════════")
                            print(f"      ┣ ID Объявления: {ad_id}")
                            print(f"      ┣ Telegram ID: {uid}")
                            print(f"      ┗ СТАТУС ОТ OLX: >>> [{user_phone_clean}] <<<")
                            print(f"   ──────────────────────────────────────────────────────────────────────")
                            continue

                        # 3. На случай пустых ответов
                        if not user_phone_clean or user_phone_clean.lower() in ["none", ""]:
                            print(f"   └── [ID: {ad_id}] 🚫 Пропуск: Пустой ответ вместо номера телефона.")
                            continue

                    # --- ТЕКСТ СТАТУСА ---
                    check_time = time_calculated_refresh if time_calculated_refresh else ad_time
                    if time_created and check_time:
                        status_label = "✨ Новое" if abs(
                            (check_time - time_created).total_seconds()) < 300 else "🔄 Поднято"
                    else:
                        status_label = "📌 Найдено"

                    # --- ОТПРАВКА В TELEGRAM ---
                    clean_phone = re.sub(r'\D', '', str(user_phone))
                    wa_link = f"https://wa.me/{clean_phone}" if clean_phone else "#"

                    msg = (
                        f" {emoji} **[{cat_name}]** | **{status_label}**\n"
                        f" `#️⃣ ID:` `{ad_id}`\n"
                        f"───\n"
                        f"📌 **Название:** `{title}`\n"
                        f"💰 **Цена:** `{price_val} грн`\n"
                        f"👀 **Просмотры:** `{stats['views']}`\n"
                        f"📅 **{mode_name}:** {time_display}\n"
                        f"───\n"
                        f"👤 **Продавец:** `{full_data.get('contact_name', 'Не указано')}`\n"
                        f"🗂 **Объявлений автора:** `{stats['ads_count']}`\n"
                        f"📆 **Регистрация:** `{full_data.get('user_created', '')[:10]}`\n"
                        f"⭐ **Рейтинг/Доставки:** `{stats['rating']}`\n"
                        f"📞 **Телефон:** `{user_phone}`\n"
                        f"───\n"
                        f"👥 **Уже выдано:** `{current_sent_to_users}` чел.\n\n"
                        f"🔗 [Открыть на OLX]({full_data.get('url')})\n"
                        f"💬 [Написать в WhatsApp]({wa_link})"
                    )

                    try:
                        if full_data.get('photo_url'):
                            await bot.send_photo(uid, full_data['photo_url'], caption=msg, parse_mode="Markdown")
                        else:
                            await bot.send_message(uid, msg, parse_mode="Markdown")
                        print(f"   └── [ID: {ad_id}] 🎉 ✅ ОТПРАВЛЕНО УСПЕШНО юзеру {uid}")
                        current_sent_to_users += 1
                        await asyncio.sleep(0.05)
                    except ApiTelegramException as e:
                        if e.error_code == 429:
                            retry_after = int(e.result_json.get('parameters', {}).get('retry_after', 5))
                            print(f"⏳ [Telegram 429] [ID: {ad_id}] Ожидание {retry_after} сек.")
                            await asyncio.sleep(retry_after)
                    except Exception as e_tg:
                        print(f"⚠️ [ID: {ad_id}] Ошибка отправки сообщения в ТГ юзеру {uid}: {e_tg}")

                except Exception as e_user:
                    print(f"⚠️ [ID: {ad_id}] Ошибка обработки юзера {uid}: {e_user}")
                    continue

            # Сохранение результатов
            final_is_sent = 1 if (current_sent_to_users > 0 or is_already_sent_before) else 0

            # Сохраняем в БД номер только если в нем реально НЕТ букв (то есть это чистый номер)
            if user_phone and not re.search(r'[a-zA-Zа-яА-Я]', str(user_phone)):
                saved_phone = user_phone
            else:
                saved_phone = "Скрыт"

            await save_ad_to_db({
                'ad_id': ad_id, 'title': title, 'price': price_val, 'views': stats['views'],
                'contact_name': full_data.get('contact_name'), 'phone': saved_phone,
                'url': full_data.get('url'), 'photo_url': full_data.get('photo_url'),
                'ad_created_time': full_data.get('ad_created'), 'user_created_time': full_data.get('user_created'),
                'seller_ads_count': stats['ads_count'], 'rating': stats['rating'], 'emoji': emoji,
                'description': description[:500], 'is_sent': final_is_sent
            })

        except Exception as e_critical:
            print(f"☢️ КРИТИЧЕСКАЯ ОШИБКА ВОРКЕРА: {e_critical}")
            await asyncio.sleep(5)
        finally:
            ad_queue.task_done()



async def get_active_user_categories(db_conn) -> set:
    """Возвращает сет из актуальных ID подкатегорий, используя общее соединение."""
    active_cats = set()
    try:
        db_conn.row_factory = aiosqlite.Row
        async with db_conn.execute("SELECT categories FROM user_settings WHERE is_parsing = 1") as cursor:
            rows = await cursor.fetchall()

        for row in rows:
            try:
                user_cats = json.loads(row['categories'])
                for cid in user_cats:
                    cid_str = str(cid)
                    if cid_str in FULL_CAT_MAP:
                        for sub_id in FULL_CAT_MAP[cid_str]:
                            active_cats.add(str(sub_id))
                    elif (int(cid) if cid_str.isdigit() else cid) in FULL_CAT_MAP:
                        parent_int = int(cid) if cid_str.isdigit() else cid
                        for sub_id in FULL_CAT_MAP[parent_int]:
                            active_cats.add(str(sub_id))
                    else:
                        active_cats.add(cid_str)
            except:
                continue
    except Exception as e:
        print(f"⚠️ Ошибка чтения активных категорий из БД: {e}")
    return active_cats


async def category_producer(session, db_conn, category_id, interval, emoji, cat_name):
    """Продюсер: мониторит категорию. Если она отключена, засыпает, а не умирает."""
    await asyncio.sleep(random.uniform(5.0, 120.0))
    print(f"🟢 [ПРОДЮСЕР СТАРТ] Мониторинг: {emoji} {cat_name}")

    while True:
        try:
            # Динамическая проверка активных категорий
            active_ids = await get_active_user_categories(db_conn)

            if str(category_id) not in active_ids:
                # Категория отключена — усыпляем на 3 минуты вместо return (смерти)
                print(f"💤 [ПРОДЮСЕР ПАУЗА] Категория временно не нужна юзерам: {emoji} {cat_name}")
                await asyncio.sleep(180)
                continue

            ads = await OLXua.parse_ads(session, category_id)

            if ads is None:
                print(f"⚠️ [API ОШИБКА] {emoji} {cat_name} | Scrappey API не ответил")
            elif not ads:
                pass
            else:
                new_count = 0
                loop_now = datetime.now(timezone.utc)  # Точное время фиксации

                for ad in ads:
                    ad_id = ad.get("id")
                    if ad_id and not is_ad_in_db(ad_id):
                        await ad_queue.put((ad, emoji, cat_name, category_id, loop_now))
                        new_count += 1

                if new_count > 0:
                    print(f"📥 [НАЙДЕНО НОВЫХ: {new_count}] {emoji} {cat_name} -> Отправлено в очередь")

        except Exception as e:
            print(f"❌ [ОШИБКА ПРОДЮСЕРА] {emoji} {cat_name}: {e}")

        # Спим интервал + джиттер
        await asyncio.sleep((interval * 60) + random.uniform(2.0, 7.0))


async def main():
    init_db()
    global seen_ads

    # Одно долгоживущее конкурентное соединение к БД для воркеров и продюсеров
    async with aiosqlite.connect("users.db", timeout=60) as db:
        await db.execute("PRAGMA journal_mode=WAL;")
        await db.execute("PRAGMA synchronous=NORMAL;")

        # 1. МИГРАЦИЯ БАЗЫ
        try:
            await db.execute("ALTER TABLE saved_ads ADD COLUMN is_sent INTEGER DEFAULT 0;")
            await db.commit()
            print("✅ [Migration] Колонка is_sent проверена/добавлена.")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e).lower():
                print(f"⚠️ [Migration] Ошибка: {e}")

        # 2. ЗАГРУЗКА КЭША
        try:
            async with db.execute("SELECT id FROM saved_ads ORDER BY id DESC LIMIT 10000") as c:
                seen_ads = {str(r[0]) for r in await c.fetchall()}
            print(f"🧠 Кэш загружен: {len(seen_ads)} объявлений.")
        except Exception as e:
            print(f"⚠️ Ошибка кэша: {e}")
            seen_ads = set()

        # 3. ПОДГОТОВКА ВСЕХ КАТЕГОРИЙ (Включая неактивные на старте, чтобы запустить их продюсеры в фоне)
        categories = []

        # Строим инвертированную карту категорий для O(1) поиска родителя
        flat_cat_map = {}
        for main_id, sub_ids in FULL_CAT_MAP.items():
            for sub_id in sub_ids:
                flat_cat_map[str(sub_id)] = str(main_id)

        # Собираем абсолютно все уникальные подкатегории, которые есть в FULL_CAT_MAP + OLX_CATEGORIES
        all_possible_sub_ids = set(flat_cat_map.keys())
        for cid in OLX_CATEGORIES.keys():
            all_possible_sub_ids.add(str(cid))

        for cat_id in all_possible_sub_ids:
            search_id = flat_cat_map.get(str(cat_id), str(cat_id))
            cat_name = OLX_CATEGORIES.get(str(search_id)) or OLX_CATEGORIES.get(
                int(search_id) if str(search_id).isdigit() else search_id, "Неизвестная категория"
            )

            if cat_name and not cat_name[0].isalnum() and cat_name[0] != " ":
                emoji = cat_name[0]
                clean_name = cat_name[1:].strip()
            else:
                emoji = "🔎"
                clean_name = cat_name

            categories.append({
                "id": cat_id,
                "interval": 10,  # Оптимально 2 минуты для контроля пула запросов
                "emoji": emoji,
                "name": f"{clean_name} (ID: {cat_id})"
            })

        async def cache_cleaner():
            global seen_ads
            while True:
                await asyncio.sleep(3600)
                if len(seen_ads) > 20000:
                    seen_ads = set(list(seen_ads)[-10000:])
                    print(f"🧹 Кэш оптимизирован до: {len(seen_ads)}")

        # Тонкая настройка коннектора aiohttp под асинхронный скрапинг
        conn = aiohttp.TCPConnector(limit=100, ssl=False, use_dns_cache=True, enable_cleanup_closed=True)
        timeout = aiohttp.ClientTimeout(total=90, connect=20, sock_read=40)

        async with aiohttp.ClientSession(connector=conn, timeout=timeout) as session:
            print(f"🚀 Запуск системы (Всего инициализировано категорий: {len(categories)})")

            workers = []
            producers = []

            # Запуск пула воркеров (передаем ОДНО общее db соединение)
            for _ in range(MAX_WORKERS):
                w_task = asyncio.create_task(ad_worker(session, db))
                workers.append(w_task)

            # Запуск продюсеров (передаем ОДНО общее db соединение)
            for cat in categories:
                p_task = asyncio.create_task(
                    category_producer(
                        session=session,
                        db_conn=db,
                        category_id=cat["id"],
                        interval=cat["interval"],
                        emoji=cat["emoji"],
                        cat_name=cat["name"]
                    )
                )
                producers.append(p_task)

            cleaner_task = asyncio.create_task(cache_cleaner())
            all_tasks = workers + producers + [cleaner_task]

            try:
                await asyncio.gather(*all_tasks)
            except asyncio.CancelledError:
                print("🛑 Система останавливается...")
            finally:
                for task in all_tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*all_tasks, return_exceptions=True)


if __name__ == "__main__":
    try:
        import sys

        if sys.platform == 'win32':
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        print("\n👋 Скрипт успешно остановлен пользователем.")