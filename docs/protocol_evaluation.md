# Évaluation du protocole d'extraction LLM face aux annotations d'Antoine Roux

Ce document décrit comment le protocole d'extraction assistée par LLM
(`src/structuration/extract_btb_llm.py`) a été évalué contre un jeu
d'annotations manuelles fourni par Antoine Roux (`Annotations.xlsx`, non versionné —
contient des données patients).

- **Script** : `src/structuration/evaluate_vs_annotations.py`
- **Synthèse visuelle** : [`docs/evaluation_dashboard.html`](evaluation_dashboard.html)
  (heatmap d'accord, auto-suffisant, thème clair/sombre)
- **Rapport détaillé** : `src/output/evaluation_antoine/evaluation_report.xlsx` (généré, non versionné)

## Données

| Source | Clé | Contenu |
|--------|-----|---------|
| Protocole LLM | `Biopsy ID` | Extraction des 342 CR ARCHEMED (texte libre), sortie `oui/non/null` + grades ISHLT |
| Annotations Antoine | `N sans P` | 1258 CR annotés manuellement, items en `0/1` + grades ISHLT |

**Appariement** : le numéro d'anatomopathologie est commun aux deux sources.
`Biopsy ID` (ex. `7.11140`) et `N sans P` (ex. `6.91700`, colonne `N` = `P 06.9170`)
sont normalisés en flottant (`round(x, 5)`), ce qui absorbe les zéros de tête/fin.
Sur les 342 CR extractibles, **208 clés uniques** sont couvertes par les annotations
→ **208 CR appariés** servent de base d'évaluation.

## Correspondance des champs

16 items sont comparables. Les noms de colonnes d'Antoine sont résolus par
mots-clés (robuste aux accents/encodage), voir `ITEMS` dans le script.

| Item (schéma LLM) | Colonne Antoine | Type |
|-------------------|-----------------|------|
| Infiltrat | `CTRL A` | grade ISHLT A |
| Bronchiolite Lymphocytaire | `CTRL B` | grade ISHLT B |
| Bronchiolite obliterante | `bronchiolite (constrictive/...)` | binaire (C1 = présent) |
| Agression endoalveolaire | `AGRESSION endoalvéolaire` | binaire |
| Alveolite fibrineuse | `alvéolite fibrineuse` | binaire |
| Alveolite macrophagique | `alvéolite macrophagique` | binaire |
| BALT | `BALT` | binaire |
| Inclusions virales | `Inclusion virale CMV` | binaire |
| Dommage alveolaire diffus | `dommage alvéolaire diffus` | binaire |
| Endotheliite | `endothélite` | binaire |
| Granulome | `granulome` | binaire |
| Necrose parenchymateuse | `nécrose parenchymateuse` | binaire |
| Plasmocytes | `Plasmocyte` | binaire |
| Pneumopathie d'inhalation | `inhalation` | binaire |
| Pneumopathie organisee | `PNP organisée(...)` | binaire |
| Thrombose vasculaire | `Thrombose/thrombus` | binaire |

**Non comparables** — signalés mais exclus :
- côté LLM seul : `C4d realise / distribution / intensite` (pas d'équivalent Antoine) ;
- côté Antoine seul : Infiltrat interstitiel, type d'infiltrat, sévérité, capillarite,
  fibrose interstitielle, hyperplasie pneumocytaire, membrane hyaline, éosinophiles.

## Règles d'homogénéisation

Convention Antoine : `0 = pas d'item`, `1 = présent`.

- **Items binaires** : LLM `oui → 1`, `non → 0`, **`null → 0`** (non mentionné dans
  le CR = absent). Case vide d'Antoine = annotation manquante → exclusion par paire.
- **Bronchiolite oblitérante** : `C1 → présent`, sinon (`C0`/`CX`/`null`) → absent.
- **Grades ISHLT A/B** (deux métriques) :
  - *grade exact* : normalisation (`upper`, `B1R → B1`, `B2R → B2`, `BNSP → BX`,
    `Ax → AX`, LLM `null → A0/B0`) puis accord strict ;
  - *binarisé* : grade 0 = absent, ≥ 1 = présent ; grades non évaluables (`AX/BX`)
    exclus.

Ces choix sont regroupés en tête de script et faciles à ajuster si Antoine
préfère d'autres conventions (traitement des `null`, exclusion des `X`, etc.).

## Métriques

Par item : effectif apparié `n`, accuracy, **κ de Cohen** (métrique de référence :
l'accuracy est gonflée par la rareté des items), sensibilité/spécificité/VPP
(Antoine = référence) et matrice 2×2. Pour les grades, on ajoute l'accord sur le
grade exact (accuracy + κ).

## Résultats (3 modèles, 208 CR appariés)

κ de Cohen moyen sur 16 items (l'accuracy tourne autour de 0,93–0,95) :

| Modèle | κ moyen | Accuracy moy. | Grade A exact / κ | Grade B exact / κ |
|--------|---------|---------------|-------------------|-------------------|
| **phi4** | **0,481** | 0,952 | 0,928 / 0,762 | 0,875 / 0,451 |
| qwen3-coder:latest | 0,451 | 0,950 | **0,957 / 0,835** | **0,933 / 0,765** |
| gemma3:12b | 0,420 | 0,928 | 0,803 / 0,479 | 0,865 / 0,326 |

- **phi4** : meilleur κ moyen global.
- **qwen3-coder** : nettement meilleur sur les grades de rejet ISHLT (cœur clinique).
- Items fiables (κ moyen > 0,7) : Dommage alvéolaire diffus, Alvéolite fibrineuse,
  Infiltrat/grade A, Granulome.
- Items à revoir avec Antoine :
  - **Bronchiolite oblitérante** (κ ≈ 0) : le LLM n'émet quasiment jamais `C1`
    → sous-détection systématique ;
  - **Alvéolite macrophagique** : fort sur-appel du LLM (prévalence 39–61 % vs 15 %)
    → probable désaccord de définition.

## Reproduire

```bash
# 1) Extraction du protocole sur les CR appariés (Ollama requis, un modèle par run)
python -m src.structuration.extract_btb_llm <dir_txt> --model phi4 \
    --output src/output/BTB_llm_eval_phi4.xlsx

# 2) Évaluation + rapport Excel + dashboard HTML
python -m src.structuration.evaluate_vs_annotations \
    src/output/BTB_llm_eval_*.xlsx
```

Sans argument, l'évaluation prend tous les fichiers `src/output/BTB_llm_eval_*.xlsx`.
Elle lit `Annotations.xlsx` à la racine du projet.
