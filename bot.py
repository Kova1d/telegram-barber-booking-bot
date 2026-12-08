"""
Telegram-бот онлайн-записи для барбершопа (демо-кейс).

Клиент:  услуга -> день -> свободное время -> имя и телефон -> подтверждение
Админ:   получает заявку с кнопками, видит расписание, выгружает Excel
Авто:    напоминание клиенту за 24 часа до визита

Запуск:  pip install -r requirements.txt  ->  python bot.py
"""
import asyncio
import html
import io
import logging
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BotCommand,
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

import config
import db
from slots import available_days, free_slots

log = logging.getLogger("barber_bot")
TZ = ZoneInfo(config.TIMEZONE)
router = Router()

WEEKDAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля",
          "августа", "сентября", "октября", "ноября", "декабря"]

BTN_BOOK = "📅 Записаться"
BTN_MY = "📋 Мои записи"
BTN_PRICES = "💈 Услуги и цены"
BTN_CONTACTS = "📍 Контакты"


def now() -> datetime:
    """Текущее время в часовом поясе бизнеса (без tzinfo — так хранится в базе)."""
    return datetime.now(TZ).replace(tzinfo=None)


def is_admin(user_id: int) -> bool:
    return user_id in config.ADMIN_IDS


def fmt_day(d: date) -> str:
    return f"{WEEKDAYS[d.weekday()]}, {d.day} {MONTHS[d.month - 1]}"


def fmt_dt(dt: datetime) -> str:
    return f"{fmt_day(dt.date())} в {dt:%H:%M}"


def service_line(code: str) -> str:
    name, price, dur = config.SERVICES[code]
    return f"{name} — {price} ₽, {dur} мин"


class Booking(StatesGroup):
    service = State()
    day = State()
    time = State()
    name = State()
    phone = State()
    confirm = State()


# ===================== Клавиатуры =====================
def main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_BOOK), KeyboardButton(text=BTN_MY)],
            [KeyboardButton(text=BTN_PRICES), KeyboardButton(text=BTN_CONTACTS)],
        ],
        resize_keyboard=True,
    )


