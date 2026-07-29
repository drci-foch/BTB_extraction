"""Schema-guided LLM extraction of BTB findings from free-text reports.

Reimplementation of the AI-assisted pipeline described in the
"diagnostic_performance" report: a local LLM (Ollama), guided by a YAML
extraction schema, reads each free-text transbronchial-biopsy report and returns
discrete field values. Validation and field-cascade logic are applied
post-extraction (dependent fields set to null when their parent is negative).

Designed for the *old* Foch reports (ARCHEMED, pre-template free text) where the
regex pipeline in extract_btb.py does not apply. Patient-identity fields are
still taken from regex (they remain explicitly labelled even in old reports);
the LLM only handles the unstructured histological reasoning.

Usage:
    python -m src.structuration.extract_btb_llm <dir_of_txt> [--model MODEL] [--limit N]
"""

import argparse
import logging
import os
import re
from pathlib import Path

import pandas as pd
import yaml
from tqdm import tqdm

from src.config import (
    ARCHEMED_BTB_TXT_DIR,
    LLM_SCHEMA_PATH,
    OLLAMA_MODEL,
    OUTPUT_DIR,
)
from src.structuration import llm_client
from src.structuration.extractors import (
    extract_information,
    read_text_file,
    remove_illegal_chars,
)
from src.structuration.patterns import PATIENT_PATTERNS

log = logging.getLogger(__name__)

MAX_TEXT_CHARS = 12_000  # old BTB reports are short; cap defensively


# -- Schema handling -----------------------------------------------------------
def load_schema(path: Path | str = LLM_SCHEMA_PATH) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def schema_fields(schema: dict) -> list[str]:
    """Ordered list of all output field names declared in the schema."""
    return [f["field"] for g in schema["groups"] for f in g["fields"]]


def _field_index(schema: dict) -> dict[str, dict]:
    return {f["field"]: f for g in schema["groups"] for f in g["fields"]}


# -- Prompting -----------------------------------------------------------------
SYSTEM_PROMPT = (
    "Tu es un anatomopathologiste expert en biopsies transbronchiques pulmonaires "
    "de patients transplantes. On te donne le texte integral d'un compte-rendu "
    "anatomopathologique. Tu extrais UNIQUEMENT les informations reellement "
    "presentes dans le texte, sans rien inventer ni deduire au-dela de ce qui est "
    "ecrit. Tu reponds exclusivement par un objet JSON valide."
)


def build_group_user_prompt(group: dict, report_text: str) -> str:
    """Build the user message for one schema group."""
    lines = [
        "Analyse le compte-rendu ci-dessous et renseigne les champs demandes.",
        "",
        "Regles :",
        "- Reponds par un objet JSON dont les cles sont EXACTEMENT les noms de champs listes.",
        '- Pour un champ binaire : "oui" si la lesion est affirmee, "non" si elle est '
        "explicitement absente, null si le compte-rendu n'en parle pas.",
        "- Pour un champ a valeurs imposees : choisis une des valeurs autorisees, sinon null.",
        "- N'ajoute aucune cle supplementaire, aucun commentaire, aucun texte hors du JSON.",
        "",
        "Champs a extraire :",
    ]
    for f in group["fields"]:
        desc = " ".join(f["description"].split())
        allowed = f.get("values")
        if f["type"] == "oui_non":
            allowed_txt = 'valeurs: "oui" | "non" | null'
        elif allowed:
            allowed_txt = "valeurs autorisees: " + ", ".join(map(str, allowed)) + " | null"
        else:
            allowed_txt = "texte libre | null"
        lines.append(f'- "{f["field"]}" ({allowed_txt}) : {desc}')

    text = report_text.strip()
    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS]
    lines += ["", "=== COMPTE-RENDU ===", text, "=== FIN ==="]
    return "\n".join(lines)


# -- Value normalisation -------------------------------------------------------
_YES = {"oui", "yes", "true", "present", "presente", "positif", "1"}
_NO = {"non", "no", "false", "absent", "absente", "negatif", "0", "aucun"}


def normalize_value(field_def: dict, raw) -> object:
    """Coerce a raw model value to the schema's allowed representation, or None."""
    if raw is None:
        return None
    s = str(raw).strip()
    if s == "" or s.lower() in {"null", "none", "n/a", "na", "nd", "inconnu"}:
        return None

    ftype = field_def["type"]
    if ftype == "oui_non":
        low = s.lower()
        if low in _YES:
            return "oui"
        if low in _NO:
            return "non"
        return None

    allowed = field_def.get("values")
    if allowed:
        # case-insensitive match against the allowed set
        for a in allowed:
            if s.lower() == str(a).lower():
                return a
        return None

    return s  # free text


def apply_cascade(row: dict, schema: dict) -> dict:
    """Null out dependent fields whose parent is negative/absent."""
    for g in schema["groups"]:
        for f in g["fields"]:
            parent = f.get("depends_on")
            if not parent:
                continue
            trigger = f.get("parent_null_values", ["non", None])
            if row.get(parent) in trigger:
                row[f["field"]] = None
    return row


# -- Extraction ----------------------------------------------------------------
def extract_findings(text: str, schema: dict, model: str) -> dict:
    """Run the LLM group by group and return normalized findings."""
    fidx = _field_index(schema)
    out: dict[str, object] = {f: None for f in schema_fields(schema)}

    for group in schema["groups"]:
        user = build_group_user_prompt(group, text)
        try:
            raw = llm_client.chat_json(SYSTEM_PROMPT, user, model=model)
        except llm_client.OllamaError as e:
            log.warning("LLM group '%s' failed: %s", group["name"], e)
            continue
        for field, value in raw.items():
            if field in fidx:
                out[field] = normalize_value(fidx[field], value)

    return apply_cascade(out, schema)


