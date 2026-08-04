import csv
import json
import statistics
import sys
import time

import torch

sys.path.insert(0, "/opt/bite_wear/python")

import server


USER_ID = "10000001"

CASES_PATH = (
    "/home/ubuntu/aiwear-eval/"
    "aiwear_text_search_cases.csv"
)

RESULT_PATH = (
    "/home/ubuntu/aiwear-eval/"
    "clip_english_results.csv"
)

SWEEP_PATH = (
    "/home/ubuntu/aiwear-eval/"
    "clip_threshold_sweep.csv"
)


ENGLISH_QUERIES = {
    "E01": "colorful floral white short sleeve shirt",
    "E02": (
        "tropical landscape Hawaiian shirt "
        "with palm trees and beach"
    ),
    "E03": "light blue plain short sleeve T-shirt",
    "E04": (
        "white short sleeve shirt with green leaves "
        "and white flowers"
    ),
    "E05": "red short sleeve shirt with white daisy print",
    "E06": "blue tropical botanical print short sleeve shirt",
    "E07": (
        "woman wearing denim jacket white tulle skirt "
        "and beret"
    ),
    "E08": (
        "woman wearing beige blazer black top "
        "and khaki long skirt"
    ),
    "E09": "woman wearing red dress high heels and clutch bag",
    "E10": (
        "woman wearing pink suit white sneakers "
        "and pearl chain bag"
    ),
    "E11": (
        "man with glasses wearing black turtleneck "
        "and gray trousers"
    ),
    "E12": (
        "vintage light blue daisy print dress "
        "with white collar"
    ),
    "E13": "pink shirt with red flowers and green leaves",
    "E14": (
        "black short sleeve shirt with pink floral print "
        "collar and buttons"
    ),

    "S01": "beach vacation shirt with palm tree print",
    "S02": "simple clean blue basic top",
    "S03": "red summer shirt with small white flowers",
    "S04": "fresh blue botanical print casual shirt",
    "S05": "woman in denim jacket and white tulle skirt",
    "S06": "commuter style beige blazer with long skirt",
    "S07": "woman wearing red dress and high heels",
    "S08": "sweet pink suit with sneakers",
    "S09": "man with glasses wearing black turtleneck",
    "S10": "vintage light blue daisy dress",
    "S11": "pink floral shirt",
    "S12": "black floral shirt",

    "B01": "floral short sleeve shirt",
    "B02": "tropical botanical print shirt",
    "B03": "fashionable women's outfit with long skirt",
    "B04": "blue short sleeve top",
    "B05": "women's outfit with handbag",

    "N01": "yellow down jacket",
    "N02": "purple swimsuit",
    "N03": "brown leather boots",
    "N04": "silver wristwatch",
    "N05": "green baseball cap",
    "N06": "gray scarf",
}


def load_cases():
    with open(
        CASES_PATH,
        "r",
        encoding="utf-8-sig",
        newline="",
    ) as file:
        return list(csv.DictReader(file))


def load_images():
    raw_ids = server._redis_client.smembers(
        f"clip:user:{USER_ID}:image_ids"
    ) or []

    images = []

    for image_id in raw_ids:
        if isinstance(image_id, bytes):
            image_id = image_id.decode("utf-8")

        raw = server._redis_client.get(
            f"clip:image:{image_id}"
        )

        if not raw:
            continue

        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")

        obj = json.loads(raw)
        vector = obj.get("embedding512")

        if not isinstance(vector, list) or len(vector) != 512:
            continue

        tensor = torch.tensor(
            vector,
            dtype=torch.float32,
        )

        tensor = tensor / tensor.norm()

        images.append({
            "image_id": image_id,
            "description": (
                obj.get("description") or ""
            ).replace("\n", " "),
            "vector": tensor,
        })

    return images


def extract_text_vector(model, processor, text):
    inputs = processor(
        text=[text],
        return_tensors="pt",
        padding=True,
        truncation=True,
    )

    with torch.no_grad():
        output = model.get_text_features(**inputs)

        if torch.is_tensor(output):
            features = output
        elif (
            hasattr(output, "text_embeds")
            and output.text_embeds is not None
        ):
            features = output.text_embeds
        elif (
            hasattr(output, "pooler_output")
            and output.pooler_output is not None
        ):
            features = output.pooler_output
        else:
            raise TypeError(
                "无法识别 get_text_features 输出："
                f"{type(output)}"
            )

        features = features / features.norm(
            dim=-1,
            keepdim=True,
        )

    return features[0].detach().cpu()


def evaluate_threshold(rows, threshold):
    positives = [
        row for row in rows
        if row["case_type"] != "负例"
    ]

    negatives = [
        row for row in rows
        if row["case_type"] == "负例"
    ]

    hit1_count = 0
    hit3_count = 0
    rr_sum = 0.0
    negative_pass_count = 0
    returned_counts = []

    for row in positives:
        expected = set(row["expected_ids"])

        returned = [
            candidate
            for candidate in row["ranking"]
            if candidate["score"] >= threshold
        ]

        returned_counts.append(len(returned))

        first_rank = None

        for rank, candidate in enumerate(
            returned,
            start=1,
        ):
            if candidate["image_id"] in expected:
                first_rank = rank
                break

        if first_rank == 1:
            hit1_count += 1

        if first_rank is not None and first_rank <= 3:
            hit3_count += 1

        if first_rank is not None:
            rr_sum += 1.0 / first_rank

    for row in negatives:
        returned = [
            candidate
            for candidate in row["ranking"]
            if candidate["score"] >= threshold
        ]

        returned_counts.append(len(returned))

        if not returned:
            negative_pass_count += 1

    return {
        "threshold": threshold,
        "hit_at_1": hit1_count / len(positives),
        "hit_at_3": hit3_count / len(positives),
        "mrr": rr_sum / len(positives),
        "negative_rejection": (
            negative_pass_count / len(negatives)
        ),
        "avg_returned": statistics.mean(returned_counts),
    }


