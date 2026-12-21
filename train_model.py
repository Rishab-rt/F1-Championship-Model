from altair import Key
import requests
import pandas as pd
from xgboost import XGBRegressor
from sklearn.model_selection import train_test_split
from sklearn.metrics import mean_absolute_error
import joblib 
import logging

#weather
def get_historical_weather(lat, lon, date_str, cache={}):
    key = (round(float(lat),2), round(float(lon),2), date_str)
    
    if key in cache:
        return cache[key]

    if lat == "0" and lon == "0":
        tz = "UTC"
    else:
        tz = "auto"

    url = "https://archive-api.open-meteo.com/v1/archive"

    params = {
        "latitude": lat,
        "longitude": lon,
        "start_date": date_str,
        "end_date": date_str,
        "daily": "precipitation_sum,temperature_2m_max",
        "timezone": tz
    }

    try:
        req = requests.get(url, params=params, timeout=10)
        req.raise_for_status()
        data = req.json()

        rain = data["daily"]["precipitation_sum"][0] or 0.0
        temp = data["daily"]["temperature_2m_max"][0] or 20.0

    except requests.exceptions.RequestException as e:
        logging.error(f"Request failed: {e}")
        rain, temp = 0.0, 20.0


    
    
