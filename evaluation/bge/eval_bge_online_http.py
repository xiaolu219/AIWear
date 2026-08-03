#!/usr/bin/env python3
"""
AIWear BGE 文搜图线上 HTTP 回归评测。

默认读取：
- /home/ubuntu/aiwear-eval/aiwear_text_search_cases.csv
- /home/ubuntu/aiwear-eval/aiwear_eval_images.csv

默认请求：
- POST http://127.0.0.1:5000/api/search-image
- userId=10000001

输出：
- online_bge_http_results.csv
- online_bge_http_summary.txt
- online_bge_http_failures.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


DEFAULT_DIR = Path("/home/ubuntu/aiwear-eval")
DEFAULT_CASES = DEFAULT_DIR / "aiwear_text_search_cases.csv"
DEFAULT_IMAGES = DEFAULT_DIR / "aiwear_eval_images.csv"
DEFAULT_ENDPOINT = "http://127.0.0.1:5000/api/search-image"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="AIWear BGE 文搜图线上 HTTP 回归评测"
    )
    parser.add_argument(
        "--cases",
        type=Path,
        default=DEFAULT_CASES,
        help=f"测试集 CSV，默认：{DEFAULT_CASES}",
    )
    parser.add_argument(
        "--images",
        type=Path,
        default=DEFAULT_IMAGES,
        help=f"图库映射 CSV，默认：{DEFAULT_IMAGES}",
    )
    parser.add_argument(
        "--endpoint",
        default=DEFAULT_ENDPOINT,
        help=f"Python 检索接口，默认：{DEFAULT_ENDPOINT}",
    )
    parser.add_argument(
        "--user-id",
        default="10000001",
        help="评测用户 ID，默认：10000001",
    )
    parser.add_argument(
        "--repeat",
        type=int,
        default=3,
        help="每条查询重复请求次数，默认：3",
    )
    parser.add_argument(
        "--warmup",
        type=int,
        default=2,
        help="正式计时前预热次数，默认：2",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=15.0,
        help="单次 HTTP 超时秒数，默认：15",
    )
    return parser.parse_args()


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        raise FileNotFoundError(f"文件不存在：{path}")

    with path.open(
        "r",
        encoding="utf-8-sig",
        newline="",
    ) as file:
        return list(csv.DictReader(file))


def normalize_url(value: str) -> str:
    return str(value or "").strip().split("?", 1)[0].rstrip("/")


def split_expected_ids(value: str) -> list[str]:
    text = str(value or "").strip()

    if not text:
        return []

    for separator in ("|", ",", "，", ";", "；"):
        text = text.replace(separator, "|")

    return [
        item.strip()
        for item in text.split("|")
        if item.strip()
    ]


def is_negative_case(case_type: str) -> bool:
    value = str(case_type or "").strip().lower()
    return (
        value == "负例"
        or value.startswith("n")
        or "negative" in value
        or "负" in value
    )


def percentile(values: list[float], ratio: float) -> float:
    if not values:
        return math.nan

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
    *,
    endpoint: str,
    user_id: str,
    query: str,
    timeout: float,
) -> tuple[dict[str, Any], float]:
    payload = urllib.parse.urlencode(
        {
            "userId": user_id,
            "query": query,
        }
    ).encode("utf-8")

    request = urllib.request.Request(
        endpoint,
        data=payload,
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
            body = response.read().decode("utf-8")
            status = response.status
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"HTTP {exc.code}：{body[:500]}"
        ) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"接口不可达：{exc}"
        ) from exc

    latency_ms = (
        time.perf_counter() - start
    ) * 1000

    if status != 200:
        raise RuntimeError(
            f"HTTP 状态异常：{status}，响应：{body[:500]}"
        )

    try:
        obj = json.loads(body)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"响应不是合法 JSON：{body[:500]}"
        ) from exc

    if obj.get("code") != 200:
        raise RuntimeError(
            f"业务响应异常：{obj}"
        )

    if not isinstance(obj.get("data"), list):
        raise RuntimeError(
            f"响应 data 不是数组：{obj}"
        )

    return obj, latency_ms


def get_required(
    row: dict[str, str],
    candidates: tuple[str, ...],
    label: str,
) -> str:
    for key in candidates:
        if key in row and str(row[key]).strip():
            return str(row[key]).strip()

    raise KeyError(
        f"CSV 缺少字段“{label}”，候选列：{candidates}"
    )


def main() -> None:
    args = parse_args()

    if args.repeat < 1:
        raise ValueError("--repeat 必须大于等于 1")

    cases = read_csv(args.cases)
    images = read_csv(args.images)

    id_to_url: dict[str, str] = {}
    url_to_id: dict[str, str] = {}

    for row in images:
        image_id = get_required(
            row,
            ("image_id", "imageId", "图片ID"),
            "image_id",
        )
        oss_url = get_required(
            row,
            ("oss_url", "ossUrl", "filePath", "图片地址"),
            "oss_url",
        )

        normalized = normalize_url(oss_url)
        id_to_url[image_id] = normalized
        url_to_id[normalized] = image_id

    parsed_cases: list[dict[str, Any]] = []

    for row in cases:
        case_id = get_required(
            row,
            ("case_id", "caseId", "用例编号"),
            "case_id",
        )
        case_type = get_required(
            row,
            ("case_type", "caseType", "用例类型"),
            "case_type",
        )
        query = get_required(
            row,
            ("query", "查询词", "查询"),
            "query",
        )

        expected_raw = ""
        for key in (
            "expected_image_ids",
            "expectedImageIds",
            "expected_image_id",
            "expectedImageId",
            "目标imageId",
        ):
            if key in row:
                expected_raw = str(row[key] or "")
                break

        expected_ids = split_expected_ids(expected_raw)
        expected_urls = {
            id_to_url[image_id]
            for image_id in expected_ids
            if image_id in id_to_url
        }

        if not is_negative_case(case_type):
            missing = [
                image_id
                for image_id in expected_ids
                if image_id not in id_to_url
            ]
            if missing:
                raise RuntimeError(
                    f"{case_id} 的目标 imageId 不在图库映射中：{missing}"
                )

        parsed_cases.append(
            {
                "case_id": case_id,
                "case_type": case_type,
                "query": query,
                "expected_ids": expected_ids,
                "expected_urls": expected_urls,
                "negative": is_negative_case(case_type),
            }
        )

    print(f"测试用例：{len(parsed_cases)}")
    print(f"图库映射：{len(id_to_url)}")
    print(f"接口：{args.endpoint}")
    print(f"用户：{args.user_id}")
    print(f"每条重复：{args.repeat}")

    if not parsed_cases:
        raise RuntimeError("测试集为空")

    warmup_query = parsed_cases[0]["query"]

    print(f"\n预热 {args.warmup} 次……")

    for _ in range(args.warmup):
        post_search(
            endpoint=args.endpoint,
            user_id=args.user_id,
            query=warmup_query,
            timeout=args.timeout,
        )

    print("预热完成，开始正式评测。\n")

    results: list[dict[str, Any]] = []
    all_latencies: list[float] = []
    http_errors = 0

    for index, case in enumerate(parsed_cases, start=1):
        response_data: list[dict[str, Any]] | None = None
        latencies: list[float] = []
        error_message = ""

        for _ in range(args.repeat):
            try:
                obj, latency_ms = post_search(
                    endpoint=args.endpoint,
                    user_id=args.user_id,
                    query=case["query"],
                    timeout=args.timeout,
                )
                latencies.append(latency_ms)
                all_latencies.append(latency_ms)

                if response_data is None:
                    response_data = obj["data"]
            except Exception as exc:
                http_errors += 1
                error_message = str(exc)
                break

        if response_data is None:
            response_data = []

        returned_urls = [
            normalize_url(item.get("filePath", ""))
            for item in response_data
        ]

        returned_ids = [
            url_to_id.get(url, f"UNKNOWN:{url.rsplit('/', 1)[-1]}")
            for url in returned_urls
        ]

        rank: int | None = None

        if not case["negative"]:
            for position, returned_url in enumerate(
                returned_urls,
                start=1,
            ):
                if returned_url in case["expected_urls"]:
                    rank = position
                    break

        negative_rejected = (
            case["negative"]
            and len(response_data) == 0
        )

        result = {
            "case_id": case["case_id"],
            "case_type": case["case_type"],
            "query": case["query"],
            "expected_image_ids": "|".join(
                case["expected_ids"]
            ),
            "rank": rank or "",
            "returned_count": len(response_data),
            "top1_image_id": (
                returned_ids[0]
                if returned_ids
                else ""
            ),
            "top1_similarity": (
                response_data[0].get("similarity", "")
                if response_data
                else ""
            ),
            "top3": "|".join(
                f"{image_id}:{item.get('similarity', '')}"
                for image_id, item in zip(
                    returned_ids[:3],
                    response_data[:3],
                )
            ),
            "negative_rejected": (
                negative_rejected
                if case["negative"]
                else ""
            ),
            "avg_latency_ms": (
                statistics.mean(latencies)
                if latencies
                else ""
            ),
            "min_latency_ms": (
                min(latencies)
                if latencies
                else ""
            ),
            "max_latency_ms": (
                max(latencies)
                if latencies
                else ""
            ),
            "error": error_message,
        }
        results.append(result)

        rank_text = (
            str(rank)
            if rank is not None
            else "-"
        )

        print(
            f"[{index:02d}/{len(parsed_cases)}] "
            f"{case['case_id']} "
            f"rank={rank_text} "
            f"returned={len(response_data)} "
            f"avg={result['avg_latency_ms']:.2f}ms"
            if latencies
            else (
                f"[{index:02d}/{len(parsed_cases)}] "
                f"{case['case_id']} ERROR {error_message}"
            )
        )

    positives = [
        row
        for row in results
        if not is_negative_case(row["case_type"])
    ]
    negatives = [
        row
        for row in results
        if is_negative_case(row["case_type"])
    ]

    hit1_count = sum(row["rank"] == 1 for row in positives)
    hit3_count = sum(
        isinstance(row["rank"], int)
        and row["rank"] <= 3
        for row in positives
    )
    rr_sum = sum(
        1.0 / row["rank"]
        if isinstance(row["rank"], int)
        else 0.0
        for row in positives
    )
    negative_pass_count = sum(
        row["negative_rejected"] is True
        for row in negatives
    )

    hit1 = hit1_count / len(positives)
    hit3 = hit3_count / len(positives)
    mrr = rr_sum / len(positives)
    negative_rejection = (
        negative_pass_count / len(negatives)
    )

    output_dir = args.cases.parent
    results_path = output_dir / "online_bge_http_results.csv"
    summary_path = output_dir / "online_bge_http_summary.txt"
    failures_path = output_dir / "online_bge_http_failures.csv"

    fieldnames = [
        "case_id",
        "case_type",
        "query",
        "expected_image_ids",
        "rank",
        "returned_count",
        "top1_image_id",
        "top1_similarity",
        "top3",
        "negative_rejected",
        "avg_latency_ms",
        "min_latency_ms",
        "max_latency_ms",
        "error",
    ]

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

        for row in results:
            output_row = dict(row)
            for key in (
                "avg_latency_ms",
                "min_latency_ms",
                "max_latency_ms",
            ):
                if isinstance(output_row[key], float):
                    output_row[key] = round(
                        output_row[key],
                        3,
                    )
            writer.writerow(output_row)

    failures = [
        row
        for row in results
        if row["error"]
        or (
            not is_negative_case(row["case_type"])
            and row["rank"] != 1
        )
        or (
            is_negative_case(row["case_type"])
            and row["negative_rejected"] is not True
        )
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

    summary_lines = [
        "AIWear BGE 线上 HTTP 回归评测",
        "=" * 44,
        f"接口：{args.endpoint}",
        f"用户 ID：{args.user_id}",
        f"测试用例：{len(results)}",
        f"正例：{len(positives)}",
        f"负例：{len(negatives)}",
        f"每条重复请求：{args.repeat}",
        "",
        f"Hit@1：{hit1:.2%}（{hit1_count}/{len(positives)}）",
        f"Hit@3：{hit3:.2%}（{hit3_count}/{len(positives)}）",
        f"MRR：{mrr:.4f}",
        (
            "负例拒绝率："
            f"{negative_rejection:.2%}"
            f"（{negative_pass_count}/{len(negatives)}）"
        ),
        f"HTTP 请求错误数：{http_errors}",
        "",
        (
            "平均响应时间："
            f"{statistics.mean(all_latencies):.2f} ms"
            if all_latencies
            else "平均响应时间：无数据"
        ),
        (
            f"P50：{percentile(all_latencies, 0.50):.2f} ms"
            if all_latencies
            else "P50：无数据"
        ),
        (
            f"P95：{percentile(all_latencies, 0.95):.2f} ms"
            if all_latencies
            else "P95：无数据"
        ),
        (
            f"P99：{percentile(all_latencies, 0.99):.2f} ms"
            if all_latencies
            else "P99：无数据"
        ),
        "",
        "离线对照：",
        "- BGE 无指令模式：Hit@1 96.77%，Hit@3 100%，MRR 0.9839",
        "- 字符匹配基线：Hit@1 90.32%，Hit@3 96.77%，MRR 0.9355",
        "",
        f"异常/非首位用例数：{len(failures)}",
        f"完整结果：{results_path}",
        f"异常结果：{failures_path}",
    ]

    summary_path.write_text(
        "\n".join(summary_lines) + "\n",
        encoding="utf-8",
    )

    print("\n" + "=" * 72)
    print("\n".join(summary_lines))
    print("\n评测完成。")


if __name__ == "__main__":
    main()
