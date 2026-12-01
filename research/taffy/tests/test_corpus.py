import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from compare_hf_asr import compare  # noqa: E402
from hf_voice_audit import write_window  # noqa: E402
from local_asr import apply_source_window  # noqa: E402
from taffy_corpus import (  # noqa: E402
    group_splits,
    overlaps,
    read_rows,
    register_asset,
    review_layers,
    save_development_statistics,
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
    raw = tmp_path / "test.vtt"
    raw.write_text(
        "00:00.000 --> 00:01.000\n早早早喵？\n\n"
        "00:01.000 --> 00:03.000\n观众发言喵\n\n"
        "00:03.000 --> 00:05.000\n人工智能候选\n\n"
        "00:05.000 --> 00:06.000\n来源不清\n"
    )
    register_asset(tmp_path, source, raw, "subtitle", "user_authorized", "fixture")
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


@pytest.fixture
def control_asr(tmp_path, source):
    media = tmp_path / "control.wav"
    media.write_bytes(b"control placeholder")
    asset = register_asset(
        tmp_path, source, media, "media", "synthetic_control", "fixture", source_offset_ms=1000
    )
    document = {
        "segments": [{"start": 1.2, "end": 2.2, "text": "合成测试"}],
        "metrics": {"audio_seconds": 2},
        "provenance": {
            "schema_version": 1,
            "media_asset_id": asset["asset_id"],
            "media_sha256": asset["sha256"],
            "source_id": source["source_id"],
            "usage_rights": "synthetic_control",
            "source_start_ms": 1000,
            "source_end_ms": 3000,
        },
    }
    return asset, document


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("media_asset_id", "missing", "registered media"),
        ("media_sha256", "wrong", "SHA-256"),
        ("source_id", "another", "source and SHA-256"),
        ("source_end_ms", 2100, "source window"),
        ("source_start_ms", 0, "source window"),
        ("usage_rights", "user_authorized", "inherit"),
    ],
)
def test_asr_rejects_altered_binding(tmp_path, source, control_asr, key, value, message):
    _, document = control_asr
    document["provenance"][key] = value
    raw = tmp_path / "asr.json"
    raw.write_text(json.dumps(document))
    with pytest.raises(ValueError, match=message):
        register_asset(tmp_path, source, raw, "asr", "synthetic_control", "fixture")
    assert len(read_rows(tmp_path / "l0/assets.jsonl")) == 1


def test_asr_revalidates_media_and_excludes_synthetic(tmp_path, source, control_asr):
    asset, document = control_asr
    raw = tmp_path / "asr.json"
    document["segments"][0]["end"] = 3.01
    raw.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="outside"):
        register_asset(tmp_path, source, raw, "asr", "synthetic_control", "fixture")
    document["segments"][0]["end"] = 3.0
    raw.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="inherit"):
        register_asset(tmp_path, source, raw, "asr", "user_authorized", "fixture")
    register_asset(tmp_path, source, raw, "asr", "synthetic_control", "fixture")
    rows = stage(tmp_path, {"fixture": source})
    decision = {
        "id": rows[0]["id"],
        "status": "verified",
        "speaker": "ace_taffy",
        "reviewer": "fixture",
        "basis": "control",
        "verified_transcript": "只用于测试",
    }
    assert rows[0]["media_asset_id"] == asset["asset_id"]
    selected, _, excluded = review_layers(tmp_path, rows, [decision], "seed")
    assert not selected and excluded == {"synthetic_control": 1}
    (tmp_path / asset["path"]).write_bytes(b"different bytes")
    with pytest.raises(ValueError, match="digest"):
        stage(tmp_path, {"fixture": source})


