#!/usr/bin/env python3
"""
AIWear Java 文搜图阶梯并发压测。

默认接口：
    POST http://127.0.0.1:8081/api/file/search

请求：
    Authorization: Bearer <JWT>
    form-data / x-www-form-urlencoded:
        query=<中文服装描述>

默认阶段：
    1 / 5 / 10 / 20 并发
    每阶段预热 5 秒，正式测试 30 秒
    阶段之间冷却 3 秒

输出：
- text_search_benchmark_summary.txt
- text_search_benchmark_requests.csv
"""

from __future__ import annotations

import argparse
import csv
import itertools
import math
import os
import statistics
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import requests


BASE_DIR = Path("/home/ubuntu/aiwear-eval")

QUERIES = [
    "蓝色短袖上衣",
    "米色西装黑色内搭",
    "白色连衣裙",
    "花卉短袖衬衫",
    "黑色高领上衣灰色裤子",
    "粉色西装小白鞋",
    "红底小白花衬衫",
    "秋季米色针织上衣棕色短裤",
    "动漫少女服装",
    "白色婚纱",
    "牛仔裤",
    "简约通勤穿搭",
]


@dataclass
class Record:
    stage_concurrency: int
    worker: int
    query: str
    http_status: int
    app_code: str
    latency_ms: float
    returned_count: int
    response_bytes: int
    success: bool
    error: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--url",
        default="http://127.0.0.1:8081/api/file/search",
    )
    parser.add_argument(
        "--token",
        default=os.getenv("AIWEAR_TOKEN", ""),
    )
    parser.add_argument(
        "--stages",
        default="1,5,10,20",
        help="逗号分隔并发数，例如 1,5,10,20",
    )
    parser.add_argument(
        "--warmup",
        type=float,
        default=5.0,
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=30.0,
    )
    parser.add_argument(
        "--cooldown",
        type=float,
        default=3.0,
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


def parse_stage_list(value: str) -> list[int]:
    stages = []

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


def parse_response(
    response: requests.Response,
) -> tuple[str, int]:
    try:
        obj = response.json()
    except Exception:
        return "", 0

    code = str(obj.get("code", ""))
    data = obj.get("data")
    returned_count = (
        len(data)
        if isinstance(data, list)
        else 0
    )

    return code, returned_count


def worker_loop(
    *,
    worker_id: int,
    stage_concurrency: int,
    args: argparse.Namespace,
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

    query_iter = itertools.cycle(
        QUERIES[worker_id % len(QUERIES):]
        + QUERIES[:worker_id % len(QUERIES)]
    )

    barrier.wait()

    while time.perf_counter() < test_deadline:
        query = next(query_iter)
        started = time.perf_counter()

        status = 0
        code = ""
        returned_count = 0
        response_bytes = 0
        success = False
        error = ""

        try:
            response = session.post(
                args.url,
                data={"query": query},
                timeout=args.timeout,
            )
            status = response.status_code
            response_bytes = len(response.content)
            code, returned_count = parse_response(
                response
            )
            success = (
                status == 200
                and code == "200"
                and returned_count >= 0
            )
        except Exception as exc:
            error = (
                f"{type(exc).__name__}: {exc}"
            )

        finished = time.perf_counter()

        # 只记录预热之后发起的请求。
        if started >= warmup_deadline:
            record = Record(
                stage_concurrency=stage_concurrency,
                worker=worker_id,
                query=query,
                http_status=status,
                app_code=code,
                latency_ms=(
                    finished - started
                ) * 1000,
                returned_count=returned_count,
                response_bytes=response_bytes,
                success=success,
                error=error,
            )

            with lock:
                output.append(record)


def run_stage(
    concurrency: int,
    args: argparse.Namespace,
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


def stage_metrics(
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

    total_bytes = sum(
        record.response_bytes
        for record in records
    )

    return {
        "samples": len(records),
        "success": (
            len(records) - len(failures)
        ),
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
        "received_kb_sec": (
            total_bytes / 1024 / duration
        ),
    }


def main() -> None:
    args = parse_args()
    stages = parse_stage_list(
        args.stages
    )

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

    # 功能探测。
    probe = requests.post(
        args.url,
        headers={
            "Authorization": (
                f"Bearer {args.token}"
            ),
            "Accept": "application/json",
        },
        data={"query": QUERIES[0]},
        timeout=args.timeout,
    )

    code, returned_count = (
        parse_response(probe)
    )

    if (
        probe.status_code != 200
        or code != "200"
    ):
        raise SystemExit(
            "文搜图接口探测失败："
            f"HTTP={probe.status_code}，"
            f"code={code}，"
            f"body={probe.text[:500]}"
        )

    print(f"接口：{args.url}")
    print(
        f"探测成功：返回 {returned_count} 条"
    )
    print(
        "并发阶段："
        + " / ".join(
            str(item)
            for item in stages
        )
    )
    print(
        f"每阶段：预热 {args.warmup:.0f}s "
        f"+ 正式 {args.duration:.0f}s"
    )

    all_records: list[Record] = []
    metrics_by_stage: dict[
        int,
        dict[str, float | int],
    ] = {}

    for index, concurrency in enumerate(
        stages
    ):
        records = run_stage(
            concurrency,
            args,
        )

        if not records:
            raise RuntimeError(
                f"并发 {concurrency} "
                "没有采集到正式请求"
            )

        metrics = stage_metrics(
            records,
            args.duration,
        )
        metrics_by_stage[
            concurrency
        ] = metrics
        all_records.extend(records)

        print(
            f"阶段完成：并发={concurrency}，"
            f"QPS={metrics['throughput']:.2f}，"
            f"P95={metrics['p95']:.2f}ms，"
            f"Error={metrics['error_rate']:.2%}"
        )

        if index < len(stages) - 1:
            print(
                f"冷却 {args.cooldown:.0f}s……"
            )
            time.sleep(args.cooldown)

    requests_path = (
        BASE_DIR
        / "text_search_benchmark_requests.csv"
    )
    summary_path = (
        BASE_DIR
        / "text_search_benchmark_summary.txt"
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
                "query",
                "http_status",
                "app_code",
                "latency_ms",
                "returned_count",
                "response_bytes",
                "success",
                "error",
            ]
        )

        for record in all_records:
            writer.writerow(
                [
                    record.stage_concurrency,
                    record.worker,
                    record.query,
                    record.http_status,
                    record.app_code,
                    round(
                        record.latency_ms,
                        3,
                    ),
                    record.returned_count,
                    record.response_bytes,
                    record.success,
                    record.error,
                ]
            )

    summary = [
        "AIWear Java文搜图阶梯并发压测结果",
        "=" * 48,
        f"接口：{args.url}",
        (
            "并发阶段："
            + ", ".join(
                str(item)
                for item in stages
            )
        ),
        (
            f"每阶段预热：{args.warmup:.0f} 秒"
        ),
        (
            f"每阶段正式时长："
            f"{args.duration:.0f} 秒"
        ),
        "",
    ]

    for concurrency in stages:
        metrics = metrics_by_stage[
            concurrency
        ]

        summary.extend(
            [
                f"[并发 {concurrency}]",
                (
                    f"Samples："
                    f"{metrics['samples']}"
                ),
                (
                    f"Error %："
                    f"{metrics['error_rate']:.4%}"
                ),
                (
                    f"Throughput："
                    f"{metrics['throughput']:.2f} req/s"
                ),
                (
                    f"Average："
                    f"{metrics['average']:.2f} ms"
                ),
                (
                    f"Median："
                    f"{metrics['median']:.2f} ms"
                ),
                (
                    f"P90："
                    f"{metrics['p90']:.2f} ms"
                ),
                (
                    f"P95："
                    f"{metrics['p95']:.2f} ms"
                ),
                (
                    f"P99："
                    f"{metrics['p99']:.2f} ms"
                ),
                (
                    f"Max："
                    f"{metrics['maximum']:.2f} ms"
                ),
                "",
            ]
        )

    summary.extend(
        [
            "验收参考：",
            "- 所有阶段 Error = 0%",
            "- 1并发 P95 < 150ms",
            "- 5并发 P95 < 300ms",
            "- 10并发 P95 < 500ms",
            (
                "- 20并发用于识别饱和点，"
                "重点观察错误率和P95"
            ),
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
