"""Prepare and audit TAFFY corpus layers from local, provenance-checked inputs."""

import argparse
import hashlib
import json
import math
import re
import shutil
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE_TYPES = {
    "official_text",
    "official_video",
    "official_replay",
    "third_party_recording",
    "third_party_clip",
    "fan_reference",
    "ai_summary",
    "unclassified",
}
SPEAKERS = {
    "ace_taffy",
    "guest",
    "game_character",
    "quoted_chat",
    "narrator",
    "unknown",
}
SCENES = {
    "casual_chat",
    "gaming",
    "playful",
    "storytelling",
    "serious",
    "emotional",
    "initiative",
    "disagreement",
    "performance",
    "other",
}
FORMS = {"regular", "xiaofei", "mixed", "unknown"}
RIGHTS = {"source_approved", "user_authorized", "limited_public_excerpt", "synthetic_control"}
TIMECODE = re.compile(r"(?:(\d+):)?(\d{2}):(\d{2})[,.](\d{3})")
SENTENCE = re.compile(r"[^。！？!?\n]+[。！？!?]*")
EMOJI = re.compile(r"[\U0001f300-\U0001faff\u2600-\u27bf]")
SELF = re.compile(r"(?<![a-z])taffy(?![a-z])|永雏塔菲|塔菲|小菲|大菲|我", re.I)
PARTICLES = re.compile(r"喵|呀|啦|呐|嘛|呢|哎|哇|嗯|啊")
REPEAT = re.compile(r"([\u3400-\u9fff]{1,4})[、，, ]*\1")
TAIL = frozenset('。！？!?…，、,. "”’')


def read_rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def save_rows(path: Path, rows) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        temporary.chmod(0o600)
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    temporary.replace(path)


def read_inventory(path: Path) -> dict:
    rows = read_rows(path)
    inventory = {row["source_id"]: row for row in rows}
    if len(inventory) != len(rows):
        raise ValueError("duplicate source ID")
    for source in rows:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", source["source_id"]):
            raise ValueError("invalid source ID")
        if source["source_type"] not in SOURCE_TYPES or source["persona_form"] not in FORMS:
            raise ValueError(f"invalid source classification: {source['source_id']}")
        if not source["source_url"].startswith("https://") or not source["session_id"]:
            raise ValueError(f"invalid source provenance: {source['source_id']}")
        offset = source.get("session_offset_ms", 0)
        if type(offset) is not int or offset < 0:
            raise ValueError(f"invalid session offset: {source['source_id']}")
        for start, end in source["selected_ranges"]:
            if not 0 <= start < end or source["duration"] is not None and end > source["duration"]:
                raise ValueError(f"invalid source range: {source['source_id']}")
    return inventory


def private_root(path: Path) -> Path:
    path = path.expanduser()
    if path.is_symlink() or (path.is_relative_to(ROOT) and path != ROOT / "private"):
        raise ValueError(
            "choose an independent private directory or the ignored research/taffy/private"
        )
    root = path.resolve()
    if (
        root.is_relative_to(ROOT.parent.parent) and root != ROOT / "private"
    ) or root == Path.home():
        raise ValueError("private data must have a dedicated path outside this repository")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.stat().st_mode & 0o077:
        raise ValueError("private folder must be owner-only (chmod 700)")
    return root


