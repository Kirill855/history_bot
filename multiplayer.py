import asyncio
import logging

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

logger = logging.getLogger(__name__)
router = Router()


def in_active_lobby(message: Message) -> bool:
    code = USER_LOBBY.get(message.from_user.id)
    if not code:
        return False
    lobby = get_lobby(code)
    return bool(lobby and lobby.started and not lobby.question_closed)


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
        f"🏛 Отряд странников {lobby.code}\n\n"
        f"👥 Соратники ({len(lobby.players)}/{MAX_PLAYERS}):\n{players}\n\n"
        f"📜 Формат: {ROUNDS_PER_GAME} эпохи × {QUESTIONS_PER_ROUND} видений\n"
        f"🔗 Код для входа: {lobby.code}\n"
        f"Пригласи соратников: /join {lobby.code}"
    )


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
        await message.answer("📜 Использование: /join КОД")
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

    await message.answer(f"✅ Ты присоединился к отряду {code}")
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
    await message.answer(f"🚪 Ты покинул отряд {code}.")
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
                f"⚔️ Поход начался!\n\n"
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


async def send_question(bot, lobby):
    try:
        q = lobby.pick_question()
    except Exception as e:
        logger.exception(f"pick_question error: {e}")
        q = None

    if not q:
        logger.warning(f"Lobby {lobby.code}: no questions left")
        for uid in lobby.players:
            try:
                await bot.send_message(uid, "⚠️ Свитки с вопросами иссякли. Завершаем поход.")
            except Exception:
                pass
        await finish_game(bot, lobby)
        return

    if lobby.is_tiebreak:
        header = f"⚖️ Дополнительный раунд · видение {lobby.question_in_round}/{QUESTIONS_PER_ROUND}"
    else:
        header = (
            f"🏛 Эпоха {lobby.round_num}/{ROUNDS_PER_GAME} · "
            f"видение {lobby.question_in_round}/{QUESTIONS_PER_ROUND}"
        )

    sent_any = False
    for uid in lobby.players:
        lobby.stage[uid] = "event"
        try:
            await bot.send_photo(
                uid,
                FSInputFile(q["image_path"]),
                caption=(
                    f"{header}\n\n"
                    f"📝 Шаг 1 из 2. Введи событие.\n"
                    f"Например: полёт Гагарина в космос\n"
                    f"⏱ {QUESTION_TIMEOUT} сек."
                ),
            )
            sent_any = True
        except FileNotFoundError:
            logger.error(f"Image not found: {q['image_path']}")
            try:
                await bot.send_message(uid, f"⚠️ Свиток с видением #{q['id']} утерян.")
            except Exception:
                pass
        except Exception as e:
            logger.exception(f"send_photo error for {uid}: {e}")

    if not sent_any:
        logger.error(f"Lobby {lobby.code}: failed to send question to any player")
        return

    lobby.start_timer(timeout_round(bot, lobby))


async def timeout_round(bot, lobby):
    logger.info(f"timeout_round start for lobby {lobby.code}")
    try:
        await asyncio.sleep(QUESTION_TIMEOUT)
    except asyncio.CancelledError:
        logger.info(f"timeout_round cancelled for lobby {lobby.code}")
        return

    if lobby.question_closed:
        logger.info(f"timeout_round: already closed for lobby {lobby.code}")
        return

    lobby.question_closed = True
    logger.info(f"timeout_round: closing question for lobby {lobby.code}")

    not_answered = [uid for uid in lobby.players if uid not in lobby.answers_year]
    for uid in not_answered:
        try:
            if uid in lobby.answers_event:
                await bot.send_message(
                    uid,
                    "⏰ Время вышло! Год не введён — проверяется введённое событие."
                )
            else:
                await bot.send_message(uid, "⏰ Время вышло! 0 баллов за это видение.")
        except Exception:
            pass

    await score_question(bot, lobby, already_closed=True)


async def score_question(bot, lobby, already_closed: bool = False):
    logger.info(f"score_question start for lobby {lobby.code}, closed={lobby.question_closed}")
    if not already_closed:
        if lobby.question_closed:
            logger.info(f"score_question: already closed, skipping")
            return
        lobby.question_closed = True

    lobby.cancel_timer()

    q = get_question(lobby.current_qid)
    if not q:
        logger.error(f"score_question: question not found for qid={lobby.current_qid}")
        await advance_lobby_question(bot, lobby)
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
        try:
            add_result(uid, pts > 0, pts)
        except Exception as e:
            logger.exception(f"add_result error: {e}")
        results[uid] = (year_ok, event_ok, pts)

    try:
        await send_correct_answer(bot, lobby, q, results)
    except Exception as e:
        logger.exception(f"send_correct_answer error: {e}")

    lines = [f"🏁 Видение {lobby.question_in_round}/{QUESTIONS_PER_ROUND} завершено\n"]
    for uid, name in lobby.players.items():
        y, e, pts = results[uid]
        if uid in lobby.answers_year or uid in lobby.answers_event:
            lines.append(
                f"{name} — событие:{'✔' if e else '✘'} год:{'✔' if y else '✘'} (+{pts})"
            )
        else:
            lines.append(f"{name} — не ответил (0)")

    summary = "\n".join(lines)
    for uid in lobby.players:
        try:
            await bot.send_message(uid, summary)
        except Exception:
            pass

    await advance_lobby_question(bot, lobby)


