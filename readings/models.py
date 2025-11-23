from django.db import models


class WeatherReading(models.Model):
    """
    One row per measurement from your NodeMCU.
    """
    # Index so all time-based queries (weekly/monthly/today/now) are fast
    ts = models.DateTimeField(db_index=True)
    temperature = models.FloatField(default=0)
    humidity = models.FloatField(default=0)
    barometric_pressure = models.FloatField(default=0)
    rain = models.FloatField(default=0)
    light = models.FloatField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "weather_readings"
        ordering = ["ts"]
        # Extra explicit index (optional but fine)
        indexes = [
            models.Index(fields=["ts"]),
        ]

    def __str__(self):
        return f"{self.ts} | T={self.temperature} H={self.humidity}"
