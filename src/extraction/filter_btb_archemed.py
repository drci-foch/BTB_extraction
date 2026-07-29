"""Filter the ARCHEMED EDS text export down to transbronchial-biopsy (BTB) reports.

The ARCHEMED export holds one subfolder per patient (IPP), each containing free-text
pathology reports of *all* kinds (prostate, tumours, etc.). Only a small fraction are
BTB. This step scans every .txt file for BTB keywords and copies the matches (flat)
into a single folder ready for LLM extraction.

Usage:
    python -m src.extraction.filter_btb_archemed
"""

import logging
import os
import shutil

from src.config import ARCHEMED_BTB_TXT_DIR, ARCHEMED_TXT_ROOT
from src.structuration.extractors import read_text_file

log = logging.getLogger(__name__)

# Same clinical keywords as the PDF filter, plus OCR-friendly variants.
INCLUSION_KEYWORDS = [
    "biopsies transbronchiques",
    "biopsie transbronchique",
    "biopsies transbronchique",
    "biopsie transbronchiques",
    "biospie transbronchique",
    "transbronchique",
    "transbronchiques",
    "btb",
]
EXCLUSION_KEYWORDS = ["annulé", "annule"]


def is_btb(text: str) -> bool:
    low = text.lower()
    if any(k in low for k in EXCLUSION_KEYWORDS):
        return False
    return any(k in low for k in INCLUSION_KEYWORDS)


def main(source_root: str | None = None, dest_dir: str | None = None):
    source = source_root or str(ARCHEMED_TXT_ROOT)
    dest = dest_dir or str(ARCHEMED_BTB_TXT_DIR)
    os.makedirs(dest, exist_ok=True)

    if not os.path.isdir(source):
        raise FileNotFoundError(f"ARCHEMED source not found: {source}")

    already = {f for f in os.listdir(dest) if f.endswith(".txt")}
    scanned = copied = errors = 0

    for root, _dirs, files in os.walk(source):
        for filename in files:
            if not filename.endswith(".txt"):
                continue
            scanned += 1
            if filename in already:
                continue
            path = os.path.join(root, filename)
            try:
                if is_btb(read_text_file(path)):
                    shutil.copy(path, os.path.join(dest, filename))
                    copied += 1
            except Exception as e:  # noqa: BLE001
                errors += 1
                log.warning("Could not read %s: %s", path, e)
            if scanned % 5000 == 0:
                log.info("Scanned %d files, %d BTB matches so far", scanned, copied)

    log.info("ARCHEMED BTB filter done: scanned %d, copied %d, errors %d -> %s",
             scanned, copied, errors, dest)
    return copied


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    main()