IDENTITY_FIELDS = ["Nom", "Date de naissance", "Biopsy ID", "Sexe", "Date de prélèvement"]


def process_file(file_path: str, schema: dict, model: str) -> dict:
    filename = os.path.basename(file_path)
    text = read_text_file(file_path)

    row = {"Filename": filename, "IPP": filename.split("_")[0], "Modele_extraction": f"llm:{model}"}
    row.update(extract_information(text, PATIENT_PATTERNS))
    # Old ARCHEMED reports print "NOM :\n<NAME>\nDestinataire :"; the shared regex
    # occasionally swallows the trailing label. Strip it for a clean identity.
    if isinstance(row.get("Nom"), str):
        row["Nom"] = re.sub(r"Destinataires?$", "", row["Nom"]).strip()
    row.update(extract_findings(text, schema, model))
    return row


ID_COLS = ["Filename", "IPP", "Biopsy ID", "Nom", "Date de naissance", "Sexe",
           "Date de prélèvement", "Modele_extraction"]


def output_columns(schema: dict) -> list[str]:
    return ID_COLS + schema_fields(schema)


def process_dir(directory: str, schema: dict, model: str, limit: int | None = None,
                checkpoint: str | None = None) -> pd.DataFrame:
    """Extract every .txt in `directory`.

    If `checkpoint` is given, each processed row is appended to that CSV
    immediately (crash-safe) and files already present in it are skipped on
    restart, so an interrupted run resumes instead of starting over.
    """
    txt_files = sorted(f for f in os.listdir(directory) if f.endswith(".txt"))
    if limit:
        txt_files = txt_files[:limit]

    cols = output_columns(schema)
    done: set[str] = set()
    if checkpoint and os.path.exists(checkpoint):
        prev = pd.read_csv(checkpoint, dtype=str)
        done = set(prev["Filename"].dropna())
        log.info("Resuming: %d files already in checkpoint %s", len(done), checkpoint)

    todo = [f for f in txt_files if f not in done]
    log.info("LLM extraction on %d files (of %d) with model %s", len(todo),
             len(txt_files), model)

    rows = []
    pbar = tqdm(todo, desc="LLM extract", unit="file")
    for filename in pbar:
        pbar.set_postfix_str(filename[:40], refresh=False)
        try:
            row = process_file(os.path.join(directory, filename), schema, model)
        except Exception as e:  # noqa: BLE001 - keep the batch alive
            log.warning("Skipping %s: %s", filename, e)
            continue
        rows.append(row)
        if checkpoint:
            line = pd.DataFrame([row]).reindex(columns=cols)
            header = not os.path.exists(checkpoint)
            line.to_csv(checkpoint, mode="a", header=header, index=False,
                        encoding="utf-8-sig")

    # Assemble the full result. With a checkpoint, read it back (this run + prior
    # runs); otherwise use the rows held in memory.
    if checkpoint and os.path.exists(checkpoint):
        df = pd.read_csv(checkpoint, dtype=str)
        return df.reindex(columns=[c for c in cols if c in df.columns])
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows, columns=[c for c in cols if any(c in r for r in rows)])


def main(directory_path: str | None = None, model: str | None = None,
         limit: int | None = None):
    parser = argparse.ArgumentParser(description="LLM-based BTB extraction (Ollama).")
    parser.add_argument("directory_path", nargs="?", default=None,
                        help="Directory of .txt reports (default: ARCHEMED BTB txt).")
    parser.add_argument("--model", default=None, help="Ollama model (default from config).")
    parser.add_argument("--limit", type=int, default=None, help="Process only the first N files.")
    parser.add_argument("--output", default=None, help="Output .xlsx path.")
    parser.add_argument("--no-resume", action="store_true",
                        help="Ignore any existing checkpoint and start fresh.")
    args, _ = parser.parse_known_args()

    directory = directory_path or args.directory_path or str(ARCHEMED_BTB_TXT_DIR)
    model = model or args.model or OLLAMA_MODEL
    limit = limit if limit is not None else args.limit

    if not os.path.isdir(directory):
        raise FileNotFoundError(f"Directory not found: {directory}")
    if not llm_client.is_available():
        raise RuntimeError(
            "Ollama server not reachable. Start it with `ollama serve` "
            "and check OLLAMA_HOST."
        )

    os.makedirs(str(OUTPUT_DIR), exist_ok=True)
    safe_model = model.replace(":", "_").replace("/", "_")
    out = args.output or str(OUTPUT_DIR / f"BTB_llm_{safe_model}.xlsx")
    # Crash-safe checkpoint next to the output; each row is flushed as it is
    # produced so an interrupted run can resume instead of restarting.
    checkpoint = os.path.splitext(out)[0] + ".checkpoint.csv"
    if args.no_resume and os.path.exists(checkpoint):
        os.remove(checkpoint)

    schema = load_schema()
    df = process_dir(directory, schema, model, limit=limit, checkpoint=checkpoint)
    for col in df.select_dtypes(include=["object"]).columns:
        df[col] = df[col].apply(remove_illegal_chars)

    df.to_excel(out, index=False)
    log.info("LLM extraction complete: %s (%d rows)", out, len(df))
    return df


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    main()
