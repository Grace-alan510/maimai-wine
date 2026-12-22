"""道具与黑市的测试。用麦麦自带的 python 跑：
python -I -X utf8 -m unittest discover -s <本目录> 之前先设 MAIBOT_INSTANCE_DIR 为任意临时目录。"""
import asyncio
import importlib
import random
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEAVE_CORE = ROOT.parent / "ilworkcn_maiweave" / "core"
pkg = types.ModuleType("weavecore"); pkg.__path__ = [str(WEAVE_CORE)]; sys.modules["weavecore"] = pkg
Store = importlib.import_module("weavecore.store").Store
fpkg = types.ModuleType("feeditems"); fpkg.__path__ = [str(ROOT)]; sys.modules["feeditems"] = fpkg
logic = importlib.import_module("feeditems.logic")
plugin_mod = importlib.import_module("feeditems.plugin")

TZ = timezone(timedelta(hours=3))
MENU = logic.load_menu(ROOT / "menu.toml")
MENU["apple"] = logic.Item(logic.validate_item({"id": "apple", "name": "苹果", "effect": "clear", "food": "苹果", "kind": "snack"}))  # 清除型的通用测试件
T0 = 1_800_000_000.0  # Windows 上太小的时间戳转不了本地时间


class Api:
    def __init__(self, sleeping=False, bac=0.0):
        self.sleeping, self.meals, self.bac = sleeping, [], bac

    async def call(self, name, **kw):
        if name == "ilworkcn.maiweave.get_life_status":
            return {"ready": True, "effective_sleeping": self.sleeping}
        if name == "maibot-body-emulator.drunk_snapshot":
            return {"ok": True, "bac": self.bac, "sluggish": 0.1, "last_drink_items": ""}
        assert name == "maibot-body-emulator.log_meal", name
        self.meals.append(kw["items"])
        return {"ok": True}


class LogicTests(unittest.TestCase):
    def test_menu_is_valid_and_has_both_kinds(self):
        self.assertGreaterEqual(len([i for i in MENU.values() if i.rare]), 20)
        self.assertTrue(MENU["apple"].clear)
        self.assertTrue(all(i.minutes <= logic.MAX_MINUTES for i in MENU.values()))

    def test_bad_menu_is_rejected(self):
        tmp = Path(tempfile.mkdtemp()) / "m.toml"
        tmp.write_text('[[item]]\nid="x"\nname="x"\nrarity="rare"\neffect="style"\nprompt="p"\n', encoding="utf-8")
        with self.assertRaises(ValueError):
            logic.load_menu(tmp)  # 稀有没有 price

    def test_find_item_by_name_alias_and_rarity(self):
        self.assertEqual(logic.find_item(MENU, "辣椒")["id"], "chili")
        self.assertEqual(logic.find_item(MENU, "给你个小辣椒吧")["id"], "chili")
        self.assertIsNone(logic.find_item(MENU, "TS药水", rare=False))
        self.assertEqual(logic.find_item(MENU, "TS药水", rare=True)["id"], "ts_potion")
        self.assertIsNone(logic.find_item(MENU, "不存在的东西"))

    def test_duration_is_capped_at_30_minutes(self):
        item = logic.Item(id="long", name="长效", rarity="common", effect="style", minutes=999, prompt="p")
        self.assertEqual(item.minutes, 30)
        state = logic.load_state(Path(tempfile.mkdtemp()) / "s.json")
        now = T0
        for _ in range(5):
            logic.apply_item(state, item, now, "user")
        self.assertLessEqual(state["effects"][0]["expire_ts"], now + 30 * 60)

    def test_stack_limit_and_clear(self):
        state = logic.load_state(Path(tempfile.mkdtemp()) / "s.json")
        now = T0
        self.assertEqual(logic.apply_item(state, MENU["chili"], now, "user")[0], "started")
        self.assertEqual(logic.apply_item(state, MENU["coffee"], now, "user")[0], "started")
        self.assertEqual(logic.apply_item(state, MENU["honey"], now, "user")[0], "full")
        self.assertEqual(logic.apply_item(state, MENU["apple"], now, "user"), ("cleared", 2))
        self.assertEqual(state["effects"], [])
        self.assertEqual(logic.apply_item(state, MENU["apple"], now, "user")[0], "nothing")

    def test_effects_expire(self):
        state = logic.load_state(Path(tempfile.mkdtemp()) / "s.json")
        logic.apply_item(state, MENU["chili"], T0, "user")
        self.assertEqual(len(logic.active_effects(state, T0 + 60)), 1)
        self.assertEqual(logic.active_effects(state, T0 + 4 * 60 + 1), [])

    def test_effect_block_tells_her_she_used_it(self):
        state = logic.load_state(Path(tempfile.mkdtemp()) / "s.json")
        logic.apply_item(state, MENU["ts_potion"], T0, "accident", "手滑碰到了，一不小心就用上了")
        block = logic.effect_block(state["effects"], T0)
        self.assertIn("自己用掉了「TS药水」", block)
        self.assertIn("你清楚这是自己干的", block)
        self.assertEqual(logic.effect_block([], T0), "")

    def test_shelf_is_fixed_per_day_and_rare_only(self):
        a, b = logic.daily_shelf(MENU, "2026-12-20"), logic.daily_shelf(MENU, "2026-12-20")
        self.assertEqual(a, b)
        self.assertEqual(len(a), logic.SHELF_SIZE)
        self.assertEqual(len({s["id"] for s in a}), logic.SHELF_SIZE)
        self.assertTrue(all(MENU[s["id"]].rare for s in a))
        days = {tuple(s["id"] for s in logic.daily_shelf(MENU, f"2026-12-{d:02d}")) for d in range(1, 15)}
        self.assertGreater(len(days), 3)

    def test_allowance_respects_rent_week_and_trip(self):
        self.assertEqual(logic.allowance(5000, 0, 0), logic.PER_TRIP)
        self.assertEqual(logic.allowance(5000, 0, 250), 50)
        self.assertEqual(logic.allowance(1000, 950, 0), 50)
        self.assertEqual(logic.allowance(100, 500, 0), 0)

    def test_pick_purchase_stays_in_budget_and_bag_cap(self):
        shelf = [{"id": "ts_potion", "price": 90}, {"id": "brainwash", "price": 60}]
        for seed in range(30):
            got = logic.pick_purchase(MENU, shelf, 100, {}, random.Random(seed))
            self.assertLessEqual(sum(g["price"] for g in got), 100)
        self.assertEqual(logic.pick_purchase(MENU, shelf, 20, {}, random.Random(1)), [])
        full = {"ts_potion": logic.MAX_PER_ITEM, "brainwash": logic.MAX_PER_ITEM}
        self.assertEqual(logic.pick_purchase(MENU, shelf, 500, full, random.Random(1)), [])

    def test_accident_gating(self):
        state = {"bag": {}, "effects": []}
        self.assertFalse(logic.accident_due(state, T0, 2, 3, 20, random.Random(0)))
        state["bag"] = {"chili": 1}
        always = types.SimpleNamespace(random=lambda: 0.0)
        self.assertTrue(logic.accident_due(state, T0, 2, 3, 20, always))
        state["last_accident"] = T0 - 3600
        self.assertFalse(logic.accident_due(state, T0, 2, 3, 20, always))

    def test_apple_only_used_by_accident_when_effects_active(self):
        state = {"bag": {"apple": 1}, "effects": []}
        self.assertIsNone(logic.accident_item(state, MENU, T0, random.Random(0)))
        logic.apply_item(state, MENU["chili"], T0, "user")
        self.assertEqual(logic.accident_item(state, MENU, T0, random.Random(0))["id"], "apple")


class PluginTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.store = Store(base / "m.sqlite3")
        with self.store.db:
            self.store.put("runtime", {"id": "wallet", "opening": 1500, "balance": 1000})
            self.store.put("place", {"id": "home", "name": "住处", "outdoor": False, "description": "家"})
            self.store.put("place", {"id": "wutong", "name": "梧桐商业街", "outdoor": True, "description": "街"})

    def tearDown(self):
        self.store.close(); self.tmp.cleanup()

    def make(self, **api_kw):
        p = plugin_mod.FeedItemsPlugin()
        p.set_plugin_config({"plugin": {"enabled": True, "config_version": "1.0.0"},
                             "accident": {"enabled": True, "min_gap_hours": 2.0, "mean_hours": 3.0},
                             "market": {"enabled": True}, "body": {"link_enabled": True, "max_bac": 0.25}})
        api = Api(**api_kw)
        log = types.SimpleNamespace(info=lambda *a: None, warning=lambda *a: None, debug=lambda *a: None)
        p._ctx_override = types.SimpleNamespace(api=api, logger=log)
        p._weave = Path(self.tmp.name) / "m.sqlite3"
        p._state_path = Path(self.tmp.name) / "state.json"
        p._user_menu_path = Path(self.tmp.name) / "menu.user.json"
        return p, api

    def run_(self, coro):
        return asyncio.run(coro)

    def add_trip(self, plan_id="p1", end=None, **extra):
        end = end or datetime.now(TZ)
        with self.store.db:
            self.store.put("experience", {"id": "e-" + plan_id, "summary": "逛了黑市", "details": {}})
            self.store.put("plan", {"id": plan_id, "title": "去黑市逛逛", "location": "黑市", "status": "completed",
                                    "end": end.isoformat(), "experience_id": "e-" + plan_id, **extra})

    def balance(self):
        return self.store.get("runtime", "wallet")["balance"]

    def test_feed_item_private_group_and_rare(self):
        p, api = self.make()
        out = self.run_(p.handle_feed_item(item="辣椒"))
        self.assertIn("你喝下了", out["content"])
        self.assertEqual(api.meals, ["辣椒"])
        self.assertIn("群里不接受", self.run_(p.handle_feed_item(item="咖啡", group_id="g1"))["content"])
        self.assertIn("黑市才有", self.run_(p.handle_feed_item(item="TS药水"))["content"])
        self.assertIn("不在酒诡酒单", self.run_(p.handle_feed_item(item="火箭"))["content"])

    def test_hook_injects_and_apple_clears(self):
        p, _ = self.make()
        self.run_(p.handle_feed_item(item="辣椒"))
        out = self.run_(p.on_replyer_before_request(extra_prompt="原有提示", session_id="s1"))
        merged = out["modified_kwargs"]["extra_prompt"]
        self.assertTrue(merged.startswith("原有提示"))
        self.assertIn("辣椒", merged)
        self.assertIn("呕吐", self.run_(p.handle_feed_item(item="催吐药"))["content"])
        state = logic.load_state(p._state_path)
        self.assertEqual([e["id"] for e in state["effects"]], ["emetic"])  # 辣椒清掉了，只剩吐的这几分钟
        later = time.time() + 5 * 60
        self.assertEqual(logic.active_effects(state, later), [])

    def test_soothe_removes_one_effect(self):
        now, state = time.time(), logic.load_state(Path("no-such-state.json"))
        soothe = logic.Item(logic.validate_item({"id": "s", "name": "胃药", "effect": "soothe"}))
        self.assertEqual(logic.apply_item(state, soothe, now, "user")[0], "nothing")
        logic.apply_item(state, MENU["chili"], now, "user")
        logic.apply_item(state, MENU["coffee"], now, "user")
        self.assertEqual(logic.apply_item(state, soothe, now, "user")[0], "soothed")
        self.assertEqual(len(state["effects"]), 1)

    def test_random_sip_is_off_by_default_and_obeys_setting(self):
        p, _ = self.make()
        hook = lambda: self.run_(p.on_replyer_before_request(extra_prompt="", session_id="s1"))
        self.assertNotIn("modified_kwargs", hook())
        self.assertFalse(self.run_(p.webui_sip(sip_json='{"on":true,"chance":100,"cats":[]}'))["ok"])
        self.assertTrue(self.run_(p.webui_sip(sip_json='{"on":true,"chance":100,"cats":["日常小食"]}'))["ok"])
        self.assertIn("顺手喝了「", hook()["modified_kwargs"]["extra_prompt"])

    def test_sip_defaults_to_all_categories_and_tiny_chance(self):
        p, _ = self.make()
        import json
        cats = self.run_(p.webui_overview())["sip"]["cats"]
        self.assertEqual(cats, self.run_(p.webui_overview())["categories"])
        self.assertTrue(self.run_(p.webui_sip(sip_json=json.dumps({"on": True, "chance": 0.01, "cats": cats})))["ok"])
        self.assertEqual(self.run_(p.webui_overview())["sip"]["chance"], 0.01)
        self.assertFalse(self.run_(p.webui_sip(sip_json='{"on":false,"chance":0.001}'))["ok"])

    def test_hidden_drink_on_table_does_not_break(self):
        p, _ = self.make()
        self.run_(p.webui_game(action="开局"))
        cup = logic.load_state(p._state_path, "webui")["game"]["cups"][0]["id"]
        self.run_(p.webui_item_reset(item_id=cup))
        self.assertTrue(self.run_(p.webui_overview())["ok"])
        self.run_(p.webui_game(action="状态"))
        self.assertNotIn(cup, [c["id"] for c in logic.load_state(p._state_path, "webui")["game"]["cups"]])

    def test_effects_survive_restart(self):
        p, _ = self.make()
        self.run_(p.handle_feed_item(item="咖啡"))
        q, _ = self.make()
        out = self.run_(q.on_replyer_before_request(extra_prompt="", session_id="s"))
        self.assertIn("咖啡", out["modified_kwargs"]["extra_prompt"])

    def test_tick_creates_place_once_and_updates_description(self):
        p, _ = self.make()
        now = datetime.now(TZ)
        self.run_(p.tick(now))
        places = [r for r in self.store.all("place") if r["name"] == "黑市"]
        self.assertEqual(len(places), 1)
        self.assertLessEqual(len(places[0]["description"]), 48)
        self.assertIn("最多花", places[0]["description"])
        routes = [r for r in self.store.all("route") if "blackmarket01" in (r["origin"], r["destination"])]
        self.assertEqual(len(routes), 1)
        self.run_(p.tick(now))
        self.assertEqual(len([r for r in self.store.all("place") if r["name"] == "黑市"]), 1)

    def test_trip_buys_and_pays_exactly_once(self):
        p, _ = self.make()
        now = datetime.now(TZ)
        self.run_(p.tick(now - timedelta(minutes=5)))  # 记下 since
        self.add_trip(end=now - timedelta(minutes=1))
        self.run_(p.tick(now))
        state = logic.load_state(p._state_path)
        self.assertTrue(state["bag"], "应该买到了东西")
        paid = 1000 - self.balance()
        self.assertTrue(0 < paid <= logic.PER_TRIP)
        self.assertIn("买到", self.store.get("experience", "e-p1")["details"])
        q, _ = self.make()  # 模拟重启
        self.run_(q.tick(now + timedelta(minutes=1)))
        self.assertEqual(1000 - self.balance(), paid)

    def test_trip_with_plan_cost_is_not_double_charged(self):
        p, _ = self.make()
        now = datetime.now(TZ)
        self.run_(p.tick(now - timedelta(minutes=5)))
        self.add_trip(end=now - timedelta(minutes=1), cost=100)
        self.run_(p.tick(now))
        self.assertEqual(self.balance(), 1000)  # 计划自带 cost，麦织自己会扣，这里不再扣

    def test_trip_before_plugin_started_is_ignored(self):
        p, _ = self.make()
        now = datetime.now(TZ)
        self.add_trip(end=now - timedelta(hours=3))
        self.run_(p.tick(now))
        self.assertEqual(logic.load_state(p._state_path)["bag"], {})

    def test_broke_means_no_purchase(self):
        with self.store.db:
            self.store.put("runtime", {"id": "wallet", "opening": 1500, "balance": 10})
        p, _ = self.make()
        now = datetime.now(TZ)
        self.run_(p.tick(now - timedelta(minutes=5)))
        self.add_trip(end=now - timedelta(minutes=1))
        self.run_(p.tick(now))
        self.assertEqual(logic.load_state(p._state_path)["bag"], {})
        self.assertEqual(self.balance(), 10)

    def test_accident_uses_item_and_she_knows(self):
        p, api = self.make()
        p._rng = types.SimpleNamespace(random=lambda: 0.0, choice=random.Random(0).choice,
                                       shuffle=lambda x: None, choices=random.Random(0).choices)
        state = logic.load_state(p._state_path)
        logic.bag_add(state, "chili")
        logic.save_state(p._state_path, state)
        self.run_(p.tick(datetime.now(TZ)))
        state = logic.load_state(p._state_path)
        self.assertEqual(state["bag"], {})
        self.assertEqual(state["effects"][0]["source"], "accident")
        out = self.run_(p.on_replyer_before_request(extra_prompt="", session_id="s"))
        self.assertIn("自己用掉了「辣椒」", out["modified_kwargs"]["extra_prompt"])
        self.assertEqual(api.meals, ["辣椒"])

    def test_no_accident_while_sleeping(self):
        p, _ = self.make(sleeping=True)
        p._rng = types.SimpleNamespace(random=lambda: 0.0, choice=random.Random(0).choice,
                                       shuffle=lambda x: None, choices=random.Random(0).choices)
        state = logic.load_state(p._state_path)
        logic.bag_add(state, "chili")
        logic.save_state(p._state_path, state)
        self.run_(p.tick(datetime.now(TZ)))
        state = logic.load_state(p._state_path)
        self.assertEqual(state["bag"], {"chili": 1})
        self.assertEqual(state["effects"], [])

    def test_use_own_item_flow(self):
        p, _ = self.make()
        self.assertIn("空的", self.run_(p.handle_use_own_item(item=""))["content"])
        self.assertIn("没有", self.run_(p.handle_use_own_item(item="TS药水"))["content"])
        state = logic.load_state(p._state_path)
        logic.bag_add(state, "ts_potion")
        logic.save_state(p._state_path, state)
        self.assertIn("效果持续", self.run_(p.handle_use_own_item(item="TS药水"))["content"])
        self.assertEqual(logic.load_state(p._state_path)["bag"], {})


