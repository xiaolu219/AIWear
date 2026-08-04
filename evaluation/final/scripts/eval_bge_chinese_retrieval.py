#!/usr/bin/env python3
"""
AIWear 中文文搜图离线评测（BGE）
- 不修改 Redis
- 对比：带查询指令 / 不带查询指令
- 输出完整排名与阈值扫描
"""

import csv
import json
import statistics
import sys
import time
from pathlib import Path

import torch
import torch.nn.functional as F
from transformers import AutoModel, AutoTokenizer


USER_ID = "10000001"

MODEL_DIR = Path(
    "/opt/bite_wear/python/models/bge-small-zh-v1.5"
)

CASES_PATH = Path(
    "/home/ubuntu/aiwear-eval/aiwear_text_search_cases.csv"
)

RESULT_PATH = Path(
    "/home/ubuntu/aiwear-eval/bge_chinese_results.csv"
)

SWEEP_PATH = Path(
    "/home/ubuntu/aiwear-eval/bge_threshold_sweep.csv"
)

LOGICAL_SUMMARY_PATH = Path(
    "/home/ubuntu/aiwear-eval/bge_eval_summary.txt"
)

QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："

THRESHOLDS = [
    round(value / 100, 2)
    for value in range(30, 81)
]


def read_cases():
    with CASES_PATH.open(
        "r",
        encoding="utf-8-sig",
        newline="",
    ) as file:
        return list(csv.DictReader(file))


def load_redis_images():
    sys.path.insert(0, "/opt/bite_wear/python")
    import server  # noqa: WPS433

    raw_ids = server._redis_client.smembers(
        f"clip:user:{USER_ID}:image_ids"
    ) or []

    images = []

    for image_id in raw_ids:
        if isinstance(image_id, bytes):
            image_id = image_id.decode("utf-8")

        raw = server._redis_client.get(
            f"clip:image:{image_id}"
        )

        if not raw:
            continue

        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")

        obj = json.loads(raw)
        description = str(
            obj.get("description") or ""
        ).strip()

        if not description:
            continue

        images.append({
            "image_id": image_id,
            "description": description,
        })

    images.sort(key=lambda item: item["image_id"])
    return images