def asset_digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def register_asset(
    root: Path,
    source: dict,
    path: Path,
    kind: str,
    rights: str,
    permission: str,
    *,
    source_offset_ms: int = 0,
) -> dict:
    if (
        not permission.strip()
        or rights not in RIGHTS
        or (rights == "limited_public_excerpt" and kind != "public_text")
    ):
        raise ValueError("record permission for local processing of this input")
    if kind == "public_text" and source["source_type"] not in {
        "official_text",
        "official_video",
        "official_replay",
    }:
        raise ValueError("public text intake requires attributed first-party text")
    digest = asset_digest(path)
    manifest = root / "l0" / "assets.jsonl"
    entries = read_rows(manifest) if manifest.exists() else []
    start_limit = source["duration"]
    if (
        type(source_offset_ms) is not int
        or source_offset_ms < 0
        or (source_offset_ms and kind not in {"media", "subtitle"})
        or (start_limit is not None and source_offset_ms >= start_limit * 1000)
    ):
        raise ValueError("invalid source offset")
    if kind == "asr":
        document = json.loads(path.read_text(encoding="utf-8-sig"))
        media_id = validate_asr(document, source, {row["asset_id"]: row for row in entries}, rights)
        media_path = checked_asset_path(
            root, next(row for row in entries if row["asset_id"] == media_id)
        )
        if path.resolve() == media_path:
            raise ValueError("ASR and media must be separate assets")
    asset_id = f"{source['source_id']}-{kind}-{digest}"
    if same := next((row for row in entries if row["asset_id"] == asset_id), None):
        if (same["usage_rights"], same["permission_reference"]) != (rights, permission):
            raise ValueError("existing asset has different rights evidence")
        if same.get("source_offset_ms", 0) != source_offset_ms:
            raise ValueError("existing asset has a different source offset")
        if asset_digest(root / same["path"]) != digest:
            raise ValueError("registered asset digest mismatch")
        return same
    relative = Path("l0") / "files" / (asset_id + path.suffix.lower())
    target = root / relative
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("rb") as origin, target.open("wb") as output:
        target.chmod(0o600)
        shutil.copyfileobj(origin, output)
    if asset_digest(target) != digest:
        raise ValueError("asset changed during import")
    asset = {
        "asset_id": asset_id,
        "source_id": source["source_id"],
        "path": str(relative),
        "kind": kind,
        "sha256": digest,
        "usage_rights": rights,
        "permission_reference": permission,
    }
    if kind in {"media", "subtitle"}:
        asset["source_offset_ms"] = source_offset_ms
    save_rows(manifest, [*entries, asset])
    return asset


def milliseconds(time: str) -> int:
    hour, minute, second, milli = TIMECODE.fullmatch(time).groups()
    if int(second) >= 60 or hour is not None and int(minute) >= 60:
        raise ValueError("invalid subtitle timecode")
    return (int(hour or 0) * 3600 + int(minute) * 60 + int(second)) * 1000 + int(milli)


def subtitle_rows(text: str):
    for cue in re.split(r"\n[ \t]*\n", text.replace("\r\n", "\n").strip()):
        lines = cue.splitlines()
        if not lines or lines[0].startswith(("NOTE", "STYLE", "REGION", "WEBVTT")):
            continue
        timing = next((i for i, line in enumerate(lines[:2]) if " --> " in line), None)
        if timing is None:
            continue
        start, suffix = lines[timing].split(" --> ", 1)
        end = suffix.split()[0]
        body = "\n".join(lines[timing + 1 :])
        label = re.match(r"<v ([^>]+)>", body)
        yield {
            "start_ms": milliseconds(start.strip()),
            "end_ms": milliseconds(end),
            "text": body,
            "speaker_hint": label.group(1) if label else None,
        }


def checked_asset_path(root: Path, asset: dict) -> Path:
    path = (root / asset["path"]).resolve()
    if not path.is_relative_to(root / "l0" / "files") or asset_digest(path) != asset["sha256"]:
        raise ValueError("source asset path or digest mismatch")
    return path


def validate_asr(document: dict, source: dict, assets: dict, rights: str) -> str:
    evidence = document.get("provenance", {})
    media_id = evidence.get("media_asset_id")
    media = assets.get(media_id)
    if (
        evidence.get("schema_version") != 1
        or not media
        or media["kind"] != "media"
        or evidence.get("source_id") != source["source_id"]
        or media["source_id"] != source["source_id"]
        or evidence.get("media_sha256") != media["sha256"]
    ):
        raise ValueError("ASR requires a matching registered media asset, source and SHA-256")
    if rights != media["usage_rights"] or evidence.get("usage_rights") != rights:
        raise ValueError("ASR must inherit its media usage rights and synthetic control marker")
    start, end = evidence.get("source_start_ms"), evidence.get("source_end_ms")
    duration = document.get("metrics", {}).get("audio_seconds")
    source_limit = source["duration"]
    if (
        type(start) is not int
        or type(end) is not int
        or not media.get("source_offset_ms", 0) <= start < end
        or (source_limit is not None and end > source_limit * 1000 + 500)
        or type(duration) not in {int, float}
        or not math.isfinite(duration)
        or abs(end - start - round(duration * 1000)) > 1
    ):
        raise ValueError("invalid ASR source window or decoded duration")
    for item in document["segments"]:
        left, right = item["start"], item["end"]
        if (
            not all(type(value) in {int, float} and math.isfinite(value) for value in (left, right))
            or not start <= round(left * 1000) < round(right * 1000) <= end
        ):
            raise ValueError("ASR segment falls outside its decoded source window")
    return media_id


