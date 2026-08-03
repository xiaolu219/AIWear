"""
AIWear 中文语义检索模块。

职责：
1. 懒加载 BAAI/bge-small-zh-v1.5；
2. 将中文查询或图片中文描述编码为 512 维归一化向量；
3. 提供文搜图阈值、TopK 和迁移期降级配置。

BGE 向量与 CLIP 图像向量虽然维度同为 512，但不在同一向量空间，
禁止相互计算相似度。
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Iterable

import torch
import torch.nn.functional as F
from transformers import AutoModel, AutoTokenizer


BGE_MODEL_DIR = Path(
    os.getenv(
        "BGE_MODEL_DIR",
        "/opt/bite_wear/python/models/bge-small-zh-v1.5",
    )
)

BGE_MODEL_NAME = "BAAI/bge-small-zh-v1.5"
BGE_VECTOR_VERSION = 1
BGE_VECTOR_DIMENSION = 512

TEXT_SEARCH_THRESHOLD = float(
    os.getenv("TEXT_SEARCH_THRESHOLD", "0.57")
)

TEXT_SEARCH_TOP_K = max(
    1,
    int(os.getenv("TEXT_SEARCH_TOP_K", "10")),
)

TEXT_SEARCH_ENABLE_LEGACY_FALLBACK = (
    os.getenv(
        "TEXT_SEARCH_ENABLE_LEGACY_FALLBACK",
        "true",
    ).strip().lower()
    in {"1", "true", "yes", "on"}
)

TEXT_SEARCH_FALLBACK_THRESHOLD = float(
    os.getenv(
        "TEXT_SEARCH_FALLBACK_THRESHOLD",
        "0.1",
    )
)

_BGE_MAX_LENGTH = max(
    8,
    int(os.getenv("BGE_MAX_LENGTH", "128")),
)

_bge_model = None
_bge_tokenizer = None
_bge_load_lock = threading.Lock()


def get_bge_model_and_tokenizer():
    """线程安全地懒加载 BGE 模型与分词器。"""
    global _bge_model, _bge_tokenizer

    if (
        _bge_model is not None
        and _bge_tokenizer is not None
    ):
        return _bge_model, _bge_tokenizer

    with _bge_load_lock:
        if (
            _bge_model is None
            or _bge_tokenizer is None
        ):
            if not BGE_MODEL_DIR.exists():
                raise FileNotFoundError(
                    f"BGE 模型目录不存在：{BGE_MODEL_DIR}"
                )

            _bge_tokenizer = (
                AutoTokenizer.from_pretrained(
                    BGE_MODEL_DIR,
                    local_files_only=True,
                )
            )

            _bge_model = AutoModel.from_pretrained(
                BGE_MODEL_DIR,
                local_files_only=True,
            )
            _bge_model.eval()

            hidden_size = int(
                getattr(
                    _bge_model.config,
                    "hidden_size",
                    0,
                )
            )

            if hidden_size != BGE_VECTOR_DIMENSION:
                raise ValueError(
                    "BGE 向量维度异常："
                    f"期望 {BGE_VECTOR_DIMENSION}，"
                    f"实际 {hidden_size}"
                )

    return _bge_model, _bge_tokenizer


def _prepare_texts(
    texts: Iterable[str],
) -> list[str]:
    prepared: list[str] = []

    for text in texts:
        value = str(text or "").strip()

        if not value:
            raise ValueError("待编码文本不能为空")

        prepared.append(value)

    if not prepared:
        raise ValueError("待编码文本集合不能为空")

    return prepared


def bge_texts_to_512d(
    texts: Iterable[str],
) -> list[list[float]]:
    """
    批量生成 BGE 中文语义向量。

    当前评测结论采用 without_instruction：
    不拼接额外查询指令，查询与描述使用相同编码流程。
    """
    prepared = _prepare_texts(texts)
    model, tokenizer = get_bge_model_and_tokenizer()

    inputs = tokenizer(
        prepared,
        padding=True,
        truncation=True,
        max_length=_BGE_MAX_LENGTH,
        return_tensors="pt",
    )

    with torch.inference_mode():
        outputs = model(**inputs)

        embeddings = (
            outputs.last_hidden_state[:, 0]
        )

        embeddings = F.normalize(
            embeddings,
            p=2,
            dim=1,
        )

    raw_vectors = (
        embeddings.detach().cpu().tolist()
    )

    vectors: list[list[float]] = []

    for raw_vector in raw_vectors:
        vector = [
            round(float(value), 6)
            for value in raw_vector
        ]

        if len(vector) != BGE_VECTOR_DIMENSION:
            raise ValueError(
                "BGE embedding 维度异常："
                f"期望 {BGE_VECTOR_DIMENSION}，"
                f"实际 {len(vector)}"
            )

        vectors.append(vector)

    return vectors


def bge_text_to_512d(
    text: str,
) -> list[float]:
    """生成单条 512 维归一化中文语义向量。"""
    return bge_texts_to_512d([text])[0]
