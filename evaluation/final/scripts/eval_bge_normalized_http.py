#!/usr/bin/env python3
"""
AIWear 查询归一化 A/B 回归评测。

不修改线上 server.py：
- A 组：原始查询调用当前 HTTP 接口；
- B 组：本地 normalize_search_query 后调用同一接口；
- 固定 BGE、阈值 0.57、TopK 10；
- 使用已经完成的 40 条测试集做“回归验证”，不再称为独立盲测。

输出：
- normalized_bge_http_results.csv
- normalized_bge_http_failures.csv
- normalized_bge_http_summary.txt
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from query_normalizer import normalize_search_query


BASE_DIR = Path("/home/ubuntu/aiwear-eval")
DEFAULT_CASES = BASE_DIR / "aiwear_bge_blind_cases.csv"
DEFAULT_ENDPOINT = "http://127.0.0.1:5000/api/search-image"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    parser.add_argument("--user-id", default="10000001")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--warmup", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=15.0)
    return parser.parse_args()


def decode(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return str(value)


def normalize_url(value: str) -> str:
    return str(value or "").strip().split("?", 1)[0].rstrip("/")


def read_cases(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def split_ids(value: str) -> list[str]:
    text = str(value or "")
    for separator in (",", "，", ";", "；"):
        text = text.replace(separator, "|")
    return [item.strip() for item in text.split("|") if item.strip()]


def percentile(values: list[float], ratio: float) -> float:
    ordered = sorted(values)
    index = max(
        0,
        min(
            len(ordered) - 1,
            math.ceil(len(ordered) * ratio) - 1,
        ),
    )
    return ordered[index]


def post_search(
    endpoint: str,
    user_id: str,
    query: str,
    timeout: float,
) -> tuple[list[dict[str, Any]], float]:
    body = urllib.parse.urlencode(
        {"userId": user_id, "query": query}
    ).encode("utf-8")

    request = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "Content-Type": (
                "application/x-www-form-urlencoded; charset=utf-8"
            ),
            "Accept": "application/json",
        },
    )

    start = time.perf_counter()

    try:
        with urllib.request.urlopen(
            request,
            timeout=timeout,
        ) as response:
            raw = response.read().decode("utf-8")
            status = response.status
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode(
            "utf-8",
            errors="replace",
        )
        raise RuntimeError(
            f"HTTP {exc.code}: {raw[:300]}"
        ) from exc

    latency_ms = (
        time.perf_counter() - start
    ) * 1000

    obj = json.loads(raw)

    if (
        status != 200
        or obj.get("code") != 200
        or not isinstance(obj.get("data"), list)
    ):
        raise RuntimeError(
            f"接口响应异常：{obj}"
        )

    return obj["data"], latency_ms


def load_gallery_mapping(user_id: str):
    sys.path.insert(0, "/opt/bite_wear/python")
    import server

    redis_client = server._redis_client
    image_ids = {
        decode(item)
        for item in (
            redis_client.smembers(
                f"clip:user:{user_id}:image_ids"
            )
            or []
        )
    }

    id_to_url = {}
    url_to_id = {}

    for image_id in sorted(image_ids):
        raw = redis_client.get(
            f"clip:image:{image_id}"
        )

        if not raw:
            continue

        obj = json.loads(decode(raw))
        url = normalize_url(
            obj.get("ossUrl")
            or obj.get("filePath")
            or ""
        )

        if url:
            id_to_url[image_id] = url
            url_to_id[url] = image_id

    return id_to_url, url_to_id


def evaluate_one(
    *,
    endpoint: str,
    user_id: str,
    query: str,
    expected_ids: list[str],
    rule: str,
    url_to_id: dict[str, str],
    repeat: int,
    timeout: float,
):
    first_data = None
    latencies = []
    error = ""

    for _ in range(repeat):
        try:
            data, latency = post_search(
                endpoint,
                user_id,
                query,
                timeout,
            )
            latencies.append(latency)

            if first_data is None:
                first_data = data
        except Exception as exc:
            error = str(exc)
            break

    data = first_data or []
    returned_urls = [
        normalize_url(item.get("filePath", ""))
        for item in data
    ]
    returned_ids = [
        url_to_id.get(
            url,
            f"UNKNOWN:{url.rsplit('/', 1)[-1]}",
        )
        for url in returned_urls
    ]

    expected_set = set(expected_ids)
    rank = None

    for position, image_id in enumerate(
        returned_ids,
        start=1,
    ):
        if image_id in expected_set:
            rank = position
            break

    if rule == "Hit@1":
        passed = rank == 1
    elif rule == "Hit@3":
        passed = (
            rank is not None
            and rank <= 3
        )
    elif rule == "Empty":
        passed = len(data) == 0
    else:
        raise RuntimeError(
            f"未知规则：{rule}"
        )

    return {
        "rank": rank,
        "returned_count": len(data),
        "top1_image_id": (
            returned_ids[0]
            if returned_ids
            else ""
        ),
        "top1_similarity": (
            data[0].get("similarity", "")
            if data
            else ""
        ),
        "top3": "|".join(
            (
                f"{image_id}:"
                f"{item.get('similarity', '')}"
            )
            for image_id, item in zip(
                returned_ids[:3],
                data[:3],
            )
        ),
        "passed": passed,
        "latencies": latencies,
        "avg_latency_ms": (
            statistics.mean(latencies)
            if latencies
            else None
        ),
        "error": error,
    }


def metrics(rows: list[dict[str, Any]], prefix: str):
    positives = [
        row
        for row in rows
        if row["evaluation_rule"] != "Empty"
    ]
    negatives = [
        row
        for row in rows
        if row["evaluation_rule"] == "Empty"
    ]

    ranks = [
        row[f"{prefix}_rank"]
        for row in positives
    ]

    hit1 = sum(rank == 1 for rank in ranks) / len(ranks)
    hit3 = sum(
        isinstance(rank, int) and rank <= 3
        for rank in ranks
    ) / len(ranks)
    mrr = sum(
        1.0 / rank
        if isinstance(rank, int)
        else 0.0
        for rank in ranks
    ) / len(ranks)

    negative_rejection = sum(
        row[f"{prefix}_passed"]
        for row in negatives
    ) / len(negatives)

    pass_rate = sum(
        row[f"{prefix}_passed"]
        for row in rows
    ) / len(rows)

    return {
        "hit1": hit1,
        "hit3": hit3,
        "mrr": mrr,
        "negative_rejection": negative_rejection,
        "pass_rate": pass_rate,
    }


def main() -> None:
    args = parse_args()
    cases = read_cases(args.cases)
    id_to_url, url_to_id = load_gallery_mapping(
        args.user_id
    )

    print(f"回归用例：{len(cases)}")
    print(f"当前用户图库：{len(id_to_url)}")
    print("A组：原始查询")
    print("B组：确定性查询归一化")
    print("模型、阈值0.57、TopK均保持不变")

    for _ in range(args.warmup):
        post_search(
            args.endpoint,
            args.user_id,
            cases[0]["query"],
            args.timeout,
        )

    rows = []
    all_normalized_latencies = []

    for index, case in enumerate(
        cases,
        start=1,
    ):
        expected_ids = split_ids(
            case["expected_image_ids"]
        )
        raw_query = case["query"]
        normalized_query = normalize_search_query(
            raw_query
        )

        # 只重新请求归一化版本。
        # 原始组结果使用此前 blind_bge_http_results.csv。
        normalized = evaluate_one(
            endpoint=args.endpoint,
            user_id=args.user_id,
            query=normalized_query,
            expected_ids=expected_ids,
            rule=case["evaluation_rule"],
            url_to_id=url_to_id,
            repeat=args.repeat,
            timeout=args.timeout,
        )

        all_normalized_latencies.extend(
            normalized["latencies"]
        )

        row = {
            "case_id": case["case_id"],
            "case_type": case["case_type"],
            "raw_query": raw_query,
            "normalized_query": normalized_query,
            "evaluation_rule": case["evaluation_rule"],
            "expected_image_ids": "|".join(
                expected_ids
            ),
            "normalized_rank": (
                normalized["rank"] or ""
            ),
            "normalized_returned_count": (
                normalized["returned_count"]
            ),
            "normalized_top1_image_id": (
                normalized["top1_image_id"]
            ),
            "normalized_top1_similarity": (
                normalized["top1_similarity"]
            ),
            "normalized_top3": (
                normalized["top3"]
            ),
            "normalized_passed": (
                normalized["passed"]
            ),
            "normalized_avg_latency_ms": (
                round(
                    normalized["avg_latency_ms"],
                    3,
                )
                if normalized["avg_latency_ms"]
                is not None
                else ""
            ),
            "error": normalized["error"],
        }
        rows.append(row)

        print(
            f"[{index:02d}/{len(cases)}] "
            f"{case['case_id']} "
            f"{raw_query!r} -> "
            f"{normalized_query!r} "
            f"rank={normalized['rank'] or '-'} "
            f"pass={'Y' if normalized['passed'] else 'N'}"
        )

    positive_rows = [
        row
        for row in rows
        if row["evaluation_rule"] != "Empty"
    ]
    negative_rows = [
        row
        for row in rows
        if row["evaluation_rule"] == "Empty"
    ]

    hit1 = sum(
        row["normalized_rank"] == 1
        for row in positive_rows
    ) / len(positive_rows)

    hit3 = sum(
        isinstance(row["normalized_rank"], int)
        and row["normalized_rank"] <= 3
        for row in positive_rows
    ) / len(positive_rows)

    mrr = sum(
        1.0 / row["normalized_rank"]
        if isinstance(row["normalized_rank"], int)
        else 0.0
        for row in positive_rows
    ) / len(positive_rows)

    negative_rejection = sum(
        row["normalized_passed"]
        for row in negative_rows
    ) / len(negative_rows)

    pass_rate = sum(
        row["normalized_passed"]
        for row in rows
    ) / len(rows)

    results_path = (
        BASE_DIR
        / "normalized_bge_http_results.csv"
    )
    failures_path = (
        BASE_DIR
        / "normalized_bge_http_failures.csv"
    )
    summary_path = (
        BASE_DIR
        / "normalized_bge_http_summary.txt"
    )

    fieldnames = list(rows[0].keys())

    with results_path.open(
        "w",
        encoding="utf-8-sig",
        newline="",
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=fieldnames,
        )
        writer.writeheader()
        writer.writerows(rows)

    failures = [
        row
        for row in rows
        if not row["normalized_passed"]
        or row["error"]
    ]

    with failures_path.open(
        "w",
        encoding="utf-8-sig",
        newline="",
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=fieldnames,
        )
        writer.writeheader()
        writer.writerows(failures)

    summary = [
        "AIWear 查询归一化回归结果",
        "=" * 40,
        "说明：该40条集已用于错误分析，本轮属于回归测试，不再称为盲测。",
        "",
        "原始查询基线：",
        "- Hit@1：81.25%",
        "- Hit@3：87.50%",
        "- MRR：0.8438",
        "- 负例拒绝率：100.00%",
        "- 按规则通过率：90.00%",
        "",
        "归一化查询结果：",
        f"- Hit@1：{hit1:.2%}",
        f"- Hit@3：{hit3:.2%}",
        f"- MRR：{mrr:.4f}",
        f"- 负例拒绝率：{negative_rejection:.2%}",
        f"- 按规则通过率：{pass_rate:.2%}",
        "",
        f"平均响应时间：{statistics.mean(all_normalized_latencies):.2f} ms",
        f"P95：{percentile(all_normalized_latencies, 0.95):.2f} ms",
        f"P99：{percentile(all_normalized_latencies, 0.99):.2f} ms",
        f"失败用例数：{len(failures)}",
        "",
        "注意：",
        "- 本轮只验证查询归一化，不修改线上代码。",
        "- 若结果稳定改善，再把 normalizer 接入 server.py。",
        "- 接入后还需建立新的第二盲测集。",
    ]

    summary_path.write_text(
        "\n".join(summary) + "\n",
        encoding="utf-8",
    )

    print("\n" + "\n".join(summary))


if __name__ == "__main__":
    main()
