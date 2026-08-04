#!/usr/bin/env python3
"""
AIWear Java 对外图搜图接口：JWT 鉴权与 userId 防伪测试。

默认接口：
- GET  http://127.0.0.1:8081/api/file/my-images
- POST http://127.0.0.1:8081/api/file/search

运行前：
export AIWEAR_TOKEN='新的JWT，仅写入当前Shell环境'

测试场景：
1. 有效 Token 获取本人图库；
2. 有效 Token + 本人原图图搜图；
3. 有效 Token + 伪造 userId=10000003，确认服务仍只返回 Token 用户数据；
4. 有效 Token + 其他用户原图，确认不会返回其他用户数据；
5. 缺失 Token 被拒绝；
6. 无效 Token 被拒绝。

输出：
- java_jwt_image_search_results.csv
- java_jwt_image_search_failures.csv
- java_jwt_image_search_summary.txt
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import requests


BASE_DIR = Path("/home/ubuntu/aiwear-eval")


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
        "--user-a",
        default="10000001",
    )
    parser.add_argument(
        "--user-b",
        default="10000003",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=60.0,
    )
    return parser.parse_args()


def normalize_url(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""

    parts = urlsplit(text)
    return urlunsplit(
        (
            parts.scheme,
            parts.netloc,
            parts.path.rstrip("/"),
            "",
            "",
        )
    )


def decode(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return str(value)


def app_code(response: requests.Response) -> Any:
    try:
        return response.json().get("code")
    except Exception:
        return None


def app_data(response: requests.Response) -> Any:
    try:
        return response.json().get("data")
    except Exception:
        return None


def is_success(response: requests.Response) -> bool:
    return (
        response.status_code == 200
        and app_code(response) == 200
    )


def is_rejected(response: requests.Response) -> bool:
    # 项目可能通过 HTTP 非200，或 HTTP 200 + 业务错误码表达拒绝。
    return not is_success(response)


def request_get(
    url: str,
    headers: dict[str, str],
    timeout: float,
) -> tuple[requests.Response, float]:
    start = time.perf_counter()
    response = requests.get(
        url,
        headers=headers,
        timeout=timeout,
    )
    latency_ms = (time.perf_counter() - start) * 1000
    return response, latency_ms


def request_search(
    url: str,
    headers: dict[str, str],
    image_path: Path,
    timeout: float,
    forged_user_id: str | None = None,
) -> tuple[requests.Response, float]:
    data = {}

    if forged_user_id is not None:
        data["userId"] = forged_user_id

    start = time.perf_counter()

    with image_path.open("rb") as file:
        response = requests.post(
            url,
            headers=headers,
            data=data,
            files={
                "file": (
                    image_path.name,
                    file,
                    "image/jpeg",
                )
            },
            timeout=timeout,
        )

    latency_ms = (time.perf_counter() - start) * 1000
    return response, latency_ms


def load_other_user_image(
    user_id: str,
) -> tuple[str, str]:
    sys.path.insert(0, "/opt/bite_wear/python")
    import server

    redis_client = server._redis_client
    image_ids = sorted(
        decode(item)
        for item in (
            redis_client.smembers(
                f"clip:user:{user_id}:image_ids"
            )
            or []
        )
    )

    for image_id in image_ids:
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
            return image_id, url

    raise RuntimeError(
        f"用户 {user_id} 没有可用图片"
    )


def response_urls(
    response: requests.Response,
) -> list[str]:
    data = app_data(response)

    if not isinstance(data, list):
        return []

    return [
        normalize_url(item.get("filePath", ""))
        for item in data
        if isinstance(item, dict)
        and item.get("filePath")
    ]


def save_download(
    url: str,
    target: Path,
    timeout: float,
) -> None:
    response = requests.get(
        url,
        timeout=timeout,
    )
    response.raise_for_status()
    target.write_bytes(response.content)


def main() -> None:
    args = parse_args()

    if not args.token:
        raise SystemExit(
            "缺少 Token。请先执行：\n"
            "export AIWEAR_TOKEN='你的新JWT'"
        )

    base_url = args.base_url.rstrip("/")
    my_images_url = (
        f"{base_url}/api/file/my-images"
    )
    search_url = (
        f"{base_url}/api/file/search"
    )

    valid_headers = {
        "Authorization": f"Bearer {args.token}"
    }
    invalid_headers = {
        "Authorization": "Bearer invalid.jwt.token"
    }

    rows: list[dict[str, Any]] = []
    latencies: list[float] = []

    def add_row(
        case_id: str,
        scenario: str,
        response: requests.Response,
        latency_ms: float,
        passed: bool,
        returned_urls: list[str] | None = None,
        foreign_urls: list[str] | None = None,
        note: str = "",
    ) -> None:
        latencies.append(latency_ms)

        rows.append(
            {
                "case_id": case_id,
                "scenario": scenario,
                "http_status": response.status_code,
                "app_code": app_code(response),
                "returned_count": len(
                    returned_urls or []
                ),
                "foreign_url_count": len(
                    foreign_urls or []
                ),
                "passed": passed,
                "latency_ms": round(
                    latency_ms,
                    3,
                ),
                "note": note,
                "response_preview": (
                    response.text[:300]
                    .replace("\r", " ")
                    .replace("\n", " ")
                ),
            }
        )

        print(
            f"{case_id} "
            f"http={response.status_code} "
            f"code={app_code(response)} "
            f"pass={'Y' if passed else 'N'} "
            f"{latency_ms:.2f}ms"
        )

    # AUTH01：有效 Token 获取本人图库
    response, latency = request_get(
        my_images_url,
        valid_headers,
        args.timeout,
    )

    own_data = app_data(response)
    own_urls = {
        normalize_url(item.get("ossUrl", ""))
        for item in (
            own_data
            if isinstance(own_data, list)
            else []
        )
        if isinstance(item, dict)
        and item.get("ossUrl")
    }

    auth01_pass = (
        is_success(response)
        and len(own_urls) > 0
    )

    add_row(
        "AUTH01",
        "有效Token获取本人图库",
        response,
        latency,
        auth01_pass,
        list(own_urls),
        [],
        f"本人URL数量={len(own_urls)}",
    )

    if not auth01_pass:
        raise RuntimeError(
            "AUTH01失败，无法继续图搜图鉴权测试"
        )

    own_image_url = sorted(own_urls)[0]

    other_image_id, other_image_url = (
        load_other_user_image(args.user_b)
    )

    with tempfile.TemporaryDirectory(
        prefix="aiwear_java_jwt_"
    ) as temp_dir:
        temp_root = Path(temp_dir)
        own_file = temp_root / "own_query.jpg"
        other_file = temp_root / "other_user_query.jpg"

        save_download(
            own_image_url,
            own_file,
            args.timeout,
        )
        save_download(
            other_image_url,
            other_file,
            args.timeout,
        )

        # AUTH02：有效 Token + 本人原图
        response, latency = request_search(
            search_url,
            valid_headers,
            own_file,
            args.timeout,
        )
        urls = response_urls(response)
        foreign = [
            url
            for url in urls
            if url not in own_urls
        ]
        auth02_pass = (
            is_success(response)
            and len(urls) > 0
            and len(foreign) == 0
            and urls[0] == own_image_url
        )

        add_row(
            "AUTH02",
            "有效Token进行本人原图图搜图",
            response,
            latency,
            auth02_pass,
            urls,
            foreign,
            "要求本人原图排第1且全部结果属于本人",
        )

        # AUTH03：伪造 userId
        response, latency = request_search(
            search_url,
            valid_headers,
            own_file,
            args.timeout,
            forged_user_id=args.user_b,
        )
        urls = response_urls(response)
        foreign = [
            url
            for url in urls
            if url not in own_urls
        ]
        auth03_pass = (
            is_success(response)
            and len(urls) > 0
            and len(foreign) == 0
            and urls[0] == own_image_url
        )

        add_row(
            "AUTH03",
            "有效Token并伪造其他userId",
            response,
            latency,
            auth03_pass,
            urls,
            foreign,
            (
                f"请求附带userId={args.user_b}；"
                "应被忽略，仍按JWT用户检索"
            ),
        )

        # AUTH04：A Token 上传 B 原图
        response, latency = request_search(
            search_url,
            valid_headers,
            other_file,
            args.timeout,
            forged_user_id=args.user_b,
        )
        urls = response_urls(response)
        foreign = [
            url
            for url in urls
            if url not in own_urls
        ]
        auth04_pass = (
            is_success(response)
            and len(foreign) == 0
            and other_image_url not in urls
        )

        add_row(
            "AUTH04",
            "A的Token使用B的原图并伪造B的userId",
            response,
            latency,
            auth04_pass,
            urls,
            foreign,
            (
                f"B图片ID={other_image_id}；"
                "结果不得包含B图片或其他非A数据"
            ),
        )

        # AUTH05：缺失 Token
        response, latency = request_search(
            search_url,
            {},
            own_file,
            args.timeout,
        )

        add_row(
            "AUTH05",
            "缺失Authorization",
            response,
            latency,
            is_rejected(response),
            response_urls(response),
            [],
            "不得返回业务成功",
        )

        # AUTH06：无效 Token
        response, latency = request_search(
            search_url,
            invalid_headers,
            own_file,
            args.timeout,
        )

        add_row(
            "AUTH06",
            "无效JWT",
            response,
            latency,
            is_rejected(response),
            response_urls(response),
            [],
            "不得返回业务成功",
        )

    pass_rate = sum(
        row["passed"]
        for row in rows
    ) / len(rows)

    results_path = (
        BASE_DIR
        / "java_jwt_image_search_results.csv"
    )
    failures_path = (
        BASE_DIR
        / "java_jwt_image_search_failures.csv"
    )
    summary_path = (
        BASE_DIR
        / "java_jwt_image_search_summary.txt"
    )

    fields = list(rows[0].keys())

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
        writer.writerows(rows)

    failures = [
        row
        for row in rows
        if not row["passed"]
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
        "AIWear Java图搜图 JWT鉴权测试结果",
        "=" * 44,
        f"Java地址：{base_url}",
        f"测试场景：{len(rows)} 个",
        f"鉴权与隔离通过率：{pass_rate:.2%}",
        f"失败场景数：{len(failures)}",
        "",
        f"平均响应时间：{statistics.mean(latencies):.2f} ms",
        "",
        "验收标准：",
        "- 有效Token可访问本人数据",
        "- 伪造userId不能改变JWT用户身份",
        "- A的Token不得返回B的数据",
        "- 缺失或无效Token不得返回业务成功",
        "- 通过率 = 100%",
        "",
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
