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
st.caption("12-month monthly forecast with five ML models and chronological 80:20 validation.")


# Workbook layout: C=description, E=measurement point, F=unit, H=date, K=value.
def read_vibration_file(uploaded_file, sheet_name):
    uploaded_file.seek(0)
    raw_df = pd.read_excel(uploaded_file, sheet_name=sheet_name, header=None, skiprows=2)
    if raw_df.shape[1] < 11:
        raise ValueError("Expected vibration data in Excel columns C, E, F, H and K.")

    df = pd.DataFrame({
        "Description": raw_df.iloc[:, 2],
        "Measurement Point": raw_df.iloc[:, 4],
        "Unit": raw_df.iloc[:, 5],
        "Raw Date": raw_df.iloc[:, 7],
        "Vibration": pd.to_numeric(raw_df.iloc[:, 10], errors="coerce")
    })

    raw_date = df["Raw Date"]
    sap_date = pd.to_datetime(
        pd.to_numeric(raw_date, errors="coerce").astype("Int64").astype(str),
        format="%Y%m%d", errors="coerce"
    )
    normal_date = pd.to_datetime(raw_date, errors="coerce", dayfirst=True)
    df["Date"] = sap_date.fillna(normal_date)

    df = df[
        df["Description"].astype(str).str.contains(r"Vib\.", case=False, na=False)
        & df["Measurement Point"].notna()
        & df["Unit"].astype(str).str.strip().isin(["mm/s", "µm", "um"])
        & df["Date"].notna()
        & df["Vibration"].notna()
    ].copy()

    df["Measurement Point"] = (
        df["Measurement Point"].astype(str).str.strip().str.strip('"')
    )
    df["Unit"] = df["Unit"].astype(str).str.strip().replace({"um": "µm"})
    return df.sort_values("Date")


def build_features(series):
    """All predictors use current or earlier history only."""
    x = pd.DataFrame(index=series.index)
    for lag in (1, 2, 3, 6, 12):
        x[f"lag_{lag}"] = series.shift(lag)
    x["rolling_mean_3"] = series.shift(1).rolling(3).mean()
    x["rolling_mean_6"] = series.shift(1).rolling(6).mean()
    x["rolling_std_3"] = series.shift(1).rolling(3).std()
    x["month_sin"] = np.sin(2 * np.pi * series.index.month / 12)
    x["month_cos"] = np.cos(2 * np.pi * series.index.month / 12)
    x["trend"] = np.arange(len(series))
    return x


