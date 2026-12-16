import asyncio
import random
from aiogram import Router, F
from aiogram.types import Message, FSInputFile
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

from db import (
    get_user, add_result, get_all_questions, get_question, mark_answered
)
from game import check_year, check_event, parse_year, plural_points
from lobby import USER_LOBBY, ROUNDS_PER_GAME, QUESTIONS_PER_ROUND, QUESTION_TIMEOUT

router = Router()

POINTS_YEAR = 1
POINTS_EVENT = 1

SOLO_TIMEOUT = QUESTION_TIMEOUT
SOLO_TIMERS: dict = {}   # user_id -> asyncio.Task

class SoloGame(StatesGroup):
    waiting_answer = State()

# ---------- Команды ----------

@router.message(CommandStart())
async def cmd_start(message: Message):
    get_user(message.from_user.id, message.from_user.username or "")
    await message.answer(
        "🏛 Бот исторической игры\n\n"
        "🎯 /play — одиночная игра (3 раунда × 5 вопросов)\n"
        "👥 /multiplayer — создать лобби (до 5 игроков)\n"
        "🔗 /join КОД — войти в лобби\n"
        "🚪 /leave — выйти из лобби\n"
        "🛑 /stop — остановить одиночную игру\n\n"
        "📊 /score — твой счёт\n\n"
        "За год — 1 балл, за событие — 1 балл.\n"
        "Победитель — больше всех баллов. При ничьей — тай-брейк."
    )

@router.message(Command("score"))
async def cmd_score(message: Message):
    u = get_user(message.from_user.id, message.from_user.username or "")
    accuracy = (u["correct"] / u["total"] * 100) if u["total"] else 0
    await message.answer(
        f"📊 Твой счёт: **{u['score']}** {plural_points(u['score'])}\n"
        f"Правильных: {u['correct']} из {u['total']} ({accuracy:.1f}%)"
    )

@router.message(Command("play"))
async def cmd_play(message: Message, state: FSMContext):
    if message.from_user.id in USER_LOBBY:
        await message.answer("Ты в мультиплеер-лобби. Выйди через /leave.")
        return

    data = await state.get_data()
    if data.get("in_game"):
        await message.answer("Игра уже идёт. Отвечай или /stop для отмены.")
        return

    await state.set_state(SoloGame.waiting_answer)
    await state.update_data(
        in_game=True,
        round_num=1,
        question_in_round=1,
        total_score=0,
        round_score=0,
        used_ids=[],
        current_qid=None,
    )
    await message.answer(
        f"🎯 Одиночная игра: {ROUNDS_PER_GAME} раунда × {QUESTIONS_PER_ROUND} вопросов\n"
        f"Всего картинок: {ROUNDS_PER_GAME * QUESTIONS_PER_ROUND}\n"
        f"⏱ На вопрос — {SOLO_TIMEOUT} сек."
    )
    await send_solo_question(message, state)

@router.message(Command("stop"))
async def cmd_stop(message: Message, state: FSMContext):
    data = await state.get_data()
    if not data.get("in_game"):
        await message.answer("Сейчас нет активной игры.")
        return
    task = SOLO_TIMERS.pop(message.from_user.id, None)
    if task and not task.done():
        task.cancel()
    await state.clear()
    await message.answer("Игра остановлена. /play — начать заново.")

# ---------- Одиночная игра ----------

async def send_solo_question(message: Message, state: FSMContext):
    data = await state.get_data()
    used = set(data.get("used_ids", []))
    pool = [q for q in get_all_questions() if q["id"] not in used]
    if not pool:
        await message.answer("⚠️ Вопросы в базе закончились.")
        await state.clear()
        return

    q = random.choice(pool)
    used.add(q["id"])
    await state.update_data(current_qid=q["id"], used_ids=list(used))

    try:
        await message.answer_photo(
            FSInputFile(q["image_path"]),
            caption=(
                f"Раунд {data['round_num']}/{ROUNDS_PER_GAME} · "
                f"вопрос {data['question_in_round']}/{QUESTIONS_PER_ROUND}\n"
                f"📸 Напиши **год** и **событие**.\n"
                f"Например: `1961 — полёт Гагарина`\n"
                f"⏱ {SOLO_TIMEOUT} сек."
            ),
        )
    except FileNotFoundError:
        await message.answer(f"Картинка вопроса #{q['id']} не найдена.")
        await state.clear()
        return

    old = SOLO_TIMERS.pop(message.from_user.id, None)
    if old and not old.done():
        old.cancel()
    SOLO_TIMERS[message.from_user.id] = asyncio.create_task(
        solo_timeout(message, state, q["id"])
    )

