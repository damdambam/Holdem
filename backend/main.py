from itertools import combinations
from pathlib import Path
from secrets import SystemRandom, token_urlsafe
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

app = FastAPI()

INDEX_FILE = Path(__file__).resolve().parent.parent / "frontend" / "index.html"
STARTING_BALANCE = 1_000_000
BET_UNIT = 10_000
STREETS = ("프리플랍", "플랍", "턴", "리버")
HAND_NAMES = (
    "하이 카드", "원 페어", "투 페어", "트리플", "스트레이트",
    "플러시", "풀하우스", "포카드", "스트레이트 플러시",
)

games = {}
random = SystemRandom()


class StartInput(BaseModel):
    big_blind: int = Field(strict=True, ge=BET_UNIT, multiple_of=BET_UNIT)


class ActionInput(BaseModel):
    action: Literal["check", "call", "raise", "fold"]
    amount: int = Field(default=0, strict=True, ge=0)


def rank_five(cards):
    ranks = sorted((rank for rank, suit in cards), reverse=True)
    groups = sorted(
        ((ranks.count(rank), rank) for rank in set(ranks)), reverse=True
    )
    flush = len({suit for rank, suit in cards}) == 1

    straight_high = 0
    if ranks == [14, 5, 4, 3, 2]:
        straight_high = 5
    elif len(groups) == 5 and ranks[0] - ranks[-1] == 4:
        straight_high = ranks[0]

    if flush and straight_high:
        return (8, straight_high)
    if groups[0][0] == 4:
        return (7, groups[0][1], groups[1][1])
    if groups[0][0] == 3 and groups[1][0] == 2:
        return (6, groups[0][1], groups[1][1])
    if flush:
        return (5, *ranks)
    if straight_high:
        return (4, straight_high)
    if groups[0][0] == 3:
        return (3, *(rank for count, rank in groups))
    if groups[0][0] == 2 and groups[1][0] == 2:
        return (2, *(rank for count, rank in groups))
    if groups[0][0] == 2:
        return (1, *(rank for count, rank in groups))
    return (0, *ranks)


def best_hand(cards):
    return max(rank_five(hand) for hand in combinations(cards, 5))


def deal_community(game, count):
    game["deck"].pop()  # 번 카드
    for _ in range(count):
        game["board"].append(game["deck"].pop())


def showdown(game):
    player = best_hand(game["player"] + game["board"])
    dealer = best_hand(game["dealer"] + game["board"])
    pot = game["pot"]

    if player > dealer:
        game["balance"] += pot
        outcome = "플레이어 승리"
    elif player < dealer:
        outcome = "딜러 승리"
    else:
        game["balance"] += pot // 2
        outcome = "무승부"

    game["message"] = (
        f"{outcome} · 내 패 {HAND_NAMES[player[0]]} · "
        f"딜러 패 {HAND_NAMES[dealer[0]]} · 팟 ₩{pot:,}"
    )
    game["pot"] = 0
    game["finished"] = True
    game["show_dealer"] = True


def advance(game):
    game["to_call"] = 0

    # 올인으로 더 베팅할 수 없으면 남은 카드를 공개한다.
    while game["street"] < 3:
        game["street"] += 1
        deal_community(game, 3 if game["street"] == 1 else 1)
        if game["balance"] > 0:
            return

    showdown(game)


def card_text(card):
    rank, suit = card
    face = {11: "J", 12: "Q", 13: "K", 14: "A"}
    return f"{face.get(rank, rank)}{suit}"


def public_state(game):
    return {
        "balance": game["balance"],
        "pot": game["pot"],
        "street": STREETS[game["street"]],
        "position": "스몰 블라인드" if game["player_button"] else "빅 블라인드",
        "player": [card_text(card) for card in game["player"]],
        "dealer": (
            [card_text(card) for card in game["dealer"]]
            if game["show_dealer"] else ["🂠", "🂠"]
        ),
        "board": [card_text(card) for card in game["board"]],
        "to_call": game["to_call"],
        "big_blind": game["big_blind"],
        "finished": game["finished"],
        "message": game["message"],
    }


@app.get("/")
async def home():
    return FileResponse(INDEX_FILE, media_type="text/html")


@app.post("/api/start")
async def start(data: StartInput, request: Request, response: Response):
    game_id = request.cookies.get("holdem_game")
    previous = games.get(game_id)

    if previous and not previous["finished"]:
        return public_state(previous)

    balance = previous["balance"] if previous else STARTING_BALANCE
    big_blind = data.big_blind

    if big_blind > balance:
        raise HTTPException(400, "빅 블라인드가 남은 잔액보다 커요.")

    small_blind = big_blind // 2
    player_button = not previous["player_button"] if previous else True

    deck = [(rank, suit) for rank in range(2, 15) for suit in "♠♥♦♣"]
    random.shuffle(deck)
    player = [deck.pop()]
    dealer = [deck.pop()]
    player.append(deck.pop())
    dealer.append(deck.pop())

    # 딜러가 스몰 블라인드이면 프리플랍에서 먼저 콜한다.
    player_paid = small_blind if player_button else big_blind
    dealer_paid = big_blind

    game = {
        "deck": deck,
        "player": player,
        "dealer": dealer,
        "board": [],
        "balance": balance - player_paid,
        "pot": player_paid + dealer_paid,
        "big_blind": big_blind,
        "to_call": dealer_paid - player_paid,
        "street": 0,
        "player_button": player_button,
        "finished": False,
        "show_dealer": False,
        "message": "",
    }

    if game["balance"] == 0:
        advance(game)

    if previous is None:
        game_id = token_urlsafe(24)
        response.set_cookie("holdem_game", game_id, httponly=True, samesite="lax")

    games[game_id] = game
    return public_state(game)


@app.post("/api/action")
async def act(data: ActionInput, request: Request):
    game = games.get(request.cookies.get("holdem_game"))
    if not game or game["finished"]:
        raise HTTPException(400, "진행 중인 판이 없어요.")

    to_call = game["to_call"]

    if data.action == "fold":
        game["finished"] = True
        game["pot"] = 0
        game["message"] = "폴드했어요. 딜러가 팟을 가져갔어요."
        return public_state(game)

    if data.action == "check":
        if to_call:
            raise HTTPException(400, "체크하려면 먼저 상대 베팅을 맞춰야 해요.")
    elif data.action == "call":
        if not to_call:
            raise HTTPException(400, "콜할 금액이 없어요. 체크할 수 있어요.")
        game["balance"] -= to_call
        game["pot"] += to_call
    else:
        extra = data.amount
        payment = to_call + extra
        if extra < game["big_blind"] or extra % BET_UNIT:
            raise HTTPException(
                400, "추가 베팅은 빅 블라인드 이상이고 1만 원 단위여야 해요."
            )
        if payment > game["balance"]:
            raise HTTPException(400, "콜 금액과 추가 베팅의 합이 잔액을 초과해요.")

        game["balance"] -= payment
        game["pot"] += payment + extra  # 딜러도 추가 베팅 금액을 콜한다.

    advance(game)
    return public_state(game)