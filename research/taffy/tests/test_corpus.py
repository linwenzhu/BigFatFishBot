import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from taffy_corpus import (  # noqa: E402
    group_splits,
    read_rows,
    register_asset,
    review_layers,
    stage,
    statistics,
    subtitle_rows,
)


@pytest.fixture
def source():
    return {
        "source_id": "fixture",
        "session_id": "session",
        "source_url": "https://example.com",
        "source_type": "official_video",
        "publish_date": "2026-01-01",
        "persona_form": "regular",
        "duration": 10,
    }


def test_parse_speaker_hint_and_preserve_raw_subtitles(tmp_path, source):
    raw = tmp_path / "test.vtt"
    raw.write_text(
        "WEBVTT\n\n00:01.230 --> 00:03.500 align:start\n<v Guest>你好！\n呃，你听见吗？\n"
    )
    register_asset(tmp_path, source, raw, "subtitle", "user_authorized", "fixture")
    (one,) = stage(tmp_path, {"fixture": source})
    assert one["speaker"] == "unknown" and one["speaker_hint"] == "Guest"
    assert one["start_ms"] == 1230 and one["end_ms"] == 3500
    assert one["raw_transcript"] == "<v Guest>你好！\n呃，你听见吗？"
    assert one["verification_status"] == "pending"
    assert list(subtitle_rows("1\n00:00:01,100 --> 00:00:02,500\n话"))[0]["end_ms"] == 2500


def test_asset_registration_idempotency_and_rights(tmp_path, source):
    raw = tmp_path / "test.jsonl"
    raw.write_text('{"text":"台词","medium":"publication_title"}\n')
    with pytest.raises(ValueError, match="permission"):
        register_asset(tmp_path, source, raw, "media", "limited_public_excerpt", "fixture")
    first = register_asset(
        tmp_path, source, raw, "public_text", "limited_public_excerpt", "fixture"
    )
    again = register_asset(
        tmp_path, source, raw, "public_text", "limited_public_excerpt", "fixture"
    )
    assert first == again
    assert len(read_rows(tmp_path / "l0/assets.jsonl")) == 1
    (tmp_path / first["path"]).write_text("modified")
    with pytest.raises(ValueError, match="digest"):
        stage(tmp_path, {"fixture": source})


def test_only_reviewed_target_utterances_enter_stats(tmp_path, source):
    raw = tmp_path / "test.json"
    raw.write_text(
        json.dumps(
            {
                "segments": [
                    {"start": 0, "end": 1, "text": "早早早喵？"},
                    {"start": 1, "end": 3, "text": "观众发言喵"},
                    {"start": 3, "end": 5, "text": "人工智能候选"},
                    {"start": 5, "end": 6, "text": "来源不清"},
                ]
            }
        )
    )
    register_asset(tmp_path, source, raw, "asr", "user_authorized", "fixture")
    rows = stage(tmp_path, {"fixture": source})
    base = {
        "status": "verified",
        "reviewer": "fixture",
        "basis": "listened against authorised recording",
    }
    verified, _, excluded = review_layers(
        tmp_path,
        rows,
        [
            base
            | {
                "id": rows[0]["id"],
                "speaker": "ace_taffy",
                "verified_transcript": "早早早喵？",
                "scene": "casual_chat",
                "energy_level": 1,
            },
            base
            | {"id": rows[1]["id"], "speaker": "quoted_chat", "verified_transcript": "观众发言喵"},
            base
            | {"id": rows[2]["id"], "speaker": "unknown", "verified_transcript": "人工智能候选"},
        ],
        "seed",
    )
    assert len(verified) == 1
    assert excluded == {"other_or_uncertain_speaker_form": 2, "unreviewed_or_rejected": 1}
    stats = statistics(verified)
    assert stats["groups"]["medium"]["speech"]["particle_lexical_hits"] == {"喵": 1}
    assert stats["total"]["questions"] == 1
    assert stats["total"]["repetition_candidate_records"] == 1


def test_public_excerpt_cannot_be_auto_completed(tmp_path, source):
    raw = tmp_path / "excerpt.jsonl"
    raw.write_text('{"text":"原词","medium":"post_excerpt"}\n')
    register_asset(tmp_path, source, raw, "public_text", "limited_public_excerpt", "fixture")
    rows = stage(tmp_path, {"fixture": source})
    with pytest.raises(ValueError, match="original wording"):
        review_layers(
            tmp_path,
            rows,
            [
                {
                    "id": rows[0]["id"],
                    "status": "verified",
                    "speaker": "ace_taffy",
                    "verified_transcript": "补写",
                    "basis": "public_text: manual",
                    "reviewer": "fixture",
                }
            ],
            "seed",
        )


def test_split_remains_frozen_when_new_sessions_arrive():
    sessions = ["archive-a", "archive-b", "part-c", "archive-a", "archive-d", "archive-e"]
    original = group_splits(sessions, "test")
    assert original == group_splits(reversed(sessions), "test")
    assert set(original.values()) == {"development", "validation", "holdout"}
    expanded = group_splits(sessions + ["new-session", "another-session"], "test", original)
    assert len(expanded) == 7
    assert all(expanded[key] == value for key, value in original.items())


def test_subject_form_can_be_verified_per_cue(tmp_path, source):
    source["persona_form"] = "mixed"
    raw = tmp_path / "sample.srt"
    raw.write_text("1\n00:00:00,000 --> 00:00:01,000\n这是合成台词")
    register_asset(tmp_path, source, raw, "subtitle", "user_authorized", "fixture")
    rows = stage(tmp_path, {"fixture": source})
    decision = {
        "id": rows[0]["id"],
        "status": "verified",
        "speaker": "ace_taffy",
        "verified_transcript": "这是合成台词",
        "reviewer": "fixture",
        "basis": "verified cue",
    }
    assert not review_layers(tmp_path, rows, [decision], "seed")[0]
    selected, _, _ = review_layers(tmp_path, rows, [decision | {"persona_form": "regular"}], "seed")
    assert selected[0]["persona_form"] == "regular"


def test_visual_caption_uses_a_point_without_fabricated_times(tmp_path, source):
    raw = tmp_path / "frames.jsonl"
    raw.write_text('{"text":"合成样本","medium":"visual_caption","observed_at_ms":2500}\n')
    register_asset(tmp_path, source, raw, "public_text", "limited_public_excerpt", "fixture")
    rows = stage(tmp_path, {"fixture": source})
    assert rows[0]["observed_at_ms"] == 2500
    assert rows[0]["start_ms"] is None and rows[0]["end_ms"] is None
    decision = {
        "id": rows[0]["id"],
        "status": "verified",
        "speaker": "ace_taffy",
        "verified_transcript": "合成样本",
        "reviewer": "fixture",
        "basis": "visual_caption: observed",
    }
    selected, _, _ = review_layers(tmp_path, rows, [decision], "seed")
    stats = statistics(selected)
    assert stats["groups"]["medium"]["visual_caption"]["records"] == 1
    assert stats["groups"]["medium"]["speech"]["records"] == 0
