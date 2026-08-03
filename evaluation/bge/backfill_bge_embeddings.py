#!/usr/bin/env python3
"""
AIWear 历史图片描述 BGE 向量回填脚本

默认仅预览，不写 Redis：
    python backfill_bge_embeddings.py

先试写 1 条：
    python backfill_bge_embeddings.py --apply --limit 1

确认无误后全量写入：
    python backfill_bge_embeddings.py --apply

可重复执行；已有合法向量且模型版本一致时会自动跳过。
"""

import argparse
import json
import math
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import torch
import torch.nn.functional as F
from transformers import AutoModel, AutoTokenizer


MODEL_DIR = Path(
    "/opt/bite_wear/python/models/bge-small-zh-v1.5"
)

MODEL_NAME = "BAAI/bge-small-zh-v1.5"
MODEL_VERSION = 1
VECTOR_FIELD = "descriptionEmbedding512"
MODEL_FIELD = "descriptionEmbeddingModel"
VERSION_FIELD = "descriptionEmbeddingVersion"

BACKUP_DIR = Path(
    "/home/ubuntu/aiwear-eval/backups"
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="为 Redis 中 clip:image:* 回填 BGE 中文描述向量"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="实际写入 Redis；不传时只预览",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="即使已有合法向量也重新生成",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="最多处理多少条；0 表示不限制",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=8,
        help="BGE 批量编码大小，默认 8",
    )
    return parser.parse_args()


def decode_text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return str(value)


def valid_existing_embedding(obj: dict[str, Any]) -> bool:
    vector = obj.get(VECTOR_FIELD)

    if not isinstance(vector, list) or len(vector) != 512:
        return False

    if obj.get(MODEL_FIELD) != MODEL_NAME:
        return False

    if obj.get(VERSION_FIELD) != MODEL_VERSION:
        return False

    try:
        norm = math.sqrt(
            sum(float(value) ** 2 for value in vector)
        )
    except (TypeError, ValueError):
        return False

    return 0.99 <= norm <= 1.01


def encode_batch(
    tokenizer: Any,
    model: Any,
    texts: list[str],
) -> list[list[float]]:
    inputs = tokenizer(
        texts,
        padding=True,
        truncation=True,
        max_length=128,
        return_tensors="pt",
    )

    with torch.no_grad():
        outputs = model(**inputs)
        embeddings = outputs.last_hidden_state[:, 0]
        embeddings = F.normalize(
            embeddings,
            p=2,
            dim=1,
        )

    vectors = embeddings.detach().cpu().tolist()

    return [
        [round(float(value), 6) for value in vector]
        for vector in vectors
    ]


def write_backup(
    records: list[dict[str, str]],
) -> Path:
    BACKUP_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    timestamp = datetime.now().strftime(
        "%Y%m%d_%H%M%S"
    )

    backup_path = BACKUP_DIR / (
        f"redis_clip_image_backup_{timestamp}.jsonl"
    )

    with backup_path.open(
        "w",
        encoding="utf-8",
    ) as file:
        for record in records:
            file.write(
                json.dumps(
                    record,
                    ensure_ascii=False,
                )
                + "\n"
            )

    return backup_path


def main() -> None:
    args = parse_args()

    if not MODEL_DIR.exists():
        raise FileNotFoundError(
            f"模型目录不存在：{MODEL_DIR}"
        )

    if args.batch_size <= 0:
        raise ValueError("--batch-size 必须大于 0")

    torch.set_num_threads(2)

    # 复用生产项目的 Redis 连接配置。
    sys.path.insert(
        0,
        "/opt/bite_wear/python",
    )
    import server  # noqa: WPS433

    redis_client = server._redis_client

    print(
        "运行模式：",
        "APPLY（写入 Redis）"
        if args.apply
        else "DRY-RUN（仅预览）",
    )
    print("模型：", MODEL_NAME)
    print("字段：", VECTOR_FIELD)

    raw_records: list[dict[str, str]] = []
    candidates: list[dict[str, Any]] = []

    scanned = 0
    invalid_json = 0
    missing_description = 0
    skipped_existing = 0

    for raw_key in redis_client.scan_iter(
        match="clip:image:*",
        count=200,
    ):
        if args.limit and scanned >= args.limit:
            break

        scanned += 1

        raw_value = redis_client.get(raw_key)

        if not raw_value:
            continue

        key = decode_text(raw_key)
        value = decode_text(raw_value)

        raw_records.append({
            "key": key,
            "value": value,
        })

        try:
            obj = json.loads(value)
        except json.JSONDecodeError:
            invalid_json += 1
            print(f"[跳过] 非法 JSON：{key}")
            continue

        description = str(
            obj.get("description") or ""
        ).strip()

        if not description:
            missing_description += 1
            print(f"[跳过] 缺少 description：{key}")
            continue

        if (
            not args.force
            and valid_existing_embedding(obj)
        ):
            skipped_existing += 1
            print(f"[跳过] 已存在合法向量：{key}")
            continue

        candidates.append({
            "key": key,
            "obj": obj,
            "description": description,
        })

    print("\n扫描汇总：")
    print("扫描键数：", scanned)
    print("待回填数：", len(candidates))
    print("已有合法向量：", skipped_existing)
    print("非法 JSON：", invalid_json)
    print("缺少描述：", missing_description)

    if not candidates:
        print("\n没有需要回填的数据。")
        return

    print("\n正在加载 BGE 模型……")

    tokenizer = AutoTokenizer.from_pretrained(
        MODEL_DIR,
        local_files_only=True,
    )

    model = AutoModel.from_pretrained(
        MODEL_DIR,
        local_files_only=True,
    )
    model.eval()

    print(
        "模型加载完成，hidden_size =",
        model.config.hidden_size,
    )

    generated: list[dict[str, Any]] = []

    for start in range(
        0,
        len(candidates),
        args.batch_size,
    ):
        batch = candidates[
            start : start + args.batch_size
        ]

        vectors = encode_batch(
            tokenizer,
            model,
            [
                item["description"]
                for item in batch
            ],
        )

        for item, vector in zip(batch, vectors):
            norm = math.sqrt(
                sum(value * value for value in vector)
            )

            if not 0.99 <= norm <= 1.01:
                raise ValueError(
                    f"{item['key']} 向量范数异常："
                    f"{norm}"
                )

            generated.append({
                **item,
                "vector": vector,
                "norm": norm,
            })

            print(
                f"[生成] {item['key']} "
                f"dim={len(vector)} "
                f"norm={norm:.6f}"
            )

    if not args.apply:
        print(
            "\nDRY-RUN 完成：未修改 Redis。"
        )
        print(
            "确认结果后执行：\n"
            "python3 backfill_bge_embeddings.py "
            "--apply"
        )
        return

    backup_path = write_backup(raw_records)

    print("\n原始数据备份：", backup_path)

    written = 0
    failed = 0

    for item in generated:
        obj = item["obj"]
        obj[VECTOR_FIELD] = item["vector"]
        obj[MODEL_FIELD] = MODEL_NAME
        obj[VERSION_FIELD] = MODEL_VERSION

        try:
            redis_client.set(
                item["key"],
                json.dumps(
                    obj,
                    ensure_ascii=False,
                ),
            )
            written += 1
            print(f"[写入] {item['key']}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(
                f"[失败] {item['key']}：{exc}"
            )

    print("\n写入汇总：")
    print("成功：", written)
    print("失败：", failed)
    print("备份：", backup_path)

    if failed:
        raise RuntimeError(
            f"存在 {failed} 条写入失败，请检查日志"
        )


if __name__ == "__main__":
    main()
