import json
from datetime import datetime, timedelta, date, time as dt_time

from django.conf import settings
from django.core.cache import cache
from django.http import JsonResponse, HttpResponseNotAllowed
from django.views.decorators.csrf import csrf_exempt
from django.utils.timezone import make_aware, is_naive, localdate
from django.utils import timezone

from django.db.models import Avg, Max, Min
from django.db.models.functions import TruncDate, TruncHour

from .models import WeatherReading


def fmt(value):
    """
    Format float values to 2 decimal places.
    Leave non-floats (None, int, etc.) as-is.
    """
    if isinstance(value, float):
        return float(f"{value:.2f}")
    return value


def parse_timestamp(ts_str: str):
    """
    Parse timestamp string into a timezone-aware datetime.
    Accepts ISO8601 like '2025-11-23T19:10:00+05:45'
    or '2025-11-23 19:10:00'.
    """
    if not ts_str:
        raise ValueError("Empty timestamp")

    # Try ISO8601 with offset
    try:
        dt = datetime.fromisoformat(ts_str)
    except ValueError:
        # Fallback to 'YYYY-mm-dd HH:MM:SS'
        dt = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")

    # If datetime is naive, make it timezone-aware using project TZ
    if is_naive(dt):
        dt = make_aware(dt, timezone=None)  # uses settings.TIME_ZONE

    return dt


def _day_range(d: date):
    """
    Return aware datetimes for the start and end of a given date.
    """
    start = datetime.combine(d, dt_time.min)
    end = datetime.combine(d, dt_time.max)
    if settings.USE_TZ:
        if is_naive(start):
            start = make_aware(start)
        if is_naive(end):
            end = make_aware(end)
    return start, end


def _month_range(year: int, month: int):
    """
    Return aware datetimes for the start of month and start of next month.
    We will use [start, next_start) as the range.
    """
    first_day = date(year, month, 1)
    if month == 12:
        next_first = date(year + 1, 1, 1)
    else:
        next_first = date(year, month + 1, 1)

    start = datetime.combine(first_day, dt_time.min)
    next_start = datetime.combine(next_first, dt_time.min)

    if settings.USE_TZ:
        if is_naive(start):
            start = make_aware(start)
        if is_naive(next_start):
            next_start = make_aware(next_start)

    return start, next_start


@csrf_exempt
def weather_api(request):
    """
    POST /api/weather/
    GET  /api/weather/
    """
    if request.method == "POST":
        return handle_post(request)
    elif request.method == "GET":
        return handle_get(request)
    else:
        return HttpResponseNotAllowed(["GET", "POST"])


def handle_post(request):
    # Read and parse JSON body
    try:
        body = request.body.decode("utf-8")
        data = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    timestamp_str = data.get("timestamp")
    if not timestamp_str:
        return JsonResponse({"error": "timestamp is required"}, status=400)

    # Parse timestamp
    try:
        ts = parse_timestamp(timestamp_str)
    except Exception as e:
        return JsonResponse({"error": f"Invalid timestamp: {e}"}, status=400)

    # Optional sensor values; default to 0 if missing
    temperature = float(data.get("temperature", 0.0))
    humidity = float(data.get("humidity", 0.0))
    barometric_pressure = float(data.get("barometric_pressure", 0.0))
    rain = float(data.get("rain", 0.0))
    light = float(data.get("light", 0.0))

    reading = WeatherReading.objects.create(
        ts=ts,
        temperature=temperature,
        humidity=humidity,
        barometric_pressure=barometric_pressure,
        rain=rain,
        light=light,
    )

    return JsonResponse(
        {
            "message": "Weather data stored successfully",
            "id": reading.id,
        },
        status=201,
    )


