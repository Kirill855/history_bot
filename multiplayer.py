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
    rows = [[InlineKeyboardButton(text="🚪 Покинуть отряд", callback_data=f"lobby_leave:{code}")]]
    if is_host:
        rows.insert(0, [InlineKeyboardButton(text="⚔️ Начать поход", callback_data=f"lobby_start:{code}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def lobby_text(lobby) -> str:
    players = "\n".join(
        f"• {name}{' 👑' if uid == lobby.host_id else ''}"
        for uid, name in lobby.players.items()
    )
    return (
        f"🏛 **Отряд странников** `{lobby.code}`\n\n"
        f"👥 Соратники ({len(lobby.players)}/{MAX_PLAYERS}):\n{players}\n\n"
        f"📜 Формат: {ROUNDS_PER_GAME} эпохи × {QUESTIONS_PER_ROUND} видений\n"
        f"🔗 Код для входа: `{lobby.code}`\n"
        f"Пригласи соратников: `/join {lobby.code}`"
    )

# ---------- Создание / вход ----------

@router.message(Command("multiplayer"))
async def cmd_multiplayer(message: Message):
    if message.from_user.id in USER_LOBBY:
        await message.answer("🏛 Ты уже в отряде. Покинь его: /leave")
        return
    name = message.from_user.first_name or message.from_user.username or "Странник"
    lobby = create_lobby(message.from_user.id, name)
    await message.answer(lobby_text(lobby), reply_markup=lobby_keyboard(lobby.code, True))

@router.message(Command("join"))
async def cmd_join(message: Message):
    parts = (message.text or "").split()
    if len(parts) < 2:
        await message.answer("📜 Использование: `/join КОД`")
        return
    code = parts[1].upper()
    lobby = get_lobby(code)
    if not lobby:
        await message.answer("⚠️ Отряд с таким кодом не найден.")
        return
    if lobby.started:
        await message.answer("⚔️ Поход уже начался, вход закрыт.")
        return
    if message.from_user.id in USER_LOBBY:
        await message.answer("🏛 Ты уже в другом отряде. /leave")
        return

    name = message.from_user.first_name or message.from_user.username or "Странник"
    if not lobby.add_player(message.from_user.id, name):
        await message.answer(f"⚠️ Отряд заполнен (макс. {MAX_PLAYERS}).")
        return
    USER_LOBBY[message.from_user.id] = code

    await message.answer(f"✅ Ты присоединился к отряду `{code}`")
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
        await message.answer("🏛 Ты не в отряде.")
        return
    lobby = get_lobby(code)
    leave_lobby(message.from_user.id)
    await message.answer(f"🚪 Ты покинул отряд `{code}`.")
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
        await callback.answer("Отряд не найден", show_alert=True)
        return
    if callback.from_user.id != lobby.host_id:
        await callback.answer("Только вождь может начать поход", show_alert=True)
        return
    if lobby.started:
        await callback.answer("Поход уже идёт", show_alert=True)
        return

    lobby.started = True
    lobby.round_num = 1
    lobby.question_in_round = 1
    lobby.total_asked = 0

    await callback.answer("В путь!")
    for uid in lobby.players:
        try:
            await callback.bot.send_message(
                uid,
                f"⚔️ **Поход начался!**\n\n"
                f"📜 {ROUNDS_PER_GAME} эпохи × {QUESTIONS_PER_ROUND} видений\n"
                f"⏱ На каждое видение — {QUESTION_TIMEOUT} сек.\n"
                f"🏆 Победитель — больше всех баллов."
            )
        except Exception:
            pass
    await send_question(callback.bot, lobby)

@router.callback_query(F.data.startswith("lobby_leave:"))
async def cb_leave(callback: CallbackQuery):
    code = callback.data.split(":", 1)[1]
    lobby = get_lobby(code)
    if not lobby:
        await callback.answer("Отряд не найден")
        return
    leave_lobby(callback.from_user.id)
    await callback.answer("Покинул отряд")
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
                await bot.send_message(uid, "⚠️ Свитки с вопросами иссякли. Завершаем поход.")
            except Exception:
                pass
        await finish_game(bot, lobby)
        return

    if lobby.is_tiebreak:
        header = f"⚖️ **Дополнительный раунд** · видение {lobby.question_in_round}/{QUESTIONS_PER_ROUND}"
    else:
        header = (
            f"🏛 **Эпоха {lobby.round_num}/{ROUNDS_PER_GAME}** · "
            f"видение {lobby.question_in_round}/{QUESTIONS_PER_ROUND}"
        )

    for uid in lobby.players:
        lobby.stage[uid] = "year"
        try:
            await bot.send_photo(
                uid,
                FSInputFile(q["image_path"]),
                caption=(
                    f"{header}\n\n"
                    f"📅 **Шаг 1 из 2.** Введи год события.\n"
                    f"Например: `1961`\n"
                    f"⏱ {QUESTION_TIMEOUT} сек."
                ),
            )
        except FileNotFoundError:
            await bot.send_message(uid, f"⚠️ Свиток с видением #{q['id']} утерян.")

    lobby.start_timer(timeout_round(bot, lobby))

# ---------- Таймаут ----------

async def timeout_round(bot, lobby):
    try:
        await asyncio.sleep(QUESTION_TIMEOUT)
    except asyncio.CancelledError:
        return

    if lobby.question_closed:
        return

    not_answered = [uid for uid in lobby.players if uid not in lobby.answers_event]
    for uid in not_answered:
        try:
            if uid in lobby.answers_year:
                await bot.send_message(
                    uid,
                    "⏰ **Время вышло!** Событие не введено — засчитывается только год."
                )
            else:
                await bot.send_message(uid, "⏰ **Время вышло!** 0 баллов за это видение.")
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

    uid = message.from_user.id
    stage = lobby.stage.get(uid, "year")
    text = message.text or ""

    if stage == "year":
        year = parse_year(text)
        if year is None:
            await message.answer("🤔 Не вижу год. Введи число, например `1961`")
            return

        rest = text.replace(str(year), "").strip(" —-–:.,")
        if len(rest) >= 3:
            lobby.answers_year[uid] = str(year)
            lobby.answers_event[uid] = rest
            lobby.stage[uid] = "done"
            await message.answer("✅ Ответ принят (год и событие). Ждём соратников...")
            if lobby.all_answered():
                lobby.cancel_timer()
                await score_question(message.bot, lobby)
            return

        lobby.answers_year[uid] = str(year)
        lobby.stage[uid] = "event"
        await message.answer(
            f"📅 Год принят: **{year}**\n\n"
            f"📝 **Шаг 2 из 2.** Теперь введи событие.\n"
            f"Например: `полёт Гагарина в космос`"
        )
        return

    if stage == "event":
        if uid in lobby.answers_event:
            await message.answer("📜 Ты уже дал ответ. Ждём соратников.")
            return
        lobby.answers_event[uid] = text
        lobby.stage[uid] = "done"
        await message.answer("✅ Ответ принят. Ждём соратников...")
        if lobby.all_answered():
            lobby.cancel_timer()
            await score_question(message.bot, lobby)
        return

    if stage == "done":
        await message.answer("📜 Ты уже дал ответ. Ждём соратников.")
        return

    await message.answer("🤔 Что-то пошло не так. Жди следующий вопрос.")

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
    for uid in lobby.players:
        year_text = lobby.answers_year.get(uid)
        event_text = lobby.answers_event.get(uid, "")

        year_ok = False
        if year_text:
            y = parse_year(year_text)
            year_ok = y is not None and check_year(y, q["year"], q["year_tolerance"])

        event_ok = check_event(event_text, keywords) if event_text else False
        pts = (POINTS_YEAR if year_ok else 0) + (POINTS_EVENT if event_ok else 0)
        lobby.scores[uid] += pts
        lobby.round_scores[uid] += pts
        results[uid] = (year_ok, event_ok, pts)

    await send_correct_answer(bot, lobby, q, results)

    lines = [f"🏁 **Видение {lobby.question_in_round}/{QUESTIONS_PER_ROUND} завершено**\n"]
    for uid, name in lobby.players.items():
        y, e, pts = results[uid]
        if uid in lobby.answers_year or uid in lobby.answers_event:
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
        "📜 **Правильный ответ:**",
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
                text=f"⚔️ Эпоха {lobby.round_num}/{ROUNDS_PER_GAME}",
                callback_data=f"lobby_round:{lobby.code}"
            )],
        ])
        try:
            await bot.send_message(lobby.host_id, "📜 Готов к следующей эпохе?", reply_markup=kb)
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
        await callback.answer("Отряд не найден")
        return
    if callback.from_user.id != lobby.host_id:
        await callback.answer("Только вождь", show_alert=True)
        return
    await callback.answer("В путь!")
    await send_question(callback.bot, lobby)