async def advance_lobby_question(bot, lobby):
    logger.info(f"advance_lobby_question for lobby {lobby.code}")
    lobby.question_in_round += 1
    lobby.total_asked += 1

    if lobby.question_in_round <= QUESTIONS_PER_ROUND:
        logger.info(f"advance_lobby_question: sending next question {lobby.question_in_round}")
        await send_question(bot, lobby)
        return

    logger.info(f"advance_lobby_question: round finished, calling after_round_finished")
    await after_round_finished(bot, lobby)


async def send_correct_answer(bot, lobby, q, results):
    year_winners = [lobby.players[uid] for uid, (y, e, p) in results.items() if y]
    event_winners = [lobby.players[uid] for uid, (y, e, p) in results.items() if e]

    lines = [
        "📜 Правильный ответ:",
        f"📅 {q['year']}",
        f"📝 {q['event']}",
        "",
    ]
    if event_winners:
        lines.append(f"🎯 Событие угадали: {', '.join(event_winners)}")
    else:
        lines.append("🎯 Событие не угадал никто")

    if year_winners:
        lines.append(f"🎯 Год угадали: {', '.join(year_winners)}")
    else:
        lines.append("🎯 Год не угадал никто")

    text = "\n".join(lines)
    for uid in lobby.players:
        try:
            await bot.send_message(uid, text)
        except Exception:
            pass


async def after_round_finished(bot, lobby):
    logger.info(f"after_round_finished for lobby {lobby.code}")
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
        f"⚖️ Равная слава! Лидеры: {names}\n"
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
        "⚖️ Дополнительный раунд"
        if lobby.is_tiebreak
        else f"📦 Эпоха {lobby.round_num}/{ROUNDS_PER_GAME} завершена!"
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
    logger.info(f"finish_game for lobby {lobby.code}")
    ranking = sorted(lobby.players.items(), key=lambda x: -lobby.scores[x[0]])
    if not ranking:
        delete_lobby(lobby.code)
        return

    winner_id, winner_name = ranking[0]
    tb_note = " (с дополнительным раундом)" if lobby.is_tiebreak else ""
    lines = [f"🏆 Поход завершён!{tb_note}\n", "📜 Летопись похода:"]
    for i, (uid, name) in enumerate(ranking, 1):
        medal = "🥇" if i == 1 else "🥈" if i == 2 else "🥉" if i == 3 else f"{i}."
        lines.append(f"{medal} {name} — {lobby.scores[uid]} {plural_points(lobby.scores[uid])}")
    lines.append(f"\n👑 Победитель: {winner_name}\n")
    lines.append("Да впишут его имя в анналы истории! 📖")

    text = "\n".join(lines)
    for uid in list(lobby.players):
        try:
            await bot.send_message(uid, text)
        except Exception:
            pass
    delete_lobby(lobby.code)


@router.message(F.text & ~F.text.startswith("/"), in_active_lobby)
async def handle_lobby_answer(message: Message):
    code = USER_LOBBY.get(message.from_user.id)
    if not code:
        return
    lobby = get_lobby(code)
    if not lobby or not lobby.started or lobby.question_closed:
        return

    uid = message.from_user.id
    stage = lobby.stage.get(uid, "event")
    text = message.text or ""

    if stage == "event":
        if len(text.strip()) < 2:
            await message.answer("🤔 Слишком короткий ответ. Введи событие.")
            return
        lobby.answers_event[uid] = text.strip()
        lobby.stage[uid] = "year"
        await message.answer(
            f"📝 Событие принято: {text.strip()}\n\n"
            f"📅 Шаг 2 из 2. Теперь введи год.\n"
            f"Например: 1961"
        )
        return

    if stage == "year":
        year = parse_year(text)
        if year is None:
            await message.answer("🤔 Введи год числом (3–4 цифры), например 1961 или 453")
            return
        rest = text.replace(str(year), "").strip(" —-–:.,")
        if rest and rest.lower() not in ("г", "г.", "год", "году", "гг"):
            await message.answer("🤔 Введи только год, без лишних слов. Например: 1961")
            return
        lobby.answers_year[uid] = str(year)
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
