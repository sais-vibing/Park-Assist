"""Slot-detector experiment: fine-tune YOLO on the two mall-garage photos and benchmark it (CPU only).

    .venv\\Scripts\\python backend\\scripts\\train_slot_detector.py              all three steps
    .venv\\Scripts\\python backend\\scripts\\train_slot_detector.py prepare      build data/train_mall/
    .venv\\Scripts\\python backend\\scripts\\train_slot_detector.py train        write models/slot_mall_exp.pt
    .venv\\Scripts\\python backend\\scripts\\train_slot_detector.py benchmark    compare with the live SlotDetector

Why fine-tune detection and not a per-bay classifier: a detector keeps one output (vehicle boxes) and goes through
the same footprint code as the live models, so the comparison is fair and it still works when the bays move. A
classifier would learn these 20 crops in this one layout. Why COCO's 80 classes and frozen early layers: five
cars cannot teach a network what a car is, only nudge the pretrained one towards this camera.

Read this before trusting the numbers: both mall photos are TRAINING images, so a good score on them shows that
the training ran, not that it generalizes. The other three photos are never trained on.
Nothing here touches Supabase, and yolo26n.pt / yolo26n-obb.pt are only read.
"""

from __future__ import annotations

import argparse
import random
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # flat backend/ imports from any folder

import vision

IMAGES = vision.ROOT / "data" / "test_slots"
DATASET = vision.ROOT / "data" / "train_mall"
BASE_WEIGHTS = vision.MODELS / "yolo26n.pt"
EXPERIMENT = vision.MODELS / "slot_mall_exp.pt"
CAR = 2  # COCO class id, so the fine-tuned model still speaks the live detector's language


def bays_between(lines: list, names: list[str], width: int, height: int) -> dict[str, list]:
    """Bays between consecutive painted lines, each line given as (left point, right point) in pixels."""
    bays = {}
    for name, (tl, tr), (bl, br) in zip(names, lines, lines[1:]):
        bays[name] = [[x / width, y / height] for x, y in (tl, tr, br, bl)]
    return bays


# Painted lines measured on mall_empty.jpg (1344x756), far to near. Bays 1 and 06 run out of the picture, so their
# outer corners stop at the image edge.
MALL_BAYS = {
    **bays_between([((348, 285), (562, 285)), ((300, 313), (546, 313)), ((237, 353), (525, 353)),
                    ((135, 417), (491, 417)), ((8, 497), (448, 497)), ((0, 630), (385, 630))],
                   ["05", "04", "03", "02", "1"], 1344, 756),
    **bays_between([((783, 285), (1002, 285)), ((799, 313), (1045, 313)), ((820, 353), (1107, 353)),
                    ((854, 417), (1206, 417)), ((898, 497), (1330, 497)), ((957, 630), (1344, 630))],
                   ["10", "09", "08", "07", "06"], 1344, 756),
}
# Bays placed by hand on angled_three_cars.png (1672x941), as an operator would in the admin editor.
ANGLED_BAYS = {
    **bays_between([((497, 87), (788, 120)), ((420, 168), (733, 210)), ((315, 305), (655, 352)),
                    ((233, 425), (590, 470)), ((118, 600), (500, 665)), ((20, 738), (432, 810))],
                   ["A1", "A2", "A3", "A4", "A5"], 1672, 941),
    **bays_between([((1190, 160), (1535, 195)), ((1155, 265), (1515, 310)), ((1110, 390), (1500, 437)),
                    ((1060, 548), (1478, 612)), ((1012, 690), (1462, 772)), ((955, 857), (1450, 935))],
                   ["B1", "B2", "B3", "B4", "B5"], 1672, 941),
}
# The five cars in mall_five_cars.jpg, boxes checked by eye on data/train_mall/labels_preview.jpg.
MALL_CARS = {"02": (75, 329, 435, 482), "04": (275, 261, 511, 347), "06": (983, 421, 1344, 605),
             "08": (876, 287, 1155, 406), "10": (814, 239, 1020, 308)}

# image -> bays that must be occupied, exactly
EXPECTED = {
    "empty_lot.png": [],
    "three_cars.png": ["A2", "A4", "B3"],
    "angled_three_cars.png": ["A2", "A4", "B3"],
    "mall_empty.jpg": [],
    "mall_five_cars.jpg": ["02", "04", "06", "08", "10"],
}


def load_image(name: str):
    import cv2

    image = cv2.imread(str(IMAGES / name))
    if image is None:
        raise SystemExit(f"cannot read {IMAGES / name}")
    return image


