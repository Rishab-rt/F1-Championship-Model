import requests
import numpy as np
import time
import logging
from datetime import date as date_type, datetime
from extensions import db
from models import Driver, Result
from data import *
import json
from pathlib import Path
from sqlalchemy import insert, update

def get_driver_form(driver_id, current_race_index):
    completed_races = [
        race for race in races[:current_race_index]
        if "Sprint" not in race
    ]

    results = Result.query.filter(
        Result.driver_id == driver_id,
        Result.race_name.in_(completed_races),
        Result.position > 0,
        Result.status == "CLASSIFIED"
    ).all()

    results.sort(
        key=lambda r: completed_races.index(r.race_name),
        reverse=True
    )

    recent_results = results[:3]

    return np.mean([r.position for r in recent_results]) if recent_results else 10.0

def recalculate_all_points():
    points = {
        driver_id: 0
        for (driver_id,) in db.session.query(Driver.id).all()
    }

    results = db.session.query(
        Result.driver_id,
        Result.race_name,
        Result.position
    ).all()

    for driver_id, race_name, position in results:

        if "Sprint" in race_name:
            scale = [8, 7, 6, 5, 4, 3, 2, 1]
        else:
            scale = [25, 18, 15, 12, 10, 8, 6, 4, 2, 1]

        if 1 <= position <= len(scale):
            points[driver_id] += scale[position - 1]

    updates = [
        {"id": driver_id, "points": total}
        for driver_id, total in points.items()
    ]

    if updates:
        db.session.execute(update(Driver), updates)

    db.session.commit()

def get_medal_index(index):
    if index == 1: 
        return "1 🥇"
    elif index == 2: 
        return "2 🥈"
    elif index == 3: 
        return "3 🥉"
    return str(index)

def get_circuit_chaos(circuit_id):
    deltas = []
    for year in [2023, 2024, 2025]:
        try:
            r = requests.get(f"https://api.jolpi.ca/ergast/f1/{year}/circuits/{circuit_id}/results.json", timeout=5).json()
            races = r["MRData"]["RaceTable"]["Races"]
            for race in races:
                for result in race["Results"]:
                    try:
                        grid = int(result["grid"])
                        pos = int(result["position"])
                        if grid > 0: 
                            deltas.append(abs(grid - pos))
                    except (ValueError, KeyError):
                        continue
        except Exception:
            continue
    if deltas:
        return round(np.mean(deltas),2)
    else:
        return 2.0
    
def get_race_weather(lat, lon, race_date_str):
    try:
        race_date = datetime.strptime(race_date_str, "%Y-%m-%d").date()
        if race_date < date_type.today():
            url = "https://archive-api.open-meteo.com/v1/archive"
        else:
            url = "https://api.open-meteo.com/v1/forecast"

        if (lat == "0" and lon == "0"):
            tz = "UTC"
        else:
            tz = "auto"

        params = {
            "latitude": lat, "longitude": lon, "start_date": race_date_str, 
            "end_date": race_date_str, "daily": "precipitation_sum,temperature_2m_max", "timezone": tz
        }
        
        r = requests.get(url, params=params, timeout=10)
        r.raise_for_status()
        data = r.json()
        rain = data["daily"]["precipitation_sum"][0] or 0.0
        temp = data["daily"]["temperature_2m_max"][0] or 20.0
        return rain, temp
        
    except Exception as e:
        logging.error(f"Weather fetch error: {e}")
        return 0.0, 20.0