def handle_get(request):
    """
    Basic listing endpoint:
      - GET /api/weather/                 -> latest 500 readings (newest first)
      - GET /api/weather/?limit=100       -> latest 100 readings (newest first)
      - GET /api/weather/?start=YYYY-mm-dd HH:MM:SS&end=...
            -> readings in that range (oldest first)
    """
    start_str = request.GET.get("start")
    end_str = request.GET.get("end")
    limit_str = request.GET.get("limit")

    # Default limit
    try:
        limit = int(limit_str) if limit_str is not None else 500
    except ValueError:
        limit = 500
    if limit <= 0 or limit > 5000:
        limit = 500

    qs = WeatherReading.objects.all()

    # Filter by date/time if provided
    if start_str:
        try:
            start_dt = parse_timestamp(start_str)
            qs = qs.filter(ts__gte=start_dt)
        except Exception:
            return JsonResponse({"error": "Invalid start datetime"}, status=400)

    if end_str:
        try:
            end_dt = parse_timestamp(end_str)
            qs = qs.filter(ts__lte=end_dt)
        except Exception:
            return JsonResponse({"error": "Invalid end datetime"}, status=400)

    # Decide sort order:
    # - if a range is specified (start/end), return ascending (oldest → newest)
    # - otherwise, treat it as "latest N" and return descending (newest → oldest)
    if start_str or end_str:
        qs = qs.order_by("ts")   # ascending, for time range
    else:
        qs = qs.order_by("-ts")  # descending, for latest N

    qs = qs[:limit]

    # Serialize to JSON-friendly format
    data = []
    for r in qs:
        data.append(
            {
                "id": r.id,
                "timestamp": r.ts.isoformat(),
                "temperature": fmt(r.temperature),
                "humidity": fmt(r.humidity),
                "barometric_pressure": fmt(r.barometric_pressure),
                "rain": fmt(r.rain),
                "light": fmt(r.light),
                "created_at": r.created_at.isoformat(),
            }
        )

    return JsonResponse(data, safe=False)



def _daily_aggregates(qs):
    """
    Helper: returns list of daily {date, temperature{avg,min,max}, ...}
    with floats formatted to 2 decimal places.
    """
    daily_qs = (
        qs.annotate(day=TruncDate("ts"))
        .values("day")
        .annotate(
            temperature_avg=Avg("temperature"),
            temperature_min=Min("temperature"),
            temperature_max=Max("temperature"),
            humidity_avg=Avg("humidity"),
            humidity_min=Min("humidity"),
            humidity_max=Max("humidity"),
            pressure_avg=Avg("barometric_pressure"),
            pressure_min=Min("barometric_pressure"),
            pressure_max=Max("barometric_pressure"),
            rain_avg=Avg("rain"),
            rain_min=Min("rain"),
            rain_max=Max("rain"),
        )
        .order_by("day")
    )

    result = []
    for row in daily_qs:
        day = row["day"]
        result.append(
            {
                "date": day.isoformat(),
                "temperature": {
                    "avg": fmt(row["temperature_avg"]),
                    "min": fmt(row["temperature_min"]),
                    "max": fmt(row["temperature_max"]),
                },
                "humidity": {
                    "avg": fmt(row["humidity_avg"]),
                    "min": fmt(row["humidity_min"]),
                    "max": fmt(row["humidity_max"]),
                },
                "barometric_pressure": {
                    "avg": fmt(row["pressure_avg"]),
                    "min": fmt(row["pressure_min"]),
                    "max": fmt(row["pressure_max"]),
                },
                "rain": {
                    "avg": fmt(row["rain_avg"]),
                    "min": fmt(row["rain_min"]),
                    "max": fmt(row["rain_max"]),
                },
            }
        )
    return result


