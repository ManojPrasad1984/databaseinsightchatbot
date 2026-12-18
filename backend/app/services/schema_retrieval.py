"""Local lexical retrieval over safe, discovered schema metadata."""

import math
import re
from collections import Counter

from app.providers.schema_discovery import RelationMetadata, SchemaSnapshot

_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_STOP_WORDS = {
    "a", "an", "and", "are", "as", "at", "by", "for", "from", "give",
    "how", "i", "in", "is", "it", "list", "me", "of", "on", "or", "our",
    "please", "show", "table", "the", "their", "to", "total", "what", "which",
    "with",
}


def _tokens(value: str) -> list[str]:
    parts: list[str] = []
    # Split PascalCase database identifiers before lowercasing so names such
    # as SalesOrderDetail match ordinary English terms like "sales".
    separated = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", value)
    for item in _TOKEN.findall(separated.lower()):
        split = [token for token in item.split("_") if token]
        parts.extend(split)
    expanded = set(parts)
    if "people" in expanded:
        expanded.add("person")
    if "person" in expanded:
        expanded.add("people")
    for token in tuple(expanded):
        if token.endswith("ies") and len(token) > 4:
            expanded.add(token[:-3] + "y")
        elif token.endswith("s") and not token.endswith("ss") and len(token) > 3:
            expanded.add(token[:-1])
    return [token for token in expanded if token not in _STOP_WORDS]


# Business words that rarely appear verbatim in schema identifiers. Each one
# adds the identifier terms that usually hold that concept (for example,
# revenue lives in order header/detail amount columns such as LineTotal).
_QUESTION_SYNONYMS: dict[str, tuple[str, ...]] = {
    "revenue": ("sales", "order", "detail", "line", "amount", "due", "subtotal"),
    "sale": ("order", "detail", "line", "amount", "due", "subtotal"),
    "sales": ("order", "detail", "line", "amount", "due", "subtotal"),
    "sold": ("sales", "order", "detail", "quantity", "qty"),
    "sell": ("sales", "order", "detail", "quantity", "qty"),
    "selling": ("sales", "order", "detail", "quantity", "qty"),
    "income": ("sales", "order", "amount", "due", "subtotal"),
    "spend": ("order", "amount", "due", "subtotal"),
    "spent": ("order", "amount", "due", "subtotal"),
    "purchase": ("order", "purchase"),
    "purchases": ("order", "purchase"),
    "salesperson": ("sales", "person"),
    "salespeople": ("sales", "person"),
    "salespersons": ("sales", "person"),
    "units": ("quantity", "qty", "order", "detail"),
    "quantity": ("qty",),
}
# Time words: the answer needs a date column on a transactional relation.
_TIME_WORDS = {
    "day", "days", "daily", "week", "weeks", "weekly", "month", "months",
    "monthly", "quarter", "quarters", "quarterly", "year", "years", "yearly",
    "annual", "annually", "yesterday", "today", "ytd", "mtd",
}
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")


def _question_terms(question: str) -> set[str]:
    words = {word.casefold() for word in _TOKEN.findall(question)}
    extra: list[str] = []
    for word in words:
        extra.extend(_QUESTION_SYNONYMS.get(word, ()))
    # Only steer toward dated order tables for a business question; a period
    # alone ("weather for next week") must not match arbitrary tables.
    if extra and (words & _TIME_WORDS or _YEAR.search(question)):
        extra.extend(("date", "order"))
    return set(_tokens(" ".join([question, *extra])))


def _relation_terms(relation: RelationMetadata) -> list[str]:
    terms = [relation.name, relation.schema or ""]
    terms.extend(column.name for column in relation.columns)
    terms.extend(relation.primary_key)
    for foreign_key in relation.foreign_keys:
        terms.extend(foreign_key.columns)
        terms.append(foreign_key.referred_table)
        terms.extend(foreign_key.referred_columns)
    return _tokens(" ".join(terms))