def get_quali_grid(race_name):
    circuit_id = race_to_circuit_id.get(race_name)
    race_date = race_dates.get(race_name)

    if not circuit_id or not race_date: 
        return None
    year = race_date[:4]
    
    try:
        search_circuit = circuit_id.capitalize()
        meetings = requests.get("https://api.openf1.org/v1/meetings", params={"year": year, "circuit_short_name": search_circuit}, timeout=10).json()
        
        if isinstance(meetings, dict) and 'detail' in meetings: 
            return None
        if not meetings: 
            return None
            
        meeting_key = meetings[0]["meeting_key"]
        if "Sprint" in race_name:
            target_session = "Sprint Qualifying"
        else:
            target_session = "Qualifying"

        sessions = requests.get("https://api.openf1.org/v1/sessions", params={"meeting_key": meeting_key, "session_name": target_session}, timeout=10).json()
        if isinstance(sessions, dict) and 'detail' in sessions: 
            return None
        if not sessions: 
            return None
            
        quali_session_key = sessions[0]["session_key"]

        positions_r = requests.get("https://api.openf1.org/v1/position", params={"session_key": quali_session_key}, timeout=10).json()
        if not positions_r or not isinstance(positions_r, list): 
            return None

        latest = {}
        for entry in positions_r:
            num = entry["driver_number"]
            latest[num] = entry["position"]

        grid = {}
        for driver_num, pos in latest.items():
            name = driver_number_to_name.get(driver_num)
            if name: grid[name] = pos

        if grid:
            return grid
        else:
            return None
        
    except Exception:
        return None

def get_meeting_key(session_key):
    r = requests.get(f"https://api.openf1.org/v1/sessions?session_key={session_key}", timeout=10).json()
    return r[0]["meeting_key"]

def get_cached_results(session_key, force_refresh=False):
    cache_dir = Path(__file__).parent / "cache" / "race_results"
    cache_dir.mkdir(parents=True, exist_ok=True)

    cache_file = cache_dir / f"{session_key}.json"

    if cache_file.exists() and not force_refresh:
        try:
            with open(cache_file, "r") as f:
                results = json.load(f)

            if isinstance(results, list) and results:
                print(f"Loaded {session_key} from cache")
                return results

        except (OSError, ValueError):
            pass

    time.sleep(0.5)

    response = requests.get(
        "https://api.openf1.org/v1/session_result",
        params={"session_key": session_key},
        timeout=15
    )

    response.raise_for_status()
    results = response.json()

    if isinstance(results, list) and results:
        with open(cache_file, "w") as f:
            json.dump(results, f)

    return results

def sync_results(force_refresh=False):
    print("Fetching official race results...")
    drivers_by_name = dict(
        db.session.query(Driver.name, Driver.id).all()
        )
    
    all_results = []
    synced_races = []

    for race_name in races:
        session_key = race_session_keys.get(race_name)
        if not session_key:
            continue
        try:
            results = get_cached_results(session_key, force_refresh)
            new_results = []
            for entry in results:
                name = driver_number_to_name.get(
                    entry["driver_number"]
                )
                position = entry.get("position") or 0

                if entry.get("dsq"):
                    status = "DSQ"
                    position = 0
                elif entry.get("dns"):
                    status = "DNS"
                    position = 0
                elif entry.get("dnf"):
                    status = "DNF"
                    position = 0
                elif position == 0:
                    status = "UNKNOWN"
                else:
                    status = "CLASSIFIED"

                driver_id = drivers_by_name.get(name)

                if not driver_id:
                    raise ValueError(
                        f"Unknown driver number: {entry['driver_number']}"
                    )
                
                new_results.append({
                    "driver_id": driver_id,
                    "race_name": race_name,
                    "position": int(position),
                    "status": status,
                    "source": "api"
                })
                

            if not new_results:
                continue

            all_results.extend(new_results)
            synced_races.append(race_name)  

            print(f"Successfully synced {race_name}")

        except Exception as e:
            db.session.rollback()
            print(f"Failed to sync {race_name}: {e}")

    try:
        if synced_races:
            Result.query.filter(
                Result.race_name.in_(synced_races)
                ).delete(synchronize_session=False)
            
            db.session.execute(insert(Result),all_results)
        recalculate_all_points()
    except Exception:
        db.session.rollback()
        raise


    print("Local standings synchronized!")