def bays_for(name: str) -> dict[str, list]:
    if name.startswith("mall_"):
        return MALL_BAYS
    if name.startswith("angled_"):
        return ANGLED_BAYS
    found = vision.detect_slot_polygons(load_image("empty_lot.png"))  # top-down lot: the live bay finder reads it
    if not found["ok"]:
        raise SystemExit("could not find the painted bays in empty_lot.png")
    return found["polygons"]


# =============================================================== dataset ====
def augment(image, boxes: list[tuple], rng: random.Random):
    """One random variant: crop, mirror, brightness/contrast, blur. Boxes follow; cars mostly cut off are refused."""
    import cv2
    import numpy as np

    height, width = image.shape[:2]
    for _ in range(20):
        scale = rng.uniform(0.7, 1.0)
        w, h = int(width * scale), int(height * scale)
        left, top = rng.randint(0, width - w), rng.randint(0, height - h)
        kept, clean = [], True
        for x1, y1, x2, y2 in boxes:
            a, b, c, d = max(x1, left), max(y1, top), min(x2, left + w), min(y2, top + h)
            visible = max(0, c - a) * max(0, d - b) / ((x2 - x1) * (y2 - y1))
            if visible >= 0.6:
                kept.append((a - left, b - top, c - left, d - top))
            elif visible > 0:  # a sliver of an unlabelled car would teach "this is not a car"
                clean = False
        if clean:
            image, boxes = image[top:top + h, left:left + w], kept
            break
    if rng.random() < 0.5:
        width = image.shape[1]
        image, boxes = image[:, ::-1], [(width - x2, y1, width - x1, y2) for x1, y1, x2, y2 in boxes]
    image = np.clip(image.astype(np.float32) * rng.uniform(0.6, 1.3) + rng.uniform(-20, 20), 0, 255).astype(np.uint8)
    if rng.random() < 0.4:
        image = cv2.GaussianBlur(image, (5, 5), rng.uniform(0.5, 1.8))
    return image, boxes


def yolo_label(boxes: list[tuple], width: int, height: int) -> str:
    """YOLO text label: class, centre x/y, width, height, all in 0..1."""
    return "".join(f"{CAR} {(x1 + x2) / 2 / width:.6f} {(y1 + y2) / 2 / height:.6f} "
                   f"{(x2 - x1) / width:.6f} {(y2 - y1) / height:.6f}\n" for x1, y1, x2, y2 in boxes)