async def start_tiebreak(bot, lobby, leaders):
    lobby.is_tiebreak = True
    lobby.round_num += 1
    lobby.question_in_round = 1
    lobby.round_scores = {uid: 0 for uid in lobby.players}

    names = ", ".join(lobby.players[uid] for uid in leaders)
    text = (
        f"⚖️ **Равная слава!** Лидеры: {names}\n"
        f"📊 Баллы: {lobby.scores[leaders[0]]}\n\n"
        f"📜 Назначается дополнительный раунд — {QUESTIONS_PER_ROUND} видений.\n"
        f"Победитель определится в честном поединке!"
    )
    for uid in lobby.players:
        try:
            await bot.send_message(uid, text)
        except Exception:
            pass
    await send_question(bot, lobby)

async def send_round_summary(bot, lobby):
    prefix = (
        "⚖️ **Дополнительный раунд**"
        if lobby.is_tiebreak
        else f"📦 **Эпоха {lobby.round_num}/{ROUNDS_PER_GAME} завершена!**"
    )
    lines = [f"{prefix}\n"]
    lines.append("📜 Баллы за эпоху:")
    for uid, name in sorted(lobby.players.items(), key=lambda x: -lobby.round_scores[x[0]]):
        lines.append(f"• {name}: +{lobby.round_scores[uid]}")
    lines.append("\n🏆 Общая слава:")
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
    tb_note = " (с дополнительным раундом)" if lobby.is_tiebreak else ""
    lines = [f"🏆 **Поход завершён!**{tb_note}\n", "📜 **Летопись похода:**"]
    for i, (uid, name) in enumerate(ranking, 1):
        medal = "🥇" if i == 1 else "🥈" if i == 2 else "🥉" if i == 3 else f"{i}."
        lines.append(f"{medal} {name} — {lobby.scores[uid]} {plural_points(lobby.scores[uid])}")
    lines.append(f"\n👑 **Победитель: {winner_name}**\n")
    lines.append("Да впишут его имя в анналы истории! 📖")

    text = "\n".join(lines)
    for uid in list(lobby.players):
        try:
            await bot.send_message(uid, text)
        except Exception:
            pass
    delete_lobby(lobby.code)