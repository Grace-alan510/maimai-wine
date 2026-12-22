"""酒单、背包、效果、醉度、黑市货架与麦织钱包的读写，不依赖 MaiBot SDK。"""

import json
import os
import random
import sqlite3
import tomllib
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

MAX_MINUTES = 30        # 单个风格最长持续
MAX_ACTIVE = 2          # 她身上同时生效的风格数（对方身上同理）
MAX_PER_ITEM = 2        # 背包里同一种道具最多存几个
PER_TRIP = 150          # 一趟黑市最多花
PER_WEEK = 300          # 一周黑市最多花
SHELF_SIZE = 4
DRUNK_DECAY_PER_HOUR = 12.0   # 对方的醉度每小时自然下降多少
ABV_TO_DRUNK = 0.6            # 一份酒按 度数×0.6 记醉度（40 度的一杯约 24）
LEVELS = [(10, "清醒"), (30, "微醺"), (55, "上头"), (80, "烂醉"), (101, "断片")]
EFFECTS = {"style", "clear", "soothe", "plain", "purge"}  # soothe：随机清掉一项
CATEGORY_EMOJI = {"酒馆常备": "🍺", "七宗罪特调": "🍷", "怪药水": "🧪", "日常小食": "🍡"}  # 没写图标时按分类给
PURGE_MINUTES = (1, 3)  # 催吐药：先狼狈地吐 1~3 分钟，随后一切清零
BLACKMARKET = "黑市"
BLACKMARKET_DESC = "巷子深处的地下集市，卖来路不明的怪药水怪糖果，每天换货。"
ACCIDENT_SCENES = [
    "手滑碰到了，一不小心就用上了",
    "好奇心上来，想着就试一点点",
    "趁没人注意偷偷试了一下",
    "拿错了，以为是别的东西",
    "忍不住手痒，还是用了",
]
FIELDS = ("id", "name", "emoji", "category", "rarity", "effect", "abv", "minutes", "price", "weight",
          "food", "kind", "portion", "sober", "aliases", "flavor", "prompt", "bypass")
menu_errors = []        # 最近一次读酒单时，自定义层里被跳过的项和原因


class Item(dict):
    """酒单里的一项，就是个字典，加了几个读取方法。"""

    @property
    def rare(self):
        return self.get("rarity") == "rare"

    @property
    def clear(self):
        return self.get("effect") == "clear"

    @property
    def purge(self):
        return self.get("effect") == "purge"

    @property
    def remedy(self):
        """解效果用的东西，身上没效果时不会自己去用。"""
        return self.get("effect") in {"clear", "soothe", "purge"}

    @property
    def bypass(self):
        """无视负面限制：不受“她醉得推开酒杯”和“同时生效数上限”的拦截。"""
        return bool(self.get("bypass"))

    @property
    def minutes(self):
        return max(1, min(MAX_MINUTES, int(self.get("minutes") or 1)))

    @property
    def abv(self):
        return float(self.get("abv") or 0)

    @property
    def shown(self):
        return f"{self.get('emoji', '')}{self['name']}"


