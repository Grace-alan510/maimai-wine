"""酒诡对局：对方和她比酒量，谁先醉到上限（吐了）谁输。纯逻辑，状态存在 state["game"]。

两种玩法（state["play_mode"]，默认酒诡模式）：
- 酒诡模式 cups：每回合 3 杯盲盖，只公开几杯烈酒，两人同时各选一杯；喝一杯抽一张卡。
- 轮盘模式 roulette：一排 4~6 杯，只公开几杯烈酒，从左到右喝；轮到谁，谁决定下一杯自己喝还是敬对方，
  自己喝到淡酒可以继续；每上一排酒各发两张卡。

卡：劝酒（指定对方喝哪杯）、双杯（让对方喝两杯）、养鱼（这杯假装喝了）、查验（偷看一杯）、
调包（一杯烈淡对换）、洗脸（醉度减酒量的六分之一）。

文字里用 {you} 指对方、{her} 指她：给模型看时是“对方/你”，给对方的面板看时是“你/她”。
对局玩法参考了“恶魔轮盘”“酒鬼女神”一类游戏的骨架，规则和文字是另写的。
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
STRONG_ABV = 20          # 度数达到这个算“烈”
MODES = {"off": "关闭", "roulette": "轮盘模式", "cups": "酒诡模式"}
CARDS = ("劝酒", "双杯", "养鱼", "查验", "调包", "洗脸")
CARD_WEIGHTS = (22, 18, 20, 22, 10, 8)     # 洗脸出得少，免得一局拖太长
HAND_MAX = {"cups": 3, "roulette": 4}
RACK_SIZES = (4, 5, 6)   # 轮盘模式一排几杯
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


MODEL = {"you": "对方", "her": "你"}
BOARD = {"you": "你", "her": "她"}
NOTHING = ([], [])


def play_mode(state):
    mode = state.get("play_mode")
    return mode if mode in MODES else "cups"


def other(who):
    return "her" if who == "you" else "you"


def is_strong(menu, cup):
    return cup["id"] in menu and menu[cup["id"]].abv >= STRONG_ABV


def _strong_count(game, menu):
    return sum(1 for c in game["cups"] if is_strong(menu, c))


def _pour(game, menu, rng, strong):
    """按分类比例倒一杯烈的或淡的；没有这一档返回 None。"""
    pool = _pool(menu)[1 if strong else 0]
    if not pool:
        return None
    mix = game.get("mix") or MIX
    cats = {}
    for item in pool:
        cats.setdefault(item.get("category", ""), []).append(item)
    names = list(cats)
    shares = [max(0, mix.get(c, MIX_OTHER)) for c in names]
    cat = rng.choices(names, weights=shares)[0] if any(shares) else rng.choice(names)
    return {"id": rng.choice(cats[cat])["id"], "you": False, "her": False}  # you/her：谁偷看过


def deal(game, menu, rng):
    """上一轮（3 杯）或一排（4~6 杯）盲盖。"""
    weak, strong = _pool(menu)
    if game["mode"] == "roulette":
        size = rng.choice(RACK_SIZES)
        n_strong = rng.randint(1, size - 1)
    else:
        size = 3
        counts, weights = zip(*STRONG_COUNT_WEIGHTS)
        n_strong = rng.choices(counts, weights=weights)[0]
    n_strong = 0 if not strong else size if not weak else n_strong
    cups = [_pour(game, menu, rng, i < n_strong) for i in range(size)]
    rng.shuffle(cups)
    game["cups"] = cups
    game["rack"] = {"strong": n_strong, "drunk": 0, "poured": 0}  # 公开的账：原有几杯烈、喝出几杯、倒掉几杯
    game["bind"] = {}                         # 酒诡模式：谁被劝喝哪一杯
    game["double"] = {"you": False, "her": False}  # 这个人接下来要喝两杯
    if game["mode"] == "cups":
        game["fish"] = {"you": False, "her": False}


def _deal_cards(game, who, n, rng, say):
    for _ in range(n):
        card = rng.choices(CARDS, weights=CARD_WEIGHTS)[0]
        if len(game["hand"][who]) >= HAND_MAX[game["mode"]]:
            say(f"{{{who}}}手牌满了，「{card}」作废。")
            continue
        game["hand"][who].append(card)
        say(f"{{{who}}}抽到一张「{card}」卡。")


def new_game(menu, rng=None, cap=CAP, her_cap=None, mix=None, mode="cups"):
    rng = rng or random
    game = {"mode": mode, "active": True, "round": 1, "cap": cap, "caps": {"you": cap, "her": her_cap or cap}, "mix": mix,
            "you": 0.0, "her": 0.0, "turn": "you", "hand": {"you": [], "her": []},
            "fish": {"you": False, "her": False}, "history": [], "notes": []}
    deal(game, menu, rng)
    if mode == "roulette":
        for who in ("you", "her"):
            _deal_cards(game, who, 2, rng, lambda _: None)
        game["turn"] = rng.choice(["you", "her"])  # 抽签定先手
        turn = _Turn(game, menu, rng)
        turn.say("抽签结果：{her}先手。" if game["turn"] == "her" else "抽签结果：{you}先手。")
        _her_turn(turn)
        game["opening"] = turn.done()[1]  # 她先手时已经喝下去的，交给插件结算
    return game


def missing_cups(game, menu):
    """桌上有没有被隐藏、删掉的酒（或者是旧版本留下的局）。"""
    return bool(game and game.get("active")) and ("mode" not in game or any(c["id"] not in menu for c in game["cups"]))


def refill(game, menu, rng=None):
    """桌上的酒被撤下时重新上；酒单里没有带度数的酒了、或是旧版本的局，就结束它。"""
    if "mode" not in game or not any(_pool(menu)):
        game["active"] = False
    else:
        deal(game, menu, rng or random)


class _Turn:
    """一次操作里发生的事：记下说明文字和喝过的酒。"""

    def __init__(self, game, menu, rng):
        self.game, self.menu, self.rng = game, menu, rng
        self.lines, self.ids = [], {"you": [], "her": []}
        self.before = list(game.get("notes", []))
        game["last"] = {"round": game["round"], "you": [], "her": []}

    def say(self, text):
        self.lines.append(text)

    def done(self):
        notes = [t.format(**BOARD) for t in self.lines]
        if not self.ids["you"] and not self.ids["her"]:  # 只出了牌：之前公布的（比如她劝了哪杯）还得看得到
            notes = self.before + notes
        self.game["notes"] = notes[-8:]
        self.game.setdefault("events", []).extend(t.format(**BOARD) for t in self.lines)
        return " ".join(t.format(**MODEL) for t in self.lines), (self.ids["you"], self.ids["her"]), not self.game["active"]

    def drink(self, who, index, label):
        """who 喝掉（或养鱼倒掉）第 index 杯的内容。返回 "fish" / "strong" / "weak"。不从桌上拿走。"""
        game, cup = self.game, self.game["cups"][index]
        row = {"cup": label, "id": cup["id"]}
        name = "一杯" if game["mode"] == "roulette" else f"{label}号杯"
        if game["fish"][who]:
            game["fish"][who] = False
            row["id"] = ""
            game["rack"]["poured"] += 1
            self.say(f"{{{who}}}养鱼了：{name}根本没喝，里面是什么谁也不知道。")
            result = "fish"
        else:
            item = self.menu[cup["id"]]
            game[who] += item.abv
            self.ids[who].append(item["id"])
            game["rack"]["drunk"] += is_strong(self.menu, cup)
            self.say(f"{{{who}}}喝了{name}：「{item['name']}」{item.abv:g}度，醉度 {game[who]:.0f}。")
            result = "strong" if is_strong(self.menu, cup) else "weak"
        game["last"][who].append(row)
        history = game["history"]
        if not history or history[-1]["round"] != game["round"]:
            history.append({"round": game["round"], "you": [], "her": []})
        history[-1][who].append(row)
        return result

    def check_over(self):
        game = self.game
        out = {w: game[w] >= caps(game)[w] for w in ("you", "her")}
        if not any(out.values()):
            return False
        game["active"] = False
        game["result"] = "tie" if all(out.values()) else ("her" if out["you"] else "you")
        self.say({"tie": "两人同时吐了，平局。", "her": "{you}醉到上限，吐了，{her}赢了这局。",
                  "you": "{her}醉到上限，吐了，{you}赢了这局。"}[game["result"]])
        return True


def _card(turn, who, card, cup):
    """打出一张卡。返回不能出的原因；出成了返回空串。"""
    game, menu, rng = turn.game, turn.menu, turn.rng
    foe, cups = other(who), game["cups"]
    if card not in game["hand"][who]:
        return f"手里没有「{card}」。手牌：{'、'.join(game['hand'][who]) or '无'}。"
    if card in {"查验", "调包", "劝酒"}:
        if card == "查验" and game["mode"] == "roulette" and not cup:
            cup = 1
        if not 1 <= cup <= len(cups):
            return f"「{card}」要指定杯号（1~{len(cups)}）。"
    if card == "洗脸":
        down = round(caps(game)[who] / 6)
        game[who] = max(0.0, game[who] - down)
        turn.say(f"{{{who}}}去洗了把脸，醉度降到 {game[who]:.0f}。")
    elif card == "查验":
        cups[cup - 1][who] = True
        item = menu[cups[cup - 1]["id"]]
        turn.say(f"{{{who}}}偷看了{cup}号杯：是「{item['name']}」，{item.abv:g}度。" if who == "you" else f"{{{who}}}偷偷查验了一杯。")
    elif card == "调包":
        was = is_strong(menu, cups[cup - 1])
        new = _pour(game, menu, rng, not was)
        if new is None:
            return "酒单里凑不出另一种酒，调不了包。"
        cups[cup - 1] = new
        game["rack"]["strong"] += -1 if was else 1
        turn.say(f"{{{who}}}把{cup}号杯调包了，烈的变淡、淡的变烈。")
    elif card == "养鱼" and game["mode"] == "roulette":  # 当场假装喝掉下一杯，回合还是出卡的人
        game["fish"][who] = True
        _take(turn, who, 0)
    elif card == "养鱼":
        if game["fish"][who]:
            return "已经准备养鱼了，下一杯就生效。"
        game["fish"][who] = True
        turn.say(f"{{{who}}}准备养鱼：下一杯假装喝掉。")
    elif card == "双杯":
        if game["double"][foe]:
            return "双杯已经生效了。"
        if game["mode"] == "cups" and game["double"][who]:
            return "这回合杯子不够了，两个人没法都喝两杯。"
        game["double"][foe] = True
        turn.say(f"{{{who}}}打出双杯，{{{foe}}}要喝两杯。")
    elif card == "劝酒":
        if game["mode"] == "cups":
            if foe in game["bind"]:
                return "已经劝过了。"
            if game["bind"].get(who) == cup:
                return f"{cup}号杯是你自己被劝着要喝的，换一杯。"
            game["bind"][foe] = cup
            turn.say(f"{{{who}}}劝酒：{cup}号杯归{{{foe}}}喝。")
        else:
            turn.say(f"{{{who}}}劝酒，点名让{{{foe}}}喝{cup}号杯。")
    else:
        return "没有这种卡。"
    game["hand"][who].remove(card)
    if card == "劝酒" and game["mode"] == "roulette":
        _serve(turn, who, cup - 1)
    return ""


# ---------- 轮盘模式 ----------

def _take(turn, who, index, alone=False):
    """轮盘：who 拿走第 index 杯喝掉。桌上空了就上新的一排。返回结果。"""
    game = turn.game
    result = turn.drink(who, index, index + 1)
    del game["cups"][index]
    over = turn.check_over()
    if alone and result == "weak" and not over:
        turn.say(f"淡酒，{{{who}}}继续。")
    if not over and not game["cups"]:
        game["round"] += 1
        deal_keep = dict(game["double"])
        deal(game, turn.menu, turn.rng)
        game["double"] = deal_keep
        turn.say(f"上了新的一排 {len(game['cups'])} 杯，其中 {game['rack']['strong']} 杯烈酒。")
        for w in ("you", "her"):
            _deal_cards(game, w, 2, turn.rng, turn.say)
    return result


def _serve(turn, who, index=0):
    """who 敬对方一杯（打过双杯就两杯），之后轮到对方。"""
    game, foe = turn.game, other(who)
    n = 2 if game["double"][foe] else 1
    game["double"][foe] = False
    turn.say(f"{{{who}}}把{'两杯' if n == 2 else '下一杯'}敬给了{{{foe}}}。")
    for i in range(n):
        if game["active"]:
            _take(turn, foe, min(index, len(game["cups"]) - 1) if i else index)
    game["turn"] = foe


def _self(turn, who):
    turn.say(f"{{{who}}}选择自己喝。")
    result = _take(turn, who, 0, alone=True)
    if result == "weak" and turn.game["active"]:
        turn.game["turn"] = who
    else:
        turn.game["turn"] = other(who)


def _her_turn(turn):
    """轮盘：她把自己的回合走完。只看公开的账和自己偷看过的杯子。"""
    game, menu, rng = turn.game, turn.menu, turn.rng
    while game["active"] and game["turn"] == "her":
        hand, cups = game["hand"]["her"], game["cups"]
        if "洗脸" in hand and game["her"] >= caps(game)["her"] * 0.4:
            _card(turn, "her", "洗脸", 0)
        if "查验" in hand and len(cups) > 1 and not cups[0]["her"]:
            _card(turn, "her", "查验", 1)
        if cups[0]["her"]:
            p = 1.0 if is_strong(menu, cups[0]) else 0.0
        else:
            p = max(0.0, min(1.0, (game["rack"]["strong"] - game["rack"]["drunk"]) / len(cups)))
        if "调包" in hand and cups[0]["her"] and p == 0 and rng.random() < 0.6:
            if not _card(turn, "her", "调包", 1):
                p = 1.0
        if "养鱼" in hand and 0.25 < p < 0.75:  # 拿不准就假装喝掉，回合还在手里
            _card(turn, "her", "养鱼", 0)
            continue
        if p >= 0.5:
            if "双杯" in hand and len(game["cups"]) > 1 and not game["double"]["you"]:
                _card(turn, "her", "双杯", 0)
            _serve(turn, "her")
        elif "劝酒" in hand and len(cups) > 1 and rng.random() < 0.25:
            _card(turn, "her", "劝酒", rng.randint(2, len(cups)))
        else:
            _self(turn, "her")


def act(game, menu, action, rng=None):
    """轮盘模式：对方选“自己喝”(self) 或“敬她”(serve)。返回 (说明, (对方喝的, 她喝的), 是否结束)。"""
    rng = rng or random
    if not game or not game.get("active"):
        return "现在没有进行中的酒诡对局，先开局。", NOTHING, False
    if game["mode"] != "roulette":
        return "这局是酒诡模式，回复杯号选酒。", NOTHING, False
    turn = _Turn(game, menu, rng)
    (_self if action == "self" else _serve)(turn, "you")
    _her_turn(turn)
    return turn.done()


# ---------- 酒诡模式 ----------

def _her_round(turn):
    """酒诡模式：新一轮摆好后她先出牌，对方看得见，能应对。"""
    game, menu, rng = turn.game, turn.menu, turn.rng
    hand = game["hand"]["her"]
    if "洗脸" in hand and game["her"] >= caps(game)["her"] * 0.4:
        _card(turn, "her", "洗脸", 0)
    if "查验" in hand:
        _card(turn, "her", "查验", rng.randint(1, 3))
    strong = [n for n, c in enumerate(game["cups"], 1) if c["her"] and is_strong(menu, c)]
    if "劝酒" in hand and (strong or rng.random() < 0.3):
        _card(turn, "her", "劝酒", strong[0] if strong else rng.randint(1, 3))
    if "双杯" in hand and game["her"] < caps(game)["her"] * 0.5 and rng.random() < 0.5:
        _card(turn, "her", "双杯", 0)


def choose(game, menu, picks, rng=None):
    """酒诡模式：对方选杯（picks 是杯号列表），她也选。返回 (说明, (对方喝的, 她喝的), 是否结束)。"""
    rng = rng or random
    if not game or not game.get("active"):
        return "现在没有进行中的酒诡对局，先开局。", NOTHING, False
    if game["mode"] != "cups":
        return "这局是轮盘模式，说“自己喝”或“敬她”。", NOTHING, False
    need, mine = 2 if game["double"]["you"] else 1, game["bind"].get("you")
    theirs = game["bind"].get("her")
    picks = [p for p in dict.fromkeys(picks) if p in (1, 2, 3)]
    if mine:  # 被劝的那杯一定得喝
        picks = [mine] + [p for p in picks if p != mine][:need - 1]
    if len(picks) != need:
        return f"这回合要选 {need} 个杯号（1/2/3）。", NOTHING, False
    if theirs in picks:
        return f"{theirs}号杯已经劝给她了，换一杯。", NOTHING, False
    turn = _Turn(game, menu, rng)
    cups = game["cups"]
    free = [c for c in (1, 2, 3) if c not in picks and c != theirs]
    known = {c: menu[cups[c - 1]["id"]].abv for c in free if cups[c - 1]["her"]}
    rng.shuffle(free)
    free.sort(key=lambda c: known.get(c, 12))
    hers = ([theirs] if theirs else []) + free
    hers = hers[:2 if game["double"]["her"] else 1]
    if "养鱼" in game["hand"]["her"] and not game["fish"]["her"]:
        risky = any(cups[c - 1]["her"] and is_strong(menu, cups[c - 1]) for c in hers)
        if risky or (game["her"] >= caps(game)["her"] * 0.5 and rng.random() < 0.6):
            _card(turn, "her", "养鱼", 0)
    drew = {"you": 0, "her": 0}
    for who, chosen in (("you", picks), ("her", hers)):
        for c in chosen:
            drew[who] += turn.drink(who, c - 1, c) != "fish"
    if not turn.check_over():
        for who, n in drew.items():
            _deal_cards(game, who, n, rng, turn.say)
        game["round"] += 1
        game["fish"] = {"you": False, "her": False}
        deal(game, menu, rng)
        turn.say(f"第 {game['round']} 回合开始，又上了 3 杯盲盖，其中 {game['rack']['strong']} 杯是烈酒。")
        _her_round(turn)
    return turn.done()


def play_card(game, menu, card, cup=0, rng=None):
    """对方出牌。返回 (说明, (对方喝的, 她喝的), 是否结束)。"""
    rng = rng or random
    if not game or not game.get("active"):
        return "现在没有进行中的酒诡对局，先开局。", NOTHING, False
    if game["mode"] == "roulette" and game["turn"] != "you":
        return "现在不是你的回合。", NOTHING, False
    last = game.get("last")
    turn = _Turn(game, menu, rng)
    why = _card(turn, "you", card, cup)
    if why:
        game["last"] = last
        return why, NOTHING, False
    if game["mode"] == "roulette":
        _her_turn(turn)
    if not turn.ids["you"] and not turn.ids["her"] and not game["last"]["you"] and not game["last"]["her"]:
        game["last"] = last  # 只出了牌没喝酒，面板继续显示上一次喝的
    return turn.done()


def rack_text(game):
    r = game["rack"]
    if game["mode"] != "roulette":
        return f"桌上 3 杯盲盖（1/2/3 号），其中 {r['strong']} 杯是烈酒"
    return (f"这排原有 {r['strong']} 杯烈酒，已喝出 {r['drunk']} 杯" + (f"，倒掉 {r['poured']} 杯不明" if r["poured"] else "")
            + f"；还剩 {len(game['cups'])} 杯，下一杯是 1 号")


def status(game, menu):
    if not game or not game.get("active"):
        return "现在没有进行中的酒诡对局。"
    if missing_cups(game, menu):
        return "桌上有酒从酒单里撤下了，点“状态”或在聊天里问一句会换一轮新的。"
    seen = "；".join(f"{n}号杯是「{menu[c['id']]['name']}」{menu[c['id']].abv:g}度"
                    for n, c in enumerate(game["cups"], 1) if c["you"])
    return (f"酒诡对局（{MODES[game['mode']]}）第 {game['round']} 回合：对方醉度 {game['you']:.0f}/{caps(game)['you']}，"
            f"你 {game['her']:.0f}/{caps(game)['her']}。{rack_text(game)}。"
            f"对方手牌：{'、'.join(game['hand']['you']) or '无'}；你手里有 {len(game['hand']['her'])} 张牌。"
            + (f"对方查验过：{seen}。" if seen else ""))
