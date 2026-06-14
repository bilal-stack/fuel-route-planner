from rest_framework import serializers


class TripRequestSerializer(serializers.Serializer):
    _HELP = 'US location: "City, ST", a street address, a ZIP code, or "lat,lon".'

    start = serializers.CharField(max_length=255, help_text=f'Start {_HELP}')
    finish = serializers.CharField(max_length=255, help_text=f'Finish {_HELP}')