def ib(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def kb_services() -> InlineKeyboardMarkup:
    rows = [[ib(f"{n} · {p} ₽", f"svc:{code}")] for code, (n, p, _) in config.SERVICES.items()]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_days(days: list[date]) -> InlineKeyboardMarkup:
    btns = [ib(f"{WEEKDAYS[d.weekday()]} {d:%d.%m}", f"day:{d.isoformat()}") for d in days]
    rows = [btns[i:i + 2] for i in range(0, len(btns), 2)]
    rows.append([ib("⬅️ К услугам", "back:svc")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_times(slots: list[datetime]) -> InlineKeyboardMarkup:
    btns = [ib(f"{s:%H:%M}", f"time:{s:%H%M}") for s in slots]
    rows = [btns[i:i + 4] for i in range(0, len(btns), 4)]
    rows.append([ib("⬅️ К выбору дня", "back:day")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_confirm() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [ib("✅ Записаться", "bk:ok")],
        [ib("✏️ Изменить имя/телефон", "bk:edit"), ib("❌ Отмена", "bk:cancel")],
    ])


def kb_admin(booking_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        ib("✅ Подтвердить", f"adm:ok:{booking_id}"),
        ib("❌ Отклонить", f"adm:no:{booking_id}"),
    ]])


# ===================== Общие экраны =====================
async def show_days(target: Message, state: FSMContext, edit: bool) -> None:
    data = await state.get_data()
    dur = config.SERVICES[data["service"]][2]
    days = available_days(now(), dur, db.busy_intervals, config.DAYS_IN_MENU)
    text = f"<b>{service_line(data['service'])}</b>\n\nВыберите день:"
    if not days:
        text = "😔 В ближайшие дни свободного времени нет. Позвоните нам: " + config.PHONE
    await state.set_state(Booking.day)
    markup = kb_days(days)
    if edit:
        await target.edit_text(text, reply_markup=markup)
    else:
        await target.answer(text, reply_markup=markup)


async def show_confirm(target: Message, state: FSMContext) -> None:
    d = await state.get_data()
    start = datetime.fromisoformat(d["start"])
    text = (
        "<b>Проверьте запись:</b>\n\n"
        f"💈 {service_line(d['service'])}\n"
        f"🗓 {fmt_dt(start)}\n"
        f"👤 {html.escape(d['name'])}\n"
        f"📞 {html.escape(d['phone'])}"
    )
    await state.set_state(Booking.confirm)
    await target.answer(text, reply_markup=kb_confirm())


def booking_card(b: dict) -> str:
    who = f"@{b['username']}" if b["username"] else f"id {b['user_id']}"
    return (
        f"<b>Заявка №{b['id']}</b> — {db.STATUS_RU[b['status']]}\n\n"
        f"💈 {service_line(b['service'])}\n"
        f"🗓 {fmt_dt(b['start'])}–{b['end']:%H:%M}\n"
        f"👤 {html.escape(b['name'])} ({html.escape(who)})\n"
        f"📞 {html.escape(b['phone'])}"
    )


# ===================== Главное меню =====================
@router.message(CommandStart())
async def cmd_start(m: Message, state: FSMContext):
    await state.clear()
    text = (
        f"Здравствуйте! Это бот записи в <b>{config.BUSINESS_NAME}</b> 💈\n\n"
        "Здесь можно за минуту записаться на удобное время, посмотреть цены "
        "и управлять своими записями."
    )
    if is_admin(m.from_user.id):
        text += "\n\n🔑 Вы администратор. Команды: /admin"
    await m.answer(text, reply_markup=main_menu())


@router.message(F.text == BTN_PRICES)
async def prices(m: Message):
    lines = [f"• {service_line(c)}" for c in config.SERVICES]
    await m.answer("<b>Услуги и цены</b>\n\n" + "\n".join(lines), reply_markup=main_menu())


@router.message(F.text == BTN_CONTACTS)
async def contacts(m: Message):
    days = ", ".join(WEEKDAYS[i] for i in sorted(config.WORK_DAYS))
    await m.answer(
        f"<b>{config.BUSINESS_NAME}</b>\n\n"
        f"📍 {config.ADDRESS}\n📞 {config.PHONE}\n"
        f"🕙 {days}: {config.OPEN_TIME:%H:%M}–{config.CLOSE_TIME:%H:%M}",
        reply_markup=main_menu(),
    )


@router.message(F.text == BTN_MY)
async def my_bookings(m: Message, state: FSMContext):
    await state.clear()
    items = db.user_upcoming(m.from_user.id, now())
    if not items:
        await m.answer("У вас нет предстоящих записей.", reply_markup=main_menu())
        return
    for b in items:
        text = (
            f"<b>Запись №{b['id']}</b> — {db.STATUS_RU[b['status']]}\n"
            f"💈 {service_line(b['service'])}\n🗓 {fmt_dt(b['start'])}"
        )
        await m.answer(text, reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[ib("🚫 Отменить запись", f"my:cancel:{b['id']}")]]))


@router.callback_query(F.data.startswith("my:cancel:"))
async def my_cancel(c: CallbackQuery, bot: Bot):
    booking_id = int(c.data.split(":")[2])
    b = db.get_booking(booking_id)
    if not b or b["user_id"] != c.from_user.id:
        await c.answer("Запись не найдена", show_alert=True)
        return
    if not db.set_status(booking_id, "cancelled", only_if=db.ACTIVE):
        await c.answer("Эта запись уже неактивна", show_alert=True)
        return
    await c.message.edit_text(f"🚫 Запись №{booking_id} на {fmt_dt(b['start'])} отменена.")
    await c.answer("Запись отменена")
    b["status"] = "cancelled"
    for admin in config.ADMIN_IDS:
        await bot.send_message(admin, "⚠️ Клиент отменил запись\n\n" + booking_card(b))


# ===================== Запись: услуга -> день -> время =====================
@router.message(F.text == BTN_BOOK)
@router.message(Command("book"))
async def book_start(m: Message, state: FSMContext):
    await state.clear()
    await state.set_state(Booking.service)
    await m.answer("Выберите услугу:", reply_markup=kb_services())


