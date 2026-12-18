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
    for item in _TOKEN.findall(value.lower()):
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
    query_terms = set(_tokens(question))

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

    scored.sort(key=lambda item: (-item[0], item[2].name))
    if relation_embeddings is not None and query_embedding is not None:
        similarities = [
            _cosine_similarity(query_embedding, embedding)
            for embedding in relation_embeddings
        ]
        lexical_rank = {index: rank for rank, (_, index, _) in enumerate(scored)}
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
        selected = [relations[index] for index in ranked_indices[:max_relations]]
    elif semantic_scores is not None:
        lexical_rank = {index: rank for rank, (_, index, _) in enumerate(scored)}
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
        selected = [relations[index] for index in ranked_indices[:max_relations]]
    else:
        if not scored:
            return relations if len(relations) <= max_relations else ()
        selected = [item[2] for item in scored[:max_relations]]
    selected_names = {relation.name for relation in selected}
    relation_by_name = {relation.name: relation for relation in relations}

    # Include directly related tables so the model can construct joins.
    for relation in tuple(selected):
        for foreign_key in relation.foreign_keys:
            referred = relation_by_name.get(foreign_key.referred_table)
            if referred and referred.name not in selected_names and len(selected) < max_relations:
                selected.append(referred)
                selected_names.add(referred.name)

    for relation in relations:
        refers_to_selected = any(
            foreign_key.referred_table in selected_names
            for foreign_key in relation.foreign_keys
        )
        if refers_to_selected and relation.name not in selected_names:
            if len(selected) >= max_relations:
                break
            selected.append(relation)
            selected_names.add(relation.name)

    return tuple(selected)
