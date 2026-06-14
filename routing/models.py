from django.db import models


class FuelStation(models.Model):
    """A truck stop from the OPIS fuel price list, geocoded to city level."""

    opis_id = models.IntegerField(db_index=True)
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=255, blank=True)
    city = models.CharField(max_length=120)
    state = models.CharField(max_length=2, db_index=True)
    retail_price = models.DecimalField(max_digits=8, decimal_places=5)
    latitude = models.FloatField()
    longitude = models.FloatField()

    class Meta:
        indexes = [
            models.Index(fields=['latitude', 'longitude']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['opis_id', 'name', 'city', 'state'],
                name='unique_station_listing',
            ),
        ]

    def __str__(self):
        return f'{self.name} ({self.city}, {self.state}) @ ${self.retail_price}'
