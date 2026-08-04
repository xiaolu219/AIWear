#!/usr/bin/env python3
"""
AIWear CLIP 图搜图鲁棒性测试。

基于既有 10 张原图，自动生成三类变换：
1. resize_50：宽高缩小为 50%
2. jpeg_q45：JPEG 质量压缩到 45
3. center_crop_75：中心保留 75% 区域，再缩放回原尺寸

默认每个变换请求 1 次：
10 张 × 3 类 = 30 次 HTTP 请求。

输出：
- clip_transformed_http_results.csv
- clip_transformed_http_failures.csv
- clip_transformed_http_summary.txt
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

from PIL import Image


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
    parser.add_argument("--repeat", type=int, default=1)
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


def to_rgb(image: Image.Image) -> Image.Image:
    if image.mode == "RGB":
        return image
    if image.mode in ("RGBA", "LA"):
        background = Image.new("RGB", image.size, "white")
        alpha = image.getchannel("A")
        background.paste(image.convert("RGB"), mask=alpha)
        return background
    return image.convert("RGB")


def create_variants(source: Path, output_dir: Path) -> dict[str, Path]:
    with Image.open(source) as image:
        rgb = to_rgb(image)
        width, height = rgb.size

        variants: dict[str, Path] = {}

        # 1. Resize to 50%
        resized = rgb.resize(
            (
                max(32, width // 2),
                max(32, height // 2),
            ),
            Image.Resampling.LANCZOS,
        )
        resize_path = output_dir / f"{source.stem}_resize50.jpg"
        resized.save(resize_path, "JPEG", quality=90, optimize=True)
        variants["resize_50"] = resize_path

        # 2. Strong JPEG compression
        jpeg_path = output_dir / f"{source.stem}_q45.jpg"
        rgb.save(jpeg_path, "JPEG", quality=45, optimize=True)
        variants["jpeg_q45"] = jpeg_path

        # 3. Center crop 75%, then resize to original dimensions
        crop_w = max(32, int(width * 0.75))
        crop_h = max(32, int(height * 0.75))
        left = max(0, (width - crop_w) // 2)
        top = max(0, (height - crop_h) // 2)
        cropped = rgb.crop(
            (
                left,
                top,
                left + crop_w,
                top + crop_h,
            )
        )
        cropped = cropped.resize(
            (width, height),
            Image.Resampling.LANCZOS,
        )
        crop_path = output_dir / f"{source.stem}_crop75.jpg"
        cropped.save(crop_path, "JPEG", quality=90, optimize=True)
        variants["center_crop_75"] = crop_path

        return variants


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


def evaluate_metrics(rows: list[dict[str, Any]]) -> dict[str, float]:
    total = len(rows)
    return {
        "hit1": sum(row["rank"] == 1 for row in rows) / total,
        "hit3": sum(
            isinstance(row["rank"], int) and row["rank"] <= 3
            for row in rows
        ) / total,
        "mrr": sum(
            1.0 / row["rank"]
            if isinstance(row["rank"], int)
            else 0.0
            for row in rows
        ) / total,
    }


def main() -> None:
    args = parse_args()

    try:
        import PIL
        print("Pillow：", PIL.__version__)
    except Exception:
        pass

    cases = read_csv(args.cases)
    gallery = read_csv(args.gallery)

    url_to_id = {
        normalize_url(row["oss_url"]): row["image_id"]
        for row in gallery
        if row.get("oss_url")
    }

    print(f"原图用例：{len(cases)}")
    print(f"图库映射：{len(url_to_id)}")
    print(f"每个变换重复：{args.repeat}")
    print("变换：resize_50 / jpeg_q45 / center_crop_75")

    results: list[dict[str, Any]] = []
    all_latencies: list[float] = []
    request_errors = 0

    with tempfile.TemporaryDirectory(
        prefix="aiwear_clip_transform_"
    ) as temp_dir:
        temp_root = Path(temp_dir)
        source_dir = temp_root / "source"
        variant_dir = temp_root / "variants"
        source_dir.mkdir()
        variant_dir.mkdir()

        for case in cases:
            url = case["oss_url"]
            suffix = Path(
                urllib.parse.urlparse(url).path
            ).suffix or ".jpg"
            source = source_dir / (
                f"{case['case_id']}_{case['expected_image_id']}{suffix}"
            )
            download_file(url, source, args.timeout)

            variants = create_variants(source, variant_dir)

            for transform_name, variant_path in variants.items():
                first_data = None
                latencies: list[float] = []
                error = ""

                for _ in range(args.repeat):
                    try:
                        data, latency = post_image_search(
                            args.endpoint,
                            args.user_id,
                            variant_path,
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

                avg_latency = (
                    statistics.mean(latencies)
                    if latencies
                    else None
                )

                top1_similarity = (
                    float(data[0].get("similarity"))
                    if data
                    and data[0].get("similarity") not in (None, "")
                    else None
                )

                passed = (
                    rank is not None
                    and rank <= 3
                    and not error
                )

                row = {
                    "case_id": case["case_id"],
                    "category": case["category"],
                    "transform": transform_name,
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
                    "passed_top3": passed,
                    "avg_latency_ms": (
                        round(avg_latency, 3)
                        if avg_latency is not None
                        else ""
                    ),
                    "variant_bytes": variant_path.stat().st_size,
                    "error": error,
                }
                results.append(row)

                print(
                    f"{case['case_id']} "
                    f"{transform_name:<15} "
                    f"rank={rank or '-'} "
                    f"sim="
                    f"{top1_similarity if top1_similarity is not None else '-'} "
                    f"avg="
                    f"{avg_latency:.2f}ms"
                    if avg_latency is not None
                    else (
                        f"{case['case_id']} "
                        f"{transform_name} ERROR {error}"
                    )
                )

    overall = evaluate_metrics(results)
    by_transform: dict[str, dict[str, float]] = {}

    for transform_name in (
        "resize_50",
        "jpeg_q45",
        "center_crop_75",
    ):
        subset = [
            row
            for row in results
            if row["transform"] == transform_name
        ]
        by_transform[transform_name] = evaluate_metrics(subset)

    results_path = BASE_DIR / "clip_transformed_http_results.csv"
    failures_path = BASE_DIR / "clip_transformed_http_failures.csv"
    summary_path = BASE_DIR / "clip_transformed_http_summary.txt"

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
        if not row["passed_top3"] or row["error"]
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
        "AIWear CLIP 变换图片图搜图结果",
        "=" * 42,
        f"图库规模：{len(url_to_id)} 张",
        f"原图数量：{len(cases)} 张",
        f"变换样本：{len(results)} 个",
        f"正式 HTTP 请求：{len(results) * args.repeat} 次",
        "",
        "分变换结果：",
    ]

    for transform_name, metrics in by_transform.items():
        summary.extend(
            [
                (
                    f"- {transform_name}: "
                    f"Hit@1={metrics['hit1']:.2%}, "
                    f"Hit@3={metrics['hit3']:.2%}, "
                    f"MRR={metrics['mrr']:.4f}"
                )
            ]
        )

    summary.extend(
        [
            "",
            f"整体 Hit@1：{overall['hit1']:.2%}",
            f"整体 Hit@3：{overall['hit3']:.2%}",
            f"整体 MRR：{overall['mrr']:.4f}",
            f"HTTP 请求错误数：{request_errors}",
            "",
            f"平均响应时间：{statistics.mean(all_latencies):.2f} ms",
            f"P50：{percentile(all_latencies, 0.50):.2f} ms",
            f"P95：{percentile(all_latencies, 0.95):.2f} ms",
            f"P99：{percentile(all_latencies, 0.99):.2f} ms",
            "",
            "验收标准：",
            "- resize_50 Hit@1 ≥ 90%",
            "- jpeg_q45 Hit@1 ≥ 90%",
            "- center_crop_75 Hit@3 ≥ 80%",
            "- 整体 Hit@3 ≥ 90%",
            "- HTTP 请求错误数 = 0",
            "",
            f"失败用例数：{len(failures)}",
            f"完整结果：{results_path}",
            f"失败结果：{failures_path}",
        ]
    )

    summary_path.write_text(
        "\n".join(summary) + "\n",
        encoding="utf-8",
    )

    print("\n" + "\n".join(summary))


if __name__ == "__main__":
    main()