def main():
    cases = load_cases()
    images = load_images()

    missing = [
        case["case_id"]
        for case in cases
        if case["case_id"] not in ENGLISH_QUERIES
    ]

    if missing:
        raise ValueError(
            f"缺少英文查询：{missing}"
        )

    print(f"加载测试用例：{len(cases)}")
    print(f"加载图片向量：{len(images)}")

    model, processor = (
        server.get_clip_model_and_processor()
    )

    evaluated = []

    for index, case in enumerate(cases, start=1):
        case_id = case["case_id"]
        english_query = ENGLISH_QUERIES[case_id]

        start = time.perf_counter()

        query_vector = extract_text_vector(
            model,
            processor,
            english_query,
        )

        ranking = []

        for image in images:
            score = torch.dot(
                query_vector,
                image["vector"],
            ).item()

            ranking.append({
                "image_id": image["image_id"],
                "score": float(score),
                "description": image["description"],
            })

        ranking.sort(
            key=lambda item: item["score"],
            reverse=True,
        )

        elapsed_ms = (
            time.perf_counter() - start
        ) * 1000

        expected_ids = [
            value
            for value in (
                case["expected_image_ids"].split("|")
            )
            if value
        ]

        expected_rank = ""

        if expected_ids:
            expected_set = set(expected_ids)

            for rank, candidate in enumerate(
                ranking,
                start=1,
            ):
                if candidate["image_id"] in expected_set:
                    expected_rank = rank
                    break

        evaluated.append({
            "case_id": case_id,
            "case_type": case["case_type"],
            "chinese_query": case["query"],
            "english_query": english_query,
            "expected_ids": expected_ids,
            "ranking": ranking,
            "expected_rank": expected_rank,
            "latency_ms": elapsed_ms,
        })

        print(
            f"[{index:02d}/{len(cases)}] "
            f"{case_id} "
            f"rank={expected_rank or '-'} "
            f"top1={ranking[0]['score']:.4f} "
            f"{elapsed_ms:.2f}ms"
        )

    with open(
        RESULT_PATH,
        "w",
        encoding="utf-8-sig",
        newline="",
    ) as file:
        fieldnames = [
            "case_id",
            "case_type",
            "chinese_query",
            "english_query",
            "expected_image_ids",
            "expected_rank_without_threshold",
            "top1_image_id",
            "top1_score",
            "top3",
            "latency_ms",
        ]

        writer = csv.DictWriter(
            file,
            fieldnames=fieldnames,
        )

        writer.writeheader()

        for row in evaluated:
            top3 = "|".join(
                (
                    f"{item['image_id']}:"
                    f"{item['score']:.6f}"
                )
                for item in row["ranking"][:3]
            )

            writer.writerow({
                "case_id": row["case_id"],
                "case_type": row["case_type"],
                "chinese_query": row["chinese_query"],
                "english_query": row["english_query"],
                "expected_image_ids": "|".join(
                    row["expected_ids"]
                ),
                "expected_rank_without_threshold": (
                    row["expected_rank"]
                ),
                "top1_image_id": (
                    row["ranking"][0]["image_id"]
                ),
                "top1_score": (
                    round(
                        row["ranking"][0]["score"],
                        6,
                    )
                ),
                "top3": top3,
                "latency_ms": round(
                    row["latency_ms"],
                    3,
                ),
            })

    thresholds = [
        round(value / 100, 2)
        for value in range(15, 36)
    ]

    sweep_rows = [
        evaluate_threshold(
            evaluated,
            threshold,
        )
        for threshold in thresholds
    ]

    with open(
        SWEEP_PATH,
        "w",
        encoding="utf-8-sig",
        newline="",
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=[
                "threshold",
                "hit_at_1",
                "hit_at_3",
                "mrr",
                "negative_rejection",
                "avg_returned",
            ],
        )

        writer.writeheader()
        writer.writerows(sweep_rows)

    print("\n========== 阈值扫描 ==========")
    print(
        "阈值   Hit@1   Hit@3   MRR     "
        "负例拒绝率  平均返回数"
    )

    for row in sweep_rows:
        print(
            f"{row['threshold']:.2f}   "
            f"{row['hit_at_1']:.2%}   "
            f"{row['hit_at_3']:.2%}   "
            f"{row['mrr']:.4f}   "
            f"{row['negative_rejection']:.2%}   "
            f"{row['avg_returned']:.2f}"
        )

    print("\n结果文件：")
    print(RESULT_PATH)
    print(SWEEP_PATH)


if __name__ == "__main__":
    main()
