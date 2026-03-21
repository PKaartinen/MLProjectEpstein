"""
Redaction Prediction Pipeline
==============================
Predicts whether an email thread is redacted using only features
that meaningfully relate to EMAIL CONTENT and METADATA — not to which batch
it was released in.

Feature Decisions (documented explicitly):
  KEPT:
    - subject + preview text  → TF-IDF (what was said, not whether it was hidden)
    - count                   → thread length; longer threads may contain more sensitive info
    - attachments             → presence of attachments
    - latest_is_from_epstein  → whether Epstein sent the last message (sender role signal)
    - year, month, dayofweek  → temporal context from formatted_date; redaction policy
                                may have evolved over time — this is a legitimate feature
    - subject_length          → proxy for how much was written
    - preview_length          → proxy for how much preview content survived

  DROPPED (with justification):
    - doc_id / firstMessageId → identifiers only; firstMessageId used for grouping
    - avatar_color            → UI artifact, randomly assigned
    - starCount               → POST-HOC: community engagement after publication;
                                reflects redaction, does not predict it
    - unredactCount           → DIRECT LEAK: only exists because the email is already
                                known to be redacted — completely circular
    - latest_sender_name      → mostly "Unknown" or partial; very low signal
    - email_drop_id           → CONFOUND: the three batches have redaction rates of
                                96.6%, 1.3%, and 0.3% respectively. Knowing the batch
                                almost entirely determines the label. This is NOT a
                                content-based feature — it encodes which dataset release
                                the email came from, not anything about its content.
                                A model using this would be learning "which batch?"
                                rather than "what makes content get redacted?"
    - sender_domain           → CONFOUND: 'unknown' domain (98.5% redacted) maps almost
                                perfectly to the 'original' batch because those sender
                                emails are themselves redacted. This is a proxy for
                                email_drop_id, not an independent signal.

Split: 70% train / 15% validation / 15% test, grouped by firstMessageId (no thread leakage)
Models: Logistic Regression, Random Forest, XGBoost, Stacking Ensemble
"""

import json
import os
import re
import warnings
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use('Agg')  # non-interactive backend
import matplotlib.pyplot as plt

from sklearn.model_selection import GroupShuffleSplit, StratifiedKFold, cross_val_score
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.preprocessing import StandardScaler, OneHotEncoder
from sklearn.compose import ColumnTransformer
from sklearn.pipeline import Pipeline
from sklearn.linear_model import LogisticRegression
from sklearn.ensemble import RandomForestClassifier, StackingClassifier
from sklearn.metrics import (
    classification_report, roc_auc_score, roc_curve,
    precision_recall_curve, average_precision_score,
    confusion_matrix, ConfusionMatrixDisplay
)
from xgboost import XGBClassifier

warnings.filterwarnings("ignore", category=RuntimeWarning)

# ──────────────────────────────────────────────────────────────────────────────
# 0. Paths
# ──────────────────────────────────────────────────────────────────────────────
BASE_DIR   = os.path.dirname(os.path.abspath(__file__))
DATA_PATH  = os.path.join(BASE_DIR, "..", "jmail_data",
                          "jmail_complete_final_20260217_200321.json")
RESULT_DIR = os.path.join(BASE_DIR, "results")
os.makedirs(RESULT_DIR, exist_ok=True)

# ──────────────────────────────────────────────────────────────────────────────
# 1. Load Data
# ──────────────────────────────────────────────────────────────────────────────
print("=" * 60)
print(" STEP 1: LOADING DATA")
print("=" * 60)

with open(DATA_PATH, "r", encoding="utf-8") as f:
    raw = json.load(f)

df = pd.DataFrame(raw)
print(f"Loaded {len(df):,} threads | Columns: {list(df.columns)}")
print(f"Target distribution:\n{df['isRedacted'].value_counts()}")

# ──────────────────────────────────────────────────────────────────────────────
# 2. Clean Text  (remove redaction artefacts from text fields themselves)
# ──────────────────────────────────────────────────────────────────────────────
def clean_text(text):
    """Strip block characters and redaction placeholders from raw text."""
    if pd.isna(text) or not isinstance(text, str):
        return ""
    text = re.sub(r"█+", " ", text)                             # block chars
    text = re.sub(r"Privileged\s*[-–]\s*Redacted", " ", text, flags=re.I)
    text = re.sub(r"\bRedacted\b", " ", text, flags=re.I)       # word "Redacted"
    text = re.sub(r"\s+", " ", text).strip()
    return text

