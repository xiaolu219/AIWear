#!/usr/bin/env python3
"""
AIWear BGE 第二独立盲测：面向44张图库的60条冻结用例。

固定条件：
- BGE: BAAI/bge-small-zh-v1.5
- without_instruction
- threshold: 0.57
- TopK: 10

输入：
- /home/ubuntu/aiwear-eval/aiwear_bge_blind_v2_60_cases.csv

输出：
- blind_v2_bge_http_results.csv
- blind_v2_bge_http_failures.csv
- blind_v2_bge_http_summary.txt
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


BASE_DIR = Path("/home/ubuntu/aiwear-eval")
DEFAULT_CASES = BASE_DIR / "aiwear_bge_blind_v2_60_cases.csv"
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
    index = max(0, min(len(ordered) - 1, math.ceil(len(ordered) * ratio) - 1))
    return ordered[index]


def post_search(endpoint: str, user_id: str, query: str, timeout: float):
    body = urllib.parse.urlencode(
        {"userId": user_id, "query": query}
    ).encode("utf-8")
    request = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
            "Accept": "application/json",
        },
    )
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
            status = response.status
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {raw[:300]}") from exc
    latency = (time.perf_counter() - start) * 1000
    obj = json.loads(raw)
    if status != 200 or obj.get("code") != 200 or not isinstance(obj.get("data"), list):
        raise RuntimeError(f"接口响应异常：{obj}")
    return obj["data"], latency


def load_gallery_mapping(user_id: str):
    sys.path.insert(0, "/opt/bite_wear/python")
    import server

    redis_client = server._redis_client
    image_ids = {
        decode(item)
        for item in (redis_client.smembers(f"clip:user:{user_id}:image_ids") or [])
    }

    id_to_url = {}
    url_to_id = {}

    for image_id in sorted(image_ids):
        raw = redis_client.get(f"clip:image:{image_id}")
        if not raw:
            continue
        obj = json.loads(decode(raw))
        url = normalize_url(obj.get("ossUrl") or obj.get("filePath") or "")
        if url:
            id_to_url[image_id] = url
            url_to_id[url] = image_id

    return id_to_url, url_to_id


def main() -> None:
    args = parse_args()
    cases = read_cases(args.cases)
    id_to_url, url_to_id = load_gallery_mapping(args.user_id)

    print(f"盲测用例：{len(cases)}")
    print(f"当前用户图库：{len(id_to_url)}")
    print(f"接口：{args.endpoint}")
    print("固定配置：without_instruction / threshold=0.57 / TopK=10")

    for case in cases:
        if case["evaluation_rule"] != "Empty":
            missing = [
                image_id
                for image_id in split_ids(case["expected_image_ids"])
                if image_id not in id_to_url
            ]
            if missing:
                raise RuntimeError(
                    f"{case['case_id']} 目标图片不在当前用户图库：{missing}"
                )

    for _ in range(args.warmup):
        post_search(
            args.endpoint,
            args.user_id,
            cases[0]["query"],
            args.timeout,
        )

    results = []
    all_latencies = []
    request_errors = 0

    for index, case in enumerate(cases, start=1):
        first_data = None
        latencies = []
        error = ""

        for _ in range(args.repeat):
            try:
                data, latency = post_search(
                    args.endpoint,
                    args.user_id,
                    case["query"],
                    args.timeout,
                )
                latencies.append(latency)
                all_latencies.append(latency)
                if first_data is None:
                    first_data = data
            except Exception as exc:
                request_errors += 1
                error = str(exc)
                break

        data = first_data or []
        returned_urls = [
            normalize_url(item.get("filePath", ""))
            for item in data
        ]
        returned_ids = [
            url_to_id.get(url, f"UNKNOWN:{url.rsplit('/', 1)[-1]}")
            for url in returned_urls
        ]

        expected_ids = split_ids(case["expected_image_ids"])
        expected_set = set(expected_ids)
        rank = None

        for position, image_id in enumerate(returned_ids, start=1):
            if image_id in expected_set:
                rank = position
                break

        rule = case["evaluation_rule"]
        if rule == "Hit@1":
            passed = rank == 1
        elif rule == "Hit@3":
            passed = rank is not None and rank <= 3
        elif rule == "Empty":
            passed = len(data) == 0
        else:
            raise RuntimeError(f"未知规则：{rule}")

        avg_latency = statistics.mean(latencies) if latencies else None

        row = {
            "case_id": case["case_id"],
            "case_type": case["case_type"],
            "query": case["query"],
            "evaluation_rule": rule,
            "expected_image_ids": "|".join(expected_ids),
            "rank": rank or "",
            "returned_count": len(data),
            "top1_image_id": returned_ids[0] if returned_ids else "",
            "top1_similarity": data[0].get("similarity", "") if data else "",
            "top3": "|".join(
                f"{image_id}:{item.get('similarity', '')}"
                for image_id, item in zip(returned_ids[:3], data[:3])
            ),
            "passed": passed,
            "avg_latency_ms": round(avg_latency, 3) if avg_latency is not None else "",
            "error": error,
        }
        results.append(row)

        print(
            f"[{index:02d}/{len(cases)}] {case['case_id']} "
            f"rule={rule} rank={rank or '-'} returned={len(data)} "
            f"pass={'Y' if passed else 'N'} "
            f"avg={avg_latency:.2f}ms"
            if avg_latency is not None
            else f"[{index:02d}/{len(cases)}] {case['case_id']} ERROR {error}"
        )

    positives = [row for row in results if row["evaluation_rule"] != "Empty"]
    negatives = [row for row in results if row["evaluation_rule"] == "Empty"]

    hit1 = sum(row["rank"] == 1 for row in positives) / len(positives)
    hit3 = sum(
        isinstance(row["rank"], int) and row["rank"] <= 3
        for row in positives
    ) / len(positives)
    mrr = sum(
        (1.0 / row["rank"]) if isinstance(row["rank"], int) else 0.0
        for row in positives
    ) / len(positives)
    negative_rejection = sum(row["passed"] for row in negatives) / len(negatives)
    rule_pass_rate = sum(row["passed"] for row in results) / len(results)

    results_path = BASE_DIR / "blind_v2_bge_http_results.csv"
    failures_path = BASE_DIR / "blind_v2_bge_http_failures.csv"
    summary_path = BASE_DIR / "blind_v2_bge_http_summary.txt"

    fields = list(results[0].keys())
    with results_path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(results)

    failures = [row for row in results if not row["passed"] or row["error"]]
    with failures_path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(failures)

    summary = [
        "AIWear BGE 第二独立盲测结果（44张图库）",
        "=" * 40,
        f"当前用户图库：{len(id_to_url)} 张",
        f"测试集：{len(results)} 条（正例 {len(positives)}，负例 {len(negatives)}）",
        f"正式 HTTP 请求：{len(results) * args.repeat} 次",
        "",
        f"Hit@1：{hit1:.2%}",
        f"Hit@3：{hit3:.2%}",
        f"MRR：{mrr:.4f}",
        f"负例拒绝率：{negative_rejection:.2%}",
        f"按用例规则通过率：{rule_pass_rate:.2%}",
        f"HTTP 请求错误数：{request_errors}",
        "",
        f"平均响应时间：{statistics.mean(all_latencies):.2f} ms",
        f"P50：{percentile(all_latencies, 0.50):.2f} ms",
        f"P95：{percentile(all_latencies, 0.95):.2f} ms",
        f"P99：{percentile(all_latencies, 0.99):.2f} ms",
        "",
        "验收下限：",
        "- Hit@1 ≥ 80%",
        "- Hit@3 ≥ 92%",
        "- 负例拒绝率 ≥ 80%",
        "- HTTP 请求错误数 = 0",
        "- 按用例规则通过率 ≥ 85%",
        "- 本机 P95 < 120 ms",
        "",
        f"失败用例数：{len(failures)}",
        f"完整结果：{results_path}",
        f"失败结果：{failures_path}",
        "",
        "约束：不得根据本轮结果调整模型、0.57阈值、TopK或归一化规则；先完成失败分类。",
    ]

    summary_path.write_text("\n".join(summary) + "\n", encoding="utf-8")
    print("\n" + "\n".join(summary))


if __name__ == "__main__":
    main()
