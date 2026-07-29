# -*- coding: utf-8 -*-
"""Evaluate the LLM BTB extraction protocol against Antoine Roux's manual
annotations (Annotations.xlsx), pairing on the pathology number
(LLM 'Biopsy ID' == Antoine 'N sans P').

Homogenization (Antoine convention: 0 = item absent, 1 = present):
  - binary items : LLM oui->1, non->0, null->0 (not mentioned = absent).
                   Antoine 0/1 ; blank -> missing (excluded pairwise).
  - bronchiolite obliterante : LLM C1->1, else (C0/CX/null)->0.
  - grade items (Infiltrat/CTRL A, Bronchiolite lymphocytaire/CTRL B):
        * exact-grade agreement on normalized grade
          (upper, strip trailing R, Ax->AX, BNSP->BX, LLM null->A0/B0)
        * binarized present/absent (grade0=absent, >=1=present ; X/NSP excluded)
"""
import glob, os, re
import numpy as np
import pandas as pd

ROOT = r"C:\Users\benysar\Documents\GitHub\BTB_extraction\.claude\worktrees\llm-btb-extraction"
ANN = os.path.join(ROOT, "Annotations.xlsx")
OUTDIR = os.path.join(ROOT, "src", "output", "evaluation_antoine")
DOCS = os.path.join(ROOT, "docs")
os.makedirs(OUTDIR, exist_ok=True)
os.makedirs(DOCS, exist_ok=True)

# Pretty labels for the dashboard
MODEL_LABELS = {"gemma3_12b": "gemma3:12b", "phi4": "phi4",
                "qwen3-coder_latest": "qwen3-coder:latest"}
ITEM_LABELS = {
    "Infiltrat": "Infiltrat (rejet A)",
    "Bronchiolite Lymphocytaire": "Bronchiolite lympho. (B)",
    "Bronchiolite obliterante": "Bronchiolite oblitérante (C)",
    "Agression endoalveolaire": "Agression endoalvéolaire",
    "Alveolite fibrineuse": "Alvéolite fibrineuse",
    "Alveolite macrophagique": "Alvéolite macrophagique",
    "Dommage alveolaire diffus": "Dommage alvéolaire diffus",
    "Endotheliite": "Endothélite",
    "Necrose parenchymateuse": "Nécrose parenchymateuse",
    "Plasmocytes": "Plasmocytes",
    "Pneumopathie d'inhalation": "Pneumopathie d'inhalation",
    "Pneumopathie organisee": "Pneumopathie organisée",
    "Thrombose vasculaire": "Thrombose vasculaire",
    "Inclusions virales": "Inclusions virales (CMV)",
}


def to_key(x):
    try:
        return round(float(str(x).strip()), 5)
    except Exception:
        return None


def find_col(cols, *needles):
    for c in cols:
        s = str(c).lower()
        if all(n.lower() in s for n in needles):
            return c
    return None


ITEMS = {
    "Agression endoalveolaire": ("bin", ("agression",)),
    "Alveolite fibrineuse": ("bin", ("fibrineuse",)),
    "Alveolite macrophagique": ("bin", ("macrophagique",)),
    "BALT": ("bin", ("balt",)),
    "Inclusions virales": ("bin", ("inclusion", "virale")),
    "Dommage alveolaire diffus": ("bin", ("dommage", "alv")),
    "Endotheliite": ("bin", ("endoth",)),
    "Granulome": ("bin", ("granulome",)),
    "Necrose parenchymateuse": ("bin", ("crose", "parench")),
    "Plasmocytes": ("bin", ("plasmocyte",)),
    "Pneumopathie d'inhalation": ("bin", ("inhalation",)),
    "Pneumopathie organisee": ("bin", ("pnp", "organis")),
    "Thrombose vasculaire": ("bin", ("thrombose",)),
    "Bronchiolite obliterante": ("bin_from_C", ("bronchiolite", "constric")),
    "Infiltrat": ("gradeA", ("ctrl a",)),
    "Bronchiolite Lymphocytaire": ("gradeB", ("ctrl b",)),
}


