import io
import numpy as np
import pandas as pd
import streamlit as st

from sklearn.linear_model import Ridge
from sklearn.ensemble import (
    RandomForestRegressor, ExtraTreesRegressor,
    GradientBoostingRegressor, HistGradientBoostingRegressor
)
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score


st.set_page_config(page_title="ID Fan Vibration Forecast", page_icon="📈", layout="wide")
st.title("📈 ID Fan Vibration Forecasting")
st.caption("Five-model comparison using chronological 80:20 train-test split.")

# The supplied workbook has two title rows and no conventional column headers.
# Relevant Excel columns: C=description, E=measurement point, F=unit,
# H=measurement date, K=measured vibration value.
def read_vibration_file(uploaded_file, sheet_name):
    uploaded_file.seek(0)
    df = pd.read_excel(uploaded_file, sheet_name=sheet_name, header=None, skiprows=2)
    if df.shape[1] < 11:
        raise ValueError("The selected sheet does not contain the expected Excel columns.")

    data = pd.DataFrame({
        "Description": df.iloc[:, 2],
        "Measurement Point": df.iloc[:, 4],
        "Unit": df.iloc[:, 5],
        "Date_Raw": df.iloc[:, 7],
        "Vibration": pd.to_numeric(df.iloc[:, 10], errors="coerce")
    })

    # Convert SAP date format YYYYMMDD; also accept Excel/date-formatted cells.
    raw = data["Date_Raw"]
    sap_dates = pd.to_datetime(raw.astype("Int64").astype(str), format="%Y%m%d", errors="coerce")
    normal_dates = pd.to_datetime(raw, errors="coerce", dayfirst=True)
    data["Date"] = sap_dates.fillna(normal_dates)

    data = data[
        data["Description"].astype(str).str.contains(r"Vib\.", case=False, na=False)
        & data["Measurement Point"].notna()
        & data["Unit"].isin(["mm/s", "µm", "um"])
        & data["Date"].notna()
        & data["Vibration"].notna()
    ].copy()

    data["Measurement Point"] = data["Measurement Point"].astype(str).str.strip().str.strip('"')
    data["Unit"] = data["Unit"].replace({"um": "µm"})
    data = data.sort_values("Date")
    return data


def build_features(series):
    """Features for predicting each reading from earlier readings only."""
    x = pd.DataFrame(index=series.index)
    for lag in (1, 2, 3):
        x[f"lag_{lag}"] = series.shift(lag)
    x["rolling_mean_3"] = series.shift(1).rolling(3).mean()
    x["rolling_std_3"] = series.shift(1).rolling(3).std()
    x["month_sin"] = np.sin(2 * np.pi * series.index.month / 12)
    x["month_cos"] = np.cos(2 * np.pi * series.index.month / 12)
    x["elapsed_days"] = (series.index - series.index[0]).days
    return x


def evaluate_and_forecast(selected_data):
    # One value per measurement date; duplicate entries are averaged.
    series = selected_data.groupby("Date")["Vibration"].mean().sort_index()
    series.index = pd.DatetimeIndex(series.index)

    if len(series) < 15:
        return None, None, None, "At least 15 dated readings are recommended."

    X = build_features(series)
    valid = X.notna().all(axis=1)
    X, y = X.loc[valid], series.loc[valid]

    if len(X) < 12:
        return None, None, None, "Not enough usable readings after creating lag features."

    split = int(len(X) * 0.80)
    if split < 5 or len(X) - split < 2:
        return None, None, None, "Not enough readings for an 80:20 train-test split."

    X_train, X_test = X.iloc[:split], X.iloc[split:]
    y_train, y_test = y.iloc[:split], y.iloc[split:]

    models = {
        "Ridge Regression": Ridge(alpha=1.0),
        "Random Forest": RandomForestRegressor(
            n_estimators=200, max_depth=5, min_samples_leaf=2,
            random_state=42, n_jobs=-1
        ),
        "Extra Trees": ExtraTreesRegressor(
            n_estimators=200, max_depth=5, min_samples_leaf=2,
            random_state=42, n_jobs=-1
        ),
        "Gradient Boosting": GradientBoostingRegressor(
            n_estimators=150, learning_rate=0.05, max_depth=2,
            loss="huber", random_state=42
        ),
        "Hist Gradient Boosting": HistGradientBoostingRegressor(
            max_iter=150, learning_rate=0.05, max_leaf_nodes=10,
            l2_regularization=1.0, random_state=42
        )
    }

    results, test_predictions = [], {}
    for name, model in models.items():
        model.fit(X_train, y_train)
        pred = np.maximum(model.predict(X_test), 0)
        mae = mean_absolute_error(y_test, pred)
        rmse = np.sqrt(mean_squared_error(y_test, pred))
        denominator = np.abs(y_test.to_numpy()) + np.abs(pred)
        smape = np.mean(200 * np.abs(y_test.to_numpy() - pred) /
                        np.maximum(denominator, 1e-8))
        r2 = r2_score(y_test, pred) if len(y_test) > 1 else np.nan

        results.append({
            "Model": name,
            "MAE": round(mae, 3),
            "RMSE": round(rmse, 3),
            "sMAPE (%)": round(smape, 2),
            "sMAPE Score (%)": round(max(0, 100 - smape / 2), 2),
            "R²": round(r2, 3)
        })
        test_predictions[name] = pred

    # Select lowest test MAE, then refit that model on all available observations.
    best_result = min(results, key=lambda row: row["MAE"])
    best_model = models[best_result["Model"]]
    best_model.fit(X, y)

    # Forecast the next measurement, using the median historical measurement interval.
    gaps = series.index.to_series().diff().dt.days.dropna()
    next_date = series.index[-1] + pd.Timedelta(days=max(1, round(gaps.median())))
    future_values = {
        "lag_1": series.iloc[-1],
        "lag_2": series.iloc[-2],
        "lag_3": series.iloc[-3],
        "rolling_mean_3": series.iloc[-3:].mean(),
        "rolling_std_3": series.iloc[-3:].std(),
        "month_sin": np.sin(2 * np.pi * next_date.month / 12),
        "month_cos": np.cos(2 * np.pi * next_date.month / 12),
        "elapsed_days": (next_date - series.index[0]).days
    }
    future_X = pd.DataFrame([future_values], columns=X.columns)
    forecast_value = max(0, float(best_model.predict(future_X)[0]))

    comparison = pd.DataFrame({
        "Date": y_test.index,
        "Actual": y_test.to_numpy(),
        "Predicted": test_predictions[best_result["Model"]]
    }).set_index("Date")

    forecast = {
        "Best Model": best_result["Model"],
        "Next Measurement Date (estimated)": next_date.strftime("%d-%m-%Y"),
        "Forecast Vibration": round(forecast_value, 3),
        "Unit": selected_data["Unit"].iloc[0],
        "Test MAE": best_result["MAE"],
        "Test RMSE": best_result["RMSE"],
        "sMAPE Score (%)": best_result["sMAPE Score (%)"]
    }
    return pd.DataFrame(results).sort_values("MAE"), comparison, forecast, None


