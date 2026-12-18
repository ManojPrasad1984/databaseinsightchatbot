"""Conservative routing between general chat and database questions."""

import re
from enum import StrEnum


class QuestionRoute(StrEnum):
    GENERAL = "general"
    DATA = "data"


_DATA_ACTION = re.compile(
    r"\b(show|list|find|count|sum|average|avg|total|compare|rank|top|highest|lowest|most|least|trend|breakdown|group|retrieve|select|latest|recent|how many|how much|which|give|tell me|what is|what was|what are|what were)\b",
    re.IGNORECASE,
)
_DATA_SUBJECT = re.compile(
    r"\b(database|tables?|columns?|rows?|records?|datasets?|data|customers?|clients?|orders?|products?|sales?|revenue|invoices?|employees?|categor(?:y|ies)|transactions?|accounts?|inventor(?:y|ies))\b",
    re.IGNORECASE,
)
_EXPLICIT_DATA = re.compile(
    r"\b(from|in|across|within)\s+(my\s+|the\s+)?(database|data|table|records|dataset)\b|\b(database|table|column)\s+(named|called|with)\b",
    re.IGNORECASE,
)


def classify_question(question: str) -> QuestionRoute:
    """Route only clear data requests to SQL; ambiguous text stays in chat."""

    text = " ".join(question.casefold().split())
    if _EXPLICIT_DATA.search(text):
        return QuestionRoute.DATA
    if _DATA_ACTION.search(text) and _DATA_SUBJECT.search(text):
        return QuestionRoute.DATA
    return QuestionRoute.GENERAL