def transcript_segments(root: Path, asset: dict, source: dict, assets: dict, checked_media: set):
    path = checked_asset_path(root, asset)
    encoding = "utf-8-sig"
    kind = asset["kind"]
    if kind == "public_text":
        for row in read_rows(path):
            yield row | {"start_ms": None, "end_ms": None}
    elif kind == "subtitle":
        offset = asset.get("source_offset_ms", 0)
        for cue in subtitle_rows(path.read_text(encoding=encoding)):
            yield cue | {"start_ms": cue["start_ms"] + offset, "end_ms": cue["end_ms"] + offset}
    elif kind == "asr":
        document = json.loads(path.read_text(encoding=encoding))
        media_id = validate_asr(document, source, assets, asset["usage_rights"])
        if media_id not in checked_media:
            checked_asset_path(root, assets[media_id])
            checked_media.add(media_id)
        for item in document["segments"]:
            yield {
                "start_ms": round(item["start"] * 1000),
                "end_ms": round(item["end"] * 1000),
                "text": item["text"],
                "avg_logprob": item.get("avg_logprob"),
                "no_speech_prob": item.get("no_speech_prob"),
                "media_asset_id": media_id,
            }


def stage(root: Path, inventory: dict) -> list[dict]:
    manifest = root / "l0" / "assets.jsonl"
    entries = read_rows(manifest) if manifest.exists() else []
    assets = {asset["asset_id"]: asset for asset in entries}
    if len(assets) != len(entries):
        raise ValueError("duplicate asset ID in manifest")
    checked_media = set()
    rows = []
    for asset in entries:
        if asset["kind"] == "media":
            continue
        source = inventory[asset["source_id"]]
        for index, segment in enumerate(
            transcript_segments(root, asset, source, assets, checked_media)
        ):
            start, end = segment["start_ms"], segment["end_ms"]
            if start is not None and (
                not 0 <= start < end
                or source["duration"] is not None
                and end > source["duration"] * 1000 + 500
            ):
                raise ValueError(f"invalid transcript time range: {source['source_id']}")
            medium = segment.get("medium", "speech")
            observed_at = segment.get("observed_at_ms")
            if medium == "visual_caption":
                if (
                    type(observed_at) is not int
                    or observed_at < 0
                    or start is not None
                    or source["duration"] is not None
                    and observed_at >= source["duration"] * 1000
                ):
                    raise ValueError("visual caption must have a valid observation point")
            elif observed_at is not None:
                raise ValueError("observation points only apply to visual captions")
            if not segment["text"].strip():
                continue
            identifier = f"{source['source_id']}-{asset['sha256'][:12]}-{index:05d}"
            rows.append(
                {
                    "id": identifier,
                    "source_id": source["source_id"],
                    "session_id": source["session_id"],
                    "source_url": source["source_url"],
                    "source_type": source["source_type"],
                    "publish_date": source["publish_date"],
                    "persona_form": source["persona_form"],
                    "medium": medium,
                    "observed_at_ms": observed_at,
                    "kind": asset["kind"],
                    "asset_id": asset["asset_id"],
                    "media_asset_id": segment.get("media_asset_id"),
                    "session_offset_ms": source.get("session_offset_ms", 0),
                    "start_ms": start,
                    "end_ms": end,
                    "raw_transcript": segment["text"],
                    "speaker": "unknown",
                    "speaker_hint": segment.get("speaker_hint"),
                    "avg_logprob": segment.get("avg_logprob"),
                    "no_speech_prob": segment.get("no_speech_prob"),
                    "context": segment.get("context", ""),
                    "trigger": segment.get("trigger", ""),
                    "usage_rights": asset["usage_rights"],
                    "verification_status": "pending",
                }
            )
    save_rows(root / "l1" / "segments.jsonl", rows)
    return rows


