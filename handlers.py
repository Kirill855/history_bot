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
SOLO_TIMERS: dict = {}


class SoloGame(StatesGroup):
    waiting_event = State()
    waiting_year = State()


# ---------- Команды ----------

@router.message(CommandStart())
async def cmd_start(message: Message):
    get_user(message.from_user.id, message.from_user.username or "")
    await message.answer(
        "🏛 Хронограф приветствует тебя, странник!\n\n"
        "Ты попал в машину времени. Я буду показывать тебе образы минувших эпох — "
        "а ты попробуй узнать, что произошло и когда.\n\n"
        "📜 Свиток команд:\n"
        "🎯 /play — одиночное путешествие во времени\n"
        "👥 /multiplayer — созвать соратников (до 5)\n"
        "🔗 /join КОД — присоединиться к походу\n"
        "🚪 /leave — покинуть отряд\n"
        "🛑 /stop — прервать путешествие\n"
        "📊 /score — твоя летопись\n\n"
        "⚔️ Правила:\n"
        "📝 Верное событие — 1 балл\n"
        "📅 Верный год — 1 балл\n"
        "🏆 Победитель — тот, кто наберёт больше всех баллов.\n"
        "При равенстве — дополнительный раунд.\n\n"
        "Да начнётся путешествие! 🕰"
    )


@router.message(Command("score"))
async def cmd_score(message: Message):
    u = get_user(message.from_user.id, message.from_user.username or "")
    accuracy = (u["correct"] / u["total"] * 100) if u["total"] else 0
    await message.answer(
        f"📜 Твоя летопись:\n\n"
        f"🏆 Слава: {u['score']} {plural_points(u['score'])}\n"
        f"⚔️ Побед: {u['correct']} из {u['total']} ({accuracy:.1f}%)\n\n"
        f"Да впишут твои деяния в анналы! 📖"
    )


@router.message(Command("play"))
async def cmd_play(message: Message, state: FSMContext):
    if message.from_user.id in USER_LOBBY:
        await message.answer("🏛 Ты в отряде странников. Покинь его через /leave.")
        return

    data = await state.get_data()
    if data.get("in_game"):
        await message.answer("🕰 Путешествие уже идёт. Отвечай или /stop для отмены.")
        return

    await state.set_state(SoloGame.waiting_event)
    await state.update_data(
        in_game=True,
        round_num=1,
        question_in_round=1,
        total_score=0,
        round_score=0,
        used_ids=[],
        current_qid=None,
        user_year=None,
        user_event=None,
    )
    await message.answer(
        f"🎯 Одиночное путешествие во времени\n\n"
        f"📜 Эпох: {ROUNDS_PER_GAME} раунда × {QUESTIONS_PER_ROUND} видений\n"
        f"🕰 Всего образов: {ROUNDS_PER_GAME * QUESTIONS_PER_ROUND}\n"
        f"⏱ На каждое видение — {SOLO_TIMEOUT} сек.\n\n"
        f"Да начнётся путь! 🏛"
    )
    await send_solo_question(message, state)


@router.message(Command("stop"))
async def cmd_stop(message: Message, state: FSMContext):
    data = await state.get_data()
    if not data.get("in_game"):
        await message.answer("🕰 Сейчас нет активного путешествия.")
        return
    task = SOLO_TIMERS.pop(message.from_user.id, None)
    if task and not task.done():
        task.cancel()
    await state.clear()
    await message.answer("🛑 Путешествие прервано. /play — начать заново.")


# ---------- Одиночная игра ----------

