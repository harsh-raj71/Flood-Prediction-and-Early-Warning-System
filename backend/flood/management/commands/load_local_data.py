import json
from pathlib import Path

import pandas as pd
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from flood.ml import HORIZON, MODEL_DIR, VERSION, WINDOW, predict
from flood.models import Prediction, Reading, Station


class Command(BaseCommand):
    help = "Load the bundled historical CSVs into the local database and create demo forecasts."

    def handle(self, *args, **options):
        stations_path = Path(settings.BASE_DIR) / "stations.json"
        thresholds_path = MODEL_DIR / "thresholds.json"
        if not stations_path.is_file() or not thresholds_path.is_file():
            raise CommandError("Run `python train.py` first to create station model thresholds.")

        stations = json.loads(stations_path.read_text(encoding="utf-8"))
        thresholds = json.loads(thresholds_path.read_text(encoding="utf-8"))

        for item in stations:
            csv_path = Path(settings.BASE_DIR) / "data" / f"{item['slug']}.csv"
            if not csv_path.is_file():
                raise CommandError(f"Missing bundled data file: {csv_path}")

            threshold = thresholds[item["name"]]
            station, _ = Station.objects.update_or_create(
                name=item["name"],
                defaults={
                    "river": item["river"],
                    "lat": item["lat"],
                    "lon": item["lon"],
                    "danger_level": threshold,
                },
            )
            frame = pd.read_csv(csv_path, parse_dates=["date"]).dropna(
                subset=["rain", "discharge"]
            )
            readings = [
                Reading(
                    station=station,
                    date=row.date.date(),
                    rainfall=float(row.rain),
                    discharge=float(row.discharge),
                )
                for row in frame.itertuples(index=False)
            ]
            Reading.objects.bulk_create(readings, batch_size=1000, ignore_conflicts=True)

            if len(frame) < WINDOW + HORIZON:
                raise CommandError(f"Not enough historical rows in {csv_path}")
            issue_index = len(frame) - HORIZON - 1
            window = frame.iloc[issue_index - WINDOW + 1:issue_index + 1]
            future = frame.iloc[issue_index + 1:issue_index + HORIZON + 1]
            predicted_discharge, risk, probability = predict(
                window["rain"].tolist(),
                window["discharge"].tolist(),
                threshold,
                future["rain"].tolist(),
            )
            forecast_date = future.iloc[-1]["date"].date()
            Prediction.objects.get_or_create(
                station=station,
                forecast_time=forecast_date,
                model_version=VERSION,
                defaults={
                    "predicted_discharge": predicted_discharge,
                    "risk_level": risk,
                    "probability": probability,
                    "forecast_rain_mm": float(future["rain"].sum()),
                },
            )
            self.stdout.write(
                f"Loaded {station.name}: {len(readings):,} readings; "
                f"demo forecast for {forecast_date} ({risk})."
            )
