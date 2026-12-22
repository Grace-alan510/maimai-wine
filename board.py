"""游戏面板：像游戏机一样把“你喝了什么、手里有什么、打到第几回合、现在该怎么演”直接发给对方。

纯函数，只拼 HTML / 文字，不发送。view() 整理数据，html() 画图，text() 是画图失败时的兜底。
只放对方该知道的东西：没开的杯子是什么酒不放。
"""
from __future__ import annotations

from html import escape

from . import game as dgame
from . import logic

CARD_HELP = {"劝酒": "“劝酒 3”指定她喝哪杯", "双杯": "让她喝两杯", "养鱼": "这回合选的那杯不喝",
             "查验": "“查验 2”偷看一杯", "调包": "“调包 2”烈淡对换", "洗脸": "醉度降酒量的 1/6"}
def card_help(card, mode):
    return "假装喝掉下一杯，仍是你的回合" if card == "养鱼" and mode == "roulette" else CARD_HELP[card]


RESULT = {"you": "你赢了！她吐了", "her": "她赢了，你吐了", "tie": "两人一起吐了，平局"}


def _cup(menu, row):
    item = menu.get(row["id"])
    if not item:  # 养鱼：这杯根本没喝
        return {"cup": row["cup"], "name": "养鱼（没喝，不知道是什么）", "emoji": "🐟", "abv": None, "flavor": ""}
    return {"cup": row["cup"], "name": item["name"], "emoji": item.get("emoji", ""), "abv": item.abv,
            "flavor": str(item.get("flavor") or item.get("prompt") or "")}


