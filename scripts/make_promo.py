"""生成市场宣传图 docs/promo.jpg（1600x800，原创排版，不含任何第三方素材）。用法：python make_promo.py   需要 Pillow 与 Windows 微软雅黑。"""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
W, H = 1600, 800
FONT = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_R = r"C:\Windows\Fonts\msyh.ttc"
f = lambda p, s: ImageFont.truetype(p, s)

bg = Image.new("RGB", (W, H), "#1E132B")
d = ImageDraw.Draw(bg)
for y in range(H):  # 竖向渐变：深紫 -> 暗酒红
    t = y / H
    d.line([(0, y), (W, y)], fill=(int(30 + 40 * t), int(19 + 6 * t), int(43 + 5 * t)))
glow = Image.new("RGB", (W, H), (0, 0, 0))
ImageDraw.Draw(glow).ellipse((-200, 120, 760, 1000), fill=(255, 90, 160))
glow = glow.filter(ImageFilter.GaussianBlur(170))
bg = Image.blend(bg, Image.eval(glow, lambda v: v), 0.0)
bg = Image.composite(Image.new("RGB", (W, H), (255, 90, 160)), bg, glow.convert("L").point(lambda v: int(v * 0.35)))
d = ImageDraw.Draw(bg)

icon = Image.open(ROOT / "icon.png").convert("RGBA").resize((200, 200))
mask = Image.new("L", (200, 200), 0)
ImageDraw.Draw(mask).rounded_rectangle((0, 0, 199, 199), 44, fill=255)
bg.paste(icon, (90, 110), mask)
d.text((330, 110), "麦麦的酒", font=f(FONT, 104), fill="#FFF3F8")
d.text((334, 240), "私聊请她喝一杯，说话风格就变了", font=f(FONT_R, 36), fill="#FFB8D6")
tags = ["请她喝 · 陪她喝", "醉度与七宗罪特调", "盲盖对局小游戏", "WebUI 酒单管理"]
x, y = 94, 400
for i, t in enumerate(tags):
    w = d.textlength(t, font=f(FONT_R, 30)) + 44
    if i == 2:
        x, y = 94, 482
    d.rounded_rectangle((x, y, x + w, y + 62), 31, fill="#3A2150", outline="#FF7FB5", width=2)
    d.text((x + 22, y + 10), t, font=f(FONT_R, 30), fill="#FFE3EF")
    x += w + 18
d.text((94, 580), "装上即用", font=f(FONT_R, 34), fill="#E3D3F2")
d.text((94, 635), "可联动插件：经济系统-麦织；身体系统-麦麦身体", font=f(FONT_R, 30), fill="#C9B5E0")
d.text((94, 695), "全部为虚构的聊天设定，不涉及真实药物", font=f(FONT_R, 26), fill="#8E7AA8")

def bubble(x, y, w, h, text, me, tail):
    fill, ink = ("#FF7FB5", "#2A1020") if me else ("#F6EEFA", "#2A1A3A")
    d.rounded_rectangle((x, y, x + w, y + h), 36, fill=fill)
    d.text((x + 34, y + (h - 38) // 2 - 4), text, font=f(FONT_R, 36), fill=ink)
    d.text((x + (w - 44 if me else 14), y + h + 6), tail, font=f(FONT_R, 20), fill="#8E7AA8")

bubble(990, 90, 520, 100, "给你来杯红酒，干杯～", True, "我")
bubble(950, 240, 570, 100, "唔……脸有点热，再来一杯？", False, "麦麦 · 微醺")
bubble(1230, 390, 280, 100, "开一局", True, "我")
bubble(950, 540, 570, 100, "那我选 2 号杯，你可别偷看～", False, "麦麦")
d.text((950, 700), "喝下后风格最长持续 30 分钟，自然醒酒", font=f(FONT_R, 26), fill="#C9B5E0")
bg.save(ROOT / "docs" / "promo.jpg", quality=90)
print("OK", (ROOT / "docs" / "promo.jpg").stat().st_size)
