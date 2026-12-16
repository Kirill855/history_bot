import asyncio

from aiogram import Router, F
from aiogram.types import (
    Message, FSInputFile, InlineKeyboardMarkup,
    InlineKeyboardButton, CallbackQuery
)
from aiogram.filters import Command

from lobby import (
    create_lobby, get_lobby, delete_lobby, leave_lobby,
    USER_LOBBY, LOBBIES, MAX_PLAYERS,
    ROUNDS_PER_GAME, QUESTIONS_PER_ROUND, QUESTION_TIMEOUT
)
from db import get_question, add_result
from game import check_year, check_event, parse_year, plural_points
from handlers import POINTS_YEAR, POINTS_EVENT

router = Router()

# ---------- Вспомогательные ----------

def lobby_keyboard(code: str, is_host: bool) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text="🚪 Выйти", callback_data=f"lobby_leave:{code}")]]
    if is_host:
        rows.insert(0, [InlineKeyboardButton(text="▶️ Старт", callback_data=f"lobby_start:{code}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def lobby_text(lobby) -> str:
    players = "\n".join(
        f"• {name}{' 👑' if uid == lobby.host_id else ''}"
        for uid, name in lobby.players.items()
    )
    return (
        f"🎮 Лобби `{lobby.code}`\n\n"
        f"Игроки ({len(lobby.players)}/{MAX_PLAYERS}):\n{players}\n\n"
        f"Формат: {ROUNDS_PER_GAME} раунда × {QUESTIONS_PER_ROUND} вопросов\n"
        f"Код для входа: `{lobby.code}`\n"
        f"Пригласи друзей: `/join {lobby.code}`"
    )

# ---------- Создание / вход ----------

@router.message(Command("multiplayer"))
async def cmd_multiplayer(message: Message):
    if message.from_user.id in USER_LOBBY:
        await message.answer("Ты уже в лобби. Выйди: /leave")
        return
    name = message.from_user.first_name or message.from_user.username or "Игрок"
    lobby = create_lobby(message.from_user.id, name)
    await message.answer(lobby_text(lobby), reply_markup=lobby_keyboard(lobby.code, True))

@router.message(Command("join"))
async def cmd_join(message: Message):
    parts = (message.text or "").split()
    if len(parts) < 2:
        await message.answer("Использование: `/join КОД`")
        return
    code = parts[1].upper()
    lobby = get_lobby(code)
    if not lobby:
        await message.answer("Лобби не найдено.")
        return
    if lobby.started:
        await message.answer("Игра уже идёт.")
        return
    if message.from_user.id in USER_LOBBY:
        await message.answer("Ты уже в другом лобби. /leave")
        return

    name = message.from_user.first_name or message.from_user.username or "Игрок"
    if not lobby.add_player(message.from_user.id, name):
        await message.answer(f"Лобби заполнено (макс. {MAX_PLAYERS}).")
        return
    USER_LOBBY[message.from_user.id] = code

    await message.answer(f"✅ Ты вошёл в лобби `{code}`")
    for uid in lobby.players:
        try:
            await message.bot.send_message(
                uid,
                lobby_text(lobby),
                reply_markup=lobby_keyboard(code, uid == lobby.host_id),
            )
        except Exception:
            pass

@router.message(Command("leave"))
async def cmd_leave(message: Message):
    code = USER_LOBBY.get(message.from_user.id)
    if not code:
        await message.answer("Ты не в лобби.")
        return
    lobby = get_lobby(code)
    leave_lobby(message.from_user.id)
    await message.answer(f"Ты вышел из лобби `{code}`.")
    if lobby and lobby.code in LOBBIES:
        for uid in list(lobby.players):
            try:
                await message.bot.send_message(
                    uid,
                    lobby_text(lobby),
                    reply_markup=lobby_keyboard(lobby.code, uid == lobby.host_id),
                )
            except Exception:
                pass

# ---------- Inline-кнопки лобби ----------

@router.callback_query(F.data.startswith("lobby_start:"))
async def cb_start(callback: CallbackQuery):
    code = callback.data.split(":", 1)[1]
    lobby = get_lobby(code)
    if not lobby:
        await callback.answer("Лобби не найдено", show_alert=True)
        return
    if callback.from_user.id != lobby.host_id:
        await callback.answer("Только хост", show_alert=True)
        return
    if lobby.started:
        await callback.answer("Уже идёт", show_alert=True)
        return

    lobby.started = True
    lobby.round_num = 1
    lobby.question_in_round = 1
    lobby.total_asked = 0

    await callback.answer("Старт!")
    for uid in lobby.players:
        try:
            await callback.bot.send_message(
                uid,
                f"🎮 Игра началась!\n"
                f"{ROUNDS_PER_GAME} раунда × {QUESTIONS_PER_ROUND} вопросов\n"
                f"⏱ На вопрос — {QUESTION_TIMEOUT} сек.\n"
                f"Победитель — больше всех баллов."
            )
        except Exception:
            pass
    await send_question(callback.bot, lobby)

@router.callback_query(F.data.startswith("lobby_leave:"))
async def cb_leave(callback: CallbackQuery):
    code = callback.data.split(":", 1)[1]
    lobby = get_lobby(code)
    if not lobby:
        await callback.answer("Лобби не найдено")
        return
    leave_lobby(callback.from_user.id)
    await callback.answer("Вышел")
    if code in LOBBIES:
        for uid in list(lobby.players):
            try:
                await callback.bot.send_message(
                    uid,
                    lobby_text(lobby),
                    reply_markup=lobby_keyboard(code, uid == lobby.host_id),
                )
            except Exception:
                pass

# ---------- Отправка вопроса ----------

async def send_question(bot, lobby):
    q = lobby.pick_question()
    if not q:
        for uid in lobby.players:
            try:
                await bot.send_message(uid, "⚠️ Вопросы в базе закончились. Завершаем.")
            except Exception:
                pass
        await finish_game(bot, lobby)
        return

    if lobby.is_tiebreak:
        header = f"⚖️ Тай-брейк · вопрос {lobby.question_in_round}/{QUESTIONS_PER_ROUND}"
    else:
        header = (
            f"🎮 Раунд {lobby.round_num}/{ROUNDS_PER_GAME} · "
            f"вопрос {lobby.question_in_round}/{QUESTIONS_PER_ROUND}"
        )

    for uid in lobby.players:
        try:
            await bot.send_photo(
                uid,
                FSInputFile(q["image_path"]),
                caption=(
                    f"{header}\n"
                    f"📸 Напиши **год** и **событие**.\n"
                    f"Например: `1961 — полёт Гагарина`\n"
                    f"⏱ {QUESTION_TIMEOUT} сек."
                ),
            )
        except FileNotFoundError:
            await bot.send_message(uid, f"Картинка вопроса #{q['id']} не найдена.")

    lobby.start_timer(timeout_round(bot, lobby))

# ---------- Таймаут ----------

async def timeout_round(bot, lobby):
    try:
        await asyncio.sleep(QUESTION_TIMEOUT)
    except asyncio.CancelledError:
        return

    if lobby.question_closed:
        return

    not_answered = [uid for uid in lobby.players if uid not in lobby.answers]
    for uid in not_answered:
        try:
            await bot.send_message(uid, "⏰ Время вышло! 0 баллов за этот вопрос.")
        except Exception:
            pass

    await score_question(bot, lobby)

# ---------- Приём ответов ----------

@router.message(F.text & ~F.text.startswith("/"))
async def handle_lobby_answer(message: Message):
    code = USER_LOBBY.get(message.from_user.id)
    if not code:
        return
    lobby = get_lobby(code)
    if not lobby or not lobby.started:
        return
    if lobby.question_closed:
        return
    if message.from_user.id in lobby.answers:
        await message.answer("Ты уже ответил. Ждём остальных.")
        return

    user_year = parse_year(message.text or "")
    if user_year is None:
        await message.answer("Не вижу год 🤔 Формат: `1961 — полёт Гагарина`")
        return

    lobby.answers[message.from_user.id] = message.text
    await message.answer("✅ Ответ принят. Ждём остальных...")

    if lobby.all_answered():
        lobby.cancel_timer()
        await score_question(message.bot, lobby)

# ---------- Подсчёт вопроса ----------

async def score_question(bot, lobby):
    if lobby.question_closed:
        return
    lobby.question_closed = True
    lobby.cancel_timer()

    q = get_question(lobby.current_qid)
    if not q:
        return

    keywords = [k for k in (q["keywords"] or "").split(",") if k.strip()]
    if q["event"]:
        keywords.append(q["event"])

    results = {}
    for uid, text in lobby.answers.items():
        y = parse_year(text)
        year_ok = y is not None and check_year(y, q["year"], q["year_tolerance"])
        event_ok = check_event(text, keywords)
        pts = (POINTS_YEAR if year_ok else 0) + (POINTS_EVENT if event_ok else 0)
        lobby.scores[uid] += pts
        lobby.round_scores[uid] += pts
        results[uid] = (year_ok, event_ok, pts)

    for uid in lobby.players:
        if uid not in results:
            results[uid] = (False, False, 0)

    # правильный ответ
    await send_correct_answer(bot, lobby, q, results)

    # сводка по вопросу
    lines = [f"🏁 Вопрос {lobby.question_in_round}/{QUESTIONS_PER_ROUND} завершён\n"]
    for uid, name in lobby.players.items():
        y, e, pts = results[uid]
        if uid in lobby.answers:
            lines.append(
                f"{name} — год:{'✔' if y else '✘'} событие:{'✔' if e else '✘'} (+{pts})"
            )
        else:
            lines.append(f"{name} — не ответил (0)")

    summary = "\n".join(lines)
    for uid in lobby.players:
        try:
            await bot.send_message(uid, summary)
        except Exception:
            pass

    # в общую статистику
    for uid, (y, e, pts) in results.items():
        add_result(uid, pts > 0, pts)

    lobby.question_in_round += 1
    lobby.total_asked += 1

    if lobby.question_in_round <= QUESTIONS_PER_ROUND:
        await send_question(bot, lobby)
        return

    await after_round_finished(bot, lobby)

async def send_correct_answer(bot, lobby, q, results):
    year_winners = [lobby.players[uid] for uid, (y, e, p) in results.items() if y]
    event_winners = [lobby.players[uid] for uid, (y, e, p) in results.items() if e]

    lines = [
        "✅ Правильный ответ:",
        f"📅 **{q['year']}**",
        f"📝 {q['event']}",
        "",
    ]
    if year_winners:
        lines.append(f"🎯 Год угадали: {', '.join(year_winners)}")
    else:
        lines.append("🎯 Год не угадал никто")

    if event_winners:
        lines.append(f"🎯 Событие угадали: {', '.join(event_winners)}")
    else:
        lines.append("🎯 Событие не угадал никто")

    text = "\n".join(lines)
    for uid in lobby.players:
        try:
            await bot.send_message(uid, text)
        except Exception:
            pass

# ---------- Завершение раунда / тай-брейк / игры ----------

async def after_round_finished(bot, lobby):
    leaders = lobby.leaders()

    if lobby.is_tiebreak:
        if len(leaders) == 1:
            await finish_game(bot, lobby)
            return
        await send_round_summary(bot, lobby)
        await start_tiebreak(bot, lobby, leaders)
        return

    await send_round_summary(bot, lobby)

    if lobby.round_num < ROUNDS_PER_GAME:
        lobby.round_num += 1
        lobby.question_in_round = 1
        for uid in lobby.players:
            lobby.round_scores[uid] = 0
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(
                text=f"▶️ Раунд {lobby.round_num}/{ROUNDS_PER_GAME}",
                callback_data=f"lobby_round:{lobby.code}"
            )],
        ])
        try:
            await bot.send_message(lobby.host_id, "Готов к следующему раунду?", reply_markup=kb)
        except Exception:
            pass
        return

    if len(leaders) > 1:
        await start_tiebreak(bot, lobby, leaders)
        return
    await finish_game(bot, lobby)