class DrinksTests(unittest.TestCase):
    """酒诡 2.0：对方也能喝、醉度、身体 BAC 保护、七宗罪、自定义层、界面 API。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.store = Store(base / "m.sqlite3")
        with self.store.db:
            self.store.put("runtime", {"id": "wallet", "opening": 1500, "balance": 1000})
        self.base = base

    def tearDown(self):
        self.store.close(); self.tmp.cleanup()

    def make(self, **api_kw):
        p = plugin_mod.FeedItemsPlugin()
        p.set_plugin_config({"plugin": {"enabled": True, "config_version": "2.0.0"},
                             "accident": {"enabled": True, "min_gap_hours": 2.0, "mean_hours": 3.0},
                             "market": {"enabled": True}, "body": {"link_enabled": True, "max_bac": 0.25}})
        api = Api(**api_kw)
        log = types.SimpleNamespace(info=lambda *a: None, warning=lambda *a: None, debug=lambda *a: None)
        p._ctx_override = types.SimpleNamespace(api=api, logger=log)
        p._weave = self.base / "m.sqlite3"
        p._state_path = self.base / "state.json"
        p._user_menu_path = self.base / "menu.user.json"
        return p, api

    def run_(self, coro):
        return asyncio.run(coro)

    def test_seven_sins_exist_and_are_rare(self):
        sins = [i for i in MENU.values() if i["category"] == "七宗罪特调"]
        self.assertEqual(len(sins), 7)
        self.assertTrue(all(i.rare and i.get("food") for i in sins))  # 有的特调是无酒精的（柠檬水、可乐）

    def test_user_state_is_isolated_per_session(self):
        p, _ = self.make()
        self.run_(p.handle_feed_item(item="白酒", who="一起", stream_id="a"))
        self.run_(p.handle_drink_game(action="开局", stream_id="a"))
        hook = lambda sid: self.run_(p.on_replyer_before_request(extra_prompt="", session_id=sid))
        a = hook("a")["modified_kwargs"]["extra_prompt"]
        b = hook("b")["modified_kwargs"]["extra_prompt"]  # 她喝了，别的会话仍看得到她的风格
        self.assertIn("对方的酒诡状态", a)
        self.assertIn("对方刚给你吃了", a)
        self.assertNotIn("对方的酒诡状态", b)
        self.assertNotIn("对方刚给你吃了", b)
        self.assertIn("临时说话风格", b)
        self.assertIn("没有进行中", self.run_(p.handle_drink_game(action="结束", stream_id="b"))["content"])
        self.assertIn("第 1 回合", self.run_(p.handle_drink_game(action="状态", stream_id="a"))["content"])
        self.assertEqual(self.run_(p.webui_overview())["user"]["effects"], [])
        self.run_(p.webui_use(item_id="chili", who="user"))
        self.assertEqual(len(logic.load_state(p._state_path, "a")["user_effects"]), 1)
        self.run_(p.tick(datetime.now(TZ)))
        self.assertEqual(len(logic.load_state(p._state_path, "a")["user_effects"]), 1)
        self.run_(p.webui_clear(who="user"))
        state = logic.load_state(p._state_path, "a")
        self.assertEqual(state["user_effects"], [])
        self.assertTrue(state["game"]["active"])

    def test_game_board_is_sent_to_the_player(self):
        p, _ = self.make()
        sent = []

        class Render:
            async def html2png(self, html, **kw):
                sent.append(("html", html))
                return {"image_base64": "PNG"}

        class Send:
            async def image(self, data, stream_id):
                sent.append(("image", stream_id))
                return True

            async def text(self, text, stream_id):
                sent.append(("text", text))
                return True

        p._ctx_override.render, p._ctx_override.send = Render(), Send()
        out = self.run_(p.handle_drink_game(action="开局", stream_id="a", user_id="123456"))["content"]
        self.assertIn("面板已经发给对方", out)
        self.assertEqual(sent[-1], ("image", "a"))
        self.assertIn("ROUND 1", sent[0][1])
        out = self.run_(p.handle_drink_game(action="选杯", arg="1", stream_id="a"))["content"]
        state = logic.load_state(p._state_path, "a")
        drunk = p.menu()[state["game"]["last"]["you"][0]["id"]]
        html = sent[-2][1]
        self.assertIn(drunk.shown[len(drunk.get("emoji", "")):], html)
        self.assertIn("回复" if state["game"]["active"] else "吐", html)
        self.assertEqual(state["sessions"]["a"]["label"], "私聊 …3456")

        class Broken:
            async def html2png(self, html, **kw):
                raise RuntimeError("没有浏览器")

        p._ctx_override.render = Broken()
        self.run_(p.handle_drink_game(action="状态", stream_id="a"))
        self.assertEqual(sent[-1][0], "text")
        self.assertIn("醉度", sent[-1][1])
        del p._ctx_override.send
        out = self.run_(p.handle_feed_item(item="白酒", who="我", stream_id="a"))["content"]
        self.assertIn("对方看不到", out)

    def test_board_hides_unseen_cups(self):
        from feeditems import board, game
        menu = self.make()[0].menu()
        state = logic.load_state(self.base / "none.json", "a")
        state["game"] = game.new_game(menu, random.Random(1))
        data = board.view(state, menu, time.time())
        for cup in state["game"]["cups"]:
            self.assertNotIn(menu[cup["id"]]["name"], board.html(data) + board.text(data))

    def test_mix_controls_which_categories_appear(self):
        from feeditems import game
        p, _ = self.make()
        menu = p.menu()
        rng = random.Random(1)

        def share(mix):
            cups = [c for _ in range(400) for c in game.new_game(menu, rng, mix=mix)["cups"]]
            return sum(menu[c["id"]]["category"] == "七宗罪特调" for c in cups) / len(cups)

        self.assertLess(share(None), 0.25)
        self.assertEqual(share({"酒馆常备": 100, "七宗罪特调": 0, "怪药水": 0}), 0)
        self.assertGreater(share({"酒馆常备": 0, "七宗罪特调": 100, "怪药水": 0}), 0.99)
        self.assertTrue(self.run_(p.webui_mix(mix_json='{"七宗罪特调": 60, "酒馆常备": 40}'))["ok"])
        self.assertIn({"name": "七宗罪特调", "share": 60}, self.run_(p.webui_overview())["mix"])
        self.assertFalse(self.run_(p.webui_mix(mix_json='{"酒馆常备": 0}'))["ok"])
        self.run_(p.webui_mix(mix_json="{}"))
        self.assertIn({"name": "七宗罪特调", "share": 15}, self.run_(p.webui_overview())["mix"])

    def test_history_and_capacity_growth(self):
        from feeditems import game
        p, _ = self.make()
        self.run_(p.webui_capacity(base=60, grow="on"))
        self.run_(p.handle_drink_game(action="开局", stream_id="a"))
        for _ in range(40):
            state = logic.load_state(p._state_path, "a")
            if not state["game"]["active"]:
                break
            game_ = state["game"]
            want = [n for n in (1, 2, 3) if n != game_["bind"].get("her")][:2 if game_["double"]["you"] else 1]
            self.run_(p.handle_drink_game(action="选杯", arg="".join(map(str, want)), stream_id="a"))
        view = self.run_(p.webui_overview())
        self.assertTrue(any("喝了" in line for line in view["history"][0]["events"]))
        self.assertEqual(view["history"][0]["cap_you"], 60)
        self.assertEqual(view["capacity"]["her"], 70)
        self.assertEqual(view["capacity"]["players"][0]["cap"], 70)
        self.assertIn("战绩（共 1 局）", self.run_(p.handle_drink_game(action="记录", stream_id="a"))["content"])
        self.assertIn("还没有", self.run_(p.handle_drink_game(action="记录", stream_id="b"))["content"])
        tol = {"v": 20, "t": time.time() - 4 * 86400}
        self.assertEqual(game.bonus(tol, time.time()), 10)
        self.assertEqual(game.bonus(tol, time.time() + 30 * 86400), 0)
        self.run_(p.webui_capacity(base=200, grow="off"))
        self.assertEqual(self.run_(p.webui_overview())["capacity"], {"base": 200, "grow": False, "her": 200, "players": view["capacity"]["players"] and [{"name": "私聊", "cap": 200}]})

    def test_user_drinks_alone_does_not_touch_her(self):
        p, api = self.make()
        out = self.run_(p.handle_feed_item(item="啤酒", who="我"))
        self.assertIn("对方也喝了", out["content"])
        state = logic.load_state(p._state_path, "")
        self.assertEqual(state["effects"], [])
        self.assertEqual(len(state["user_effects"]), 1)
        self.assertEqual(api.meals, [])
        self.assertGreater(logic.drunk_now(state, time.time()), 0)

    def test_together_affects_both_and_drunk_level_grows(self):
        p, api = self.make()
        self.run_(p.handle_feed_item(item="白酒", who="一起"))
        state = logic.load_state(p._state_path, "")
        self.assertEqual(len(state["effects"]), 1)
        self.assertEqual(len(state["user_effects"]), 1)
        self.assertEqual(api.meals, ["白酒"])
        self.assertIn(logic.drunk_level(logic.drunk_now(state, time.time())), {"上头", "烂醉", "断片"})

    def test_user_may_take_rare_but_she_needs_it_in_bag(self):
        p, _ = self.make()
        self.assertIn("对方也喝了", self.run_(p.handle_feed_item(item="TS药水", who="我"))["content"])
        self.assertIn("黑市才有", self.run_(p.handle_feed_item(item="傲慢·百事可口", who="她"))["content"])
        # 一起 + 稀有 + 她没有 → 只有对方喝
        out = self.run_(p.handle_feed_item(item="洗脑循环", who="一起"))
        self.assertIn("对方也喝了", out["content"])
        self.assertEqual(logic.load_state(p._state_path, "")["effects"], [])

    def test_she_refuses_alcohol_when_too_drunk(self):
        p, api = self.make(bac=0.4)
        out = self.run_(p.handle_feed_item(item="白酒", who="她"))
        self.assertIn("推开", out["content"])
        self.assertEqual(logic.load_state(p._state_path, "")["effects"], [])
        self.assertEqual(api.meals, [])
        # 非酒不受影响
        self.assertIn("你喝下了", self.run_(p.handle_feed_item(item="咖啡", who="她"))["content"])

    def test_water_sobers_user_up(self):
        p, _ = self.make()
        self.run_(p.handle_feed_item(item="白酒", who="我"))
        before = logic.drunk_now(logic.load_state(p._state_path, ""), time.time())
        self.run_(p.handle_feed_item(item="清水", who="我"))
        after = logic.drunk_now(logic.load_state(p._state_path, ""), time.time())
        self.assertLess(after, before)

    def test_emetic_purges_both_sides_then_wears_off(self):
        p, _ = self.make()
        self.run_(p.handle_feed_item(item="红酒", who="一起"))
        self.run_(p.handle_feed_item(item="催吐药", who="一起"))
        state = logic.load_state(p._state_path, "")
        self.assertEqual([e["id"] for e in state["effects"]], ["emetic"])
        self.assertEqual([e["id"] for e in state["user_effects"]], ["emetic"])
        self.assertLess(logic.drunk_now(state, time.time()), 1)
        self.assertEqual((logic.active_effects(state, time.time() + 200), logic.active_effects(state, time.time() + 200, "user")), ([], []))

    def test_emetic_lasts_one_to_three_minutes_and_is_unlimited(self):
        item = MENU["emetic"]
        self.assertTrue(item.purge)
        seen = set()
        for seed in range(40):
            state = logic.load_state(Path(tempfile.mkdtemp()) / "s.json")
            res, minutes = logic.apply_item(state, item, T0, "user", rng=random.Random(seed))
            self.assertEqual(res, "purged")
            seen.add(minutes)
        self.assertEqual(seen, {1, 2, 3})
        # 不限次数：连着吃也每次都生效
        state = logic.load_state(Path(tempfile.mkdtemp()) / "s.json")
        for k in range(4):
            self.assertEqual(logic.apply_item(state, item, T0 + k, "user")[0], "purged")
        self.assertEqual(len(state["effects"]), 1)

    def test_user_drunk_decays(self):
        state = logic.load_state(Path(tempfile.mkdtemp()) / "s.json")
        logic.apply_item(state, MENU["baijiu"], T0, "user", target="user")
        v0 = logic.drunk_now(state, T0)
        self.assertAlmostEqual(logic.drunk_now(state, T0 + 3600), max(0.0, v0 - logic.DRUNK_DECAY_PER_HOUR), places=3)
        self.assertEqual(logic.drunk_level(0), "清醒")
        self.assertEqual(logic.drunk_level(100), "断片")

    def test_hook_injects_user_block(self):
        p, _ = self.make()
        self.run_(p.handle_feed_item(item="红酒", who="我", stream_id="s"))
        out = self.run_(p.on_replyer_before_request(extra_prompt="原", session_id="s"))
        merged = out["modified_kwargs"]["extra_prompt"]
        self.assertIn("对方的酒诡状态", merged)
        self.assertIn("娱乐设定", merged)
        self.assertNotIn("临时说话风格", merged)  # 她自己没喝，不该有她的风格块

    def test_user_layer_add_edit_hide_restore(self):
        user = self.base / "u.json"
        logic.save_user_layer(user, {"items": {"moon": {"id": "moon", "name": "月蚀龙舌兰", "rarity": "rare", "price": 200,
                                                         "effect": "style", "prompt": "你喝了月蚀龙舌兰，说话忽明忽暗。"},
                                                "beer": {"id": "beer", "name": "麦芽啤酒", "abv": 4.5}},
                                     "disabled": ["mint"]})
        menu = logic.load_menu(ROOT / "menu.toml", user)
        self.assertEqual(menu["moon"]["origin"], "custom")
        self.assertEqual(menu["beer"]["name"], "麦芽啤酒")
        self.assertEqual(menu["beer"]["origin"], "edited")
        self.assertEqual(menu["beer"]["food"], "啤酒")  # 没改的字段沿用内置
        self.assertNotIn("mint", menu)

    def test_bad_custom_item_is_skipped_not_fatal(self):
        user = self.base / "u.json"
        logic.save_user_layer(user, {"items": {"bad": {"id": "bad", "name": "坏的", "rarity": "rare"}}, "disabled": []})
        menu = logic.load_menu(ROOT / "menu.toml", user)
        self.assertNotIn("bad", menu)
        self.assertTrue(any("bad" in e for e in logic.menu_errors))

    def test_validate_item_rules(self):
        with self.assertRaises(ValueError):
            logic.validate_item({"id": "a b", "name": "x", "prompt": "p"})
        with self.assertRaises(ValueError):
            logic.validate_item({"id": "x", "name": "x", "effect": "style"})  # 缺 prompt
        with self.assertRaises(ValueError):
            logic.validate_item({"id": "x", "name": "x", "prompt": "p", "abv": 120})
        ok = logic.validate_item({"id": "x", "name": "x", "prompt": "p", "aliases": "甲，乙"})
        self.assertEqual(ok["aliases"], ["甲", "乙"])

    def test_webui_overview_and_edit_flow(self):
        p, _ = self.make()
        view = self.run_(p.webui_overview())
        self.assertTrue(view["ok"])
        self.assertGreaterEqual(len(view["items"]), 36)
        self.assertEqual(view["limits"]["max_minutes"], 30)
        self.assertIn("七宗罪特调", view["categories"])
        saved = self.run_(p.webui_item_save(item_json='{"id":"moon","name":"月蚀龙舌兰","rarity":"rare","price":200,"prompt":"你说话忽明忽暗。"}'))
        self.assertTrue(saved["ok"])
        self.assertIn("moon", p.menu())
        bad = self.run_(p.webui_item_save(item_json='{"id":"x","name":"x","effect":"bogus"}'))
        self.assertFalse(bad["ok"])
        self.assertIn("effect", bad["error"])
        self.assertEqual(self.run_(p.webui_item_reset(item_id="moon"))["message"], "已删除")
        self.assertNotIn("moon", p.menu())
        self.assertIn("隐藏", self.run_(p.webui_item_reset(item_id="mint"))["message"])
        self.assertNotIn("mint", p.menu())
        self.assertEqual([h["id"] for h in self.run_(p.webui_overview())["hidden"]], ["mint"])
        self.assertIn("取消隐藏", self.run_(p.webui_item_reset(item_id="mint"))["message"])
        self.assertIn("mint", p.menu())

    def test_webui_use_bag_clear_and_preview(self):
        p, _ = self.make()
        out = self.run_(p.webui_use(item_id="chili", who="both"))
        self.assertTrue(out["ok"])
        self.assertIn("辣椒", out["preview"])
        self.assertIn("对方的酒诡状态", out["preview"])
        self.assertTrue(self.run_(p.webui_bag(item_id="ts_potion", delta=1))["ok"])
        self.assertTrue(self.run_(p.webui_bag(item_id="ts_potion", delta=1))["ok"])
        self.assertFalse(self.run_(p.webui_bag(item_id="ts_potion", delta=1))["ok"])  # 超过每种上限
        view = self.run_(p.webui_overview())
        self.assertEqual(view["bag"][0]["count"], 2)
        self.assertEqual(len(view["her"]), 1)
        self.run_(p.webui_clear(who="all"))
        view = self.run_(p.webui_overview())
        self.assertEqual((view["her"], view["user"]["effects"]), ([], []))
        self.assertFalse(self.run_(p.webui_use(item_id="nope"))["ok"])

    def test_webui_import_export_roundtrip(self):
        p, _ = self.make()
        self.run_(p.webui_item_save(item_json='{"id":"moon","name":"月蚀龙舌兰","rarity":"rare","price":200,"prompt":"你说话忽明忽暗。"}'))
        text = self.run_(p.webui_menu_export())["text"]
        self.run_(p.webui_item_reset(item_id="moon"))
        self.assertNotIn("moon", p.menu())
        res = self.run_(p.webui_menu_import(menu_json=text))
        self.assertEqual(res["added"], 1)
        self.assertIn("moon", p.menu())
        res = self.run_(p.webui_menu_import(menu_json='{"items": {"a": {"name": "坏"}}}'))
        self.assertEqual(res["added"], 0)
        self.assertEqual(len(res["errors"]), 1)
        self.assertFalse(self.run_(p.webui_menu_import(menu_json="不是json"))["ok"])

    def test_webui_files_are_consistent(self):
        import json, re
        spec = json.loads((ROOT / "webui.json").read_text(encoding="utf-8"))
        page = spec["pages"][0]
        self.assertTrue((ROOT / page["entry"]).exists())
        for group in ("queries", "actions"):
            for name, entry in page[group].items():
                self.assertTrue(hasattr(plugin_mod.FeedItemsPlugin, entry["api"]), entry["api"])
        html = (ROOT / page["entry"]).read_text(encoding="utf-8")
        used = set(re.findall(r'call\("(?:query|action)", "(\w+)"', html))
        self.assertTrue(used <= set(page["queries"]) | set(page["actions"]), used - set(page["queries"]) - set(page["actions"]))


class DrunkLevelTests(unittest.TestCase):
    def test_level_covers_values_above_100(self):
        self.assertEqual(logic.drunk_level(120), "断片")


class ModeTests(unittest.TestCase):
    def setUp(self):
        from feeditems import game
        self.game, self.menu = game, MENU

    def test_roulette_first_move_is_drawn(self):
        starts = [self.game.new_game(self.menu, random.Random(s), mode="roulette") for s in range(200)]
        hers = sum(any("她先手" in n for n in g["notes"]) for g in starts)
        self.assertTrue(70 < hers < 130, hers)
        self.assertTrue(all(g["turn"] == "you" for g in starts if g["active"]))

    def test_both_modes_always_finish_with_random_play(self):
        for mode in ("cups", "roulette"):
            for seed in range(300):
                rng = random.Random(seed)
                g = self.game.new_game(self.menu, rng, mode=mode)
                for _ in range(300):
                    if not g["active"]:
                        break
                    hand = g["hand"]["you"]
                    if hand and rng.random() < 0.5:
                        self.game.play_card(g, self.menu, rng.choice(hand), rng.randint(1, len(g["cups"])), rng)
                    elif mode == "roulette":
                        self.game.act(g, self.menu, rng.choice(["self", "serve"]), rng)
                    else:
                        free = [n for n in (1, 2, 3) if n != g["bind"].get("her")]
                        self.game.choose(g, self.menu, rng.sample(free, 2 if g["double"]["you"] else 1), rng)
                self.assertFalse(g["active"], (mode, seed))

    def make_game(self, mode):
        g = self.game.new_game(self.menu, random.Random(1), cap=500, mode=mode)
        g["hand"] = {"you": list(self.game.CARDS), "her": []}
        g.update(you=0.0, her=0.0, turn="you", fish={"you": False, "her": False}, double={"you": False, "her": False}, bind={})
        g.get("rack", {}).update(poured=0, drunk=0)
        return g

    def test_cards(self):
        g = self.make_game("roulette")
        g["you"] = 200.0
        self.game.play_card(g, self.menu, "洗脸")
        self.assertEqual(g["you"], 117)
        was = self.game.is_strong(self.menu, g["cups"][0])
        self.game.play_card(g, self.menu, "调包", 1)
        self.assertNotEqual(self.game.is_strong(self.menu, g["cups"][0]), was)
        self.game.play_card(g, self.menu, "查验", 2)
        self.assertTrue(g["cups"][1]["you"])
        self.game.play_card(g, self.menu, "养鱼")
        self.assertEqual((g["turn"], g["rack"]["poured"], g["last"]["you"][0]["id"]), ("you", 1, ""))

    def test_bind_and_double(self):
        g = self.make_game("cups")
        self.game.play_card(g, self.menu, "劝酒", 3)
        self.game.play_card(g, self.menu, "双杯")
        third = g["cups"][2]["id"]
        _, (mine, hers), _ = self.game.choose(g, self.menu, [1], random.Random(3))
        self.assertEqual((len(mine), len(hers)), (1, 2))
        self.assertIn(third, hers)

    def test_roulette_self_light_keeps_turn(self):
        g = self.make_game("roulette")
        light = next(i for i in self.menu.values() if 0 < i.abv < self.game.STRONG_ABV)
        g["cups"] = [{"id": light["id"], "you": False, "her": False}] * 3
        _, (mine, hers), _ = self.game.act(g, self.menu, "self", random.Random(1))
        self.assertEqual((len(mine), len(hers), g["turn"]), (1, 0, "you"))
        self.game.act(g, self.menu, "serve", random.Random(1))
        self.assertTrue(g["last"]["her"])

    def test_off_mode_blocks_games(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = plugin_mod.FeedItemsPlugin()
        p.set_plugin_config({"plugin": {"enabled": True, "config_version": "2.2.0"}})
        p._ctx_override = types.SimpleNamespace(logger=types.SimpleNamespace(info=lambda *a: None, warning=lambda *a: None, debug=lambda *a: None))
        base = Path(tmp.name)
        p._weave, p._state_path, p._user_menu_path = base / "m.db", base / "s.json", base / "u.json"
        self.assertEqual(asyncio.run(p.webui_overview())["play_mode"], "cups")
        asyncio.run(p.webui_mode(mode="off"))
        self.assertIn("关掉了", asyncio.run(p.handle_drink_game(action="开局", stream_id="a"))["content"])
        asyncio.run(p.webui_mode(mode="roulette"))
        asyncio.run(p.webui_game(action="开局"))
        asyncio.run(p.webui_game(action="自己喝"))
        self.assertEqual(logic.load_state(p._state_path, "webui")["game"]["mode"], "roulette")


class GameTests(unittest.TestCase):
    def setUp(self):
        from feeditems import game
        self.game = game
        self.menu = MENU

    def test_new_game_deals_three_cups_with_valid_strong_count(self):
        counts = set()
        for seed in range(300):
            g = self.game.new_game(self.menu, random.Random(seed))
            self.assertEqual(len(g["cups"]), 3)
            counts.add(sum(1 for c in g["cups"] if self.menu[c["id"]].abv >= self.game.STRONG_ABV))
        self.assertEqual(counts, {0, 1, 2, 3})

    def test_choose_updates_meters_and_deals_next_round(self):
        g = self.game.new_game(self.menu, random.Random(1))
        text, (you, her), over = self.game.choose(g, self.menu, [1], random.Random(2))
        self.assertEqual(len(you), 1)
        self.assertEqual(len(her), 1)
        self.assertAlmostEqual(g["you"], self.menu[you[0]].abv)
        if not over:
            self.assertEqual(g["round"], 2)
            self.assertTrue(g["active"])

    def test_game_ends_when_someone_reaches_cap(self):
        g = self.game.new_game(self.menu, random.Random(3), cap=1)
        text, _, over = self.game.choose(g, self.menu, [1], random.Random(4))
        self.assertTrue(over)
        self.assertFalse(g["active"])
        self.assertIn(g["result"], {"you", "her", "tie"})

    def test_bad_picks_rejected_and_inactive_game_handled(self):
        g = self.game.new_game(self.menu, random.Random(6))
        self.assertIn("1 个杯号", self.game.choose(g, self.menu, [4], random.Random(1))[0])
        self.assertIn("没有进行中", self.game.choose(None, self.menu, [1])[0])
        self.assertIn("没有进行中", self.game.status(None, self.menu))

    def test_plugin_tool_and_webui_flow(self):
        tmp = tempfile.TemporaryDirectory()
        base = Path(tmp.name)
        p = plugin_mod.FeedItemsPlugin()
        p.set_plugin_config({"plugin": {"enabled": True, "config_version": "2.0.0"}, "accident": {"enabled": True, "min_gap_hours": 2.0, "mean_hours": 3.0}, "market": {"enabled": True}, "body": {"link_enabled": True, "max_bac": 0.25}})
        p._ctx_override = types.SimpleNamespace(api=Api(), logger=types.SimpleNamespace(info=lambda *a: None, warning=lambda *a: None, debug=lambda *a: None))
        p._weave, p._state_path, p._user_menu_path = base / "m.sqlite3", base / "s.json", base / "u.json"
        run = asyncio.run
        self.assertIn("开始", run(p.handle_drink_game(action="开局"))["content"])
        self.assertIn("第 1 回合", run(p.handle_drink_game(action="状态"))["content"])
        self.assertIn("私聊", run(p.handle_drink_game(action="开局", group_id="1"))["content"])
        self.assertFalse(run(p.webui_overview())["game"]["active"])  # 聊天里的局不进界面
        out = run(p.handle_drink_game(action="选杯", arg="2"))["content"]
        self.assertIn("喝了2号杯", out)
        self.assertIn("结束", run(p.handle_drink_game(action="结束"))["content"])
        run(p.webui_game(action="开局"))
        view = run(p.webui_overview())["game"]
        self.assertTrue(view["active"] and view["round"] == 1)
        self.assertIn("没有进行中", run(p.handle_drink_game(action="结束"))["content"])
        tmp.cleanup()


class FeatureTests(unittest.TestCase):
    """2.2：联动与黑市默认关闭、重置、精简新增、统一效果、鱼八股酒。"""

    setUp, tearDown, make, run_ = (DrinksTests.setUp, DrinksTests.tearDown, DrinksTests.make, DrinksTests.run_)

    def make_off(self):
        p, api = self.make()
        p.set_plugin_config({"plugin": {"enabled": True, "config_version": "2.1.0"}})
        return p, api

    def test_defaults_are_off(self):
        p, _ = self.make_off()
        self.assertFalse(p.config.market.enabled)
        self.assertFalse(p.config.body.link_enabled)

    def test_market_off_never_touches_weave_and_allows_rare_directly(self):
        p, api = self.make_off()
        self.run_(p.tick(datetime.now().astimezone()))
        with self.store.db:
            self.assertEqual([r for r in self.store.db.execute("select 1 from records where category='place'")], [])
        self.assertIn("没有背包", self.run_(p.handle_use_own_item(item=""))["content"])
        out = self.run_(p.handle_feed_item(item="TS药水", who="她"))["content"]
        self.assertIn("喝下", out)
        self.assertFalse(self.run_(p.webui_overview())["features"]["market"])

    def test_body_off_never_calls_body(self):
        p, api = self.make_off()
        self.run_(p.handle_feed_item(item="白酒", who="她"))
        self.assertEqual([c for c in getattr(api, "calls", []) if "body-emulator" in str(c)], [])
        self.assertIsNone(self.run_(p.body_snapshot()))

    def test_fish_wine_bypasses_limits(self):
        fish = MENU["fish_wine"]
        self.assertTrue(fish.bypass)
        self.assertIn("这账我认", fish["prompt"])
        state = logic.load_state(self.base / "x.json")
        for iid in ("chili", "coffee"):
            logic.apply_item(state, MENU[iid], T0, "user")
        self.assertEqual(logic.apply_item(state, MENU["catnip"], T0, "user")[0], "full")
        self.assertEqual(logic.apply_item(state, fish, T0, "user")[0], "started")
        self.assertEqual(logic.apply_item(state, MENU["catnip"], T0, "user")[0], "full")  # 仍只有两个常规名额

    def test_user_prompt_is_gone_and_effect_is_unified(self):
        self.assertNotIn("user_prompt", logic.FIELDS)
        self.assertTrue(all("user_prompt" not in i for i in MENU.values()))
        state = logic.load_state(self.base / "y.json")
        logic.apply_item(state, MENU["sin_wrath"], T0, "user", target="user")
        self.assertIn(MENU["sin_wrath"]["flavor"], logic.user_block(state, T0 + 1))
        self.assertIn("苏卡不列", MENU["sin_wrath"]["prompt"])

    def test_save_autogenerates_id_and_default_price(self):
        p, _ = self.make()
        out = self.run_(p.webui_item_save(item_json='{"name":"月蚀","rarity":"rare","prompt":"你说话忽明忽暗。"}'))
        self.assertTrue(out["ok"] and out["id"].startswith("my_"))
        self.assertEqual(p.menu()[out["id"]]["price"], 80)

    def test_menu_reset_restores_builtin_keeps_custom_and_backs_up(self):
        p, _ = self.make()
        self.run_(p.webui_item_save(item_json='{"id":"mint","name":"薄荷糖","prompt":"你酸到不行。"}'))
        self.run_(p.webui_item_save(item_json='{"id":"mine","name":"我的酒","prompt":"你很快乐。"}'))
        self.assertEqual(p.menu()["mint"]["prompt"], "你酸到不行。")
        out = self.run_(p.webui_menu_reset())
        self.assertTrue(out["ok"])
        self.assertNotEqual(p.menu()["mint"]["prompt"], "你酸到不行。")
        self.assertIn("mine", p.menu())
        self.assertTrue((self.base / "menu.user.backup.json").exists())
        self.assertIn("没有要还原", self.run_(p.webui_menu_reset())["message"])


if __name__ == "__main__":
    unittest.main()