def norm_bin_llm(v):
    if v is None:
        return 0
    s = str(v).strip().lower()
    if s in ("", "nan", "none", "null"):
        return 0
    if s in ("oui", "1", "1.0", "true", "yes", "present"):
        return 1
    return 0


def norm_bin_ant(v):
    if v is None:
        return None
    s = str(v).strip().lower()
    if s in ("", "nan", "none"):
        return None
    try:
        return 1 if float(s) >= 0.5 else 0
    except Exception:
        return None


def norm_C_llm(v):
    return 1 if str(v).strip().upper() == "C1" else 0


def norm_gradeA(v, null_absent=True):
    if v is None:
        return "A0" if null_absent else None
    s = str(v).strip().upper()
    if s in ("", "NAN", "NONE", "NULL"):
        return "A0" if null_absent else None
    m = re.match(r"^(A[0-4X])", s)
    return m.group(1) if m else None


def norm_gradeB(v, null_absent=True):
    if v is None:
        return "B0" if null_absent else None
    s = str(v).strip().upper()
    if s in ("", "NAN", "NONE", "NULL"):
        return "B0" if null_absent else None
    s = s.replace("BNSP", "BX")
    s = re.sub(r"^(B[0-2])R$", r"\1", s)
    m = re.match(r"^(B[0-2X])", s)
    return m.group(1) if m else None


def grade_to_bin(g, absent):
    if g is None or g in ("AX", "BX"):
        return None
    return 0 if g == absent else 1


def cohen_kappa(a, b):
    a = list(a); b = list(b)
    labels = sorted(set(a) | set(b))
    n = len(a)
    if n == 0 or len(labels) < 2:
        return float("nan")
    idx = {l: i for i, l in enumerate(labels)}
    k = len(labels)
    O = np.zeros((k, k))
    for x, y in zip(a, b):
        O[idx[x], idx[y]] += 1
    po = np.trace(O) / n
    r = O.sum(1); c = O.sum(0)
    pe = (r * c).sum() / (n * n)
    return 1.0 if pe == 1 else (po - pe) / (1 - pe)


def bin_metrics(gold, pred):
    tp = sum(1 for g, p in zip(gold, pred) if g == 1 and p == 1)
    tn = sum(1 for g, p in zip(gold, pred) if g == 0 and p == 0)
    fp = sum(1 for g, p in zip(gold, pred) if g == 0 and p == 1)
    fn = sum(1 for g, p in zip(gold, pred) if g == 1 and p == 0)
    n = tp + tn + fp + fn
    f = float("nan")
    return dict(
        n=n,
        accuracy=(tp + tn) / n if n else f,
        kappa=cohen_kappa(gold, pred),
        sensitivity=tp / (tp + fn) if (tp + fn) else f,
        specificity=tn / (tn + fp) if (tn + fp) else f,
        ppv=tp / (tp + fp) if (tp + fp) else f,
        prev_antoine=(tp + fn) / n if n else f,
        prev_llm=(tp + fp) / n if n else f,
        TP=tp, TN=tn, FP=fp, FN=fn,
    )


da = pd.read_excel(ANN)
da["__key"] = da["N sans P"].map(to_key)
da = da.dropna(subset=["__key"]).drop_duplicates("__key", keep="first")
acol = {item: find_col(da.columns, *sig) for item, (k, sig) in ITEMS.items()}
missing = [i for i, c in acol.items() if c is None]
if missing:
    print("WARN unresolved Antoine columns:", missing)


