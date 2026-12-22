"""酒诡对局：对方和她轮流盲盖喝酒，谁先醉到上限（吐了）谁输。纯逻辑，状态存在 state["game"]。

借鉴自“酒鬼女神”一类卡牌酒局的玩法骨架，规则、卡名、文字都是原创简化版：
- 每回合 3 杯盲盖（有几杯烈的会告诉你，但不告诉你是哪几杯），两人各选一杯喝；
- 喝下去按度数加醉度，到上限就吐、判输；两人同回合都吐算平局；
- 每喝一杯抽一张酒诡卡：查验（偷看一杯的度数）、双杯（本回合多喝一杯）、冷静（醉度 -15）。
"""
from __future__ import annotations

import random

from . import logic

CAP = 150                # 默认酒量（醉度上限），页面上可改
MIX = {"酒馆常备": 80, "七宗罪特调": 15, "怪药水": 5}   # 各类酒出现的默认比例，页面上可改
MIX_OTHER = 5            # 自己新建分类的默认比例
GROW_STEP = 10           # 打完一局酒量 +10，最多涨到默认的两倍
IDLE_DAYS = 3            # 超过几天没打局开始回落
DECAY_PER_DAY = 10       # 回落速度
HAND_MAX = 3
CARDS = ("查验", "双杯", "冷静")
CARD_WEIGHTS = (70, 20, 10)
CALM = 15
STRONG_ABV = 20          # 度数达到这个算“烈”
STRONG_COUNT_WEIGHTS = ((1, 45), (2, 45), (0, 5), (3, 5))   # 三杯里有几杯烈


def _pool(menu):
    weak = [i for i in menu.values() if 0 < i.abv < STRONG_ABV]
    strong = [i for i in menu.values() if i.abv >= STRONG_ABV]
    return weak, strong


def capacity(state):
    """页面上设的酒量和成长开关。"""
    c = state.get("capacity") or {}
    return int(c.get("base") or CAP), bool(c.get("grow"))


def mix_of(state, menu):
    """酒单里每个带度数的分类现在的出现比例。"""
    saved = state.get("mix") or {}
    cats = dict.fromkeys(i.get("category", "") for i in menu.values() if i.abv > 0)
    return {c: int(saved.get(c, MIX.get(c, MIX_OTHER))) for c in cats}


def bonus(tol, now_ts):
    """练出来的那部分酒量，太久不喝会回落到 0。"""
    if not tol:
        return 0
    idle = (now_ts - tol["t"]) / 86400 - IDLE_DAYS
    return max(0, round(tol["v"] - max(0.0, idle) * DECAY_PER_DAY))


def caps_for(state, now_ts):
    """(对方的酒量, 她的酒量)。"""
    base, grow = capacity(state)
    if not grow:
        return base, base
    return tuple(base + min(base, bonus(state.get(k), now_ts)) for k in ("tol", "her_tol"))


def grow_after_game(state, now_ts):
    base, grow = capacity(state)
    if grow:
        for k in ("tol", "her_tol"):
            state[k] = {"v": min(base, bonus(state.get(k), now_ts) + GROW_STEP), "t": now_ts}


def caps(game):
    return game.get("caps") or {"you": game["cap"], "her": game["cap"]}


def deal(game, menu, rng):
    """发一轮 3 杯盲盖。"""
    weak, strong = _pool(menu)
    counts, weights = zip(*STRONG_COUNT_WEIGHTS)
    n_strong = rng.choices(counts, weights=weights)[0] if strong else 0
    if not weak:
        n_strong = 3
    mix = game.get("mix") or MIX

    def pour(pool):  # 先按比例抽分类，再在分类里随便挑一种
        cats = {}
        for item in pool:
            cats.setdefault(item.get("category", ""), []).append(item)
        shares = [max(0, mix.get(c, MIX_OTHER)) for c in cats]
        names = list(cats)
        cat = rng.choices(names, weights=shares)[0] if any(shares) else rng.choice(names)
        return rng.choice(cats[cat])["id"]

    cups = [pour(strong) for _ in range(n_strong)] + [pour(weak) for _ in range(3 - n_strong)]
    rng.shuffle(cups)
    game["cups"] = cups
    game["seen"] = []          # 对方这一轮查验过的杯号（1~3）
    game["her_seen"] = []
    game["double"] = {"you": False, "her": False}


def new_game(menu, rng=None, cap=CAP, her_cap=None, mix=None):
    rng = rng or random
    game = {"active": True, "round": 1, "cap": cap, "caps": {"you": cap, "her": her_cap or cap}, "mix": mix, "you": 0.0, "her": 0.0,
            "hand": {"you": [], "her": []}, "history": []}
    deal(game, menu, rng)
    return game


def _strong_count(game, menu):
    return sum(1 for c in game["cups"] if c in menu and menu[c].abv >= STRONG_ABV)


def missing_cups(game, menu):
    """桌上有没有被隐藏、删掉的酒。"""
    return bool(game and game.get("active")) and any(c not in menu for c in game["cups"])


def refill(game, menu, rng=None):
    """桌上的酒被撤下时重新发这一轮；酒单里没有带度数的酒了就结束这局。"""
    if not any(_pool(menu)):
        game["active"] = False
    else:
        deal(game, menu, rng or random)


