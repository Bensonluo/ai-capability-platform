"""Synthetic document generator for the doc-extractor golden set.
Draws samples images and writes
ground truth to labels JSON.
"""

from __future__ import annotations

import argparse
import json
import random
from datetime import date, timedelta
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT_PATH = "/System/Library/Fonts/STHeiti Medium.ttc"  # any CJK font works

# synthetic company names (not real entities)
BUYERS = [
    "康泰医药科技有限公司",
    "仁和堂医药连锁有限公司",
    "泽生药业集团有限公司",
    "百川医疗器械有限公司",
]
SELLERS = [
    "国药控股大药房有限公司",
    "华东医药销售有限公司",
    "上海医药分销股份有限公司",
]
ITEMS = [
    ("阿莫西林胶囊", "盒"),
    ("布洛芬缓释胶囊", "盒"),
    ("一次性医用口罩", "袋"),
    ("注射用头孢曲松钠", "支"),
    ("氯化钠注射液", "瓶"),
]
TITLE = "增值税电子普通发票"


def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONT_PATH, size)


def _rand_amount(rng: random.Random) -> float:
    return round(rng.uniform(50, 2000), 2)


def draw_invoice(seed: int, out_png: Path, quality: str = "normal") -> dict:
    """绘制一张合成发票,返回字段标注。quality=low 模拟低质(缩小+噪点)。"""
    rng = random.Random(seed)
    W, H = 1000, 620
    img = Image.new("RGB", (W, H), (252, 250, 246))
    d = ImageDraw.Draw(img)

    invoice_no = "".join(rng.choices("0123456789", k=20))
    issue_date = date(2026, 1, 1) + timedelta(days=rng.randint(0, 320))
    date_cn = f"{issue_date.year}年{issue_date.month}月{issue_date.day}日"
    buyer = rng.choice(BUYERS)
    seller = rng.choice(SELLERS)
    buyer_tax = "91" + "".join(rng.choices("0123456789ABCDEFGHJKLMNPQRTUWXY", k=16))
    seller_tax = "91" + "".join(rng.choices("0123456789ABCDEFGHJKLMNPQRTUWXY", k=16))
    total = _rand_amount(rng)
    item_name, item_unit = rng.choice(ITEMS)
    qty = rng.randint(1, 20)

    d.text((W // 2, 36), TITLE, font=_font(34), fill=(20, 20, 20), anchor="mm")
    rows = [
        (90, f"发票号码：{invoice_no}", 22),
        (130, f"开票日期：{date_cn}", 22),
        (185, f"购买方名称：{buyer}", 24),
        (222, f"统一社会信用代码/纳税人识别号：{buyer_tax}", 20),
        (275, f"销售方名称：{seller}", 24),
        (312, f"统一社会信用代码/纳税人识别号：{seller_tax}", 20),
        (365, f"项目名称：{item_name}（{item_unit}）× {qty}", 22),
        (405, "价税合计（大写）：叁佰圆整", 20),
        (445, f"价税合计（小写）：¥{total:.2f}", 26),
        (520, f"收款人：王五        复核：李四        开票人：张三", 20),
    ]
    for y, text, size in rows:
        d.text((70, y), text, font=_font(size), fill=(30, 30, 30))

    if quality == "low":
        img = img.resize((W // 3, H // 3)).resize((W, H))
        noise = Image.effect_noise((W, H), 40).convert("L")
        img = Image.blend(img, noise.convert("RGB"), 0.25)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png)
    return {
        "image": out_png.name,
        "doc_type": "invoice",
        "quality": quality,  # explicit bad-case annotation
        "fields": {
            "invoice_no": invoice_no,
            "issue_date": issue_date.isoformat(),
            "buyer_name": buyer,
            "buyer_tax_no": buyer_tax,
            "seller_name": seller,
            "seller_tax_no": seller_tax,
            "item_name": item_name,
            "total_amount": f"{total:.2f}",
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="eval/samples", help="output directory")
    ap.add_argument("--n", type=int, default=6)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    out = Path(args.out)
    labels = []
    for i in range(args.n):
        quality = "low" if i == args.n - 1 else "normal"  # last sample is low-quality
        labels.append(draw_invoice(args.seed + i, out / f"invoice_{i:02d}.png", quality))
    (out / "labels.json").write_text(
        json.dumps(labels, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"generated {len(labels)} samples -> {out}")


if __name__ == "__main__":
    main()