def evaluate(llm_path):
    dl = pd.read_excel(llm_path)
    dl["__key"] = dl["Biopsy ID"].map(to_key)
    dl = dl.dropna(subset=["__key"]).drop_duplicates("__key", keep="first")
    # Namespace columns so the two sources never collide (e.g. 'BALT' exists in both).
    items = [it for it in ITEMS if acol[it] is not None]
    dl2 = dl[["__key"] + items].rename(columns={it: "L__" + it for it in items})
    da2 = da[["__key"] + [acol[it] for it in items]].rename(
        columns={acol[it]: "A__" + it for it in items})
    m = dl2.merge(da2, on="__key")
    rows = []
    paired_long = {"__key": m["__key"].values}
    for item, (kind, _) in ITEMS.items():
        ac = "A__" + item
        if acol[item] is None:
            continue
        lc = "L__" + item
        exact = None
        if kind == "bin":
            gold = m[ac].map(norm_bin_ant); pred = m[lc].map(norm_bin_llm)
        elif kind == "bin_from_C":
            gold = m[ac].map(norm_bin_ant); pred = m[lc].map(norm_C_llm)
        else:
            na = norm_gradeA if kind == "gradeA" else norm_gradeB
            absent = "A0" if kind == "gradeA" else "B0"
            ga = m[ac].map(lambda v: na(v, null_absent=False))
            gl = m[lc].map(lambda v: na(v, null_absent=True))
            ex = [(x, y) for x, y in zip(ga, gl) if x is not None and y is not None]
            exact = dict(
                n=len(ex),
                accuracy=(sum(1 for x, y in ex if x == y) / len(ex) if ex else float("nan")),
                kappa=cohen_kappa([x for x, _ in ex], [y for _, y in ex]),
            )
            gold = ga.map(lambda g: grade_to_bin(g, absent))
            pred = gl.map(lambda g: grade_to_bin(g, absent))
        pairs = [(g, p) for g, p in zip(gold, pred) if g is not None and p is not None]
        met = bin_metrics([g for g, _ in pairs], [p for _, p in pairs])
        met["item"] = item
        if exact is not None:
            met["exact_grade_n"] = exact["n"]
            met["exact_grade_accuracy"] = exact["accuracy"]
            met["exact_grade_kappa"] = exact["kappa"]
        rows.append(met)
        paired_long[item + "__antoine"] = list(gold)
        paired_long[item + "__llm"] = list(pred)
    res = pd.DataFrame(rows).set_index("item")
    front = ["n", "accuracy", "kappa", "sensitivity", "specificity", "ppv",
             "prev_antoine", "prev_llm", "TP", "TN", "FP", "FN"]
    extra = [c for c in res.columns if c not in front]
    res = res[[c for c in front + extra if c in res.columns]]
    return res, m, pd.DataFrame(paired_long)


# -- Visual dashboard ---------------------------------------------------------
# Sequential green ramp quantized to Landis & Koch agreement bands. Colours are
# data ink and stay constant across light/dark themes; only surface/text tokens
# flip. Each step carries its own readable text colour.
KAPPA_BANDS = [
    (-1.0, "Nul / aléatoire", "#8b93a1", "#ffffff"),
    (0.001, "Faible", "#dcebe0", "#14351f"),
    (0.20, "Passable", "#a9d6b6", "#12351f"),
    (0.40, "Modéré", "#68bd84", "#0c2a17"),
    (0.60, "Fort", "#2f9e5c", "#ffffff"),
    (0.80, "Presque parfait", "#177a43", "#ffffff"),
]


def _band(k):
    if k is None or (isinstance(k, float) and pd.isna(k)):
        return ("#c7ccd4", "#4a5160", "n/a")
    chosen = KAPPA_BANDS[0]
    for lo, name, bg, fg in KAPPA_BANDS:
        if k >= lo:
            chosen = (lo, name, bg, fg)
    return (chosen[2], chosen[3], chosen[1])


def _fmt(x, nd=2):
    return "—" if x is None or (isinstance(x, float) and pd.isna(x)) else f"{x:.{nd}f}"


