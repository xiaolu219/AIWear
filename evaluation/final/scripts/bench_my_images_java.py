#!/usr/bin/env python3
"""
AIWear Java /api/file/my-images 并发压测。

默认条件：
- 并发：20
- 预热：10 秒
- 正式压测：120 秒
- 接口：http://127.0.0.1:8081/api/file/my-images
- Authorization 从 AIWEAR_TOKEN 环境变量读取

输出：
- my_images_benchmark_summary.txt
- my_images_benchmark_requests.csv

注意：
- 这是读取接口压测，不会修改业务数据；
- 正式统计只包含预热结束后的请求。
"""

from __future__ import annotations

import argparse
import csv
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
    worker: int
    status: int
    app_code: str
    latency_ms: float
    response_bytes: int
    success: bool
    error: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--url",
        default="http://127.0.0.1:8081/api/file/my-images",
    )
    parser.add_argument(
        "--token",
        default=os.getenv("AIWEAR_TOKEN", ""),
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=20,
    )
    parser.add_argument(
        "--warmup",
        type=float,
        default=10.0,
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=120.0,
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
    )
    return parser.parse_args()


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


def app_code(response: requests.Response) -> str:
    try:
        obj = response.json()
        return str(obj.get("code", ""))
    except Exception:
        return ""


def worker_loop(
    worker_id: int,
    args: argparse.Namespace,
    start_barrier: threading.Barrier,
    warmup_deadline: float,
    test_deadline: float,
    records: list[Record],
    lock: threading.Lock,
) -> None:
    session = requests.Session()
    session.headers.update(
        {
            "Authorization": f"Bearer {args.token}",
            "Accept": "application/json",
        }
    )

    start_barrier.wait()

    while time.perf_counter() < test_deadline:
        started = time.perf_counter()
        status = 0
        code = ""
        size = 0
        success = False
        error = ""

        try:
            response = session.get(
                args.url,
                timeout=args.timeout,
            )
            status = response.status_code
            size = len(response.content)
            code = app_code(response)
            success = (
                response.status_code == 200
                and code == "200"
            )
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"

        finished = time.perf_counter()

        # 只记录预热结束后发起的请求。
        if started >= warmup_deadline:
            record = Record(
                worker=worker_id,
                status=status,
                app_code=code,
                latency_ms=(finished - started) * 1000,
                response_bytes=size,
                success=success,
                error=error,
            )

            with lock:
                records.append(record)