def validate_item(raw):
    """检查并规整一项。返回新字典；不合法抛 ValueError（中文原因，给界面直接显示）。"""
    raw = dict(raw)
    for key in ("id", "name"):
        if not str(raw.get(key) or "").strip():
            raise ValueError(f"缺少 {key}")
    item = {"id": str(raw["id"]).strip(), "name": str(raw["name"]).strip()}
    if not all(c.isalnum() or c in "_-" for c in item["id"]):
        raise ValueError("id 只能用字母、数字、下划线和短横线")
    item["emoji"] = str(raw.get("emoji") or "").strip()
    item["rarity"] = str(raw.get("rarity") or "common").strip()
    item["effect"] = str(raw.get("effect") or "style").strip()
    item["category"] = str(raw.get("category") or "").strip() or ("怪药水" if item["rarity"] == "rare" else "日常小食")
    item["emoji"] = item["emoji"] or CATEGORY_EMOJI.get(item["category"], "🍸")
    if item["rarity"] not in {"common", "rare"}:
        raise ValueError("rarity 只能是 common 或 rare")
    if item["effect"] not in EFFECTS:
        raise ValueError("effect 只能是 style、clear、soothe、plain 或 purge")
    for key, low, high in (("abv", 0, 96), ("minutes", 0, 600), ("price", 0, 100000), ("weight", 0, 100),
                           ("portion", 0, 20), ("sober", 0, 100)):
        value = raw.get(key)
        if value in (None, ""):
            continue
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{key} 必须是数字")
        if not low <= value <= high:
            raise ValueError(f"{key} 要在 {low} 到 {high} 之间")
        item[key] = int(value) if key in {"minutes", "price", "weight"} else value
    if raw.get("bypass") in (True, 1, "1", "true", "True", "是"):
        item["bypass"] = True
    for key in ("food", "kind", "flavor", "prompt"):
        if str(raw.get(key) or "").strip():
            item[key] = str(raw[key]).strip()
    if item.get("kind") and item["kind"] not in {"meal", "snack", "drink"}:
        raise ValueError("kind 只能是 meal、snack 或 drink")
    aliases = raw.get("aliases") or []
    if isinstance(aliases, str):
        aliases = [a.strip() for a in aliases.replace("，", ",").split(",")]
    item["aliases"] = [a for a in (str(a).strip() for a in aliases) if a]
    if item["effect"] == "style" and not item.get("prompt"):
        raise ValueError("风格道具必须写 prompt（她喝下后怎么说话）")
    if item["rarity"] == "rare" and int(item.get("price") or 0) <= 0:
        raise ValueError("稀有道具必须有 price（黑市基准价）")
    return item


def load_builtin(path):
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    menu = {}
    for raw in data.get("item", []):
        item = validate_item(raw)
        if item["id"] in menu:
            raise ValueError(f"酒单 id 重复：{item['id']}")
        menu[item["id"]] = Item(item, origin="builtin")
    return menu


def load_menu(path, user_path=None):
    """读内置酒单 menu.toml，再叠上界面里改的 menu.user.json。返回 {id: Item}。

    内置项写错直接报错；自定义层里写错的项跳过，原因记进 menu_errors。"""
    builtin = load_builtin(path)
    menu = dict(builtin)
    layer = load_user_layer(user_path) if user_path else {"items": {}, "disabled": []}
    for item_id in layer["disabled"]:
        menu.pop(item_id, None)
    errors = []
    for item_id, raw in layer["items"].items():
        try:
            item = validate_item({**builtin.get(item_id, {}), **raw, "id": item_id})
        except ValueError as exc:
            errors.append(f"{item_id}：{exc}")
            continue
        menu[item_id] = Item(item, origin="edited" if item_id in builtin else "custom")
    menu_errors[:] = errors
    return menu


def load_user_layer(path):
    try:
        layer = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        layer = {}
    return {"items": dict(layer.get("items") or {}), "disabled": list(layer.get("disabled") or [])}


