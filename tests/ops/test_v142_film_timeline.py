"""Validation tests for the v1.4.2 single edit timeline."""
import importlib.util
import json
import shutil
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("build_v142_film", ROOT / "scripts" / "build_v142_film.py")
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)

TIMELINE = ROOT / "deploy" / "demo" / "v142-film-timeline.json"
VOICE = ROOT / "deploy" / "demo" / "voiceover-v142" / "segments.json"


def load():
    return json.loads(TIMELINE.read_text()), json.loads(VOICE.read_text())


@unittest.skipUnless(shutil.which("ffprobe"), "ffprobe is required for timeline measurement tests")
class EditTimelineTest(unittest.TestCase):
    def test_valid_timeline_passes(self):
        timeline, voice = load()
        report = builder.validate(timeline, voice)
        self.assertEqual(120.0, report["total_seconds"])
        self.assertEqual(9, len(report["scenes"]))
        self.assertTrue(all(scene["audio_duration_seconds"] <=
                            scene["end_seconds"] - scene["start_seconds"] + 1e-3
                            for scene in report["scenes"]))
        self.assertTrue(all(scene["gap_after_seconds"] <= 1.0 + 1e-6
                            for scene in report["scenes"]))

    def test_duplicate_scene_id_is_rejected(self):
        timeline, voice = load()
        timeline["scenes"][2]["id"] = timeline["scenes"][1]["id"]
        with self.assertRaisesRegex(ValueError, "duplicate scene ids"):
            builder.validate(timeline, voice)

    def test_non_contiguous_boundary_is_rejected(self):
        timeline, voice = load()
        timeline["scenes"][2]["start_seconds"] += 0.5
        with self.assertRaisesRegex(ValueError, "does not start at the previous end"):
            builder.validate(timeline, voice)

    def test_overlong_trimmed_speech_is_rejected(self):
        timeline, voice = load()
        matching = timeline["scenes"][2]
        recovery = timeline["scenes"][3]
        # Move one second from matching to recovery; the matching narration no longer fits.
        matching["end_seconds"] -= 1.0
        recovery["start_seconds"] -= 1.0
        recovery["end_seconds"] = matching["end_seconds"] + 14.0
        # Keep the remaining scene boundaries aligned after recovery.
        for index in range(4, len(timeline["scenes"])):
            timeline["scenes"][index]["start_seconds"] -= 0.0
        with self.assertRaisesRegex(ValueError, "speech overlong"):
            builder.validate(timeline, voice)

    def test_interface_scene_shorter_than_twenty_seconds_is_rejected(self):
        timeline, voice = load()
        kafka = timeline["scenes"][4]
        kafka["end_seconds"] = kafka["start_seconds"] + 19.0
        # Restore continuity of the following scene for this negative case.
        timeline["scenes"][5]["start_seconds"] = kafka["end_seconds"]
        timeline["scenes"][5]["end_seconds"] = timeline["scenes"][5]["start_seconds"] + 21.0
        # Remove the resulting duration mismatch by shortening the close card for the fixture only.
        timeline["scenes"][-1]["start_seconds"] = 114.0
        with self.assertRaisesRegex(ValueError, "at least 20 seconds"):
            builder.validate(timeline, voice)

    def test_missing_narration_segment_is_rejected(self):
        timeline, voice = load()
        timeline["scenes"][1]["narration"] = "not-a-recorded-segment"
        with self.assertRaisesRegex(ValueError, "narration names do not match"):
            builder.validate(timeline, voice)


if __name__ == "__main__":
    unittest.main()