def build_dashboard(results, out_html, n_paired, n_items):
    """results: dict[model] -> summary DataFrame (indexed by item)."""
    models = list(results.keys())
    mean_k = {m: results[m]["kappa"].mean() for m in models}
    mean_a = {m: results[m]["accuracy"].mean() for m in models}
    eg = {m: {"A": (results[m].loc["Infiltrat", "exact_grade_accuracy"],
                    results[m].loc["Infiltrat", "exact_grade_kappa"]),
              "B": (results[m].loc["Bronchiolite Lymphocytaire", "exact_grade_accuracy"],
                    results[m].loc["Bronchiolite Lymphocytaire", "exact_grade_kappa"])}
          for m in models}
    order_models = sorted(models, key=lambda m: mean_k[m], reverse=True)
    items = list(results[models[0]].index)
    mean_item_k = {it: np.nanmean([results[m].loc[it, "kappa"] for m in models]) for it in items}
    order_items = sorted(items, key=lambda it: (mean_item_k[it]
                         if not pd.isna(mean_item_k[it]) else -9), reverse=True)
    best = order_models[0]
    best_grades = max(models, key=lambda m: (eg[m]["A"][1] if eg[m]["A"][1] else -9))

    def il(it):
        return ITEM_LABELS.get(it, it)

    # KPI cards
    cards = []
    for m in order_models:
        badges = []
        if m == best:
            badges.append('<span class="badge b1">κ global #1</span>')
        if m == best_grades:
            badges.append('<span class="badge b2">grades ISHLT #1</span>')
        cards.append(f"""
      <div class="card">
        <div class="card-h"><span class="mname">{MODEL_LABELS.get(m, m)}</span>{''.join(badges)}</div>
        <div class="kpi"><span class="kv">{mean_k[m]:.3f}</span><span class="kl">κ moyen</span></div>
        <div class="subs">
          <div><span>{mean_a[m]*100:.1f}%</span><label>accuracy moy.</label></div>
          <div><span>{_fmt(eg[m]['A'][0]*100,1)}%</span><label>grade A exact</label></div>
          <div><span>{_fmt(eg[m]['B'][0]*100,1)}%</span><label>grade B exact</label></div>
        </div>
      </div>""")

    # Heatmap rows
    hrows = []
    for it in order_items:
        cells = []
        for m in order_models:
            r = results[m].loc[it]
            k = r["kappa"]
            bg, fg, bname = _band(k)
            tip = (f"{il(it)} — {MODEL_LABELS.get(m,m)}&#10;"
                   f"κ = {_fmt(k,3)} ({bname})&#10;accuracy = {r['accuracy']*100:.1f}%  (n={int(r['n'])})&#10;"
                   f"prévalence Antoine = {r['prev_antoine']*100:.1f}%  |  LLM = {r['prev_llm']*100:.1f}%")
            cells.append(f'<td class="cell" style="background:{bg};color:{fg}" '
                         f'title="{tip}">{_fmt(k,2)}</td>')
        hrows.append(f'<tr><th class="rowh">{il(it)}</th>{"".join(cells)}</tr>')
    head_cells = "".join(f'<th class="colh">{MODEL_LABELS.get(m,m)}</th>' for m in order_models)

    legend = "".join(
        f'<span class="lg"><i style="background:{bg}"></i>{name}</span>'
        for _, name, bg, _fg in KAPPA_BANDS)

    # Grades panel (exact-grade accuracy + kappa)
    grows = []
    for m in order_models:
        a_acc, a_k = eg[m]["A"]; b_acc, b_k = eg[m]["B"]
        grows.append(
            f'<tr><th>{MODEL_LABELS.get(m,m)}</th>'
            f'<td>{_fmt(a_acc*100,1)}%</td><td>{_fmt(a_k,3)}</td>'
            f'<td>{_fmt(b_acc*100,1)}%</td><td>{_fmt(b_k,3)}</td></tr>')

    html = _TEMPLATE.format(
        n_paired=n_paired, n_items=n_items, n_models=len(models),
        cards="".join(cards), head_cells=head_cells, hrows="".join(hrows),
        legend=legend, grows="".join(grows),
    )
    with open(out_html, "w", encoding="utf-8") as fh:
        fh.write(html)
    print("Dashboard ->", out_html)


