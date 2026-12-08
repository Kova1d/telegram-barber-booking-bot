"""Сквозной тест бота без интернета: подменяем сессию Telegram и время."""
import asyncio
import io
import os
import sys
import tempfile
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config  # noqa: E402

config.DB_PATH = os.path.join(tempfile.mkdtemp(), "t.db")
config.ADMIN_IDS = [999]

from aiogram import Bot  # noqa: E402
from aiogram.client.default import DefaultBotProperties  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.methods import AnswerCallbackQuery, SendDocument, SendMessage  # noqa: E402
from aiogram.types import CallbackQuery, Chat, Contact, Message, Update, User  # noqa: E402
from openpyxl import load_workbook  # noqa: E402

import bot as app  # noqa: E402
import db  # noqa: E402

SENT = []
_mid = [100]


class FakeSession(BaseSession):
    async def make_request(self, bot, method, timeout=None):
        SENT.append(method)
        name = type(method).__name__
        if name in ("SendMessage", "SendDocument", "EditMessageText"):
            _mid[0] += 1
            chat_id = getattr(method, "chat_id", None) or 1
            return Message(message_id=_mid[0], date=datetime.now(), chat=Chat(id=chat_id, type="private"),
                           text=getattr(method, "text", None))
        return True

    async def stream_content(self, *a, **k):
        yield b""

    async def close(self):
        pass


bot = Bot("123:ABC", session=FakeSession(), default=DefaultBotProperties(parse_mode="HTML"))
dp = app.build_dispatcher()
_uid = [0]
CLOCK = [datetime(2026, 11, 4, 9, 0)]  # среда, 9:00
app.now = lambda: CLOCK[0]


def user(uid):
    return User(id=uid, is_bot=False, first_name=f"U{uid}", username=f"user{uid}")


def msg(uid, text=None, contact=None):
    _uid[0] += 1
    return Message(message_id=_uid[0], date=datetime.now(), chat=Chat(id=uid, type="private"),
                   from_user=user(uid), text=text, contact=contact)


async def send(uid, text=None, contact=None):
    SENT.clear()
    await dp.feed_update(bot, Update(update_id=_uid[0], message=msg(uid, text, contact)))
    return list(SENT)


async def click(uid, data):
    SENT.clear()
    _uid[0] += 1
    cq = CallbackQuery(id=str(_uid[0]), from_user=user(uid), chat_instance="x", data=data,
                       message=msg(uid, "prev"))
    await dp.feed_update(bot, Update(update_id=_uid[0], callback_query=cq))
    return list(SENT)


def texts(calls):
    return [getattr(c, "text", "") or "" for c in calls]


def buttons(call):
    rm = getattr(call, "reply_markup", None)
    if rm is None or not hasattr(rm, "inline_keyboard"):
        return []
    return [b.callback_data for row in rm.inline_keyboard for b in row]


def alert(calls):
    return [c.text for c in calls if isinstance(c, AnswerCallbackQuery) and c.show_alert]


