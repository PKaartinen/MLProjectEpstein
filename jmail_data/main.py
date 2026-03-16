import pandas as pd
import numpy as np
from sklearn.model_selection import GroupShuffleSplit
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.preprocessing import StandardScaler
from sklearn.decomposition import PCA
from sklearn.ensemble import RandomForestClassifier


# 1. Load the data
df = pd.read_csv('jmail_complete_20260303_215831.csv')

# 2. Drop Target Leaks and useless identifiers
cols_to_drop = ['unredactCount', 'avatar_color', 'doc_id']
df = df.drop(columns=[col for col in cols_to_drop if col in df.columns])

# 3. Handle Missing Values
df['subject'] = df['subject'].fillna('')
df['preview'] = df['preview'].fillna('')
df['latest_sender_name'] = df['latest_sender_name'].fillna('Unknown')
df['latest_sender_email'] = df['latest_sender_email'].fillna('Unknown')

# 4. Target Variable formatting
df['isRedacted'] = df['isRedacted'].astype(int)

# 5. Date Feature Engineering
# Convert 'Aug 13, 2019' style dates to datetime objects
df['parsed_date'] = pd.to_datetime(df['formatted_date'], errors='coerce')
df['year'] = df['parsed_date'].dt.year.fillna(-1).astype(int)
df['month'] = df['parsed_date'].dt.month.fillna(-1).astype(int)
df['day_of_week'] = df['parsed_date'].dt.dayofweek.fillna(-1).astype(int)
df = df.drop(columns=['formatted_date', 'parsed_date'])

# 6. Meta-Text Features (Lengths)
df['subject_length'] = df['subject'].apply(len)
df['preview_length'] = df['preview'].apply(len)
# Combine text for easier TF-IDF later
df['combined_text'] = df['subject'] + " " + df['preview']

# 7. One-Hot Encode Categorical Metadata
df = pd.get_dummies(df, columns=['email_drop_id'], dummy_na=True, drop_first=True)

# 8. THE CRUCIAL SPLIT (Grouped by thread to prevent data leakage)
splitter = GroupShuffleSplit(n_splits=1, test_size=0.2, random_state=42)

# We use firstMessageId as the group to keep threads together
train_idx, test_idx = next(splitter.split(df, groups=df['firstMessageId']))

train_df = df.iloc[train_idx].copy()
test_df = df.iloc[test_idx].copy()

print(f"Training set size: {len(train_df)}")
print(f"Testing set size: {len(test_df)}")
print(f"Redaction rate in train: {train_df['isRedacted'].mean():.2%}")
print(f"Redaction rate in test: {test_df['isRedacted'].mean():.2%}")

# Now you are perfectly set up to run your TF-IDF Vectorizer ONLY on the train_df!

# ==========================================
# NEW INTEGRATION: TF-IDF & FEATURE PIPELINE
# ==========================================

# 9. TF-IDF Text Extraction
# Limiting to top 500 features to avoid the curse of dimensionality
tfidf = TfidfVectorizer(max_features=500, stop_words='english')
X_train_text = tfidf.fit_transform(train_df['combined_text']).toarray()
X_test_text = tfidf.transform(test_df['combined_text']).toarray()

text_feature_names = tfidf.get_feature_names_out()

# 10. Combine Metadata and Text Features
# Select only numerical columns for metadata
meta_cols = [c for c in train_df.columns if c not in [
    'subject', 'preview', 'latest_sender_name', 'latest_sender_email', 
    'firstMessageId', 'combined_text', 'isRedacted'
]]

X_train_meta = train_df[meta_cols].values
X_test_meta = test_df[meta_cols].values

# Scale metadata to fix the PCA 80% variance trap!
scaler = StandardScaler()
X_train_meta_scaled = scaler.fit_transform(X_train_meta)
X_test_meta_scaled = scaler.transform(X_test_meta)

# Horizontally stack metadata and TF-IDF text features
X_train_full = np.hstack((X_train_meta_scaled, X_train_text))
X_test_full = np.hstack((X_test_meta_scaled, X_test_text))
all_feature_names = list(meta_cols) + list(text_feature_names)

# 11. Feature Selection 1: Correlation Analysis (Basic Check)
# Create a dataframe of just the training features and target
train_features_df = pd.DataFrame(X_train_full, columns=all_feature_names)
train_features_df['TARGET_isRedacted'] = y_train.values

# Get top 10 features most linearly correlated with redaction
correlations = train_features_df.corr()['TARGET_isRedacted'].sort_values(key=abs, ascending=False)
print("\n--- TOP 10 LINEAR CORRELATIONS WITH REDACTION ---")
print(correlations[1:11]) # Skip index 0 which is the target itself

# 12. Feature Selection 2: Feature Importance Ranking
# Train a quick baseline Random Forest to see what the model actually looks at

rf_baseline = RandomForestClassifier(n_estimators=100, class_weight='balanced', random_state=42)
rf_baseline.fit(X_train_full, y_train)

importances = pd.Series(rf_baseline.feature_importances_, index=all_feature_names)
print("\n--- TOP 10 RANDOM FOREST FEATURE IMPORTANCES ---")
print(importances.sort_values(ascending=False).head(10))

# 13. Feature Selection 3: PCA for Dimensionality Reduction
# Now that we've scaled the data, PCA will work properly. 
# We keep enough components to explain 90% of the variance.

pca = PCA(n_components=0.90, random_state=42)
X_train_pca = pca.fit_transform(X_train_full)
X_test_pca = pca.transform(X_test_full)

print("\n--- PCA DIMENSIONALITY REDUCTION ---")
print(f"Original Feature Count: {X_train_full.shape[1]}")
print(f"Reduced PCA Component Count: {X_train_pca.shape[1]}")