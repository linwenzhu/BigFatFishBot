import hashlib
import hmac
import json

from .contracts import Fixture, Group, Rejected

GROUPS: tuple[Group, ...] = ("A", "B", "C", "D")
CASES = ("ordinary", "emotion", "disagreement", "shared-story", "sparse")
PILOT = CASES[:2]


def fixtures(raw: bytes) -> tuple[Fixture, ...]:
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        value = [json.loads(line) for line in raw.splitlines() if line.strip()]
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list) or not 1 <= len(value) <= 30:
        raise Rejected("invalid_fixture_collection")
    rows = tuple(Fixture.model_validate(row) for row in value)
    if len({f.case_id for f in rows}) != len(rows):
        raise Rejected("duplicate_fixture_case")
    return rows


def blind_pack(records, seed: bytes):
    if len(seed) < 32:
        raise Rejected("blind_seed_too_short")

    def keyed(purpose, identity):
        return hmac.new(seed, f"{purpose}:{identity}".encode(), hashlib.sha256).hexdigest()

    by_case = {}
    for record in records:
        case = record["case_id"]
        group = record["group"]
        if group not in GROUPS or group in by_case.setdefault(case, {}):
            raise Rejected("invalid_blind_matrix")
        by_case[case][group] = record
    if not by_case or any(set(rows) != set(GROUPS) for rows in by_case.values()):
        raise Rejected("incomplete_blind_matrix")
    pack, key = [], {}
    for case, groups in sorted(by_case.items()):
        case_label = "素材-" + keyed("case", case)[:10]
        ordered = sorted(groups.items(), key=lambda e: keyed("order", case + ":" + e[0]))
        for group, record in ordered:
            ident = "稿-" + keyed("article", case + ":" + group)[:12]
            article = record["article"]
            pack.append(
                dict(
                    case=case_label,
                    id=ident,
                    unavailable=article is None,
                    article={k: article[k] for k in ("title", "genre", "fiction_mode", "body")}
                    if article
                    else None,
                )
            )
            key[ident] = dict(case_id=case, group=group)
    return pack, key
