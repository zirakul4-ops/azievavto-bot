"""Публикации автомобилей с восполнением пропусков GitHub Actions.

На плановом запуске определяем, сколько машин должно уже быть опубликовано
сегодня в Уфе, и выпускаем только недостающее количество (максимум 5 в сутки).
После 21:40 не публикуем, даже если GitHub запустил задание с опозданием.
"""
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

STATE = Path(__file__).with_name("posted.json")
TARGET_TIMES = ((10, 30), (13, 0), (16, 0), (19, 0), (21, 0))
CUTOFF_MINUTES = 21 * 60 + 40
MAX_DAILY = len(TARGET_TIMES)


def ufa_now():
    return datetime.now(timezone.utc) + timedelta(hours=5)


def state_today_count(today):
    try:
        data = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    day = data.get("today") or {}
    if day.get("date") != today:
        return 0
    # bot.py has historically stored one unique brand after every successful post.
    # This maintains compatibility with the current posted.json.
    return len(day.get("brands") or [])


def due_count(now):
    current_minutes = now.hour * 60 + now.minute
    return sum(current_minutes >= h * 60 + minute for h, minute in TARGET_TIMES)


def main():
    scheduled = os.environ.get("GITHUB_EVENT_NAME") == "schedule"
    if not scheduled:
        count = max(1, min(int(os.environ.get("REQUESTED_COUNT", "1")), MAX_DAILY))
        print(f"Ручной запуск: {count} публикаций. DRY_RUN={os.getenv('DRY_RUN', '')}", flush=True)
        for i in range(count):
            subprocess.run([sys.executable, "bot.py"], check=True)
            if i + 1 < count:
                time.sleep(40)
        return

    now = ufa_now()
    current_minutes = now.hour * 60 + now.minute
    today = now.strftime("%Y-%m-%d")
    actual = state_today_count(today)
    expected = due_count(now)

    if current_minutes > CUTOFF_MINUTES:
        print(f"Опоздавший запуск GitHub в {now:%H:%M}: ночью не публикуем. "
              f"Сегодня {actual}/{MAX_DAILY}.", flush=True)
        return

    to_publish = max(0, min(MAX_DAILY - actual, expected - actual))
    print(f"Уфа {now:%Y-%m-%d %H:%M}: выполнено {actual}/{MAX_DAILY}, "
          f"по графику должно быть {expected}, восполняем {to_publish}.", flush=True)
    for i in range(to_publish):
        # Re-check after every post. Prevent overposting if the run crosses midnight
        # or the publication cutoff.
        current = ufa_now()
        if current.strftime("%Y-%m-%d") != today or current.hour * 60 + current.minute > CUTOFF_MINUTES:
            print("Остановлено по окончании дня или времени публикаций.", flush=True)
            return
        if state_today_count(today) >= MAX_DAILY:
            return
        subprocess.run([sys.executable, "bot.py"], check=True)
        if i + 1 < to_publish:
            time.sleep(50)


if __name__ == "__main__":
    main()