async def run():
    db.init()
    ok = lambda cond, label: bool(cond) if not print(("✅ " if cond else "❌ ") + label) else None  # noqa: E731
    results = []

    r = await send(111, "/start"); results.append(ok("Бритва" in texts(r)[0], "/start приветствие"))
    r = await send(111, app.BTN_BOOK); results.append(ok("svc:cut" in buttons(r[0]), "меню услуг"))
    r = await click(111, "svc:cut")
    days = [b for b in buttons(r[0]) if b.startswith("day:")]
    results.append(ok(days[0] == "day:2026-11-04" and "day:2026-11-08" not in days,
                      f"дни без воскресенья: {days}"))
    r = await click(111, "day:2026-11-05")
    times = [b for b in buttons(r[0]) if b.startswith("time:")]
    results.append(ok(len(times) == 19 and times[0] == "time:1000" and times[-1] == "time:1900",
                      f"слоты 10:00–19:00 ({len(times)} шт.)"))
    r = await click(111, "time:1400"); results.append(ok("обращаться" in texts(r)[-1], "спрашивает имя"))
    r = await send(111, "Иван"); results.append(ok("телефон" in texts(r)[0], "спрашивает телефон"))
    r = await send(111, contact=Contact(phone_number="79001234567", first_name="Иван", user_id=111))
    results.append(ok("Проверьте запись" in texts(r)[-1] and "bk:ok" in buttons(r[-1]), "экран подтверждения"))
    r = await click(111, "bk:ok")
    admin_msgs = [c for c in r if isinstance(c, SendMessage) and c.chat_id == 999]
    results.append(ok(any("Заявка №1" in t for t in texts(r)), "заявка №1 создана"))
    results.append(ok(admin_msgs and "adm:ok:1" in buttons(admin_msgs[0]), "админ получил заявку с кнопками"))

    # Второй клиент: занятое время не показывается
    await send(222, app.BTN_BOOK); await click(222, "svc:cut")
    r = await click(222, "day:2026-11-05")
    times2 = [b for b in buttons(r[0]) if b.startswith("time:")]
    results.append(ok(all(t not in times2 for t in ("time:1330", "time:1400", "time:1430"))
                      and "time:1500" in times2 and "time:1300" in times2, "занятое время скрыто"))
    r = await click(222, "time:1400"); results.append(ok(alert(r), "попытка взять занятое время отклонена"))
    r = await send(222, "какой-то текст"); results.append(ok("кнопки" in texts(r)[0], "просит пользоваться кнопками"))

    # Админ подтверждает
    r = await click(999, "adm:ok:1")
    results.append(ok(any(isinstance(c, SendMessage) and c.chat_id == 111 and "подтверждена" in c.text for c in r),
                      "клиенту пришло подтверждение"))
    r = await click(999, "adm:ok:1"); results.append(ok(alert(r), "повторная обработка заблокирована"))
    r = await click(222, "adm:ok:1"); results.append(ok(alert(r) == ["Нет доступа"], "не-админ не может подтверждать"))

    # Напоминание
    CLOCK[0] = datetime(2026, 11, 4, 14, 30)
    n1 = await app.send_reminders(bot); n2 = await app.send_reminders(bot)
    results.append(ok(n1 == 1 and n2 == 0, f"напоминание за сутки отправлено один раз ({n1}, {n2})"))

    # Админ-команды
    r = await send(999, "/tomorrow"); results.append(ok("14:00–15:00" in texts(r)[0], "/tomorrow показывает запись"))
    r = await send(999, "/export")
    doc = [c for c in r if isinstance(c, SendDocument)]
    if doc:
        ws = load_workbook(io.BytesIO(doc[0].document.data)).active
        results.append(ok(ws.max_row == 2 and ws["D2"].value == "Мужская стрижка", "Excel-выгрузка корректна"))
    else:
        results.append(ok(False, "Excel-выгрузка"))
    r = await send(222, "/export"); results.append(ok(not any(isinstance(c, SendDocument) for c in r),
                                                      "не-админ не получает выгрузку"))

    # Мои записи и отмена
    r = await send(111, app.BTN_MY); results.append(ok("my:cancel:1" in buttons(r[0]), "«Мои записи» показывает запись"))
    r = await click(222, "my:cancel:1"); results.append(ok(alert(r), "чужую запись отменить нельзя"))
    r = await click(111, "my:cancel:1")
    results.append(ok(db.get_booking(1)["status"] == "cancelled"
                      and any(isinstance(c, SendMessage) and c.chat_id == 999 for c in r),
                      "отмена клиентом + уведомление админу"))

    # Постоянный клиент: без повторного ввода данных, освободившееся время снова доступно
    await send(111, app.BTN_BOOK); await click(111, "svc:combo"); await click(111, "day:2026-11-05")
    r = await click(111, "time:1400")
    results.append(ok("Проверьте запись" in texts(r)[-1] and "Иван" in texts(r)[-1],
                      "постоянный клиент сразу видит подтверждение"))
    await click(111, "bk:ok")
    results.append(ok(db.get_booking(2)["end"].strftime("%H:%M") == "15:30", "услуга 90 мин → 14:00–15:30"))

    # Нормализация телефона «8…»
    await send(333, app.BTN_BOOK); await click(333, "svc:beard"); await click(333, "day:2026-11-06")
    await click(333, "time:1000"); await send(333, "Пётр")
    r = await send(333, "8 (912) 345-67-89")
    results.append(ok("+79123456789" in texts(r)[-1], "телефон 8… → +7…"))
    r = await send(333, "abc")  # в состоянии confirm
    results.append(ok("кнопки" in texts(r)[0], "ввод текста на подтверждении"))

    # Воскресенье и прошедшее время недоступны
    r = await click(111, "day:2026-11-08")
    results.append(ok(alert(r), "воскресенье недоступно"))

    print(f"\nИтого: {sum(results)}/{len(results)}")
    return all(results)


sys.exit(0 if asyncio.run(run()) else 1)
