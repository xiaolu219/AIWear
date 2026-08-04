#!/usr/bin/env python3
"""
AIWear 图片上传闭环测试。

运行前：
    export AIWEAR_TOKEN='当前有效JWT'

验证链路：
1. Java 上传接口成功；
2. my-images 数量 +1 且包含新 URL（等价验证 MySQL 落库）；
3. COS URL 可访问；
4. Redis 用户集合新增 imageId；
5. Redis 主记录存在且描述非空；
6. CLIP 512维向量有效；
7. BGE 512维向量有效；
8. 新上传图片图搜图排第1；
9. 使用 Redis 描述文搜图，新图片排第1。

注意：项目当前没有删除接口，本测试会永久新增 1 张测试图片。
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import statistics
import sys
import tempfile
import time
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import requests
from PIL import Image, ImageDraw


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
        "--timeout",
        type=float,
        default=180.0,
    )
    parser.add_argument(
        "--poll-seconds",
        type=float,
        default=30.0,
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


def vector_from(value: Any) -> list[float]:
    if isinstance(value, list):
        raw = value
    elif isinstance(value, str):
        try:
            raw = json.loads(value)
        except json.JSONDecodeError:
            return []
    else:
        return []

    try:
        return [float(item) for item in raw]
    except (TypeError, ValueError):
        return []


def l2_norm(vector: list[float]) -> float | None:
    if not vector:
        return None

    return math.sqrt(
        sum(item * item for item in vector)
    )


def app_json(response: requests.Response) -> dict[str, Any]:
    try:
        obj = response.json()
    except Exception as exc:
        raise RuntimeError(
            f"响应不是JSON：HTTP {response.status_code}, "
            f"{response.text[:500]}"
        ) from exc

    if not isinstance(obj, dict):
        raise RuntimeError(
            f"响应JSON不是对象：{obj}"
        )

    return obj


def require_success(
    response: requests.Response,
    label: str,
) -> dict[str, Any]:
    obj = app_json(response)

    if (
        response.status_code != 200
        or obj.get("code") != 200
    ):
        raise RuntimeError(
            f"{label}失败：HTTP={response.status_code}, "
            f"response={obj}"
        )

    return obj


def get_my_images(
    url: str,
    headers: dict[str, str],
    timeout: float,
) -> tuple[list[dict[str, Any]], float]:
    start = time.perf_counter()

    response = requests.get(
        url,
        headers=headers,
        timeout=timeout,
    )

    latency_ms = (
        time.perf_counter() - start
    ) * 1000

    obj = require_success(
        response,
        "获取我的图片",
    )
    data = obj.get("data")

    if not isinstance(data, list):
        raise RuntimeError(
            f"my-images.data不是列表：{data}"
        )

    return data, latency_ms


def image_url_from_row(
    row: dict[str, Any],
) -> str:
    return normalize_url(
        row.get("ossUrl")
        or row.get("url")
        or row.get("filePath")
        or ""
    )


def create_unique_test_image(
    source_bytes: bytes,
    target: Path,
) -> None:
    with Image.open(BytesIO(source_bytes)) as source:
        image = source.convert("RGB")
        image.thumbnail(
            (720, 720),
            Image.Resampling.LANCZOS,
        )

        canvas = Image.new(
            "RGB",
            (
                image.width + 80,
                image.height + 140,
            ),
            (245, 245, 245),
        )

        canvas.paste(image, (40, 40))

        draw = ImageDraw.Draw(canvas)

        # 明显但不遮挡服装主体的测试边框。
        draw.rectangle(
            (
                8,
                8,
                canvas.width - 9,
                canvas.height - 9,
            ),
            outline=(0, 120, 210),
            width=16,
        )

        draw.rectangle(
            (
                24,
                canvas.height - 82,
                canvas.width - 24,
                canvas.height - 24,
            ),
            fill=(255, 245, 160),
        )

        draw.text(
            (
                38,
                canvas.height - 68,
            ),
            "AIWEAR CLOSED LOOP TEST",
            fill=(25, 25, 25),
        )

        canvas.save(
            target,
            "JPEG",
            quality=92,
            optimize=True,
        )


def load_redis_state(
    user_id: str,
):
    sys.path.insert(
        0,
        "/opt/bite_wear/python",
    )
    import server

    redis_client = server._redis_client
    set_key = f"clip:user:{user_id}:image_ids"

    image_ids = {
        decode(item)
        for item in (
            redis_client.smembers(set_key)
            or []
        )
    }

    return redis_client, set_key, image_ids


def find_redis_record_by_url(
    redis_client,
    image_ids: set[str],
    expected_url: str,
) -> tuple[str | None, dict[str, Any] | None]:
    for image_id in image_ids:
        raw = redis_client.get(
            f"clip:image:{image_id}"
        )

        if not raw:
            continue

        try:
            obj = json.loads(decode(raw))
        except json.JSONDecodeError:
            continue

        record_url = normalize_url(
            obj.get("ossUrl")
            or obj.get("filePath")
            or ""
        )

        if record_url == expected_url:
            return image_id, obj

    return None, None


def upload_image(
    url: str,
    headers: dict[str, str],
    image_path: Path,
    timeout: float,
) -> tuple[dict[str, Any], float]:
    start = time.perf_counter()

    with image_path.open("rb") as file:
        response = requests.post(
            url,
            headers=headers,
            files={
                "file": (
                    image_path.name,
                    file,
                    "image/jpeg",
                )
            },
            timeout=timeout,
        )

    latency_ms = (
        time.perf_counter() - start
    ) * 1000

    obj = require_success(
        response,
        "上传图片",
    )
    data = obj.get("data")

    if not isinstance(data, dict):
        raise RuntimeError(
            f"上传响应data不是对象：{data}"
        )

    return data, latency_ms


def search_image(
    url: str,
    headers: dict[str, str],
    image_path: Path,
    timeout: float,
) -> tuple[list[dict[str, Any]], float]:
    start = time.perf_counter()

    with image_path.open("rb") as file:
        response = requests.post(
            url,
            headers=headers,
            files={
                "file": (
                    image_path.name,
                    file,
                    "image/jpeg",
                )
            },
            timeout=timeout,
        )

    latency_ms = (
        time.perf_counter() - start
    ) * 1000

    obj = require_success(
        response,
        "图搜图",
    )
    data = obj.get("data")

    if not isinstance(data, list):
        raise RuntimeError(
            f"图搜图data不是列表：{data}"
        )

    return data, latency_ms


def search_text(
    url: str,
    headers: dict[str, str],
    query: str,
    timeout: float,
) -> tuple[list[dict[str, Any]], float]:
    start = time.perf_counter()

    response = requests.post(
        url,
        headers=headers,
        data={"query": query},
        timeout=timeout,
    )

    latency_ms = (
        time.perf_counter() - start
    ) * 1000

    obj = require_success(
        response,
        "文搜图",
    )
    data = obj.get("data")

    if not isinstance(data, list):
        raise RuntimeError(
            f"文搜图data不是列表：{data}"
        )

    return data, latency_ms


def result_urls(
    data: list[dict[str, Any]],
) -> list[str]:
    return [
        normalize_url(
            item.get("filePath")
            or item.get("ossUrl")
            or item.get("url")
            or ""
        )
        for item in data
        if isinstance(item, dict)
    ]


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
            "AIWEAR_TOKEN格式异常，必须是纯ASCII三段JWT"
        )

    base_url = args.base_url.rstrip("/")
    my_images_url = (
        f"{base_url}/api/file/my-images"
    )
    upload_url = (
        f"{base_url}/api/file/upload/image"
    )
    search_url = (
        f"{base_url}/api/file/search"
    )

    headers = {
        "Authorization": f"Bearer {args.token}"
    }

    redis_client, set_key, redis_before = (
        load_redis_state(args.user_id)
    )

    images_before, list_before_ms = (
        get_my_images(
            my_images_url,
            headers,
            args.timeout,
        )
    )

    db_urls_before = {
        image_url_from_row(row)
        for row in images_before
        if image_url_from_row(row)
    }

    if not db_urls_before:
        raise RuntimeError(
            "当前用户图库为空，无法生成测试图片"
        )

    source_url = sorted(
        db_urls_before
    )[0]

    print(
        f"上传前：my-images={len(images_before)}，"
        f"Redis集合={len(redis_before)}"
    )
    print(f"测试源图：{source_url}")

    checks: list[dict[str, Any]] = []
    latencies: list[float] = [
        list_before_ms,
    ]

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

    with tempfile.TemporaryDirectory(
        prefix="aiwear_upload_closed_loop_"
    ) as temp_dir:
        temp_root = Path(temp_dir)
        test_image = (
            temp_root
            / "aiwear_closed_loop_test.jpg"
        )

        source_response = requests.get(
            source_url,
            timeout=args.timeout,
        )
        source_response.raise_for_status()

        create_unique_test_image(
            source_response.content,
            test_image,
        )

        print(
            f"测试图片：{test_image.name}，"
            f"{test_image.stat().st_size} bytes"
        )
        print(
            "注意：本测试会新增1张图片，"
            "当前项目无删除接口。"
        )

        upload_data, upload_ms = upload_image(
            upload_url,
            headers,
            test_image,
            args.timeout,
        )
        latencies.append(upload_ms)

        new_url = normalize_url(
            upload_data.get("url")
            or upload_data.get("ossUrl")
            or ""
        )

        add_check(
            "Java上传接口",
            bool(new_url),
            (
                f"耗时={upload_ms:.2f}ms，"
                f"url={new_url or 'EMPTY'}"
            ),
        )

        if not new_url:
            raise RuntimeError(
                "上传成功响应中没有URL，停止后续检查"
            )

        deadline = (
            time.time()
            + args.poll_seconds
        )
        images_after: list[dict[str, Any]] = []
        redis_after: set[str] = set()
        new_image_id = None
        redis_record = None

        while time.time() <= deadline:
            images_after, list_after_ms = (
                get_my_images(
                    my_images_url,
                    headers,
                    args.timeout,
                )
            )
            latencies.append(list_after_ms)

            redis_after = {
                decode(item)
                for item in (
                    redis_client.smembers(set_key)
                    or []
                )
            }

            (
                new_image_id,
                redis_record,
            ) = find_redis_record_by_url(
                redis_client,
                redis_after,
                new_url,
            )

            after_urls = {
                image_url_from_row(row)
                for row in images_after
                if image_url_from_row(row)
            }

            if (
                new_url in after_urls
                and new_image_id is not None
                and redis_record is not None
            ):
                break

            time.sleep(1)

        db_urls_after = {
            image_url_from_row(row)
            for row in images_after
            if image_url_from_row(row)
        }

        add_check(
            "MySQL落库/my-images可见",
            (
                len(images_after)
                == len(images_before) + 1
                and new_url in db_urls_after
            ),
            (
                f"数量 {len(images_before)}→"
                f"{len(images_after)}，"
                f"新URL存在={new_url in db_urls_after}"
            ),
        )

        cos_response = requests.get(
            new_url,
            timeout=args.timeout,
        )

        cos_content_type = (
            cos_response.headers.get(
                "Content-Type",
                "",
            )
        )

        add_check(
            "COS对象可访问",
            (
                cos_response.status_code == 200
                and len(cos_response.content) > 0
                and (
                    "image/" in cos_content_type
                    or len(cos_response.content) > 1024
                )
            ),
            (
                f"HTTP={cos_response.status_code}，"
                f"bytes={len(cos_response.content)}，"
                f"content-type={cos_content_type}"
            ),
        )

        new_ids = redis_after - redis_before

        add_check(
            "Redis用户集合新增",
            (
                len(redis_after)
                == len(redis_before) + 1
                and new_image_id in new_ids
            ),
            (
                f"数量 {len(redis_before)}→"
                f"{len(redis_after)}，"
                f"newImageId={new_image_id}"
            ),
        )

        record = redis_record or {}
        description = str(
            record.get("description")
            or ""
        ).strip()

        clip_vector = vector_from(
            record.get("embedding512")
        )
        bge_vector = vector_from(
            record.get(
                "descriptionEmbedding512"
            )
        )

        clip_norm = l2_norm(clip_vector)
        bge_norm = l2_norm(bge_vector)

        add_check(
            "Redis主记录与描述",
            (
                new_image_id is not None
                and bool(description)
                and normalize_url(
                    record.get("ossUrl")
                    or record.get("filePath")
                    or ""
                )
                == new_url
            ),
            (
                f"imageId={new_image_id}，"
                f"description={description[:100]}"
            ),
        )

        add_check(
            "CLIP向量",
            (
                len(clip_vector) == 512
                and clip_norm is not None
                and abs(clip_norm - 1.0) <= 0.01
            ),
            (
                f"dim={len(clip_vector)}，"
                f"norm="
                f"{clip_norm:.6f}"
                if clip_norm is not None
                else (
                    f"dim={len(clip_vector)}，"
                    "norm=None"
                )
            ),
        )

        bge_model = str(
            record.get(
                "descriptionEmbeddingModel"
            )
            or ""
        )
        bge_version = str(
            record.get(
                "descriptionEmbeddingVersion"
            )
            or ""
        )

        add_check(
            "BGE向量",
            (
                len(bge_vector) == 512
                and bge_norm is not None
                and abs(bge_norm - 1.0) <= 0.01
                and bge_model
                == "BAAI/bge-small-zh-v1.5"
                and bge_version == "1"
            ),
            (
                f"dim={len(bge_vector)}，"
                f"norm="
                f"{bge_norm:.6f}，"
                f"model={bge_model}，"
                f"version={bge_version}"
                if bge_norm is not None
                else (
                    f"dim={len(bge_vector)}，"
                    "norm=None"
                )
            ),
        )

        image_results, image_search_ms = (
            search_image(
                search_url,
                headers,
                test_image,
                args.timeout,
            )
        )
        latencies.append(image_search_ms)
        image_urls = result_urls(
            image_results
        )
        image_top1 = (
            image_urls[0]
            if image_urls
            else ""
        )
        image_similarity = (
            image_results[0].get(
                "similarity"
            )
            if image_results
            else None
        )

        add_check(
            "新图图搜图",
            image_top1 == new_url,
            (
                f"top1={image_top1}，"
                f"similarity={image_similarity}，"
                f"耗时={image_search_ms:.2f}ms"
            ),
        )

        text_results, text_search_ms = (
            search_text(
                search_url,
                headers,
                description,
                args.timeout,
            )
        )
        latencies.append(text_search_ms)
        text_urls = result_urls(
            text_results
        )
        text_top1 = (
            text_urls[0]
            if text_urls
            else ""
        )
        text_similarity = (
            text_results[0].get(
                "similarity"
            )
            if text_results
            else None
        )

        add_check(
            "新图文搜图",
            text_top1 == new_url,
            (
                f"top1={text_top1}，"
                f"similarity={text_similarity}，"
                f"耗时={text_search_ms:.2f}ms"
            ),
        )

    passed_count = sum(
        bool(item["passed"])
        for item in checks
    )
    pass_rate = (
        passed_count / len(checks)
        if checks
        else 0.0
    )

    results_path = (
        BASE_DIR
        / "upload_closed_loop_results.csv"
    )
    failures_path = (
        BASE_DIR
        / "upload_closed_loop_failures.csv"
    )
    summary_path = (
        BASE_DIR
        / "upload_closed_loop_summary.txt"
    )

    with results_path.open(
        "w",
        encoding="utf-8-sig",
        newline="",
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=[
                "check",
                "passed",
                "detail",
            ],
        )
        writer.writeheader()
        writer.writerows(checks)

    failures = [
        item
        for item in checks
        if not item["passed"]
    ]

    with failures_path.open(
        "w",
        encoding="utf-8-sig",
        newline="",
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=[
                "check",
                "passed",
                "detail",
            ],
        )
        writer.writeheader()
        writer.writerows(failures)

    summary = [
        "AIWear 图片上传闭环测试结果",
        "=" * 42,
        f"用户ID：{args.user_id}",
        (
            f"图库数量：{len(images_before)} → "
            f"{len(images_after)}"
        ),
        (
            f"Redis集合：{len(redis_before)} → "
            f"{len(redis_after)}"
        ),
        f"新图片ID：{new_image_id}",
        f"新图片URL：{new_url}",
        "",
        f"检查项：{len(checks)}",
        f"通过项：{passed_count}",
        f"闭环通过率：{pass_rate:.2%}",
        f"失败项：{len(failures)}",
        "",
        f"上传耗时：{upload_ms:.2f} ms",
        (
            f"接口请求平均耗时："
            f"{statistics.mean(latencies):.2f} ms"
        ),
        "",
        "验收标准：",
        "- Java上传接口成功",
        "- my-images数量增加1且新URL可见",
        "- COS对象可访问",
        "- Redis集合增加1且主记录存在",
        "- CLIP/BGE向量均为512维且范数约1",
        "- 原图图搜图Top1命中新图片",
        "- 使用生成描述文搜图Top1命中新图片",
        "- 全部检查项通过",
        "",
        "注意：当前项目没有图片删除接口，",
        "本次测试图片会保留在图库中。",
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
