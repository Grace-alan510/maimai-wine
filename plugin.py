"""麦麦的酒：私聊里请她（或陪她一起）喝酒诡酒单上的东西，临时改变说话风格；稀有款只在黑市买。"""

from __future__ import annotations

import asyncio
import contextlib
import random
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from maibot_sdk import Field, HookHandler, MaiBotPlugin, PluginConfigBase, Tool
from maibot_sdk.types import ErrorPolicy, HookMode, HookOrder, ToolParameterInfo, ToolParamType

from . import board
from . import game as dgame
from . import logic
from .webui_api import WebUIApiMixin

PLUGIN_ID = "510.maimai-wine"
WEAVE_STATUS = "ilworkcn.maiweave.get_life_status"
BODY_LOG_MEAL = "maibot-body-emulator.log_meal"
BODY_DRUNK = "maibot-body-emulator.drunk_snapshot"
INTERVAL_SECONDS = 20
USER_WORDS = {"我", "自己", "我自己", "user", "me", "对方"}
BOTH_WORDS = {"一起", "我们", "干杯", "both", "都"}


class PluginSection(PluginConfigBase):
    __ui_label__ = "基本"
    __ui_icon__ = "package"
    __ui_order__ = 0

    enabled: bool = Field(default=True, description="是否启用麦麦的酒", json_schema_extra={"label": "启用插件"})
    config_version: str = Field(default="2.2.0", description="配置结构版本，不随插件版本变化，不用改",
                                json_schema_extra={"label": "配置版本", "hint": "仅供插件升级时识别，请勿修改"})


class MarketSection(PluginConfigBase):
    __ui_label__ = "黑市与背包（需要麦织）"
    __ui_icon__ = "shopping-bag"
    __ui_order__ = 1

    enabled: bool = Field(
        default=False,
        description="黑市与背包：开启后麦麦会自己去黑市买酒、放进背包，并偶尔手滑用上，随机获得不同酒的效果；关闭时稀有酒可以由你直接请她喝",
        json_schema_extra={"label": "开启黑市与背包", "hint": "需要先装麦织插件，没装请保持关闭（开了也只会在日志里报错）"})


class AccidentSection(PluginConfigBase):
    __ui_label__ = "手滑（仅开了黑市才有效）"
    __ui_icon__ = "dices"
    __ui_order__ = 2

    enabled: bool = Field(default=True, description="开启黑市与背包后，她是否会手滑用掉背包里的道具",
                          json_schema_extra={"label": "允许她手滑", "hint": "只有开了「黑市与背包」才会生效"})
    min_gap_hours: float = Field(default=2.0, description="两次手滑之间至少隔几小时",
                                 json_schema_extra={"label": "手滑最短间隔（小时）"})
    mean_hours: float = Field(default=3.0, description="平均几小时手滑一次（满足间隔后）",
                              json_schema_extra={"label": "平均多久手滑一次（小时）"})


class BodySection(PluginConfigBase):
    __ui_label__ = "身体联动（需要麦麦身体插件）"
    __ui_icon__ = "heart-pulse"
    __ui_order__ = 3

    link_enabled: bool = Field(
        default=False,
        description="联动「麦麦身体」插件：喝酒记入身体模拟，她醉得太厉害时推开酒杯",
        json_schema_extra={"label": "开启身体联动", "hint": "需要先装麦麦身体插件，没装请保持关闭"})
    max_bac: float = Field(default=0.25, description="她的血乙醇超过这个值就推开酒杯，不再喝酒",
                           json_schema_extra={"label": "拒绝喝酒的醉酒上限", "hint": "0.25 约等于重度醉酒；调低她会更早推开酒杯"})


class GameSection(PluginConfigBase):
    __ui_label__ = "游戏面板"
    __ui_icon__ = "gamepad-2"
    __ui_order__ = 4

    board: bool = Field(default=True, description="喝酒和对局时，把游戏面板图片直接发到私聊里",
                        json_schema_extra={"label": "在聊天里发游戏面板", "hint": "画不出图时自动改发文字；关掉则只靠她口头告诉你"})


