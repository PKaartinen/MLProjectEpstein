# ✅ FINAL ML PIPELINE — USE THIS FOR THE REPORT

> **This is the canonical, final version of the ML pipeline.**  
> All report writing, result citations, and figures must come from this directory.

---

## ⚠️ DO NOT USE THESE DIRECTORIES (superseded / flawed)

| Directory / File | Reason to Avoid |
|-----------------|-----------------|
| `ml_project/` (root) | Tim's earlier feature engineering work — no model training, no evaluation |
| `model.py` (root) | Tim's branch (`origin/Tim`) — single model only, includes confounding features (`email_drop_id`, `sender_domain`, `starCount`), incorrect 80/20 split |
| `jmail_data/main.py` | Tim's preprocessing prototype v1 — no model evaluation |
| `jmail_data/main_2.py` | Tim's preprocessing prototype v2 — no model evaluation |

---

## What This Pipeline Does

**File:** [`pipeline.py`](pipeline.py)

### Task
Binary classification: predict whether an email thread is **redacted** (`isRedacted = True/False`)

### Data
- 7,399 email threads from the Jeffrey Epstein email archive
- Source: `jmail_data/jmail_complete_final_20260217_200321.json`
- Class balance: 70.4% not redacted / 29.6% redacted

### Feature Design (leak-free, confound-free)

**KEPT features:**
- `subject` + `preview` text → TF-IDF (1,000 features, 1-2 ngrams, sublinear TF)
- `count` — thread length (number of messages)
- `attachments` — attachment count
- `year`, `month`, `dayofweek` — temporal features from `formatted_date`
- `subject_length`, `preview_length` — text length proxies
- `is_from_epstein` — boolean sender role signal

**DROPPED features (with justifications):**

| Feature | Reason |
|---------|--------|
| `starCount` | **Post-hoc confound**: community engagement after publication reflects redaction status, doesn't predict it |
| `unredactCount` | **Direct circular leak**: only exists because the email is already known to be redacted |
| `email_drop_id` | **Confound**: 3 batches have redaction rates of 96.6%, 1.3%, 0.3% — model would trivially learn "which batch?" not what makes content get redacted |
| `sender_domain` | **Proxy confound**: `unknown` domain = 98.5% redacted — maps directly to `original` batch (sender emails are also redacted in that batch) |
| `avatar_color` | UI artifact, randomly assigned |
| `latest_sender_name` | Mostly "Unknown"/redacted, very low signal |
| `doc_id`, `firstMessageId` | Identifiers only; `firstMessageId` used for grouping |

> **Note on `year`**: Kept as a legitimate temporal feature (redaction policy may evolve over time), but partially correlated with batch identity. This is a documented limitation.

### Split
- **70% Train** / **15% Validation** / **15% Test**
- Grouped by `firstMessageId` — all messages in a thread stay together
- Thread overlap: ✅ verified zero leakage between all splits

### Models Trained
1. **Logistic Regression** (baseline)
2. **Random Forest** (baseline)
3. **XGBoost** (baseline — best performer)
4. **Stacking Ensemble** (LR + RF + XGBoost → LR meta-learner)

---

## Final Results (Test Set)

| Model | ROC-AUC | PR-AUC | Macro F1 | F1 (Redacted) | Accuracy |
|-------|---------|--------|----------|---------------|----------|
| Logistic Regression | 0.9675 | 0.9192 | 0.8942 | 0.8547 | 90.9% |
| Random Forest | 0.9856 | 0.9681 | 0.9434 | 0.9210 | 95.2% |
| **XGBoost** ⭐ | **0.9890** | **0.9797** | **0.9590** | **0.9424** | **96.6%** |
| Stacking Ensemble | 0.9476 | 0.8962 | 0.9124 | 0.8734 | 92.97% |

**Best model: XGBoost** (selected by validation ROC-AUC = 0.9906)

### XGBoost on Test Set (detailed)
```
              precision    recall  f1-score   support

Not Redacted       0.98      0.97      0.98       784
    Redacted       0.93      0.95      0.94       326

    accuracy                           0.97      1110
   macro avg       0.96      0.96      0.96      1110
weighted avg       0.97      0.97      0.97      1110

ROC-AUC : 0.9890
PR-AUC  : 0.9797
```

---

## Top Features (Random Forest probe on train set)
1. `year` (0.250) — temporal; note partial batch proxy (see limitation above)
2. `count` (0.121) — thread length
3. `text__trump` (0.047) — strong topical keyword
4. `preview_length` (0.022) — content length
5. `subject_length` (0.019)
6. `text__original` (0.017)
7. `text__message` (0.016)
8. `text__com` (0.016)
9. `is_from_epstein` (0.012)
10. `attachments` (0.012)

---

## Output Files

All results are in [`results/`](results/):

| File | Description |
|------|-------------|
| `feature_importances.png` | Top 10 RF feature importances (bar chart) |
| `roc_curves_validation.png` | ROC curves for all 4 models on validation set |
| `roc_curves_test.png` | ROC curves for all 4 models on final test set |
| `confusion_matrix_best_model.png` | Confusion matrix for XGBoost on test set |
| `model_comparison_validation.csv` | Full metrics table for validation set |
| `model_comparison_test.csv` | Full metrics table for test set |
