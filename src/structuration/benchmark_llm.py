"""Benchmark several Ollama models on the same BTB reports.

Runs schema-guided LLM extraction with each requested model, then reports, per
field: pairwise inter-model agreement (raw + Cohen's kappa) and, if a ground-truth
Excel is supplied, agreement against it. Also records per-model wall-clock time.

Without a ground truth, inter-model agreement is a useful proxy for stability:
fields where models disagree are the ones to review.

Usage:
    python -m src.structuration.benchmark_llm <dir_of_txt> \
        --models qwen3-coder:latest gemma3:12b phi4 qwen2.5:7b \
        --limit 30 [--ground-truth path.xlsx]
"""

import argparse
import itertools
import logging
import os
import time
from pathlib import Path

import pandas as pd

from src.config import ARCHEMED_BTB_TXT_DIR, OUTPUT_DIR
from src.structuration import llm_client
from src.structuration.extract_btb_llm import load_schema, process_dir, schema_fields

log = logging.getLogger(__name__)


def cohen_kappa(a: pd.Series, b: pd.Series) -> float | None:
    """Unweighted Cohen's kappa over paired categorical labels (NaN dropped)."""
    df = pd.DataFrame({"a": a, "b": b}).dropna()
    n = len(df)
    if n == 0:
        return None
    po = (df["a"] == df["b"]).mean()
    cats = pd.Index(sorted(set(df["a"]) | set(df["b"])))
    pe = sum(
        (df["a"] == c).mean() * (df["b"] == c).mean() for c in cats
    )
    if pe >= 1.0:
        return 1.0 if po == 1.0 else None
    return (po - pe) / (1 - pe)


def raw_agreement(a: pd.Series, b: pd.Series) -> float | None:
    df = pd.DataFrame({"a": a, "b": b}).dropna()
    return (df["a"] == df["b"]).mean() if len(df) else None


def run_models(directory: str, models: list[str], limit: int | None) -> dict[str, pd.DataFrame]:
    results = {}
    for model in models:
        log.info("=== Benchmark model: %s ===", model)
        t0 = time.time()
        df = process_dir(directory, load_schema(), model, limit=limit)
        elapsed = time.time() - t0
        df = df.set_index("Filename")
        results[model] = df
        n = len(df)
        log.info("Model %s: %d files in %.1fs (%.1fs/file)", model, n, elapsed,
                 elapsed / n if n else 0)
        safe = model.replace(":", "_").replace("/", "_")
        os.makedirs(str(OUTPUT_DIR), exist_ok=True)
        df.to_excel(str(OUTPUT_DIR / f"BTB_llm_bench_{safe}.xlsx"))
    return results


def compare(results: dict[str, pd.DataFrame], fields: list[str]) -> pd.DataFrame:
    """Build a per-field agreement table across every model pair."""
    models = list(results)
    rows = []
    for field in fields:
        rec = {"field": field}
        kappas, aggs = [], []
        for m1, m2 in itertools.combinations(models, 2):
            idx = results[m1].index.intersection(results[m2].index)
            s1 = results[m1].loc[idx, field] if field in results[m1] else pd.Series(dtype=object)
            s2 = results[m2].loc[idx, field] if field in results[m2] else pd.Series(dtype=object)
            k = cohen_kappa(s1, s2)
            a = raw_agreement(s1, s2)
            rec[f"kappa[{m1}|{m2}]"] = round(k, 3) if k is not None else None
            rec[f"agree[{m1}|{m2}]"] = round(a, 3) if a is not None else None
            if k is not None:
                kappas.append(k)
            if a is not None:
                aggs.append(a)
        rec["kappa_mean"] = round(sum(kappas) / len(kappas), 3) if kappas else None
        rec["agree_mean"] = round(sum(aggs) / len(aggs), 3) if aggs else None
        rows.append(rec)
    return pd.DataFrame(rows)


def main():
    parser = argparse.ArgumentParser(description="Benchmark Ollama models on BTB extraction.")
    parser.add_argument("directory_path", nargs="?", default=str(ARCHEMED_BTB_TXT_DIR))
    parser.add_argument("--models", nargs="+", required=True, help="Ollama model names.")
    parser.add_argument("--limit", type=int, default=30, help="Files per model (default 30).")
    parser.add_argument("--ground-truth", default=None,
                        help="Optional .xlsx with a Filename column to score against.")
    args = parser.parse_args()

    if not llm_client.is_available():
        raise RuntimeError("Ollama server not reachable (start `ollama serve`).")
    installed = set(llm_client.list_models())
    missing = [m for m in args.models if m not in installed]
    if missing:
        log.warning("Models not installed (will fail): %s", ", ".join(missing))

    schema = load_schema()
    fields = schema_fields(schema)
    results = run_models(args.directory_path, args.models, args.limit)

    if args.ground_truth and os.path.isfile(args.ground_truth):
        gt = pd.read_excel(args.ground_truth).set_index("Filename")
        results["__ground_truth__"] = gt

    table = compare(results, fields)
    os.makedirs(str(OUTPUT_DIR), exist_ok=True)
    out = OUTPUT_DIR / "BTB_llm_benchmark.xlsx"
    table.to_excel(str(out), index=False)
    log.info("Benchmark table written: %s", out)
    print(table.to_string(index=False))


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    main()
