"""Synthetic document generator for the doc-extractor golden set.
Draws bank slips images and writes
ground truth to labels JSON.
"""
from __future__ import annotations

import argparse
import json
import random
from datetime import date, datetime, timedelta
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT_PATH = "/System/Library/Fonts/STHeiti Medium.ttc"
BANKS = ["中国工商银行", "招商银行", "中国建设银行"]
PAYER_COMPANIES = ["康泰医药科技有限公司", "仁和堂医药连锁有限公司"]
PAYEE_COMPANIES = ["国药控股大药房有限公司", "华东医药销售有限公司"]


def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONT_PATH, size)


def draw_bank_slip(seed: int, out_png: Path, quality: str = "normal") -> dict:
    rng = random.Random(seed)
    W, H = 960, 560
    img = Image.new("RGB", (W, H), (243, 246, 250))
    d = ImageDraw.Draw(img)

    bank = rng.choice(BANKS)
    trade_dt = datetime(2026, 1, 1) + timedelta(days=rng.randint(0, 330), minutes=rng.randint(0, 1400))
    trade_date = trade_dt.strftime("%Y-%m-%d %H:%M:%S")
    payer = rng.choice(PAYER_COMPANIES)
    payee = rng.choice(PAYEE_COMPANIES)
    total = round(rng.uniform(100, 3000), 2)
    serial = trade_dt.strftime("%Y%m%d") + "".join(rng.choices("0123456789", k=16))
    purpose = rng.choice(["货款", "采购款", "服务费"])

    d.text((W // 2, 38), f"{bank}", font=_font(26), fill=(20, 20, 20), anchor="mm")
    d.text((W // 2, 74), "电子回单", font=_font(22), fill=(20, 20, 20), anchor="mm")
    rows = [
        (135, f"交易日期：{trade_date}", 22),
        (185, f"付款人：{payer}", 23),
        (235, f"收款人：{payee}", 23),
        (290, f"交易金额：¥{total:.2f}", 26),
        (345, f"交易流水号：{serial}", 20),
        (395, f"用途：{purpose}", 20),
        (455, f"附言：本回单仅供查询，不作记账凭证", 18),
    ]
    for y, text, size in rows:
        d.text((70, y), text, font=_font(size), fill=(30, 30, 30))
    d.text((W - 70, H - 45), f"回单编号：SL-{serial[-10:]}", font=_font(16), fill=(110, 110, 110), anchor="rm")

    if quality == "low":
        img = img.resize((W // 3, H // 3)).resize((W, H))
        noise = Image.effect_noise((W, H), 42).convert("L")
        img = Image.blend(img, noise.convert("RGB"), 0.28)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png)
    return {
        "image": out_png.name,
        "doc_type": "bank_slip",
        "quality": quality,  # explicit bad-case annotation
        "fields": {
            "trade_date": trade_dt.strftime("%Y-%m-%d"),
            "payer": payer,
            "payee": payee,
            "total_amount": f"{total:.2f}",
            "serial_no": serial,
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="eval/samples", help="output directory")
    ap.add_argument("--n", type=int, default=5)
    ap.add_argument("--seed", type=int, default=101)
    args = ap.parse_args()

    out = Path(args.out)
    labels = []
    for i in range(args.n):
        quality = "low" if i == args.n - 1 else "normal"
        labels.append(draw_bank_slip(args.seed + i, out / f"bank_slip_{i:02d}.png", quality))
    (out / "labels_bank_slip.json").write_text(
        json.dumps(labels, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"generated {len(labels)} bank slip samples -> {out}")


if __name__ == "__main__":
    main()