def save_user_layer(path, layer):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(layer, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def find_item(menu, text, rare=None):
    """按 id、名字、别名找道具；找不到再按“名字被包含”宽松匹配。rare 限定稀有度。"""
    text = str(text or "").strip().lower()
    if not text:
        return None
    pool = [i for i in menu.values() if rare is None or i.rare == rare]
    for item in pool:
        names = [item["id"], item["name"], *item.get("aliases", [])]
        if text in (n.lower() for n in names):
            return item
    for item in pool:
        names = [item["name"], *item.get("aliases", [])]
        if any(n.lower() in text or text in n.lower() for n in names):
            return item
    return None


# ---------- 状态文件 ----------

USER_KEYS = ("user_effects", "user_drunk", "game", "tol")  # 对方的状态：按私聊会话分开存


def load_state(path, sid=None):
    """读状态。sid 是会话 id：给了就把这个会话里对方的效果、醉度和对局挂到顶层键上，存盘时再放回去。
    她身上的效果、背包、日志是全局的。"""
    try:
        state = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        state = {}
    state.setdefault("bag", {})
    state.setdefault("effects", [])        # 她身上的效果
    for key in USER_KEYS:  # 旧版是全局一份，分不清是谁的，丢掉（效果最长 30 分钟）
        state.pop(key, None)
    slot = state.setdefault("sessions", {}).get(sid) or {}
    state["user_effects"] = slot.get("user_effects", [])   # 对方身上的效果（娱乐设定）
    state["user_drunk"] = slot.get("user_drunk", {"v": 0.0, "t": 0.0})
    state["game"] = slot.get("game")
    state["tol"] = slot.get("tol")
    state["_sid"] = sid
    state.setdefault("done", {})
    state.setdefault("spent", [])
    state.setdefault("log", [])
    return state


def save_state(path, state):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    state["log"] = state["log"][-60:]
    state["done"] = dict(list(state["done"].items())[-300:])
    out = {k: v for k, v in state.items() if k not in USER_KEYS and k not in ("_sid", "_label")}
    sid = state.get("_sid")
    if sid is not None:
        out["sessions"] = state.setdefault("sessions", {})
        slot = {k: state[k] for k in USER_KEYS if state.get(k)}
        if slot.get("user_effects") or (slot.get("user_drunk") or {}).get("v") or slot.get("game") or slot.get("tol"):
            label = state.get("_label") or (out["sessions"].get(sid) or {}).get("label")
            if label:
                slot["label"] = label
            out["sessions"][sid] = slot
        else:
            out["sessions"].pop(sid, None)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


SOURCE_NAMES = {"user": "你请的", "user-self": "你自己喝的", "accident": "她手滑", "self": "她自己用的", "sip": "她说话时顺手喝的", "ui": "界面操作", "game": "对局里喝的"}


def note(state, now_ts, text):
    for key, name in SOURCE_NAMES.items():
        text = text.replace(f"（{key}）", f"（{name}）")
    state.setdefault("log", []).append(
        {"at": datetime.fromtimestamp(now_ts).astimezone().isoformat(timespec="seconds"), "text": text})


# ---------- 背包 ----------

def bag_add(state, item_id, qty=1):
    have = state["bag"].get(item_id, 0)
    added = max(0, min(qty, MAX_PER_ITEM - have))
    if added:
        state["bag"][item_id] = have + added
    return added


def bag_take(state, item_id):
    if state["bag"].get(item_id, 0) <= 0:
        return False
    state["bag"][item_id] -= 1
    if state["bag"][item_id] <= 0:
        del state["bag"][item_id]
    return True


def bag_text(state, menu):
    rows = [f"{menu[i].shown}×{n}" for i, n in state["bag"].items() if i in menu]
    return "、".join(rows) if rows else "空的"


# ---------- 效果（她 / 对方） ----------

def active_effects(state, now_ts, target="her"):
    """剔除过期效果，返回仍生效的列表。"""
    key = "user_effects" if target == "user" else "effects"
    state[key] = [e for e in state[key] if e["expire_ts"] > now_ts]
    return state[key]


def apply_item(state, item, now_ts, source, scene="", target="her", rng=None):
    """使用一个道具，返回 (状态, 数量)。状态：started/extended/cleared/full/nothing/plain。
    对方（target="user"）还会累加醉度、扣减醒酒值。"""
    key = "user_effects" if target == "user" else "effects"
    who = "对方" if target == "user" else "她"
    if target == "user":
        add_drunk(state, item, now_ts)
    effects = active_effects(state, now_ts, target)
    if item.purge:
        count = len(effects)
        state[key] = []
        if target == "user":
            state["user_drunk"] = {"v": 0.0, "t": now_ts}
        minutes = (rng or random).randint(*PURGE_MINUTES)
        state[key].append({"id": item["id"], "name": item["name"], "emoji": item.get("emoji", ""),
                           "prompt": str(item.get("prompt") or "").strip(), "flavor": str(item.get("flavor") or ""),
                           "abv": 0.0,
                           "expire_ts": now_ts + minutes * 60, "source": source, "scene": scene, "purge": True})
        note(state, now_ts, f"{item.shown} 催吐：{who}清掉 {count} 个效果，要吐约 {minutes} 分钟（{source}）")
        return "purged", minutes
    if item.clear:
        count = len(effects)
        state[key] = []
        if target == "user":
            state["user_drunk"] = {"v": 0.0, "t": now_ts}
        note(state, now_ts, f"{item.shown} 清除了{who} {count} 个效果（{source}）")
        return ("cleared" if count else "nothing"), count
    if item.get("effect") == "soothe":
        if not effects:
            return "nothing", 0
        gone = effects.pop((rng or random).randrange(len(effects)))
        note(state, now_ts, f"{item.shown} 清掉了{who}的「{gone['name']}」（{source}）")
        return "soothed", gone["name"]
    if item.get("effect") == "plain":
        note(state, now_ts, f"{who}喝了{item.shown}（{source}）")
        return "plain", 0
    add = item.minutes * 60
    for effect in effects:
        if effect["id"] == item["id"]:
            effect["expire_ts"] = min(effect["expire_ts"] + add, now_ts + MAX_MINUTES * 60)
            effect["source"], effect["scene"], effect["by"] = source, scene, state.get("_sid")
            note(state, now_ts, f"{who}：{item.shown} 续期（{source}）")
            return "extended", 0
    if not item.bypass and sum(1 for e in effects if not e.get("bypass")) >= MAX_ACTIVE:
        return "full", 0
    effects.append({"id": item["id"], "name": item["name"], "emoji": item.get("emoji", ""),
                    "prompt": str(item.get("prompt") or "").strip(), "flavor": str(item.get("flavor") or ""),
                    "abv": item.abv,
                    "expire_ts": now_ts + add, "source": source, "scene": scene, "by": state.get("_sid")})
    note(state, now_ts, f"{who}：{item.shown} 生效 {item.minutes} 分钟（{source}）")
    return "started", 0


# ---------- 对方的醉度（娱乐设定，不是真的身体数据） ----------

def drunk_now(state, now_ts):
    d = state["user_drunk"]
    if not d.get("t"):
        return 0.0
    return max(0.0, float(d["v"]) - (now_ts - d["t"]) / 3600 * DRUNK_DECAY_PER_HOUR)


def drunk_level(value):
    return next((name for limit, name in LEVELS if value < limit), LEVELS[-1][1])


def add_drunk(state, item, now_ts):
    value = (drunk_now(state, now_ts) + item.abv * float(item.get("portion") or 1) * ABV_TO_DRUNK
             - float(item.get("sober") or 0))
    state["user_drunk"] = {"v": min(120.0, max(0.0, value)), "t": now_ts}


def effect_block(effects, now_ts, sid=None):
    """生成注入她回复提示词的文字（她自己身上的效果）；没有效果返回空串。"""
    lines = []
    for e in effects:
        left = max(1, int((e["expire_ts"] - now_ts) // 60))
        if e.get("source") == "accident":
            origin = f"你刚才{e.get('scene') or '不小心'}，自己用掉了「{e['name']}」。你清楚这是自己干的，可以自然地吐槽、解释或害羞，但别说是系统或设定。"
        elif e.get("source") == "sip":
            origin = f"你说着话顺手喝了「{e['name']}」。"
        elif e.get("source") == "user" and e.get("by") == sid:  # 别的会话里不提是谁给的
            origin = f"对方刚给你吃了「{e['name']}」，你知道自己吃了它。"
        else:
            origin = f"你用了「{e['name']}」。"
        lines.append(f"- {origin}效果还剩约 {left} 分钟。{e['prompt']}")
    if not lines:
        return ""
    return ("【酒诡效果·临时说话风格（生效中；效果结束后恢复平常语气，不要主动说“效果结束”之外的设定话）】\n"
            + "\n".join(lines) + "\n保持你本来的人设与记忆，只是说话方式暂时被这些效果带偏；不要因此编造事实。")


def user_block(state, now_ts):
    """生成注入她回复提示词的文字（对方喝了什么、醉到什么程度，纯属一起玩的娱乐设定）。"""
    effects = active_effects(state, now_ts, "user")
    level = drunk_level(drunk_now(state, now_ts))
    if not effects and level == "清醒":
        return ""
    lines = []
    for e in effects:
        left = max(1, int((e["expire_ts"] - now_ts) // 60))
        how = e.get("flavor") or "据说会有奇怪的效果"
        degree = ("（%g度）" % e["abv"]) if e.get("abv") else ""
        lines.append(f"- 对方喝了「{e['name']}」{degree}：{how}（还剩约 {left} 分钟）")
    if level != "清醒":
        lines.append(f"- 对方现在算是「{level}」（醉度 {int(drunk_now(state, now_ts))}/100）")
    return ("【对方的酒诡状态（和你一起玩的娱乐设定，不是真实的身体状况）】\n" + "\n".join(lines)
            + "\n你可以像酒保或朋友那样接话、调侃、照顾对方，配合这个设定玩；对方实际说的话仍以原文为准，"
              "不要编造对方实际做过的事，也别当成真实的健康问题。")


# ---------- 说话时随机小酌 ----------

SIP_CHANCE = 0.5  # 默认每次开口 0.5%
SIP_MIN = 0.01


def sip_setting(state, menu):
    """cats 是开着的类别；没设过就是全部类别都开。"""
    s = state.get("sip") or {}
    every = sorted({i.get("category", "") for i in menu.values()})
    cats = s.get("cats")
    return {"on": bool(s.get("on")), "chance": float(s.get("chance") or SIP_CHANCE),
            "cats": every if cats is None else [c for c in cats if c in every]}


def sip_item(state, menu, rng):
    """这次开口要不要顺手喝一口：开着、掷中概率，才从开着的类别里挑一个。催吐药、酸奶这类解效果的不会被抽到。"""
    s = sip_setting(state, menu)
    if not s["on"] or rng.random() >= s["chance"] / 100:
        return None
    choices = [i for i in menu.values() if i.get("category", "") in s["cats"] and not i.remedy]
    return rng.choice(choices) if choices else None


# ---------- 黑市货架与采购 ----------

def daily_shelf(menu, day):
    """某一天的货架：按 weight 抽 SHELF_SIZE 件稀有道具，价格在基准价上下浮动。同一天结果固定。"""
    rng = random.Random(f"feed-items:{day}")
    pool = sorted((i for i in menu.values() if i.rare and int(i.get("weight") or 1) > 0), key=lambda i: i["id"])
    shelf, picks = [], list(pool)
    for _ in range(min(SHELF_SIZE, len(picks))):
        item = rng.choices(picks, weights=[max(1, int(i.get("weight") or 1)) for i in picks])[0]
        picks.remove(item)
        price = max(1, round(int(item["price"]) * rng.uniform(0.8, 1.25)))
        shelf.append({"id": item["id"], "price": price})
    return shelf


def shelf_text(menu, shelf):
    return "、".join(f"{menu[s['id']].shown}{s['price']}" for s in shelf if s["id"] in menu)


def allowance(balance, reserve, spent_week):
    return max(0, min(PER_TRIP, PER_WEEK - spent_week, balance - reserve))


def pick_purchase(menu, shelf, budget, bag, rng):
    """从货架里挑她这趟买的东西：先买一件买得起、背包没满的，三成概率再买一件。"""
    chosen, left = [], budget
    options = [s for s in shelf if s["id"] in menu]
    rng.shuffle(options)
    for s in options:
        if len(chosen) >= (2 if rng.random() < 0.3 else 1):
            break
        if s["price"] <= left and bag.get(s["id"], 0) + sum(1 for c in chosen if c["id"] == s["id"]) < MAX_PER_ITEM:
            chosen.append(s)
            left -= s["price"]
    return chosen


def accident_due(state, now_ts, gap_hours, mean_hours, interval, rng):
    """这一轮该不该手滑用一个道具。只有背包有东西、距上次够久、才按概率触发。"""
    if not state["bag"] or now_ts - state.get("last_accident", 0) < gap_hours * 3600:
        return False
    return rng.random() < min(1.0, interval / (mean_hours * 3600))


def accident_item(state, menu, now_ts, rng):
    """挑一个她手滑会用的道具：优先风格道具；清除类（催吐药）只在身上有效果时才会用。"""
    has_effect = bool(active_effects(state, now_ts))
    choices = [menu[i] for i in state["bag"] if i in menu and (not menu[i].remedy or has_effect)]
    return rng.choice(choices) if choices else None


# ---------- 麦织数据库（和买衣服插件同样的读写方式） ----------

@contextmanager
def _open(db, write=False):
    mode = "rw" if write else "ro"  # 库不存在时报错，不新建空库
    con = sqlite3.connect(f"{Path(db).resolve().as_uri()}?mode={mode}", uri=True, timeout=5, isolation_level=None)
    try:
        con.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield con
        con.execute("COMMIT")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def _get(con, category, record_id):
    row = con.execute("SELECT data FROM records WHERE category=? AND id=?", (category, record_id)).fetchone()
    return json.loads(row[0]) if row else None


def _put(con, category, record):
    con.execute("INSERT INTO records(category,id,data) VALUES(?,?,?) "
                "ON CONFLICT(category,id) DO UPDATE SET data=excluded.data",
                (category, record["id"], json.dumps(record, ensure_ascii=False)))


def _all(con, category):
    return [json.loads(d) for d, in con.execute("SELECT data FROM records WHERE category=?", (category,))]


def _reserve(con):
    total = 0
    for key in ("rent", "utilities"):
        bill = _get(con, "runtime", key) or {}
        total += bill.get("amount", 0) + sum(r["amount"] for r in bill.get("pending", []))
    return total


def refresh_place(weave, room):
    """确保麦织里有“黑市”地点和一条从梧桐商业街拐进去的路；描述里写上这趟最多花多少。返回是否有改动。
    麦织规划时只看描述前 48 个字，所以描述要短。"""
    desc = (BLACKMARKET_DESC + (f"最多花{room}" if room >= 30 else "这阵子只逛不买"))[:48]
    changed = False
    with _open(weave, write=True) as con:
        places = _all(con, "place")
        place = next((p for p in places if p["name"] == BLACKMARKET), None)
        if place is None:
            place = {"id": "blackmarket01", "name": BLACKMARKET, "outdoor": False, "description": desc}
            _put(con, "place", place)
            changed = True
        elif place.get("description") != desc:
            _put(con, "place", {**place, "description": desc})
            changed = True
        hub = next((p for p in places if p["name"] == "梧桐商业街"), None) or next((p for p in places if p["id"] == "street"), None)
        if hub is not None and not any(place["id"] in (r["origin"], r["destination"]) for r in _all(con, "route")):
            _put(con, "route", {"id": f"{hub['id']}:{place['id']}", "origin": hub["id"], "destination": place["id"],
                                "minutes": 6, "mode": "步行", "fare": 0})
            changed = True
    return changed


def wallet_room(weave):
    """返回 (余额, 要预留的房租杂费)。"""
    with _open(weave) as con:
        wallet = _get(con, "runtime", "wallet")
        if wallet is None:
            raise RuntimeError("麦织还没有钱包记录")
        return wallet["balance"], _reserve(con)


def completed_trips(weave, since, now):
    """since 到 now 之间结束的黑市计划，返回 (计划, 余额, 要预留的房租杂费, {计划id: 麦织是否已扣过款})。"""
    with _open(weave) as con:
        wallet = _get(con, "runtime", "wallet")
        if wallet is None:
            raise RuntimeError("麦织还没有钱包记录")
        reserve = _reserve(con)
        plans = [p for p in _all(con, "plan")
                 if p.get("location") == BLACKMARKET and p.get("status") == "completed"
                 and since < datetime.fromisoformat(p["end"]) <= now]
        paid = {p["id"]: _get(con, "payment", "消费:" + p["id"]) is not None for p in plans}
    return plans, wallet["balance"], reserve, paid


def record_purchase(weave, plan, bought, now):
    """扣款（计划自己没带 cost 才扣）并把“买到”写进这趟经历。bought: [(名字, 价钱)]"""
    total = sum(price for _, price in bought)
    text = "、".join(f"{name} {price}" for name, price in bought)
    with _open(weave, write=True) as con:
        key = "消费:" + plan["id"]
        if "cost" not in plan and _get(con, "payment", key) is None:
            wallet = _get(con, "runtime", "wallet")
            wallet["balance"] -= total
            _put(con, "runtime", wallet)
            _put(con, "payment", {"id": key, "amount": -total, "balance": wallet["balance"], "title": plan["title"],
                                  "at": now.isoformat(), "session": plan.get("session_id", ""), "user": ""})
        experience = _get(con, "experience", plan.get("experience_id", ""))
        if experience:
            experience["details"]["买到"] = text + "（放进了背包）"
            if "买了" not in experience.get("summary", ""):
                experience["summary"] = experience.get("summary", "") + "，在黑市买了" + "、".join(n for n, _ in bought)
            _put(con, "experience", experience)


def week_spent(state, now):
    state["spent"] = [r for r in state["spent"] if datetime.fromisoformat(r["at"]) > now - timedelta(days=7)]
    return sum(r["amount"] for r in state["spent"])