@router.callback_query(F.data.startswith("lobby_round:"))
async def cb_next_round(callback: CallbackQuery):
    code = callback.data.split(":", 1)[1]
    lobby = get_lobby(code)
    if not lobby:
        await callback.answer("Лобби не найдено")
        return
    if callback.from_user.id != lobby.host_id:
        await callback.answer("Только хост", show_alert=True)
        return
    await callback.answer("Поехали!")
    await send_question(callback.bot, lobby)

async def start_tiebreak(bot, lobby, leaders):
    lobby.is_tiebreak = True
    lobby.round_num += 1
    lobby.question_in_round = 1
    lobby.round_scores = {uid: 0 for uid in lobby.players}

    names = ", ".join(lobby.players[uid] for uid in leaders)
    text = (
        f"⚖️ Ничья! Лидеры: {names}\n"
        f"📊 Баллы: {lobby.scores[leaders[0]]}\n\n"
        f"Запускаем тай-брейк — {QUESTIONS_PER_ROUND} вопросов."
    )
    for uid in lobby.players:
        try:
            await bot.send_message(uid, text)
        except Exception:
            pass
    await send_question(bot, lobby)

async def send_round_summary(bot, lobby):
    prefix = "⚖️ Тай-брейк" if lobby.is_tiebreak else f"📦 Раунд {lobby.round_num}/{ROUNDS_PER_GAME}"
    lines = [f"{prefix} завершён!\n"]
    lines.append("Баллы за раунд:")
    for uid, name in sorted(lobby.players.items(), key=lambda x: -lobby.round_scores[x[0]]):
        lines.append(f"• {name}: +{lobby.round_scores[uid]}")
    lines.append("\n📊 Общий счёт:")
    for uid, name in sorted(lobby.players.items(), key=lambda x: -lobby.scores[x[0]]):
        lines.append(f"• {name}: {lobby.scores[uid]}")
    text = "\n".join(lines)
    for uid in lobby.players:
        try:
            await bot.send_message(uid, text)
        except Exception:
            pass

async def finish_game(bot, lobby):
    ranking = sorted(lobby.players.items(), key=lambda x: -lobby.scores[x[0]])
    if not ranking:
        delete_lobby(lobby.code)
        return

    winner_id, winner_name = ranking[0]
    tb_note = " (с тай-брейком)" if lobby.is_tiebreak else ""
    lines = [f"🏆 Игра завершена!{tb_note}\n", "📊 Итоговый рейтинг:"]
    for i, (uid, name) in enumerate(ranking, 1):
        medal = "🥇" if i == 1 else "🥈" if i == 2 else "🥉" if i == 3 else f"{i}."
        lines.append(f"{medal} {name} — {lobby.scores[uid]} {plural_points(lobby.scores[uid])}")
    lines.append(f"\n🎉 Победитель: **{winner_name}**!")

    text = "\n".join(lines)
    for uid in list(lobby.players):
        try:
            await bot.send_message(uid, text)
        except Exception:
            pass
    delete_lobby(lobby.code)