df["subject_clean"]  = df["subject"].apply(clean_text)
df["preview_clean"]  = df["preview"].apply(clean_text)
df["combined_text"]  = df["subject_clean"] + " " + df["preview_clean"]

# ──────────────────────────────────────────────────────────────────────────────
# 3. Feature Engineering (ONLY leak-free features)
# ──────────────────────────────────────────────────────────────────────────────
print("\n" + "=" * 60)
print(" STEP 2: FEATURE ENGINEERING")
print("=" * 60)

# Temporal
df["parsed_date"]  = pd.to_datetime(df["formatted_date"], errors="coerce")
df["year"]         = df["parsed_date"].dt.year.fillna(0).astype(int)
df["month"]        = df["parsed_date"].dt.month.fillna(0).astype(int)
df["dayofweek"]    = df["parsed_date"].dt.dayofweek.fillna(0).astype(int)

# Text length proxies
df["subject_length"] = df["subject_clean"].apply(len)
df["preview_length"] = df["preview_clean"].apply(len)

# Boolean → int
df["is_from_epstein"] = df["latest_is_from_epstein"].astype(int)

# Target
y = df["isRedacted"].astype(int)

# ──────────────────────────────────────────────────────────────────────────────
# Feature columns we will use
# ──────────────────────────────────────────────────────────────────────────────
TEXT_COL  = "combined_text"

NUMERIC_COLS = [
    "count",           # thread length (message count)
    "attachments",     # number of attachments
    "year",            # temporal
    "month",
    "dayofweek",
    "subject_length",  # how much was written in subject
    "preview_length",  # how much preview text survived
    "is_from_epstein", # boolean: was Epstein the last sender?
]

CATEGORICAL_COLS = []  # email_drop_id and sender_domain dropped — see header docstring

# Fill any remaining NaN in numeric cols
df[NUMERIC_COLS] = df[NUMERIC_COLS].fillna(0)

print(f"Text feature  : {TEXT_COL}")
print(f"Numeric feats : {NUMERIC_COLS}")
print(f"Categorical   : none (email_drop_id and sender_domain removed — see below)")
print(f"\nKEY DROPS (with reasons):")
print("  starCount      -> POST-HOC: community engagement reflects redaction, doesn't predict it")
print("  unredactCount  -> DIRECT LEAK: only exists if email already known to be redacted")
print("  avatar_color   -> UI artifact, randomly assigned")
print("  latest_sender_name -> mostly Unknown/redacted, very low signal")
print("  doc_id / firstMessageId -> identifiers only (firstMessageId used for grouping)")
print("  email_drop_id  -> CONFOUND: 3 batches have redaction rates 96.6%, 1.3%, 0.3%.")
print("                    Model learns 'which batch?' not 'what makes content get redacted?'")
print("  sender_domain  -> CONFOUND: 'unknown' domain (98.5% redacted) is a proxy for the")
print("                    'original' batch (sender emails are also redacted in that batch)")

# ──────────────────────────────────────────────────────────────────────────────
# 4. Grouped Train / Val / Test Split  (70 / 15 / 15)
# ──────────────────────────────────────────────────────────────────────────────
print("\n" + "=" * 60)
print(" STEP 3: GROUPED TRAIN / VAL / TEST SPLIT  (70/15/15)")
print("=" * 60)
print("Grouping by firstMessageId → all messages in a thread go to the same split")

groups = df["firstMessageId"]

# First split: 70% train, 30% temp
gss1 = GroupShuffleSplit(n_splits=1, test_size=0.30, random_state=42)
train_idx, temp_idx = next(gss1.split(df, y, groups=groups))

df_train = df.iloc[train_idx].copy()
df_temp  = df.iloc[temp_idx].copy()
y_train  = y.iloc[train_idx]
y_temp   = y.iloc[temp_idx]

# Second split: 50% of temp → val (15% overall), 50% → test (15% overall)
gss2 = GroupShuffleSplit(n_splits=1, test_size=0.50, random_state=42)
val_idx, test_idx = next(gss2.split(df_temp, y_temp, groups=df_temp["firstMessageId"]))

df_val  = df_temp.iloc[val_idx].copy()
df_test = df_temp.iloc[test_idx].copy()
y_val   = y_temp.iloc[val_idx]
y_test  = y_temp.iloc[test_idx]