_TEMPLATE = """<!doctype html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Évaluation protocole BTB — LLM vs annotations</title>
<style>
:root{{--bg:#f6f7f9;--surface:#ffffff;--ink:#1a1d23;--ink2:#4a5160;--muted:#7a828f;--line:#e4e7ec;--accent:#177a43;}}
@media (prefers-color-scheme:dark){{:root{{--bg:#0f1216;--surface:#171b21;--ink:#eaecef;--ink2:#aab2bf;--muted:#7e8794;--line:#262b33;--accent:#4cc07e;}}}}
:root[data-theme=dark]{{--bg:#0f1216;--surface:#171b21;--ink:#eaecef;--ink2:#aab2bf;--muted:#7e8794;--line:#262b33;--accent:#4cc07e;}}
:root[data-theme=light]{{--bg:#f6f7f9;--surface:#ffffff;--ink:#1a1d23;--ink2:#4a5160;--muted:#7a828f;--line:#e4e7ec;--accent:#177a43;}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;-webkit-font-smoothing:antialiased}}
.wrap{{max-width:1040px;margin:0 auto;padding:32px 20px 64px}}
header h1{{font-size:24px;margin:0 0 6px;letter-spacing:-.01em}}
header p{{margin:0;color:var(--ink2);max-width:70ch}}
.meta{{display:flex;gap:22px;flex-wrap:wrap;margin:16px 0 30px;padding:14px 18px;background:var(--surface);border:1px solid var(--line);border-radius:12px}}
.meta div{{display:flex;flex-direction:column}}
.meta b{{font-size:20px}}.meta small{{color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.04em}}
h2{{font-size:13px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);margin:34px 0 14px;font-weight:600}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:14px}}
.card{{background:var(--surface);border:1px solid var(--line);border-radius:14px;padding:18px}}
.card-h{{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px}}
.mname{{font-weight:650;font-size:16px}}
.badge{{font-size:10.5px;font-weight:600;padding:2px 8px;border-radius:20px;letter-spacing:.02em}}
.b1{{background:rgba(23,122,67,.15);color:var(--accent)}}
.b2{{background:rgba(58,110,220,.16);color:#5a86e6}}
.kpi{{display:flex;align-items:baseline;gap:10px;margin:2px 0 14px}}
.kv{{font-size:38px;font-weight:700;line-height:1;letter-spacing:-.02em}}
.kl{{color:var(--muted);font-size:13px}}
.subs{{display:flex;gap:16px;border-top:1px solid var(--line);padding-top:12px}}
.subs span{{font-weight:650;font-size:15px}}.subs label{{display:block;color:var(--muted);font-size:11px;margin-top:1px}}
.tablewrap{{overflow-x:auto;background:var(--surface);border:1px solid var(--line);border-radius:14px;padding:6px}}
table.hm{{border-collapse:separate;border-spacing:3px;width:100%}}
table.hm th.colh{{font-size:12px;color:var(--ink2);font-weight:600;padding:8px 6px;text-align:center;white-space:nowrap}}
table.hm th.rowh{{font-size:13px;color:var(--ink);font-weight:500;text-align:left;padding:6px 12px 6px 8px;white-space:nowrap}}
td.cell{{text-align:center;font-variant-numeric:tabular-nums;font-weight:650;font-size:14px;padding:11px 8px;border-radius:7px;min-width:78px;cursor:default}}
.legend{{display:flex;gap:16px;flex-wrap:wrap;margin:12px 2px 0;color:var(--ink2);font-size:12.5px}}
.lg{{display:inline-flex;align-items:center;gap:6px}}
.lg i{{width:14px;height:14px;border-radius:4px;display:inline-block}}
table.gr{{border-collapse:collapse;width:100%;background:var(--surface);border:1px solid var(--line);border-radius:14px;overflow:hidden}}
table.gr th,table.gr td{{padding:11px 14px;text-align:center;font-variant-numeric:tabular-nums;border-bottom:1px solid var(--line)}}
table.gr thead th{{font-size:11px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted);font-weight:600}}
table.gr tbody th{{text-align:left;font-weight:600}}
table.gr tr:last-child td,table.gr tr:last-child th{{border-bottom:none}}
.grp{{font-size:11px;color:var(--muted);font-weight:600;background:var(--bg)}}
.notes{{background:var(--surface);border:1px solid var(--line);border-left:3px solid var(--accent);border-radius:10px;padding:16px 20px;margin-top:14px}}
.notes ul{{margin:8px 0 0;padding-left:18px;color:var(--ink2)}}.notes li{{margin:5px 0}}
.notes b{{color:var(--ink)}}
footer{{margin-top:36px;color:var(--muted);font-size:12px;text-align:center}}
</style></head><body><div class="wrap">
<header>
<h1>Évaluation du protocole d'extraction LLM des BTB</h1>
<p>Comparaison des sorties du protocole (extraction assistée par LLM, guidée par schéma)
face aux annotations manuelles d'Antoine Roux. Appariement sur le numéro d'anatomopathologie
(<code>Biopsy ID</code> ↔ <code>N sans P</code>). Métrique de référence : le κ de Cohen
(l'accuracy est gonflée par la rareté des items).</p>
</header>
<div class="meta">
<div><b>{n_paired}</b><small>CR appariés</small></div>
<div><b>{n_items}</b><small>items comparés</small></div>
<div><b>{n_models}</b><small>modèles LLM</small></div>
<div><b>null → 0</b><small>non mentionné = absent</small></div>
</div>

<h2>Modèles — vue d'ensemble</h2>
<div class="cards">{cards}</div>

<h2>Accord par item et par modèle (κ de Cohen)</h2>
<div class="tablewrap">
<table class="hm"><thead><tr><th class="rowh"></th>{head_cells}</tr></thead>
<tbody>{hrows}</tbody></table>
</div>
<div class="legend">{legend}</div>

<h2>Grades ISHLT — accord sur le grade exact</h2>
<table class="gr">
<thead><tr><th></th><th>Infiltrat A — acc</th><th>Infiltrat A — κ</th><th>Bronchiolite B — acc</th><th>Bronchiolite B — κ</th></tr></thead>
<tbody>{grows}</tbody></table>

<h2>Notes de méthode</h2>
<div class="notes"><ul>
<li><b>null = 0 (absent)</b> : quand le CR ne mentionne pas un item, le protocole renvoie null, homogénéisé en 0 pour coller à la convention d'Antoine (0 = pas d'item).</li>
<li><b>Grades A/B</b> : accord sur le grade ISHLT exact (nomenclature normalisée, B1R→B1, BNSP→BX) ; les grades non évaluables (AX/BX) sont exclus du calcul binarisé.</li>
<li><b>Bronchiolite oblitérante</b> présente ssi le LLM code C1 ; le protocole ne l'émet quasiment jamais → sous-détection (à revoir avec Antoine).</li>
<li><b>Alvéolite macrophagique</b> : fort sur-appel du LLM (prévalence &gt;&gt; Antoine) — probable désaccord de définition.</li>
<li>Cases vides d'Antoine = annotation manquante (exclusion par paire). Items sans équivalent : C4d (LLM seul) ; infiltrat interstitiel, capillarite, fibrose interstitielle, hyperplasie pneumocytaire, membrane hyaline, éosinophiles (Antoine seul).</li>
</ul></div>

<footer>Généré par <code>src/structuration/evaluate_vs_annotations.py</code> — projet BTB_extraction.</footer>
</div></body></html>"""


