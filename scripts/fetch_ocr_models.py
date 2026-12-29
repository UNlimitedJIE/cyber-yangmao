#!/usr/bin/env python3
"""Standalone helper to fetch official MaaCommonAssets PP-OCRv5 zh_cn ONNX models."""

from pathlib import Path

from cyber_yangmao.config import load_config
from cyber_yangmao.engines.maa_engine import fetch_official_ocr_models


def main() -> None:
    cfg = load_config()
    dest = fetch_official_ocr_models(cfg.ocr_model_dir)
    print(f"Downloaded official PP-OCRv5 zh_cn models to: {dest}")


if __name__ == "__main__":
    main()