def weather_history_api(request, period):
    """
    History / aggregation API.

    Routes (GET):

    - /api/weather/history/weekly/
        -> Daily avg/min/max for last 7 days (including today)

    - /api/weather/history/monthly/
        -> Daily avg/min/max for each day of current month

    - /api/weather/history/months/?month=jan
        -> Daily avg/min/max for each day of the given month (current year)
           month can be: jan,feb,mar,... or 1-12

    - /api/weather/history/today/
        -> Hourly average data for today (group by hour)

    - /api/weather/history/now/
        -> All records from the last 1 hour (raw readings)
    """
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])

    period = period.lower()
    now = timezone.now()
    today = localdate()

    # Base queryset
    qs = WeatherReading.objects.all()

    # ---------- WEEKLY ----------
    if period == "weekly":
        # Cache key per-day
        cache_key = f"weather:history:weekly:{today.isoformat()}"
        cached = cache.get(cache_key)
        if cached is not None:
            return JsonResponse(cached)

        start_date = today - timedelta(days=6)  # last 7 days including today
        start_dt, _ = _day_range(start_date)
        _, end_dt = _day_range(today)

        qs_range = qs.filter(ts__gte=start_dt, ts__lte=end_dt)
        data = _daily_aggregates(qs_range)

        payload = {"period": "weekly", "daily": data}
        # cache for 5 minutes
        cache.set(cache_key, payload, 300)
        return JsonResponse(payload)

    # ---------- MONTHLY (current month) ----------
    if period == "monthly":
        cache_key = f"weather:history:monthly:{today.year}-{today.month:02d}"
        cached = cache.get(cache_key)
        if cached is not None:
            return JsonResponse(cached)

        start_dt, end_dt = _month_range(today.year, today.month)
        qs_range = qs.filter(ts__gte=start_dt, ts__lt=end_dt)
        data = _daily_aggregates(qs_range)

        payload = {
            "period": "monthly",
            "year": today.year,
            "month": today.month,
            "daily": data,
        }
        cache.set(cache_key, payload, 300)
        return JsonResponse(payload)

    # ---------- SPECIFIC MONTH (months) ----------
    if period == "months":
        month_param = request.GET.get("month")
        if not month_param:
            return JsonResponse(
                {"error": "month query parameter is required, e.g. ?month=jan"},
                status=400,
            )

        month_param_lower = month_param.lower()

        month_name_map = {
            "jan": 1,
            "january": 1,
            "feb": 2,
            "february": 2,
            "mar": 3,
            "march": 3,
            "apr": 4,
            "april": 4,
            "may": 5,
            "jun": 6,
            "june": 6,
            "jul": 7,
            "july": 7,
            "aug": 8,
            "august": 8,
            "sep": 9,
            "sept": 9,
            "september": 9,
            "oct": 10,
            "october": 10,
            "nov": 11,
            "november": 11,
            "dec": 12,
            "december": 12,
        }

        month_num = month_name_map.get(month_param_lower)
        if month_num is None:
            # Try numeric month
            try:
                month_num = int(month_param)
                if month_num < 1 or month_num > 12:
                    raise ValueError()
            except ValueError:
                return JsonResponse({"error": "Invalid month value"}, status=400)

        year = today.year  # extend with &year=YYYY if you want

        cache_key = f"weather:history:months:{year}-{month_num:02d}"
        cached = cache.get(cache_key)
        if cached is not None:
            return JsonResponse(cached)

        start_dt, end_dt = _month_range(year, month_num)
        qs_range = qs.filter(ts__gte=start_dt, ts__lt=end_dt)
        data = _daily_aggregates(qs_range)

        payload = {
            "period": "months",
            "year": year,
            "month": month_num,
            "daily": data,
        }
        cache.set(cache_key, payload, 300)
        return JsonResponse(payload)

    # ---------- TODAY: hourly averages ----------
    if period == "today":
        cache_key = f"weather:history:today:{today.isoformat()}"
        cached = cache.get(cache_key)
        if cached is not None:
            return JsonResponse(cached)

        start_dt, end_dt = _day_range(today)
        qs_range = qs.filter(ts__gte=start_dt, ts__lte=end_dt)

        hourly_qs = (
            qs_range.annotate(hour=TruncHour("ts"))
            .values("hour")
            .annotate(
                temperature_avg=Avg("temperature"),
                humidity_avg=Avg("humidity"),
                pressure_avg=Avg("barometric_pressure"),
                rain_avg=Avg("rain"),
            )
            .order_by("hour")
        )

        hourly = []
        for row in hourly_qs:
            hour_dt = row["hour"]
            hourly.append(
                {
                    "hour": hour_dt.isoformat(),
                    "temperature_avg": fmt(row["temperature_avg"]),
                    "humidity_avg": fmt(row["humidity_avg"]),
                    "barometric_pressure_avg": fmt(row["pressure_avg"]),
                    "rain_avg": fmt(row["rain_avg"]),
                }
            )

        payload = {
            "period": "today",
            "date": today.isoformat(),
            "hourly": hourly,
        }
        # cache for 60s
        cache.set(cache_key, payload, 60)
        return JsonResponse(payload)

    # ---------- NOW: last hour raw readings ----------
    if period == "now":
        one_hour_ago = now - timedelta(hours=1)

        qs_range = qs.filter(ts__gte=one_hour_ago, ts__lte=now).order_by("ts")

        records = []
        for r in qs_range:
            records.append(
                {
                    "id": r.id,
                    "timestamp": r.ts.isoformat(),
                    "temperature": fmt(r.temperature),
                    "humidity": fmt(r.humidity),
                    "barometric_pressure": fmt(r.barometric_pressure),
                    "rain": fmt(r.rain),
                    "light": fmt(r.light),
                    "created_at": r.created_at.isoformat(),
                }
            )

        return JsonResponse(
            {
                "period": "now",
                "from": one_hour_ago.isoformat(),
                "to": now.isoformat(),
                "records": records,
            }
        )

    # Unknown period
    return JsonResponse({"error": f"Unknown history period: {period}"}, status=400)