def main(files):
    print("Antoine rows (unique keys):", len(da))
    summary_acc = {}; summary_kappa = {}; results = {}; n_paired = 0
    report = os.path.join(OUTDIR, "evaluation_report.xlsx")
    with pd.ExcelWriter(report, engine="openpyxl") as xw:
        for f in files:
            model = (os.path.basename(f).replace("BTB_llm_eval_", "")
                     .replace("BTB_llm_bench_", "").replace(".xlsx", ""))
            res, merged, paired = evaluate(f)
            n_paired = max(n_paired, len(merged))
            print("\n===== %s  (paired n=%d) =====" % (model, len(merged)))
            print(res.round(3).to_string())
            res.round(4).to_excel(xw, sheet_name=("sum_" + model)[:31])
            paired.to_excel(xw, sheet_name=("pair_" + model)[:31], index=False)
            summary_acc[model] = res["accuracy"]
            summary_kappa[model] = res["kappa"]
            results[model] = res
        if summary_acc:
            pd.DataFrame(summary_acc).round(4).to_excel(xw, sheet_name="acc_by_model")
            pd.DataFrame(summary_kappa).round(4).to_excel(xw, sheet_name="kappa_by_model")
    print("\nReport ->", report)
    if results:
        build_dashboard(results, os.path.join(DOCS, "evaluation_dashboard.html"),
                        n_paired=n_paired, n_items=len(next(iter(results.values()))))


if __name__ == "__main__":
    import sys
    fs = sys.argv[1:] or sorted(glob.glob(os.path.join(ROOT, "src", "output", "BTB_llm_eval_*.xlsx")))
    main(fs)
