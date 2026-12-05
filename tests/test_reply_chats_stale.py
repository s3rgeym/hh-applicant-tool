from datetime import datetime, timedelta, timezone

from hh_applicant_tool.operations.reply_chats import STALE_AFTER_DAYS, Operation


def _item(chat_id: int, age_days: float) -> dict:
    created = datetime.now(timezone.utc) - timedelta(days=age_days)
    return {
        "id": chat_id,
        "currentParticipantId": "me",
        "lastMessage": {
            "id": chat_id * 10,
            "participantId": "other",
            "creationTime": created.isoformat(),
        },
        "resources": {"RESUME": ["r"], "VACANCY": ["v"]},
    }


def _page(items: list[dict], next_from: str | None, found: int) -> dict:
    return {
        "chats": {"items": items, "nextFrom": next_from, "found": found},
        "resources": {
            "resumeHashById": {"r": "resume-1"},
            "vacancies": {"v": {"id": 1}},
        },
    }


def test_stale_chat_does_not_stop_the_walk():
    pages = [
        _page([_item(1, 1), _item(2, STALE_AFTER_DAYS + 7)], "p2", found=4),
        _page([_item(3, 2), _item(4, 3)], None, found=4),
    ]
    calls = iter(pages)

    op = object.__new__(Operation)
    op.get_chats = lambda from_key=None, refer_url=None, unread=False: next(calls)
    op.chat_page_url = None
    op.is_processable = lambda chat: True

    ids = [chat.chat_id for chat in op.get_processing_chats(max_pages=5)]

    assert ids == [1, 3, 4]
