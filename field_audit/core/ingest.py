"""Turns consultant inputs into a numbered evidence list (E1, E2, ...)."""

from field_audit.core.schemas import Evidence, Question

CHECKLIST_VALUES = {"pass", "issue"}   # "n/a" and blanks are skipped
BULLET_CHARS = " -•\t"                 # stripped from the start and end of each note line


def _lines(text: str | None) -> list[str]:
    """Non-empty lines, with bullets and surrounding whitespace removed."""
    return [line for raw in (text or "").splitlines() if (line := raw.strip(BULLET_CHARS))]


def answer_for(answers: dict[str, str], question_id: str) -> str:
    """The consultant's trimmed answer to a question; an empty string means it was left unanswered."""
    return (answers.get(question_id) or "").strip()


def build_evidence(
    checklist: dict[str, str],
    notes: dict[str, str],
    photo_descriptions: dict[str, str],
) -> list[Evidence]:
    """Each argument maps category_id -> value. Evidence is grouped by category, in input order.

    Empty fields and "n/a" checklist answers are skipped; multi-line notes and photo
    descriptions become one evidence item per line.
    """
    category_ids = dict.fromkeys([*checklist, *notes, *photo_descriptions])   # first-seen order, no duplicates
    items: list[tuple[str, str, str]] = []                                     # (source, category_id, text)
    for category_id in category_ids:
        status = (checklist.get(category_id) or "").strip().lower()
        if status in CHECKLIST_VALUES:
            items.append(("checklist", category_id, f"Checklist result: {status}"))
        items += [("note", category_id, line) for line in _lines(notes.get(category_id))]
        items += [("photo_description", category_id, line) for line in _lines(photo_descriptions.get(category_id))]
    return [Evidence(id=f"E{number}", source=source, category_id=category_id, text=text)
            for number, (source, category_id, text) in enumerate(items, 1)]


def add_answers(evidence: list[Evidence], questions: list[Question], answers: dict[str, str]) -> list[Evidence]:
    """Adds each non-empty consultant answer as new evidence, e.g. E7 "Answer to Q1: ...".
    Answers from an earlier attempt are replaced, not added again, so a retry after a failed call is safe."""
    result = [e for e in evidence if e.source != "consultant_answer"]
    by_id = {e.id: e for e in result}
    for question in questions:
        answer = answer_for(answers, question.id)
        if not answer:
            continue
        asked_about = by_id.get(question.evidence_id)
        result.append(Evidence(
            id=f"E{len(result) + 1}",
            source="consultant_answer",
            category_id=asked_about.category_id if asked_about else None,
            text=f"Answer to {question.id} (about {question.evidence_id}): {answer}",
        ))
    return result