def clean_verified(text: str) -> str:
    # Keep interjections, repeated words, punctuation and emoji. Corrections are in the review file.
    return text.replace("\r\n", "\n").strip()


def group_splits(sessions, seed: str, previous: dict[str, str] | None = None) -> dict[str, str]:
    assigned = dict(previous or {})
    counts = Counter(assigned.values())
    if counts.keys() - {"development", "validation", "holdout"}:
        raise ValueError("invalid existing split labels")
    ordered = sorted(
        set(sessions) - assigned.keys(),
        key=lambda s: (hashlib.sha256(f"{seed}:{s}".encode()).hexdigest(), s),
    )
    size = len(ordered) + len(assigned)
    tail = max(1, round(size * 0.15)) if size >= 3 else 0
    targets = {"development": size - 2 * tail, "validation": tail, "holdout": tail}
    for group, target in targets.items():
        needed = max(0, target - counts[group])
        for session in ordered[:needed]:
            assigned[session] = group
        ordered = ordered[needed:]
    return assigned


def suggest(text: str) -> list[str]:
    tags = []
    if any(mark in text for mark in "?？"):
        tags.append("question_marker")
    if any(mark in text for mark in "!！"):
        tags.append("exclamation_marker")
    if "喵" in text:
        tags.append("contains_meow")
    if EMOJI.search(text):
        tags.append("contains_emoji")
    if SELF.search(text):
        tags.append("self_reference_candidate")
    return tags


def session_span(row: dict) -> tuple[int, int] | None:
    if row["start_ms"] is None:
        return None
    offset = row.get("session_offset_ms", 0)
    return row["start_ms"] + offset, row["end_ms"] + offset


def overlaps(rows: list[dict]):
    sessions = defaultdict(list)
    for row in rows:
        if span := session_span(row):
            sessions[row["session_id"]].append((*span, row["id"]))
    for windows in sessions.values():
        latest_end = -1
        latest_id = None
        for start, end, identifier in sorted(windows):
            if start < latest_end:
                yield latest_id, identifier
            if end > latest_end:
                latest_end, latest_id = end, identifier


