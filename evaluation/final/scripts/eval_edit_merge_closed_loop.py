#!/usr/bin/env python3
"""
AIWear 图片编辑 + 图片合并闭环测试。

运行前：
    export AIWEAR_TOKEN='当前有效JWT'

本脚本会：
1. 验证编辑/合并只能使用当前 JWT 用户自己的图片；
2. 正式调用 1 次图片编辑接口；
3. 正式调用 1 次图片合并接口；
4. 验证返回的 saveUrl 可访问且为图片；
5. 验证 /api/record/my 中 edit、merge 记录各增加 1 条；
6. 验证 my-images 图库数量不因编辑/合并而变化。

注意：
- 会产生 1 次编辑模型调用和 1 次合并模型调用；
- 会新增 2 条历史调用记录；
- 生成结果会保存到对象存储；
- 当前项目没有删除接口。
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import statistics
import sys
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
        "--user-id",
        default="10000001",
    )
    parser.add_argument(
        "--other-user-id",
        default="10000003",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=600.0,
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


def response_json(
    response: requests.Response,
) -> dict[str, Any]:
    try:
        obj = response.json()
    except Exception as exc:
        raise RuntimeError(
            f"响应不是JSON：HTTP={response.status_code}，"
            f"body={response.text[:500]}"
        ) from exc

    if not isinstance(obj, dict):
        raise RuntimeError(
            f"响应JSON不是对象：{obj}"
        )

    return obj


def is_success(
    response: requests.Response,
) -> bool:
    try:
        obj = response_json(response)
    except Exception:
        return False

    return (
        response.status_code == 200
        and obj.get("code") == 200
    )


def require_success(
    response: requests.Response,
    label: str,
) -> dict[str, Any]:
    obj = response_json(response)

    if not is_success(response):
        raise RuntimeError(
            f"{label}失败："
            f"HTTP={response.status_code}，"
            f"response={obj}"
        )

    return obj


def timed_get(
    url: str,
    headers: dict[str, str],
    timeout: float,
    params: dict[str, str] | None = None,
) -> tuple[requests.Response, float]:
    start = time.perf_counter()

    response = requests.get(
        url,
        headers=headers,
        params=params,
        timeout=timeout,
    )

    latency_ms = (
        time.perf_counter() - start
    ) * 1000

    return response, latency_ms


def timed_post_json(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: float,
) -> tuple[requests.Response, float]:
    start = time.perf_counter()

    response = requests.post(
        url,
        headers=headers,
        json=payload,
        timeout=timeout,
    )

    latency_ms = (
        time.perf_counter() - start
    ) * 1000

    return response, latency_ms


def get_list_data(
    response: requests.Response,
    label: str,
) -> list[dict[str, Any]]:
    obj = require_success(response, label)
    data = obj.get("data")

    if not isinstance(data, list):
        raise RuntimeError(
            f"{label}.data不是列表：{data}"
        )

    return [
        item
        for item in data
        if isinstance(item, dict)
    ]


def get_my_images(
    url: str,
    headers: dict[str, str],
    timeout: float,
) -> tuple[list[dict[str, Any]], float]:
    response, latency = timed_get(
        url,
        headers,
        timeout,
    )
    return (
        get_list_data(
            response,
            "获取我的图片",
        ),
        latency,
    )


def get_records(
    url: str,
    headers: dict[str, str],
    action: str,
    timeout: float,
) -> tuple[list[dict[str, Any]], float]:
    response, latency = timed_get(
        url,
        headers,
        timeout,
        params={"action": action},
    )
    return (
        get_list_data(
            response,
            f"获取{action}记录",
        ),
        latency,
    )


def row_url(row: dict[str, Any]) -> str:
    return normalize_url(
        row.get("ossUrl")
        or row.get("filePath")
        or row.get("url")
        or ""
    )


def find_other_user_url(
    user_id: str,
) -> str:
    sys.path.insert(
        0,
        "/opt/bite_wear/python",
    )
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

        try:
            record = json.loads(decode(raw))
        except json.JSONDecodeError:
            continue

        url = normalize_url(
            record.get("ossUrl")
            or record.get("filePath")
            or ""
        )

        if url:
            return url

    raise RuntimeError(
        f"其他用户 {user_id} 没有可用图片"
    )


def validate_saved_image(
    url: str,
    timeout: float,
) -> tuple[bool, str]:
    if not url:
        return False, "saveUrl为空"

    try:
        response = requests.get(
            url,
            timeout=timeout,
        )
    except Exception as exc:
        return False, f"访问异常：{exc}"

    content_type = response.headers.get(
        "Content-Type",
        "",
    )

    passed = (
        response.status_code == 200
        and len(response.content) > 1024
        and (
            content_type.startswith("image/")
            or len(response.content) > 10_000
        )
    )

    detail = (
        f"HTTP={response.status_code}，"
        f"bytes={len(response.content)}，"
        f"content-type={content_type}"
    )

    return passed, detail


def main() -> None:
    args = parse_args()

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

    base_url = args.base_url.rstrip("/")
    my_images_url = (
        f"{base_url}/api/file/my-images"
    )
    edit_url = (
        f"{base_url}/api/file/edit"
    )
    merge_url = (
        f"{base_url}/api/file/merge"
    )
    record_url = (
        f"{base_url}/api/record/my"
    )

    headers = {
        "Authorization": f"Bearer {args.token}",
        "Content-Type": "application/json",
    }

    checks: list[dict[str, Any]] = []
    latencies: list[float] = []

    def add_check(
        name: str,
        passed: bool,
        detail: str,
    ) -> None:
        checks.append(
            {
                "check": name,
                "passed": passed,
                "detail": detail,
            }
        )

        print(
            f"[{'PASS' if passed else 'FAIL'}] "
            f"{name}：{detail}"
        )

    images_before, latency = get_my_images(
        my_images_url,
        headers,
        args.timeout,
    )
    latencies.append(latency)

    own_urls = [
        row_url(row)
        for row in images_before
        if row_url(row)
    ]

    # 去重但保持顺序。
    own_urls = list(dict.fromkeys(own_urls))

    if len(own_urls) < 2:
        raise RuntimeError(
            "当前用户至少需要2张图片"
        )

    image1 = own_urls[0]
    image2 = own_urls[1]
    foreign_url = find_other_user_url(
        args.other_user_id
    )

    edit_records_before, latency = get_records(
        record_url,
        headers,
        "edit",
        args.timeout,
    )
    latencies.append(latency)

    merge_records_before, latency = get_records(
        record_url,
        headers,
        "merge",
        args.timeout,
    )
    latencies.append(latency)

    print(
        f"图库数量：{len(images_before)}"
    )
    print(f"编辑输入图：{image1}")
    print(f"合并输入图1：{image1}")
    print(f"合并输入图2：{image2}")
    print(
        "本轮会实际调用1次编辑模型和1次合并模型。"
    )

    # 1. 编辑越权拒绝：应在调用 Python 前被 Java 拦截。
    response, latency = timed_post_json(
        edit_url,
        headers,
        {
            "image": foreign_url,
            "instruction": (
                "保持服装主体不变，"
                "将背景改为浅灰色"
            ),
        },
        args.timeout,
    )
    latencies.append(latency)

    add_check(
        "编辑接口跨用户拒绝",
        not is_success(response),
        (
            f"HTTP={response.status_code}，"
            f"appCode="
            f"{response_json(response).get('code')}"
        ),
    )

    # 2. 合并越权拒绝。
    response, latency = timed_post_json(
        merge_url,
        headers,
        {
            "image1": image1,
            "image2": foreign_url,
            "instruction": (
                "将两张图片中的服装组合为"
                "自然协调的日常穿搭"
            ),
        },
        args.timeout,
    )
    latencies.append(latency)

    add_check(
        "合并接口跨用户拒绝",
        not is_success(response),
        (
            f"HTTP={response.status_code}，"
            f"appCode="
            f"{response_json(response).get('code')}"
        ),
    )

    edit_instruction = (
        "保持人物和服装主体不变，"
        "将图片背景调整为简洁的浅灰色摄影棚背景，"
        "画面自然真实"
    )

    # 3. 正式编辑。
    response, edit_ms = timed_post_json(
        edit_url,
        headers,
        {
            "image": image1,
            "instruction": edit_instruction,
        },
        args.timeout,
    )
    latencies.append(edit_ms)

    edit_obj = require_success(
        response,
        "图片编辑",
    )
    edit_data = edit_obj.get("data")

    if not isinstance(edit_data, dict):
        raise RuntimeError(
            f"图片编辑data不是对象：{edit_data}"
        )

    edit_temp_url = normalize_url(
        edit_data.get("url")
    )
    edit_save_url = normalize_url(
        edit_data.get("saveUrl")
    )

    add_check(
        "图片编辑接口",
        bool(
            edit_temp_url
            and edit_save_url
        ),
        (
            f"耗时={edit_ms:.2f}ms，"
            f"url={edit_temp_url}，"
            f"saveUrl={edit_save_url}"
        ),
    )

    edit_access_pass, edit_access_detail = (
        validate_saved_image(
            edit_save_url,
            args.timeout,
        )
    )

    add_check(
        "编辑结果对象可访问",
        edit_access_pass,
        edit_access_detail,
    )

    merge_instruction = (
        "将第一张图片中的主要上衣风格"
        "与第二张图片中的主要下装风格"
        "组合成一套自然协调的日常穿搭，"
        "保持服装质感清晰、画面真实"
    )

    # 4. 正式合并。
    response, merge_ms = timed_post_json(
        merge_url,
        headers,
        {
            "image1": image1,
            "image2": image2,
            "instruction": merge_instruction,
        },
        args.timeout,
    )
    latencies.append(merge_ms)

    merge_obj = require_success(
        response,
        "图片合并",
    )
    merge_data = merge_obj.get("data")

    if not isinstance(merge_data, dict):
        raise RuntimeError(
            f"图片合并data不是对象：{merge_data}"
        )

    merge_temp_url = normalize_url(
        merge_data.get("url")
    )
    merge_save_url = normalize_url(
        merge_data.get("saveUrl")
    )

    add_check(
        "图片合并接口",
        bool(
            merge_temp_url
            and merge_save_url
        ),
        (
            f"耗时={merge_ms:.2f}ms，"
            f"url={merge_temp_url}，"
            f"saveUrl={merge_save_url}"
        ),
    )

    merge_access_pass, merge_access_detail = (
        validate_saved_image(
            merge_save_url,
            args.timeout,
        )
    )

    add_check(
        "合并结果对象可访问",
        merge_access_pass,
        merge_access_detail,
    )

    # 5. 验证调用记录。
    edit_records_after, latency = get_records(
        record_url,
        headers,
        "edit",
        args.timeout,
    )
    latencies.append(latency)

    merge_records_after, latency = get_records(
        record_url,
        headers,
        "merge",
        args.timeout,
    )
    latencies.append(latency)

    edit_record_increment = (
        len(edit_records_after)
        == len(edit_records_before) + 1
    )
    merge_record_increment = (
        len(merge_records_after)
        == len(merge_records_before) + 1
    )

    latest_edit = (
        edit_records_after[0]
        if edit_records_after
        else {}
    )
    latest_merge = (
        merge_records_after[0]
        if merge_records_after
        else {}
    )

    edit_record_matches = (
        edit_record_increment
        and normalize_url(
            latest_edit.get("inputOssUrl1")
        )
        == image1
        and normalize_url(
            latest_edit.get("outputOssUrl")
        )
        == edit_save_url
    )

    merge_record_matches = (
        merge_record_increment
        and normalize_url(
            latest_merge.get("inputOssUrl1")
        )
        == image1
        and normalize_url(
            latest_merge.get("inputOssUrl2")
        )
        == image2
        and normalize_url(
            latest_merge.get("outputOssUrl")
        )
        == merge_save_url
    )

    add_check(
        "编辑历史记录落库",
        edit_record_matches,
        (
            f"记录数 {len(edit_records_before)}→"
            f"{len(edit_records_after)}，"
            f"latestId={latest_edit.get('id')}"
        ),
    )

    add_check(
        "合并历史记录落库",
        merge_record_matches,
        (
            f"记录数 {len(merge_records_before)}→"
            f"{len(merge_records_after)}，"
            f"latestId={latest_merge.get('id')}"
        ),
    )

    # 6. 编辑/合并结果不进入用户原始图库。
    images_after, latency = get_my_images(
        my_images_url,
        headers,
        args.timeout,
    )
    latencies.append(latency)

    add_check(
        "原始图库数量保持不变",
        len(images_after) == len(images_before),
        (
            f"数量 {len(images_before)}→"
            f"{len(images_after)}"
        ),
    )

    passed_count = sum(
        bool(item["passed"])
        for item in checks
    )
    failures = [
        item
        for item in checks
        if not item["passed"]
    ]
    pass_rate = (
        passed_count / len(checks)
        if checks
        else 0.0
    )

    results_path = (
        BASE_DIR
        / "edit_merge_closed_loop_results.csv"
    )
    failures_path = (
        BASE_DIR
        / "edit_merge_closed_loop_failures.csv"
    )
    summary_path = (
        BASE_DIR
        / "edit_merge_closed_loop_summary.txt"
    )

    fields = [
        "check",
        "passed",
        "detail",
    ]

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
        writer.writerows(checks)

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
        "AIWear 图片编辑与合并闭环测试结果",
        "=" * 46,
        f"用户ID：{args.user_id}",
        f"图库数量：{len(images_before)} → {len(images_after)}",
        f"检查项：{len(checks)}",
        f"通过项：{passed_count}",
        f"闭环通过率：{pass_rate:.2%}",
        f"失败项：{len(failures)}",
        "",
        f"编辑耗时：{edit_ms:.2f} ms",
        f"合并耗时：{merge_ms:.2f} ms",
        (
            f"全部接口平均耗时："
            f"{statistics.mean(latencies):.2f} ms"
        ),
        "",
        f"编辑保存地址：{edit_save_url}",
        f"合并保存地址：{merge_save_url}",
        "",
        "验收标准：",
        "- 跨用户编辑/合并被拒绝",
        "- 编辑接口返回 url 与 saveUrl",
        "- 合并接口返回 url 与 saveUrl",
        "- 两个 saveUrl 均可正常访问",
        "- edit/merge 历史记录各增加1条",
        "- 原始图库数量保持不变",
        "- 全部检查项通过",
        "",
        "注意：本轮会新增2条历史记录，",
        "并在对象存储中保留编辑和合并结果。",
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
