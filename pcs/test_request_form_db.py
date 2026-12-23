"""PostgreSQL test of the request form's page (``/pcs/request/``)."""

import re

from django.test import TestCase
from django.urls import reverse


class RequestFormPage(TestCase):
    def test_the_dsc_choices_are_the_broad_categories(self):
        page = self.client.get(reverse('pcs:pcs_request_composer')).content.decode()
        select = re.search(r'<select id="rc-dsc".*?</select>', page, re.S).group(0)
        self.assertEqual(re.findall(r'<option value="([^"]*)"', select), [
            '', 'Particle Identification', 'Calorimetry', 'Tracking',
            'Far-Forward', 'Far-Backward'])
