#!/usr/bin/env python3
"""
AIWear 图搜图：10 张原图回归测试。

测试逻辑：
1. 从图库 CSV 读取 10 张目标图片；
2. 从 COS 下载原图到临时目录；
3. 通过 multipart/form-data 调用 Python 图搜图接口；
4. 检查原图对应 imageId 的排名与相似度；
5. 每张图片默认重复 3 次，共 30 次正式 HTTP 请求。

输出：
- clip_original_http_results.csv
- clip_original_http_failures.csv
- clip_original_http_summary.txt
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import mimetypes
import statistics
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any


BASE_DIR = Path("/home/ubuntu/aiwear-eval")
DEFAULT_CASES = BASE_DIR / "aiwear_image_search_original_10_cases.csv"
DEFAULT_GALLERY = BASE_DIR / "aiwear_gallery_10000001.csv"
DEFAULT_ENDPOINT = "http://127.0.0.1:5000/api/search-image"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--gallery", type=Path, default=DEFAULT_GALLERY)
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    parser.add_argument("--user-id", default="10000001")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=60.0)
    return parser.parse_args()


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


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
    fields: dict[str, str],
    file_field: str,
    file_path: Path,
) -> tuple[bytes, str]:
    boundary = f"----AIWearBoundary{uuid.uuid4().hex}"
    chunks: list[bytes] = []

    for name, value in fields.items():
        chunks.extend(
            [
                f"--{boundary}\r\n".encode(),
                (
                    f'Content-Disposition: form-data; '
                    f'name="{name}"\r\n\r\n'
                ).encode(),
                str(value).encode("utf-8"),
                b"\r\n",
            ]
        )

    content_type = (
        mimetypes.guess_type(file_path.name)[0]
        or "application/octet-stream"
    )

    chunks.extend(
        [
            f"--{boundary}\r\n".encode(),
            (
                f'Content-Disposition: form-data; '
                f'name="{file_field}"; '
                f'filename="{file_path.name}"\r\n'
            ).encode(),
            f"Content-Type: {content_type}\r\n\r\n".encode(),
            file_path.read_bytes(),
            b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ]
    )

    return b"".join(chunks), boundary


def post_image_search(
    endpoint: str,
    user_id: str,
    image_path: Path,
    timeout: float,
) -> tuple[list[dict[str, Any]], float]:
    body, boundary = multipart_body(
        {"userId": user_id},
        "file",
        image_path,
    )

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

    print(f"原图用例：{len(cases)}")
    print(f"当前图库映射：{len(url_to_id)}")
    print(f"接口：{args.endpoint}")
    print(f"每张重复：{args.repeat}")

    results: list[dict[str, Any]] = []
    all_latencies: list[float] = []
    request_errors = 0

    with tempfile.TemporaryDirectory(
        prefix="aiwear_clip_original_"
    ) as temp_dir:
        temp_root = Path(temp_dir)
        local_files: dict[str, Path] = {}

        print("\n下载 10 张原图……")
        for case in cases:
            url = case["oss_url"]
            suffix = Path(
                urllib.parse.urlparse(url).path
            ).suffix or ".jpg"
            target = temp_root / (
                f"{case['case_id']}_{case['expected_image_id']}{suffix}"
            )
            download_file(url, target, args.timeout)
            local_files[case["case_id"]] = target
            print(
                f"- {case['case_id']} "
                f"{target.name} {target.stat().st_size} bytes"
            )

        for _ in range(args.warmup):
            post_image_search(
                args.endpoint,
                args.user_id,
                local_files[cases[0]["case_id"]],
                args.timeout,
            )

        print("\n开始正式测试。")

        for index, case in enumerate(cases, start=1):
            image_path = local_files[case["case_id"]]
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

            expected_id = case["expected_image_id"]
            rank = None

            for position, image_id in enumerate(
                returned_ids,
                start=1,
            ):
                if image_id == expected_id:
                    rank = position
                    break

            top1_similarity = (
                float(data[0].get("similarity"))
                if data
                and data[0].get("similarity") not in (None, "")
                else None
            )

            avg_latency = (
                statistics.mean(latencies)
                if latencies
                else None
            )

            passed = rank == 1 and not error

            row = {
                "case_id": case["case_id"],
                "category": case["category"],
                "expected_image_id": expected_id,
                "rank": rank or "",
                "returned_count": len(data),
                "top1_image_id": (
                    returned_ids[0]
                    if returned_ids
                    else ""
                ),
                "top1_similarity": (
                    round(top1_similarity, 6)
                    if top1_similarity is not None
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
                f"rank={rank or '-'} "
                f"top1_sim="
                f"{top1_similarity if top1_similarity is not None else '-'} "
                f"pass={'Y' if passed else 'N'} "
                f"avg="
                f"{avg_latency:.2f}ms"
                if avg_latency is not None
                else (
                    f"[{index:02d}/{len(cases)}] "
                    f"{case['case_id']} ERROR {error}"
                )
            )

    hit1 = sum(row["rank"] == 1 for row in results) / len(results)
    hit3 = sum(
        isinstance(row["rank"], int) and row["rank"] <= 3
        for row in results
    ) / len(results)
    mrr = sum(
        1.0 / row["rank"]
        if isinstance(row["rank"], int)
        else 0.0
        for row in results
    ) / len(results)

    similarities = [
        float(row["top1_similarity"])
        for row in results
        if row["top1_similarity"] != ""
    ]

    results_path = BASE_DIR / "clip_original_http_results.csv"
    failures_path = BASE_DIR / "clip_original_http_failures.csv"
    summary_path = BASE_DIR / "clip_original_http_summary.txt"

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
        if not row["passed"] or row["error"]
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
        "AIWear CLIP 原图图搜图回归结果",
        "=" * 42,
        f"图库规模：{len(url_to_id)} 张",
        f"测试图片：{len(results)} 张",
        f"正式 HTTP 请求：{len(results) * args.repeat} 次",
        "",
        f"原图 Hit@1：{hit1:.2%}",
        f"原图 Hit@3：{hit3:.2%}",
        f"MRR：{mrr:.4f}",
        f"HTTP 请求错误数：{request_errors}",
        "",
        (
            f"Top1 平均相似度："
            f"{statistics.mean(similarities):.6f}"
            if similarities
            else "Top1 平均相似度：无"
        ),
        (
            f"Top1 最低相似度：{min(similarities):.6f}"
            if similarities
            else "Top1 最低相似度：无"
        ),
        "",
        f"平均响应时间：{statistics.mean(all_latencies):.2f} ms",
        f"P50：{percentile(all_latencies, 0.50):.2f} ms",
        f"P95：{percentile(all_latencies, 0.95):.2f} ms",
        f"P99：{percentile(all_latencies, 0.99):.2f} ms",
        "",
        "验收标准：",
        "- 原图 Hit@1 = 100%",
        "- 原图 Hit@3 = 100%",
        "- HTTP 请求错误数 = 0",
        "- Top1 相似度应接近 1.0",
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