def get_models():
    return {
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


def recursive_forecast(model, history, periods=12):
    """Predict 12 future monthly averages; each prediction feeds the next month."""
    values = history.astype(float).copy()
    future_dates = pd.date_range(
        values.index[-1] + pd.offsets.MonthBegin(1),
        periods=periods, freq="MS"
    )
    predictions = []

    for date in future_dates:
        row = {
            "lag_1": values.iloc[-1],
            "lag_2": values.iloc[-2],
            "lag_3": values.iloc[-3],
            "lag_6": values.iloc[-6],
            "lag_12": values.iloc[-12],
            "rolling_mean_3": values.iloc[-3:].mean(),
            "rolling_mean_6": values.iloc[-6:].mean(),
            "rolling_std_3": values.iloc[-3:].std(),
            "month_sin": np.sin(2 * np.pi * date.month / 12),
            "month_cos": np.cos(2 * np.pi * date.month / 12),
            "trend": len(values)
        }
        next_value = max(0.0, float(model.predict(pd.DataFrame([row]))[0]))
        predictions.append(next_value)
        values.loc[date] = next_value

    return pd.DataFrame({
        "Month": future_dates.strftime("%b-%Y"),
        "Forecast Vibration": np.round(predictions, 3)
    })


def evaluate_and_forecast(selected_data):
    # Convert irregular inspection readings to one monthly average per month.
    monthly = (
        selected_data.set_index("Date")["Vibration"]
        .sort_index().resample("MS").mean()
    )
    if monthly.notna().sum() < 18:
        return None, None, None, "At least 18 months containing actual readings are recommended."

    # Fill months without inspection readings for a continuous monthly time series.
    monthly = monthly.interpolate(method="time", limit_direction="both")
    X = build_features(monthly)
    valid = X.notna().all(axis=1)
    X, y = X.loc[valid], monthly.loc[valid]

    if len(X) < 15:
        return None, None, None, "Insufficient usable monthly observations after lag creation."

    split = int(len(X) * 0.80)
    if split < 8 or len(X) - split < 3:
        return None, None, None, "Insufficient observations for a meaningful chronological 80:20 split."

    X_train, X_test = X.iloc[:split], X.iloc[split:]
    y_train, y_test = y.iloc[:split], y.iloc[split:]
    models = get_models()
    results, test_predictions = [], {}

    for name, model in models.items():
        try:
            model.fit(X_train, y_train)
            pred = np.maximum(model.predict(X_test), 0)
            actual = y_test.to_numpy()
            mae = mean_absolute_error(actual, pred)
            rmse = np.sqrt(mean_squared_error(actual, pred))
            smape = np.mean(
                200 * np.abs(actual - pred) /
                np.maximum(np.abs(actual) + np.abs(pred), 1e-8)
            )
            r2 = r2_score(actual, pred) if len(actual) > 1 else np.nan

            results.append({
                "Model": name,
                "MAE": round(mae, 3),
                "RMSE": round(rmse, 3),
                "sMAPE (%)": round(smape, 2),
                "Model Accuracy Score (%)": round(max(0, 100 - smape / 2), 2),
                "R²": round(r2, 3)
            })
            test_predictions[name] = pred
        except Exception as exc:
            st.warning(f"{name} could not be evaluated: {exc}")

    if not results:
        return None, None, None, "All models failed. Check the selected measurement data."

    # Select the model with the lowest held-out test MAE.
    best_result = min(results, key=lambda item: item["MAE"])
    best_name = best_result["Model"]
    best_model = get_models()[best_name]
    best_model.fit(X, y)

    # Generate the next 12 monthly values recursively.
    forecast = recursive_forecast(best_model, monthly, periods=12)
    forecast.insert(0, "Forecast Month No.", range(1, 13))

    test_comparison = pd.DataFrame({
        "Month": y_test.index.strftime("%b-%Y"),
        "Actual": y_test.to_numpy().round(3),
        "Predicted": np.round(test_predictions[best_name], 3)
    })

    summary = {
        "Best Model": best_name,
        "Training Months": len(X_train),
        "Testing Months": len(X_test),
        "Train/Test Split": "80% / 20%",
        "Test MAE": best_result["MAE"],
        "Test RMSE": best_result["RMSE"],
        "Model Accuracy Score (%)": best_result["Model Accuracy Score (%)"],
        "R²": best_result["R²"]
    }
    return (
        pd.DataFrame(results).sort_values("MAE"),
        test_comparison,
        (forecast, summary),
        None
    )


# --------------------------- STREAMLIT APP ---------------------------

uploaded = st.file_uploader("Upload ID Fan vibration Excel workbook", type=["xlsx"])
if uploaded:
    try:
        excel = pd.ExcelFile(uploaded)
        sheet_name = st.selectbox("Select worksheet", excel.sheet_names)
        data = read_vibration_file(uploaded, sheet_name)

        if data.empty:
            st.error("No valid vibration readings found. Check the worksheet and column layout.")
            st.stop()

        st.success(
            f"Loaded {len(data):,} readings across "
            f"{data['Date'].nunique()} inspection dates."
        )
        st.caption(
            "Excel mapping: C = description, E = measurement point, "
            "F = unit, H = date, K = vibration value."
        )

        measurement_point = st.selectbox(
            "Select measurement point", sorted(data["Measurement Point"].unique())
        )
        units = sorted(data.loc[
            data["Measurement Point"] == measurement_point, "Unit"
        ].unique())
        unit = st.selectbox("Select vibration unit", units)

        selected = data[
            (data["Measurement Point"] == measurement_point) &
            (data["Unit"] == unit)
        ].sort_values("Date")

        st.subheader(f"Historical monthly vibration – {measurement_point} ({unit})")
        history = selected.set_index("Date")["Vibration"].resample("MS").mean()
        st.line_chart(history)

        if st.button("Generate next 12-month forecast", type="primary"):
            metrics, comparison, output, error = evaluate_and_forecast(selected)

            if error:
                st.warning(error)
            else:
                forecast, summary = output

                st.subheader("Five-model performance – chronological 80:20 split")
                st.dataframe(metrics, use_container_width=True, hide_index=True)

                st.subheader("Best model and validation performance")
                c1, c2, c3, c4 = st.columns(4)
                c1.metric("Best model", summary["Best Model"])
                c2.metric("Accuracy score", f"{summary['Model Accuracy Score (%)']}%")
                c3.metric("Test MAE", f"{summary['Test MAE']} {unit}")
                c4.metric("Test RMSE", f"{summary['Test RMSE']} {unit}")
                st.caption(
                    f"Training observations: {summary['Training Months']} months | "
                    f"Testing observations: {summary['Testing Months']} months | "
                    f"Split: {summary['Train/Test Split']} | R²: {summary['R²']}"
                )

                st.subheader("📅 Month-wise vibration forecast – next 12 months")
                st.dataframe(forecast, use_container_width=True, hide_index=True)
                st.line_chart(forecast.set_index("Month")[["Forecast Vibration"]])

                st.subheader("Actual vs predicted – 20% test period")
                st.line_chart(comparison.set_index("Month"))

                st.download_button(
                    "Download 12-month forecast CSV",
                    forecast.to_csv(index=False).encode("utf-8"),
                    "ID_Fan_12_Month_Vibration_Forecast.csv",
                    "text/csv"
                )
                st.download_button(
                    "Download model performance CSV",
                    metrics.to_csv(index=False).encode("utf-8"),
                    "ID_Fan_Model_Performance.csv",
                    "text/csv"
                )

                st.info(
                    "The forecast is for monthly average vibration, not maximum instantaneous "
                    "vibration. Missing months are time-interpolated. The 12-month forecast is "
                    "recursive, so uncertainty generally increases further into the forecast horizon. "
                    "The displayed accuracy is an sMAPE-derived comparison score, not conventional "
                    "classification accuracy. Apply approved vibration alarm/trip limits separately."
                )

    except Exception as exc:
        st.error(f"Unable to process workbook: {exc}")
else:
    st.info("Upload the vibration workbook to start the analysis.")
