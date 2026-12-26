"""现场生成可公开的图形和柱状图，检查计数、读数与跨图推理。"""

from __future__ import annotations

import base64
import io
import re
from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFont


@dataclass(frozen=True)
class VisualCase:
    label: str
    question: str
    images: tuple[str, ...]
    expected: str

    def request(self):
        return {
            "message": self.question,
            "images": list(self.images),
            "search": "off",
            "temporary": True,
        }

    def passed(self, result: dict) -> bool:
        return result.get("conversation_id", False) is None and bool(
            re.fullmatch(
                self.expected + r"[.。]?", result["answer"].strip(), re.IGNORECASE
            )
        )


def _png(image: Image.Image) -> str:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()


def _shapes() -> str:
    image = Image.new("RGB", (600, 360), "white")
    draw = ImageDraw.Draw(image)
    # 大写是圆，小写是方块。蓝色方块及其他颜色的圆用于检验同时满足两个条件。
    for i, code in enumerate("BgRbbBGrBBgr"):
        x = 45 + i % 4 * 145
        y = 20 + i // 4 * 120
        fill = {"b": "#154de3", "g": "#16aa62", "r": "#e53432"}[code.lower()]
        paint = draw.ellipse if code.isupper() else draw.rectangle
        paint((x, y, x + 78, y + 78), fill=fill)
    return _png(image)


def _chart(title: str, values: tuple[int, ...]) -> str:
    image = Image.new("RGB", (640, 480), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=32)

    def label(x, y, text):
        draw.text((x, y), text, font=font, fill="#102b40", anchor="mm")

    label(320, 37, title)
    for i, value in enumerate(values):
        x, y = 92 + i * 151, 408 - value * 7
        draw.rectangle((x - 37, y, x + 37, 408), fill="#2165ad")
        label(x, y - 26, str(value))
        label(x, 444, chr(65 + i))
    draw.line((25, 409, 615, 409), fill="#496078", width=2)
    return _png(image)


def visual_cases() -> tuple[VisualCase, ...]:
    return (
        VisualCase(
            "条件计数", "图中有多少个蓝色圆形？仅返回阿拉伯数字。", (_shapes(),), "4"
        ),
        VisualCase(
            "柱状图读数",
            "找出最高柱对应的类别和数值。仅返回大写字母、空格和整数。",
            (_chart("Daily sales", (25, 38, 29, 34)),),
            r"B[ ,，]+38",
        ),
        VisualCase(
            "跨图比较",
            "从 Before 到 After，哪个类别增长量最大？仅返回其大写字母、空格和增加的整数。",
            (_chart("Before", (25, 18, 27, 32)), _chart("After", (30, 15, 35, 36))),
            r"C[ ,，]+8",
        ),
    )