def view(state, menu, now_ts):
    """当前会话里对方能看到的一切。"""
    game = state.get("game")
    effects = [{"name": e["name"], "emoji": e.get("emoji", ""), "flavor": e.get("flavor") or e.get("prompt", ""),
                "left": max(1, int((e["expire_ts"] - now_ts) // 60))}
               for e in logic.active_effects(state, now_ts, "user")]
    drunk = logic.drunk_now(state, now_ts)
    out = {"effects": effects, "drunk": int(drunk), "level": logic.drunk_level(drunk), "game": None}
    if not game or "mode" not in game:
        return out
    last = game.get("last") or {}
    cups = []
    for n, cup in enumerate(game["cups"], 1):
        item = menu.get(cup["id"]) if cup["you"] else None
        cups.append({"n": n, "seen": {"name": item["name"], "abv": item.abv} if item else None})
    out["game"] = {
        "mode": game["mode"], "active": bool(game.get("active")), "round": game["round"], "caps": dgame.caps(game),
        "you": int(game["you"]), "her": int(game["her"]), "result": game.get("result", ""),
        "cups": cups if game.get("active") else [], "rack": dgame.rack_text(game),
        "hand": list(game["hand"]["you"]), "her_cards": len(game["hand"]["her"]),
        "bound": game["bind"].get("you"), "her_bound": game["bind"].get("her"),
        "double": bool(game["double"]["you"]), "her_double": bool(game["double"]["her"]),
        "fish": bool(game["fish"]["you"]), "notes": list(game.get("notes", [])),
        "last": {"round": last.get("round", 0),
                 "you": [_cup(menu, r) for r in last.get("you", [])],
                 "her": [_cup(menu, r) for r in last.get("her", [])]} if last else None,
    }
    return out


def next_step(v):
    g = v["game"]
    if not g:
        return "说“开一局”玩酒诡对局"
    if not g["active"]:
        return "说“再来一局”继续"
    if g["mode"] == "roulette":
        return "回复“自己喝”或“敬你”（也可以先出卡）"
    if g["double"]:
        return "你要喝两杯：回复两个杯号" + (f"（其中必须有 {g['bound']} 号）" if g["bound"] else "")
    if g["bound"]:
        return f"她劝你喝 {g['bound']} 号杯：回复“喝”（也可以先出卡）"
    return "回复杯号选酒，如“我喝 2 号”（也可以先出卡）"


def text(v):
    lines = []
    g = v["game"]
    if g:
        lines += g["notes"]
        if g["last"]:
            for c in g["last"]["you"]:
                if c["flavor"]:
                    lines.append(f"这样演：{c['name']}，{c['flavor']}")
        lines.append(f"醉度 你 {g['you']}/{g['caps']['you']}，她 {g['her']}/{g['caps']['her']}")
        if g["active"]:
            lines.append(g["rack"])
            lines += [f"你查验过 {c['n']} 号：{c['seen']['name']} {c['seen']['abv']:g}度" for c in g["cups"] if c["seen"]]
            lines.append("你的手牌：" + ("、".join(f"{c}（{card_help(c, g['mode'])}）" for c in g["hand"]) or "无") + f"；她有 {g['her_cards']} 张")
        elif g["result"]:
            lines.append(RESULT[g["result"]])
    for e in v["effects"]:
        lines.append(f"你现在要这样演（还剩 {e['left']} 分钟）：{e['emoji']}{e['name']}，{e['flavor']}")
    if not g:
        lines.append(f"你的醉度 {v['drunk']}/100（{v['level']}）")
    lines.append("▶ " + next_step(v))
    return "\n".join(lines)


CSS = """
*{box-sizing:border-box;margin:0;padding:0}
body{width:640px;background:#150b18;color:#f1e8dc;font:20px/1.45 "Microsoft YaHei","Noto Sans CJK SC",sans-serif}
#b{padding:22px 24px 20px;background:radial-gradient(ellipse 420px 300px at 50% 0,#4a1640 0,#150b18 100%)}
.top{display:flex;justify-content:space-between;align-items:center;margin-bottom:16px}
.tag{background:#ff2e7e;color:#fff;font-weight:900;font-size:24px;padding:4px 30px 4px 18px;clip-path:polygon(0 8%,100% 0,93% 52%,100% 100%,2% 92%)}
.round{background:#f1e8dc;color:#150b18;font:900 22px Bahnschrift,Impact,"Microsoft YaHei",sans-serif;padding:3px 20px 3px 30px;clip-path:polygon(6% 0,100% 8%,97% 100%,0 90%,7% 50%)}
.score{display:grid;grid-template-columns:1fr 1fr;border:3px solid #6a3560;background:#1f0f22}
.side{padding:10px 16px}.side+.side{border-left:3px solid #6a3560}
.who{font-size:16px;color:#c9a9c0}
.num{font:900 52px/1.1 Bahnschrift,Impact,sans-serif}.num small{font-size:22px;color:#8d6b86}
.bar{height:12px;background:#38203a;margin-top:4px}.bar i{display:block;height:100%}
.log{font-size:18px;background:#1f0f22;border:2px dashed #6a3560;padding:8px 14px;margin-top:12px}
.cards{display:flex;gap:10px;flex-wrap:wrap}
.card{width:140px;background:#f1e8dc;color:#2a1430;border:4px solid #ff2e7e;border-radius:10px;padding:6px 8px;text-align:center}
.card b{display:block;font-size:22px}.card span{font-size:13px;color:#6a3560}
h3{font-size:17px;color:#ff9ecb;margin:18px 0 8px}
.shelf{display:flex;justify-content:center;gap:var(--gap,40px);background:linear-gradient(#0000 176px,#8a5a3c 176px,#4a2b22 188px,#0000 188px);padding:0 20px}
.bt{width:128px;text-align:center}.bt svg{display:block;width:100%;height:auto}
.cap{font-size:15px;min-height:44px;padding-top:6px;color:#e6cbdd}
.row{display:flex;gap:12px;align-items:flex-start;background:#2a1430;border-left:6px solid #ff2e7e;padding:10px 14px;margin-bottom:8px}
.row.her{border-left-color:#b52fd0}.row .e{font-size:34px;line-height:1.2}.row b{font-size:22px}
.sub{font-size:16px;color:#c9a9c0}
.act{font-size:20px;color:#fff}
.win{margin-top:14px;text-align:center;font-weight:900;font-size:30px;background:#ff2e7e;color:#fff;padding:8px;clip-path:polygon(0 10%,100% 0,97% 100%,2% 92%)}
.next{margin-top:18px;text-align:center;background:#f1e8dc;color:#150b18;font-weight:900;padding:8px;font-size:21px}
"""


def bottle(n, seen=False):
    """一只盲盖酒瓶（原创 SVG）：宝石瓶塞、鎏金颈环、切面瓶身、号码铭牌。酒液是酒红色；查验过的换成琥珀金。"""
    hi, mid, lo = ("#ffedbb", "#e8a12e", "#6b3506") if seen else ("#ff9fb0", "#a8123a", "#3a0412")
    k = f"b{n}{int(seen)}"
    body = "M50 62 C50 74 18 78 14 104 L14 168 Q14 182 30 184 L90 184 Q106 182 106 168 L106 104 C102 78 70 74 70 62 Z"
    return (f'<svg viewBox="0 0 120 188" xmlns="http://www.w3.org/2000/svg" aria-hidden="true"><defs>'
            f'<linearGradient id="{k}l" x1="0" x2="1"><stop offset="0" stop-color="{lo}"/><stop offset=".38" stop-color="{mid}"/>'
            f'<stop offset=".72" stop-color="{mid}"/><stop offset="1" stop-color="{lo}"/></linearGradient>'
            f'<linearGradient id="{k}g" x1="0" x2="1"><stop offset="0" stop-color="#8a5a18"/><stop offset=".45" stop-color="#ffe29a"/>'
            f'<stop offset="1" stop-color="#8a5a18"/></linearGradient></defs>'
            f'<ellipse cx="60" cy="183" rx="50" ry="5" fill="#000" opacity=".45"/>'
            f'<path d="{body}" fill="#2b0710" stroke="{hi}" stroke-opacity=".55" stroke-width="2.5"/>'
            f'<path d="M19 106 Q40 98 60 106 T101 106 L101 167 Q101 178 89 179 L31 179 Q19 178 19 167 Z" fill="url(#{k}l)"/>'
            f'<path d="M36 106 L30 178 M84 106 L90 178" stroke="{lo}" stroke-width="1.5" opacity=".7"/>'
            f'<path d="M25 100 Q22 136 26 170" stroke="#fff" stroke-width="5" stroke-linecap="round" fill="none" opacity=".45"/>'
            f'<path d="M95 112 L95 150" stroke="#fff" stroke-width="2" stroke-linecap="round" opacity=".3"/>'
            f'<rect x="49" y="32" width="22" height="34" fill="#4a0b1c" stroke="{hi}" stroke-opacity=".55" stroke-width="2"/>'
            f'<rect x="45" y="56" width="30" height="8" rx="3" fill="url(#{k}g)"/><rect x="44" y="28" width="32" height="9" rx="3" fill="url(#{k}g)"/>'
            f'<path d="M60 2 L74 16 L60 28 L46 16 Z" fill="{mid}" stroke="url(#{k}g)" stroke-width="3"/><path d="M60 6 L53 16 L60 17 Z" fill="#fff" opacity=".6"/>'
            f'<path d="M60 113 L86 128 L86 156 L60 171 L34 156 L34 128 Z" fill="#f4e7d3" stroke="url(#{k}g)" stroke-width="4"/>'
            f'<text x="60" y="156" text-anchor="middle" font-family="Georgia,\'Times New Roman\',serif" font-weight="700" font-size="40" fill="#4a0413">{n}</text></svg>')


def _meter(label, value, cap, color):
    return (f'<div class="side"><div class="who">{label}</div><div class="num">{value}<small> / {cap}</small></div>'
            f'<div class="bar"><i style="width:{min(100, value * 100 // max(1, cap))}%;background:{color}"></i></div></div>')


def _drink(c, mine, wheel):
    extra = f'<div class="act">这样演：{escape(c["flavor"])}</div>' if mine and c["flavor"] else ""
    deg = "" if c["abv"] is None else f' {c["abv"]:g} 度'
    return (f'<div class="row{"" if mine else " her"}"><div class="e">{escape(c["emoji"])}</div><div>'
            f'<div class="sub">{"你" if mine else "她"}{"喝的" if wheel else "的 %s 号杯" % c["cup"]}</div><b>{escape(c["name"])}</b>{deg}{extra}</div></div>')


def html(v):
    g = v["game"]
    title = "麦麦的酒" if not g else "轮盘对局" if g["mode"] == "roulette" else "酒诡对局"
    out = [f'<div class="top"><div class="tag">{title}</div>']
    if g:
        out.append(f'<div class="round">ROUND {g["round"]}</div>')
    out.append("</div>")
    if g:
        out.append('<div class="score">' + _meter("她的醉度", g["her"], g["caps"]["her"], "#b52fd0")
                   + _meter("你的醉度", g["you"], g["caps"]["you"], "#f2a63a") + "</div>")
        if g["last"]:
            out += [_drink(c, False, g["mode"] == "roulette") for c in g["last"]["her"][-3:]]
            out += [_drink(c, True, g["mode"] == "roulette") for c in g["last"]["you"][-3:]]
        if g["notes"]:
            out.append('<div class="log">' + "<br>".join(escape(n) for n in g["notes"]) + "</div>")
        if g["active"]:
            width = 6 * 128 if len(g["cups"]) > 4 else 0
            out.append(f'<h3>{escape(g["rack"])}</h3><div class="shelf"' + (' style="--gap:0px;padding:0"' if width else "") + ">")
            for cup in g["cups"]:
                s = cup["seen"]
                cap = f'{escape(s["name"])}<br>{s["abv"]:g} 度' if s else "未知"
                size = ' style="width:98px"' if width else ""
                out.append(f'<div class="bt"{size}>{bottle(cup["n"], bool(s))}<div class="cap">{cap}</div></div>')
            out.append(f'</div><h3>你的手牌（她有 {g["her_cards"]} 张）</h3>')
            out.append('<div class="cards">' + "".join(
                f'<div class="card"><b>{c}</b><span>{card_help(c, g["mode"])}</span></div>' for c in g["hand"]) + "</div>"
                       if g["hand"] else '<div class="sub">手里没有卡。</div>')
        elif g["result"]:
            out.append(f'<div class="win">{RESULT[g["result"]]}</div>')
    else:
        out.append('<div class="score">' + _meter("你的醉度", v["drunk"], 100, "#f2a63a")
                   + f'<div class="side"><div class="who">现在算是</div><div class="num">{v["level"]}</div></div></div>')
    if v["effects"]:
        out.append("<h3>你身上的酒劲</h3>")
        for e in v["effects"]:
            out.append(f'<div class="row"><div class="e">{escape(e["emoji"])}</div><div><b>{escape(e["name"])}</b> '
                       f'<span class="sub">还剩 {e["left"]} 分钟</span><div class="act">这样演：{escape(e["flavor"])}</div></div></div>')
    out.append(f'<div class="next">▶ {next_step(v)}</div>')
    return f'<!DOCTYPE html><html><head><meta charset="utf-8"><style>{CSS}</style></head><body><div id="b">{"".join(out)}</div></body></html>'
