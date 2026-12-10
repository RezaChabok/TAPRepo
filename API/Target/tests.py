from django.test import SimpleTestCase

from .models import ASN, CIDR
from .serializers import ASNSerializer, CIDRSerializer


class TargetSerializerRegressionTests(SimpleTestCase):
    def test_cidr_serializer_uses_model_ip_field(self):
        serializer = CIDRSerializer(instance=CIDR(ip="192.0.2.0/24"))
        self.assertEqual(serializer.data, {"ip": "192.0.2.0/24"})

    def test_asn_serializer_uses_model_ip_field(self):
        serializer = ASNSerializer(instance=ASN(ip="AS64500"))
        self.assertEqual(serializer.data, {"ip": "AS64500"})
