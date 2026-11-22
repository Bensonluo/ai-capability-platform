"""Synthetic receipt generator for the cv-order-recognizer golden set.
Draws receipt images (order no / date / vendor / items / paid amount) and
writes matching ground truth to labels.json.
"""

from __future__ import annotations

import argparse
import json
import random
from datetime import date, timedelta
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT_PATH = "/System/Library/Fonts/STHeiti Medium.ttc"

VENDORS = [
    "康泰大药房(旗舰店)",
    "民生药店(高新店)",
    "泽康医疗器械专营店",
    "百姓缘药品超市",
]
ITEMS = [
    "感冒灵颗粒",
    "维生素 C 泡腾片",
    "医用外科口罩",
    "阿莫西林胶囊",
    "体温计",
]


def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONT_PATH, size)


def draw_receipt(seed: int, out_png: Path, quality: str = "normal") -> dict:
    rng = random.Random(seed)
    W, H = 640, 760
    img = Image.new("RGB", (W, H), (250, 250, 248))
    d = ImageDraw.Draw(img)

    order_no = "OD" + "".join(rng.choices("0123456789", k=14))
    order_date = date(2026, 1, 1) + timedelta(days=rng.randint(0, 320))
    date_iso = order_date.isoformat()
    vendor = rng.choice(VENDORS)
    item = rng.choice(ITEMS)
    total = round(rng.uniform(20, 500), 2)

    d.text((W // 2, 40), "订单小票", font=_font(34), fill=(20, 20, 20), anchor="mm")
    rows = [
        (110, f"订单编号：{order_no}", 22),
        (155, f"下单日期：{order_date.year}年{order_date.month}月{order_date.day}日", 22),
        (215, f"商户名称：{vendor}", 24),
        (280, f"商品名称：{item}", 22),
        (325, f"数量：1          实付：¥{total:.2f}", 22),
        (420, f"实付金额：¥{total:.2f}", 28),
        (500, "支付方式：微信支付", 20),
        (545, f"交易单号：{''.join(rng.choices('0123456789', k=18))}", 18),
        (590, "本小票作为购药凭证，请妥善保存", 18),
    ]
    for y, text, size in rows:
        d.text((55, y), text, font=_font(size), fill=(30, 30, 30))
    d.text((W - 55, 660), "------ 完 ------", font=_font(18), fill=(120, 120, 120), anchor="rm")

    if quality == "low":
        img = img.resize((W // 3, H // 3)).resize((W, H))
        noise = Image.effect_noise((W, H), 45).convert("L")
        img = Image.blend(img, noise.convert("RGB"), 0.3)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png)
    return {
        "image": out_png.name,
        "quality": quality,  # explicit bad-case annotation (handoff item 5)
        "fields": {
            "order_no": order_no,
            "order_date": date_iso,
            "vendor": vendor,
            "total_amount": f"{total:.2f}",
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="eval/samples", help="output directory")
    ap.add_argument("--n", type=int, default=6)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    out = Path(args.out)
    labels = []
    for i in range(args.n):
        quality = "low" if i == args.n - 1 else "normal"
        labels.append(draw_receipt(args.seed + i, out / f"receipt_{i:02d}.png", quality))
    (out / "labels.json").write_text(
        json.dumps(labels, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"generated {len(labels)} receipt samples -> {out}")


if __name__ == "__main__":
    main()
