"""The one entry point every channel calls: a question in, a reply out.

A channel adapter (voice, WhatsApp, email, web) does three things and nothing
more: turn its inbound message into text, call `handle`, and deliver `reply`.
Escalation happens here, once, so no channel can forget it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.services.code_support.answer import Answer, answer_question
from app.services.code_support.channels import Channel, shape_reply
from app.services.code_support.documents import BuildReport, build_documents
from app.services.code_support.escalation import (
    ReportSink,
    Report,
    customer_acknowledgement,
    open_report,
    team_message,
)
from app.services.code_support.reader import ReadOnlyCodeRoot
from app.services.code_support.retrieve import CodeIndex

__all__ = ["CodeSupportService", "Turn"]


@dataclass(frozen=True)
class Turn:
    answer: Answer
    reply: str
    report: Report | None


class CodeSupportService:
    def __init__(self, index: CodeIndex, sink: ReportSink, client=None) -> None:
        self._index = index
        self._sink = sink
        self._client = client

    @classmethod
    def from_repo(cls, root: Path | str, sink: ReportSink, client=None
                  ) -> tuple["CodeSupportService", BuildReport]:
        build = build_documents(ReadOnlyCodeRoot(root))
        return cls(CodeIndex(build.documents), sink, client=client), build

    @property
    def document_count(self) -> int:
        return len(self._index)

    def handle(self, question: str, *, channel: Channel, contact: str | None = None,
               now: datetime | None = None) -> Turn:
        answer = answer_question(question, self._index, channel=channel, client=self._client)

        report: Report | None = None
        reply = answer.text
        if answer.problem is not None:
            report = open_report(answer.problem, channel=channel.value, contact=contact, now=now)
            self._sink.submit(report)
            reply = f"{answer.text} {customer_acknowledgement(report)}".strip()
            reply = shape_reply(reply, channel)
        return Turn(answer=answer, reply=reply, report=report)

    def team_text(self, report: Report) -> str:
        return team_message(report)