class FeedItemsConfig(PluginConfigBase):
    plugin: PluginSection = Field(default_factory=PluginSection)
    market: MarketSection = Field(default_factory=MarketSection)
    accident: AccidentSection = Field(default_factory=AccidentSection)
    body: BodySection = Field(default_factory=BodySection)
    game: GameSection = Field(default_factory=GameSection)


class FeedItemsPlugin(WebUIApiMixin, MaiBotPlugin):
    config_model = FeedItemsConfig

    def __init__(self) -> None:
        super().__init__()
        root = Path(__file__).resolve().parents[2]
        self._menu_path = Path(__file__).resolve().parent / "menu.toml"
        self._user_menu_path = root / f"data/plugins/{PLUGIN_ID}/menu.user.json"
        self._weave = root / "data/plugins/ilworkcn.maiweave/maiweave.sqlite3"
        self._state_path = root / f"data/plugins/{PLUGIN_ID}/state.json"
        self._task: asyncio.Task | None = None
        self._menu: dict[str, logic.Item] = {}
        self._menu_stamp: Any = None
        self._ctx_override: Any = None
        self._rng = random.Random()

    def _c(self) -> Any:
        return self._ctx_override or self.ctx

    def menu(self) -> dict[str, logic.Item]:
        """内置酒单或界面里改的酒单变了就重新读；内置酒单读坏了沿用上一份并在日志里报错。"""
        stamp = tuple((s.st_mtime_ns, s.st_size) if (s := (p.stat() if p.exists() else None)) else (0, 0)
                      for p in (self._menu_path, self._user_menu_path))
        if stamp != self._menu_stamp:
            try:
                self._menu = logic.load_menu(self._menu_path, self._user_menu_path)
                self._c().logger.info("酒单已读取：%d 件", len(self._menu))
                for line in logic.menu_errors:
                    self._c().logger.warning("自定义酒单里有一项被跳过：%s", line)
            except Exception as exc:  # noqa: BLE001 - 酒单写错了不能拖垮插件
                self._c().logger.warning("酒单读取失败，继续用旧酒单：%r", exc)
            self._menu_stamp = stamp
        return self._menu

    async def on_load(self) -> None:
        self.menu()
        self._task = asyncio.create_task(self._loop())
        self._c().logger.info("麦麦的酒已加载，麦织数据库：%s", self._weave)

    async def on_unload(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def on_config_update(self, scope: str, config_data: dict[str, Any], version: str) -> None:
        pass

    # ---------- 后台循环 ----------

    async def _loop(self) -> None:
        last_error = ""
        while True:
            try:
                if self.config.plugin.enabled:
                    await self.tick(datetime.now().astimezone())
                last_error = ""
            except Exception as exc:  # noqa: BLE001 - 一轮失败不能让循环停掉
                if repr(exc) != last_error:
                    last_error = repr(exc)
                    self._c().logger.warning("麦麦的酒这一轮失败：%r", exc)
            await asyncio.sleep(INTERVAL_SECONDS)

    def market_on(self) -> bool:
        """黑市要开了开关、并且装了麦织才算数；否则稀有酒照常可以直接请她喝，界面也不显示价格。"""
        return bool(self.config.market.enabled) and self._weave.exists()

    async def tick(self, now: datetime) -> None:
        menu = self.menu()
        state = logic.load_state(self._state_path)
        dirty = False
        if self.market_on():  # 黑市与背包默认关闭：关着时不碰麦织数据库
            day = now.date().isoformat()
            if state.get("shelf", {}).get("day") != day:
                state["shelf"] = {"day": day, "items": logic.daily_shelf(menu, day)}
                dirty = True
            balance, reserve = logic.wallet_room(self._weave)
            logic.refresh_place(self._weave, logic.allowance(balance, reserve, logic.week_spent(state, now)))
            if "since" not in state:
                state["since"] = now.isoformat()
                dirty = True
            dirty |= self._shop(state, menu, now)
            dirty |= await self._accident(state, menu, now)
        before = len(state["effects"])
        logic.active_effects(state, now.timestamp())
        if len(state["effects"]) != before:
            dirty = True
        for slot in state["sessions"].values():
            kept = [e for e in slot.get("user_effects", []) if e["expire_ts"] > now.timestamp()]
            if len(kept) != len(slot.get("user_effects", [])):
                slot["user_effects"] = kept
                dirty = True
        if dirty:
            logic.save_state(self._state_path, state)

    def _shop(self, state: dict[str, Any], menu: dict[str, logic.Item], now: datetime) -> bool:
        """她去黑市的计划结束后，按预算买货架上的东西进背包。"""
        since = datetime.fromisoformat(state["since"])
        plans, balance, reserve, paid = logic.completed_trips(self._weave, since, now)
        changed = False
        for plan in plans:
            pid = plan["id"]
            if pid in state["done"]:
                continue
            spent = logic.week_spent(state, now)
            if "cost" in plan:
                budget = min(plan["cost"], logic.PER_TRIP)
            else:
                budget = logic.allowance(balance, reserve, spent)
            chosen = logic.pick_purchase(menu, state["shelf"]["items"], budget, state["bag"], self._rng)
            if not chosen:
                state["done"][pid] = "没买"
                changed = True
                continue
            bought = [(menu[c["id"]].shown, c["price"]) for c in chosen]
            logic.record_purchase(self._weave, plan, bought, now)
            for c in chosen:
                logic.bag_add(state, c["id"])
            total = sum(c["price"] for c in chosen)
            state["spent"].append({"at": now.isoformat(), "amount": total, "plan": pid})
            state["done"][pid] = "买了"
            logic.note(state, now.timestamp(), "黑市买到：" + "、".join(f"{n} {p}" for n, p in bought))
            self._c().logger.info("黑市：%s -> %s", plan["title"], "、".join(f"{n} {p}" for n, p in bought))
            balance -= total
            changed = True
        return changed

    async def _accident(self, state: dict[str, Any], menu: dict[str, logic.Item], now: datetime) -> bool:
        cfg = self.config.accident
        if not cfg.enabled:
            return False
        ts = now.timestamp()
        if not logic.accident_due(state, ts, cfg.min_gap_hours, cfg.mean_hours, INTERVAL_SECONDS, self._rng):
            return False
        status = await self._c().api.call(WEAVE_STATUS)
        if not isinstance(status, dict) or not status.get("ready") or status.get("effective_sleeping"):
            return False
        item = logic.accident_item(state, menu, ts, self._rng)
        if item is None or not logic.bag_take(state, item["id"]):
            return False
        if await self._too_drunk(item):
            logic.bag_add(state, item["id"])  # 她醉得太厉害，这次没喝，退回背包
            return False
        scene = self._rng.choice(logic.ACCIDENT_SCENES)
        result, _ = logic.apply_item(state, item, ts, "accident", scene)
        state["last_accident"] = ts
        if result == "full":
            logic.bag_add(state, item["id"])  # 同时生效的已满，东西没用掉，退回背包
            return True
        await self._feed_body(item)
        self._c().logger.info("她手滑用了道具：%s（%s）", item["name"], scene)
        return True

    async def _sip(self, session_id: str) -> None:
        """她开口前按设定的概率喝一口（默认关）。"""
        item = logic.sip_item(logic.load_state(self._state_path), self.menu(), self._rng)
        if item is None or await self._too_drunk(item):
            return
        state = logic.load_state(self._state_path, session_id)  # 等完身体插件再读，别盖掉这期间的改动
        if logic.apply_item(state, item, time.time(), "sip")[0] in {"full", "nothing"}:
            return
        logic.save_state(self._state_path, state)
        await self._feed_body(item)

    # ---------- 身体联动 ----------

    async def body_snapshot(self) -> dict[str, Any] | None:
        """她的身体快照（血乙醇等）；没开联动、身体插件没装或没就绪返回 None。"""
        if not self.config.body.link_enabled:
            return None
        try:
            snap = await self._c().api.call(BODY_DRUNK)
        except Exception:  # noqa: BLE001
            return None
        return snap if isinstance(snap, dict) and snap.get("ok") else None

    async def _too_drunk(self, item: logic.Item) -> bool:
        if item.abv <= 0 or item.bypass:
            return False
        snap = await self.body_snapshot()
        return bool(snap) and float(snap.get("bac") or 0) >= self.config.body.max_bac

    async def _feed_body(self, item: logic.Item) -> None:
        """吃的东西顺手记进身体模拟；认不出就算了，不影响风格效果。"""
        food = str(item.get("food") or "").strip()
        if not food or not self.config.body.link_enabled:
            return
        try:
            await self._c().api.call(BODY_LOG_MEAL, items=food, kind=item.get("kind", "snack"),
                                     portion=float(item.get("portion") or 1.0),
                                     note="酒诡：" + item["name"], request_id=uuid.uuid4().hex)
        except Exception as exc:  # noqa: BLE001
            self._c().logger.debug("酒诡记账失败（忽略）：%r", exc)

    # ---------- 喝下去：工具和界面共用 ----------

    async def serve(self, state: dict[str, Any], item: logic.Item, who: str, source: str, now_ts: float,
                    from_bag: bool = False) -> tuple[bool, str]:
        """让她或对方喝下一件。who: her / user / both。返回 (是否生效, 给模型或界面看的说明)。

        改了 state 但不负责保存，调用方保存。"""
        parts = []
        if who in {"her", "both"}:
            if from_bag and not logic.bag_take(state, item["id"]):
                return False, f"她背包里没有「{item['name']}」。"
            if await self._too_drunk(item):
                if from_bag:
                    logic.bag_add(state, item["id"])
                return False, (f"她已经醉得很厉害了，把「{item['name']}」推开了，说什么也不再喝。"
                               "按这个结果接话，可以劝对方也别再灌她。")
            result, count = logic.apply_item(state, item, now_ts, source)
            if result == "full":
                if from_bag:
                    logic.bag_add(state, item["id"])
                return False, (f"她身上已经有 {logic.MAX_ACTIVE} 种效果在起作用了，这杯「{item['name']}」没再产生新效果。"
                               "可以让对方给她一颗催吐药清掉。按这个结果接话。")
            await self._feed_body(item)
            if result == "cleared":
                parts.append(f"你吃了{item.shown}，身上 {count} 个酒诡效果全部清除了，恢复平常的说话方式。")
            elif result == "soothed":
                parts.append(f"你喝了{item.shown}，胃里舒服多了，「{count}」的效果没了，别的照旧。")
            elif result == "purged":
                parts.append(f"你被灌了{item.shown}：马上要强行呕吐约 {count} 分钟（先干呕、冲厕所、漱口，说话断断续续），"
                             "吐完立刻彻底清醒，之前所有酒诡效果都没了。吐的细节点到为止。")
            elif result == "nothing":
                parts.append(f"你吃了{item.shown}，不过身上本来就没有酒诡效果。")
            elif result == "plain":
                parts.append(f"你喝下了{item.shown}。{item.get('prompt', '')}")
            else:
                parts.append(f"你喝下了{item.shown}，效果持续约 {item.minutes} 分钟，从这条回复开始你的说话方式会按效果变化。")
        if who in {"user", "both"}:
            result, count = logic.apply_item(state, item, now_ts, source, target="user")
            level = logic.drunk_level(logic.drunk_now(state, now_ts))
            if result == "full":
                parts.append(f"对方身上已经有 {logic.MAX_ACTIVE} 种娱乐设定在起作用了，这杯算是白喝，但醉度照加。")
            elif result == "cleared":
                parts.append(f"对方吃了{item.shown}，身上的酒诡状态和醉度都清掉了。")
            elif result == "soothed":
                parts.append(f"对方喝了{item.shown}，胃里舒服了些，「{count}」的效果没了。")
            elif result == "nothing":
                parts.append(f"对方吃了{item.shown}，身上本来就没有酒诡效果。")
            elif result == "purged":
                parts.append(f"对方灌了{item.shown}，狼狈地吐了一阵，吐完醉度归零、人清醒了，酒诡状态也都清掉了。")
            else:
                parts.append(f"对方也喝了{item.shown}，现在算是「{level}」。")
        return True, "".join(parts) + "按这个结果接话，自然地体现出来。"

    # ---------- 对局记录和酒量 ----------

    @staticmethod
    def record_game(state: dict[str, Any], menu: dict[str, logic.Item], now_ts: float) -> None:
        game, sid = state["game"], state.get("_sid")

        def names(rows):
            return [menu[r["id"]].shown if r["id"] in menu else r["id"] or "养鱼（没喝）" for r in rows]

        state.setdefault("history", []).append({
            "at": datetime.fromtimestamp(now_ts).astimezone().isoformat(timespec="minutes"), "sid": sid,
            "label": "界面练习桌" if sid == "webui" else state.get("_label") or "私聊",
            "result": game.get("result") or "quit", "you": int(game["you"]), "her": int(game["her"]),
            "cap_you": dgame.caps(game)["you"], "cap_her": dgame.caps(game)["her"],
            "rounds": [{"round": r["round"], "you": names(r["you"]), "her": names(r["her"])} for r in game.get("history", [])],
            "mode": game.get("mode", "cups"), "events": game.get("events", [])[-80:]})
        del state["history"][:-100]
        if sid != "webui":
            dgame.grow_after_game(state, now_ts)

    @staticmethod
    def history_text(state: dict[str, Any], sid: str | None) -> str:
        mine = [h for h in state.get("history", []) if h["sid"] == sid]
        if not mine:
            return "还没有打完过的对局。"
        result = {"you": "对方赢", "her": "你赢", "tie": "平局", "quit": "中途结束"}
        lines = [f"战绩（共 {len(mine)} 局）：对方赢 {sum(h['result'] == 'you' for h in mine)}，你赢 {sum(h['result'] == 'her' for h in mine)}。最近几局："]
        lines += [f"{h['at'][5:16].replace('T', ' ')} {result[h['result']]}，{len(h['rounds'])} 回合，对方 {h['you']}/{h['cap_you']}，你 {h['her']}/{h['cap_her']}"
                  for h in mine[-5:][::-1]]
        return " ".join(lines)

    # ---------- 游戏面板 ----------

    async def send_board(self, state: dict[str, Any], stream_id: str) -> bool:
        """把面板直接发给对方：优先发图，画不出来就发文字。失败返回 False。"""
        if not stream_id or not self.config.game.board:
            return False
        data = board.view(state, self.menu(), time.time())
        try:
            shot = await self._c().render.html2png(board.html(data), selector="#b",
                                                   viewport={"width": 640, "height": 800}, device_scale_factor=1.5)
            shot = shot.get("result", shot) if isinstance(shot, dict) else {}
            if shot.get("image_base64") and await self._c().send.image(shot["image_base64"], stream_id):
                return True
        except Exception as exc:  # noqa: BLE001 - 画图失败退回文字
            self._c().logger.warning("游戏面板画图失败，改发文字：%r", exc)
        try:
            return bool(await self._c().send.text(board.text(data), stream_id))
        except Exception as exc:  # noqa: BLE001
            self._c().logger.warning("游戏面板发送失败：%r", exc)
            return False

    async def with_board(self, state: dict[str, Any], stream_id: str, text: str) -> str:
        """发面板，并告诉模型对方已经看到了什么。"""
        if await self.send_board(state, stream_id):
            return text + "（游戏面板已经发给对方，上面有酒名、醉度、手牌和下一步。别照抄数字，用你自己的口吻接话就好。）"
        return text + "（对方看不到这些结果，回复里要告诉对方喝了什么、、醉度和手里的卡。）"

    @staticmethod
    def _label(kwargs: dict[str, Any]) -> str:
        user_id = str(kwargs.get("user_id") or "")
        return "私聊 …" + user_id[-4:] if user_id else ""

    # ---------- 工具 ----------

    @staticmethod
    def _reply(text: str) -> dict[str, Any]:
        return {"name": "item", "content": text}

    @staticmethod
    def parse_who(text: str) -> str:
        text = str(text or "").strip().lower()
        if text in BOTH_WORDS:
            return "both"
        if text in USER_WORDS:
            return "user"
        return "her"

    @Tool(
        "feed_item",
        description=("对方在私聊里让你吃、喝、用一件酒诡酒单上的东西时调用（「给你吃个辣椒」「喝杯红酒」「来颗催吐药」「我也来一杯」「干杯」），"
                     "不调用就等于没吃。who 填“她”（让你喝，默认）、“我”（只有对方自己喝）或“一起”（两人都喝）。"
                     "你喝下后说话风格会暂时改变；对方喝下后只是一起玩的娱乐设定。催吐药会让对方或她强行呕吐 1~3 分钟，之后清醒、清除全部效果。酸奶随机清掉一项效果。"
                     "你自己的稀有款只能从你的背包里拿，用 use_own_item。"),
        parameters=[
            ToolParameterInfo(name="item", param_type=ToolParamType.STRING,
                              description="名字，如「辣椒」「啤酒」「猫薄荷」「催吐药」", required=True),
            ToolParameterInfo(name="who", param_type=ToolParamType.STRING,
                              description="她 / 我 / 一起，默认“她”", required=False, default="她"),
        ],
        visibility="visible",
    )
    async def handle_feed_item(self, item: str = "", who: str = "她", **kwargs: Any) -> dict[str, Any]:
        if not self.config.plugin.enabled:
            return self._reply("酒诡功能没开，这次没有生效。")
        if kwargs.get("group_id"):
            return self._reply("群里不接受这个，只有私聊里才可以。")
        menu = self.menu()
        sid = str(kwargs.get("stream_id") or "")
        side = self.parse_who(who)
        market = self.market_on()
        found = logic.find_item(menu, item, rare=False if side == "her" and market else None)
        if found is None:
            if market and logic.find_item(menu, item, rare=True):
                return self._reply("这是黑市才有的稀有货，对方给不了你，只能你自己去黑市买。按这个结果接话。")
            return self._reply(f"「{item}」不在酒诡酒单上，这次没有效果。当普通的吃喝处理，别说你变了什么。")
        from_bag, missed = False, ""
        if market and found.rare and side in {"her", "both"}:
            state = logic.load_state(self._state_path)
            if state["bag"].get(found["id"], 0) <= 0:
                if side == "both":
                    side, missed = "user", f"你背包里没有「{found['name']}」，这次只有对方喝了。"
                else:
                    return self._reply("这是黑市才有的稀有货，你背包里没有。按这个结果接话。")
            else:
                from_bag = True
        state = logic.load_state(self._state_path, sid)
        state["_label"] = self._label(kwargs)
        ok, text = await self.serve(state, found, side, "user" if side != "user" else "user-self", time.time(), from_bag)
        if ok:
            logic.save_state(self._state_path, state)
            if side in {"user", "both"}:  # 对方喝了东西：发面板让对方知道怎么演
                game = state.get("game")
                if not (game and game.get("active")):
                    state["game"] = None
                text = await self.with_board(state, sid, text)
        return self._reply(missed + text)

    @Tool(
        "use_own_item",
        description=("你想用自己背包里的道具时调用（好奇想试试、忍不住、手痒）；只填空表示看看背包里有什么。"
                     "用了之后说话风格会暂时改变。背包里的东西是你在黑市买的。"),
        parameters=[
            ToolParameterInfo(name="item", param_type=ToolParamType.STRING,
                              description="道具名；留空只查看背包", required=False, default=""),
        ],
        visibility="visible",
    )
    async def handle_use_own_item(self, item: str = "", **kwargs: Any) -> dict[str, Any]:
        if not self.config.plugin.enabled or not self.market_on():
            return self._reply("你现在没有背包，也没有这回事。别说你用了什么。")
        menu = self.menu()
        state = logic.load_state(self._state_path, str(kwargs.get("stream_id") or ""))
        if not str(item or "").strip():
            return self._reply("你的背包里有：" + logic.bag_text(state, menu) + "。")
        found = logic.find_item(menu, item)
        if found is None or found["id"] not in state["bag"]:
            return self._reply(f"你背包里没有「{item}」。背包里有：{logic.bag_text(state, menu)}。别说你用了。")
        ok, text = await self.serve(state, found, "her", "self", time.time(), from_bag=True)
        if ok:
            logic.save_state(self._state_path, state)
        return self._reply(text)

    # ---------- 酒诡对局 ----------

    def play_game(self, state: dict[str, Any], action: str, arg: str, now_ts: float,
                  rng: random.Random | None = None) -> str:
        """对局的统一入口（工具和界面共用）。会改 state，调用方保存。"""
        menu = self.menu()
        action = str(action or "").strip()
        arg = str(arg or "").strip()
        game = state.get("game")
        if dgame.missing_cups(game, menu):
            dgame.refill(game, menu, rng)
        mode = dgame.play_mode(state)
        if action in {"记录", "历史", "战绩", "history"}:
            return self.history_text(state, state.get("_sid"))
        if mode == "off":
            return "酒诡对局在插件页关掉了，现在玩不了。"
        if action in {"开局", "开始", "new", "start"}:
            if not [i for i in menu.values() if i.abv > 0]:
                return "酒单里没有带度数的酒，开不了局。"
            mine, hers = dgame.caps_for(state, now_ts)
            if state.get("_sid") == "webui":  # 练习桌不用练出来的酒量
                mine = hers = dgame.capacity(state)[0]
            state["game"] = dgame.new_game(menu, rng, cap=mine, her_cap=hers, mix=dgame.mix_of(state, menu), mode=mode)
            logic.note(state, now_ts, "酒诡对局开局")
            how = ("规则：从左到右喝，对方选“自己喝”或“敬你”，自己喝到淡酒可以继续；先醉到上限的人吐了、判输。" if mode == "roulette"
                   else "规则：每回合两人同时各盲选一杯喝，谁先醉到上限谁吐了谁输；每喝一杯抽一张卡。")
            game = state["game"]
            text = "酒诡对局开始了！" + (" ".join(game["notes"]) + " " if game["notes"] else "") + dgame.status(game, menu) + how
            return self._settle(state, menu, now_ts, game, text, game.pop("opening", ([], [])), not game["active"])
        if action in {"结束", "认输", "end"}:
            if not game or not game.get("active"):
                return "现在没有进行中的酒诡对局。"
            game["active"] = False
            if game.get("history"):
                self.record_game(state, menu, now_ts)
            logic.note(state, now_ts, "酒诡对局被结束")
            return "这局酒诡对局结束了，不分胜负。"
        if action in {"状态", "查看", "status", ""}:
            return dgame.status(game, menu)
        parts = f"{action} {arg}".replace("，", " ").replace(",", " ").split()
        card = next((c for c in dgame.CARDS if c in parts or action == c), "")
        digits = [int(c) for c in "".join(parts) if c.isdigit()]
        if action in {"出牌", "card"} or card:
            if not card:
                return "要说清出哪张卡：" + "、".join(dgame.CARDS) + "。"
            text, (you_ids, her_ids), over = dgame.play_card(game, menu, card, digits[0] if digits else 0, rng)
        elif action in {"选杯", "喝", "pick"} and not (game and game.get("mode") == "roulette"):
            text, (you_ids, her_ids), over = dgame.choose(game, menu, [d for d in digits if d in (1, 2, 3)], rng)
        elif action in {"自己喝", "敬她", "敬你", "self", "serve"}:
            text, (you_ids, her_ids), over = dgame.act(game, menu, "self" if action in {"自己喝", "self"} else "serve", rng)
        else:
            return "不认识这个操作。酒诡模式用：选杯、出牌；轮盘模式用：自己喝、敬她、出牌；另外还有开局、状态、结束、记录。"
        return self._settle(state, menu, now_ts, game, text, (you_ids, her_ids), over)

    def _settle(self, state, menu, now_ts, game, text, ids_pair, over):
        """喝下去的稀有酒效果上身；分出胜负就记进对局记录。"""
        you_ids, her_ids = ids_pair
        for ids, target in ((you_ids, "user"), (her_ids, "her")):
            for iid in ids:
                it = menu.get(iid)
                if it is not None and it.rare and it.get("effect") == "style":
                    logic.apply_item(state, it, now_ts, "game", target=target)
                    text += f" 「{it['name']}」的怪异效果上身了（{'对方' if target == 'user' else '你'}）。"
        if over and (you_ids or her_ids):
            self.record_game(state, menu, now_ts)
            logic.note(state, now_ts, "酒诡对局结束：" + {"you": "对方赢", "her": "她赢", "tie": "平局"}.get(game.get("result", ""), ""))
        return text

    @Tool(
        "drink_game",
        description=("和对方在私聊里玩「酒诡对局」，比酒量，谁先醉到上限（吐了）谁输。对方说“开一局”“来玩酒局”时 action=开局。"
                     "酒诡模式：对方报杯号时 action=选杯、arg 填杯号（被劝两杯时“1,3”）。"
                     "轮盘模式：对方说“自己喝”时 action=自己喝；说“敬你”“给你喝”时 action=敬她。"
                     "对方出卡时 action=出牌，arg 填卡名和杯号，如“劝酒 3”“双杯”“养鱼”“查验 2”“调包 1”“洗脸”。"
                     "问现在什么情况、手里有什么、打到哪了：action=状态；认输：action=结束；问战绩：action=记录。"
                     "不确定当前是哪种模式就先用 action=状态。插件会把游戏面板直接发给对方。"
                     "这是娱乐游戏，不是真的喝酒；按返回的结果自然地演出来。"),
        parameters=[
            ToolParameterInfo(name="action", param_type=ToolParamType.STRING,
                              description="开局 / 选杯 / 自己喝 / 敬她 / 出牌 / 状态 / 结束 / 记录", required=True),
            ToolParameterInfo(name="arg", param_type=ToolParamType.STRING,
                              description="选杯填杯号；出牌填卡名和杯号", required=False, default=""),
        ],
        visibility="visible",
    )
    async def handle_drink_game(self, action: str = "", arg: str = "", **kwargs: Any) -> dict[str, Any]:
        if not self.config.plugin.enabled:
            return self._reply("酒诡功能没开。")
        if kwargs.get("group_id"):
            return self._reply("酒诡对局只在私聊里玩。")
        sid = str(kwargs.get("stream_id") or "")
        state = logic.load_state(self._state_path, sid)
        state["_label"] = self._label(kwargs)
        text = self.play_game(state, action, arg, time.time())
        logic.save_state(self._state_path, state)
        if str(action).strip() in {"记录", "历史", "战绩", "history"}:
            return self._reply(text + "（告诉对方这些战绩。）")
        return self._reply(await self.with_board(state, sid, text))

    @HookHandler(
        "maisaka.replyer.before_request",
        name="feed_items_replyer_inject",
        description="酒诡效果：把她身上生效中的说话风格、当前会话里对方的酒诡状态追加到 replyer 的 extra_prompt",
        mode=HookMode.BLOCKING,
        error_policy=ErrorPolicy.SKIP,
        order=HookOrder.LATE,
    )
    async def on_replyer_before_request(self, hook_name: str = "", extra_prompt: str = "",
                                        session_id: str = "", **kwargs: Any) -> dict[str, Any]:
        if not self.config.plugin.enabled:
            return {"action": "continue"}
        await self._sip(session_id)
        state = logic.load_state(self._state_path, session_id)
        now = time.time()
        blocks = [b for b in (logic.effect_block(logic.active_effects(state, now), now, session_id),
                              logic.user_block(state, now)) if b]
        if not blocks:
            return {"action": "continue"}
        merged = "\n\n".join(x for x in [extra_prompt.strip(), *blocks] if x)
        return {"action": "continue",
                "modified_kwargs": {**kwargs, "hook_name": hook_name, "session_id": session_id, "extra_prompt": merged}}


def create_plugin() -> FeedItemsPlugin:
    return FeedItemsPlugin()
