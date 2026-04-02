"""
HealDeal — ML Cost Prediction Module
Uses Random Forest Regressor to predict procedure costs based on hospital features.
"""
import pandas as pd
import numpy as np
from pathlib import Path
import pickle, os

from sklearn.ensemble import RandomForestRegressor, GradientBoostingRegressor
from sklearn.preprocessing import LabelEncoder, StandardScaler
from sklearn.model_selection import train_test_split, cross_val_score
from sklearn.metrics import mean_absolute_error, r2_score
import warnings
warnings.filterwarnings("ignore")

MODEL_PATH = Path(__file__).parent.parent / "models" / "cost_model.pkl"
ENCODER_PATH = Path(__file__).parent.parent / "models" / "encoders.pkl"

FEATURES = ["bed_count", "avg_rating", "num_reviews", "sentiment_score",
            "city_enc", "primary_specialty_enc", "tier_enc"]

def prepare_features(df: pd.DataFrame, encoders=None, fit=False):
    """Encode categorical columns and return feature matrix."""
    dff = df.copy()
    cat_cols = ["city", "primary_specialty", "tier"]
    new_encoders = {}

    for col in cat_cols:
        enc_key = f"{col}_enc"
        if fit:
            le = LabelEncoder()
            dff[enc_key] = le.fit_transform(dff[col].astype(str).fillna("Unknown"))
            new_encoders[col] = le
        else:
            le = encoders[col]
            dff[enc_key] = dff[col].astype(str).fillna("Unknown").apply(
                lambda x: le.transform([x])[0] if x in le.classes_ else -1
            )

    X = dff[FEATURES].fillna(0).values
    y = dff["avg_cost_for_procedure"].values if "avg_cost_for_procedure" in dff.columns else None
    return X, y, (new_encoders if fit else encoders)


def train(data_path: str = None):
    """Train and persist cost prediction model."""
    if data_path is None:
        data_path = Path(__file__).parent.parent / "data" / "hospitals.csv"
    df = pd.read_csv(data_path)

    X, y, encoders = prepare_features(df, fit=True)
    X_tr, X_te, y_tr, y_te = train_test_split(X, y, test_size=0.2, random_state=42)

    model = GradientBoostingRegressor(n_estimators=200, max_depth=5,
                                      learning_rate=0.08, random_state=42)
    model.fit(X_tr, y_tr)

    y_pred = model.predict(X_te)
    mae  = mean_absolute_error(y_te, y_pred)
    r2   = r2_score(y_te, y_pred)
    cv_scores = cross_val_score(model, X, y, cv=5, scoring="r2")

    print(f"✅ Model trained | MAE: ₹{mae:,.0f} | R²: {r2:.4f} | CV R²: {cv_scores.mean():.4f} ± {cv_scores.std():.4f}")

    os.makedirs(MODEL_PATH.parent, exist_ok=True)
    with open(MODEL_PATH, "wb") as f:
        pickle.dump(model, f)
    with open(ENCODER_PATH, "wb") as f:
        pickle.dump(encoders, f)

    return model, encoders, {"mae": mae, "r2": r2, "cv_r2_mean": cv_scores.mean(),
                              "cv_r2_std": cv_scores.std()}


def load_model():
    """Load persisted model and encoders."""
    if not MODEL_PATH.exists():
        train()
    with open(MODEL_PATH, "rb") as f:
        model = pickle.load(f)
    with open(ENCODER_PATH, "rb") as f:
        encoders = pickle.load(f)
    return model, encoders


def predict_cost(df: pd.DataFrame) -> np.ndarray:
    """Predict procedure cost for a dataframe of hospitals."""
    model, encoders = load_model()
    X, _, _ = prepare_features(df, encoders=encoders, fit=False)
    return model.predict(X)


def get_feature_importance() -> pd.DataFrame:
    """Return feature importances from trained model."""
    model, _ = load_model()
    if hasattr(model, "feature_importances_"):
        fi = pd.DataFrame({"feature": FEATURES, "importance": model.feature_importances_})
        return fi.sort_values("importance", ascending=False)
    return pd.DataFrame()


if __name__ == "__main__":
    model, encoders, metrics = train()
    print("\nFeature Importances:")
    print(get_feature_importance().to_string(index=False))
