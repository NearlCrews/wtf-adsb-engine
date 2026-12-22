"""Exact-address suppression for the built-in receiver and replay inputs."""

import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from wtf_adsb_engine.builtins.io import AircraftExclusions, ReceiverInput, ReplayInput
from wtf_adsb_engine.builtins.receiver import ReceiverService
from wtf_adsb_engine.plugin_api.v1 import Context
from wtf_adsb_engine.runtime import Runtime


class Response:
    def __init__(self, value):
        self.data = json.dumps(value).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def read(self, limit):
        return self.data[:limit]


class AircraftExclusionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.policy = self.root / "exclusions.json"
        self.write_policy(["ABC123"])
        self.now = time.time()
        self.context = Context("receiver", self.root / "receiver", "test", self.now)
        self.snapshot = {
            "now": self.now,
            "aircraft": [
                {"hex": " AbC123 ", "seen": 0},
                {"hex": "~abc123", "seen": 0},
                {"hex": "def456", "seen": 0},
            ],
        }

    def write_policy(self, addresses):
        self.policy.write_text(json.dumps({"addresses": addresses}))
        self.policy.chmod(0o600)

    def test_exact_matching_preserves_non_icao_variant_and_snapshot(self):
        guard = AircraftExclusions(self.policy)
        result = guard.apply(self.snapshot)
        self.assertEqual([item["hex"] for item in result["aircraft"]], ["~abc123", "def456"])
        self.assertEqual(len(self.snapshot["aircraft"]), 3)
        self.write_policy(["~ABC123"])
        result = AircraftExclusions(self.policy).apply(self.snapshot)
        self.assertEqual([item["hex"] for item in result["aircraft"]], [" AbC123 ", "def456"])

    def test_invalid_missing_insecure_and_symlink_policies_fail_closed(self):
        for addresses in ([], ["abc123", "ABC123"], ["abc123 ", "~"], [None], ["bad"]):
            with self.subTest(addresses=addresses):
                self.write_policy(addresses)
                with self.assertRaises(ValueError):
                    AircraftExclusions(self.policy)
        self.write_policy(["abc123"])
        self.policy.chmod(0o644)
        with self.assertRaises(ValueError):
            AircraftExclusions(self.policy)
        self.policy.unlink()
        with self.assertRaises(ValueError):
            AircraftExclusions(self.policy)
        self.policy.symlink_to(self.root / "missing")
        with self.assertRaises(ValueError):
            AircraftExclusions(self.policy)

    def test_changed_or_removed_file_stops_replay_even_at_end_of_file(self):
        path = self.root / "empty.ndjson"
        path.write_text("")
        source = ReplayInput({"path": str(path), "aircraft_exclusions_file": str(self.policy)})
        self.write_policy(["def456"])
        with self.assertRaisesRegex(ValueError, "changed"):
            source.poll(None, self.context)
        self.policy.unlink()
        with self.assertRaisesRegex(ValueError, "Cannot read"):
            source.poll(None, self.context)

    def test_receiver_and_replay_filter_before_exposing_snapshot(self):
        source = ReceiverInput({"url": "http://example.test/", "aircraft_exclusions_file": str(self.policy)})
        with patch(
            "wtf_adsb_engine.builtins.io.urllib.request.urlopen", return_value=Response(self.snapshot)
        ):
            result = source.poll(None, self.context)
        self.assertEqual(len(result.records[0]["snapshot"]["aircraft"]), 2)
        path = self.root / "replay.ndjson"
        path.write_text(json.dumps(self.snapshot) + "\n")
        replay = ReplayInput({"path": str(path), "aircraft_exclusions_file": str(self.policy)})
        self.assertEqual(len(replay.poll(None, self.context).records[0]["snapshot"]["aircraft"]), 2)

    def test_receiver_rechecks_policy_after_fetch(self):
        source = ReceiverInput({"url": "http://example.test/", "aircraft_exclusions_file": str(self.policy)})

        def fetch(*args, **kwargs):
            self.write_policy(["def456"])
            return Response(self.snapshot)

        with (
            patch("wtf_adsb_engine.builtins.io.urllib.request.urlopen", side_effect=fetch),
            self.assertRaisesRegex(ValueError, "changed"),
        ):
            source.poll(None, self.context)

    def test_continuous_service_filters_before_journal_write(self):
        service = ReceiverService(
            {"url": "http://example.test/", "aircraft_exclusions_file": str(self.policy), "poll_seconds": 60}
        )
        with patch(
            "wtf_adsb_engine.builtins.io.urllib.request.urlopen", return_value=Response(self.snapshot)
        ):
            try:
                service.initialize(self.context)
                with closing(sqlite3.connect(service.collector.path)) as db:
                    addresses = {row[0] for row in db.execute("SELECT hex FROM aircraft")}
                self.assertNotIn("abc123", addresses)
                self.assertIn("def456", addresses)
            finally:
                service.close()

    def test_durable_binding_refuses_policy_change_or_removal(self):
        replay = self.root / "replay.ndjson"
        replay.write_text("")
        config = self.root / "config.toml"
        config.write_text(
            'version=1\nstate_directory="state"\nsource_instance="test"\nsynthetic=true\n'
            '[[pipelines]]\nname="replay"\n'
            'input={plugin="wtf_adsb.json_replay",options={path="replay.ndjson",'
            'aircraft_exclusions_file="exclusions.json"}}\n'
            'detectors=[{plugin="wtf_adsb.collection"}]\n'
            '[[outputs]]\nname="files"\nplugin="wtf_adsb.files"\noptions={directory="feed"}\n'
        )
        with Runtime(config).locked():
            pass
        self.write_policy(["abc123", "def456"])
        with self.assertRaisesRegex(ValueError, "changed identity"), Runtime(config).locked():
            pass

    def test_replay_runtime_filters_before_native_collection(self):
        replay = self.root / "replay.ndjson"
        replay.write_text(json.dumps(self.snapshot) + "\n")
        config = self.root / "config.toml"
        config.write_text(
            'version=1\nstate_directory="state"\nsource_instance="test"\nsynthetic=true\n'
            '[[pipelines]]\nname="replay"\n'
            'input={plugin="wtf_adsb.json_replay",options={path="replay.ndjson",'
            'aircraft_exclusions_file="exclusions.json"}}\n'
            'detectors=[{plugin="wtf_adsb.collection"}]\n'
            '[[outputs]]\nname="files"\nplugin="wtf_adsb.files"\noptions={directory="feed"}\n'
        )
        runtime = Runtime(config)
        with runtime.locked():
            result = runtime.once()
            self.assertFalse(result["errors"])
        journal = self.root / "state/plugins/replay/wtf_adsb-collection/journal.sqlite3"
        with closing(sqlite3.connect(journal)) as db:
            addresses = {row[0] for row in db.execute("SELECT hex FROM aircraft")}
        self.assertNotIn("abc123", addresses)
        self.assertIn("def456", addresses)
        config.write_text(config.read_text().replace(',aircraft_exclusions_file="exclusions.json"', ""))
        with self.assertRaisesRegex(ValueError, "changed identity"), Runtime(config).locked():
            pass


if __name__ == "__main__":
    unittest.main()
