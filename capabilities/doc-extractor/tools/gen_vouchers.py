"""Synthetic document generator for the doc-extractor golden set.
Draws vouchers images and writes
ground truth to labels JSON.
"""
from __future__ import annotations

import argparse
import json
import random
from datetime import datetime, timedelta
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT_PATH = "/System/Library/Fonts/STHeiti Medium.ttc"
MERCHANTS = ["康泰大药房(旗舰店)", "民生药店(高新店)", "百姓缘药品超市"]
CHANNELS = ["零钱", "招商银行(1234)", "工商银行(6789)"]


def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONT_PATH, size)


def draw_voucher(seed: int, out_png: Path, quality: str = "normal") -> dict:
    rng = random.Random(seed)
    W, H = 720, 640
    img = Image.new("RGB", (W, H), (218, 229, 218))
    d = ImageDraw.Draw(img)

    pay_dt = datetime(2026, 1, 1) + timedelta(days=rng.randint(0, 330), minutes=rng.randint(0, 1400))
    pay_time = pay_dt.strftime("%Y-%m-%d %H:%M")
    merchant = rng.choice(MERCHANTS)
    total = round(rng.uniform(20, 800), 2)
    voucher_no = "420000" + pay_dt.strftime("%Y%m%d") + "".join(rng.choices("0123456789", k=20))
    channel = rng.choice(CHANNELS)

    d.rectangle([(40, 40), (W - 40, H - 40)], outline=(170, 195, 170), width=2)
    d.text((W // 2, 90), "支付凭证", font=_font(30), fill=(24, 90, 60), anchor="mm")
    d.text((W // 2, 160), f"¥{total:.2f}", font=_font(44), fill=(24, 90, 60), anchor="mm")
    rows = [
        (245, f"商户全称：{merchant}", 22),
        (295, f"支付时间：{pay_time}", 22),
        (345, f"支付方式：{channel}", 22),
        (395, f"交易单号：{voucher_no}", 17),
    ]
    for y, text, size in rows:
        d.text((80, y), text, font=_font(size), fill=(40, 40, 40))

    if quality == "low":
        img = img.resize((W // 3, H // 3)).resize((W, H))
        noise = Image.effect_noise((W, H), 42).convert("L")
        img = Image.blend(img, noise.convert("RGB"), 0.28)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png)
    return {
        "image": out_png.name,
        "doc_type": "payment_voucher",
        "quality": quality,  # explicit bad-case annotation
        "fields": {
            "pay_time": pay_time,
            "merchant": merchant,
            "total_amount": f"{total:.2f}",
            "voucher_no": voucher_no,
            "pay_channel": channel,
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="eval/samples", help="output directory")
    ap.add_argument("--n", type=int, default=5)
    ap.add_argument("--seed", type=int, default=201)
    args = ap.parse_args()

    out = Path(args.out)
    labels = []
    for i in range(args.n):
        quality = "low" if i == args.n - 1 else "normal"
        labels.append(draw_voucher(args.seed + i, out / f"voucher_{i:02d}.png", quality))
    (out / "labels_payment_voucher.json").write_text(
        json.dumps(labels, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"generated {len(labels)} payment voucher samples -> {out}")


if __name__ == "__main__":
    main()
