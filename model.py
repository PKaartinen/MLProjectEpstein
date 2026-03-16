import json
import pandas as pd
import numpy as np
import re
import os

from sklearn.model_selection import GroupShuffleSplit, GroupKFold, cross_val_score
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.preprocessing import OneHotEncoder, StandardScaler
from sklearn.compose import ColumnTransformer
from sklearn.pipeline import Pipeline
from sklearn.linear_model import LogisticRegression
from sklearn.ensemble import RandomForestClassifier
from sklearn.decomposition import PCA
from sklearn.metrics import classification_report, roc_auc_score, roc_curve
import matplotlib.pyplot as plt

# -----------------------------
# 1. Load Data
# -----------------------------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
file_path = os.path.join(BASE_DIR, "jmail_complete_20260303_215831.json")

with open(file_path, "r", encoding="utf-8") as f:
    data = json.load(f)
    
df = pd.DataFrame(data)

# -----------------------------
# 2. Basic Cleaning
# -----------------------------
def clean_text(text):
    if pd.isna(text):
        return ""
    text = re.sub(r"█+", "", text)  # remove block characters
    text = re.sub(r"Privileged - Redacted", "", text, flags=re.IGNORECASE)
    text = re.sub(r"Redacted", "", text, flags=re.IGNORECASE)
    return text.strip()

df["subject_clean"] = df["subject"].apply(clean_text)
df["preview_clean"] = df["preview"].apply(clean_text)
df["full_text"] = df["subject_clean"] + " " + df["preview_clean"]

# -----------------------------
# 3. Metadata Feature Engineering
# -----------------------------
df["formatted_date"] = pd.to_datetime(df["formatted_date"], errors="coerce")
df["year"] = df["formatted_date"].dt.year
df["month"] = df["formatted_date"].dt.month
df["dayofweek"] = df["formatted_date"].dt.dayofweek

df["sender_domain"] = df["latest_sender_email"].astype(str).str.extract(r"@(.+)", expand=False)
df["sender_domain"] = df["sender_domain"].fillna("unknown")

df["char_length"] = df["full_text"].apply(len)
df["word_count"] = df["full_text"].apply(lambda x: len(x.split()))

y = df["isRedacted"].astype(int)

# -----------------------------
# 4. Define Features (LEAK-FREE)
# -----------------------------
text_feature = "full_text"

numeric_features = [
    "attachments",
    "count",
    "starCount",
    "year",
    "month",
    "dayofweek",
    "char_length",
    "word_count"
]

categorical_features = [
    "latest_is_from_epstein",
    "email_drop_id",
    "sender_domain"
]

df[numeric_features] = df[numeric_features].fillna(0)
df["firstMessageId"] = df["firstMessageId"].fillna(df["doc_id"]) 

# -----------------------------
# 5. Grouped Train/Test Split
# -----------------------------
gss = GroupShuffleSplit(n_splits=1, test_size=0.2, random_state=42)
train_idx, test_idx = next(gss.split(df, y, groups=df['firstMessageId']))

X_train, X_test = df.iloc[train_idx], df.iloc[test_idx]
y_train, y_test = y.iloc[train_idx], y.iloc[test_idx]

# exploratory analysis 
# feature per feature 
# TODO

# -----------------------------
# 6. Preprocessing
# -----------------------------
preprocessor = ColumnTransformer(
    transformers=[
        ("text", TfidfVectorizer(max_features=1000, ngram_range=(1, 2), min_df=5), text_feature),
        ("num", StandardScaler(), numeric_features),
        ("cat", OneHotEncoder(handle_unknown="ignore"), categorical_features),
    ],
    sparse_threshold=0 # Forces output to be a dense array so we can read feature names easily
)

# Fit preprocessor strictly on training data
X_train_transformed = preprocessor.fit_transform(X_train)
feature_names = preprocessor.get_feature_names_out()

# -----------------------------
# 7. INTERPRETABILITY: Correlation & Feature Importance
# -----------------------------
print("========================================")
print(" FEATURE ANALYSIS (PRE-PCA) ")
print("========================================")

# Correlation
train_features_df = pd.DataFrame(X_train_transformed, columns=feature_names)
train_features_df['TARGET'] = y_train.values
correlations = train_features_df.corr()['TARGET'].sort_values(key=abs, ascending=False)

print("\n--- TOP 10 LINEAR CORRELATIONS ---")
#TODO
# do correlation analyisi: correlation heatmap
print(correlations[1:11]) 

# Random Forest Importance
rf = RandomForestClassifier(n_estimators=100, class_weight='balanced', random_state=42, n_jobs=-1)
rf.fit(X_train_transformed, y_train)
importances = pd.Series(rf.feature_importances_, index=feature_names)

print("\n--- TOP 10 RANDOM FOREST IMPORTANCES ---")
print(importances.sort_values(ascending=False).head(10))

#PCA plots: 2d and 3d visualization

# -----------------------------
# 8. BUILD FINAL ML PIPELINE (with PCA)
# -----------------------------
print("\n========================================")
print(" TRAINING PIPELINE & EVALUATION ")
print("========================================")


# We encapsulate everything into one clean pipeline
pipeline = Pipeline(
    steps=[
        ("preprocessor", preprocessor),
        ("pca", PCA(n_components=0.90, random_state=42)), # Compresses features keeping 90% variance
        ("classifier", LogisticRegression(max_iter=1000, class_weight="balanced"))
    ]
)

# Train the full pipeline
pipeline.fit(X_train, y_train)

# -----------------------------
# 9. Evaluation
# -----------------------------
y_pred = pipeline.predict(X_test)
y_proba = pipeline.predict_proba(X_test)[:, 1]

print("Classification Report:\n")
print(classification_report(y_test, y_pred))

roc_auc = roc_auc_score(y_test, y_proba)
print(f"ROC-AUC Score: {roc_auc:.4f}")


# if you want to use cross validation to pick hyperparameters do it before you evaluate
# -----------------------------
# 10. Cross-Validation
# -----------------------------
# Uses GroupKFold so CV doesn't leak threads either!
gkf = GroupKFold(n_splits=5)
cv_scores = cross_val_score(pipeline, df, y, cv=gkf, groups=df['firstMessageId'], scoring="f1")

print("\nCross-validated F1 scores:", np.round(cv_scores, 4))
print(f"Mean CV F1: {np.mean(cv_scores):.4f}")

# -----------------------------
# 11. Plot ROC Curve
# -----------------------------



fpr, tpr, thresholds = roc_curve(y_test, y_proba)
plt.figure(figsize=(8, 6))
plt.plot(fpr, tpr, label=f'Logistic Regression (AUC = {roc_auc:.2f})')
plt.plot([0, 1], [0, 1], 'k--', label='Random Chance')
plt.xlabel("False Positive Rate")
plt.ylabel("True Positive Rate")
plt.title("ROC Curve: Predicting Email Redaction")
plt.legend()
plt.show()
print("Done!")