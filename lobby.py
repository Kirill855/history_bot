import asyncio
import random
import string
from dataclasses import dataclass, field
from typing import Optional

from db import get_all_questions

MAX_PLAYERS = 5
ROUNDS_PER_GAME = 3
QUESTIONS_PER_ROUND = 5
QUESTION_TIMEOUT = 45


def make_code() -> str:
    return "".join(random.choices(string.ascii_uppercase + string.digits, k=4))


@dataclass
class Lobby:
    code: str
    host_id: int
    players: dict = field(default_factory=dict)
    started: bool = False

    current_qid: Optional[int] = None
    answers_year: dict = field(default_factory=dict)
    answers_event: dict = field(default_factory=dict)
    stage: dict = field(default_factory=dict)
    question_closed: bool = False

    scores: dict = field(default_factory=dict)
    round_scores: dict = field(default_factory=dict)

    round_num: int = 0
    question_in_round: int = 0
    total_asked: int = 0
    used_questions: set = field(default_factory=set)

    is_tiebreak: bool = False
    timer_task: Optional[asyncio.Task] = None

    def add_player(self, user_id: int, name: str) -> bool:
        if self.started:
            return False
        if user_id in self.players:
            return True
        if len(self.players) >= MAX_PLAYERS:
            return False
        self.players[user_id] = name
        self.scores.setdefault(user_id, 0)
        self.round_scores.setdefault(user_id, 0)
        return True

    def remove_player(self, user_id: int):
        self.players.pop(user_id, None)
        self.scores.pop(user_id, None)
        self.round_scores.pop(user_id, None)
        self.answers_year.pop(user_id, None)
        self.answers_event.pop(user_id, None)
        self.stage.pop(user_id, None)

    def all_answered(self) -> bool:
        return len(self.answers_year) >= len(self.players)

    def pick_question(self):
        pool = [q for q in get_all_questions() if q["id"] not in self.used_questions]
        if not pool:
            return None
        q = random.choice(pool)
        self.current_qid = q["id"]
        self.used_questions.add(q["id"])
        self.answers_year.clear()
        self.answers_event.clear()
        self.stage.clear()
        self.question_closed = False
        return q

    def leaders(self) -> list:
        if not self.scores:
            return []
        max_score = max(self.scores.values())
        return [uid for uid, s in self.scores.items() if s == max_score]

    def cancel_timer(self):
        if self.timer_task and not self.timer_task.done():
            self.timer_task.cancel()
        self.timer_task = None

    def start_timer(self, coro):
        self.cancel_timer()
        self.timer_task = asyncio.create_task(coro)


LOBBIES: dict = {}
USER_LOBBY: dict = {}


def create_lobby(host_id: int, host_name: str) -> Lobby:
    code = make_code()
    while code in LOBBIES:
        code = make_code()
    lobby = Lobby(code=code, host_id=host_id)
    lobby.add_player(host_id, host_name)
    LOBBIES[code] = lobby
    USER_LOBBY[host_id] = code
    return lobby


def get_lobby(code: str) -> Optional[Lobby]:
    return LOBBIES.get(code)


def delete_lobby(code: str):
    lobby = LOBBIES.pop(code, None)
    if lobby:
        lobby.cancel_timer()
        for uid in lobby.players:
            USER_LOBBY.pop(uid, None)


def leave_lobby(user_id: int):
    code = USER_LOBBY.get(user_id)
    if not code:
        return
    lobby = LOBBIES.get(code)
    if not lobby:
        USER_LOBBY.pop(user_id, None)
        return
    lobby.cancel_timer()
    lobby.remove_player(user_id)
    USER_LOBBY.pop(user_id, None)
    if not lobby.players:
        delete_lobby(code)
    elif user_id == lobby.host_id:
        lobby.host_id = next(iter(lobby.players))