def prepare(parked: int = 32, empty: int = 8, seed: int = 0) -> Path:
    """Build data/train_mall/ from the two photos (rebuilt from scratch, same seed -> same pictures)."""
    import cv2
    import yaml
    from ultralytics.utils import YAML
    from ultralytics.utils.checks import check_yaml

    for part in ("images", "labels"):
        shutil.rmtree(DATASET / part, ignore_errors=True)
        (DATASET / part).mkdir(parents=True)
    rng = random.Random(seed)
    cars = list(MALL_CARS.values())
    for name, boxes, count in (("mall_five_cars.jpg", cars, parked), ("mall_empty.jpg", [], empty)):
        original = load_image(name)
        for i in range(count):
            image, kept = (original, boxes) if i == 0 else augment(original, boxes, rng)
            stem = f"{Path(name).stem}_{i:02d}"
            cv2.imwrite(str(DATASET / "images" / f"{stem}.jpg"), image, [cv2.IMWRITE_JPEG_QUALITY, 92])
            label = yolo_label(kept, image.shape[1], image.shape[0])
            (DATASET / "labels" / f"{stem}.txt").write_text(label, encoding="utf-8")

    preview = load_image("mall_five_cars.jpg")
    for bay, (x1, y1, x2, y2) in MALL_CARS.items():
        cv2.rectangle(preview, (x1, y1), (x2, y2), (0, 255, 255), 2)
        cv2.putText(preview, bay, (x1, y1 - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
    cv2.imwrite(str(DATASET / "labels_preview.jpg"), preview)

    names = YAML.load(check_yaml("coco8.yaml"))["names"]
    config = {"path": str(DATASET), "train": "images", "val": "images", "names": names}
    (DATASET / "data.yaml").write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    print(f"[prepare] {parked} parked + {empty} empty pictures in {DATASET.relative_to(vision.ROOT)}")
    return DATASET / "data.yaml"


# =============================================================== training ====
def train(epochs: int = 15, imgsz: int = 640) -> Path:
    """Short CPU fine-tune. Only models/slot_mall_exp.pt is written; run files stay in data/train_mall/runs."""
    from ultralytics import YOLO

    started = time.perf_counter()
    model = YOLO(str(BASE_WEIGHTS))
    # All augmentation is done in prepare(), so the built-in ones are off and the dataset is what you see on disk.
    # val=False: the only pictures to validate on are the training ones, so ignore the mAP printed at the end.
    model.train(data=str(DATASET / "data.yaml"), epochs=epochs, imgsz=imgsz, batch=8, device="cpu", workers=0,
                freeze=10, optimizer="AdamW", lr0=2e-4, warmup_epochs=1, cache="ram", amp=False, seed=0,
                mosaic=0.0, scale=0.0, translate=0.0, fliplr=0.0, erasing=0.0, hsv_h=0.0, hsv_s=0.0, hsv_v=0.0,
                val=False, plots=False, verbose=False, project=str(DATASET / "runs"), name="exp", exist_ok=True)
    shutil.copyfile(Path(model.trainer.save_dir) / "weights" / "last.pt", EXPERIMENT)
    print(f"[train] {epochs} epochs in {time.perf_counter() - started:.0f} s -> {EXPERIMENT.relative_to(vision.ROOT)}")
    return EXPERIMENT


# ============================================================== benchmark ====
def benchmark(weights: Path = EXPERIMENT, repeats: int = 5) -> list[dict]:
    """Every detector on all five photos, through the live bay-assignment code. Read-only, no database."""
    from ultralytics import YOLO

    trained = YOLO(str(weights))
    detectors = {
        "pretrained SlotDetector": with_overhead(vision.load_yolo()),
        f"{weights.stem} alone": lambda image, bays: vision.detect_coco_vehicles(image, model=trained),
        f"{weights.stem} + OBB": with_overhead(trained),
    }
    rows = []
    for detector, detect in detectors.items():
        for name, expected in EXPECTED.items():
            image, bays = load_image(name), bays_for(name)
            detect(image, bays)  # warm-up: the first call at a new input size is much slower
            times = []
            for _ in range(repeats):
                started = time.perf_counter()
                vehicles = detect(image, bays)
                times.append((time.perf_counter() - started) * 1000)
            seen = vision.assign_bays(vehicles, bays, image.shape[1], image.shape[0])
            occupied = [bay for bay, taken in sorted(seen.items()) if taken]
            rows.append({"detector": detector, "image": name, "vehicles": len(vehicles), "occupied": occupied,
                         "correct": sum(taken == (bay in expected) for bay, taken in seen.items()), "bays": len(seen),
                         "false_pos": [bay for bay in occupied if bay not in expected],
                         "missed": [bay for bay in expected if bay not in occupied], "ms": sorted(times)[repeats // 2]})
    print_table(rows)
    return rows


def with_overhead(street_model):
    """The live SlotDetector's recipe with another street-level model: (image, bays) -> vehicles of both models."""
    def detect(image, bays: dict[str, list]) -> list[dict]:
        size = vision.overhead_imgsz(bays, image.shape[1], image.shape[0])
        return vision.merge_vehicles(vision.detect_coco_vehicles(image, model=street_model),
                                     vision.detect_overhead_vehicles(image, imgsz=size))
    return detect


def print_table(rows: list[dict]) -> None:
    def listed(bays: list[str]) -> str:
        return " ".join(bays) or "-"

    line = "{:<24} {:<22} {:>5}  {:<16} {:>6}  {:<12} {:<12} {:>5}  {}"
    print("\n" + line.format("detector", "image", "cars", "occupied", "bays", "false pos", "missed", "ms", "result"))
    for detector in dict.fromkeys(row["detector"] for row in rows):
        group = [row for row in rows if row["detector"] == detector]
        print("-" * 122)
        for row in group:
            ok = not row["false_pos"] and not row["missed"]
            print(line.format(detector, row["image"], row["vehicles"], listed(row["occupied"]),
                              f"{row['correct']}/{row['bays']}", listed(row["false_pos"]), listed(row["missed"]),
                              f"{row['ms']:.0f}", "PASS" if ok else "FAIL"))
        correct, total = sum(row["correct"] for row in group), sum(row["bays"] for row in group)
        exact = sum(not row["false_pos"] and not row["missed"] for row in group)
        print(f"{'':<24} exact {exact}/{len(group)} images, {correct}/{total} bays ({correct / total:.0%}), "
              f"{sum(len(row['false_pos']) for row in group)} false positives, "
              f"mean {sum(row['ms'] for row in group) / len(group):.0f} ms/frame")
    print("Note: the mall photos were trained on, so for the fine-tuned model they do not measure generalization.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("step", nargs="?", default="all", choices=("all", "prepare", "train", "benchmark"))
    parser.add_argument("--epochs", type=int, default=15)
    parser.add_argument("--weights", type=Path, default=EXPERIMENT, help="model to compare in the benchmark step")
    args = parser.parse_args()
    if args.step in ("all", "prepare"):
        prepare()
    if args.step in ("all", "train"):
        train(epochs=args.epochs)
    if args.step in ("all", "benchmark"):
        benchmark(args.weights)


if __name__ == "__main__":
    main()