def encode(
    tokenizer,
    model,
    texts,
    *,
    is_query,
    use_instruction,
):
    prepared = list(texts)

    if is_query and use_instruction:
        prepared = [
            QUERY_PREFIX + text
            for text in prepared
        ]

    inputs = tokenizer(
        prepared,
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

    return embeddings


def reciprocal_rank(
    ranking,
    expected_ids,
    threshold=None,
):
    expected = set(expected_ids)

    if not expected:
        return None, None

    retained = ranking

    if threshold is not None:
        retained = [
            item
            for item in ranking
            if item["score"] >= threshold
        ]

    for rank, item in enumerate(retained, start=1):
        if item["image_id"] in expected:
            return rank, 1.0 / rank

    return None, 0.0


def evaluate_threshold(rows, threshold):
    positives = [
        row
        for row in rows
        if row["case_type"] != "负例"
    ]

    negatives = [
        row
        for row in rows
        if row["case_type"] == "负例"
    ]

    hit1 = 0
    hit3 = 0
    rr_sum = 0.0
    negative_pass = 0
    returned_counts = []

    for row in positives:
        retained = [
            item
            for item in row["ranking"]
            if item["score"] >= threshold
        ]
        returned_counts.append(len(retained))

        rank, rr = reciprocal_rank(
            row["ranking"],
            row["expected_ids"],
            threshold=threshold,
        )

        if rank == 1:
            hit1 += 1
        if rank is not None and rank <= 3:
            hit3 += 1

        rr_sum += rr

    for row in negatives:
        retained = [
            item
            for item in row["ranking"]
            if item["score"] >= threshold
        ]
        returned_counts.append(len(retained))

        if not retained:
            negative_pass += 1

    return {
        "threshold": threshold,
        "hit_at_1": hit1 / len(positives),
        "hit_at_3": hit3 / len(positives),
        "mrr": rr_sum / len(positives),
        "negative_rejection": (
            negative_pass / len(negatives)
        ),
        "avg_returned": statistics.mean(
            returned_counts
        ),
    }


def evaluate_mode(
    *,
    mode_name,
    use_instruction,
    cases,
    images,
    tokenizer,
    model,
    document_embeddings,
):
    rows = []
    latencies = []

    for index, case in enumerate(cases, start=1):
        start = time.perf_counter()

        query_embedding = encode(
            tokenizer,
            model,
            [case["query"]],
            is_query=True,
            use_instruction=use_instruction,
        )[0]

        scores = (
            document_embeddings
            @ query_embedding
        ).tolist()

        ranking = []

        for image, score in zip(images, scores):
            ranking.append({
                "image_id": image["image_id"],
                "score": float(score),
                "description": image["description"],
            })

        ranking.sort(
            key=lambda item: item["score"],
            reverse=True,
        )

        elapsed_ms = (
            time.perf_counter() - start
        ) * 1000

        latencies.append(elapsed_ms)

        expected_ids = [
            value
            for value in (
                case["expected_image_ids"].split("|")
            )
            if value
        ]

        rank, rr = reciprocal_rank(
            ranking,
            expected_ids,
        )

        row = {
            "mode": mode_name,
            "case_id": case["case_id"],
            "case_type": case["case_type"],
            "query": case["query"],
            "expected_ids": expected_ids,
            "ranking": ranking,
            "rank_without_threshold": rank,
            "rr_without_threshold": (
                rr if rr is not None else ""
            ),
            "latency_ms": elapsed_ms,
        }
        rows.append(row)

        print(
            f"[{mode_name}] "
            f"[{index:02d}/{len(cases)}] "
            f"{case['case_id']} "
            f"rank={rank or '-'} "
            f"top1={ranking[0]['score']:.4f} "
            f"{elapsed_ms:.2f}ms"
        )

    positives = [
        row
        for row in rows
        if row["case_type"] != "负例"
    ]

    hit1 = sum(
        row["rank_without_threshold"] == 1
        for row in positives
    ) / len(positives)

    hit3 = sum(
        row["rank_without_threshold"] is not None
        and row["rank_without_threshold"] <= 3
        for row in positives
    ) / len(positives)

    mrr = sum(
        (
            row["rr_without_threshold"]
            if row["rr_without_threshold"] != ""
            else 0.0
        )
        for row in positives
    ) / len(positives)

    summary = {
        "mode": mode_name,
        "hit_at_1_without_threshold": hit1,
        "hit_at_3_without_threshold": hit3,
        "mrr_without_threshold": mrr,
        "avg_query_latency_ms": statistics.mean(
            latencies
        ),
        "p95_query_latency_ms": sorted(latencies)[
            max(
                0,
                int(len(latencies) * 0.95) - 1,
            )
        ],
    }

    return rows, summary


def choose_candidate(sweep_rows):
    eligible = [
        row
        for row in sweep_rows
        if row["negative_rejection"] == 1.0
    ]

    if not eligible:
        return None

    return max(
        eligible,
        key=lambda row: (
            row["hit_at_3"],
            row["hit_at_1"],
            row["mrr"],
            -row["avg_returned"],
            -row["threshold"],
        ),
    )


def main():
    torch.set_num_threads(2)

    if not MODEL_DIR.exists():
        raise FileNotFoundError(
            f"模型目录不存在：{MODEL_DIR}"
        )

    if not CASES_PATH.exists():
        raise FileNotFoundError(
            f"测试集不存在：{CASES_PATH}"
        )

    cases = read_cases()
    images = load_redis_images()

    print(f"测试用例：{len(cases)}")
    print(f"图库描述：{len(images)}")

    if len(cases) != 37:
        print(
            f"警告：预期37条用例，实际{len(cases)}条"
        )

    if len(images) != 14:
        print(
            f"警告：预期14张图片，实际{len(images)}张"
        )

    load_start = time.perf_counter()

    tokenizer = AutoTokenizer.from_pretrained(
        MODEL_DIR,
        local_files_only=True,
    )

    model = AutoModel.from_pretrained(
        MODEL_DIR,
        local_files_only=True,
    )
    model.eval()

    load_ms = (
        time.perf_counter() - load_start
    ) * 1000

    print(f"模型加载耗时：{load_ms:.2f} ms")
    print(f"向量维度：{model.config.hidden_size}")

    # 文档只编码一次；查询指令仅用于 query。
    document_embeddings = encode(
        tokenizer,
        model,
        [
            image["description"]
            for image in images
        ],
        is_query=False,
        use_instruction=False,
    )

    all_rows = []
    all_summaries = []
    all_sweeps = []

    modes = [
        ("with_instruction", True),
        ("without_instruction", False),
    ]

    for mode_name, use_instruction in modes:
        print("\n" + "=" * 100)
        print(
            f"开始评测：{mode_name}"
        )

        rows, summary = evaluate_mode(
            mode_name=mode_name,
            use_instruction=use_instruction,
            cases=cases,
            images=images,
            tokenizer=tokenizer,
            model=model,
            document_embeddings=document_embeddings,
        )

        sweeps = []

        for threshold in THRESHOLDS:
            item = evaluate_threshold(
                rows,
                threshold,
            )
            item["mode"] = mode_name
            sweeps.append(item)

        candidate = choose_candidate(sweeps)

        summary["candidate_threshold"] = (
            candidate["threshold"]
            if candidate else ""
        )
        summary["candidate_hit_at_1"] = (
            candidate["hit_at_1"]
            if candidate else ""
        )
        summary["candidate_hit_at_3"] = (
            candidate["hit_at_3"]
            if candidate else ""
        )
        summary["candidate_mrr"] = (
            candidate["mrr"]
            if candidate else ""
        )
        summary["candidate_negative_rejection"] = (
            candidate["negative_rejection"]
            if candidate else ""
        )
        summary["candidate_avg_returned"] = (
            candidate["avg_returned"]
            if candidate else ""
        )

        all_rows.extend(rows)
        all_summaries.append(summary)
        all_sweeps.extend(sweeps)

    with RESULT_PATH.open(
        "w",
        encoding="utf-8-sig",
        newline="",
    ) as file:
        fieldnames = [
            "mode",
            "case_id",
            "case_type",
            "query",
            "expected_image_ids",
            "rank_without_threshold",
            "top1_image_id",
            "top1_score",
            "top3",
            "latency_ms",
        ]

        writer = csv.DictWriter(
            file,
            fieldnames=fieldnames,
        )
        writer.writeheader()

        for row in all_rows:
            writer.writerow({
                "mode": row["mode"],
                "case_id": row["case_id"],
                "case_type": row["case_type"],
                "query": row["query"],
                "expected_image_ids": "|".join(
                    row["expected_ids"]
                ),
                "rank_without_threshold": (
                    row["rank_without_threshold"] or ""
                ),
                "top1_image_id": (
                    row["ranking"][0]["image_id"]
                ),
                "top1_score": round(
                    row["ranking"][0]["score"],
                    6,
                ),
                "top3": "|".join(
                    (
                        f"{item['image_id']}:"
                        f"{item['score']:.6f}"
                    )
                    for item in row["ranking"][:3]
                ),
                "latency_ms": round(
                    row["latency_ms"],
                    3,
                ),
            })

    with SWEEP_PATH.open(
        "w",
        encoding="utf-8-sig",
        newline="",
    ) as file:
        fieldnames = [
            "mode",
            "threshold",
            "hit_at_1",
            "hit_at_3",
            "mrr",
            "negative_rejection",
            "avg_returned",
        ]

        writer = csv.DictWriter(
            file,
            fieldnames=fieldnames,
        )
        writer.writeheader()
        writer.writerows(all_sweeps)

    summary_lines = []

    print("\n" + "=" * 100)
    print("最终汇总")

    for summary in all_summaries:
        lines = [
            f"模式：{summary['mode']}",
            (
                "无阈值 Hit@1："
                f"{summary['hit_at_1_without_threshold']:.2%}"
            ),
            (
                "无阈值 Hit@3："
                f"{summary['hit_at_3_without_threshold']:.2%}"
            ),
            (
                "无阈值 MRR："
                f"{summary['mrr_without_threshold']:.4f}"
            ),
            (
                "平均查询编码与排序耗时："
                f"{summary['avg_query_latency_ms']:.2f} ms"
            ),
            (
                "P95查询编码与排序耗时："
                f"{summary['p95_query_latency_ms']:.2f} ms"
            ),
        ]

        if summary["candidate_threshold"] != "":
            lines.extend([
                (
                    "100%负例拒绝候选阈值："
                    f"{summary['candidate_threshold']:.2f}"
                ),
                (
                    "候选阈值 Hit@1："
                    f"{summary['candidate_hit_at_1']:.2%}"
                ),
                (
                    "候选阈值 Hit@3："
                    f"{summary['candidate_hit_at_3']:.2%}"
                ),
                (
                    "候选阈值 MRR："
                    f"{summary['candidate_mrr']:.4f}"
                ),
                (
                    "候选阈值平均返回数："
                    f"{summary['candidate_avg_returned']:.2f}"
                ),
            ])
        else:
            lines.append(
                "当前扫描区间内没有达到100%负例拒绝的阈值。"
            )

        block = "\n".join(lines)
        print("\n" + block)
        summary_lines.append(block)

    LOGICAL_SUMMARY_PATH.write_text(
        "\n\n".join(summary_lines) + "\n",
        encoding="utf-8",
    )

    print("\n结果文件：")
    print(RESULT_PATH)
    print(SWEEP_PATH)
    print(LOGICAL_SUMMARY_PATH)


if __name__ == "__main__":
    main()