@router.callback_query(F.data == "back:svc")
async def back_to_services(c: CallbackQuery, state: FSMContext):
    await state.set_state(Booking.service)
    await c.message.edit_text("Выберите услугу:", reply_markup=kb_services())
    await c.answer()


@router.callback_query(F.data.startswith("svc:"))
async def pick_service(c: CallbackQuery, state: FSMContext):
    code = c.data.split(":", 1)[1]
    if code not in config.SERVICES:
        await c.answer("Услуга не найдена", show_alert=True)
        return
    await state.update_data(service=code)
    await show_days(c.message, state, edit=True)
    await c.answer()


@router.callback_query(F.data == "back:day")
async def back_to_days(c: CallbackQuery, state: FSMContext):
    if "service" not in await state.get_data():
        await c.answer("Начните запись заново: " + BTN_BOOK, show_alert=True)
        return
    await show_days(c.message, state, edit=True)
    await c.answer()


@router.callback_query(F.data.startswith("day:"))
async def pick_day(c: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if "service" not in data:
        await c.answer("Начните запись заново: " + BTN_BOOK, show_alert=True)
        return
    d = date.fromisoformat(c.data.split(":", 1)[1])
    dur = config.SERVICES[data["service"]][2]
    slots = free_slots(d, dur, db.busy_intervals(d), now())
    if not slots:
        await c.answer("На этот день свободного времени уже нет", show_alert=True)
        await show_days(c.message, state, edit=True)
        return
    await state.update_data(day=d.isoformat())
    await state.set_state(Booking.time)
    await c.message.edit_text(
        f"<b>{service_line(data['service'])}</b>\n🗓 {fmt_day(d)}\n\nВыберите время:",
        reply_markup=kb_times(slots),
    )
    await c.answer()


@router.callback_query(F.data.startswith("time:"))
async def pick_time(c: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if "service" not in data or "day" not in data:
        await c.answer("Начните запись заново: " + BTN_BOOK, show_alert=True)
        return
    hhmm = c.data.split(":", 1)[1]
    d = date.fromisoformat(data["day"])
    start = datetime.combine(d, datetime.strptime(hhmm, "%H%M").time())
    dur = config.SERVICES[data["service"]][2]
    if start not in free_slots(d, dur, db.busy_intervals(d), now()):
        await c.answer("Это время только что заняли. Выберите другое 🙏", show_alert=True)
        return
    await state.update_data(start=start.isoformat())
    await c.message.edit_text(
        f"<b>{service_line(data['service'])}</b>\n🗓 {fmt_dt(start)}"
    )
    await c.answer()

    client = db.get_client(c.from_user.id)
    if client:  # постоянный клиент — не спрашиваем данные повторно
        await state.update_data(name=client["name"], phone=client["phone"])
        await show_confirm(c.message, state)
    else:
        await state.set_state(Booking.name)
        await c.message.answer("Как к вам обращаться?")


# ===================== Контакты клиента =====================
@router.message(Booking.name, F.text)
async def get_name(m: Message, state: FSMContext):
    name = m.text.strip()
    if not 2 <= len(name) <= 50:
        await m.answer("Введите имя (от 2 до 50 символов).")
        return
    await state.update_data(name=name)
    await state.set_state(Booking.phone)
    await m.answer(
        "Отправьте номер телефона кнопкой ниже или напишите его:",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="📱 Отправить мой номер", request_contact=True)]],
            resize_keyboard=True, one_time_keyboard=True,
        ),
    )


@router.message(Booking.phone, F.contact | F.text)
async def get_phone(m: Message, state: FSMContext):
    phone = m.contact.phone_number if m.contact else m.text.strip()
    digits = re.sub(r"\D", "", phone)
    if not 10 <= len(digits) <= 15:
        await m.answer("Похоже, номер с ошибкой. Пример: +7 900 123-45-67")
        return
    if not phone.startswith("+"):
        phone = "+" + ("7" + digits[1:] if len(digits) == 11 and digits[0] == "8" else digits)
    await state.update_data(phone=phone)
    await m.answer("Спасибо! 👌", reply_markup=main_menu())
    await show_confirm(m, state)


