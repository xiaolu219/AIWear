#!/usr/bin/env python3
"""
AIWear CLIP 相似图片推荐评测。

说明：
- 查询图片本身属于图库，因此它通常排第1；
- 本脚本先验证“自身 Hit@1”，然后从结果中排除自身；
- 再评估人工标注的相似服装是否进入剩余结果 Top1 / Top3；
- 这是相似推荐评测，不是同图识别评测。

默认：
12张查询图 × 每张3次 = 36次HTTP请求。
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import mimetypes
import statistics
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any


BASE_DIR = Path("/home/ubuntu/aiwear-eval")
DEFAULT_CASES = BASE_DIR / "aiwear_clip_similar_12_cases.csv"
DEFAULT_GALLERY = BASE_DIR / "aiwear_gallery_10000001.csv"
DEFAULT_ENDPOINT = "http://127.0.0.1:5000/api/search-image"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--gallery", type=Path, default=DEFAULT_GALLERY)
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    parser.add_argument("--user-id", default="10000001")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=60.0)
    return parser.parse_args()


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def split_ids(value: str) -> list[str]:
    return [
        item.strip()
        for item in str(value or "").split("|")
        if item.strip()
    ]


def normalize_url(value: str) -> str:
    return str(value or "").strip().split("?", 1)[0].rstrip("/")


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


def download_file(url: str, target: Path, timeout: float) -> None:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "AIWear-Eval/1.0"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        target.write_bytes(response.read())


def multipart_body(
    user_id: str,
    file_path: Path,
) -> tuple[bytes, str]:
    boundary = f"----AIWearBoundary{uuid.uuid4().hex}"
    content_type = (
        mimetypes.guess_type(file_path.name)[0]
        or "application/octet-stream"
    )

    chunks = [
        f"--{boundary}\r\n".encode(),
        b'Content-Disposition: form-data; name="userId"\r\n\r\n',
        user_id.encode("utf-8"),
        b"\r\n",
        f"--{boundary}\r\n".encode(),
        (
            f'Content-Disposition: form-data; name="file"; '
            f'filename="{file_path.name}"\r\n'
        ).encode(),
        f"Content-Type: {content_type}\r\n\r\n".encode(),
        file_path.read_bytes(),
        b"\r\n",
        f"--{boundary}--\r\n".encode(),
    ]

    return b"".join(chunks), boundary


def post_image_search(
    endpoint: str,
    user_id: str,
    image_path: Path,
    timeout: float,
) -> tuple[list[dict[str, Any]], float]:
    body, boundary = multipart_body(user_id, image_path)

    request = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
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
        raw = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"HTTP {exc.code}: {raw[:500]}"
        ) from exc

    latency_ms = (time.perf_counter() - start) * 1000
    obj = json.loads(raw)

    if (
        status != 200
        or obj.get("code") != 200
        or not isinstance(obj.get("data"), list)
    ):
        raise RuntimeError(f"接口响应异常：{obj}")

    return obj["data"], latency_ms


def main() -> None:
    args = parse_args()
    cases = read_csv(args.cases)
    gallery = read_csv(args.gallery)

    url_to_id = {
        normalize_url(row["oss_url"]): row["image_id"]
        for row in gallery
        if row.get("oss_url")
    }

    print(f"相似推荐用例：{len(cases)}")
    print(f"图库映射：{len(url_to_id)}")
    print(f"每张重复：{args.repeat}")
    print("评测方式：自身排第1；排除自身后计算相似Hit@1/Hit@3")

    results: list[dict[str, Any]] = []
    all_latencies: list[float] = []
    request_errors = 0

    with tempfile.TemporaryDirectory(
        prefix="aiwear_clip_similar_"
    ) as temp_dir:
        temp_root = Path(temp_dir)

        for index, case in enumerate(cases, start=1):
            query_url = case["query_url"]
            suffix = Path(
                urllib.parse.urlparse(query_url).path
            ).suffix or ".jpg"
            image_path = temp_root / (
                f"{case['case_id']}_{case['query_image_id']}{suffix}"
            )
            download_file(query_url, image_path, args.timeout)

            first_data = None
            latencies: list[float] = []
            error = ""

            for _ in range(args.repeat):
                try:
                    data, latency = post_image_search(
                        args.endpoint,
                        args.user_id,
                        image_path,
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
            returned_ids = [
                url_to_id.get(
                    normalize_url(item.get("filePath", "")),
                    "UNKNOWN",
                )
                for item in data
            ]

            query_id = case["query_image_id"]
            self_rank = None

            for position, image_id in enumerate(returned_ids, start=1):
                if image_id == query_id:
                    self_rank = position
                    break

            filtered_pairs = [
                (image_id, item)
                for image_id, item in zip(returned_ids, data)
                if image_id != query_id
            ]
            filtered_ids = [
                image_id
                for image_id, _ in filtered_pairs
            ]

            expected_ids = set(
                split_ids(case["expected_similar_image_ids"])
            )

            similar_rank = None

            for position, image_id in enumerate(
                filtered_ids,
                start=1,
            ):
                if image_id in expected_ids:
                    similar_rank = position
                    break

            avg_latency = (
                statistics.mean(latencies)
                if latencies
                else None
            )

            row = {
                "case_id": case["case_id"],
                "group": case["group"],
                "query_image_id": query_id,
                "expected_similar_image_ids": "|".join(
                    sorted(expected_ids)
                ),
                "self_rank": self_rank or "",
                "similar_rank_after_self_excluded": similar_rank or "",
                "similar_hit1": similar_rank == 1,
                "similar_hit3": (
                    similar_rank is not None
                    and similar_rank <= 3
                ),
                "returned_count": len(data),
                "top3_after_self_excluded": "|".join(
                    (
                        f"{image_id}:"
                        f"{item.get('similarity', '')}"
                    )
                    for image_id, item in filtered_pairs[:3]
                ),
                "avg_latency_ms": (
                    round(avg_latency, 3)
                    if avg_latency is not None
                    else ""
                ),
                "error": error,
            }
            results.append(row)

            print(
                f"[{index:02d}/{len(cases)}] "
                f"{case['case_id']} "
                f"self={self_rank or '-'} "
                f"similar={similar_rank or '-'} "
                f"hit3={'Y' if row['similar_hit3'] else 'N'} "
                f"avg={avg_latency:.2f}ms"
                if avg_latency is not None
                else (
                    f"[{index:02d}/{len(cases)}] "
                    f"{case['case_id']} ERROR {error}"
                )
            )

    self_hit1 = sum(
        row["self_rank"] == 1
        for row in results
    ) / len(results)

    similar_hit1 = sum(
        row["similar_hit1"]
        for row in results
    ) / len(results)

    similar_hit3 = sum(
        row["similar_hit3"]
        for row in results
    ) / len(results)

    similar_mrr = sum(
        (
            1.0 / row["similar_rank_after_self_excluded"]
            if isinstance(
                row["similar_rank_after_self_excluded"],
                int,
            )
            else 0.0
        )
        for row in results
    ) / len(results)

    results_path = BASE_DIR / "clip_similar_http_results.csv"
    failures_path = BASE_DIR / "clip_similar_http_failures.csv"
    summary_path = BASE_DIR / "clip_similar_http_summary.txt"

    fields = list(results[0].keys())

    with results_path.open(
        "w",
        encoding="utf-8-sig",
        newline="",
    ) as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(results)

    failures = [
        row
        for row in results
        if not row["similar_hit3"] or row["error"]
    ]

    with failures_path.open(
        "w",
        encoding="utf-8-sig",
        newline="",
    ) as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(failures)

    summary = [
        "AIWear CLIP 相似图片推荐评测结果",
        "=" * 44,
        f"图库规模：{len(url_to_id)} 张",
        f"查询图片：{len(results)} 张",
        f"正式 HTTP 请求：{len(results) * args.repeat} 次",
        "",
        f"自身 Hit@1：{self_hit1:.2%}",
        f"排除自身后相似 Hit@1：{similar_hit1:.2%}",
        f"排除自身后相似 Hit@3：{similar_hit3:.2%}",
        f"排除自身后相似 MRR：{similar_mrr:.4f}",
        f"HTTP 请求错误数：{request_errors}",
        "",
        f"平均响应时间：{statistics.mean(all_latencies):.2f} ms",
        f"P50：{percentile(all_latencies, 0.50):.2f} ms",
        f"P95：{percentile(all_latencies, 0.95):.2f} ms",
        f"P99：{percentile(all_latencies, 0.99):.2f} ms",
        "",
        "验收参考：",
        "- 自身 Hit@1 = 100%",
        "- 排除自身后相似 Hit@1 ≥ 50%",
        "- 排除自身后相似 Hit@3 ≥ 75%",
        "- HTTP 请求错误数 = 0",
        "",
        "说明：相似服装具有主观性，本测试采用人工标签组，",
        "结果用于判断推荐能力，不等同于同图检索准确率。",
        "",
        f"失败用例数：{len(failures)}",
        f"完整结果：{results_path}",
        f"失败结果：{failures_path}",
    ]

    summary_path.write_text(
        "\n".join(summary) + "\n",
        encoding="utf-8",
    )

    print("\n" + "\n".join(summary))


if __name__ == "__main__":
    main()