def main() -> None:
    args = parse_args()

    if not args.token:
        raise SystemExit(
            "缺少 JWT。先执行：\n"
            "export AIWEAR_TOKEN='当前有效JWT'"
        )

    if (
        not args.token.isascii()
        or len(args.token.split(".")) != 3
    ):
        raise SystemExit(
            "AIWEAR_TOKEN 格式异常，必须是纯 ASCII 三段 JWT"
        )

    if args.concurrency <= 0:
        raise SystemExit("concurrency 必须大于 0")

    # 压测前先做一次功能探测。
    probe = requests.get(
        args.url,
        headers={
            "Authorization": f"Bearer {args.token}",
            "Accept": "application/json",
        },
        timeout=args.timeout,
    )

    try:
        probe_obj: dict[str, Any] = probe.json()
    except Exception as exc:
        raise SystemExit(
            f"探测响应不是 JSON：HTTP={probe.status_code}, "
            f"body={probe.text[:300]}"
        ) from exc

    if (
        probe.status_code != 200
        or probe_obj.get("code") != 200
        or not isinstance(probe_obj.get("data"), list)
    ):
        raise SystemExit(
            f"接口探测失败：HTTP={probe.status_code}, "
            f"response={probe_obj}"
        )

    gallery_count = len(probe_obj["data"])

    print(f"接口：{args.url}")
    print(f"当前图库：{gallery_count} 张")
    print(f"并发：{args.concurrency}")
    print(f"预热：{args.warmup:.0f} 秒")
    print(f"正式压测：{args.duration:.0f} 秒")
    print("开始运行……")

    records: list[Record] = []
    lock = threading.Lock()
    barrier = threading.Barrier(args.concurrency + 1)

    base = time.perf_counter()
    warmup_deadline = base + args.warmup
    test_deadline = warmup_deadline + args.duration

    threads = [
        threading.Thread(
            target=worker_loop,
            args=(
                worker_id,
                args,
                barrier,
                warmup_deadline,
                test_deadline,
                records,
                lock,
            ),
            daemon=True,
        )
        for worker_id in range(args.concurrency)
    ]

    for thread in threads:
        thread.start()

    barrier.wait()

    # 简单进度展示。
    next_print = time.perf_counter() + 10

    while any(thread.is_alive() for thread in threads):
        now = time.perf_counter()

        if now >= next_print:
            remaining = max(0.0, test_deadline - now)
            with lock:
                sample_count = len(records)

            print(
                f"已记录 {sample_count} 次正式请求，"
                f"剩余约 {remaining:.0f} 秒"
            )
            next_print = now + 10

        time.sleep(0.2)

    for thread in threads:
        thread.join()

    if not records:
        raise SystemExit("没有采集到正式压测请求")

    latencies = [
        record.latency_ms
        for record in records
    ]
    successes = [
        record
        for record in records
        if record.success
    ]
    failures = [
        record
        for record in records
        if not record.success
    ]

    sample_count = len(records)
    throughput = sample_count / args.duration
    error_rate = len(failures) / sample_count
    total_bytes = sum(
        record.response_bytes
        for record in records
    )
    received_kb_sec = (
        total_bytes / 1024 / args.duration
    )

    requests_path = (
        BASE_DIR
        / "my_images_benchmark_requests.csv"
    )
    summary_path = (
        BASE_DIR
        / "my_images_benchmark_summary.txt"
    )

    with requests_path.open(
        "w",
        encoding="utf-8-sig",
        newline="",
    ) as file:
        writer = csv.writer(file)
        writer.writerow(
            [
                "worker",
                "http_status",
                "app_code",
                "latency_ms",
                "response_bytes",
                "success",
                "error",
            ]
        )

        for record in records:
            writer.writerow(
                [
                    record.worker,
                    record.status,
                    record.app_code,
                    round(record.latency_ms, 3),
                    record.response_bytes,
                    record.success,
                    record.error,
                ]
            )

    summary = [
        "AIWear /api/file/my-images 并发压测结果",
        "=" * 50,
        f"接口：{args.url}",
        f"图库规模：{gallery_count} 张",
        f"并发数：{args.concurrency}",
        f"预热时间：{args.warmup:.0f} 秒",
        f"正式持续时间：{args.duration:.0f} 秒",
        "",
        f"Samples：{sample_count}",
        f"Success：{len(successes)}",
        f"Failures：{len(failures)}",
        f"Error %：{error_rate:.4%}",
        f"Throughput：{throughput:.2f} req/s",
        "",
        f"Average：{statistics.mean(latencies):.2f} ms",
        f"Median：{statistics.median(latencies):.2f} ms",
        f"P90：{percentile(latencies, 0.90):.2f} ms",
        f"P95：{percentile(latencies, 0.95):.2f} ms",
        f"P99：{percentile(latencies, 0.99):.2f} ms",
        f"Min：{min(latencies):.2f} ms",
        f"Max：{max(latencies):.2f} ms",
        "",
        f"Received：{received_kb_sec:.2f} KB/s",
        f"平均响应体：{total_bytes / sample_count:.2f} bytes",
        "",
        "历史基线（20并发、120秒）：",
        "- Throughput：约 108 req/s",
        "- Average：178 ms",
        "- P95：429 ms",
        "- P99：637.89 ms",
        "- Error：0%",
        "",
        "判定参考：",
        "- Error = 0%",
        "- Throughput 不低于历史基线的 90%",
        "- P95 不高于历史基线的 130%",
        "",
        f"逐请求结果：{requests_path}",
    ]

    summary_path.write_text(
        "\n".join(summary) + "\n",
        encoding="utf-8",
    )

    print("\n" + "\n".join(summary))


if __name__ == "__main__":
    main()