async def solo_timeout(message: Message, state: FSMContext, qid: int):
    try:
        await asyncio.sleep(SOLO_TIMEOUT)
    except asyncio.CancelledError:
        return

    data = await state.get_data()
    if data.get("current_qid") != qid or not data.get("in_game"):
        return

    q = get_question(qid)
    if q:
        await message.answer(
            f"⏰ Время вышло! 0 баллов.\n\n"
            f"✅ Правильный ответ:\n"
            f"📅 **{q['year']}**\n"
            f"📝 {q['event']}"
        )
    await advance_solo(message, state, points=0)

@router.message(SoloGame.waiting_answer)
async def handle_answer(message: Message, state: FSMContext):
    if message.from_user.id in USER_LOBBY:
        return
    data = await state.get_data()
    if not data.get("in_game"):
        return

    q = get_question(data.get("current_qid"))
    if not q:
        await state.clear()
        await message.answer("Ошибка. Нажми /play")
        return

    text = message.text or ""
    user_year = parse_year(text)
    if user_year is None:
        await message.answer("Не вижу год 🤔 Формат: `1961 — полёт Гагарина`")
        return

    # отменяем таймер
    task = SOLO_TIMERS.pop(message.from_user.id, None)
    if task and not task.done():
        task.cancel()

    keywords = [k for k in (q["keywords"] or "").split(",") if k.strip()]
    if q["event"]:
        keywords.append(q["event"])

    year_ok = check_year(user_year, q["year"], q["year_tolerance"])
    event_ok = check_event(text, keywords)
    points = (POINTS_YEAR if year_ok else 0) + (POINTS_EVENT if event_ok else 0)

    add_result(message.from_user.id, points > 0, points)
    mark_answered(message.from_user.id, q["id"])

    answer_block = (
        f"✅ Правильный ответ:\n"
        f"📅 **{q['year']}**\n"
        f"📝 {q['event']}\n"
    )

    if year_ok and event_ok:
        await message.answer(f"{answer_block}\n🎉 Всё верно! +{plural_points(points)}")
    elif year_ok:
        await message.answer(f"{answer_block}\n🟡 Год верный (+{POINTS_YEAR}), событие — нет.")
    elif event_ok:
        await message.answer(f"{answer_block}\n🟡 Событие верное (+{POINTS_EVENT}), год — нет.")
    else:
        await message.answer(f"{answer_block}\n❌ Неверно. +0")

    await advance_solo(message, state, points)

async def advance_solo(message: Message, state: FSMContext, points: int):
    data = await state.get_data()
    if not data.get("in_game"):
        return

    total_score = data.get("total_score", 0) + points
    round_score = data.get("round_score", 0) + points
    question_in_round = data["question_in_round"]
    round_num = data["round_num"]

    await state.update_data(total_score=total_score, round_score=round_score)

    if question_in_round < QUESTIONS_PER_ROUND:
        await state.update_data(question_in_round=question_in_round + 1)
        await send_solo_question(message, state)
        return

    await message.answer(
        f"📦 Раунд {round_num}/{ROUNDS_PER_GAME} завершён!\n"
        f"Баллов за раунд: {round_score}\n"
        f"Общий счёт: {total_score}"
    )

    if round_num < ROUNDS_PER_GAME:
        await state.update_data(
            round_num=round_num + 1,
            question_in_round=1,
            round_score=0,
        )
        await send_solo_question(message, state)
        return

    await message.answer(
        f"🏆 Игра завершена!\n"
        f"Итоговый счёт: **{total_score}** {plural_points(total_score)}\n\n"
        f"/play — новая игра."
    )
    await state.clear()