def status(game, menu):
    if not game or not game.get("active"):
        return "现在没有进行中的酒诡对局。"
    if missing_cups(game, menu):
        return "桌上有酒从酒单里撤下了，点“状态”或在聊天里问一句会换一轮新的。"
    cups = game["cups"]
    seen = "；".join(f"{n}号杯是「{menu[cups[n - 1]]["name"]}」{menu[cups[n - 1]].abv:g}度" for n in game["seen"])
    return (f"酒诡对局第 {game['round']} 回合：对方醉度 {game['you']:.0f}/{caps(game)['you']}，你 {game['her']:.0f}/{caps(game)['her']}。"
            f"桌上 3 杯盲盖（1/2/3 号），其中 {_strong_count(game, menu)} 杯是烈酒（≥{STRONG_ABV}度）。"
            f"对方手牌：{'、'.join(game['hand']['you']) or '无'}；你的手牌：{'、'.join(game['hand']['her']) or '无'}。"
            + (f"对方已查验：{seen}。" if seen else ""))


def _draw(game, who, item, rng, lines):
    card = rng.choices(CARDS, weights=CARD_WEIGHTS)[0]
    hand = game["hand"][who]
    name = "对方" if who == "you" else "你"
    if len(hand) >= HAND_MAX:
        lines.append(f"{name}抽到「{card}」，但手牌满了，作废。")
        return ""
    hand.append(card)
    lines.append(f"{name}抽到一张「{card}」卡。")
    return card


def play_card(game, menu, card, cup=0, rng=None):
    """对方出牌。返回说明文字。"""
    if not game or not game.get("active"):
        return "现在没有进行中的酒诡对局，先开局。"
    if card not in game["hand"]["you"]:
        return f"对方手里没有「{card}」，别说出了牌。手牌：{'、'.join(game['hand']['you']) or '无'}。"
    if card == "查验":
        if cup not in (1, 2, 3):
            return "查验要指定一杯（1/2/3 号）。"
        game["hand"]["you"].remove(card)
        if cup not in game["seen"]:
            game["seen"].append(cup)
        it = menu[game["cups"][cup - 1]]
        return f"对方查验了{cup}号杯：是「{it["name"]}」，{it.abv:g}度。"
    if card == "冷静":
        game["hand"]["you"].remove(card)
        game["you"] = max(0.0, game["you"] - CALM)
        return f"对方打出「冷静」，醉度降到 {game['you']:.0f}。"
    if card == "双杯":
        game["hand"]["you"].remove(card)
        game["double"]["you"] = True
        return "对方打出「双杯」：这回合可以多喝一杯（选杯时给两个杯号）。"
    return "没有这种卡。"


def _her_cards(game, menu, rng, lines):
    """她的出牌：醉得厉害就冷静，清醒时爱赌双杯，有查验就偷看。"""
    hand = game["hand"]["her"]
    if "冷静" in hand and game["her"] >= caps(game)["her"] * 0.6:
        hand.remove("冷静")
        game["her"] = max(0.0, game["her"] - CALM)
        lines.append(f"你打出「冷静」，醉度降到 {game['her']:.0f}。")
    if "查验" in hand:
        hand.remove("查验")
        game["her_seen"] = [rng.randint(1, 3)]
        lines.append("你偷偷查验了一杯。")
    if "双杯" in hand and game["her"] < caps(game)["her"] * 0.3:
        hand.remove("双杯")
        game["double"]["her"] = True
        lines.append("你打出「双杯」，准备多喝一杯。")


def _her_pick(game, menu, free, rng, n):
    cups = game["cups"]
    known = {c: menu[cups[c - 1]].abv for c in game["her_seen"] if c in free}
    if known:
        order = sorted(free, key=lambda c: known.get(c, 10))
    else:
        order = list(free)
        rng.shuffle(order)
    return order[:n]


def choose(game, menu, picks, rng=None):
    """对方选杯（picks 是杯号列表），她也选；返回 (说明文字, 本回合涉及的酒 id 列表 (you, her), 是否结束)。"""
    rng = rng or random
    if not game or not game.get("active"):
        return "现在没有进行中的酒诡对局，先开局。", ([], []), False
    n_you = 2 if game["double"]["you"] else 1
    picks = [p for p in dict.fromkeys(picks) if p in (1, 2, 3)]
    if len(picks) != n_you:
        return f"这回合要选 {n_you} 个不同的杯号（1/2/3）。", ([], []), False
    lines = []
    _her_cards(game, menu, rng, lines)
    free = [c for c in (1, 2, 3) if c not in picks]
    n_her = min(2 if game["double"]["her"] else 1, len(free))
    her_picks = _her_pick(game, menu, free, rng, n_her)
    drunk = {"you": [], "her": []}
    last = {"round": game["round"], "you": [], "her": []}  # 给游戏面板看的开杯记录
    for who, chosen in (("you", picks), ("her", her_picks)):
        for c in chosen:
            it = menu[game["cups"][c - 1]]
            game[who] += it.abv
            drunk[who].append(it["id"])
            name = "对方" if who == "you" else "你"
            lines.append(f"{name}喝了{c}号杯：「{it["name"]}」{it.abv:g}度，醉度 {game[who]:.0f}。")
            last[who].append({"cup": c, "id": it["id"], "card": _draw(game, who, it, rng, lines)})
    game["last"] = last
    game.setdefault("history", []).append(last)
    out_you, out_her = game["you"] >= caps(game)["you"], game["her"] >= caps(game)["her"]
    over = out_you or out_her
    if over:
        if out_you and out_her:
            result = "两人同时吐了，平局。"
        elif out_you:
            result = "对方醉到上限，吐了，你赢了这局。"
        else:
            result = "你醉到上限，吐了，对方赢了这局。"
        lines.append(result)
        game["active"] = False
        game["result"] = "tie" if (out_you and out_her) else ("her" if out_you else "you")
    else:
        game["round"] += 1
        deal(game, menu, rng)
        lines.append(f"第 {game['round']} 回合开始，又上了 3 杯盲盖，其中 {_strong_count(game, menu)} 杯是烈酒。")
    return " ".join(lines), (drunk["you"], drunk["her"]), over
