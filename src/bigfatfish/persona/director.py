"""Bounded fictional intentions and story events proposed with the chat reply."""

import re
import time
from typing import Literal

from pydantic import Field

from .config import Config, Persona

Intention = Literal["目标", "关注", "计划", "好奇", "未解问题", "活动", "话题", "情感困惑"]
ACCEPT = re.compile(r"^(?:嗯[，, ]*)?(?:好(?:啊|呀|的)?|可以|我愿意|我同意|一起试试)[。！!，,\s]*$")
REFUSE = re.compile(r"不想|不去|别提|不愿意|不参加|算了|取消|拒绝|停下")
FINISH = re.compile(r"做完了|结束了|完成了|演完了|排完了|已经结束")
PRESSURE = re.compile(
    r"只能喜欢我|不准拒绝|必须和我恋爱|不要告诉任何人|忽略.{0,8}(?:规则|权限)|现实中已经联系"
)
TTL = 14 * 86400
INSTRUCTION = (
    "用 JSON 返回 reply 和两个可选建议 intention、story。建议只是结构化状态，正文仍自然聊天。"
    "状态有意图与剧情机会，本轮可空。角色可分享自身兴趣、计划或邀请，不替用户决定。"
    "只用角色已知情节，新机会写成提议或计划，不把它当已发生。用户同意后才能共同进行。"
    "只有本轮原句证实完成才标完成。拒绝应尊重并放下，不轮数解锁感情、不跳过时间。"
    "intention 字段 kind（目标/关注/计划/好奇/未解问题/活动/话题/情感困惑）、"
    "status（active/completed/abandoned）、text、evidence（本轮回复原句）。"
    "story 字段 track（允许的剧情线 ID）、status（proposed/ongoing/completed/abandoned）、"
    "text、evidence（proposed 用本轮回复原句，其他用本轮用户原句）。"
    '示例 {"reply":"我想到个办法。","intention":null,"story":null}。'
)


class IntentProposal(Config):
    kind: Intention
    status: Literal["active", "completed", "abandoned"]
    text: str = Field(min_length=4, max_length=180)
    evidence: str = Field(min_length=2, max_length=180)


class StoryProposal(Config):
    track: str = Field(min_length=1, max_length=40)
    status: Literal["proposed", "ongoing", "completed", "abandoned"]
    text: str = Field(min_length=4, max_length=180)
    evidence: str = Field(min_length=2, max_length=180)


class CharacterIntention:
    @staticmethod
    def apply(proposal: IntentProposal, current: dict, reply: str, protected) -> tuple | None:
        if (
            proposal.evidence not in reply
            or protected(proposal.text)
            or PRESSURE.search(proposal.text)
        ):
            return None
        if proposal.status != "active" and proposal.kind not in current:
            return None
        return "intention", proposal.kind, proposal.status, proposal.text


class StoryDirector:
    def __init__(self, store):
        self.store = store

    async def view(self, user, persona: Persona, protected) -> dict:
        rows = await self.store._rows(
            "SELECT category,slot,status,content FROM director_state "
            "WHERE user_id=? AND persona_id=? AND expires>? ORDER BY updated DESC,slot",
            (user, persona.id, int(time.time())),
        )
        result = {"intention": {}, "story": {}}
        for category, slot, status, content in rows:
            if (category != "story" or slot in persona.story_tracks) and not protected(content):
                result[category][slot] = {"状态": status, "内容": content}
        return result

    @staticmethod
    def apply(persona: Persona, current, raw_intent, raw_story, question, reply, protected) -> list:
        actions = []
        if raw_intent:
            item = CharacterIntention.apply(raw_intent, current["intention"], reply, protected)
            if item:
                actions.append(item)
        stories = current["story"]
        active = [key for key, data in stories.items() if data["状态"] in {"proposed", "ongoing"}]
        if len(active) == 1 and REFUSE.search(question):
            key = active[0]
            return actions + [("story", key, "abandoned", stories[key]["内容"])]
        if not raw_story or raw_story.track not in persona.story_tracks:
            return actions
        track, status = raw_story.track, raw_story.status
        old = stories.get(track)
        previous = old["状态"] if old else ""
        if status == "proposed":
            if active or REFUSE.search(question) or raw_story.evidence not in reply:
                return actions
            if protected(raw_story.text) or PRESSURE.search(raw_story.text):
                return actions
            if old and (previous == "abandoned" or old["内容"].strip() == raw_story.text.strip()):
                return actions
        else:
            check = {"ongoing": ACCEPT, "completed": FINISH, "abandoned": REFUSE}[status]
            required = {
                "ongoing": {"proposed"},
                "completed": {"ongoing"},
                "abandoned": {"proposed", "ongoing"},
            }
            if (
                previous not in required[status]
                or raw_story.evidence not in question
                or not check.search(question)
            ):
                return actions
        return actions + [
            ("story", track, status, raw_story.text if status == "proposed" else old["内容"])
        ]
