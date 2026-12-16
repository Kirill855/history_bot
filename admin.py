from pathlib import Path

from aiogram import Router, F
from aiogram.filters import Command
from aiogram.types import Message
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

from config import is_admin
from db import add_question, get_all_questions, delete_question, count_questions, get_top_users

router = Router()

IMAGES_DIR = Path("images")
IMAGES_DIR.mkdir(exist_ok=True)

class AddQuestion(StatesGroup):
    waiting_photo = State()
    waiting_year = State()
    waiting_event = State()
    waiting_keywords = State()
    waiting_tolerance = State()
    waiting_confirm = State()

router.message.filter(lambda m: is_admin(m.from_user.id))
router.callback_query.filter(lambda c: is_admin(c.from_user.id))

@router.message(Command("admin"))
async def cmd_admin(message: Message):
    await message.answer(
        "🛠 **Скрижали власти**\n\n"
        "📜 /add — вписать новое видение\n"
        "📖 /list — список видений\n"
        "🗑 /del <id> — стереть видение\n"
        "📊 /stats — летопись игры\n"
        "❌ /cancel — отменить действие"
    )

@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Действие отменено.")

# ---------- /add ----------

@router.message(Command("add"))
async def cmd_add(message: Message, state: FSMContext):
    await state.set_state(AddQuestion.waiting_photo)
    await message.answer(
        "📸 Пришли образ минувшей эпохи.\n"
        "Можно фото или файлом. Отмена — /cancel"
    )

@router.message(AddQuestion.waiting_photo, F.photo | F.document)
async def got_photo(message: Message, state: FSMContext):
    if message.photo:
        file_id = message.photo[-1].file_id
        ext = "jpg"
    else:
        file_id = message.document.file_id
        ext = (message.document.file_name or "img.jpg").split(".")[-1].lower()

    await state.update_data(file_id=file_id, ext=ext)
    await state.set_state(AddQuestion.waiting_year)
    await message.answer("✅ Образ получен. Пришли **год** (число, например `1961`).")

@router.message(AddQuestion.waiting_photo)
async def photo_wrong(message: Message):
    await message.answer("Жду картинку 📷 Пришли фото/файл или /cancel")

@router.message(AddQuestion.waiting_year)
async def got_year(message: Message, state: FSMContext):
    try:
        year = int(message.text.strip())
        if not (1000 <= year <= 2100):
            raise ValueError
    except (ValueError, AttributeError):
        await message.answer("Пришли год числом от 1000 до 2100.")
        return
    await state.update_data(year=year)
    await state.set_state(AddQuestion.waiting_event)
    await message.answer("📝 Пришли **название события**.")

@router.message(AddQuestion.waiting_event)
async def got_event(message: Message, state: FSMContext):
    event = message.text.strip()
    if len(event) < 3:
        await message.answer("Слишком короткое название.")
        return
    await state.update_data(event=event)
    await state.set_state(AddQuestion.waiting_keywords)
    await message.answer(
        "🔑 Пришли **ключевые слова** через запятую.\n"
        "Например: `гагарин, восток, космос, полет`\n"
        "Или `-` — тогда событие будет засчитываться только по точному названию."
    )

@router.message(AddQuestion.waiting_keywords)
async def got_keywords(message: Message, state: FSMContext):
    text = message.text.strip()
    if text == "-":
        keywords = ""
    else:
        keywords = ",".join(k.strip().lower() for k in text.split(",") if k.strip())
    await state.update_data(keywords=keywords)
    await state.set_state(AddQuestion.waiting_tolerance)
    await message.answer(
        "🎯 Допуск по году (0 — точно). Пришли число или `0`."
    )

@router.message(AddQuestion.waiting_tolerance)
async def got_tolerance(message: Message, state: FSMContext):
    try:
        tolerance = int(message.text.strip())
        if tolerance < 0 or tolerance > 100:
            raise ValueError
    except (ValueError, AttributeError):
        await message.answer("Пришли число от 0 до 100.")
        return
    await state.update_data(year_tolerance=tolerance)
    await state.set_state(AddQuestion.waiting_confirm)

    data = await state.get_data()
    await message.answer_photo(
        data["file_id"],
        caption=(
            f"📜 Проверь видение:\n\n"
            f"📅 Год: **{data['year']}**\n"
            f"📝 Событие: {data['event']}\n"
            f"🔑 Ключевые слова: {data['keywords'] or '—'}\n"
            f"🎯 Допуск: ±{data['year_tolerance']}\n\n"
            f"Вписать в анналы? Напиши `да` или `нет`"
        )
    )

@router.message(AddQuestion.waiting_confirm)
async def got_confirm(message: Message, state: FSMContext):
    answer = (message.text or "").strip().lower()
    if answer not in ("да", "нет", "yes", "no", "y", "n"):
        await message.answer("Напиши `да` или `нет`")
        return

    if answer in ("нет", "no", "n"):
        await state.clear()
        await message.answer("Отменено.")
        return

    data = await state.get_data()
    await state.clear()

    filename = f"q_{message.from_user.id}_{data['year']}_{abs(hash(data['event'])) % 100000}.{data['ext']}"
    path = IMAGES_DIR / filename

    try:
        file = await message.bot.get_file(data["file_id"])
        await message.bot.download_file(file.file_path, destination=path)
    except Exception as e:
        await message.answer(f"❌ Не удалось скачать картинку: {e}")
        return

    qid = add_question(
        image_path=str(path),
        year=data["year"],
        event=data["event"],
        keywords=data["keywords"],
        year_tolerance=data["year_tolerance"],
        added_by=message.from_user.id,
    )
    await message.answer(f"✅ Видение #{qid} вписано в анналы!")

# ---------- /list /del /stats ----------

@router.message(Command("list"))
async def cmd_list(message: Message):
    qs = get_all_questions()
    if not qs:
        await message.answer("Видений пока нет. Добавь через /add")
        return

    lines = [f"Всего видений: {len(qs)}\n"]
    for q in qs[:50]:
        kw = q["keywords"] or "—"
        lines.append(
            f"#{q['id']} — {q['year']} — {q['event']}\n"
            f"   🔑 {kw} | 🎯 ±{q['year_tolerance']}"
        )
    if len(qs) > 50:
        lines.append(f"\n...и ещё {len(qs) - 50}.")
    await message.answer("\n".join(lines))

@router.message(Command("del"))
async def cmd_del(message: Message):
    parts = (message.text or "").split()
    if len(parts) < 2 or not parts[1].isdigit():
        await message.answer("Использование: `/del <id>`")
        return
    qid = int(parts[1])
    if delete_question(qid):
        await message.answer(f"🗑 Видение #{qid} стёрто из анналов.")
    else:
        await message.answer(f"Видение #{qid} не найдено.")

@router.message(Command("stats"))
async def cmd_stats(message: Message):
    total_q = count_questions()
    top = get_top_users(5)
    text = f"📊 **Летопись игры**\n\nВидений в анналах: {total_q}\n\n🏆 **Сильнейшие странники:**\n"
    if not top:
        text += "Пока никто не играл."
    else:
        for i, (username, score, correct, total) in enumerate(top, 1):
            name = f"@{username}" if username else "без имени"
            text += f"{i}. {name} — {score} ({correct}/{total})\n"
    await message.answer(text)