import pytest

from app.services.question_routing import QuestionRoute, classify_question


@pytest.mark.parametrize(
    "question",
    [
        "Hi, what is your name?",
        "What can you help me with?",
        "Explain how this application works",
        "What is machine learning?",
        "What is a database index?",
        "Explain how SQL Server indexes work",
    ],
)
def test_general_questions_do_not_require_a_data_source(question):
    assert classify_question(question) == QuestionRoute.GENERAL


@pytest.mark.parametrize(
    "question",
    [
        "Show recent records",
        "How many rows are in each table?",
        "Which products had the highest revenue last quarter?",
        "Give the names of tables you have access to",
        "What is the name of the ErrorLog table?",
        "Give me top 10 list from Person.Address",
        "Show rows from [Person].[Address]",
        "List customers in the database",
        "Give me list of persons",
        "Give me a list of people",
        "Show me individuals",
        "List 5 addresses located in Bothell",
        "Find nearby locations in Bothell",
        "Which folks live near Bothell?",
    ],
)
def test_clear_data_questions_are_sent_to_the_guarded_sql_path(question):
    assert classify_question(question) == QuestionRoute.DATA


def test_ambiguous_prompt_stays_out_of_database_path():
    assert classify_question("What is a good way to organize a project?") == QuestionRoute.GENERAL


def test_ai_intent_fallback_understands_unfamiliar_data_wording():
    import asyncio

    from app.services.question_routing import classify_question_with_ai

    class Provider:
        last_token_count = 3

        async def complete(self, messages):
            assert "classify its intent only" in messages[0]["content"]
            assert messages[1]["content"] == "Which folks live near Bothell?"
            return "DATA"

        async def aclose(self):
            return None

    route, tokens = asyncio.run(
        classify_question_with_ai("Which folks live near Bothell?", Provider())
    )

    assert route == QuestionRoute.DATA
    assert tokens == 3


@pytest.mark.parametrize(
    "question",
    [
        "What were our sales last month?",
        "give me one month sales",
        "Monthly revenue for 2014",
        "Which salesperson sold the most in 2013?",
        "Who is our best customer?",
        "Total sales by year",
    ],
)
def test_business_questions_with_ownership_or_period_use_the_data_path(question):
    assert classify_question(question) == QuestionRoute.DATA


@pytest.mark.parametrize(
    "question",
    ["How do I improve my sales?", "What is revenue?", "Explain sales forecasting"],
)
def test_advice_about_business_topics_stays_in_chat(question):
    assert classify_question(question) == QuestionRoute.GENERAL


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("Delete all orders from 2011", True),
        ("Remove cancelled orders", True),
        ("Drop table Sales.Customer", True),
        ("How do I delete a table in SQL?", False),
        ("Show orders from 2011", False),
    ],
)
def test_write_requests_are_detected(question, expected):
    from app.services.question_routing import is_write_request

    assert is_write_request(question) is expected


@pytest.mark.parametrize(
    ("label", "expected"),
    [("DATA", "data"), ("DATA.", "data"), ("data", "data"), ("Label: DATA", "data"),
     ("", "general"), ("GENERAL", "general"), ("GENERAL.", "general")],
)
def test_ai_intent_label_parsing_tolerates_punctuation_and_empty_output(label, expected):
    from app.services.question_routing import _parse_intent_label

    assert _parse_intent_label(label) == expected


def test_suggestions_are_answerable_data_questions_from_nearby_relations():
    from app.providers.schema_discovery import ColumnMetadata, RelationMetadata
    from app.services.question_suggestions import suggest_questions

    orders = RelationMetadata(
        schema="Sales",
        name="SalesOrderHeader",
        kind="table",
        columns=(
            ColumnMetadata("SalesOrderID", "int", False, 1),
            ColumnMetadata("OrderDate", "datetime", False, None),
            ColumnMetadata("Status", "nvarchar", False, None),
            ColumnMetadata("TotalDue", "money", False, None),
            ColumnMetadata("rowguid", "uniqueidentifier", False, None),
        ),
        primary_key=("SalesOrderID",),
        foreign_keys=(),
        indexes=(),
    )
    suggestions = suggest_questions((orders,))

    assert suggestions == [
        "Show total TotalDue by month from Sales.SalesOrderHeader using OrderDate",
        "Show total TotalDue in Sales.SalesOrderHeader by Status",
        "Show 10 rows from Sales.SalesOrderHeader",
    ]
    assert all(classify_question(item) == QuestionRoute.DATA for item in suggestions)