uploaded = st.file_uploader("Upload ID Fan vibration Excel workbook", type=["xlsx"])
if uploaded:
    try:
        excel = pd.ExcelFile(uploaded)
        sheet = st.selectbox("Select worksheet", excel.sheet_names)
        data = read_vibration_file(uploaded, sheet)

        if data.empty:
            st.error("No valid vibration readings found. Check the worksheet and Excel column layout.")
            st.stop()

        st.success(f"Loaded {len(data):,} vibration readings from {data['Date'].nunique()} measurement dates.")
        st.caption("Workbook mapping used: C = description, E = measurement point, F = unit, H = date, K = vibration value.")

        point_options = sorted(data["Measurement Point"].unique())
        selected_point = st.selectbox("Select measurement point", point_options)
        unit_options = sorted(data.loc[data["Measurement Point"] == selected_point, "Unit"].unique())
        selected_unit = st.selectbox("Select vibration unit", unit_options)

        selected_data = data[
            (data["Measurement Point"] == selected_point) &
            (data["Unit"] == selected_unit)
        ].sort_values("Date")

        st.subheader(f"Historical vibration readings – {selected_point} ({selected_unit})")
        st.line_chart(selected_data.groupby("Date")["Vibration"].mean())

        if st.button("Run 5-model forecast", type="primary"):
            metrics, comparison, forecast, error = evaluate_and_forecast(selected_data)
            if error:
                st.warning(error)
            else:
                st.subheader("Model performance – chronological 80:20 split")
                st.dataframe(metrics, use_container_width=True, hide_index=True)

                st.subheader("Best model forecast")
                c1, c2, c3 = st.columns(3)
                c1.metric("Selected model", forecast["Best Model"])
                c2.metric("Forecast vibration", f"{forecast['Forecast Vibration']} {selected_unit}")
                c3.metric("Estimated next reading", forecast["Next Measurement Date (estimated)"])

                st.write({
                    "Test MAE": forecast["Test MAE"],
                    "Test RMSE": forecast["Test RMSE"],
                    "sMAPE-based score": f"{forecast['sMAPE Score (%)']}%"
                })

                st.subheader("Actual vs predicted – test dataset")
                st.line_chart(comparison)

                st.caption(
                    "The displayed sMAPE Score is a comparative error-derived score, not conventional "
                    "classification accuracy. MAE and RMSE are in the selected vibration unit; lower "
                    "values indicate better predictions. Test predictions use actual preceding readings "
                    "(one-step-ahead evaluation). The next value is a forecast, not an alarm limit."
                )

                csv = metrics.to_csv(index=False).encode("utf-8")
                st.download_button("Download model comparison (CSV)", csv,
                                   "vibration_model_comparison.csv", "text/csv")

    except Exception as exc:
        st.error(f"Unable to process workbook: {exc}")
else:
    st.info("Upload the vibration workbook to start the analysis.")