def relation_document(relation: RelationMetadata) -> str:
    """Describe a relation using metadata only, never sample or row values."""

    parts = [f"{relation.kind} {relation.schema or ''}.{relation.name}".strip()]
    parts.extend(f"column {column.name} type {column.data_type}" for column in relation.columns)
    if relation.primary_key:
        parts.append(f"primary key {' '.join(relation.primary_key)}")
    for foreign_key in relation.foreign_keys:
        parts.append(
            f"foreign key {' '.join(foreign_key.columns)} references "
            f"{foreign_key.referred_schema or ''}.{foreign_key.referred_table} "
            f"{' '.join(foreign_key.referred_columns)}"
        )
    return "; ".join(parts)


def _cosine_similarity(left: list[float], right: list[float]) -> float:
    if len(left) != len(right) or not left:
        raise ValueError("Embedding vectors must have the same nonzero dimensions.")
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if left_norm == 0 or right_norm == 0:
        return 0.0
    return sum(a * b for a, b in zip(left, right, strict=True)) / (left_norm * right_norm)


def retrieve_schema(
    snapshot: SchemaSnapshot,
    question: str,
    max_relations: int = 8,
    query_embedding: list[float] | None = None,
    relation_embeddings: list[list[float]] | None = None,
    semantic_scores: dict[str, float] | None = None,
    min_similarity: float = 0.15,
) -> tuple[RelationMetadata, ...]:
    """Use hybrid BM25/cosine ranking, then add nearby FK relations."""

    if max_relations < 1:
        raise ValueError("max_relations must be positive.")
    relations = snapshot.relations
    if not relations:
        return ()
    if (query_embedding is None) != (relation_embeddings is None):
        raise ValueError("Query and schema embeddings must be supplied together.")
    if relation_embeddings is not None and semantic_scores is not None:
        raise ValueError("Provide either a relation embedding matrix or precomputed scores.")
    if relation_embeddings is not None and len(relation_embeddings) != len(relations):
        raise ValueError("There must be one embedding for each schema relation.")
    query_terms = _question_terms(question)

    documents = [_relation_terms(relation) for relation in relations]
    document_frequency = Counter(
        term for document in documents for term in set(document)
    )
    average_length = sum(map(len, documents)) / len(documents) or 1.0
    scored: list[tuple[float, int, RelationMetadata]] = []
    for index, (relation, document) in enumerate(zip(relations, documents, strict=True)):
        term_frequency = Counter(document)
        score = 0.0
        for term in query_terms:
            frequency = term_frequency[term]
            if not frequency:
                continue
            inverse_frequency = math.log(
                1 + (len(relations) - document_frequency[term] + 0.5)
                / (document_frequency[term] + 0.5)
            )
            length_norm = frequency + 1.5 * (
                1 - 0.75 + 0.75 * len(document) / average_length
            )
            score += inverse_frequency * (frequency * 2.5 / length_norm)
        # Prefer an exact table-name match over a word that appears only in a
        # shared schema name (for example, Person.Person vs every Person.* table).
        score += 2.0 * len(set(_tokens(relation.name)) & query_terms)
        if score:
            scored.append((score, index, relation))

    scored.sort(key=lambda item: (-item[0], item[2].schema or "", item[2].name))
    lexical_rank = {index: rank for rank, (_, index, _) in enumerate(scored)}
    if relation_embeddings is not None and query_embedding is not None:
        similarities = [
            _cosine_similarity(query_embedding, embedding)
            for embedding in relation_embeddings
        ]
        semantic_indices = [
            index for index, similarity in enumerate(similarities)
            if similarity >= min_similarity
        ]
        semantic_indices.sort(key=lambda index: (-similarities[index], relations[index].name))
        semantic_rank = {index: rank for rank, index in enumerate(semantic_indices)}
        candidates = set(lexical_rank) | set(semantic_rank)
        if not candidates:
            return relations if len(relations) <= max_relations else ()
        # Reciprocal-rank fusion keeps lexical exact matches and semantic intent
        # on a comparable scale without assuming embedding score calibration.
        combined_scores = {
            index: (1 / (60 + lexical_rank[index]) if index in lexical_rank else 0)
            + (1 / (60 + semantic_rank[index]) if index in semantic_rank else 0)
            for index in candidates
        }
        ranked_indices = sorted(
            combined_scores,
            key=lambda index: (-combined_scores[index], relations[index].name),
        )
        seed_limit = max_relations if max_relations <= 2 else (max_relations + 1) // 2
        selected = [relations[index] for index in ranked_indices[:seed_limit]]
    elif semantic_scores is not None:
        semantic_indices = [
            index
            for index, relation in enumerate(relations)
            if semantic_scores.get(f"{relation.schema or ''}.{relation.name}", 0.0) >= min_similarity
        ]
        semantic_indices.sort(
            key=lambda index: (
                -semantic_scores[f"{relations[index].schema or ''}.{relations[index].name}"],
                relations[index].schema or "",
                relations[index].name,
            )
        )
        semantic_rank = {index: rank for rank, index in enumerate(semantic_indices)}
        candidates = set(lexical_rank) | set(semantic_rank)
        if not candidates:
            return relations if len(relations) <= max_relations else ()
        combined_scores = {
            index: (1 / (60 + lexical_rank[index]) if index in lexical_rank else 0)
            + (1 / (60 + semantic_rank[index]) if index in semantic_rank else 0)
            for index in candidates
        }
        ranked_indices = sorted(
            combined_scores,
            key=lambda index: (
                -combined_scores[index],
                relations[index].schema or "",
                relations[index].name,
            ),
        )
        seed_limit = max_relations if max_relations <= 2 else (max_relations + 1) // 2
        selected = [relations[index] for index in ranked_indices[:seed_limit]]
    else:
        if not scored:
            return relations if len(relations) <= max_relations else ()
        seed_limit = max_relations if max_relations <= 2 else (max_relations + 1) // 2
        selected = [item[2] for item in scored[:seed_limit]]

    def identity(relation: RelationMetadata) -> tuple[str, str]:
        return ((relation.schema or "").casefold(), relation.name.casefold())

    qualified = {identity(relation): index for index, relation in enumerate(relations)}
    by_name: dict[str, list[int]] = {}
    for index, relation in enumerate(relations):
        by_name.setdefault(relation.name.casefold(), []).append(index)

    adjacency: list[set[int]] = [set() for _ in relations]
    for index, relation in enumerate(relations):
        for foreign_key in relation.foreign_keys:
            referred_schema = (foreign_key.referred_schema or relation.schema or "").casefold()
            target = qualified.get((referred_schema, foreign_key.referred_table.casefold()))
            if target is None:
                matches = by_name.get(foreign_key.referred_table.casefold(), [])
                if len(matches) == 1:
                    target = matches[0]
            if target is not None and target != index:
                adjacency[index].add(target)
                adjacency[target].add(index)

    # Reserve half of the prompt budget for relevant join paths. Expand the
    # strongest matching relations through at most three FK edges so a user
    # can ask for a business concept without naming every table in the join.
    selected_indices = [next(i for i, item in enumerate(relations) if item is rel) for rel in selected]
    selected_ids = set(selected_indices)
    frontier = [(index, 0) for index in selected_indices]
    while frontier and len(selected_indices) < max_relations:
        current, depth = frontier.pop(0)
        if depth >= 3:
            continue
        neighbors = sorted(
            adjacency[current] - selected_ids,
            key=lambda index: (
                lexical_rank.get(index, len(lexical_rank)),
                relations[index].schema or "",
                relations[index].name,
            ),
        )
        for neighbor in neighbors:
            if len(selected_indices) >= max_relations:
                break
            selected_ids.add(neighbor)
            selected_indices.append(neighbor)
            frontier.append((neighbor, depth + 1))

    selected = [relations[index] for index in selected_indices]

    return tuple(selected)
