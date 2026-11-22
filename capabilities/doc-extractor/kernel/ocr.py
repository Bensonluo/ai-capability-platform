"""RapidOCR engine wrapper (PP-OCRv4 ONNX, CPU inference).

Models ship inside the rapidocr_onnxruntime wheel (~16MB), so no runtime
downloads. load() once per process; recognize() is thread-safe
(onnxruntime InferenceSession is thread-safe).
"""
from __future__ import annotations

from dataclasses import dataclass

from PIL import Image

from kernel.preprocess import MAX_SIDE  # noqa: F401 - shared constant


@dataclass(frozen=True, slots=True)
class OcrLine:
    """One recognized line: text, absolute bbox, recognition score."""

    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    score: float


class OcrEngine:
    """Thin wrapper normalizing RapidOCR output into OcrLine lists."""

    def __init__(self) -> None:
        self._ocr = None

    def load(self) -> None:
        from rapidocr_onnxruntime import RapidOCR

        self._ocr = RapidOCR()

    @property
    def loaded(self) -> bool:
        return self._ocr is not None

    def recognize(self, img: Image.Image) -> list[OcrLine]:
        if self._ocr is None:
            raise RuntimeError("OcrEngine not loaded (call load() first)")
        result, _elapse = self._ocr(img)
        lines: list[OcrLine] = []
        if not result:
            return lines
        for box, text, score in result:
            xs = [float(p[0]) for p in box]
            ys = [float(p[1]) for p in box]
            lines.append(
                OcrLine(
                    text=str(text),
                    x0=min(xs), y0=min(ys), x1=max(xs), y1=max(ys),
                    score=float(score),
                )
            )
        # Reading order: row (y) first, then column (x)
        lines.sort(key=lambda l: (round(l.y0 / 8), l.x0))
        return lines
