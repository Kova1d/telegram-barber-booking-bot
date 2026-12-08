"""
Настройки бота. Всё, что меняется под конкретного заказчика, — здесь.
Токен и ID администраторов задаются в файле .env (см. .env.example).
"""
import os
from datetime import time
from pathlib import Path

BASE_DIR = Path(__file__).parent


def _load_env(path: Path) -> None:
    """Простая загрузка .env без внешних библиотек."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


_load_env(BASE_DIR / ".env")

# ---------- Доступы ----------
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_IDS = [int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x]

# ---------- О бизнесе ----------
BUSINESS_NAME = "Барбершоп «Бритва»"
ADDRESS = "г. Екатеринбург, ул. Малышева, 1 (пример)"
PHONE = "+7 (900) 000-00-00"
TIMEZONE = "Asia/Yekaterinburg"

# ---------- Расписание ----------
WORK_DAYS = {0, 1, 2, 3, 4, 5}       # 0 = понедельник ... 6 = воскресенье (вс — выходной)
OPEN_TIME = time(10, 0)
CLOSE_TIME = time(20, 0)
SLOT_STEP_MIN = 30                   # шаг сетки записи
BOOKING_DAYS_AHEAD = 14              # на сколько дней вперёд можно записаться
MIN_LEAD_MIN = 60                    # минимум за сколько минут до начала можно записаться
DAYS_IN_MENU = 7                     # сколько ближайших дней показывать кнопками

# ---------- Напоминания ----------
REMIND_BEFORE_HOURS = 24

# ---------- Услуги: код -> (название, цена ₽, длительность мин) ----------
SERVICES = {
    "cut":    ("Мужская стрижка", 1200, 60),
    "combo":  ("Стрижка + борода", 1800, 90),
    "beard":  ("Оформление бороды", 700, 30),
    "kids":   ("Детская стрижка", 900, 45),
    "shave":  ("Королевское бритьё", 1000, 45),
}

DB_PATH = str(BASE_DIR / "bookings.db")
