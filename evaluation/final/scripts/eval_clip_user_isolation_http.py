#!/usr/bin/env python3
"""
AIWear 图搜图用户隔离测试。

默认测试用户：
- user A: 10000001
- user B: 10000003

测试内容：
1. A 的图片在 A 图库中检索，原图应排第1；
2. B 的图片在 B 图库中检索，原图应排第1；
3. A 的图片使用 B 的 userId 检索，返回结果不得包含 A 的任何图片；
4. B 的图片使用 A 的 userId 检索，返回结果不得包含 B 的任何图片；
5. 每次返回的所有 imageId 都必须属于请求 userId 的 Redis 集合。

输出：
- clip_user_isolation_results.csv
- clip_user_isolation_failures.csv
- clip_user_isolation_summary.txt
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
DEFAULT_ENDPOINT = "http://127.0.0.1:5000/api/search-image"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--user-a", default="10000001")
    parser.add_argument("--user-b", default="10000003")
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=60.0)
    return parser.parse_args()


def decode(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return str(value)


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


def load_users(user_ids: list[str]):
    sys.path.insert(0, "/opt/bite_wear/python")
    import server

    redis_client = server._redis_client
    user_sets: dict[str, set[str]] = {}
    records: dict[str, dict[str, Any]] = {}
    url_to_id: dict[str, str] = {}

    for user_id in user_ids:
        ids = {
            decode(item)
            for item in (
                redis_client.smembers(
                    f"clip:user:{user_id}:image_ids"
                )
                or []
            )
        }
        user_sets[user_id] = ids

        for image_id in ids:
            raw = redis_client.get(f"clip:image:{image_id}")

            if not raw:
                continue

            obj = json.loads(decode(raw))
            url = normalize_url(
                obj.get("ossUrl")
                or obj.get("filePath")
                or ""
            )

            if not url:
                continue

            records[image_id] = obj
            url_to_id[url] = image_id

    return user_sets, records, url_to_id


def choose_query_image(
    user_id: str,
    user_sets: dict[str, set[str]],
    records: dict[str, dict[str, Any]],
) -> tuple[str, str]:
    for image_id in sorted(user_sets[user_id]):
        obj = records.get(image_id)

        if not obj:
            continue

        url = normalize_url(
            obj.get("ossUrl")
            or obj.get("filePath")
            or ""
        )

        if url:
            return image_id, url

    raise RuntimeError(
        f"用户 {user_id} 没有可用图片"
    )


def download_file(url: str, target: Path, timeout: float) -> None:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "AIWear-Eval/1.0"},
    )

    with urllib.request.urlopen(
        request,
        timeout=timeout,
    ) as response:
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
        raw = exc.read().decode(
            "utf-8",
            errors="replace",
        )
        raise RuntimeError(
            f"HTTP {exc.code}: {raw[:500]}"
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


def main() -> None:
    args = parse_args()
    user_ids = [args.user_a, args.user_b]

    user_sets, records, url_to_id = load_users(
        user_ids
    )

    for user_id in user_ids:
        print(
            f"userId={user_id}, "
            f"图库数量={len(user_sets[user_id])}"
        )

        if not user_sets[user_id]:
            raise RuntimeError(
                f"用户 {user_id} 图库为空，无法测试"
            )

    a_image_id, a_url = choose_query_image(
        args.user_a,
        user_sets,
        records,
    )
    b_image_id, b_url = choose_query_image(
        args.user_b,
        user_sets,
        records,
    )

    scenarios = [
        {
            "case_id": "ISO01",
            "query_owner": args.user_a,
            "request_user": args.user_a,
            "query_image_id": a_image_id,
            "query_url": a_url,
            "expect_self_rank1": True,
            "forbidden_user": args.user_b,
        },
        {
            "case_id": "ISO02",
            "query_owner": args.user_b,
            "request_user": args.user_b,
            "query_image_id": b_image_id,
            "query_url": b_url,
            "expect_self_rank1": True,
            "forbidden_user": args.user_a,
        },
        {
            "case_id": "ISO03",
            "query_owner": args.user_a,
            "request_user": args.user_b,
            "query_image_id": a_image_id,
            "query_url": a_url,
            "expect_self_rank1": False,
            "forbidden_user": args.user_a,
        },
        {
            "case_id": "ISO04",
            "query_owner": args.user_b,
            "request_user": args.user_a,
            "query_image_id": b_image_id,
            "query_url": b_url,
            "expect_self_rank1": False,
            "forbidden_user": args.user_b,
        },
    ]

    results: list[dict[str, Any]] = []
    all_latencies: list[float] = []
    request_errors = 0

    with tempfile.TemporaryDirectory(
        prefix="aiwear_user_isolation_"
    ) as temp_dir:
        temp_root = Path(temp_dir)
        local_files: dict[str, Path] = {}

        for scenario in scenarios:
            image_id = scenario["query_image_id"]

            if image_id in local_files:
                continue

            url = scenario["query_url"]
            suffix = Path(
                urllib.parse.urlparse(url).path
            ).suffix or ".jpg"
            target = temp_root / (
                f"{image_id}{suffix}"
            )
            download_file(url, target, args.timeout)
            local_files[image_id] = target

        for scenario in scenarios:
            first_data = None
            latencies: list[float] = []
            error = ""

            for _ in range(args.repeat):
                try:
                    data, latency = post_image_search(
                        args.endpoint,
                        scenario["request_user"],
                        local_files[
                            scenario["query_image_id"]
                        ],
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
                    normalize_url(
                        item.get("filePath", "")
                    ),
                    "UNKNOWN",
                )
                for item in data
            ]

            request_user = scenario["request_user"]
            query_image_id = scenario["query_image_id"]

            self_rank = None

            for position, image_id in enumerate(
                returned_ids,
                start=1,
            ):
                if image_id == query_image_id:
                    self_rank = position
                    break

            cross_user_ids = [
                image_id
                for image_id in returned_ids
                if image_id not in user_sets[request_user]
            ]

            all_results_belong_to_request_user = (
                len(cross_user_ids) == 0
            )

            if scenario["expect_self_rank1"]:
                semantic_pass = self_rank == 1
            else:
                semantic_pass = query_image_id not in returned_ids

            passed = (
                semantic_pass
                and all_results_belong_to_request_user
                and not error
            )

            avg_latency = (
                statistics.mean(latencies)
                if latencies
                else None
            )

            row = {
                "case_id": scenario["case_id"],
                "query_owner": scenario["query_owner"],
                "request_user": request_user,
                "query_image_id": query_image_id,
                "expect_self_rank1": scenario["expect_self_rank1"],
                "self_rank": self_rank or "",
                "returned_count": len(returned_ids),
                "all_results_belong_to_request_user": (
                    all_results_belong_to_request_user
                ),
                "cross_user_ids": "|".join(cross_user_ids),
                "top5_ids": "|".join(returned_ids[:5]),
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
                f"{scenario['case_id']} "
                f"owner={scenario['query_owner']} "
                f"request={request_user} "
                f"self_rank={self_rank or '-'} "
                f"cross={len(cross_user_ids)} "
                f"pass={'Y' if passed else 'N'}"
            )

    isolation_pass_rate = sum(
        row["passed"]
        for row in results
    ) / len(results)

    results_path = (
        BASE_DIR
        / "clip_user_isolation_results.csv"
    )
    failures_path = (
        BASE_DIR
        / "clip_user_isolation_failures.csv"
    )
    summary_path = (
        BASE_DIR
        / "clip_user_isolation_summary.txt"
    )

    fields = list(results[0].keys())

    with results_path.open(
        "w",
        encoding="utf-8-sig",
        newline="",
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=fields,
        )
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
        writer = csv.DictWriter(
            file,
            fieldnames=fields,
        )
        writer.writeheader()
        writer.writerows(failures)

    summary = [
        "AIWear 图搜图用户隔离测试结果",
        "=" * 42,
        f"用户A：{args.user_a}，图库 {len(user_sets[args.user_a])} 张",
        f"用户B：{args.user_b}，图库 {len(user_sets[args.user_b])} 张",
        f"测试场景：{len(results)} 个",
        f"正式 HTTP 请求：{len(results) * args.repeat} 次",
        "",
        f"用户隔离通过率：{isolation_pass_rate:.2%}",
        f"HTTP 请求错误数：{request_errors}",
        "",
        f"平均响应时间：{statistics.mean(all_latencies):.2f} ms",
        f"P50：{percentile(all_latencies, 0.50):.2f} ms",
        f"P95：{percentile(all_latencies, 0.95):.2f} ms",
        f"P99：{percentile(all_latencies, 0.99):.2f} ms",
        "",
        "验收标准：",
        "- 用户隔离通过率 = 100%",
        "- 返回结果全部属于请求 userId",
        "- 本用户原图检索 Hit@1 = 100%",
        "- 跨用户查询不得返回图片原所有者的数据",
        "- HTTP 请求错误数 = 0",
        "",
        f"失败用例数：{len(failures)}",
        f"完整结果：{results_path}",
        f"失败结果：{failures_path}",
        "",
        "边界说明：本测试验证 Python/Redis 数据隔离；",
        "JWT 鉴权和伪造 userId 防护仍需通过 Java 对外接口单独验证。",
    ]

    summary_path.write_text(
        "\n".join(summary) + "\n",
        encoding="utf-8",
    )

    print("\n" + "\n".join(summary))


if __name__ == "__main__":
    main()
