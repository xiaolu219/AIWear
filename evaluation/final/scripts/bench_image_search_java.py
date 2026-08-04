#!/usr/bin/env python3
"""
AIWear Java 图搜图阶梯并发压测。

默认接口：
    POST http://127.0.0.1:8081/api/file/search

测试方式：
1. 先调用 /api/file/my-images 获取当前用户第一张图片；
2. 下载该图片到内存；
3. 并发上传同一张图片执行图搜图；
4. 统计各阶段吞吐量、延迟和错误率。

默认阶段：
    1 / 2 / 5 / 10 并发
    每阶段预热 3 秒，正式测试 20 秒
    阶段之间冷却 5 秒

输出：
- image_search_benchmark_summary.txt
- image_search_benchmark_requests.csv
"""

from __future__ import annotations

import argparse
import csv
import io
import math
import os
import statistics
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests


BASE_DIR = Path("/home/ubuntu/aiwear-eval")


@dataclass
class Record:
    stage_concurrency: int
    worker: int
    http_status: int
    app_code: str
    latency_ms: float
    returned_count: int
    response_bytes: int
    top1_similarity: str
    success: bool
    error: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8081",
    )
    parser.add_argument(
        "--token",
        default=os.getenv("AIWEAR_TOKEN", ""),
    )
    parser.add_argument(
        "--stages",
        default="1,2,5,10",
    )
    parser.add_argument(
        "--warmup",
        type=float,
        default=3.0,
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=20.0,
    )
    parser.add_argument(
        "--cooldown",
        type=float,
        default=5.0,
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=60.0,
    )
    return parser.parse_args()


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


def parse_stages(value: str) -> list[int]:
    stages: list[int] = []

    for item in value.split(","):
        item = item.strip()

        if not item:
            continue

        concurrency = int(item)

        if concurrency <= 0:
            raise ValueError("并发数必须大于0")

        stages.append(concurrency)

    if not stages:
        raise ValueError("至少需要一个并发阶段")

    return stages


def get_probe_image(
    base_url: str,
    token: str,
    timeout: float,
) -> tuple[bytes, str]:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }

    response = requests.get(
        f"{base_url}/api/file/my-images",
        headers=headers,
        timeout=timeout,
    )

    try:
        obj: dict[str, Any] = response.json()
    except Exception as exc:
        raise RuntimeError(
            f"my-images响应不是JSON：{response.text[:300]}"
        ) from exc

    if (
        response.status_code != 200
        or obj.get("code") != 200
        or not isinstance(obj.get("data"), list)
        or not obj["data"]
    ):
        raise RuntimeError(
            f"my-images探测失败：HTTP={response.status_code}, "
            f"response={obj}"
        )

    image_url = ""

    for row in obj["data"]:
        if not isinstance(row, dict):
            continue

        image_url = normalize_url(
            row.get("ossUrl")
            or row.get("filePath")
            or row.get("url")
            or ""
        )

        if image_url:
            break

    if not image_url:
        raise RuntimeError("图库中未找到可下载图片")

    image_response = requests.get(
        image_url,
        timeout=timeout,
    )
    image_response.raise_for_status()

    if len(image_response.content) < 1024:
        raise RuntimeError("下载到的测试图片过小")

    return image_response.content, image_url


def parse_response(
    response: requests.Response,
) -> tuple[str, int, str]:
    try:
        obj = response.json()
    except Exception:
        return "", 0, ""

    code = str(obj.get("code", ""))
    data = obj.get("data")

    if not isinstance(data, list):
        return code, 0, ""

    top1_similarity = ""

    if data and isinstance(data[0], dict):
        value = data[0].get("similarity")

        if value is not None:
            top1_similarity = str(value)

    return code, len(data), top1_similarity


