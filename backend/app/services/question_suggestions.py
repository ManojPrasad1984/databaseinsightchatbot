"""Answerable follow-up questions built from schema metadata only.

When a question cannot be answered, the closest relations the retriever found
are turned into concrete questions that the data path can answer. Only names
and types are used; no row values are read.
"""

import re

from app.providers.schema_discovery import ColumnMetadata, RelationMetadata

_DATE_TYPE = re.compile(r"date|time", re.IGNORECASE)
_NUMBER_TYPE = re.compile(r"numeric|decimal|money|float|double|real|number|int", re.IGNORECASE)
_AMOUNT_NAME = re.compile(
    r"amount|total|price|cost|revenue|sales|due|value|qty|quantity|balance|fee|pay|rate",
    re.IGNORECASE,
)
_ID_NAME = re.compile(r"(?:^id$|id$|_id$|guid|rowguid|number$)", re.IGNORECASE)
# Grouping columns in order of preference; person-name parts are never useful
# groups ("count by FirstName").
_GROUP_PRIORITY = (
    "category", "status", "type", "segment", "department", "territory", "region",
    "country", "state", "city", "group", "class", "name",
)
_PERSON_NAME_PART = re.compile(r"first|last|middle|given|family|surname|suffix|title", re.IGNORECASE)
_TECHNICAL_NAME = re.compile(r"password|hash|salt|rowguid|modifieddate|xml|photo|image|blob", re.IGNORECASE)


def _qualified(relation: RelationMetadata) -> str:
    return f"{relation.schema}.{relation.name}" if relation.schema else relation.name


def _first(columns: tuple[ColumnMetadata, ...], predicate) -> ColumnMetadata | None:
    return next((column for column in columns if predicate(column)), None)


# Money columns first, then counts of units.
_AMOUNT_PRIORITY = (
    "linetotal", "revenue", "sales", "total", "amount", "subtotal", "due", "price",
    "cost", "value", "balance", "fee", "pay", "rate", "quantity", "qty",
)


def _amount_column(columns: tuple[ColumnMetadata, ...]) -> ColumnMetadata | None:
    candidates = [
        column
        for column in columns
        if _NUMBER_TYPE.search(column.data_type)
        and _AMOUNT_NAME.search(column.name)
        and not _ID_NAME.search(column.name)
    ]
    for keyword in _AMOUNT_PRIORITY:
        for column in candidates:
            if keyword in column.name.casefold():
                return column
    return candidates[0] if candidates else None


def _group_column(columns: tuple[ColumnMetadata, ...]) -> ColumnMetadata | None:
    candidates = [
        column
        for column in columns
        if not _NUMBER_TYPE.search(column.data_type)
        and not _DATE_TYPE.search(column.data_type)
        and not _PERSON_NAME_PART.search(column.name)
    ]
    for keyword in _GROUP_PRIORITY:
        for column in candidates:
            if keyword in column.name.casefold():
                return column
    return None


def _relation_suggestions(relation: RelationMetadata) -> list[str]:
    columns = tuple(
        column for column in relation.columns if not _TECHNICAL_NAME.search(column.name)
    )
    name = _qualified(relation)
    date_column = _first(columns, lambda column: bool(_DATE_TYPE.search(column.data_type)))
    amount_column = _amount_column(columns)
    group_column = _group_column(columns)
    found: list[str] = []
    if date_column and amount_column:
        found.append(
            f"Show total {amount_column.name} by month from {name} using {date_column.name}"
        )
    elif amount_column:
        found.append(f"Show the top 10 rows from {name} by {amount_column.name}")
    if group_column and amount_column:
        found.append(f"Show total {amount_column.name} in {name} by {group_column.name}")
    elif group_column:
        found.append(f"Count rows in {name} by {group_column.name}")
    found.append(f"Show 10 rows from {name}")
    return found


def suggest_questions(
    relations: tuple[RelationMetadata, ...],
    limit: int = 4,
) -> list[str]:
    """Return up to ``limit`` concrete questions, most relevant relation first.

    ``relations`` should be in retrieval order. Each relation contributes its
    best question first; later rounds add each relation's next question.
    """

    per_relation = [_relation_suggestions(relation) for relation in relations]
    suggestions: list[str] = []
    for round_index in range(3):
        for items in per_relation:
            if round_index < len(items) and items[round_index] not in suggestions:
                suggestions.append(items[round_index])
                if len(suggestions) >= limit:
                    return suggestions
    return suggestions