def review_layers(root: Path, rows: list[dict], decisions: list[dict], seed: str, *, previous=None):
    review = {row["id"]: row for row in decisions}
    candidates = {row["id"]: row for row in rows}
    if len(review) != len(decisions) or review.keys() - candidates.keys():
        raise ValueError("duplicate review or review refers to a missing segment")
    verified, annotations, excluded = [], [], Counter()
    seen_spans = {}
    for row in rows:
        decision = review.get(row["id"])
        if decision and decision.get("status") == "superseded":
            excluded["superseded"] += 1
            continue
        if not decision or decision.get("status") != "verified":
            excluded["unreviewed_or_rejected"] += 1
            continue
        if not decision.get("reviewer") or not decision.get("basis"):
            raise ValueError("verified records require reviewer and review basis")
        speaker = decision["speaker"]
        form = decision.get("persona_form", row["persona_form"])
        if speaker not in SPEAKERS or form not in FORMS:
            raise ValueError("invalid speaker or persona form")
        if speaker != "ace_taffy" or form != "regular":
            excluded["other_or_uncertain_speaker_form"] += 1
            continue
        if row["usage_rights"] == "synthetic_control":
            excluded["synthetic_control"] += 1
            continue
        text = clean_verified(decision["verified_transcript"])
        if not text:
            raise ValueError("verified text must not be blank")
        span = session_span(row)
        if row["kind"] == "public_text" and (
            not str(decision["basis"]).startswith(
                "visual_caption:" if row["medium"] == "visual_caption" else "public_text:"
            )
            or row["medium"] not in {"post_excerpt", "publication_title", "visual_caption"}
            or text != clean_verified(row["raw_transcript"])
        ):
            raise ValueError("public excerpt review must match original wording")
        key = (
            row["session_id"],
            row["medium"],
            span,
            row.get("observed_at_ms"),
            text if span is None and row.get("observed_at_ms") is None else "",
        )
        if key in seen_spans:
            if seen_spans[key] != text:
                raise ValueError("conflicting reviewed transcripts for the same session and time")
            excluded["duplicate"] += 1
            continue
        seen_spans[key] = text
        base = row | {
            "speaker": speaker,
            "persona_form": form,
            "verified_transcript": text,
            "verification_status": "verified",
            "reviewer": decision["reviewer"],
            "review_basis": decision["basis"],
            "context": decision.get("context", row["context"]),
            "trigger": decision.get("trigger", row["trigger"]),
        }
        verified.append(base)
        scene = decision.get("scene", "other")
        intensity = decision.get("energy_level")
        if scene not in SCENES or intensity is not None and intensity not in (0, 1, 2, 3, 4):
            raise ValueError("invalid scene or energy level")
        annotations.append(
            base
            | {
                "scene": scene,
                "energy_level": intensity,
                "emotion": decision.get("emotion", "unrated"),
                "topics": decision.get("topics", []),
                "style_tags": decision.get("style_tags", []),
                "automatic_tags": suggest(text),
                "annotation_status": decision.get("annotation_status", "unrated"),
            }
        )
    selected = {row["id"]: row for row in annotations}
    for identifier, decision in review.items():
        if decision.get("status") != "superseded":
            continue
        row = candidates[identifier]
        replacement = selected.get(decision.get("superseded_by"))
        original_span = session_span(row)
        chosen_span = session_span(replacement) if replacement else None
        if (
            not decision.get("reviewer")
            or not decision.get("basis")
            or not replacement
            or replacement["session_id"] != row["session_id"]
            or not original_span
            or not chosen_span
            or max(original_span[0], chosen_span[0]) >= min(original_span[1], chosen_span[1])
        ):
            raise ValueError(
                f"superseded transcript needs an overlapping reviewed replacement: {identifier}"
            )
    if conflict := next(overlaps(annotations), None):
        raise ValueError(
            f"overlapping reviewed transcripts for the same session: {conflict[0]}, {conflict[1]}"
        )
    splits = group_splits((row["session_id"] for row in annotations), seed, previous)
    for row in annotations:
        row["split"] = splits[row["session_id"]]
    save_rows(root / "l2" / "verified.jsonl", verified)
    save_rows(root / "l3" / "annotated.jsonl", annotations)
    return annotations, splits, dict(excluded)


def summarize(rows: list[dict]) -> dict:
    texts = [row["verified_transcript"] for row in rows]
    char_count = sum(not char.isspace() for text in texts for char in text)
    sentences = [m.group() for text in texts for m in SENTENCE.finditer(text) if m.group().strip()]
    self_ref, particles, meow_by_record, meow_position = Counter(), Counter(), Counter(), Counter()
    for text in texts:
        self_ref.update(match.group().lower() for match in SELF.finditer(text))
        particles.update(PARTICLES.findall(text))
        meow_by_record[text.count("喵")] += 1
        for match in re.finditer("喵", text):
            following = text[match.end() :]
            suffix = following.lstrip()
            if not suffix or suffix[0] in TAIL or EMOJI.match(suffix) or following.startswith("\n"):
                meow_position["before_boundary_or_emoji"] += 1
            else:
                meow_position["within_text"] += 1
    lengths = sorted(sum(not char.isspace() for char in row) for row in sentences)
    return {
        "records": len(rows),
        "independent_sessions": len({row["session_id"] for row in rows}),
        "nonspace_characters": char_count,
        "timed_speech_ms": sum(
            row["end_ms"] - row["start_ms"]
            for row in rows
            if row["medium"] == "speech" and row["start_ms"] is not None
        ),
        "sentence_count": len(sentences),
        "sentence_char_lengths": dict(Counter(lengths)),
        "questions": sum("？" in row or "?" in row for row in sentences),
        "exclamations": sum("！" in row or "!" in row for row in sentences),
        "emoji_codepoints": sum(len(EMOJI.findall(row)) for row in texts),
        "emoji_records": sum(bool(EMOJI.search(row)) for row in texts),
        "repetition_candidate_records": sum(bool(REPEAT.search(row)) for row in texts),
        "self_reference_lexical_hits": dict(self_ref),
        "particle_lexical_hits": dict(particles),
        "records_by_meow_count": dict(meow_by_record),
        "meow_positions": dict(meow_position),
        "meow_per_thousand_nonspace_chars": round(1000 * particles["喵"] / char_count, 2)
        if char_count
        else None,
    }