def worker_loop(
    *,
    worker_id: int,
    stage_concurrency: int,
    args: argparse.Namespace,
    image_bytes: bytes,
    barrier: threading.Barrier,
    warmup_deadline: float,
    test_deadline: float,
    output: list[Record],
    lock: threading.Lock,
) -> None:
    session = requests.Session()
    session.headers.update(
        {
            "Authorization": f"Bearer {args.token}",
            "Accept": "application/json",
        }
    )

    search_url = (
        args.base_url.rstrip("/")
        + "/api/file/search"
    )

    barrier.wait()

    while time.perf_counter() < test_deadline:
        started = time.perf_counter()

        status = 0
        code = ""
        returned_count = 0
        response_bytes = 0
        top1_similarity = ""
        success = False
        error = ""

        try:
            response = session.post(
                search_url,
                files={
                    "file": (
                        "benchmark.jpg",
                        io.BytesIO(image_bytes),
                        "image/jpeg",
                    )
                },
                timeout=args.timeout,
            )

            status = response.status_code
            response_bytes = len(response.content)
            (
                code,
                returned_count,
                top1_similarity,
            ) = parse_response(response)

            success = (
                status == 200
                and code == "200"
                and returned_count > 0
            )
        except Exception as exc:
            error = (
                f"{type(exc).__name__}: {exc}"
            )

        finished = time.perf_counter()

        if started >= warmup_deadline:
            record = Record(
                stage_concurrency=stage_concurrency,
                worker=worker_id,
                http_status=status,
                app_code=code,
                latency_ms=(
                    finished - started
                ) * 1000,
                returned_count=returned_count,
                response_bytes=response_bytes,
                top1_similarity=top1_similarity,
                success=success,
                error=error,
            )

            with lock:
                output.append(record)


def run_stage(
    concurrency: int,
    args: argparse.Namespace,
    image_bytes: bytes,
) -> list[Record]:
    print()
    print(
        f"开始阶段：并发={concurrency}，"
        f"预热={args.warmup:.0f}s，"
        f"正式={args.duration:.0f}s"
    )

    records: list[Record] = []
    lock = threading.Lock()
    barrier = threading.Barrier(
        concurrency + 1
    )

    base = time.perf_counter()
    warmup_deadline = base + args.warmup
    test_deadline = (
        warmup_deadline
        + args.duration
    )

    threads = [
        threading.Thread(
            target=worker_loop,
            kwargs={
                "worker_id": worker_id,
                "stage_concurrency": concurrency,
                "args": args,
                "image_bytes": image_bytes,
                "barrier": barrier,
                "warmup_deadline": warmup_deadline,
                "test_deadline": test_deadline,
                "output": records,
                "lock": lock,
            },
            daemon=True,
        )
        for worker_id in range(concurrency)
    ]

    for thread in threads:
        thread.start()

    barrier.wait()

    next_print = time.perf_counter() + 10

    while any(
        thread.is_alive()
        for thread in threads
    ):
        now = time.perf_counter()

        if now >= next_print:
            with lock:
                count = len(records)

            remaining = max(
                0.0,
                test_deadline - now,
            )

            print(
                f"并发={concurrency}："
                f"已记录 {count} 次，"
                f"剩余约 {remaining:.0f}s"
            )
            next_print = now + 10

        time.sleep(0.2)

    for thread in threads:
        thread.join()

    return records


def metrics(
    records: list[Record],
    duration: float,
) -> dict[str, float | int]:
    latencies = [
        record.latency_ms
        for record in records
    ]

    failures = [
        record
        for record in records
        if not record.success
    ]

    return {
        "samples": len(records),
        "failures": len(failures),
        "error_rate": (
            len(failures) / len(records)
            if records
            else 1.0
        ),
        "throughput": (
            len(records) / duration
            if duration > 0
            else 0.0
        ),
        "average": statistics.mean(
            latencies
        ),
        "median": statistics.median(
            latencies
        ),
        "p90": percentile(
            latencies,
            0.90,
        ),
        "p95": percentile(
            latencies,
            0.95,
        ),
        "p99": percentile(
            latencies,
            0.99,
        ),
        "minimum": min(latencies),
        "maximum": max(latencies),
    }