print(f"Train : {len(df_train):>5,} ({len(df_train)/len(df)*100:.1f}%)  "
      f"| redaction rate: {y_train.mean()*100:.1f}%")
print(f"Val   : {len(df_val):>5,} ({len(df_val)/len(df)*100:.1f}%)  "
      f"| redaction rate: {y_val.mean()*100:.1f}%")
print(f"Test  : {len(df_test):>5,} ({len(df_test)/len(df)*100:.1f}%)  "
      f"| redaction rate: {y_test.mean()*100:.1f}%")

# Verify no thread overlap between splits
train_threads = set(df_train["firstMessageId"])
val_threads   = set(df_val["firstMessageId"])
test_threads  = set(df_test["firstMessageId"])
assert len(train_threads & val_threads) == 0,  "LEAK: train-val overlap!"
assert len(train_threads & test_threads) == 0, "LEAK: train-test overlap!"
assert len(val_threads   & test_threads) == 0, "LEAK: val-test overlap!"
print("✅ No thread overlap between splits (no data leakage)")

# ──────────────────────────────────────────────────────────────────────────────
# 5. Build Preprocessor (fit ONLY on train)
# ──────────────────────────────────────────────────────────────────────────────
preprocessor = ColumnTransformer(
    transformers=[
        ("text", TfidfVectorizer(
            max_features=1000,
            ngram_range=(1, 2),
            min_df=3,
            sublinear_tf=True,
            stop_words="english"
        ), TEXT_COL),
        ("num", StandardScaler(), NUMERIC_COLS),
        # No categorical transformer: email_drop_id and sender_domain dropped (see docstring)
    ],
    remainder="drop",
    sparse_threshold=0
)

X_train = preprocessor.fit_transform(df_train)
X_val   = preprocessor.transform(df_val)
X_test  = preprocessor.transform(df_test)

print(f"\nFeature matrix shape — train: {X_train.shape}, val: {X_val.shape}, test: {X_test.shape}")

# ──────────────────────────────────────────────────────────────────────────────
# 6. Feature Importance (Random Forest on train, before any hyperparameter tuning)
# ──────────────────────────────────────────────────────────────────────────────
print("\n" + "=" * 60)
print(" STEP 4: FEATURE IMPORTANCE ANALYSIS (train set only)")
print("=" * 60)

feature_names = preprocessor.get_feature_names_out()

rf_probe = RandomForestClassifier(n_estimators=100, class_weight="balanced",
                                   random_state=42, n_jobs=-1)
rf_probe.fit(X_train, y_train)
importances = pd.Series(rf_probe.feature_importances_, index=feature_names)
top10 = importances.sort_values(ascending=False).head(10)
print("\nTop 10 feature importances:")
print(top10.to_string())

# Save importance plot
fig, ax = plt.subplots(figsize=(9, 5))
top10.sort_values().plot(kind="barh", ax=ax, color="#4C72B0")
ax.set_title("Top 10 Feature Importances (Random Forest probe, train set)")
ax.set_xlabel("Importance")
plt.tight_layout()
plt.savefig(os.path.join(RESULT_DIR, "feature_importances.png"), dpi=150)
plt.close()

# Correlation (linear) with target
train_df_for_corr = pd.DataFrame(X_train, columns=feature_names)
train_df_for_corr["TARGET"] = y_train.values
corrs = train_df_for_corr.corr()["TARGET"].drop("TARGET").abs().sort_values(ascending=False)
print("\nTop 10 linear |correlations| with target:")
print(corrs.head(10).to_string())

# ──────────────────────────────────────────────────────────────────────────────
# 7. Define and train all models
# ──────────────────────────────────────────────────────────────────────────────
print("\n" + "=" * 60)
print(" STEP 5: MODEL TRAINING & VALIDATION SET EVALUATION")
print("=" * 60)

models = {
    "Logistic Regression": LogisticRegression(
        max_iter=2000,
        class_weight="balanced",
        C=1.0,
        solver="lbfgs",
        random_state=42
    ),
    "Random Forest": RandomForestClassifier(
        n_estimators=200,
        class_weight="balanced",
        max_depth=None,
        min_samples_leaf=2,
        random_state=42,
        n_jobs=-1
    ),
    "XGBoost": XGBClassifier(
        n_estimators=200,
        max_depth=6,
        learning_rate=0.1,
        subsample=0.8,
        colsample_bytree=0.8,
        scale_pos_weight=(y_train == 0).sum() / (y_train == 1).sum(),
        use_label_encoder=False,
        eval_metric="logloss",
        random_state=42,
        verbosity=0
    ),
}

