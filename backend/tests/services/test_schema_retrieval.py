import pytest

from app.providers.schema_discovery import (
    ColumnMetadata,
    ForeignKeyMetadata,
    RelationMetadata,
    SchemaSnapshot,
)
from app.services.schema_retrieval import retrieve_schema


@pytest.fixture
def snapshot():
    customers = RelationMetadata(
        schema="public",
        name="customers",
        kind="table",
        columns=(ColumnMetadata("id", "INTEGER", False, 1), ColumnMetadata("name", "TEXT", False, None)),
        primary_key=("id",),
        foreign_keys=(),
        indexes=(),
    )
    orders = RelationMetadata(
        schema="public",
        name="orders",
        kind="table",
        columns=(ColumnMetadata("id", "INTEGER", False, 1), ColumnMetadata("customer_id", "INTEGER", False, None)),
        primary_key=("id",),
        foreign_keys=(ForeignKeyMetadata(("customer_id",), "public", "customers", ("id",)),),
        indexes=(),
    )
    unrelated = RelationMetadata(
        schema="public",
        name="inventory",
        kind="table",
        columns=(ColumnMetadata("sku", "TEXT", False, 1),),
        primary_key=("sku",),
        foreign_keys=(),
        indexes=(),
    )
    return SchemaSnapshot("postgresql", ("public",), (customers, orders, unrelated))


def test_retrieval_ranks_matching_schema_and_adds_foreign_key_neighbors(snapshot):
    relations = retrieve_schema(snapshot, "How many customers are there?", max_relations=2)

    assert {relation.name for relation in relations} == {"customers", "orders"}


def test_retrieval_returns_all_small_schemas_for_generic_questions(snapshot):
    relations = retrieve_schema(snapshot, "summarize this database", max_relations=3)

    assert len(relations) == 3


def test_retrieval_does_not_select_arbitrary_tables_from_large_unmatched_schema(snapshot):
    expanded = SchemaSnapshot(
        snapshot.dialect,
        snapshot.schemas,
        snapshot.relations + snapshot.relations,
    )

    assert retrieve_schema(expanded, "weather forecast for next week", 2) == ()


def test_retrieval_requires_a_positive_limit(snapshot):
    with pytest.raises(ValueError, match="positive"):
        retrieve_schema(snapshot, "customers", 0)


@pytest.mark.parametrize("question", ["Give me list of persons", "Give me a list of people"])
def test_person_entity_query_prefers_the_matching_person_table(question):
    person_schema_tables = tuple(
        RelationMetadata("Person", name, "table", (), (), (), ())
        for name in ("Address", "AddressType", "EmailAddress", "Person", "PersonPhone")
    )
    schema = SchemaSnapshot("mssql", ("Person",), person_schema_tables)

    relations = retrieve_schema(schema, question, max_relations=1)

    assert [(relation.schema, relation.name) for relation in relations] == [("Person", "Person")]


def test_semantic_retrieval_finds_related_names_without_keyword_overlap(snapshot):
    # The question says "stock on hand" while the schema calls it inventory.
    query_vector = [1.0, 0.0]
    relation_vectors = [[0.0, 1.0], [0.1, 0.9], [1.0, 0.0]]

    relations = retrieve_schema(
        snapshot,
        "stock on hand",
        max_relations=1,
        query_embedding=query_vector,
        relation_embeddings=relation_vectors,
    )

    assert [relation.name for relation in relations] == ["inventory"]


def test_semantic_retrieval_combines_database_vector_scores_with_lexical_matches(snapshot):
    relations = retrieve_schema(
        snapshot,
        "customers with stock on hand",
        max_relations=2,
        semantic_scores={"public.inventory": 0.91, "public.customers": 0.84},
    )

    assert {relation.name for relation in relations} == {"customers", "inventory"}


def test_semantic_retrieval_rejects_unrelated_vectors_for_large_schemas(snapshot):
    expanded = SchemaSnapshot(
        snapshot.dialect,
        snapshot.schemas,
        snapshot.relations + snapshot.relations,
    )
    relations = retrieve_schema(
        expanded,
        "weather forecast",
        max_relations=2,
        query_embedding=[1.0, 0.0],
        relation_embeddings=[[0.0, 1.0] for _ in expanded.relations],
    )

    assert relations == ()


def test_retrieval_expands_multi_hop_foreign_key_path_for_business_questions():
    category = RelationMetadata("Production", "ProductCategory", "table", (), (), (), ())
    subcategory = RelationMetadata(
        "Production",
        "ProductSubcategory",
        "table",
        (),
        (),
        (ForeignKeyMetadata(("ProductCategoryID",), "Production", "ProductCategory", ("ProductCategoryID",)),),
        (),
    )
    product = RelationMetadata(
        "Production",
        "Product",
        "table",
        (),
        (),
        (ForeignKeyMetadata(("ProductSubcategoryID",), "Production", "ProductSubcategory", ("ProductSubcategoryID",)),),
        (),
    )
    detail = RelationMetadata(
        "Sales",
        "SalesOrderDetail",
        "table",
        (),
        (),
        (
            ForeignKeyMetadata(("ProductID",), "Production", "Product", ("ProductID",)),
            ForeignKeyMetadata(("SalesOrderID",), "Sales", "SalesOrderHeader", ("SalesOrderID",)),
        ),
        (),
    )
    header = RelationMetadata("Sales", "SalesOrderHeader", "table", (), (), (), ())
    schema = SchemaSnapshot("mssql", ("Production", "Sales"), (category, subcategory, product, detail, header))

    relations = retrieve_schema(schema, "total sales revenue for each product category", max_relations=5)

    assert {relation.name for relation in relations} == {
        "ProductCategory",
        "ProductSubcategory",
        "Product",
        "SalesOrderDetail",
        "SalesOrderHeader",
    }
