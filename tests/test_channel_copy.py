"""Channel Copy: validation, frame apply, state + config round trip."""

from __future__ import annotations

import copy
import unittest

import app
import channel_copy


class ValidateTests(unittest.TestCase):
    def test_valid_list(self):
        copies, error = channel_copy.validate([{"from": 8, "to": 7}])
        self.assertIsNone(error)
        self.assertEqual(copies, [{"from": 8, "to": 7}])

    def test_rejects_self_copy(self):
        copies, error = channel_copy.validate([{"from": 8, "to": 8}])
        self.assertIsNone(copies)
        self.assertIn("itself", error)

    def test_rejects_out_of_range_and_bool(self):
        for bad in ({"from": 0, "to": 7}, {"from": 8, "to": 2049}, {"from": True, "to": 7}, {"from": "x", "to": 7}):
            copies, _error = channel_copy.validate([bad])
            self.assertIsNone(copies, bad)

    def test_rejects_two_sources_for_one_target(self):
        copies, error = channel_copy.validate([{"from": 8, "to": 7}, {"from": 9, "to": 7}])
        self.assertIsNone(copies)
        self.assertIn("already", error)

    def test_rejects_loop(self):
        copies, error = channel_copy.validate([{"from": 8, "to": 7}, {"from": 7, "to": 8}])
        self.assertIsNone(copies)
        self.assertIn("loop", error)
        copies, _ = channel_copy.validate(
            [{"from": 2, "to": 1}, {"from": 3, "to": 2}, {"from": 1, "to": 3}]
        )
        self.assertIsNone(copies)

    def test_one_source_many_targets_and_chain_ok(self):
        copies, error = channel_copy.validate(
            [{"from": 8, "to": 7}, {"from": 8, "to": 520}, {"from": 7, "to": 6}]
        )
        self.assertIsNone(error)
        self.assertEqual(len(copies), 3)

    def test_normalize_drops_bad_keeps_good(self):
        kept = channel_copy.normalize(
            [{"from": 8, "to": 7}, {"from": 7, "to": 8}, "junk", {"from": 3, "to": 4}]
        )
        self.assertEqual(kept, [{"from": 8, "to": 7}, {"from": 3, "to": 4}])
        self.assertEqual(channel_copy.normalize(None), [])


class ApplyTests(unittest.TestCase):
    def test_target_gets_source_value_from_frame(self):
        out = dict(channel_copy.apply([(8, 200), (7, 10)], {7: 8}, {}))
        self.assertEqual(out[7], 200)
        self.assertEqual(out[8], 200)

    def test_source_missing_from_frame_uses_last_value(self):
        out = dict(channel_copy.apply([], {7: 8}, {8: 77}))
        self.assertEqual(out, {7: 77})

    def test_source_never_sent_is_zero(self):
        self.assertEqual(dict(channel_copy.apply([], {7: 8}, {})), {7: 0})

    def test_chain_resolves_to_root(self):
        out = dict(channel_copy.apply([(8, 99)], {7: 8, 6: 7}, {}))
        self.assertEqual(out[6], 99)
        self.assertEqual(out[7], 99)

    def test_no_copies_returns_same_list(self):
        frame = [(1, 2)]
        self.assertIs(channel_copy.apply(frame, {}, {}), frame)

    def test_release_frame_uses_desk_value(self):
        frame = channel_copy.release_frame({7: 8, 6: 8}, {6: 8}, {7: 40})
        self.assertEqual(frame, [(7, 40)])


class StateTests(unittest.TestCase):
    def setUp(self):
        self.saved_cfg = copy.deepcopy(app.state.config)
        self.saved = list(app.state.channel_copies)

    def tearDown(self):
        app.state.set_channel_copies(self.saved)
        app.state.config = self.saved_cfg

    def test_set_updates_map_and_config(self):
        old = app.state.set_channel_copies([{"from": 8, "to": 7}])
        self.assertIsInstance(old, dict)
        self.assertEqual(app.state.copy_sources, {7: 8})
        self.assertEqual(app.state.config["channel_copies"], [{"from": 8, "to": 7}])
        app.state.persist_runtime_to_config(write_to_disk=False)
        self.assertEqual(app.state.config["channel_copies"], [{"from": 8, "to": 7}])

    def test_config_load_normalizes(self):
        cfg = copy.deepcopy(app.state.config)
        cfg["channel_copies"] = [{"from": 8, "to": 7}, {"from": 8, "to": 8}]
        app.state.apply_config_dict(cfg)
        self.assertEqual(app.state.channel_copies, [{"from": 8, "to": 7}])

    def test_snapshot_carries_copies(self):
        app.state.set_channel_copies([{"from": 520, "to": 519}])
        self.assertEqual(app.get_full_snapshot()["channel_copies"], [{"from": 520, "to": 519}])


if __name__ == "__main__":
    unittest.main()