# Stacking ensemble: LR + RF + XGB → LR meta-learner
stacking = StackingClassifier(
    estimators=[
        ("lr",  LogisticRegression(max_iter=2000, class_weight="balanced", random_state=42)),
        ("rf",  RandomForestClassifier(n_estimators=200, class_weight="balanced",
                                        random_state=42, n_jobs=-1)),
        ("xgb", XGBClassifier(n_estimators=200, max_depth=6, learning_rate=0.1,
                               subsample=0.8, colsample_bytree=0.8,
                               scale_pos_weight=(y_train == 0).sum() / (y_train == 1).sum(),
                               use_label_encoder=False, eval_metric="logloss",
                               random_state=42, verbosity=0)),
    ],
    final_estimator=LogisticRegression(max_iter=2000, random_state=42),
    cv=5,
    n_jobs=-1
)
models["Stacking Ensemble"] = stacking

val_results = {}

for name, model in models.items():
    print(f"\n{'─'*50}")
    print(f"  Training: {name}")
    model.fit(X_train, y_train)

    y_pred_val  = model.predict(X_val)
    y_proba_val = model.predict_proba(X_val)[:, 1]

    roc_auc = roc_auc_score(y_val, y_proba_val)
    pr_auc  = average_precision_score(y_val, y_proba_val)
    report  = classification_report(y_val, y_pred_val, output_dict=True)

    val_results[name] = {
        "model":      model,
        "y_proba":    y_proba_val,
        "roc_auc":    roc_auc,
        "pr_auc":     pr_auc,
        "f1_macro":   report["macro avg"]["f1-score"],
        "f1_redacted":report["1"]["f1-score"],
        "precision_redacted": report["1"]["precision"],
        "recall_redacted":    report["1"]["recall"],
        "accuracy":   report["accuracy"],
    }

    print(f"  ROC-AUC : {roc_auc:.4f}")
    print(f"  PR-AUC  : {pr_auc:.4f}")
    print(f"  Macro F1: {report['macro avg']['f1-score']:.4f}")
    print(f"  Redacted class — P: {report['1']['precision']:.3f}  "
          f"R: {report['1']['recall']:.3f}  F1: {report['1']['f1-score']:.3f}")

# ──────────────────────────────────────────────────────────────────────────────
# 8. Model Comparison Table (validation set)
# ──────────────────────────────────────────────────────────────────────────────
print("\n" + "=" * 60)
print(" STEP 6: MODEL COMPARISON (Validation Set)")
print("=" * 60)

comparison = pd.DataFrame({
    name: {
        "ROC-AUC":             f"{r['roc_auc']:.4f}",
        "PR-AUC":              f"{r['pr_auc']:.4f}",
        "Macro F1":            f"{r['f1_macro']:.4f}",
        "F1 (Redacted)":       f"{r['f1_redacted']:.4f}",
        "Precision (Redacted)":f"{r['precision_redacted']:.4f}",
        "Recall (Redacted)":   f"{r['recall_redacted']:.4f}",
        "Accuracy":            f"{r['accuracy']:.4f}",
    }
    for name, r in val_results.items()
}).T

print(comparison.to_string())
comparison.to_csv(os.path.join(RESULT_DIR, "model_comparison_validation.csv"))

# ──────────────────────────────────────────────────────────────────────────────
# 9. ROC Curves (validation set)
# ──────────────────────────────────────────────────────────────────────────────
fig, ax = plt.subplots(figsize=(8, 6))
colors = ["#4C72B0", "#55A868", "#C44E52", "#8172B2"]
for (name, r), color in zip(val_results.items(), colors):
    fpr, tpr, _ = roc_curve(y_val, r["y_proba"])
    ax.plot(fpr, tpr, label=f"{name} (AUC={r['roc_auc']:.3f})", color=color, lw=2)
ax.plot([0, 1], [0, 1], "k--", lw=1, label="Random Chance")
ax.set_xlabel("False Positive Rate")
ax.set_ylabel("True Positive Rate")
ax.set_title("ROC Curves — Validation Set")
ax.legend(loc="lower right")
plt.tight_layout()
plt.savefig(os.path.join(RESULT_DIR, "roc_curves_validation.png"), dpi=150)
plt.close()
print("\n✅ Saved ROC curves → results/roc_curves_validation.png")

