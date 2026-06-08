"""
OCR module — tries PaddleOCR first, falls back to EasyOCR.

Usage:
    ocr = OCREngine(engine="paddle", languages=["ru", "en"])
    text = ocr.recognize_pil(pil_image)
"""

from __future__ import annotations

import importlib
import logging
from typing import List, Optional

import numpy as np
from PIL import Image

logger = logging.getLogger(__name__)


class OCREngine:
    """Wrapper around PaddleOCR / EasyOCR with lazy initialization."""

    def __init__(self, engine: str = "paddle", languages: Optional[List[str]] = None):
        self._requested_engine = engine
        self._languages = languages or ["ru", "en"]
        self._ocr = None
        self._engine_name: Optional[str] = None

    # -- lazy init ---------------------------------------------------------

    def _init(self):
        if self._ocr is not None:
            return
        # Try requested engine first
        if self._requested_engine == "paddle":
            if self._try_paddle():
                return
            logger.warning("PaddleOCR не запустился, пробуем EasyOCR …")
            if self._try_easyocr():
                return
        elif self._requested_engine == "easy":
            if self._try_easyocr():
                return
            logger.warning("EasyOCR не запустился, пробуем PaddleOCR …")
            if self._try_paddle():
                return
        raise RuntimeError("Не удалось инициализировать ни PaddleOCR, ни EasyOCR.")

    @property
    def engine_name(self) -> str:
        self._init()
        return self._engine_name or "unknown"

    # -- engine bootstrappers ----------------------------------------------

    def _try_paddle(self) -> bool:
        try:
            from paddleocr import PaddleOCR  # noqa: F401
            lang_map = {"ru": "ru", "en": "en"}
            langs = [lang_map.get(l, l) for l in self._languages]
            primary = langs[0] if langs else "en"
            self._ocr = PaddleOCR(
                lang=primary,
                use_angle_cls=True,
            )
            self._engine_name = "paddle"
            logger.info("PaddleOCR инициализирован (lang=%s).", primary)
            return True
        except Exception as exc:
            logger.warning("PaddleOCR init failed: %s", exc)
            return False

    def _try_easyocr(self) -> bool:
        try:
            import easyocr  # noqa: F401
            self._ocr = easyocr.Reader(self._languages, gpu=False, verbose=False)
            self._engine_name = "easyocr"
            logger.info("EasyOCR инициализирован (langs=%s).", self._languages)
            return True
        except Exception as exc:
            logger.warning("EasyOCR init failed: %s", exc)
            return False

    # -- public API -------------------------------------------------------

    def recognize_pil(self, image: Image.Image) -> str:
        """Recognize text from a PIL Image and return the combined string."""
        self._init()
        arr = np.array(image)
        return self._recognize_array(arr)

    def recognize_array(self, arr: np.ndarray) -> str:
        self._init()
        return self._recognize_array(arr)

    def _recognize_array(self, arr: np.ndarray) -> str:
        if self._engine_name == "paddle":
            return self._run_paddle(arr)
        if self._engine_name == "easyocr":
            return self._run_easyocr(arr)
        raise RuntimeError("OCR движок не инициализирован.")

    def _run_paddle(self, arr: np.ndarray) -> str:
        result = self._ocr.ocr(arr, cls=True)
        lines: List[str] = []
        if result and result[0]:
            for line in result[0]:
                if line and len(line) >= 2 and line[1]:
                    text_part = line[1][0] if isinstance(line[1], (list, tuple)) else str(line[1])
                    lines.append(text_part)
        return "\n".join(lines)

    def _run_easyocr(self, arr: np.ndarray) -> str:
        result = self._ocr.readtext(arr, detail=0, paragraph=True)
        return "\n".join(result)