@router.callback_query(F.data == "bk:edit")
async def edit_contacts(c: CallbackQuery, state: FSMContext):
    await state.set_state(Booking.name)
    await c.message.edit_reply_markup(reply_markup=None)
    await c.message.answer("Как к вам обращаться?")
    await c.answer()


@router.callback_query(F.data == "bk:cancel")
async def cancel_booking_flow(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.message.edit_text("Запись отменена. Если передумаете — нажмите «📅 Записаться».")
    await c.answer()


@router.callback_query(F.data == "bk:ok")
async def finish_booking(c: CallbackQuery, state: FSMContext, bot: Bot):
    d = await state.get_data()
    if not all(k in d for k in ("service", "start", "name", "phone")):
        await c.answer("Начните запись заново: " + BTN_BOOK, show_alert=True)
        return
    start = datetime.fromisoformat(d["start"])
    end = start + timedelta(minutes=config.SERVICES[d["service"]][2])
    booking_id = db.add_booking(
        c.from_user.id, c.from_user.username, d["name"], d["phone"],
        d["service"], start, end, now(),
    )
    if booking_id is None:
        await c.answer("Это время только что заняли 😔", show_alert=True)
        await state.update_data(start=None)
        await show_days(c.message, state, edit=True)
        return

    db.save_client(c.from_user.id, d["name"], d["phone"])
    await state.clear()
    await c.message.edit_text(
        f"🎉 <b>Заявка №{booking_id} отправлена!</b>\n\n"
        f"💈 {service_line(d['service'])}\n🗓 {fmt_dt(start)}\n\n"
        "Администратор подтвердит запись в ближайшее время — бот пришлёт уведомление."
    )
    await c.answer()

    b = db.get_booking(booking_id)
    for admin in config.ADMIN_IDS:
        await bot.send_message(admin, "🆕 " + booking_card(b), reply_markup=kb_admin(booking_id))


# ===================== Администратор =====================
@router.callback_query(F.data.startswith("adm:"))
async def admin_decide(c: CallbackQuery, bot: Bot):
    if not is_admin(c.from_user.id):
        await c.answer("Нет доступа", show_alert=True)
        return
    _, action, raw_id = c.data.split(":")
    booking_id = int(raw_id)
    new_status = "confirmed" if action == "ok" else "declined"
    if not db.set_status(booking_id, new_status, only_if=("new",)):
        b = db.get_booking(booking_id)
        status = db.STATUS_RU[b["status"]] if b else "не найдена"
        await c.answer(f"Заявка уже обработана: {status}", show_alert=True)
        return
    b = db.get_booking(booking_id)
    await c.message.edit_text(booking_card(b))
    await c.answer("Готово")

    if new_status == "confirmed":
        msg = (
            f"✅ <b>Ваша запись подтверждена!</b>\n\n💈 {service_line(b['service'])}\n"
            f"🗓 {fmt_dt(b['start'])}\n📍 {config.ADDRESS}\n\nЖдём вас! Напомним за день."
        )
    else:
        msg = (
            f"😔 К сожалению, запись на {fmt_dt(b['start'])} не может быть подтверждена.\n"
            f"Пожалуйста, выберите другое время: «{BTN_BOOK}» или позвоните {config.PHONE}."
        )
    try:
        await bot.send_message(b["user_id"], msg)
    except Exception as e:  # клиент мог заблокировать бота
        log.warning("Не удалось уведомить клиента %s: %s", b["user_id"], e)


@router.message(Command("admin"))
async def admin_help(m: Message):
    if not is_admin(m.from_user.id):
        return
    await m.answer(
        "<b>Панель администратора</b>\n\n"
        "/today — записи на сегодня\n"
        "/tomorrow — записи на завтра\n"
        "/week — записи на 7 дней\n"
        "/export — все заявки в Excel"
    )


async def send_schedule(m: Message, days: list[date]) -> None:
    parts = []
    for d in days:
        items = db.day_bookings(d)
        if not items:
            continue
        lines = [
            f"{b['start']:%H:%M}–{b['end']:%H:%M} · {config.SERVICES[b['service']][0]} · "
            f"{html.escape(b['name'])} {html.escape(b['phone'])}"
            f"{'' if b['status'] == 'confirmed' else ' ⏳'}"
            for b in items
        ]
        parts.append(f"<b>{fmt_day(d)}</b>\n" + "\n".join(lines))
    await m.answer("\n\n".join(parts) if parts else "Записей нет.")


@router.message(Command("today"))
async def admin_today(m: Message):
    if is_admin(m.from_user.id):
        await send_schedule(m, [now().date()])


@router.message(Command("tomorrow"))
async def admin_tomorrow(m: Message):
    if is_admin(m.from_user.id):
        await send_schedule(m, [now().date() + timedelta(days=1)])


@router.message(Command("week"))
async def admin_week(m: Message):
    if is_admin(m.from_user.id):
        await send_schedule(m, [now().date() + timedelta(days=i) for i in range(7)])


def build_excel() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Заявки"
    headers = ["№", "Дата", "Время", "Услуга", "Цена, ₽", "Клиент", "Телефон", "Telegram", "Статус", "Создана"]
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F3A5F")
        cell.alignment = Alignment(horizontal="center")
    for b in db.all_bookings():
        name, price, _ = config.SERVICES.get(b["service"], (b["service"], 0, 0))
        ws.append([
            b["id"], b["start"].date(), f"{b['start']:%H:%M}–{b['end']:%H:%M}", name, price,
            b["name"], b["phone"], f"@{b['username']}" if b["username"] else b["user_id"],
            db.STATUS_RU[b["status"]], datetime.fromisoformat(b["created"]),
        ])
    for row in ws.iter_rows(min_row=2):
        row[1].number_format = "DD.MM.YYYY"
        row[9].number_format = "DD.MM.YYYY HH:MM"
    for col, width in zip("ABCDEFGHIJ", (6, 12, 13, 22, 9, 18, 18, 16, 24, 17)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@router.message(Command("export"))
async def admin_export(m: Message):
    if not is_admin(m.from_user.id):
        return
    file = BufferedInputFile(build_excel(), filename=f"zayavki_{now():%Y-%m-%d}.xlsx")
    await m.answer_document(file, caption="📊 Все заявки")


# ===================== Непонятный ввод =====================
@router.message(StateFilter(Booking.service, Booking.day, Booking.time, Booking.confirm))
async def use_buttons(m: Message):
    await m.answer("Пожалуйста, используйте кнопки выше 👆")


@router.message()
async def fallback(m: Message):
    await m.answer("Выберите действие в меню 👇", reply_markup=main_menu())


# ===================== Напоминания =====================
async def reminder_loop(bot: Bot, interval_sec: int = 60) -> None:
    while True:
        try:
            await send_reminders(bot)
        except Exception:
            log.exception("Ошибка при отправке напоминаний")
        await asyncio.sleep(interval_sec)


async def send_reminders(bot: Bot) -> int:
    sent = 0
    for b in db.due_reminders(now(), config.REMIND_BEFORE_HOURS):
        try:
            await bot.send_message(
                b["user_id"],
                f"⏰ <b>Напоминаем о записи</b>\n\n💈 {service_line(b['service'])}\n"
                f"🗓 {fmt_dt(b['start'])}\n📍 {config.ADDRESS}\n\n"
                f"Если планы изменились — отмените запись в «{BTN_MY}».",
            )
            sent += 1
        except Exception as e:
            log.warning("Напоминание не доставлено %s: %s", b["user_id"], e)
        db.mark_reminded(b["id"])
    return sent


# ===================== Запуск =====================
def build_dispatcher() -> Dispatcher:
    dp = Dispatcher()
    dp.include_router(router)
    return dp


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not config.BOT_TOKEN:
        raise SystemExit("Не задан BOT_TOKEN. Создайте файл .env по образцу .env.example")
    if not config.ADMIN_IDS:
        log.warning("ADMIN_IDS не задан — заявки некому отправлять!")
    db.init()
    bot = Bot(config.BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    await bot.set_my_commands([
        BotCommand(command="start", description="Главное меню"),
        BotCommand(command="book", description="Записаться"),
    ])
    asyncio.create_task(reminder_loop(bot))
    log.info("Бот запущен")
    await build_dispatcher().start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