async def send_solo_question(message: Message, state: FSMContext):
    data = await state.get_data()
    used = set(data.get("used_ids", []))
    pool = [q for q in get_all_questions() if q["id"] not in used]
    if not pool:
        await message.answer("⚠️ Свитки с вопросами иссякли.")
        await state.clear()
        return

    q = random.choice(pool)
    used.add(q["id"])
    await state.update_data(
        current_qid=q["id"],
        used_ids=list(used),
        user_year=None,
        user_event=None,
        question_closed=False,
    )
    await state.set_state(SoloGame.waiting_event)

    try:
        await message.answer_photo(
            FSInputFile(q["image_path"]),
            caption=(
                f"🏛 Эпоха {data['round_num']}/{ROUNDS_PER_GAME} · "
                f"видение {data['question_in_round']}/{QUESTIONS_PER_ROUND}\n\n"
                f"📝 Шаг 1 из 2. Введи событие.\n"
                f"Например: полёт Гагарина в космос\n"
                f"⏱ {SOLO_TIMEOUT} сек."
            ),
        )
    except FileNotFoundError:
        await message.answer(f"⚠️ Свиток с видением #{q['id']} утерян.")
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
    if data.get("current_qid") != qid or not data.get("in_game") or data.get("question_closed"):
        return
    await state.update_data(question_closed=True)

    q = get_question(qid)
    if not q:
        await advance_solo(message, state, points=0)
        return

    event_text = data.get("user_event")
    year_val = data.get("user_year")
    year_ok = False
    event_ok = False
    points = 0

    keywords = [k for k in (q["keywords"] or "").split(",") if k.strip()]
    if q["event"]:
        keywords.append(q["event"])

    if event_text:
        event_ok = check_event(event_text, keywords)
        if event_ok:
            points += POINTS_EVENT

    if year_val:
        year_ok = check_year(year_val, q["year"], q["year_tolerance"])
        if year_ok:
            points += POINTS_YEAR

    if points > 0:
        add_result(message.from_user.id, True, points)
    else:
        add_result(message.from_user.id, False, 0)
    mark_answered(message.from_user.id, q["id"])

    lines = [
        "⏰ Время вышло!",
        f"📅 Год: {'✔' if year_ok else '✘'}",
        f"📝 Событие: {'✔' if event_ok else '✘'}",
        f"🏆 Итого: +{plural_points(points)}",
        "",
        "📜 Правильный ответ:",
        f"📅 {q['year']}",
        f"📝 {q['event']}",
    ]
    await message.answer("\n".join(lines))

    await state.update_data(user_year=None, user_event=None)
    await advance_solo(message, state, points=points)


@router.message(SoloGame.waiting_event)
async def handle_solo_event(message: Message, state: FSMContext):
    if message.from_user.id in USER_LOBBY:
        return
    data = await state.get_data()
    if not data.get("in_game"):
        return

    event_text = (message.text or "").strip()
    if len(event_text) < 2:
        await message.answer("🤔 Слишком короткий ответ. Введи событие.")
        return

    await state.update_data(user_event=event_text)
    await state.set_state(SoloGame.waiting_year)
    await message.answer(
        f"📝 Событие принято: {event_text}\n\n"
        f"📅 Шаг 2 из 2. Теперь введи год.\n"
        f"Например: 1961"
    )


@router.message(SoloGame.waiting_year)
async def handle_solo_year(message: Message, state: FSMContext):
    if message.from_user.id in USER_LOBBY:
        return
    data = await state.get_data()
    if not data.get("in_game"):
        return

    if data.get("question_closed"):
        return

    q = get_question(data.get("current_qid"))
    if not q:
        await state.clear()
        await message.answer("⚠️ Что-то пошло не так. /play — начать заново.")
        return

    text = (message.text or "").strip()
    year = parse_year(text)
    if year is None:
        await message.answer("🤔 Введи год числом (3–4 цифры), например 1961 или 453")
        return

    rest = text.replace(str(year), "").strip(" —-–:.,")
    if rest and rest.lower() not in ("г", "г.", "год", "году", "гг"):
        await message.answer("🤔 Введи только год, без лишних слов. Например: 1961")
        return

    task = SOLO_TIMERS.pop(message.from_user.id, None)
    if task and not task.done():
        task.cancel()

    await state.update_data(question_closed=True)

    event_text = data.get("user_event") or ""
    keywords = [k for k in (q["keywords"] or "").split(",") if k.strip()]
    if q["event"]:
        keywords.append(q["event"])

    year_ok = check_year(year, q["year"], q["year_tolerance"])
    event_ok = check_event(event_text, keywords)
    points = (POINTS_YEAR if year_ok else 0) + (POINTS_EVENT if event_ok else 0)

    add_result(message.from_user.id, points > 0, points)
    mark_answered(message.from_user.id, q["id"])

    answer_block = (
        f"📜 Правильный ответ:\n"
        f"📅 {q['year']}\n"
        f"📝 {q['event']}\n"
    )

    if year_ok and event_ok:
        await message.answer(f"{answer_block}\n🏆 Всё верно! +{plural_points(points)}")
    elif year_ok:
        await message.answer(f"{answer_block}\n🟡 Год верный (+{POINTS_YEAR}), событие — нет.")
    elif event_ok:
        await message.answer(f"{answer_block}\n🟡 Событие верное (+{POINTS_EVENT}), год — нет.")
    else:
        await message.answer(f"{answer_block}\n❌ Неверно. +0")

    await state.update_data(user_year=None, user_event=None)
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
        f"📦 Эпоха {round_num}/{ROUNDS_PER_GAME} завершена!\n\n"
        f"📜 Баллов за эпоху: {round_score}\n"
        f"🏆 Общая слава: {total_score}"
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
        f"🏆 Путешествие завершено!\n\n"
        f"📜 Итоговая слава: {total_score} {plural_points(total_score)}\n\n"
        f"Да впишут твои деяния в анналы истории! 📖\n\n"
        f"/play — новое путешествие."
    )
    await state.clear()