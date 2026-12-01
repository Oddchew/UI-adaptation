import json
import unittest

from module_a.storage.sc_memory import ScMemoryStorage


class ScMemoryJsonMarkerTests(unittest.TestCase):
    def test_json_marker_ignores_semantic_value_link_with_same_content(self):
        storage = ScMemoryStorage()
        marker = "module_a_event:student:e_123"
        json_marker_addr = object()
        semantic_value_addr = object()
        payload_addr = object()
        payload = {"id": "e_123", "__marker__": marker}

        storage._search_links = lambda _: [json_marker_addr, semantic_value_addr]
        storage._payload_links = lambda addr: [payload_addr] if addr is json_marker_addr else []
        storage._get_link_data = lambda addr: json.dumps(payload) if addr is payload_addr else marker

        self.assertEqual(storage._json_marker(marker), (json_marker_addr, payload_addr))

    def test_duplicate_json_markers_are_reported_as_ambiguous(self):
        storage = ScMemoryStorage()
        marker = "module_a_event:student:e_123"
        first_marker_addr, second_marker_addr = object(), object()
        first_payload_addr, second_payload_addr = object(), object()
        payloads = {
            first_payload_addr: json.dumps({"__marker__": marker}),
            second_payload_addr: json.dumps({"__marker__": marker}),
        }

        storage._search_links = lambda _: [first_marker_addr, second_marker_addr]
        storage._payload_links = lambda addr: {
            first_marker_addr: [first_payload_addr],
            second_marker_addr: [second_payload_addr],
        }[addr]
        storage._get_link_data = lambda addr: payloads[addr]

        with self.assertRaisesRegex(RuntimeError, "ambiguous SC marker"):
            storage._json_marker(marker)


if __name__ == "__main__":
    unittest.main()