def test_overlap_and_review_selection_use_original_session_clock(tmp_path, source):
    mirror = source | {"source_id": "mirror", "session_offset_ms": 2000}
    other = source | {"source_id": "other", "session_id": "another-actual-session"}
    for record, start, end in ((source, 2, 4), (mirror, 1, 2), (other, 2, 4)):
        path = tmp_path / f"{record['source_id']}.vtt"
        path.write_text(f"00:0{start}.000 --> 00:0{end}.000\n试验\n")
        register_asset(tmp_path, record, path, "subtitle", "user_authorized", "fixture")
    rows = stage(tmp_path, {row["source_id"]: row for row in (source, mirror, other)})
    base = {"reviewer": "fixture", "basis": "alternative model review"}
    reviews = [
        base
        | {
            "id": row["id"],
            "status": "verified",
            "speaker": "ace_taffy",
            "verified_transcript": "测试",
        }
        for row in rows
    ]
    assert len(list(overlaps(rows))) == 1
    assert not list(overlaps([rows[0], rows[1] | {"start_ms": 2000, "end_ms": 3000}]))
    with pytest.raises(ValueError, match="overlapping reviewed"):
        review_layers(tmp_path, rows, reviews, "seed")
    reviews[1] = base | {
        "id": rows[1]["id"],
        "status": "superseded",
        "superseded_by": rows[2]["id"],
    }
    with pytest.raises(ValueError, match="overlapping reviewed replacement"):
        review_layers(tmp_path, rows, reviews, "seed")
    reviews[1]["superseded_by"] = rows[0]["id"]
    selected, _, excluded = review_layers(tmp_path, rows, reviews, "seed")
    assert [row["source_id"] for row in selected] == ["fixture", "other"]
    assert excluded == {"superseded": 1}
    assert statistics(selected)["total"]["timed_speech_ms"] == 4000


def test_development_statistics_are_independent_of_holdout(tmp_path, source):
    common = source | {
        "medium": "speech",
        "scene": "other",
        "energy_level": 1,
        "topics": [],
        "start_ms": 0,
        "end_ms": 1,
    }
    dev = common | {"verified_transcript": "啊？", "split": "development"}
    save_development_statistics(tmp_path, [dev])
    output = tmp_path / "analysis/development-statistics.jsonl"
    actual = output.read_bytes()
    holdout = common | {"verified_transcript": "喵喵喵", "split": "holdout"}
    save_development_statistics(tmp_path, [dev, holdout])
    assert actual == output.read_bytes()
    assert read_rows(output)[0]["total"]["particle_lexical_hits"] == {"啊": 1}


def test_listening_window_counts_only_recorded_frames(tmp_path):
    clip = {
        "source_id": "fixture",
        "segment_id": "1",
        "start_ms": 100,
        "end_ms": 200,
        "decoded_frames": 1600,
    }
    overlap = clip | {"segment_id": "2", "start_ms": 150, "end_ms": 250}
    separate = clip | {"segment_id": "3", "start_ms": 500, "end_ms": 600}
    manifest = write_window(
        tmp_path, [(row, b"\x01\x00" * 1600) for row in (clip, overlap, separate)], "W001"
    )
    assert manifest["start_ms"] == 100 and manifest["end_ms"] == 600
    assert manifest["audible_source_seconds"] == 0.25
    assert manifest["padding_seconds"] == 0.25
    assert manifest["segment_ids"] == ["1", "2", "3"]


def test_publisher_comparison_counts_a_time_pair_at_most_once():
    reference = [{"segment_id": "1", "start_ms": 0, "end_ms": 2000, "transcription": "短喵"}]
    split_result = {"text": "短呀", "segments": [{"start": 0, "end": 1}, {"start": 1, "end": 2}]}
    differences = compare(reference, split_result)
    assert differences["edit_distance"] == 1
    assert differences["publisher_meow"] == 1 and differences["asr_meow"] == 0
    assert differences["timing_pairs"] == 0
    combined = split_result | {"segments": [{"start": 0, "end": 2.2}]}
    assert compare(reference, combined)["absolute_end_delta_ms"] == 200


def test_asr_preserves_raw_reversed_and_empty_time_windows():
    result = {
        "text": "甲乙丙丁",
        "segments": [
            {"start": 0, "end": 0.4, "text": "甲"},
            {"start": 0.5, "end": 0.4, "text": "乙"},
            {"start": 0.5, "end": 0.5, "text": "丙"},
            {"start": 0.7, "end": 1.1, "text": "丁"},
        ],
    }
    apply_source_window(result, 6000, 7000)
    assert [(cue["text"], cue["start"], cue["end"]) for cue in result["segments"]] == [
        ("甲", 6.0, 6.4),
        ("丁", 6.7, 7.0),
    ]
    assert [cue["text"] for cue in result["unbounded_segments"]] == list("甲乙丙丁")
    assert result["text"] == "甲乙丙丁"