def main() -> None:
    args = parse_args()
    args.base_url = args.base_url.rstrip("/")
    stages = parse_stages(args.stages)

    if not args.token:
        raise SystemExit(
            "缺少JWT。先执行：\n"
            "export AIWEAR_TOKEN='当前有效JWT'"
        )

    if (
        not args.token.isascii()
        or len(args.token.split(".")) != 3
    ):
        raise SystemExit(
            "AIWEAR_TOKEN格式异常，"
            "必须是纯ASCII三段JWT"
        )

    image_bytes, image_url = (
        get_probe_image(
            args.base_url,
            args.token,
            args.timeout,
        )
    )

    print(
        f"测试图片：{image_url}"
    )
    print(
        f"图片大小：{len(image_bytes)} bytes"
    )
    print(
        "并发阶段："
        + " / ".join(
            str(item)
            for item in stages
        )
    )

    all_records: list[Record] = []
    stage_metrics: dict[
        int,
        dict[str, float | int],
    ] = {}

    for index, concurrency in enumerate(
        stages
    ):
        records = run_stage(
            concurrency,
            args,
            image_bytes,
        )

        if not records:
            raise RuntimeError(
                f"并发 {concurrency} "
                "没有采集到请求"
            )

        current = metrics(
            records,
            args.duration,
        )
        stage_metrics[concurrency] = current
        all_records.extend(records)

        print(
            f"阶段完成：并发={concurrency}，"
            f"QPS={current['throughput']:.2f}，"
            f"P95={current['p95']:.2f}ms，"
            f"Error={current['error_rate']:.2%}"
        )

        if index < len(stages) - 1:
            print(
                f"冷却 {args.cooldown:.0f}s……"
            )
            time.sleep(args.cooldown)

    requests_path = (
        BASE_DIR
        / "image_search_benchmark_requests.csv"
    )
    summary_path = (
        BASE_DIR
        / "image_search_benchmark_summary.txt"
    )

    with requests_path.open(
        "w",
        encoding="utf-8-sig",
        newline="",
    ) as file:
        writer = csv.writer(file)
        writer.writerow(
            [
                "stage_concurrency",
                "worker",
                "http_status",
                "app_code",
                "latency_ms",
                "returned_count",
                "response_bytes",
                "top1_similarity",
                "success",
                "error",
            ]
        )

        for record in all_records:
            writer.writerow(
                [
                    record.stage_concurrency,
                    record.worker,
                    record.http_status,
                    record.app_code,
                    round(
                        record.latency_ms,
                        3,
                    ),
                    record.returned_count,
                    record.response_bytes,
                    record.top1_similarity,
                    record.success,
                    record.error,
                ]
            )

    summary = [
        "AIWear Java图搜图阶梯并发压测结果",
        "=" * 48,
        (
            f"接口：{args.base_url}"
            "/api/file/search"
        ),
        f"测试图片：{image_url}",
        f"图片大小：{len(image_bytes)} bytes",
        (
            "并发阶段："
            + ", ".join(
                str(item)
                for item in stages
            )
        ),
        (
            f"每阶段预热："
            f"{args.warmup:.0f} 秒"
        ),
        (
            f"每阶段正式时长："
            f"{args.duration:.0f} 秒"
        ),
        "",
    ]

    for concurrency in stages:
        current = stage_metrics[
            concurrency
        ]

        summary.extend(
            [
                f"[并发 {concurrency}]",
                (
                    f"Samples："
                    f"{current['samples']}"
                ),
                (
                    f"Error %："
                    f"{current['error_rate']:.4%}"
                ),
                (
                    f"Throughput："
                    f"{current['throughput']:.2f} req/s"
                ),
                (
                    f"Average："
                    f"{current['average']:.2f} ms"
                ),
                (
                    f"Median："
                    f"{current['median']:.2f} ms"
                ),
                (
                    f"P90："
                    f"{current['p90']:.2f} ms"
                ),
                (
                    f"P95："
                    f"{current['p95']:.2f} ms"
                ),
                (
                    f"P99："
                    f"{current['p99']:.2f} ms"
                ),
                (
                    f"Max："
                    f"{current['maximum']:.2f} ms"
                ),
                "",
            ]
        )

    summary.extend(
        [
            "验收参考：",
            "- 所有阶段 Error = 0%",
            "- 1并发 P95 < 600ms",
            "- 2并发 P95 < 1000ms",
            "- 5并发重点观察吞吐平台与排队",
            "- 10并发重点观察错误率和尾延迟",
            "",
            f"逐请求结果：{requests_path}",
        ]
    )

    summary_path.write_text(
        "\n".join(summary) + "\n",
        encoding="utf-8",
    )

    print()
    print("\n".join(summary))


if __name__ == "__main__":
    main()
