"""Train the discharge LSTM and station-wide flood-risk classifier."""
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import tensorflow as tf
from sklearn.ensemble import RandomForestClassifier

from flood.ml import HORIZON, MEDIUM_AT, WINDOW, feats

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
MODEL_DIR = BASE_DIR / "ml_models"


def build_training_data(stations):
    history, future_rain, targets, thresholds = [], [], [], {}
    risk_features = []
    risk_labels = []

    for station in stations:
        path = DATA_DIR / f"{station['slug']}.csv"
        if not path.is_file():
            raise FileNotFoundError(f"Missing {path}. Run `python download_data.py` first.")
        df = pd.read_csv(path).dropna(subset=["rain", "discharge"]).sort_values("date")
        if len(df) <= WINDOW + HORIZON:
            raise ValueError(f"{path} needs more than {WINDOW + HORIZON} valid rows.")

        threshold = float(df["discharge"].quantile(0.95))
        if threshold <= 0:
            raise ValueError(f"Invalid flood threshold for {station['name']}: {threshold}")
        thresholds[station["name"]] = threshold

        rain = df["rain"].to_numpy(dtype=np.float32)
        discharge = df["discharge"].to_numpy(dtype=np.float32)
        for end in range(WINDOW - 1, len(df) - HORIZON):
            start = end - WINDOW + 1
            future_end = end + HORIZON + 1
            rain_window = rain[start:end + 1]
            discharge_window = np.clip(discharge[start:end + 1] / threshold, 0, 5)
            future = rain[end + 1:future_end]
            future_discharge = discharge[end + 1:future_end]

            history.append(np.column_stack((rain_window / 50, discharge_window)))
            future_rain.append(future / 50)
            targets.append(np.clip(future_discharge[-1] / threshold, 0, 5) / 5)
            risk_features.append((rain_window, discharge_window, future))
            peak_ratio = float(future_discharge.max() / threshold)
            risk_labels.append(2 if peak_ratio >= 1.0 else 1 if peak_ratio >= MEDIUM_AT else 0)

    return (
        np.asarray(history, dtype=np.float32),
        np.asarray(future_rain, dtype=np.float32),
        np.asarray(targets, dtype=np.float32),
        risk_features,
        np.asarray(risk_labels, dtype=np.int64),
        thresholds,
    )


def train():
    tf.keras.utils.set_random_seed(42)
    stations = json.loads((BASE_DIR / "stations.json").read_text(encoding="utf-8"))
    history, future, targets, risk_data, labels, thresholds = build_training_data(stations)

    history_input = tf.keras.Input(shape=(WINDOW, 2), name="history")
    future_input = tf.keras.Input(shape=(HORIZON,), name="future_rain")
    encoded_history = tf.keras.layers.LSTM(32)(history_input)
    encoded_future = tf.keras.layers.Dense(8, activation="relu")(future_input)
    combined = tf.keras.layers.Concatenate()([encoded_history, encoded_future])
    combined = tf.keras.layers.Dense(32, activation="relu")(combined)
    discharge_model = tf.keras.Model([history_input, future_input], tf.keras.layers.Dense(1)(combined))
    discharge_model.compile(optimizer="adam", loss="mse")
    discharge_model.fit(
        [history, future],
        targets,
        epochs=8,
        batch_size=512,
        validation_split=0.1,
        callbacks=[tf.keras.callbacks.EarlyStopping(patience=2, restore_best_weights=True)],
        verbose=2,
    )

    predicted_ratio = discharge_model.predict([history, future], batch_size=1024, verbose=0).reshape(-1) * 5
    rain_windows = np.asarray([item[0] for item in risk_data])
    discharge_windows = np.asarray([item[1] for item in risk_data])
    future_windows = np.asarray([item[2] for item in risk_data])
    classifier_features = feats(rain_windows, discharge_windows, predicted_ratio, future_windows)
    classifier = RandomForestClassifier(
        n_estimators=100,
        class_weight="balanced",
        min_samples_leaf=2,
        n_jobs=-1,
        random_state=42,
    )
    classifier.fit(classifier_features, labels)

    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    discharge_model.save(MODEL_DIR / "lstm.keras")
    joblib.dump(classifier, MODEL_DIR / "rf.joblib", compress=3)
    (MODEL_DIR / "thresholds.json").write_text(
        json.dumps(thresholds, indent=2) + "\n", encoding="utf-8"
    )
    print(f"Trained using {len(targets):,} daily windows across {len(stations)} stations.")
    for name, threshold in thresholds.items():
        print(f"  {name}: flood threshold {threshold:,.2f} m3/s")
    print(f"Saved models and thresholds in {MODEL_DIR}")


if __name__ == "__main__":
    train()
