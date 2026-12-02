"""Controller admission must also work with supported pre-3.10 Ansible Python."""
import unittest
from unittest.mock import patch

from tests.unit.test_longhorn_delivery import FakeAPI, native, product


class LegacyInt(int):
    def __getattribute__(self, name):
        if name == 'bit_count':
            raise AttributeError("'int' object has no attribute 'bit_count'")
        return super().__getattribute__(name)


class PythonCompatibility(unittest.TestCase):
    def test_existing_v1_installation_admits_without_v2_or_new_int_methods(self):
        api = FakeAPI()
        api.put('crd', native('CustomResourceDefinition', 'volumes.longhorn.io'))
        with patch.object(product, 'int', LegacyInt, create=True):
            product.check_engine_changes({'longhorn_data_engines': ['v1']}, api, {})
        self.assertFalse(api.writes)

    def test_sparse_mask_preserves_actual_reactor_count_and_rejection(self):
        node = {'status': {'allocatable': {'cpu': '8', 'memory': '8Gi', 'hugepages-2Mi': '2Gi'}}}
        config = {'longhorn_v2_cpu_mask': '0x5', 'longhorn_v2_cpu_reservation_percentage': 25}
        with patch.object(product, 'int', LegacyInt, create=True):
            product.check_v2_resources(config, node)
            with self.assertRaisesRegex(ValueError, 'reactor cores'):
                product.check_v2_resources(dict(config, longhorn_v2_cpu_mask='0x7'), node)


if __name__ == '__main__':
    unittest.main()
