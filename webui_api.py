"""麦麦的酒 — WebUI 页面用到的 API（都只给本插件的页面用，不对其他插件公开）。

页面：webui/panel.html（custom 页，沙箱 iframe + window.maibot 桥）。
返回值统一是字典，带 ok；出错时 ok=False 并给中文 error，页面直接显示。
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

from maibot_sdk import API

from . import board
from . import game as dgame
from . import logic

# 界面没有聊天会话：这里的“我喝”和对局单独存一份，不进任何聊天
WEBUI_SID = "webui"


class WebUIApiMixin:
    """WebUI 页面绑定的 API（短名，宿主解析为 {plugin_id}.{name}）。"""

    @staticmethod
    def _fail(text: str) -> dict[str, Any]:
        return {"ok": False, "error": text}

    def _card(self, item: logic.Item, state: dict[str, Any]) -> dict[str, Any]:
        card = {k: item[k] for k in logic.FIELDS if k in item}
        card["origin"] = item.get("origin", "builtin")
        card["in_bag"] = state["bag"].get(item["id"], 0)
        return card

    @staticmethod
    def _effect_rows(effects: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
        return [{"id": e["id"], "name": e["name"], "emoji": e.get("emoji", ""), "source": e.get("source", ""),
                 "left_minutes": max(1, int((e["expire_ts"] - now) // 60)), "flavor": e.get("flavor", "")}
                for e in effects]

    @staticmethod
    def _game_view(state: dict[str, Any], menu: dict[str, logic.Item]) -> dict[str, Any]:
        game = state.get("game")
        if not game:
            return {"active": False, "text": "还没有开过局。"}
        view = {"active": bool(game.get("active")), "round": game["round"], "cap": game["cap"],
                "you": round(game["you"]), "her": round(game["her"]), "result": game.get("result", ""),
                "mode": game.get("mode", "cups"), "strong": dgame._strong_count(game, menu) if game.get("mode") else 0}
        view["text"] = dgame.status(game, menu)
        return view

    def _tables(self, state: dict[str, Any], menu: dict[str, logic.Item], now: float) -> list[dict[str, Any]]:
        """每一桌酒局（对方视角）：聊天里的在前（打着局的最前），界面练习桌在最后。页面只给本机管理者看。"""
        chats = []
        for sid, slot in state.get("sessions", {}).items():
            if sid == WEBUI_SID:
                continue
            view = board.view(logic.load_state(self._state_path, sid), menu, now)
            chats.append({"key": sid, "name": slot.get("label") or "私聊", "playable": False, **view})
        chats.sort(key=lambda t: not (t["game"] and t["game"]["active"]))
        mine = board.view(logic.load_state(self._state_path, WEBUI_SID), menu, now)
        return chats + [{"key": WEBUI_SID, "name": "界面练习桌", "playable": True, **mine}]

    def _capacity_view(self, state: dict[str, Any], now: float) -> dict[str, Any]:
        base, grow = dgame.capacity(state)
        rows = [{"name": slot.get("label") or "私聊", "cap": dgame.caps_for(logic.load_state(self._state_path, sid), now)[0]}
                for sid, slot in state.get("sessions", {}).items() if sid != WEBUI_SID]
        return {"base": base, "grow": grow, "her": dgame.caps_for(state, now)[1], "players": rows}

    @API("webui_mode", description="WebUI：酒诡玩法：关闭 / 轮盘 / 酒诡", version="1")
    async def webui_mode(self, mode: str = "", **kwargs: Any) -> dict[str, Any]:
        if mode not in dgame.MODES:
            return self._fail("没有这种模式")
        state = logic.load_state(self._state_path)
        state["play_mode"] = mode
        logic.save_state(self._state_path, state)
        return {"ok": True, "message": "对局已关闭" if mode == "off" else f"已切到{dgame.MODES[mode]}，下一局生效"}

    @API("webui_sip", description="WebUI：设置她说话时随机喝酒的开关、概率和类别", version="1")
    async def webui_sip(self, sip_json: str = "", **kwargs: Any) -> dict[str, Any]:
        every = {i.get("category", "") for i in self.menu().values()}
        try:
            raw = json.loads(sip_json)
            on = bool(raw.get("on"))
            chance = round(float(raw.get("chance")), 2)
            cats = [str(c) for c in raw.get("cats") or [] if str(c) in every]
        except (ValueError, TypeError, AttributeError):
            return self._fail("设置内容不对")
        if not logic.SIP_MIN <= chance <= 100:
            return self._fail("概率要在 0.01 到 100 之间")
        if on and not cats:
            return self._fail("至少开一个类别")
        state = logic.load_state(self._state_path)
        state["sip"] = {"on": on, "chance": chance, "cats": None if set(cats) == every else cats}
        logic.save_state(self._state_path, state)
        return {"ok": True, "message": f"已开启：每次开口 {chance:g}% 喝一口" if on else "已关闭随机小酌"}

    @API("webui_capacity", description="WebUI：设置酒量（醉度上限）和是否随对局成长", version="1")
    async def webui_capacity(self, base: int = dgame.CAP, grow: str = "off", **kwargs: Any) -> dict[str, Any]:
        state = logic.load_state(self._state_path)
        state["capacity"] = {"base": min(500, max(50, int(base))), "grow": grow == "on"}
        if not state["capacity"]["grow"]:  # 关掉成长就回到默认
            state.pop("her_tol", None)
            for slot in state["sessions"].values():
                slot.pop("tol", None)
        logic.save_state(self._state_path, state)
        return {"ok": True, "message": f"酒量已设为 {state['capacity']['base']}，下一局生效"}

    @API("webui_mix", description="WebUI：设置对局里各类酒出现的比例", version="1")
    async def webui_mix(self, mix_json: str = "", **kwargs: Any) -> dict[str, Any]:
        try:
            raw = json.loads(mix_json)
            mix = {str(k): min(100, max(0, int(v))) for k, v in raw.items()}
        except (ValueError, TypeError, AttributeError):
            return self._fail("比例要填 0~100 的整数")
        if mix and not any(mix.values()):
            return self._fail("至少有一类要大于 0")
        state = logic.load_state(self._state_path)
        if mix:
            state["mix"] = mix
        else:
            state.pop("mix", None)  # 空对象 = 恢复默认
        logic.save_state(self._state_path, state)
        return {"ok": True, "message": "出酒比例已保存，下一局生效" if mix else "已恢复默认比例"}

    @API("webui_game", description="WebUI：酒诡对局（开局 / 选杯 / 自己喝 / 敬她 / 出牌 / 结束）", version="1")
    async def webui_game(self, action: str = "状态", arg: str = "", **kwargs: Any) -> dict[str, Any]:
        state = logic.load_state(self._state_path, WEBUI_SID)
        text = self.play_game(state, action, arg, time.time())
        logic.save_state(self._state_path, state)
        return {"ok": True, "message": text}

    @API("webui_overview", description="WebUI：总览（酒单、背包、她和对方的状态、货架、日志、身体快照）", version="1")
    async def webui_overview(self, **kwargs: Any) -> dict[str, Any]:
        now = time.time()
        menu = self.menu()
        state = logic.load_state(self._state_path, WEBUI_SID)
        layer = logic.load_user_layer(self._user_menu_path)
        try:
            builtin = logic.load_builtin(self._menu_path)
        except Exception:  # noqa: BLE001 - 内置酒单读坏时界面照样能开
            builtin = {}
        shelf = [{"id": s["id"], "price": s["price"], "name": menu[s["id"]]["name"], "emoji": menu[s["id"]].get("emoji", "")}
                 for s in state.get("shelf", {}).get("items", []) if s["id"] in menu]
        level_value = logic.drunk_now(state, now)
        body = await self.body_snapshot()
        body_view = ({"bac": float(body.get("bac") or 0), "sluggish": body.get("sluggish"),
                      "last_drink": body.get("last_drink_items", "")} if body else None)
        return {
            "ok": True,
            "items": [self._card(i, state) for i in menu.values()],
            "hidden": [{"id": i, "name": builtin[i]["name"], "emoji": builtin[i].get("emoji", "")}
                       for i in layer["disabled"] if i in builtin],
            "errors": list(logic.menu_errors),
            "bag": [{"id": i, "name": menu[i]["name"], "emoji": menu[i].get("emoji", ""), "count": n}
                    for i, n in state["bag"].items() if i in menu],
            "her": self._effect_rows(logic.active_effects(state, now), now),
            "user": {"effects": self._effect_rows(logic.active_effects(state, now, "user"), now),
                     "drunk": round(level_value, 1), "level": logic.drunk_level(level_value)},
            "shelf": shelf,
            "shelf_day": state.get("shelf", {}).get("day", ""),
            "log": state.get("log", [])[-40:][::-1],
            "body": body_view,
            "limits": {"max_minutes": logic.MAX_MINUTES, "max_active": logic.MAX_ACTIVE,
                       "max_per_item": logic.MAX_PER_ITEM, "per_trip": logic.PER_TRIP, "per_week": logic.PER_WEEK,
                       "max_bac": self.config.body.max_bac},
            "accident": {"enabled": self.config.accident.enabled, "min_gap_hours": self.config.accident.min_gap_hours,
                         "mean_hours": self.config.accident.mean_hours},
            "game": self._game_view(state, menu),
            "tables": self._tables(state, menu, now),
            "art": {str(n): [board.bottle(n), board.bottle(n, True)] for n in range(1, 7)},
            "history": state.get("history", [])[-30:][::-1],
            "capacity": self._capacity_view(state, now),
            "sip": logic.sip_setting(state, menu),
            "play_mode": dgame.play_mode(state),
            "mix": [{"name": c, "share": v} for c, v in dgame.mix_of(state, menu).items()],
            "features": {"market": self.market_on(), "body": self.config.body.link_enabled},
            "categories": sorted({i.get("category", "") for i in menu.values()}),
        }

    @API("webui_item_save", description="WebUI：保存一项（新增或改内置项，存进自定义层）", version="1")
    async def webui_item_save(self, item_json: str = "", **kwargs: Any) -> dict[str, Any]:
        try:
            raw = json.loads(item_json)
            if not isinstance(raw, dict):
                raise ValueError("内容不是一个对象")
            if not str(raw.get("id") or "").strip():  # 新增时不用手填 id，自动生成
                raw["id"] = "my_" + uuid.uuid4().hex[:8]
            if raw.get("rarity") == "rare" and not raw.get("price"):
                raw["price"] = 80
            try:
                builtin_ids = set(logic.load_builtin(self._menu_path))
            except Exception:  # noqa: BLE001
                builtin_ids = set()
            if raw["id"] not in builtin_ids:  # 自定义项的图标跟着分类走，不让手填
                raw.pop("emoji", None)
            item = logic.validate_item(raw)
        except (ValueError, TypeError) as exc:
            return self._fail(str(exc))
        layer = logic.load_user_layer(self._user_menu_path)
        layer["items"][item["id"]] = {k: v for k, v in item.items() if k not in ("origin",)}
        layer["disabled"] = [i for i in layer["disabled"] if i != item["id"]]
        logic.save_user_layer(self._user_menu_path, layer)
        self._menu_stamp = None  # 界面刚写过，下一次一定重读
        self.menu()
        return {"ok": True, "id": item["id"]}

    @API("webui_item_reset", description="WebUI：删除自定义项 / 还原内置项 / 隐藏内置项 / 取消隐藏", version="1")
    async def webui_item_reset(self, item_id: str = "", **kwargs: Any) -> dict[str, Any]:
        item_id = str(item_id or "").strip()
        layer = logic.load_user_layer(self._user_menu_path)
        try:
            builtin = logic.load_builtin(self._menu_path)
        except Exception:  # noqa: BLE001
            builtin = {}
        if item_id in layer["disabled"]:
            layer["disabled"].remove(item_id)
            what = "已取消隐藏"
        elif item_id in layer["items"]:
            del layer["items"][item_id]
            what = "已还原为内置版本" if item_id in builtin else "已删除"
        elif item_id in builtin:
            layer["disabled"].append(item_id)
            what = "已隐藏（可以在“已隐藏”里恢复）"
        else:
            return self._fail("酒单里没有这一项")
        logic.save_user_layer(self._user_menu_path, layer)
        self._menu_stamp = None  # 界面刚写过，下一次一定重读
        self.menu()
        return {"ok": True, "message": what}

    @API("webui_menu_reset", description="WebUI：把所有酒恢复成内置效果（先备份你的自定义层；自己新增的项保留）", version="1")
    async def webui_menu_reset(self, **kwargs: Any) -> dict[str, Any]:
        try:
            builtin = logic.load_builtin(self._menu_path)
        except Exception as exc:  # noqa: BLE001
            return self._fail(f"内置酒单读取失败：{exc}")
        layer = logic.load_user_layer(self._user_menu_path)
        changed = [i for i in layer["items"] if i in builtin]
        if not changed and not layer["disabled"]:
            return {"ok": True, "message": "所有酒已经是内置效果，没有要还原的。"}
        backup = self._user_menu_path.with_name("menu.user.backup.json")
        logic.save_user_layer(backup, layer)
        layer["items"] = {i: v for i, v in layer["items"].items() if i not in builtin}
        layer["disabled"] = []
        logic.save_user_layer(self._user_menu_path, layer)
        self._menu_stamp = None
        self.menu()
        return {"ok": True, "message": f"已还原 {len(changed)} 项修改并取消隐藏；改动前的版本备份在 {backup.name}。"}

    @API("webui_use", description="WebUI：请她喝 / 我喝 / 一起喝（不经过背包，测试和玩都用这个）", version="1")
    async def webui_use(self, item_id: str = "", who: str = "her", **kwargs: Any) -> dict[str, Any]:
        menu = self.menu()
        item = menu.get(str(item_id or "").strip())
        if item is None:
            return self._fail("酒单里没有这一项")
        state = logic.load_state(self._state_path, WEBUI_SID)
        now = time.time()
        ok, text = await self.serve(state, item, who if who in {"her", "user", "both"} else "her", "user", now)
        if ok:
            logic.save_state(self._state_path, state)
        preview = "\n\n".join(b for b in (logic.effect_block(state["effects"], now, WEBUI_SID), logic.user_block(state, now)) if b)
        return {"ok": ok, "message": text.replace("按这个结果接话，自然地体现出来。", ""), "preview": preview,
                **({} if ok else {"error": text})}

    @API("webui_bag", description="WebUI：往她的背包放入或拿出一件", version="1")
    async def webui_bag(self, item_id: str = "", delta: int = 1, **kwargs: Any) -> dict[str, Any]:
        menu = self.menu()
        item = menu.get(str(item_id or "").strip())
        if item is None:
            return self._fail("酒单里没有这一项")
        state = logic.load_state(self._state_path)
        if int(delta) > 0:
            if not logic.bag_add(state, item["id"]):
                return self._fail(f"背包里「{item['name']}」已经有 {logic.MAX_PER_ITEM} 个了")
        elif not logic.bag_take(state, item["id"]):
            return self._fail("背包里没有这一项")
        logic.note(state, time.time(), f"背包{'放入' if int(delta) > 0 else '拿出'}：{item.shown}（界面）")
        logic.save_state(self._state_path, state)
        return {"ok": True}

    @API("webui_clear", description="WebUI：清除她和/或对方身上的效果", version="1")
    async def webui_clear(self, who: str = "all", **kwargs: Any) -> dict[str, Any]:
        state = logic.load_state(self._state_path)
        now = time.time()
        if who in {"her", "all"}:
            state["effects"] = []
        if who in {"user", "all"}:  # 清掉所有会话里对方的效果和醉度，对局保留
            for slot in state["sessions"].values():
                slot.pop("user_effects", None)
                slot.pop("user_drunk", None)
        logic.note(state, now, f"清除效果：{ {'her': '她', 'user': '对方', 'all': '双方'}.get(who, who) }（界面）")
        logic.save_state(self._state_path, state)
        return {"ok": True}

    @API("webui_menu_import", description="WebUI：导入自定义酒单（merge 合并 / replace 覆盖）", version="1")
    async def webui_menu_import(self, menu_json: str = "", mode: str = "merge", **kwargs: Any) -> dict[str, Any]:
        try:
            data = json.loads(menu_json)
        except ValueError as exc:
            return self._fail(f"不是合法的 JSON：{exc}")
        entries = data.get("items") if isinstance(data, dict) else data
        if isinstance(entries, dict):
            entries = [{**v, "id": k} for k, v in entries.items()]
        if not isinstance(entries, list):
            return self._fail("要给 {\"items\": {...}} 或者一个数组")
        layer = logic.load_user_layer(self._user_menu_path) if mode != "replace" else {"items": {}, "disabled": []}
        added, errors = 0, []
        for raw in entries:
            try:
                item = logic.validate_item(raw)
            except (ValueError, TypeError) as exc:
                errors.append(f"{(raw or {}).get('id', '?') if isinstance(raw, dict) else '?'}：{exc}")
                continue
            layer["items"][item["id"]] = item
            added += 1
        if isinstance(data, dict) and mode == "replace":
            layer["disabled"] = [str(i) for i in data.get("disabled") or []]
        logic.save_user_layer(self._user_menu_path, layer)
        self._menu_stamp = None  # 界面刚写过，下一次一定重读
        self.menu()
        return {"ok": True, "added": added, "errors": errors}

    @API("webui_menu_export", description="WebUI：导出自定义酒单（只含你在界面里加的和改的）", version="1")
    async def webui_menu_export(self, **kwargs: Any) -> dict[str, Any]:
        layer = logic.load_user_layer(self._user_menu_path)
        return {"ok": True, "text": json.dumps(layer, ensure_ascii=False, indent=1), "count": len(layer["items"])}
