import csv, sys

MIN_RECALL = 0.90
MIN_PRECISION = 0.70

def load(path, col):
    with open(path) as f:
        return {r["item_id"]: r[col] for r in csv.DictReader(f)}

gold = load("evals/gold.csv", "expected")
pred = load("evals/predictions.csv", "predicted")

tp = sum(1 for i in gold if gold[i] == "GAP" and pred.get(i) == "GAP")
fp = sum(1 for i in gold if gold[i] != "GAP" and pred.get(i) == "GAP")
fn = sum(1 for i in gold if gold[i] == "GAP" and pred.get(i) != "GAP")

precision = tp / (tp + fp) if tp + fp else 0.0
recall = tp / (tp + fn) if tp + fn else 0.0
print(f"TP={tp} FP={fp} FN={fn}")
print(f"Precision={precision:.2f}  Recall={recall:.2f}")

if recall < MIN_RECALL or precision < MIN_PRECISION:
    print("FAIL: below threshold, release blocked")
    sys.exit(1)
print("PASS: release allowed")