# ──────────────────────────────────────────────────────────────────────────────
# 10. Pick best model by validation ROC-AUC → evaluate on TEST SET (final)
# ──────────────────────────────────────────────────────────────────────────────
print("\n" + "=" * 60)
print(" STEP 7: FINAL EVALUATION ON HELD-OUT TEST SET")
print("=" * 60)

best_name = max(val_results, key=lambda n: val_results[n]["roc_auc"])
best_model = val_results[best_name]["model"]
print(f"Best model (by val ROC-AUC): {best_name}")

y_pred_test  = best_model.predict(X_test)
y_proba_test = best_model.predict_proba(X_test)[:, 1]

test_roc_auc = roc_auc_score(y_test, y_proba_test)
test_pr_auc  = average_precision_score(y_test, y_proba_test)

print(f"\n--- {best_name} on TEST SET ---")
print(classification_report(y_test, y_pred_test,
                             target_names=["Not Redacted", "Redacted"]))
print(f"ROC-AUC : {test_roc_auc:.4f}")
print(f"PR-AUC  : {test_pr_auc:.4f}")

# ALL models on test set for completeness
print("\n--- All models on TEST SET ---")
test_results_rows = []
for name, r in val_results.items():
    model = r["model"]
    yp   = model.predict(X_test)
    ypr  = model.predict_proba(X_test)[:, 1]
    rep  = classification_report(yp, y_test, output_dict=True)
    roc  = roc_auc_score(y_test, ypr)
    pr   = average_precision_score(y_test, ypr)
    test_results_rows.append({
        "Model":               name,
        "ROC-AUC":             roc,
        "PR-AUC":              pr,
        "Macro F1":            rep["macro avg"]["f1-score"],
        "F1 (Redacted)":       rep.get("1", rep.get("Redacted", {})).get("f1-score", float("nan")),
        "Accuracy":            rep["accuracy"],
    })

test_comparison = pd.DataFrame(test_results_rows).set_index("Model")
print(test_comparison.round(4).to_string())
test_comparison.to_csv(os.path.join(RESULT_DIR, "model_comparison_test.csv"))

# ──────────────────────────────────────────────────────────────────────────────
# 11. Confusion Matrix for best model on test
# ──────────────────────────────────────────────────────────────────────────────
cm = confusion_matrix(y_test, y_pred_test)
disp = ConfusionMatrixDisplay(cm, display_labels=["Not Redacted", "Redacted"])
fig, ax = plt.subplots(figsize=(5, 4))
disp.plot(ax=ax, cmap="Blues", colorbar=False)
ax.set_title(f"Confusion Matrix — {best_name} (Test Set)")
plt.tight_layout()
plt.savefig(os.path.join(RESULT_DIR, "confusion_matrix_best_model.png"), dpi=150)
plt.close()
print(f"\n✅ Saved confusion matrix → results/confusion_matrix_best_model.png")

# ──────────────────────────────────────────────────────────────────────────────
# 12. ROC Curves on test set (all models)
# ──────────────────────────────────────────────────────────────────────────────
fig, ax = plt.subplots(figsize=(8, 6))
for (name, r), color in zip(val_results.items(), colors):
    model = r["model"]
    ypr   = model.predict_proba(X_test)[:, 1]
    fpr, tpr, _ = roc_curve(y_test, ypr)
    roc = roc_auc_score(y_test, ypr)
    ax.plot(fpr, tpr, label=f"{name} (AUC={roc:.3f})", color=color, lw=2)
ax.plot([0, 1], [0, 1], "k--", lw=1, label="Random Chance")
ax.set_xlabel("False Positive Rate")
ax.set_ylabel("True Positive Rate")
ax.set_title("ROC Curves — Final Test Set")
ax.legend(loc="lower right")
plt.tight_layout()
plt.savefig(os.path.join(RESULT_DIR, "roc_curves_test.png"), dpi=150)
plt.close()
print("✅ Saved test ROC curves → results/roc_curves_test.png")

print("\n" + "=" * 60)
print(" PIPELINE COMPLETE")
print("=" * 60)
print(f"Results saved to: {RESULT_DIR}")
