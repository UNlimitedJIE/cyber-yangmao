"""Offline PP-OCRv5 model management, result extraction, and per-frame OCR cache."""

from __future__ import annotations

import json
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from maa.context import Context
from maa.pipeline import JOCR, JRecognitionType

OFFICIAL_PPOCR_V5_ZH_URL = (
    "https://download.maafw.xyz/MaaCommonAssets/OCR/ppocr_v5/ppocr_v5-zh_cn.zip"
)
REQUIRED_OCR_FILES = ("det.onnx", "rec.onnx", "keys.txt")


@dataclass
class GuardRuntimeState:
    """Shared per-run safety state updated by MaaFramework custom hooks."""

    stopped_by_guard: bool = False
    guard_reason: str = ""
    captcha_pauses: int = 0


@dataclass(frozen=True)
class OcrTextBox:
    text: str
    score: float
    box: tuple[int, int, int, int]


def has_ocr_models(ocr_dir: Path) -> bool:
    """Return True if all required PP-OCR ONNX files exist in ocr_dir."""
    return all((ocr_dir / fname).is_file() for fname in REQUIRED_OCR_FILES)


def fetch_official_ocr_models(ocr_dir: Path, url: str = OFFICIAL_PPOCR_V5_ZH_URL) -> Path:
    """Download official MaaCommonAssets PP-OCRv5 zh_cn ONNX models into ocr_dir."""
    ocr_dir.mkdir(parents=True, exist_ok=True)
    zip_path = ocr_dir / "_ppocr_v5_zh_cn.zip"

    with httpx.stream("GET", url, follow_redirects=True, timeout=120.0) as resp:
        resp.raise_for_status()
        with zip_path.open("wb") as fh:
            for chunk in resp.iter_bytes(chunk_size=65536):
                fh.write(chunk)

    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            for member in zf.infolist():
                if member.is_dir():
                    continue
                filename = Path(member.filename).name
                if filename in REQUIRED_OCR_FILES:
                    target = ocr_dir / filename
                    with zf.open(member) as src, target.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
    finally:
        if zip_path.exists():
            zip_path.unlink()

    if not has_ocr_models(ocr_dir):
        missing = [f for f in REQUIRED_OCR_FILES if not (ocr_dir / f).is_file()]
        raise RuntimeError(f"OCR 模型解压不完整，缺少文件: {missing}")
    return ocr_dir


def extract_ocr_boxes(reco_detail: Any) -> list[OcrTextBox]:
    """Convert MaaFramework RecognitionDetail (or TaskDetail wrapper) into OcrTextBox entries."""
    if reco_detail is None:
        return []
    # `tasker.post_recognition().wait().get()` returns TaskDetail(nodes=[NodeDetail(recognition=...)])
    if hasattr(reco_detail, "nodes") and getattr(reco_detail, "nodes", None):
        first_node = reco_detail.nodes[0]
        reco_detail = getattr(first_node, "recognition", None)
        if reco_detail is None:
            return []
    boxes: list[OcrTextBox] = []
    for item in getattr(reco_detail, "all_results", None) or []:
        text = str(getattr(item, "text", "") or "").strip()
        if not text:
            continue
        score = float(getattr(item, "score", 0.0) or 0.0)
        raw_box = getattr(item, "box", (0, 0, 0, 0))
        if hasattr(raw_box, "x"):
            rect = (int(raw_box.x), int(raw_box.y), int(raw_box.w), int(raw_box.h))
        else:
            rect = tuple(int(v) for v in raw_box[:4])  # type: ignore[assignment]
        boxes.append(OcrTextBox(text=text, score=score, box=rect))  # type: ignore[arg-type]
    return boxes


def parse_custom_param(raw: Any) -> dict[str, Any]:
    """Parse MaaFramework custom_recognition_param / custom_action_param safely."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return {}


class FrameOcrCache:
    """Caches full-frame PP-OCRv5 results so guards & pickers share 1 OCR pass per screen frame."""

    def __init__(self) -> None:
        self._last_key: tuple[tuple[int, ...], int] | None = None
        self._last_boxes: list[OcrTextBox] = []

    @staticmethod
    def fingerprint(image: Any) -> tuple[tuple[int, ...], int]:
        shape = tuple(int(s) for s in image.shape)
        sample = image[::16, ::16].tobytes()
        return shape, hash(sample)

    def get_boxes(self, context: Context, image: Any) -> list[OcrTextBox]:
        if image is None:
            return []
        key = self.fingerprint(image)
        if key == self._last_key:
            return self._last_boxes
        reco = context.run_recognition_direct(
            JRecognitionType.OCR, JOCR(expected=[".*"]), image
        )
        boxes = extract_ocr_boxes(reco)
        self._last_key = key
        self._last_boxes = boxes
        return boxes