def statistics(rows: list[dict]) -> dict:
    groups = defaultdict(list)
    for row in rows:
        year = (row["publish_date"] or "")[:4] or "unknown"
        for dimension, values in (
            ("medium", [row["medium"]]),
            ("source_type", [row["source_type"]]),
            ("scene", [row["scene"]]),
            ("energy", [str(row["energy_level"])]),
            (
                "period",
                [
                    "early"
                    if year.isdigit() and int(year) <= 2023
                    else "recent"
                    if year.isdigit()
                    else "unknown"
                ],
            ),
            ("topics", row["topics"]),
            ("split", [row["split"]]),
        ):
            for key in set(values):
                groups[dimension, key].append(row)
    for medium in ("post_excerpt", "publication_title", "visual_caption", "speech"):
        groups.setdefault(("medium", medium), [])
    result = {
        "total": summarize(rows),
        "groups": {},
        "scope": "verified target speaker, regular form",
    }
    for (dimension, key), records in sorted(groups.items()):
        result["groups"].setdefault(dimension, {})[key] = summarize(records)
    return result


def save_development_statistics(root: Path, rows: list[dict]) -> None:
    result = statistics([row for row in rows if row["split"] == "development"])
    result["scope"] += "; development sessions only"
    save_rows(root / "analysis" / "development-statistics.jsonl", [result])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, default=ROOT / "sources" / "sources.jsonl")
    parser.add_argument("--private-dir", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("collect")
    collect.add_argument("source_id")
    collect.add_argument("path", type=Path)
    collect.add_argument(
        "--kind", choices=["public_text", "subtitle", "asr", "media"], required=True
    )
    collect.add_argument("--rights", choices=sorted(RIGHTS), required=True)
    collect.add_argument("--permission", required=True)
    collect.add_argument("--source-offset-ms", type=int, default=0)
    commands.add_parser("stage")
    build = commands.add_parser("build")
    build.add_argument("--reviews", required=True, type=Path)
    build.add_argument("--seed", default="taffy-v1-dataset-2026-12-01")
    args = parser.parse_args()
    root = private_root(args.private_dir)
    inventory = read_inventory(args.inventory)
    if args.command == "collect":
        asset = register_asset(
            root,
            inventory[args.source_id],
            args.path,
            args.kind,
            args.rights,
            args.permission,
            source_offset_ms=args.source_offset_ms,
        )
        print(asset["asset_id"])
        return
    rows = stage(root, inventory)
    overlapping = sum(
        1 for _ in overlaps([row for row in rows if row["usage_rights"] != "synthetic_control"])
    )
    if args.command == "stage":
        print(f"{len(rows)} candidates, {overlapping} overlapping timed candidates")
        return
    ledger = root / "evaluation" / "split.jsonl"
    history = read_rows(ledger) if ledger.exists() else []
    if history and any(row["seed"] != args.seed for row in history):
        raise ValueError("keep the published split seed or use a new dataset directory")
    previous = {row["session_id"]: row["split"] for row in history}
    verified, splits, excluded = review_layers(
        root, rows, read_rows(args.reviews), args.seed, previous=previous
    )
    stats = statistics(verified)
    stats.update(
        {
            "candidates": len(rows),
            "overlapping_timed_candidates": overlapping,
            "exclusions": excluded,
            "seed": args.seed,
        }
    )
    save_rows(root / "analysis" / "statistics.jsonl", [stats])
    save_development_statistics(root, verified)
    save_rows(
        ledger,
        [
            {"session_id": key, "split": value, "seed": args.seed}
            for key, value in sorted(splits.items())
        ],
    )
    save_rows(
        root / "evaluation" / "holdout.jsonl",
        (row for row in verified if row["split"] == "holdout"),
    )
    print(
        json.dumps(
            {
                "candidates": len(rows),
                "verified": len(verified),
                "splits": dict(Counter(splits.values())),
            }
        )
    )


if __name__ == "__main__":
    main()
